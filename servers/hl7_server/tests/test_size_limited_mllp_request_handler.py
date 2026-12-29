import re
import selectors
import socket
import threading
import time
import unittest
from typing import List
from unittest.mock import Mock, patch

from event_logger_lib.event_logger import EventLogger

from hl7_server.hl7_ack_builder import HL7AckBuilder
from hl7_server.size_limited_mllp_request_handler import SizeLimitedMLLPRequestHandler


class TestSizeLimitedMLLPRequestHandler(unittest.TestCase):
    def setUp(self) -> None:
        self.mock_event_logger = Mock(spec=EventLogger)
        self.ack_builder = HL7AckBuilder()

        self.start_block = b'\x0b'      # MLLP start block (ASCII 11)
        self.end_block = b'\x1c'        # MLLP end block (ASCII 28)
        self.carriage_return = b'\r'    # MLLP carriage return (ASCII 13)

    def _create_handler_instance(self, max_size: int) -> SizeLimitedMLLPRequestHandler:

        handler = object.__new__(SizeLimitedMLLPRequestHandler)

        mock_server = Mock()
        mock_server.max_message_size_bytes = max_size
        mock_server.event_logger = self.mock_event_logger
        mock_server.ack_builder = self.ack_builder
        handler.server = mock_server

        mock_request = Mock()
        mock_wfile = Mock()
        handler.request = mock_request
        handler.wfile = mock_wfile

        handler.sb = self.start_block
        handler.eb = self.end_block
        handler.cr = self.carriage_return
        handler.encoding = 'utf-8'

        return handler

    @patch('hl7_server.size_limited_mllp_request_handler.logger')
    def test_connection_closed_when_message_exceeds_size_limit(self, mock_logger: Mock) -> None:
        handler = self._create_handler_instance(max_size=50)  # Very small limit for testing

        oversized_content = "X" * 100  # Content that exceeds limit

        message_chunks: List[bytes] = [
            self.start_block,  # First chunk: start block (1 byte)
            oversized_content[:30].encode('utf-8'),  # Second chunk: 30 bytes (total: 31)
            oversized_content[30:].encode('utf-8')   # Third chunk: triggers 50-byte limit
        ]

        handler.request.recv.side_effect = message_chunks

        handler.handle()

        handler.request.close.assert_called_once()

        mock_logger.error.assert_called()
        error_call_args = mock_logger.error.call_args[0][0]
        self.assertIn("exceeds maximum allowed size", error_call_args)
        self.assertIn("50 bytes", error_call_args)

        self.mock_event_logger.log_message_failed.assert_called_once()
        event_log_args = self.mock_event_logger.log_message_failed.call_args[0]
        self.assertIn("Message size limit exceeded", event_log_args[2])

        self.assertGreaterEqual(handler.request.recv.call_count, 2)

    @patch('hl7_server.size_limited_mllp_request_handler.logger')
    def test_ae_nack_sent_when_message_exceeds_size_limit(self, mock_logger: Mock) -> None:
        handler = self._create_handler_instance(max_size=50)

        oversized_content = "X" * 100

        message_chunks: List[bytes] = [
            self.start_block,
            oversized_content[:30].encode('utf-8'),
            oversized_content[30:].encode('utf-8')
        ]

        handler.request.recv.side_effect = message_chunks

        handler.handle()

        handler.wfile.write.assert_called_once()
        written_response = handler.wfile.write.call_args[0][0].decode('utf-8')
        self.assertTrue(written_response.startswith("\x0b"))
        self.assertTrue(written_response.endswith("\x1c\r"))
        self.assertIn("MSA|AE|", written_response)

        handler.request.close.assert_called_once()

    @patch('hl7_server.size_limited_mllp_request_handler.logger')
    def test_valid_message_processed_successfully_without_closure(self, mock_logger: Mock) -> None:
        handler = self._create_handler_instance(max_size=1000)  # 1KB limit

        # Message within size limit
        message_content = (
            "MSH|^~\\&|SENDING_APP|SENDING_FACILITY|RECEIVING_APP|RECEIVING_FACILITY|"
            "20250101120000||ADT^A31^ADT_A05|12345|P|2.5"
        )
        complete_message = (
            self.start_block +
            message_content.encode('utf-8') +
            self.end_block +
            self.carriage_return
        )

        message_chunks: List[bytes] = [
            self.start_block,  # First chunk: start block
            message_content[:50].encode('utf-8'),  # Second chunk: partial content
            message_content[50:].encode('utf-8'),  # Third chunk: remaining content
            self.end_block + self.carriage_return,  # Fourth chunk: end sequence
            b''  # Fifth chunk: empty (end of transmission)
        ]

        handler.request.recv.side_effect = message_chunks

        handler._extract_hl7_message = Mock(return_value=message_content)
        handler._route_message = Mock(return_value="ACK|12345|P|2.5")

        handler.handle()

        handler._extract_hl7_message.assert_called_once_with(complete_message.decode('utf-8'))
        handler._route_message.assert_called_once_with(message_content)

        handler.wfile.write.assert_called_once()
        written_response = handler.wfile.write.call_args[0][0]
        self.assertIn(b"ACK", written_response)

        handler.request.close.assert_called_once()

        mock_logger.info.assert_called()
        info_call_messages = [call.args[0] for call in mock_logger.info.call_args_list]
        self.assertTrue(any("Received message of size" in msg and "within limit" in msg for msg in info_call_messages))
        self.assertTrue(any("Response of 15 chars written to client" in msg for msg in info_call_messages))

        self.mock_event_logger.log_message_failed.assert_not_called()

    @patch('hl7_server.size_limited_mllp_request_handler.logger')
    def test_fallback_ae_nack_sent_when_route_message_raises_unexpectedly(self, mock_logger: Mock) -> None:
        # Simulates an exception escaping the registered ERR handler entirely (e.g. a decode
        # failure, or the ERR handler itself failing) - the top-level handler must still respond
        # with a NACK rather than silently closing the connection.
        handler = self._create_handler_instance(max_size=1000)

        message_content = "MSH|^~\\&|SENDING_APP|SENDING_FACILITY||||20250101120000||ADT^A31^ADT_A05|12345|P|2.5"
        message_chunks: List[bytes] = [
            self.start_block,
            message_content.encode('utf-8'),
            self.end_block + self.carriage_return,
            b''
        ]
        handler.request.recv.side_effect = message_chunks

        handler._extract_hl7_message = Mock(return_value=message_content)
        handler._route_message = Mock(side_effect=RuntimeError("ERR handler itself failed"))

        handler.handle()

        handler.wfile.write.assert_called_once()
        written_response = handler.wfile.write.call_args[0][0].decode('utf-8')
        self.assertTrue(written_response.startswith("\x0b"))
        self.assertTrue(written_response.endswith("\x1c\r"))
        self.assertIn("MSA|AE|", written_response)

        handler.request.close.assert_called_once()

    @patch('hl7_server.size_limited_mllp_request_handler.logger')
    def test_no_nack_double_write_when_fallback_nack_itself_fails(self, mock_logger: Mock) -> None:
        handler = self._create_handler_instance(max_size=1000)
        handler.server.ack_builder.build_generic_nack = Mock(side_effect=RuntimeError("nack build failed"))

        message_content = "MSH|^~\\&|SENDING_APP|SENDING_FACILITY||||20250101120000||ADT^A31^ADT_A05|12345|P|2.5"
        message_chunks: List[bytes] = [
            self.start_block,
            message_content.encode('utf-8'),
            self.end_block + self.carriage_return,
            b''
        ]
        handler.request.recv.side_effect = message_chunks

        handler._extract_hl7_message = Mock(return_value=message_content)
        handler._route_message = Mock(side_effect=RuntimeError("ERR handler itself failed"))

        # Must not raise even though both the primary processing and the fallback NACK fail.
        handler.handle()

        handler.wfile.write.assert_not_called()
        handler.request.close.assert_called_once()

    def _handle_raw_payload(self, payload: str) -> SizeLimitedMLLPRequestHandler:
        # Uses the real hl7apy framing regex (no mocked _extract_hl7_message).
        handler = self._create_handler_instance(max_size=1000)
        handler.validator = re.compile(
            "".join(["\x0b", r"(([^\r]+\r)*([^\r]+\r?))", "\x1c", "\r"])
        )
        handler.request.recv.side_effect = [b"\x0b", payload.encode("utf-8") + b"\x1c\r", b""]
        handler.handle()
        return handler

    @patch('hl7_server.size_limited_mllp_request_handler.logger')
    def test_ae_nack_with_empty_segment_reason_and_original_control_id(self, mock_logger: Mock) -> None:
        # Edge case: blank lines between segments produce "\r\r", which the framing regex rejects.
        payload = "MSH|^~\\&|129|129|100|100|20261104154202||ADT^A28^ADT_A05|CTRL-1|P|2.5\r\rEVN||20190202063500"

        handler = self._handle_raw_payload(payload)

        handler.wfile.write.assert_called_once()
        response = handler.wfile.write.call_args[0][0].decode("utf-8")
        self.assertIn("MSA|AE|CTRL-1|", response)
        self.assertIn("empty segment", response)
        mock_logger.error.assert_called()
        self.mock_event_logger.log_message_failed.assert_called_once()
        self.assertEqual("Malformed HL7 message framing", self.mock_event_logger.log_message_failed.call_args[0][2])
        handler.request.close.assert_called_once()

    @patch('hl7_server.size_limited_mllp_request_handler.logger')
    def test_ae_nack_with_leading_empty_segment_and_original_control_id(self, mock_logger: Mock) -> None:
        payload = "\rMSH|^~\\&|129|129|100|100|20261104154202||ADT^A28^ADT_A05|CTRL-LEADING|P|2.5"

        handler = self._handle_raw_payload(payload)

        response = handler.wfile.write.call_args[0][0].decode("utf-8")
        self.assertIn("MSA|AE|CTRL-LEADING|", response)

    @patch('hl7_server.size_limited_mllp_request_handler.logger')
    def test_ae_nack_with_non_pipe_msh_separator_and_original_control_id(self, mock_logger: Mock) -> None:
        payload = "MSH*^~\\&*129*129*100*100*20261104154202**ADT^A28^ADT_A05*CTRL-ALT*P*2.5\r\rEVN**20190202063500"

        handler = self._handle_raw_payload(payload)

        response = handler.wfile.write.call_args[0][0].decode("utf-8")
        self.assertIn("MSA|AE|CTRL-ALT|", response)

    @patch('hl7_server.size_limited_mllp_request_handler.logger')
    def test_ae_nack_generic_framing_reason_when_no_blank_segments(self, mock_logger: Mock) -> None:
        # Edge case: empty payload fails the regex without containing blank segments (no MSH either).
        handler = self._handle_raw_payload("")

        handler.wfile.write.assert_called_once()
        response = handler.wfile.write.call_args[0][0].decode("utf-8")
        self.assertIn("MSA|AE|", response)
        self.assertNotIn("empty segment", response)
        self.assertIn("segment framing", response)

    @patch('hl7_server.size_limited_mllp_request_handler.logger')
    def test_multiple_messages_processed_over_single_persistent_connection(self, mock_logger: Mock) -> None:
        handler = self._create_handler_instance(max_size=1000)

        msg1 = "MSH|^~\\&|APP|FAC|||20250101||ADT^A28|MSG001|P|2.5"
        msg2 = "MSH|^~\\&|APP|FAC|||20250101||ADT^A31|MSG002|P|2.5"
        msg3 = "MSH|^~\\&|APP|FAC|||20250101||ADT^A40|MSG003|P|2.5"

        framed1 = self.start_block + msg1.encode('utf-8') + self.end_block + self.carriage_return
        framed2 = self.start_block + msg2.encode('utf-8') + self.end_block + self.carriage_return
        framed3 = self.start_block + msg3.encode('utf-8') + self.end_block + self.carriage_return

        # Sequential delivery over the same socket, followed by client disconnect (EOF)
        handler.request.recv.side_effect = [framed1, framed2, framed3, b'']

        handler._extract_hl7_message = Mock(side_effect=lambda raw: raw.strip('\x0b\x1c\r'))
        handler._route_message = Mock(side_effect=lambda msg: f"ACK|{msg.split('|')[9]}|P|2.5")

        handler.handle()

        self.assertEqual(handler._extract_hl7_message.call_count, 3)
        self.assertEqual(handler._route_message.call_count, 3)
        self.assertEqual(handler.wfile.write.call_count, 3)
        self.assertEqual(handler.wfile.flush.call_count, 3)

        written_responses = [call[0][0].decode('utf-8') for call in handler.wfile.write.call_args_list]
        self.assertIn("ACK|MSG001|", written_responses[0])
        self.assertIn("ACK|MSG002|", written_responses[1])
        self.assertIn("ACK|MSG003|", written_responses[2])

        # Socket closed only after connection ends (not between messages)
        handler.request.close.assert_called_once()

    @patch('hl7_server.size_limited_mllp_request_handler.logger')
    def test_pipelined_messages_in_single_buffer_processed_successfully(self, mock_logger: Mock) -> None:
        handler = self._create_handler_instance(max_size=2000)

        msg1 = "MSH|^~\\&|APP|FAC|||20250101||ADT^A28|PIPE001|P|2.5"
        msg2 = "MSH|^~\\&|APP|FAC|||20250101||ADT^A31|PIPE002|P|2.5"

        coalesced_data = (
            self.start_block + msg1.encode('utf-8') + self.end_block + self.carriage_return +
            self.start_block + msg2.encode('utf-8') + self.end_block + self.carriage_return
        )

        handler.request.recv.side_effect = [coalesced_data, b'']

        handler._extract_hl7_message = Mock(side_effect=lambda raw: raw.strip('\x0b\x1c\r'))
        handler._route_message = Mock(side_effect=lambda msg: f"ACK|{msg.split('|')[9]}|P|2.5")

        handler.handle()

        self.assertEqual(handler._extract_hl7_message.call_count, 2)
        self.assertEqual(handler._route_message.call_count, 2)
        self.assertEqual(handler.wfile.write.call_count, 2)
        handler.request.close.assert_called_once()

    @patch('hl7_server.size_limited_mllp_request_handler.logger')
    def test_multiple_messages_with_inter_message_newlines(self, mock_logger: Mock) -> None:
        handler = self._create_handler_instance(max_size=2000)

        msg1 = "MSH|^~\\&|APP|FAC|||20250101||ADT^A28|DELIM001|P|2.5"
        msg2 = "MSH|^~\\&|APP|FAC|||20250101||ADT^A31|DELIM002|P|2.5"

        stream_data = (
            self.start_block + msg1.encode('utf-8') + self.end_block + self.carriage_return +
            b'\r\n\r\n' +
            self.start_block + msg2.encode('utf-8') + self.end_block + self.carriage_return
        )

        handler.request.recv.side_effect = [stream_data, b'']

        handler._extract_hl7_message = Mock(side_effect=lambda raw: raw.strip('\x0b\x1c\r'))
        handler._route_message = Mock(side_effect=lambda msg: f"ACK|{msg.split('|')[9]}|P|2.5")

        handler.handle()

        self.assertEqual(handler._extract_hl7_message.call_count, 2)
        self.assertEqual(handler._route_message.call_count, 2)
        self.assertEqual(handler.wfile.write.call_count, 2)
        handler.request.close.assert_called_once()

    @patch('hl7_server.size_limited_mllp_request_handler.logger')
    def test_idle_timeout_terminates_connection_cleanly(self, mock_logger: Mock) -> None:
        handler = self._create_handler_instance(max_size=1000)

        msg = "MSH|^~\\&|APP|FAC|||20250101||ADT^A28|TIMEOUT01|P|2.5"
        framed = self.start_block + msg.encode('utf-8') + self.end_block + self.carriage_return

        handler.request.recv.side_effect = [framed, socket.timeout("timed out")]

        handler._extract_hl7_message = Mock(return_value=msg)
        handler._route_message = Mock(return_value="ACK|TIMEOUT01|P|2.5")

        handler.handle()

        self.assertEqual(handler._extract_hl7_message.call_count, 1)
        self.assertEqual(handler.wfile.write.call_count, 1)
        handler.request.close.assert_called_once()

    @patch('hl7_server.size_limited_mllp_request_handler.logger')
    def test_idle_persistent_connection_exits_promptly_when_shutdown_event_set(self, mock_logger: Mock) -> None:
        handler = self._create_handler_instance(max_size=1000)
        shutdown_event = threading.Event()
        handler.server.timeout = 30
        handler.server.shutdown_event = shutdown_event

        msg = "MSH|^~\\&|APP|FAC|||20250101||ADT^A28|SHUT01|P|2.5"
        framed = self.start_block + msg.encode('utf-8') + self.end_block + self.carriage_return

        def recv_side_effect(_size: int) -> bytes:
            if handler.request.recv.call_count == 1:
                return framed
            shutdown_event.set()
            raise socket.timeout("poll timed out")

        handler.request.recv.side_effect = recv_side_effect
        handler._extract_hl7_message = Mock(return_value=msg)
        handler._route_message = Mock(return_value="ACK|SHUT01|P|2.5")

        handler.handle()

        self.assertEqual(handler._route_message.call_count, 1)
        self.assertEqual(handler.request.recv.call_count, 2)
        handler.request.close.assert_called_once()

    @patch('hl7_server.size_limited_mllp_request_handler.logger')
    def test_client_disconnect_during_message_body_terminates_cleanly(self, mock_logger: Mock) -> None:
        handler = self._create_handler_instance(max_size=1000)

        partial_data = self.start_block + b"MSH|^~\\&|APP|FAC"
        handler.request.recv.side_effect = [partial_data, b'']

        handler.handle()

        handler.request.close.assert_called_once()
        mock_logger.warning.assert_called()
        self.assertTrue(
            any(
                "Client disconnected before sending complete" in call[0][0]
                for call in mock_logger.warning.call_args_list
            )
        )

    def test_extract_control_id(self) -> None:
        handler = self._create_handler_instance(max_size=1000)

        self.assertEqual("ABC", handler._extract_control_id("MSH|^~\\&|A|B|C|D|2026||ADT^A01|ABC|P|2.5\r\rPID|1"))
        self.assertIsNone(handler._extract_control_id("MSH|^~\\&|A|B"))  # too few fields
        self.assertIsNone(handler._extract_control_id("PID|1|2"))  # not an MSH segment
        self.assertIsNone(handler._extract_control_id(""))

    @patch('hl7_server.size_limited_mllp_request_handler.logger')
    def test_transport_write_failure_on_ack_stops_connection_and_drops_buffered_frames(
        self, mock_logger: Mock
    ) -> None:
        handler = self._create_handler_instance(max_size=2000)

        msg1 = "MSH|^~\\&|APP|FAC|||20250101||ADT^A28|FAIL001|P|2.5"
        msg2 = "MSH|^~\\&|APP|FAC|||20250101||ADT^A31|FAIL002|P|2.5"

        coalesced_data = (
            self.start_block + msg1.encode('utf-8') + self.end_block + self.carriage_return +
            self.start_block + msg2.encode('utf-8') + self.end_block + self.carriage_return
        )

        handler.request.recv.side_effect = [coalesced_data, b'']

        handler._extract_hl7_message = Mock(side_effect=lambda raw: raw.strip('\x0b\x1c\r'))
        handler._route_message = Mock(return_value="ACK|FAIL001|P|2.5")
        handler.wfile.write.side_effect = BrokenPipeError("Broken pipe")

        handler.handle()

        # Only the first message was extracted and routed; second buffered frame was dropped
        self.assertEqual(handler._extract_hl7_message.call_count, 1)
        self.assertEqual(handler._route_message.call_count, 1)
        self.assertEqual(handler.wfile.write.call_count, 1)
        handler.request.close.assert_called_once()
        self.assertTrue(
            any("Broken pipe" in str(call) for call in mock_logger.debug.call_args_list)
        )

    @patch('hl7_server.size_limited_mllp_request_handler.logger')
    def test_transport_write_failure_on_fallback_nack_stops_connection_and_drops_buffered_frames(
        self, mock_logger: Mock
    ) -> None:
        handler = self._create_handler_instance(max_size=2000)

        msg1 = "MSH|^~\\&|APP|FAC|||20250101||ADT^A28|FAIL001|P|2.5"
        msg2 = "MSH|^~\\&|APP|FAC|||20250101||ADT^A31|FAIL002|P|2.5"

        coalesced_data = (
            self.start_block + msg1.encode('utf-8') + self.end_block + self.carriage_return +
            self.start_block + msg2.encode('utf-8') + self.end_block + self.carriage_return
        )

        handler.request.recv.side_effect = [coalesced_data, b'']

        handler._extract_hl7_message = Mock(side_effect=lambda raw: raw.strip('\x0b\x1c\r'))
        # Primary routing fails with an unexpected exception, triggering fallback NACK
        handler._route_message = Mock(side_effect=RuntimeError("Routing crashed"))
        # Writing fallback NACK fails with ConnectionResetError
        handler.wfile.write.side_effect = ConnectionResetError("Connection reset by peer")

        handler.handle()

        # Only the first message was routed; second buffered frame was dropped because response channel broke
        self.assertEqual(handler._extract_hl7_message.call_count, 1)
        self.assertEqual(handler._route_message.call_count, 1)
        self.assertEqual(handler.wfile.write.call_count, 1)
        handler.request.close.assert_called_once()
        self.assertTrue(
            any("Connection reset by peer" in str(call) for call in mock_logger.debug.call_args_list)
        )

    @patch('hl7_server.size_limited_mllp_request_handler.logger')
    def test_end_sequence_split_across_chunk_boundaries(self, mock_logger: Mock) -> None:
        """Verify offset-tracked find() catches \\x1c at the end of chunk N and \\r at the start of chunk N+1."""
        handler = self._create_handler_instance(max_size=1000)

        msg = "MSH|^~\\&|APP|FAC|||20250101||ADT^A28|SPLIT001|P|2.5"
        encoded = msg.encode("utf-8")
        complete_frame = self.start_block + encoded + self.end_block + self.carriage_return

        # Deliberately split \x1c and \r across consecutive recv() chunks
        handler.request.recv.side_effect = [
            self.start_block + encoded[:20],
            encoded[20:] + self.end_block,
            self.carriage_return,
            b"",
        ]
        handler._extract_hl7_message = Mock(return_value=msg)
        handler._route_message = Mock(return_value="ACK|SPLIT001|P|2.5")

        handler.handle()

        handler._extract_hl7_message.assert_called_once_with(complete_frame.decode("utf-8"))
        handler._route_message.assert_called_once_with(msg)
        handler.wfile.write.assert_called_once()
        handler.request.close.assert_called_once()

    @patch('hl7_server.size_limited_mllp_request_handler.logger')
    def test_exact_max_size_frame_with_split_end_sequence_accepted(self, mock_logger: Mock) -> None:
        """A frame whose total byte length equals max_message_size_bytes must succeed even if \\x1c|\\r is split."""
        msg = "MSH|^~\\&|APP|FAC|||20250101||ADT^A28|EXACT1|P|2.5"
        complete_frame = self.start_block + msg.encode("utf-8") + self.end_block + self.carriage_return
        exact_limit = len(complete_frame)

        handler = self._create_handler_instance(max_size=exact_limit)
        handler.request.recv.side_effect = [
            complete_frame[:-1],  # Ends with \x1c, 1 byte remaining
            complete_frame[-1:],  # Final \r brings len(buffer) == exact_limit
            b"",
        ]
        handler._extract_hl7_message = Mock(return_value=msg)
        handler._route_message = Mock(return_value="ACK|EXACT1|P|2.5")

        handler.handle()

        handler._extract_hl7_message.assert_called_once_with(complete_frame.decode("utf-8"))
        handler.wfile.write.assert_called_once()
        self.mock_event_logger.log_message_failed.assert_not_called()

    @patch('hl7_server.size_limited_mllp_request_handler.logger')
    def test_real_socket_chunk_cap_rejects_frame_one_byte_over_limit(self, mock_logger: Mock) -> None:
        """When recv honors remaining_space and reaches max_message_size without end_seq, reject immediately."""
        max_size = 2048
        handler = self._create_handler_instance(max_size=max_size)
        # 2049 bytes total (1 byte over max_size) with buffer_size = 1024
        stream = bytearray(self.start_block + (b"X" * (max_size - 2)) + self.end_block + self.carriage_return)

        def capped_recv(n: int) -> bytes:
            chunk = bytes(stream[:n])
            del stream[:n]
            return chunk

        handler.request.recv.side_effect = capped_recv

        handler.handle()

        self.mock_event_logger.log_message_failed.assert_called_once()
        handler.wfile.write.assert_called_once()
        self.assertIn("MSA|AE|", handler.wfile.write.call_args[0][0].decode("utf-8"))
        # Must not have read past max_size bytes (final \r byte left unread in stream)
        self.assertEqual(len(stream), 1)
        handler.request.close.assert_called_once()

    @patch('hl7_server.size_limited_mllp_request_handler.logger')
    def test_large_multi_chunk_frame_accumulates_intact_in_linear_time(self, mock_logger: Mock) -> None:
        """2 MB MLLP frame arriving in 8 KB chunks delivers exact payload without O(n^2) blowup."""
        total_size = 2 * 1024 * 1024
        prefix = b"\x0bMSH|^~\\&|APP|FAC|||20250101||ADT^A28|BIG001|P|2.5\rOBX|1|ED|"
        suffix = self.end_block + self.carriage_return
        full_frame = prefix + (b"A" * (total_size - len(prefix) - len(suffix))) + suffix

        chunks = [full_frame[i:i + 8192] for i in range(0, len(full_frame), 8192)] + [b""]
        handler = self._create_handler_instance(max_size=4 * 1024 * 1024)
        handler.request.recv.side_effect = chunks

        with patch.object(handler, "_process_complete_message") as mock_process:
            t0 = time.monotonic()
            handler.handle()
            elapsed = time.monotonic() - t0

        mock_process.assert_called_once()
        received_frame = mock_process.call_args[0][0]
        self.assertIsInstance(received_frame, bytes)
        self.assertEqual(len(received_frame), total_size)
        self.assertEqual(received_frame, full_frame)
        self.assertLess(elapsed, 1.0)

    def test_idle_selector_wakes_immediately_on_shutdown_with_zero_polling(self) -> None:
        """Real idle socket waits in a single selector.select() call and exits immediately on shutdown."""
        client_sock, server_sock = socket.socketpair()
        wakeup_r, wakeup_w = socket.socketpair()
        wakeup_r.setblocking(False)
        wakeup_w.setblocking(False)
        shutdown_event = threading.Event()

        select_calls = 0
        orig_select = selectors.DefaultSelector.select

        def counting_select(sel_self: selectors.DefaultSelector, timeout: float | None = None) -> list:
            nonlocal select_calls
            select_calls += 1
            return orig_select(sel_self, timeout=timeout)

        try:
            handler = self._create_handler_instance(max_size=1024)
            handler.server.timeout = 10
            handler.server.shutdown_event = shutdown_event
            handler.server.shutdown_wakeup_socket = wakeup_r
            handler.request = server_sock

            def trigger_shutdown() -> None:
                time.sleep(0.05)
                shutdown_event.set()
                wakeup_w.send(b"\x01")

            trigger = threading.Thread(target=trigger_shutdown, daemon=True)
            trigger.start()

            with patch.object(selectors.DefaultSelector, "select", counting_select):
                t0 = time.monotonic()
                handler.handle()
                elapsed = time.monotonic() - t0

            trigger.join(timeout=2.0)
            self.assertLess(elapsed, 1.0)
            self.assertEqual(select_calls, 1)
        finally:
            for s in (client_sock, server_sock, wakeup_r, wakeup_w):
                try:
                    s.close()
                except OSError:
                    pass

    def test_idle_selector_times_out_cleanly_without_polling(self) -> None:
        """Real idle socket hits idle timeout in one selector.select() call."""
        client_sock, server_sock = socket.socketpair()
        wakeup_r, wakeup_w = socket.socketpair()
        wakeup_r.setblocking(False)
        wakeup_w.setblocking(False)

        select_calls = 0
        orig_select = selectors.DefaultSelector.select

        def counting_select(sel_self: selectors.DefaultSelector, timeout: float | None = None) -> list:
            nonlocal select_calls
            select_calls += 1
            return orig_select(sel_self, timeout=timeout)

        try:
            handler = self._create_handler_instance(max_size=1024)
            handler.server.timeout = 0.05
            handler.server.shutdown_event = threading.Event()
            handler.server.shutdown_wakeup_socket = wakeup_r
            handler.request = server_sock

            with patch.object(selectors.DefaultSelector, "select", counting_select):
                t0 = time.monotonic()
                handler.handle()
                elapsed = time.monotonic() - t0

            self.assertGreaterEqual(elapsed, 0.04)
            self.assertLess(elapsed, 1.0)
            self.assertEqual(select_calls, 1)
        finally:
            for s in (client_sock, server_sock, wakeup_r, wakeup_w):
                try:
                    s.close()
                except OSError:
                    pass

    def test_idle_selector_skips_inter_message_crlf_and_processes_frame(self) -> None:
        """Real socket receiving leading CRLF keepalive bytes before a frame still processes the frame."""
        client_sock, server_sock = socket.socketpair()
        wakeup_r, wakeup_w = socket.socketpair()
        wakeup_r.setblocking(False)
        wakeup_w.setblocking(False)

        msg = "MSH|^~\\&|APP|FAC|||20250101||ADT^A28|CRLF001|P|2.5"
        framed = self.start_block + msg.encode("utf-8") + self.end_block + self.carriage_return

        try:
            handler = self._create_handler_instance(max_size=1024)
            handler.server.timeout = 5
            handler.server.shutdown_event = threading.Event()
            handler.server.shutdown_wakeup_socket = wakeup_r
            handler.request = server_sock
            handler._extract_hl7_message = Mock(return_value=msg)
            handler._route_message = Mock(return_value="ACK|CRLF001|P|2.5")

            def send_data() -> None:
                client_sock.sendall(b"\r\n\r\n")
                time.sleep(0.02)
                client_sock.sendall(framed)
                client_sock.shutdown(socket.SHUT_WR)

            sender = threading.Thread(target=send_data, daemon=True)
            sender.start()
            handler.handle()
            sender.join(timeout=2.0)

            handler._extract_hl7_message.assert_called_once_with(framed.decode("utf-8"))
            handler._route_message.assert_called_once_with(msg)
            handler.wfile.write.assert_called_once()
        finally:
            for s in (client_sock, server_sock, wakeup_r, wakeup_w):
                try:
                    s.close()
                except OSError:
                    pass

    def test_idle_selector_crlf_keepalives_refresh_deadline_past_single_timeout(self) -> None:
        """Periodic CRLF keepalives arriving faster than server_timeout must refresh the idle
        deadline so a subsequent MLLP frame still succeeds after cumulative wait > timeout."""
        client_sock, server_sock = socket.socketpair()
        wakeup_r, wakeup_w = socket.socketpair()
        wakeup_r.setblocking(False)
        wakeup_w.setblocking(False)

        msg = "MSH|^~\\&|APP|FAC|||20250101||ADT^A28|KEEP001|P|2.5"
        framed = self.start_block + msg.encode("utf-8") + self.end_block + self.carriage_return

        try:
            handler = self._create_handler_instance(max_size=1024)
            handler.server.timeout = 0.12
            handler.server.shutdown_event = threading.Event()
            handler.server.shutdown_wakeup_socket = wakeup_r
            handler.request = server_sock
            handler._extract_hl7_message = Mock(return_value=msg)
            handler._route_message = Mock(return_value="ACK|KEEP001|P|2.5")

            def send_keepalives_then_frame() -> None:
                # 4 keepalives * 0.05s = 0.20s cumulative wait (> 0.12s timeout), each within 0.12s
                for _ in range(4):
                    time.sleep(0.05)
                    client_sock.sendall(b"\r\n")
                time.sleep(0.05)
                client_sock.sendall(framed)
                client_sock.shutdown(socket.SHUT_WR)

            sender = threading.Thread(target=send_keepalives_then_frame, daemon=True)
            sender.start()
            handler.handle()
            sender.join(timeout=2.0)

            handler._extract_hl7_message.assert_called_once_with(framed.decode("utf-8"))
            handler._route_message.assert_called_once_with(msg)
            handler.wfile.write.assert_called_once()
        finally:
            for s in (client_sock, server_sock, wakeup_r, wakeup_w):
                try:
                    s.close()
                except OSError:
                    pass

    def test_already_set_shutdown_event_exits_immediately_without_recv(self) -> None:
        handler = self._create_handler_instance(max_size=1024)
        shutdown_event = threading.Event()
        shutdown_event.set()
        handler.server.shutdown_event = shutdown_event

        handler.handle()

        handler.request.recv.assert_not_called()
        handler.request.close.assert_called_once()


if __name__ == '__main__':
    unittest.main()
