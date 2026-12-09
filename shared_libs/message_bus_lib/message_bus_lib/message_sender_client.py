import logging
import time
from threading import Lock, Thread
from types import TracebackType
from typing import Any, Callable, Dict, Optional, Protocol, Sequence

from azure.servicebus import ServiceBusMessage, ServiceBusSender
from azure.servicebus.exceptions import (
    MessageSizeExceededError,
    OperationTimeoutError,
    ServiceBusError,
)
from otel_lib import inject_trace_context

logger = logging.getLogger(__name__)

MAX_SERVICE_BUS_RETRIES = 3
RETRY_BACKOFF_BASE_SECONDS = 0.25
DEFAULT_WARMUP_TIMEOUT_SECONDS = 10.0


class _Warmable(Protocol):
    def warmup(self) -> object: ...


def warmup_senders(clients: Sequence[Optional[_Warmable]]) -> None:
    """Warm up one or more sender/store clients in parallel.

    Running multiple warm-ups concurrently keeps worst-case startup latency bounded by
    a single sender timeout rather than scaling linearly with the number of destinations
    (e.g. egress + message store + WRRS).
    """
    active = [client for client in clients if client is not None]
    if not active:
        return
    if len(active) == 1:
        active[0].warmup()
        return

    threads = [Thread(target=client.warmup, name="sb-warmup-parallel", daemon=True) for client in active]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()


class MessageSenderClient:
    def __init__(
        self,
        sender: ServiceBusSender,
        message_destination: str,
        session_id: Optional[str] = None,
        propagate_trace_context: bool = True,
        recreate_sender: Optional[Callable[[], ServiceBusSender]] = None,
        create_fresh_sender: Optional[Callable[[], ServiceBusSender]] = None,
    ):
        self.sender = sender
        self.session_id = session_id
        self.message_destination = message_destination
        self.propagate_trace_context = propagate_trace_context
        self._recreate_sender = recreate_sender
        self._create_fresh_sender = create_fresh_sender
        self._lock = Lock()

    @staticmethod
    def _is_stale_amqp_sender_error(exc: Exception) -> bool:
        """Detect known transient SDK-internal stale AMQP link/session errors."""
        return isinstance(exc, AttributeError) and (
            "create_receiver_link" in str(exc) or "client_ready" in str(exc)
        )

    def _try_recreate_sender(self) -> bool:
        if not self._recreate_sender:
            return False

        try:
            with self._lock:
                try:
                    if self.sender:
                        self.sender.close()
                except Exception as close_exc:
                    logger.warning("Failed to close stale Service Bus sender during recovery: %s", close_exc)
                self.sender = self._recreate_sender()
            logger.info("Service Bus sender recreated for destination '%s'", self.message_destination)
            return True
        except Exception as recreate_exc:
            logger.warning("Failed to recreate Service Bus sender for '%s': %s", self.message_destination, recreate_exc)
            return False

    def _try_build_fresh_sender(self) -> Optional[ServiceBusSender]:
        """Build a fresh sender on the shared client without disrupting sibling senders."""
        if self._create_fresh_sender is None:
            return None
        try:
            return self._create_fresh_sender()
        except Exception as exc:
            logger.warning(
                "Failed to create isolated replacement sender for '%s' after warm-up timeout: %s",
                self.message_destination,
                exc,
            )
            return None

    def _close_sender_safely(self, sender: ServiceBusSender, label: str) -> None:
        try:
            sender.close()
        except Exception as close_exc:
            logger.debug("Failed to close %s sender for '%s': %s", label, self.message_destination, close_exc)

    def warmup(self, timeout: float = DEFAULT_WARMUP_TIMEOUT_SECONDS) -> bool:
        """Eagerly open the underlying Service Bus sender link and start AMQP keep-alive.

        Intended to be called once at startup before inbound traffic is served. Best-effort
        and non-fatal: if Service Bus is unreachable or takes longer than ``timeout`` seconds,
        logs a warning and returns ``False`` so container startup is never blocked indefinitely
        or crash-looped by a transient downstream outage.

        The blocking open runs without holding ``self._lock`` so a timed-out warm-up can never
        block subsequent ``send_message()`` or ``close()`` calls. When ``create_fresh_sender``
        is configured (default via ``ServiceBusClientFactory``), a timeout swaps in a fresh
        cold sender and closes the detached timed-out sender once its worker unwinds.
        """
        if timeout <= 0:
            raise ValueError(f"warmup timeout must be positive; got {timeout}")

        with self._lock:
            target_sender = self.sender
        if not target_sender:
            return False

        error: list[Exception] = []
        state_lock = Lock()
        finished = False
        detached = False
        started = time.monotonic()

        def _open_sender() -> None:
            nonlocal finished
            try:
                target_sender.create_message_batch()
            except Exception as exc:
                error.append(exc)
            finally:
                with state_lock:
                    finished = True
                    should_close = detached
                if should_close:
                    self._close_sender_safely(target_sender, "detached warm-up")

        thread = Thread(target=_open_sender, name=f"sb-warmup-{self.message_destination}", daemon=True)
        thread.start()
        thread.join(timeout=timeout)

        if thread.is_alive():
            def _mark_detached() -> None:
                nonlocal detached
                detached = True

            if self._handle_warmup_timeout(target_sender, state_lock, lambda: finished, _mark_detached, timeout):
                return False

        if error:
            logger.warning(
                "Service Bus sender warm-up failed for '%s' (will retry on first send): %s",
                self.message_destination,
                error[0],
            )
            return False

        logger.info(
            "Service Bus sender warmed up for '%s' in %.2fs",
            self.message_destination,
            time.monotonic() - started,
        )
        return True

    def _handle_warmup_timeout(
        self,
        target_sender: ServiceBusSender,
        state_lock: Lock,
        is_finished: Callable[[], bool],
        mark_detached: Callable[[], None],
        timeout: float,
    ) -> bool:
        """Isolate a timed-out warm-up sender if the worker is still running.

        Returns ``True`` if warm-up is still timed out (caller should return ``False``),
        or ``False`` if the worker finished before isolation took effect.
        """
        replacement_sender = self._try_build_fresh_sender()
        unused_replacement: Optional[ServiceBusSender] = None
        still_running = False
        isolated = False

        with self._lock:
            with state_lock:
                still_running = not is_finished()
                if still_running and replacement_sender is not None and self.sender is target_sender:
                    self.sender = replacement_sender
                    mark_detached()
                    isolated = True
                else:
                    unused_replacement = replacement_sender

        if unused_replacement is not None:
            self._close_sender_safely(unused_replacement, "unused replacement")

        if not still_running:
            return False

        if isolated:
            logger.warning(
                "Service Bus sender warm-up for '%s' timed out after %.1fs; "
                "isolated timed-out sender and continuing startup with a fresh sender.",
                self.message_destination,
                timeout,
            )
        else:
            logger.warning(
                "Service Bus sender warm-up for '%s' timed out after %.1fs; "
                "continuing startup (connection will finish opening lazily).",
                self.message_destination,
                timeout,
            )
        return True

    def send_message(
        self,
        message_data: bytes,
        custom_properties: Optional[Dict[str, Any]] = None,
        message_id: Optional[str] = None,
    ) -> None:
        props: Dict[str, Any] = dict(custom_properties) if custom_properties else {}

        if self.propagate_trace_context:
            try:
                props = inject_trace_context(props)
            except ImportError:
                pass  # otel_lib not installed — skip trace propagation

        message = ServiceBusMessage(
            body=message_data,
            application_properties=props if props else None,  # type: ignore[arg-type]
            session_id=self.session_id,
            message_id=message_id,
        )

        last_error: Optional[Exception] = None
        for attempt in range(MAX_SERVICE_BUS_RETRIES):
            try:
                # Acquire lock to ensure thread-safe access to the sender
                with self._lock:
                    self.sender.send_messages(message)
                logger.debug("Message sent successfully to: %s", self.message_destination)
                return
            except MessageSizeExceededError:
                raise
            except OperationTimeoutError as e:
                last_error = e
                logger.warning(
                    "Service Bus send timed out for '%s' (attempt %d/%d): %s",
                    self.message_destination,
                    attempt + 1,
                    MAX_SERVICE_BUS_RETRIES,
                    e,
                )
            except ServiceBusError as e:
                last_error = e
                logger.warning(
                    "Service Bus error sending to '%s' (attempt %d/%d): %s",
                    self.message_destination,
                    attempt + 1,
                    MAX_SERVICE_BUS_RETRIES,
                    e,
                )
            except Exception as e:
                if self._is_stale_amqp_sender_error(e):
                    logger.warning(
                        "Detected stale AMQP sender state for '%s'. Attempting sender recreation.",
                        self.message_destination,
                    )
                    last_error = e
                    if self._try_recreate_sender():
                        continue
                raise

            if attempt + 1 < MAX_SERVICE_BUS_RETRIES:
                time.sleep(RETRY_BACKOFF_BASE_SECONDS * (2**attempt))

        if last_error is not None:
            raise last_error

    def send_text_message(
        self,
        message_text: str,
        custom_properties: Optional[Dict[str, Any]] = None,
        message_id: Optional[str] = None,
    ) -> None:
        self.send_message(message_text.encode('utf-8'), custom_properties, message_id=message_id)

    def send_message_batch(self, messages: Sequence[ServiceBusMessage]) -> int:
        """Send pre-built ServiceBusMessages using SDK-level batching with auto-split.

        Creates a ServiceBusMessageBatch and adds messages one by one. When a message
        would exceed the batch size limit, the current batch is flushed and a new one
        is started. If a single message exceeds the max size on an empty batch, a
        ValueError is raised (unrecoverable).

        Args:
            messages: Pre-constructed ServiceBusMessage objects to send.

        Returns:
            The total number of messages sent.

        Raises:
            ValueError: If a single message exceeds the Service Bus max message size.
        """
        with self._lock:
            batch = self.sender.create_message_batch()
            messages_in_batch = 0
            total_sent = 0

            for message in messages:
                try:
                    batch.add_message(message)
                    messages_in_batch += 1
                except MessageSizeExceededError:
                    if messages_in_batch == 0:
                        raise ValueError(
                            f"Single message exceeds Service Bus max message size for '{self.message_destination}'"
                        )
                    # Flush current batch and start a new one
                    self.sender.send_messages(batch)
                    total_sent += messages_in_batch
                    logger.debug("Sent sub-batch of %d messages to '%s'", messages_in_batch, self.message_destination)
                    batch = self.sender.create_message_batch()
                    batch.add_message(message)
                    messages_in_batch = 1

            if messages_in_batch > 0:
                self.sender.send_messages(batch)
                total_sent += messages_in_batch
                logger.debug("Sent final sub-batch of %d messages to '%s'", messages_in_batch, self.message_destination)

            return total_sent

    def __enter__(self) -> "MessageSenderClient":
        return self

    def close(self) -> None:
        if self.sender:
            # Acquire lock to ensure thread-safe access to the sender during close
            with self._lock:
                self.sender.close()
        logger.debug("ServiceBusSenderClient closed.")

    def __exit__(
        self, exc_type: type[BaseException] | None,
        exc_value: BaseException | None,
        exc_traceback: TracebackType | None
    ) -> None:
        self.close()
