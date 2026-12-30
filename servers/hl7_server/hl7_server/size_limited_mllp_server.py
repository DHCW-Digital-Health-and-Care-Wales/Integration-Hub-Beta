import logging
import socket
import threading
from typing import Any, Optional

from event_logger_lib.event_logger import EventLogger
from hl7apy.mllp import MLLPServer

from hl7_server.app_config import DEFAULT_MAX_CONCURRENT_CONNECTIONS
from hl7_server.hl7_ack_builder import HL7AckBuilder
from hl7_server.size_limited_mllp_request_handler import SizeLimitedMLLPRequestHandler

logger = logging.getLogger(__name__)


class SizeLimitedMLLPServer(MLLPServer):

    def __init__(
        self,
        host: str,
        port: int,
        handlers: dict[str, Any],
        max_message_size_bytes: int,
        event_logger: Optional[EventLogger] = None,
        ack_builder: Optional[HL7AckBuilder] = None,
        timeout: int = 30,
        max_concurrent_connections: int = DEFAULT_MAX_CONCURRENT_CONNECTIONS,
    ) -> None:
        self.max_message_size_bytes = max_message_size_bytes
        self.event_logger = event_logger
        self.ack_builder = ack_builder or HL7AckBuilder()
        self.max_concurrent_connections = max(1, max_concurrent_connections)
        self.shutdown_event = threading.Event()
        self._connection_semaphore = threading.BoundedSemaphore(self.max_concurrent_connections)
        self._shutdown_lock = threading.Lock()
        self._shutdown_signaled = False
        self._shutdown_r: Optional[socket.socket]
        self._shutdown_w: Optional[socket.socket]
        self._shutdown_r, self._shutdown_w = socket.socketpair()
        self._shutdown_r.setblocking(False)
        self._shutdown_w.setblocking(False)

        # Initialize parent class with custom request handler
        try:
            super().__init__(
                host=host,
                port=port,
                handlers=handlers,
                timeout=timeout,
                request_handler_class=SizeLimitedMLLPRequestHandler,
            )
        except Exception:
            self._close_shutdown_pair()
            raise

        logger.info(
            f"MLLP Server initialized on {host}:{port} with message size limit: "
            f"{max_message_size_bytes} bytes ({max_message_size_bytes / 1024 / 1024:.1f}MB), "
            f"max concurrent connections: {self.max_concurrent_connections}"
        )

    def process_request(self, request: Any, client_address: Any) -> None:
        """Bound concurrent persistent MLLP connections before spawning a handler thread."""
        if not self._connection_semaphore.acquire(blocking=False):
            logger.warning(
                "Maximum concurrent MLLP connections (%d) reached; rejecting connection from %s",
                self.max_concurrent_connections,
                client_address,
            )
            self.shutdown_request(request)
            return

        try:
            super().process_request(request, client_address)
        except Exception:
            self._connection_semaphore.release()
            raise

    def process_request_thread(self, request: Any, client_address: Any) -> None:
        try:
            super().process_request_thread(request, client_address)
        finally:
            self._connection_semaphore.release()

    @property
    def shutdown_wakeup_socket(self) -> Optional[socket.socket]:
        """Read-only socket that becomes readable when shutdown starts, waking idle handlers."""
        return self._shutdown_r

    def _signal_shutdown(self) -> None:
        """Signal all idle connection handlers to exit immediately without polling."""
        self.shutdown_event.set()
        with self._shutdown_lock:
            if self._shutdown_signaled:
                return
            self._shutdown_signaled = True
            if self._shutdown_w is not None:
                try:
                    self._shutdown_w.send(b"\x01")
                except OSError as e:
                    logger.debug(f"Could not write to shutdown wakeup socket: {e}")

    def _close_shutdown_pair(self) -> None:
        with self._shutdown_lock:
            for attr in ("_shutdown_w", "_shutdown_r"):
                sock = getattr(self, attr, None)
                if sock is not None:
                    setattr(self, attr, None)
                    try:
                        sock.close()
                    except OSError as e:
                        logger.debug(f"Error closing shutdown wakeup socket: {e}")

    def shutdown(self) -> None:
        """Wake idle persistent MLLP handlers before stopping the accept loop."""
        self._signal_shutdown()
        super().shutdown()

    def server_close(self) -> None:
        """Wake and join all handler threads before closing the wakeup socketpair."""
        self._signal_shutdown()
        try:
            super().server_close()
        finally:
            self._close_shutdown_pair()
