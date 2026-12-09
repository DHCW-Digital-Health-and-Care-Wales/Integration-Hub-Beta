import unittest
from typing import Any, Dict, Tuple
from unittest.mock import Mock, patch

from event_logger_lib.event_logger import EventLogger

from hl7_server.generic_handler import GenericHandler
from hl7_server.hl7_validator import HL7Validator
from hl7_server.size_limited_mllp_server import SizeLimitedMLLPServer


class TestSizeLimitedMLLPServer(unittest.TestCase):

    def setUp(self) -> None:
        self.mock_sender_client = Mock()
        self.mock_event_logger = Mock(spec=EventLogger)
        self.mock_validator = Mock(spec=HL7Validator)
        self.test_host = "127.0.0.1"
        self.test_port = 0

        self.test_handlers: Dict[str, Tuple[Any, ...]] = {
            "ADT^A31^ADT_A05": (
                GenericHandler,
                self.mock_sender_client,
                self.mock_event_logger,
                self.mock_validator,
                "test_flow"
            ),
        }

    def test_server_initializes_with_provided_message_size_limit(self) -> None:
        test_size_limit = 512000  # 500KB for testing

        server = SizeLimitedMLLPServer(
            self.test_host,
            self.test_port,
            self.test_handlers,
            max_message_size_bytes=test_size_limit,
            event_logger=self.mock_event_logger,
            max_concurrent_connections=12,
        )
        try:
            self.assertEqual(server.max_message_size_bytes, test_size_limit)
            self.assertEqual(server.event_logger, self.mock_event_logger)
            self.assertEqual(server.max_concurrent_connections, 12)
            self.assertFalse(server.shutdown_event.is_set())
        finally:
            server.server_close()

    def test_server_rejects_connection_when_concurrency_cap_reached(self) -> None:
        server = SizeLimitedMLLPServer(
            self.test_host,
            self.test_port,
            self.test_handlers,
            max_message_size_bytes=512000,
            event_logger=self.mock_event_logger,
            max_concurrent_connections=1,
        )
        try:
            # Consume the single allowed connection slot
            self.assertTrue(server._connection_semaphore.acquire(blocking=False))
            mock_request = Mock()
            with patch.object(server, "shutdown_request") as mock_shutdown_request:
                server.process_request(mock_request, ("127.0.0.1", 12345))
                mock_shutdown_request.assert_called_once_with(mock_request)

            # Releasing via process_request_thread restores capacity
            with patch("hl7apy.mllp.MLLPServer.process_request_thread") as mock_super_thread:
                server.process_request_thread(mock_request, ("127.0.0.1", 12345))
                mock_super_thread.assert_called_once_with(mock_request, ("127.0.0.1", 12345))
            self.assertTrue(server._connection_semaphore.acquire(blocking=False))
            server._connection_semaphore.release()
        finally:
            server.server_close()

    def test_shutdown_sets_shutdown_event(self) -> None:
        server = SizeLimitedMLLPServer(
            self.test_host,
            self.test_port,
            self.test_handlers,
            max_message_size_bytes=512000,
            event_logger=self.mock_event_logger,
        )
        try:
            with patch("hl7apy.mllp.MLLPServer.shutdown") as mock_super_shutdown:
                server.shutdown()
                self.assertTrue(server.shutdown_event.is_set())
                mock_super_shutdown.assert_called_once()
        finally:
            server.server_close()


if __name__ == '__main__':
    unittest.main()
