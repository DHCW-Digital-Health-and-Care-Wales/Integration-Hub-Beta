import logging
import os
import threading
import time
from contextlib import AbstractContextManager
from types import TracebackType
from typing import Callable, Optional, Union

import opentelemetry.context as otel_context
from azure.servicebus import (
    AutoLockRenewer,
    ServiceBusClient,
    ServiceBusMessage,
    ServiceBusReceivedMessage,
    ServiceBusReceiveMode,
    ServiceBusReceiver,
    ServiceBusSessionFilter,
)
from azure.servicebus.exceptions import (
    MessagingEntityDisabledError,
    MessagingEntityNotFoundError,
    ServiceBusAuthenticationError,
    ServiceBusAuthorizationError,
    ServiceBusError,
    SessionCannotBeLockedError,
)
from metric_sender_lib.metric_sender import MetricSender
from otel_lib import extract_trace_context

from message_bus_lib.dead_letter import DeadLetterMessage

logger = logging.getLogger(__name__)

_PERMANENT_SERVICE_BUS_ERRORS = (
    ServiceBusAuthenticationError,
    ServiceBusAuthorizationError,
    MessagingEntityNotFoundError,
    MessagingEntityDisabledError,
)


class MessageReceiverClient:
    MAX_DELAY_SECONDS = 15 * 60  # 15 minutes
    INITIAL_DELAY_SECONDS = 5
    MAX_WAIT_TIME_SECONDS = 60
    NEXT_AVAILABLE_IDLE_WAIT_TIME_SECONDS: float = 1
    LOCK_RENEWAL_DURATION_SECONDS = 5 * 60  # max single-batch lock-renewal window (used by throttled senders)
    SESSION_LOCK_RENEWAL_DURATION_SECONDS = 10 * 60  # AutoLockRenewer ceiling (keeps batches near max age covered)
    SESSION_RECEIVER_MAX_AGE_SECONDS = 4 * 60  # proactively recycle session receivers before lock renewal ceiling
    FATAL_ERROR_THRESHOLD = 3

    DEFAULT_WORKFLOW_ID = "unknown-workflow"
    DEFAULT_MICROSERVICE_ID = "unknown-microservice"
    DEFAULT_HEALTH_BOARD = "UNKNOWN"
    DEFAULT_PEER_SERVICE = "service_bus"

    def __init__(
        self,
        sb_client: ServiceBusClient,
        queue_name: str,
        session_id: Optional[Union[str, ServiceBusSessionFilter]] = None,
        propagate_trace_context: bool = True,
        workflow_id: Optional[str] = None,
        microservice_id: Optional[str] = None,
        health_board: Optional[str] = None,
        peer_service: Optional[str] = None,
        recreate_sb_client: Optional[Callable[[], ServiceBusClient]] = None,
        stop_event: Optional[threading.Event] = None,
        on_unhealthy: Optional[Callable[[str], None]] = None,
        next_available_idle_wait_seconds: Optional[float] = None,
    ):
        self.sb_client = sb_client
        self._recreate_sb_client = recreate_sb_client
        self.queue_name = queue_name
        self.session_id = session_id
        self.propagate_trace_context = propagate_trace_context
        self.next_available_idle_wait_seconds: float = (
            next_available_idle_wait_seconds
            if next_available_idle_wait_seconds is not None
            else self.NEXT_AVAILABLE_IDLE_WAIT_TIME_SECONDS
        )
        self.retry_attempt = 0
        self.delay = self.INITIAL_DELAY_SECONDS
        self.next_retry_time: Optional[float] = None
        self._stop_event = stop_event
        self._on_unhealthy = on_unhealthy
        self._consecutive_fatal_errors = 0
        self._autolock_renewer: Optional[AutoLockRenewer] = None
        self._receiver_cm: Optional[AbstractContextManager[ServiceBusReceiver]] = None
        self._receiver: Optional[ServiceBusReceiver] = None
        self._receiver_opened_at: Optional[float] = None

        resolved_workflow_id = self._resolve_metric_dimension(
            explicit_value=workflow_id,
            env_var_name="WORKFLOW_ID",
            default=self.DEFAULT_WORKFLOW_ID,
        )
        resolved_microservice_id = self._resolve_metric_dimension(
            explicit_value=microservice_id,
            env_var_name="MICROSERVICE_ID",
            default=self.DEFAULT_MICROSERVICE_ID,
        )
        resolved_health_board = self._resolve_metric_dimension(
            explicit_value=health_board,
            env_var_name="HEALTH_BOARD",
            default=self.DEFAULT_HEALTH_BOARD,
        )
        resolved_peer_service = self._resolve_metric_dimension(
            explicit_value=peer_service,
            env_var_name="PEER_SERVICE",
            default=self.DEFAULT_PEER_SERVICE,
        )

        self.metric_sender = MetricSender(
            workflow_id=resolved_workflow_id,
            microservice_id=resolved_microservice_id,
            health_board=resolved_health_board,
            peer_service=resolved_peer_service,
        )

    def configure_lifecycle(
        self,
        *,
        stop_event: Optional[threading.Event] = None,
        on_unhealthy: Optional[Callable[[str], None]] = None,
    ) -> None:
        """Attach optional shutdown event (interrupts backoff sleeps) and fatal-error health callback."""
        self._stop_event = stop_event
        self._on_unhealthy = on_unhealthy

    @staticmethod
    def _resolve_metric_dimension(explicit_value: Optional[str], env_var_name: str, default: str) -> str:
        if explicit_value and explicit_value.strip():
            return explicit_value.strip()

        env_value = os.getenv(env_var_name, "").strip()
        if env_value:
            return env_value

        return default

    def receive_messages(self, num_of_messages: int, message_processor: Callable[[ServiceBusMessage], bool]) -> None:
        """Process messages one at a time, stopping and abandoning on the first failure."""

        def per_message_adapter(receiver: ServiceBusReceiver, messages: list[ServiceBusReceivedMessage]) -> bool:
            for i, msg in enumerate(messages):
                try:
                    is_success = self._invoke_with_trace_context(message_processor, msg)
                except DeadLetterMessage as dlm:
                    logger.error(
                        "Dead-lettering non-recoverable message %s (reason=%s): %s",
                        msg.message_id,
                        dlm.reason,
                        dlm.description,
                    )
                    receiver.dead_letter_message(msg, reason=dlm.reason, error_description=dlm.description)
                    self._abort_message_processing(receiver, messages[i + 1:])
                    return False
                except Exception:
                    logger.exception("Unexpected error processing message: %s", msg.message_id)
                    self._abort_message_processing(receiver, messages[i:])
                    return False
                if is_success:
                    receiver.complete_message(msg)
                    logger.debug("Message processed and completed: %s", msg.message_id)
                else:
                    logger.error("Message processing failed, abandoning subsequent messages: %s", msg.message_id)
                    self._abort_message_processing(receiver, messages[i:])
                    return False
            return True

        self._receive_and_process(num_of_messages, per_message_adapter)

    def receive_messages_batch(
        self, num_of_messages: int, batch_processor: Callable[[list[ServiceBusReceivedMessage]], bool]
    ) -> None:
        """Process all received messages together as a single batch."""

        def batch_adapter(receiver: ServiceBusReceiver, messages: list[ServiceBusReceivedMessage]) -> bool:
            is_success = batch_processor(messages)
            if is_success:
                for msg in messages:
                    receiver.complete_message(msg)
                    logger.debug("Message completed: %s", msg.message_id)
                logger.debug("Batch of %d message(s) completed", len(messages))
            else:
                logger.error("Batch processing failed, abandoning %d message(s)", len(messages))
                self._abort_message_processing(receiver, messages)
            return is_success

        self._receive_and_process(num_of_messages, batch_adapter)

    def _invoke_with_trace_context(
        self, handler: Callable[[ServiceBusReceivedMessage], bool], msg: ServiceBusReceivedMessage
    ) -> bool:
        """Call handler, restoring the W3C trace context from the message properties first."""
        if not self.propagate_trace_context:
            return handler(msg)

        try:
            props = dict(msg.application_properties or {})
            # Normalise keys (bytes → str) and values (bytes → str); drop non-string values
            # such as integers that are valid Service Bus properties but cannot be OTel headers
            # and would cause re.search to raise TypeError inside the W3C propagator.
            normalised: dict[str, str] = {}
            for k, v in props.items():
                str_key = k.decode("utf-8") if isinstance(k, bytes) else str(k)
                if isinstance(v, bytes):
                    normalised[str_key] = v.decode("utf-8")
                elif isinstance(v, str):
                    normalised[str_key] = v
                # Skip int/float/bool/None — not valid propagation header values
            ctx = extract_trace_context(normalised)
            if "traceparent" not in normalised:
                logger.warning(
                    "No W3C traceparent found in message properties for message_id=%s — "
                    "this attempt will appear under a new operation_Id in App Insights. "
                    "Use CorrelationId to track across retry attempts.",
                    getattr(msg, "message_id", "unknown"),
                )
            token = otel_context.attach(ctx)
            try:
                return handler(msg)
            finally:
                otel_context.detach(token)
        except ImportError:
            return handler(msg)

    def _receive_and_process(
        self,
        num_of_messages: int,
        processor: Callable[[ServiceBusReceiver, list[ServiceBusReceivedMessage]], bool],
    ) -> None:
        """
        Shared scaffolding for both receive_messages and receive_messages_batch.

        Reuses an open AMQP receiver (and AutoLockRenewer for session queues/subscriptions) across
        consecutive polls to avoid per-batch AMQP link and thread-pool churn. The receiver is
        recycled proactively before the session AutoLockRenewer ceiling, rotated when a
        ``ServiceBusSessionFilter.NEXT_AVAILABLE`` session drains, and torn down cleanly on
        failures or shutdown.
        """
        if not self._apply_delay_and_check_if_its_retry_time():
            return

        if self._should_recycle_receiver():
            self._close_receiver()

        is_reused_receiver = self._receiver is not None
        wait_time: float = (
            self.next_available_idle_wait_seconds
            if (is_reused_receiver and self.session_id == ServiceBusSessionFilter.NEXT_AVAILABLE)
            else self.MAX_WAIT_TIME_SECONDS
        )

        try:
            receiver = self._ensure_receiver()
            messages = receiver.receive_messages(
                max_message_count=num_of_messages, max_wait_time=wait_time
            )
            self._consecutive_fatal_errors = 0

            if messages:
                try:
                    is_success = processor(receiver, messages)
                    if is_success:
                        self._clear_retry_state()
                    else:
                        self._close_receiver()
                        self._set_delay_before_retry()
                except Exception:
                    logger.exception("Unexpected error processing %d message(s)", len(messages))
                    self._abort_message_processing(receiver, messages)
                    self._close_receiver()
                    self._set_delay_before_retry()
            else:
                if self.session_id == ServiceBusSessionFilter.NEXT_AVAILABLE:
                    # Release the drained session lock so the next poll can accept another session.
                    self._close_receiver()
                if self.next_retry_time is not None:
                    logger.info(
                        "No messages received from queue '%s' during retry window — message may not yet be "
                        "re-available; will poll again (attempt %d, next_retry_time was %.1fs ago)",
                        self.queue_name,
                        self.retry_attempt,
                        time.time() - self.next_retry_time,
                    )
        except SessionCannotBeLockedError:
            self._close_receiver()
            logger.warning("Session %s cannot be locked currently. Will retry later.", self.session_id)
            self._sleep(self.MAX_WAIT_TIME_SECONDS)
        except _PERMANENT_SERVICE_BUS_ERRORS as exc:
            self._close_receiver()
            self._consecutive_fatal_errors += 1
            logger.error(
                "Permanent Service Bus error on '%s' (consecutive=%d/%d): %s",
                self.queue_name,
                self._consecutive_fatal_errors,
                self.FATAL_ERROR_THRESHOLD,
                exc,
            )
            if self._consecutive_fatal_errors >= self.FATAL_ERROR_THRESHOLD and self._on_unhealthy is not None:
                self._on_unhealthy(
                    f"Permanent Service Bus error on '{self.queue_name}' repeated "
                    f"{self._consecutive_fatal_errors} times: {exc}"
                )
            self._set_delay_before_retry()
        except ServiceBusError as exc:
            # Transient AMQP-level errors (e.g. session lock lost, connection dropped)
            # are surfaced as ServiceBusError. Drop the receiver and retry after a delay.
            self._close_receiver()
            logger.warning("Transient Service Bus error, will retry later: %s", exc)
            self._set_delay_before_retry()
        except Exception as exc:
            # Catch unexpected SDK-internal errors such as AttributeError when the underlying
            # AMQP session is None after a dropped connection (pyamqp transport bug). Tear down
            # the receiver before resetting the underlying ServiceBusClient.
            self._close_receiver()
            if self._is_stale_amqp_session_error(exc):
                logger.warning(
                    "Detected stale AMQP session state in Service Bus client. Resetting client before retry."
                )
                if self._recreate_sb_client:
                    try:
                        self.sb_client = self._recreate_sb_client()
                        logger.info("Service Bus client recreated after stale-session recovery")
                    except Exception as recreate_exc:
                        logger.warning(
                            "Failed to recreate Service Bus client during stale-session recovery: %s",
                            recreate_exc,
                        )
                else:
                    try:
                        self.sb_client.close()
                    except Exception as close_exc:
                        logger.warning(
                            "Failed to close Service Bus client during stale-session recovery: %s", close_exc
                        )
            logger.warning("Unexpected error during Service Bus receive, will retry: %s", exc)
            self._set_delay_before_retry()

    def _should_recycle_receiver(self) -> bool:
        """Return True if an open session receiver has reached its proactive recycle age."""
        if self._receiver is None or not self.session_id or self._receiver_opened_at is None:
            return False
        return (time.monotonic() - self._receiver_opened_at) >= self.SESSION_RECEIVER_MAX_AGE_SECONDS

    def _ensure_receiver(self) -> ServiceBusReceiver:
        """Return the cached receiver, opening a fresh AMQP link (and AutoLockRenewer) if needed."""
        if self._receiver is not None:
            return self._receiver

        autolock_renewer: Optional[AutoLockRenewer] = None
        if self.session_id:
            autolock_renewer = AutoLockRenewer(
                max_lock_renewal_duration=self.SESSION_LOCK_RENEWAL_DURATION_SECONDS
            )

        try:
            receiver_cm = self._get_receiver(autolock_renewer)
            receiver = receiver_cm.__enter__()
        except Exception:
            self._close_autolock_renewer(autolock_renewer)
            raise

        self._autolock_renewer = autolock_renewer
        self._receiver_cm = receiver_cm
        self._receiver = receiver
        self._receiver_opened_at = time.monotonic()
        return receiver

    def _close_receiver(self) -> None:
        """Close the AutoLockRenewer first (wait=True), then close the AMQP receiver link.

        AutoLockRenewer.close(wait=True) blocks until any in-flight renewal finishes, guaranteeing
        no session/message lock renewal (an AMQP management request) is issued against an
        already-closed AMQP session — avoiding the SDK race
        AttributeError("'NoneType' object has no attribute 'create_receiver_link'").
        """
        autolock_renewer = self._autolock_renewer
        receiver_cm = self._receiver_cm
        self._autolock_renewer = None
        self._receiver_cm = None
        self._receiver = None
        self._receiver_opened_at = None

        self._close_autolock_renewer(autolock_renewer)
        if receiver_cm is not None:
            try:
                receiver_cm.__exit__(None, None, None)
            except Exception as exc:
                logger.warning("Failed to close Service Bus receiver: %s", exc)

    def _sleep(self, seconds: float) -> None:
        if self._stop_event is not None:
            self._stop_event.wait(seconds)
        else:
            time.sleep(seconds)

    @staticmethod
    def _close_autolock_renewer(autolock_renewer: Optional[AutoLockRenewer]) -> None:
        """Close *autolock_renewer* if present, waiting for any in-flight lock renewal to finish."""
        if autolock_renewer is None:
            return
        try:
            autolock_renewer.close(wait=True)
        except Exception as exc:
            logger.warning("Failed to close AutoLockRenewer: %s", exc)

    def _get_receiver(
        self, autolock_renewer: AutoLockRenewer | None
    ) -> AbstractContextManager[ServiceBusReceiver]:
        return self.sb_client.get_queue_receiver(
            queue_name=self.queue_name,
            session_id=self.session_id,
            receive_mode=ServiceBusReceiveMode.PEEK_LOCK,
            auto_lock_renewer=autolock_renewer,
            max_wait_time=self.MAX_WAIT_TIME_SECONDS,
        )

    def _apply_delay_and_check_if_its_retry_time(self) -> bool:
        if self.next_retry_time:
            sleep_time = min(self.next_retry_time - time.time(), self.MAX_WAIT_TIME_SECONDS)
            if sleep_time > 0:
                logger.debug("Sleeping for : %s before retry", sleep_time)
                self._sleep(sleep_time)

            if self._stop_event is not None and self._stop_event.is_set():
                return False

            if time.time() < self.next_retry_time:
                return False
        return True

    @staticmethod
    def _is_stale_amqp_session_error(exc: Exception) -> bool:
        return isinstance(exc, AttributeError) and "create_receiver_link" in str(exc)

    def _clear_retry_state(self) -> None:
        self.retry_attempt = 0
        self.delay = self.INITIAL_DELAY_SECONDS
        self.next_retry_time = None

    def _abort_message_processing(
        self, receiver: ServiceBusReceiver, messages_to_abandon: list[ServiceBusReceivedMessage]
    ) -> None:

        for msg in messages_to_abandon:
            receiver.abandon_message(msg)
            logger.debug("Message abandoned: %s", msg.message_id)

    def _set_delay_before_retry(self) -> None:
        self.next_retry_time = time.time() + self.delay

        logger.info(
            "Scheduled waiting for %d seconds before next attempt (%d) to retry failed message",
            self.delay,
            self.retry_attempt,
        )
        self.metric_sender.send_gauge_metric(
            key="retry_delay_seconds",
            value=self.delay,
            attributes={
                "queue": self.queue_name,
            },
        )
        # ✅ IMPORTANT: keep existing retry logic
        self.delay = min(self.delay * 2, self.MAX_DELAY_SECONDS)
        self.retry_attempt += 1

    def close(self) -> None:
        self._close_receiver()
        logger.debug("ServiceBusReceiverClient closed.")

    def __enter__(self) -> "MessageReceiverClient":
        return self

    def __exit__(
        self, exc_type: type[BaseException] | None, exc_value: BaseException | None, exc_traceback: TracebackType | None
    ) -> None:
        self.close()
