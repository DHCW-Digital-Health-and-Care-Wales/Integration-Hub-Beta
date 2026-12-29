import os
import signal
import unittest
from typing import Dict
from unittest.mock import MagicMock, patch

from hl7_server.hl7_server_application import Hl7ServerApplication
from hl7_server.size_limited_mllp_server import SizeLimitedMLLPServer

ENV_VARS_QUEUE: Dict[str, str] = {
    "HOST": "127.0.0.1",
    "PORT": "2576",
    "EGRESS_QUEUE_NAME": "egress_queue",
    "EGRESS_SESSION_ID": "test-session",
    "SERVICE_BUS_CONNECTION_STRING": "Endpoint=sb://localhost",
    "MESSAGE_STORE_QUEUE_NAME": "messagestore-queue",
    "WORKFLOW_ID": "test-workflow",
    "MICROSERVICE_ID": "test-service",
    "HEALTH_BOARD": "test-health-board",
    "PEER_SERVICE": "test-service",
    "HEALTH_CHECK_HOST": "127.0.0.1",
    "HEALTH_CHECK_PORT": "9000",
}

ENV_VARS_TOPIC: Dict[str, str] = {
    "HOST": "127.0.0.1",
    "PORT": "2576",
    "EGRESS_TOPIC_NAME": "egress_topic",
    "EGRESS_SESSION_ID": "egress_session",
    "SERVICE_BUS_CONNECTION_STRING": "Endpoint=sb://localhost",
    "MESSAGE_STORE_QUEUE_NAME": "messagestore-queue",
    "WORKFLOW_ID": "test-workflow",
    "MICROSERVICE_ID": "test-service",
    "HEALTH_BOARD": "test-health-board",
    "PEER_SERVICE": "test-service",
    "HEALTH_CHECK_HOST": "127.0.0.1",
    "HEALTH_CHECK_PORT": "9000",
}


@patch.dict(os.environ, ENV_VARS_QUEUE)
@patch("hl7_server.hl7_server_application.TCPHealthCheckServer")
@patch("hl7_server.hl7_server_application.SizeLimitedMLLPServer")
@patch("hl7_server.hl7_server_application.ServiceBusClientFactory")
@patch("hl7_server.hl7_server_application.threading.Thread")
class TestHl7ServerApplicationQueue(unittest.TestCase):
    def setUp(self) -> None:
        self.app = Hl7ServerApplication()

    def _setup_mocks(
        self, mock_thread: MagicMock, mock_mllp_server: SizeLimitedMLLPServer, mock_health_check: MagicMock
    ) -> tuple[MagicMock, MagicMock, MagicMock]:
        mock_server_instance = MagicMock()
        mock_thread_instance = MagicMock()
        mock_health_instance = MagicMock()
        mock_mllp_server.return_value = mock_server_instance
        mock_thread.return_value = mock_thread_instance
        mock_health_check.return_value = mock_health_instance
        return mock_server_instance, mock_thread_instance, mock_health_instance

    def _assert_shutdown(self, server: MagicMock, thread: MagicMock, health_check: MagicMock) -> None:
        server.shutdown.assert_called_once()
        server.server_close.assert_called_once()
        thread.join.assert_called_once()
        health_check.stop.assert_called_once()

    def test_server_initialization_and_shutdown(
        self,
        mock_thread: MagicMock,
        mock_factory: MagicMock,
        mock_mllp_server: SizeLimitedMLLPServer,
        mock_health_check: MagicMock,
    ) -> None:
        server, thread, health_check = self._setup_mocks(mock_thread, mock_mllp_server, mock_health_check)

        self.app.start_server()
        self.app.stop_server()

        self._assert_shutdown(server, thread, health_check)
        self.assertIsNotNone(self.app.message_store_client)

    def test_signal_handler_shutdown(
        self,
        mock_thread: MagicMock,
        mock_factory: MagicMock,
        mock_mllp_server: SizeLimitedMLLPServer,
        mock_health_check: MagicMock,
    ) -> None:
        server, thread, health_check = self._setup_mocks(mock_thread, mock_mllp_server, mock_health_check)

        self.app.start_server()
        self.app._signal_handler(signal.SIGINT, None)

        self._assert_shutdown(server, thread, health_check)

    def test_server_exception_handling(
        self,
        mock_thread: MagicMock,
        mock_factory: MagicMock,
        mock_mllp_server: SizeLimitedMLLPServer,
        mock_health_check: MagicMock,
    ) -> None:
        server, thread, health_check = self._setup_mocks(mock_thread, mock_mllp_server, mock_health_check)
        thread.start.side_effect = RuntimeError("Simulated server error")

        with self.assertRaises(RuntimeError):
            self.app.start_server()

        server.shutdown.assert_called_once()
        server.server_close.assert_called_once()
        thread.join.assert_called_once()
        health_check.stop.assert_called_once()

    def test_health_check_initialization(
        self,
        mock_thread: MagicMock,
        mock_factory: MagicMock,
        mock_mllp_server: SizeLimitedMLLPServer,
        mock_health_check: MagicMock,
    ) -> None:
        server, thread, health_check = self._setup_mocks(mock_thread, mock_mllp_server, mock_health_check)

        self.app.start_server()

        mock_health_check.assert_called_once_with("127.0.0.1", 9000)
        health_check.start.assert_called_once()

        self.app.stop_server()
        self._assert_shutdown(server, thread, health_check)

    def test_creates_queue_sender_client(
        self,
        mock_thread: MagicMock,
        mock_factory: MagicMock,
        mock_mllp_server: SizeLimitedMLLPServer,
        mock_health_check: MagicMock,
    ) -> None:
        server, thread, health_check = self._setup_mocks(mock_thread, mock_mllp_server, mock_health_check)
        mock_factory_instance = mock_factory.return_value

        self.app.start_server()

        mock_factory_instance.create_queue_sender_client.assert_called_once_with("egress_queue", "test-session")
        mock_factory_instance.create_message_store_client.assert_called_once_with(
            "messagestore-queue", "test-service", "test-service"
        )
        mock_factory_instance.create_topic_sender_client.assert_not_called()

        self.app.stop_server()

        self._assert_shutdown(server, thread, health_check)

    def test_stop_server_drains_mllp_before_closing_service_bus_clients(
        self,
        mock_thread: MagicMock,
        mock_factory: MagicMock,
        mock_mllp_server: SizeLimitedMLLPServer,
        mock_health_check: MagicMock,
    ) -> None:
        server, thread, health_check = self._setup_mocks(mock_thread, mock_mllp_server, mock_health_check)
        call_order: list[str] = []
        health_check.stop.side_effect = lambda: call_order.append("health_stop")
        server.shutdown.side_effect = lambda: call_order.append("mllp_shutdown")
        server.server_close.side_effect = lambda: call_order.append("mllp_close")
        thread.join.side_effect = lambda: call_order.append("mllp_join")
        mock_factory.return_value.create_queue_sender_client.return_value.close.side_effect = (
            lambda: call_order.append("sender_close")
        )
        mock_factory.return_value.create_message_store_client.return_value.close.side_effect = (
            lambda: call_order.append("store_close")
        )

        self.app.start_server()
        self.app.stop_server()
        # Calling stop_server a second time must be a safe no-op.
        self.app.stop_server()

        self.assertEqual(
            call_order,
            ["health_stop", "mllp_shutdown", "mllp_close", "mllp_join", "sender_close", "store_close"],
        )

    def test_unexpected_mllp_exit_marks_health_check_unhealthy(
        self,
        mock_thread: MagicMock,
        mock_factory: MagicMock,
        mock_mllp_server: SizeLimitedMLLPServer,
        mock_health_check: MagicMock,
    ) -> None:
        server, _, health_check = self._setup_mocks(mock_thread, mock_mllp_server, mock_health_check)
        server.serve_forever.side_effect = RuntimeError("Socket loop crashed")

        self.app.start_server()
        self.app._run_mllp_server()

        server.shutdown_event.set.assert_called_once()
        server.server_close.assert_called_once()
        health_check.mark_unhealthy.assert_called_once()

    def test_listener_failure_during_startup_does_not_start_health_check(
        self,
        mock_thread: MagicMock,
        mock_factory: MagicMock,
        mock_mllp_server: SizeLimitedMLLPServer,
        mock_health_check: MagicMock,
    ) -> None:
        server, thread, health_check = self._setup_mocks(mock_thread, mock_mllp_server, mock_health_check)
        server.serve_forever.side_effect = RuntimeError("Immediate listener failure")
        # Simulate the listener thread failing before start_server() reaches health_check_server.start().
        thread.start.side_effect = self.app._run_mllp_server

        with self.assertRaises(RuntimeError):
            self.app.start_server()

        health_check.start.assert_not_called()
        health_check.mark_unhealthy.assert_called_once()
        server.shutdown_event.set.assert_called_once()
        server.server_close.assert_called()

    def test_graceful_mllp_exit_does_not_mark_health_check_unhealthy(
        self,
        mock_thread: MagicMock,
        mock_factory: MagicMock,
        mock_mllp_server: SizeLimitedMLLPServer,
        mock_health_check: MagicMock,
    ) -> None:
        server, _, health_check = self._setup_mocks(mock_thread, mock_mllp_server, mock_health_check)
        server.serve_forever.side_effect = self.app._stopping.set

        self.app.start_server()
        self.app._run_mllp_server()

        health_check.mark_unhealthy.assert_not_called()
        server.shutdown_event.set.assert_not_called()
        server.server_close.assert_not_called()


@patch.dict(os.environ, ENV_VARS_TOPIC)
@patch("hl7_server.hl7_server_application.TCPHealthCheckServer")
@patch("hl7_server.hl7_server_application.SizeLimitedMLLPServer")
@patch("hl7_server.hl7_server_application.ServiceBusClientFactory")
@patch("hl7_server.hl7_server_application.threading.Thread")
class TestHl7ServerApplicationTopic(unittest.TestCase):
    def setUp(self) -> None:
        self.app = Hl7ServerApplication()

    def _setup_mocks(
        self, mock_thread: MagicMock, mock_mllp_server: SizeLimitedMLLPServer, mock_health_check: MagicMock
    ) -> tuple[MagicMock, MagicMock, MagicMock]:
        mock_server_instance = MagicMock()
        mock_thread_instance = MagicMock()
        mock_health_instance = MagicMock()
        mock_mllp_server.return_value = mock_server_instance
        mock_thread.return_value = mock_thread_instance
        mock_health_check.return_value = mock_health_instance
        return mock_server_instance, mock_thread_instance, mock_health_instance

    def _assert_shutdown(self, server: MagicMock, thread: MagicMock, health_check: MagicMock) -> None:
        server.shutdown.assert_called_once()
        server.server_close.assert_called_once()
        thread.join.assert_called_once()
        health_check.stop.assert_called_once()

    def test_creates_topic_sender_client(
        self,
        mock_thread: MagicMock,
        mock_factory: MagicMock,
        mock_mllp_server: SizeLimitedMLLPServer,
        mock_health_check: MagicMock,
    ) -> None:
        server, thread, health_check = self._setup_mocks(mock_thread, mock_mllp_server, mock_health_check)
        mock_factory_instance = mock_factory.return_value

        self.app.start_server()

        mock_factory_instance.create_topic_sender_client.assert_called_once_with("egress_topic", "egress_session")
        mock_factory_instance.create_queue_sender_client.assert_not_called()
        mock_factory_instance.create_message_store_client.assert_called_once_with(
            "messagestore-queue", "test-service", "test-service"
        )

        self.app.stop_server()

        self._assert_shutdown(server, thread, health_check)


class TestHl7ServerApplicationWarmup(unittest.TestCase):
    def setUp(self) -> None:
        self.app = Hl7ServerApplication()

    @patch.dict(os.environ, {**ENV_VARS_TOPIC, "HL7_VALIDATION_FLOW": "wds"})
    @patch("hl7_server.hl7_server_application.warmup_flow_schemas", return_value=["ADT_A05", "ADT_A39"])
    @patch("hl7_server.hl7_server_application.TCPHealthCheckServer")
    @patch("hl7_server.hl7_server_application.SizeLimitedMLLPServer")
    @patch("hl7_server.hl7_server_application.ServiceBusClientFactory")
    @patch("hl7_server.hl7_server_application.threading.Thread")
    def test_warmup_runs_before_mllp_server_and_health_check(
        self,
        mock_thread: MagicMock,
        mock_factory: MagicMock,
        mock_mllp_server: MagicMock,
        mock_health_check: MagicMock,
        mock_warmup_schemas: MagicMock,
    ) -> None:
        call_order: list[str] = []

        def record_schemas(flow: str) -> list[str]:
            call_order.append(f"schemas:{flow}")
            return ["ADT_A05"]

        def record_mllp(*args: object, **kwargs: object) -> MagicMock:
            call_order.append("mllp")
            return MagicMock()

        mock_warmup_schemas.side_effect = record_schemas
        mock_sender = mock_factory.return_value.create_topic_sender_client.return_value
        mock_store = mock_factory.return_value.create_message_store_client.return_value
        mock_sender.warmup.side_effect = lambda: call_order.append("sender")
        mock_store.warmup.side_effect = lambda: call_order.append("store")
        mock_mllp_server.side_effect = record_mllp
        mock_health_check.return_value.start.side_effect = lambda: call_order.append("health")

        self.app.start_server()
        self.app.stop_server()

        mock_warmup_schemas.assert_called_once_with("wds")
        mock_sender.warmup.assert_called_once_with()
        mock_store.warmup.assert_called_once_with()
        self.assertEqual(call_order[0], "schemas:wds")
        self.assertEqual(set(call_order[1:3]), {"sender", "store"})
        self.assertEqual(call_order[3:], ["mllp", "health"])

    @patch.dict(os.environ, ENV_VARS_TOPIC, clear=False)
    @patch("hl7_server.hl7_server_application.warmup_flow_schemas")
    @patch("hl7_server.hl7_server_application.TCPHealthCheckServer")
    @patch("hl7_server.hl7_server_application.SizeLimitedMLLPServer")
    @patch("hl7_server.hl7_server_application.ServiceBusClientFactory")
    @patch("hl7_server.hl7_server_application.threading.Thread")
    def test_warmup_skips_schemas_when_flow_unset(
        self,
        mock_thread: MagicMock,
        mock_factory: MagicMock,
        mock_mllp_server: MagicMock,
        mock_health_check: MagicMock,
        mock_warmup_schemas: MagicMock,
    ) -> None:
        with patch.dict(os.environ, {"HL7_VALIDATION_FLOW": ""}, clear=False):
            self.app.start_server()
            self.app.stop_server()

        mock_warmup_schemas.assert_not_called()
        mock_factory.return_value.create_topic_sender_client.return_value.warmup.assert_called_once_with()

    @patch.dict(os.environ, {**ENV_VARS_TOPIC, "HL7_VALIDATION_FLOW": "wds"})
    @patch("hl7_server.hl7_server_application.warmup_flow_schemas", side_effect=RuntimeError("schema failure"))
    @patch("hl7_server.hl7_server_application.TCPHealthCheckServer")
    @patch("hl7_server.hl7_server_application.SizeLimitedMLLPServer")
    @patch("hl7_server.hl7_server_application.ServiceBusClientFactory")
    @patch("hl7_server.hl7_server_application.threading.Thread")
    def test_schema_warmup_error_does_not_abort_startup(
        self,
        mock_thread: MagicMock,
        mock_factory: MagicMock,
        mock_mllp_server: MagicMock,
        mock_health_check: MagicMock,
        mock_warmup_schemas: MagicMock,
    ) -> None:
        self.app.start_server()
        self.app.stop_server()

        mock_mllp_server.assert_called_once()
        mock_health_check.return_value.start.assert_called_once()
