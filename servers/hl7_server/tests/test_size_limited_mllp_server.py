import socket
import threading
import time
import unittest
from typing import Any, Dict, Tuple
from unittest.mock import Mock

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
            event_logger=self.mock_event_logger
        )
        self.addCleanup(server.server_close)

        self.assertEqual(server.max_message_size_bytes, test_size_limit)
        self.assertEqual(server.event_logger, self.mock_event_logger)
        self.assertIsNotNone(server.shutdown_wakeup_socket)

    def test_shutdown_wakes_idle_persistent_connections_immediately(self) -> None:
        server = SizeLimitedMLLPServer(
            self.test_host,
            0,
            self.test_handlers,
            max_message_size_bytes=1024 * 1024,
            event_logger=self.mock_event_logger,
            timeout=30,
        )
        port = server.server_address[1]
        server_thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
        server_thread.start()

        clients = [socket.create_connection((self.test_host, port)) for _ in range(4)]
        try:
            time.sleep(0.1)  # Allow all handler threads to enter idle selector wait
            t0 = time.monotonic()
            server.shutdown()
            server.server_close()
            server_thread.join(timeout=2.0)
            elapsed = time.monotonic() - t0

            self.assertFalse(server_thread.is_alive())
            # Must exit promptly instead of blocking for the 30-second socket timeout
            self.assertLess(elapsed, 2.0)
            self.assertIsNone(server.shutdown_wakeup_socket)
        finally:
            for c in clients:
                try:
                    c.close()
                except OSError:
                    pass

    def test_server_close_is_idempotent_and_closes_wakeup_sockets(self) -> None:
        server = SizeLimitedMLLPServer(
            self.test_host,
            0,
            self.test_handlers,
            max_message_size_bytes=65536,
            event_logger=self.mock_event_logger,
        )
        wakeup_sock = server.shutdown_wakeup_socket
        self.assertIsNotNone(wakeup_sock)
        assert wakeup_sock is not None
        self.assertGreaterEqual(wakeup_sock.fileno(), 0)

        server.server_close()
        self.assertIsNone(server.shutdown_wakeup_socket)
        self.assertEqual(wakeup_sock.fileno(), -1)

        # Second close must be a safe no-op
        server.server_close()


if __name__ == '__main__':
    unittest.main()
