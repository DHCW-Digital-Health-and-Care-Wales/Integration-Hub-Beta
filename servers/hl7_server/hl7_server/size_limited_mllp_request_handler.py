import logging
import selectors
import socket
import threading
import time
from typing import Optional

from event_logger_lib.event_logger import EventLogger
from hl7apy.mllp import MLLPRequestHandler

from hl7_server.hl7_ack_builder import HL7AckBuilder

logger = logging.getLogger(__name__)

MAX_PARTIAL_MESSAGE_LOG_SIZE = 1000
MAX_CONTROL_ID_LENGTH = 199  # MSH-10 length limit


class SizeLimitedMLLPRequestHandler(MLLPRequestHandler):
    def handle(self) -> None:
        max_message_size: int = getattr(self.server, 'max_message_size_bytes')
        event_logger: Optional[EventLogger] = getattr(self.server, 'event_logger', None)
        ack_builder: Optional[HL7AckBuilder] = getattr(self.server, 'ack_builder', None)
        raw_timeout = getattr(self.server, 'timeout', 30)
        server_timeout: float = (
            float(raw_timeout)
            if isinstance(raw_timeout, (int, float)) and not isinstance(raw_timeout, bool)
            else 30.0
        )
        raw_shutdown_event = getattr(self.server, 'shutdown_event', None)
        shutdown_event: Optional[threading.Event] = (
            raw_shutdown_event if isinstance(raw_shutdown_event, threading.Event) else None
        )
        raw_wakeup = getattr(self.server, 'shutdown_wakeup_socket', None)
        wakeup_socket: Optional[socket.socket] = raw_wakeup if isinstance(raw_wakeup, socket.socket) else None

        end_seq = self.eb + self.cr
        end_len = len(end_seq)
        buffer_size = max(1024, min(8192, max_message_size // 4))  # 1KB-8KB range, or 1/4 of max size

        try:
            self.request.settimeout(server_timeout)
        except Exception as e:
            logger.debug(f"Could not set socket timeout: {e}")

        buffer = bytearray()

        try:
            while True:
                # Strip leading carriage returns or line feeds between MLLP frames
                if buffer and buffer[0] in (13, 10):
                    buffer = buffer.lstrip(b"\r\n")

                # If buffer is empty, wait for the next frame without 1 Hz polling
                if not buffer:
                    buffer = self._wait_for_next_frame(buffer_size, server_timeout, shutdown_event, wakeup_socket)
                    if not buffer:
                        return

                # Validate start block
                if not self._validate_start_block(buffer):
                    logger.warning("Invalid MLLP start block received; closing connection.")
                    return

                # Read until we have the complete end sequence using O(n) bytearray growth and offset scanning
                scan_from = 0
                while True:
                    end_idx = buffer.find(end_seq, scan_from)
                    if end_idx != -1:
                        break

                    if len(buffer) >= max_message_size:
                        try:
                            self._handle_size_limit_exceeded(buffer, max_message_size, event_logger, ack_builder)
                        except (ConnectionResetError, BrokenPipeError, ConnectionAbortedError, OSError) as e:
                            logger.debug(f"Connection error while sending size limit NACK: {e}")
                        return

                    remaining_space = max_message_size - len(buffer)
                    chunk_size = min(buffer_size, remaining_space)
                    try:
                        chunk = self.request.recv(chunk_size)
                    except (socket.timeout, TimeoutError):
                        logger.warning("Socket timeout while receiving message body; closing connection.")
                        if event_logger and len(buffer) > 0:
                            try:
                                partial = bytes(buffer[:MAX_PARTIAL_MESSAGE_LOG_SIZE]).decode('utf-8', errors='ignore')
                                event_logger.log_message_failed(
                                    partial, "Socket timeout while receiving message body", "MLLP Timeout"
                                )
                            except Exception as log_err:
                                logger.debug(f"Failed to log MLLP timeout event: {log_err}")
                        return
                    except (ConnectionResetError, BrokenPipeError, ConnectionAbortedError, OSError) as e:
                        logger.debug(f"Connection error while receiving message body: {e}")
                        return

                    if not chunk:
                        logger.warning("Client disconnected before sending complete MLLP frame.")
                        return

                    prev_len = len(buffer)
                    buffer.extend(chunk)
                    # Re-scan only the (end_len - 1) tail bytes of prior data plus the new chunk so
                    # end sequences split across chunk boundaries (e.g. \x1c | \x0d) are still matched.
                    scan_from = max(0, prev_len - (end_len - 1))

                # Extract the complete message frame up to the end sequence without an intermediate slice copy
                end_pos = end_idx + end_len
                with memoryview(buffer) as view, view[:end_pos] as frame_view:
                    complete_message_data = frame_view.tobytes()
                del buffer[:end_pos]

                if len(complete_message_data) > max_message_size:
                    try:
                        self._handle_size_limit_exceeded(
                            complete_message_data, max_message_size, event_logger, ack_builder
                        )
                    except (ConnectionResetError, BrokenPipeError, ConnectionAbortedError, OSError) as e:
                        logger.debug(f"Connection error while sending size limit NACK: {e}")
                    return

                try:
                    self._process_complete_message(complete_message_data, max_message_size, ack_builder, event_logger)
                except (ConnectionResetError, BrokenPipeError, ConnectionAbortedError, OSError) as e:
                    logger.debug(f"Connection error while sending response: {e}")
                    return

        finally:
            try:
                self.request.close()
            except Exception as close_err:
                logger.debug(f"Error closing client socket: {close_err}")

    def _wait_for_next_frame(
        self,
        buffer_size: int,
        server_timeout: float,
        shutdown_event: Optional[threading.Event],
        wakeup_socket: Optional[socket.socket],
    ) -> bytearray:
        """Wait for the first non-CRLF byte of the next MLLP frame.

        When real client and server wakeup sockets are available, waits via
        selectors.DefaultSelector so idle persistent connections produce zero
        polling wakeups while still exiting immediately on server shutdown.
        """
        if shutdown_event is not None and shutdown_event.is_set():
            logger.debug("Server shutting down while idle; closing connection.")
            return bytearray()

        if (
            wakeup_socket is None
            or not isinstance(self.request, socket.socket)
            or self.request.fileno() < 0
            or wakeup_socket.fileno() < 0
        ):
            return self._recv_first_frame_bytes(buffer_size, shutdown_event)

        deadline = time.monotonic() + server_timeout
        with selectors.DefaultSelector() as selector:
            try:
                selector.register(self.request, selectors.EVENT_READ, data="client")
                selector.register(wakeup_socket, selectors.EVENT_READ, data="shutdown")
            except (ValueError, KeyError, OSError) as e:
                logger.debug(f"Could not register sockets with selector: {e}")
                return self._recv_first_frame_bytes(buffer_size, shutdown_event)

            while True:
                if shutdown_event is not None and shutdown_event.is_set():
                    logger.debug("Server shutting down while idle; closing connection.")
                    return bytearray()

                pending_fn = getattr(self.request, "pending", None)
                has_pending = callable(pending_fn) and pending_fn() > 0

                if not has_pending:
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        logger.debug("Socket idle timeout waiting for next MLLP message; closing connection.")
                        return bytearray()

                    try:
                        events = selector.select(timeout=remaining)
                    except OSError as e:
                        logger.debug(f"Selector error while waiting for next MLLP message: {e}")
                        return bytearray()
                    if not events:
                        logger.debug("Socket idle timeout waiting for next MLLP message; closing connection.")
                        return bytearray()

                    ready_tags = {key.data for key, _ in events}
                    if "shutdown" in ready_tags or (shutdown_event is not None and shutdown_event.is_set()):
                        logger.debug("Server shutting down while idle; closing connection.")
                        return bytearray()

                try:
                    chunk = self.request.recv(buffer_size)
                except (socket.timeout, TimeoutError):
                    logger.debug("Socket idle timeout waiting for next MLLP message; closing connection.")
                    return bytearray()
                except (ConnectionResetError, BrokenPipeError, ConnectionAbortedError, OSError) as e:
                    logger.debug(f"Connection closed by client while waiting for message: {e}")
                    return bytearray()

                if not chunk:
                    logger.debug("Client closed connection cleanly (EOF).")
                    return bytearray()

                stripped = chunk.lstrip(b"\r\n")
                if stripped:
                    return bytearray(stripped)

                # Refresh the idle deadline on CRLF keepalive bytes so active persistent
                # connections stay open, matching the prior per-recv() timeout behaviour.
                deadline = time.monotonic() + server_timeout

    def _recv_first_frame_bytes(
        self,
        buffer_size: int,
        shutdown_event: Optional[threading.Event],
    ) -> bytearray:
        """Fallback idle read when selector wakeup is unavailable (e.g., mock sockets)."""
        while True:
            if shutdown_event is not None and shutdown_event.is_set():
                logger.debug("Server shutting down while idle; closing connection.")
                return bytearray()

            try:
                chunk = self.request.recv(buffer_size)
            except (socket.timeout, TimeoutError):
                logger.debug("Socket idle timeout waiting for next MLLP message; closing connection.")
                return bytearray()
            except (ConnectionResetError, BrokenPipeError, ConnectionAbortedError, OSError) as e:
                logger.debug(f"Connection closed by client while waiting for message: {e}")
                return bytearray()

            if not chunk:
                logger.debug("Client closed connection cleanly (EOF).")
                return bytearray()

            stripped = chunk.lstrip(b"\r\n")
            if stripped:
                return bytearray(stripped)

    def _validate_start_block(self, data: bytes | bytearray) -> bool:
        return len(data) > 0 and data[:1] == self.sb

    def _has_end_sequence(self, data: bytes | bytearray, end_seq: bytes) -> bool:
        if len(data) < len(end_seq) + 1:  # Need at least start block + content + end_seq
            return False

        return data[-len(end_seq):] == end_seq

    def _process_complete_message(
        self,
        accumulated_data: bytes,
        max_message_size: int,
        ack_builder: Optional[HL7AckBuilder] = None,
        event_logger: Optional[EventLogger] = None,
    ) -> None:
        try:
            raw_message = accumulated_data.decode(self.encoding)
            message_content = self._extract_hl7_message(raw_message)
            if message_content is None:
                self._handle_malformed_message(raw_message, event_logger, ack_builder)
            else:
                logger.info(
                    f"Received message of size {len(accumulated_data)} bytes "
                    f"(within limit of {max_message_size} bytes)"
                )

                response = self._route_message(message_content)
                self.wfile.write(response.encode(self.encoding))
                self.wfile.flush()
                # Positive confirmation the response (ACK or NACK) was written to the socket -
                # without this, "no error logged" could otherwise be misread as proof of delivery.
                logger.info(f"Response of {len(response)} chars written to client")

        except (ConnectionResetError, BrokenPipeError, ConnectionAbortedError, OSError) as e:
            logger.debug(f"Connection error while sending response: {e}")
            raise
        except Exception as e:
            # This is a last resort: the registered ERR handler (see error_handler.ErrorHandler)
            # already turns validation/parsing/unexpected failures into a NACK before they reach
            # here. This branch only catches what escapes that path entirely - e.g. a decode
            # failure before parsing, or the ERR handler itself failing - so a NACK still reaches
            # the sender instead of the connection being silently closed.
            logger.error(f"Error processing message: {e}")
            self._send_fallback_nack(f"Unexpected error while processing message: {e}", ack_builder)

    def _handle_malformed_message(
        self, raw_message: str, event_logger: Optional[EventLogger], ack_builder: Optional[HL7AckBuilder]
    ) -> None:
        # hl7apy's framing regex rejects the payload without raising, which would otherwise close the
        # connection with no log and no NACK. Report the cause so the sender isn't left guessing.
        payload = raw_message[len(self.sb):] if raw_message.startswith(self.sb.decode(self.encoding)) else raw_message
        payload = payload.removesuffix(self.eb.decode(self.encoding) + self.cr.decode(self.encoding))

        if self.cr.decode(self.encoding) * 2 in payload or payload.startswith(self.cr.decode(self.encoding)):
            reason = (
                "Malformed HL7 message: empty segment(s) found (consecutive or leading segment terminators). "
                "Each segment must be non-empty and separated by a single <CR>."
            )
        else:
            reason = "Malformed HL7 message: payload does not conform to MLLP/HL7 segment framing."

        logger.error(f"{reason} Received {len(raw_message)} bytes; returning AE NACK.")

        if event_logger:
            try:
                event_logger.log_message_failed(
                    payload[:MAX_PARTIAL_MESSAGE_LOG_SIZE], reason, "Malformed HL7 message framing"
                )
            except Exception as e:
                logger.error(f"Failed to log malformed message event: {e}")

        self._send_fallback_nack(reason, ack_builder, self._extract_control_id(payload))

    def _extract_control_id(self, payload: str) -> Optional[str]:
        """Best-effort MSH-10 extraction so the NACK echoes the sender's control ID; None if unavailable."""
        msh_segment = payload.lstrip(self.cr.decode(self.encoding)).split(self.cr.decode(self.encoding), 1)[0]
        if len(msh_segment) < 4 or not msh_segment.startswith("MSH"):
            return None
        fields = msh_segment.split(msh_segment[3])
        # fields[0] is "MSH", so MSH-10 sits at index 9 (MSH-1 is the separator itself).
        control_id = fields[9].strip() if len(fields) > 9 else ""
        return control_id[:MAX_CONTROL_ID_LENGTH] or None

    def _send_fallback_nack(
        self, reason: str, ack_builder: Optional[HL7AckBuilder], control_id: Optional[str] = None
    ) -> None:
        try:
            builder = ack_builder or HL7AckBuilder()
            nack = builder.build_generic_nack(reason, control_id)
            framed_nack = nack.to_mllp()
            self.wfile.write(framed_nack.encode(self.encoding))
            self.wfile.flush()
            logger.info(f"Fallback AE NACK ({len(framed_nack)} chars) written to client")
        except (ConnectionResetError, BrokenPipeError, ConnectionAbortedError, OSError) as e:
            logger.debug(f"Connection error while sending fallback NACK: {e}")
            raise
        except Exception as e:
            logger.error(f"Failed to send fallback NACK: {e}")

    def _handle_size_limit_exceeded(
        self,
        accumulated_data: bytes | bytearray,
        max_message_size: int,
        event_logger: Optional[EventLogger],
        ack_builder: Optional[HL7AckBuilder] = None,
    ) -> None:
        error_msg = (
            f"Message size ({len(accumulated_data)} bytes) "
            f"exceeds maximum allowed size ({max_message_size} bytes). "
            "An AE NACK will be returned and the connection closed."
        )
        logger.error(error_msg)

        if event_logger:
            try:
                partial_message = accumulated_data[:MAX_PARTIAL_MESSAGE_LOG_SIZE].decode('utf-8', errors='ignore')
                event_logger.log_message_failed(
                    partial_message,
                    error_msg,
                    "Message size limit exceeded"
                )
            except Exception as log_err:
                logger.debug(f"Failed to log message size limit event: {log_err}")

        # The buffer is deliberately never parsed here (that's the point of the size guard), so
        # there's no original message to echo - always build a generic AE NACK with a fresh control ID.
        self._send_fallback_nack(error_msg, ack_builder)
