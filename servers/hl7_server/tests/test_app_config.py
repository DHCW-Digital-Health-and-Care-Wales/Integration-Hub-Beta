import unittest
from typing import Dict, Optional
from unittest.mock import Mock, patch

from hl7_server.app_config import (
    DEFAULT_MAX_CONCURRENT_CONNECTIONS,
    DEFAULT_MAX_MESSAGE_SIZE_BYTES,
    DEFAULT_MLLP_TIMEOUT_SECONDS,
    AppConfig,
)


class TestAppConfig(unittest.TestCase):
    @patch("hl7_server.app_config.os.getenv")
    def test_read_env_config_returns_config_with_defaults(self, mock_getenv: Mock) -> None:
        def getenv_side_effect(name: str) -> Optional[str]:
            values: Dict[str, str] = {
                "SERVICE_BUS_CONNECTION_STRING": "conn_str",
                "EGRESS_QUEUE_NAME": "egress_queue",
                "EGRESS_SESSION_ID": "test-session",
                "SERVICE_BUS_NAMESPACE": "namespace",
                "MESSAGE_STORE_QUEUE_NAME": "messagestore-queue",
                "WORKFLOW_ID": "test-workflow",
                "MICROSERVICE_ID": "test-microservice",
                "HEALTH_BOARD": "test-health-board",
                "PEER_SERVICE": "test-service",
                "HL7_VERSION": "2.5.1",
                "SENDING_APP": "test_app",
                "HEALTH_CHECK_HOST": "localhost",
                "HEALTH_CHECK_PORT": "8080",
                "HL7_VALIDATION_FLOW": "test_flow",
                "HL7_VALIDATION_STANDARD": "2.5",
                # MAX_MESSAGE_SIZE_BYTES intentionally omitted to test default
            }
            return values.get(name)

        mock_getenv.side_effect = getenv_side_effect

        config = AppConfig.read_env_config()

        self.assertEqual(config.connection_string, "conn_str")
        self.assertEqual(config.egress_queue_name, "egress_queue")
        self.assertEqual(config.egress_session_id, "test-session")
        self.assertEqual(config.service_bus_namespace, "namespace")
        self.assertEqual(config.message_store_queue_name, "messagestore-queue")
        self.assertEqual(config.workflow_id, "test-workflow")
        self.assertEqual(config.microservice_id, "test-microservice")
        self.assertEqual(config.hl7_version, "2.5.1")
        self.assertEqual(config.sending_app, "test_app")
        self.assertEqual(config.health_check_hostname, "localhost")
        self.assertEqual(config.health_check_port, 8080)
        self.assertEqual(config.hl7_validation_flow, "test_flow")
        self.assertEqual(config.hl7_validation_standard, "2.5")

        # Verify default message size, MLLP timeout, and concurrency cap are applied when not configured
        self.assertEqual(config.max_message_size_bytes, DEFAULT_MAX_MESSAGE_SIZE_BYTES)
        self.assertEqual(config.mllp_timeout_seconds, DEFAULT_MLLP_TIMEOUT_SECONDS)
        self.assertEqual(config.max_concurrent_connections, DEFAULT_MAX_CONCURRENT_CONNECTIONS)

    @patch("hl7_server.app_config.os.getenv")
    def test_read_env_config_with_custom_message_size(self, mock_getenv: Mock) -> None:
        def getenv_side_effect(name: str) -> Optional[str]:
            values: Dict[str, str] = {
                "EGRESS_QUEUE_NAME": "egress_queue",
                "EGRESS_SESSION_ID": "test-session",
                "MESSAGE_STORE_QUEUE_NAME": "messagestore-queue",
                "WORKFLOW_ID": "test-workflow",
                "MICROSERVICE_ID": "test-microservice",
                "HEALTH_BOARD": "test-health-board",
                "PEER_SERVICE": "test-service",
                "MAX_MESSAGE_SIZE_BYTES": "2097152",  # 2MB custom size
            }
            return values.get(name)

        mock_getenv.side_effect = getenv_side_effect

        config = AppConfig.read_env_config()
        self.assertEqual(config.max_message_size_bytes, 2097152)

    @patch("hl7_server.app_config.os.getenv")
    def test_read_env_config_service_bus_limit_exceeded_raises_error(self, mock_getenv: Mock) -> None:
        def getenv_side_effect(name: str) -> Optional[str]:
            values: Dict[str, str] = {
                "EGRESS_QUEUE_NAME": "egress_queue",
                "EGRESS_SESSION_ID": "test-session",
                "MESSAGE_STORE_QUEUE_NAME": "messagestore-queue",
                "WORKFLOW_ID": "test-workflow",
                "MICROSERVICE_ID": "test-microservice",
                "HEALTH_BOARD": "test-health-board",
                "PEER_SERVICE": "test-service",
                "MAX_MESSAGE_SIZE_BYTES": "104857601",  # 1 byte over 100MB limit
            }
            return values.get(name)

        mock_getenv.side_effect = getenv_side_effect

        with self.assertRaises(ValueError) as context:
            AppConfig.read_env_config()

        error_message = str(context.exception)
        self.assertIn("exceeds Azure Service Bus Premium tier limit", error_message)
        self.assertIn("104857600 bytes", error_message)
        self.assertIn("100.0MB", error_message)

    @patch("hl7_server.app_config.os.getenv")
    def test_read_env_config_exactly_at_service_bus_limit(self, mock_getenv: Mock) -> None:
        def getenv_side_effect(name: str) -> Optional[str]:
            values: Dict[str, str] = {
                "EGRESS_QUEUE_NAME": "egress_queue",
                "EGRESS_SESSION_ID": "test-session",
                "MESSAGE_STORE_QUEUE_NAME": "messagestore-queue",
                "WORKFLOW_ID": "test-workflow",
                "MICROSERVICE_ID": "test-microservice",
                "HEALTH_BOARD": "test-health-board",
                "PEER_SERVICE": "test-service",
                "MAX_MESSAGE_SIZE_BYTES": "104857600",  # Exactly 100MB
            }
            return values.get(name)

        mock_getenv.side_effect = getenv_side_effect

        config = AppConfig.read_env_config()
        self.assertEqual(config.max_message_size_bytes, 104857600)

    @patch("hl7_server.app_config.os.getenv")
    def test_read_env_config_missing_required_field_raises_runtime_error(self, mock_getenv: Mock) -> None:
        def getenv_side_effect(name: str) -> Optional[str]:
            values: Dict[str, str] = {
                "EGRESS_QUEUE_NAME": "egress_queue",
                "EGRESS_SESSION_ID": "test-session",
                # WORKFLOW_ID intentionally omitted — should raise RuntimeError
                "MICROSERVICE_ID": "test-microservice",
                "HEALTH_BOARD": "test-health-board",
                "PEER_SERVICE": "test-service",
            }
            return values.get(name)

        mock_getenv.side_effect = getenv_side_effect

        with self.assertRaises(RuntimeError) as context:
            AppConfig.read_env_config()

        self.assertIn("WORKFLOW_ID", str(context.exception))

    @patch("hl7_server.app_config.os.getenv")
    def test_read_env_config_message_store_queue_name_optional_when_unset(self, mock_getenv: Mock) -> None:
        def getenv_side_effect(name: str) -> Optional[str]:
            values: Dict[str, str] = {
                "EGRESS_QUEUE_NAME": "egress_queue",
                "EGRESS_SESSION_ID": "test-session",
                # MESSAGE_STORE_QUEUE_NAME omitted — should be optional regardless of MESSAGE_STORE_ENABLED
                "WORKFLOW_ID": "test-workflow",
                "MICROSERVICE_ID": "test-microservice",
                "HEALTH_BOARD": "test-health-board",
                "PEER_SERVICE": "test-service",
            }
            return values.get(name)

        mock_getenv.side_effect = getenv_side_effect

        config = AppConfig.read_env_config()

        self.assertIsNone(config.message_store_queue_name)

    @patch("hl7_server.app_config.os.getenv")
    def test_read_env_config_message_store_queue_name_optional_when_disabled(self, mock_getenv: Mock) -> None:
        def getenv_side_effect(name: str) -> Optional[str]:
            values: Dict[str, str] = {
                "EGRESS_QUEUE_NAME": "egress_queue",
                "EGRESS_SESSION_ID": "test-session",
                "MESSAGE_STORE_ENABLED": "false",
                # MESSAGE_STORE_QUEUE_NAME intentionally omitted — should be optional when store is disabled
                "WORKFLOW_ID": "test-workflow",
                "MICROSERVICE_ID": "test-microservice",
                "HEALTH_BOARD": "test-health-board",
                "PEER_SERVICE": "test-service",
            }
            return values.get(name)

        mock_getenv.side_effect = getenv_side_effect

        config = AppConfig.read_env_config()

        self.assertIsNone(config.message_store_queue_name)

    @patch("hl7_server.app_config.os.getenv")
    def test_read_env_config_handles_none_optional_fields(self, mock_getenv: Mock) -> None:
        def getenv_side_effect(name: str) -> Optional[str]:
            required_values: Dict[str, str] = {
                "EGRESS_QUEUE_NAME": "egress_queue",
                "EGRESS_SESSION_ID": "test-session",
                "MESSAGE_STORE_QUEUE_NAME": "messagestore-queue",
                "WORKFLOW_ID": "test-workflow",
                "MICROSERVICE_ID": "test-microservice",
                "HEALTH_BOARD": "test-health-board",
                "PEER_SERVICE": "test-service",
            }
            return required_values.get(name)  # Returns None for optional fields

        mock_getenv.side_effect = getenv_side_effect

        config = AppConfig.read_env_config()

        # Verify required fields are loaded
        self.assertEqual(config.egress_queue_name, "egress_queue")
        self.assertEqual(config.egress_session_id, "test-session")
        self.assertEqual(config.message_store_queue_name, "messagestore-queue")
        self.assertEqual(config.workflow_id, "test-workflow")
        self.assertEqual(config.microservice_id, "test-microservice")

        # Verify optional fields default to None
        self.assertIsNone(config.connection_string)
        self.assertIsNone(config.service_bus_namespace)
        self.assertIsNone(config.hl7_version)
        self.assertIsNone(config.sending_app)
        self.assertIsNone(config.health_check_hostname)
        self.assertIsNone(config.health_check_port)
        self.assertIsNone(config.hl7_validation_flow)
        self.assertIsNone(config.hl7_validation_standard)

        # Verify message size uses default when not configured
        self.assertEqual(config.max_message_size_bytes, DEFAULT_MAX_MESSAGE_SIZE_BYTES)
        self.assertEqual(config.mllp_timeout_seconds, DEFAULT_MLLP_TIMEOUT_SECONDS)

    @patch("hl7_server.app_config.os.getenv")
    def test_read_env_config_with_custom_mllp_timeout(self, mock_getenv: Mock) -> None:
        def getenv_side_effect(name: str) -> Optional[str]:
            values: Dict[str, str] = {
                "EGRESS_QUEUE_NAME": "egress_queue",
                "EGRESS_SESSION_ID": "test-session",
                "WORKFLOW_ID": "test-workflow",
                "MICROSERVICE_ID": "test-microservice",
                "HEALTH_BOARD": "test-health-board",
                "PEER_SERVICE": "test-service",
                "MLLP_TIMEOUT_SECONDS": "45",
            }
            return values.get(name)

        mock_getenv.side_effect = getenv_side_effect

        config = AppConfig.read_env_config()
        self.assertEqual(config.mllp_timeout_seconds, 45)

    @patch("hl7_server.app_config.os.getenv")
    def test_read_env_config_with_invalid_mllp_timeout_uses_default(self, mock_getenv: Mock) -> None:
        def getenv_side_effect(name: str) -> Optional[str]:
            values: Dict[str, str] = {
                "EGRESS_QUEUE_NAME": "egress_queue",
                "EGRESS_SESSION_ID": "test-session",
                "WORKFLOW_ID": "test-workflow",
                "MICROSERVICE_ID": "test-microservice",
                "HEALTH_BOARD": "test-health-board",
                "PEER_SERVICE": "test-service",
                "MLLP_TIMEOUT_SECONDS": "0",
            }
            return values.get(name)

        mock_getenv.side_effect = getenv_side_effect

        config = AppConfig.read_env_config()
        self.assertEqual(config.mllp_timeout_seconds, DEFAULT_MLLP_TIMEOUT_SECONDS)

    @patch("hl7_server.app_config.os.getenv")
    def test_read_env_config_with_custom_max_concurrent_connections(self, mock_getenv: Mock) -> None:
        def getenv_side_effect(name: str) -> Optional[str]:
            values: Dict[str, str] = {
                "EGRESS_QUEUE_NAME": "egress_queue",
                "EGRESS_SESSION_ID": "test-session",
                "WORKFLOW_ID": "test-workflow",
                "MICROSERVICE_ID": "test-microservice",
                "HEALTH_BOARD": "test-health-board",
                "PEER_SERVICE": "test-service",
                "MAX_CONCURRENT_CONNECTIONS": "16",
            }
            return values.get(name)

        mock_getenv.side_effect = getenv_side_effect

        config = AppConfig.read_env_config()
        self.assertEqual(config.max_concurrent_connections, 16)

    @patch("hl7_server.app_config.os.getenv")
    def test_read_env_config_with_invalid_max_concurrent_connections_uses_default(self, mock_getenv: Mock) -> None:
        def getenv_side_effect(name: str) -> Optional[str]:
            values: Dict[str, str] = {
                "EGRESS_QUEUE_NAME": "egress_queue",
                "EGRESS_SESSION_ID": "test-session",
                "WORKFLOW_ID": "test-workflow",
                "MICROSERVICE_ID": "test-microservice",
                "HEALTH_BOARD": "test-health-board",
                "PEER_SERVICE": "test-service",
                "MAX_CONCURRENT_CONNECTIONS": "0",
            }
            return values.get(name)

        mock_getenv.side_effect = getenv_side_effect

        config = AppConfig.read_env_config()
        self.assertEqual(config.max_concurrent_connections, DEFAULT_MAX_CONCURRENT_CONNECTIONS)


if __name__ == "__main__":
    unittest.main()
