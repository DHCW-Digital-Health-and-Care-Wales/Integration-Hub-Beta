import os
import unittest
from unittest.mock import patch

from soap_sender.app_config import AppConfig


def _base_env(**overrides: str) -> dict[str, str]:
    env = {
        "SERVICE_BUS_CONNECTION_STRING": "Endpoint=sb://test.servicebus.windows.net/;SharedAccessKeyName=Root;SharedAccessKey=abc",
        "SOAP_ENDPOINT_URL": "http://localhost:8080/soap",
        "WORKFLOW_ID": "test-workflow",
        "MICROSERVICE_ID": "soap-sender",
        "HEALTH_BOARD": "BCU",
        "PEER_SERVICE": "WIS",
    }
    env.update(overrides)
    return env


class TestAppConfig(unittest.TestCase):
    def test_reads_queue_ingress_config_without_session(self) -> None:
        env = _base_env(INGRESS_QUEUE_NAME="wis-soap-ingress")

        with patch.dict(os.environ, env, clear=True):
            config = AppConfig.read_env_config()

        self.assertEqual(config.ingress_queue_name, "wis-soap-ingress")
        self.assertIsNone(config.ingress_topic_name)
        self.assertIsNone(config.ingress_subscription_name)
        self.assertIsNone(config.ingress_session_id)
        self.assertFalse(config.ingress_accept_any_session)

    def test_reads_queue_ingress_config_with_session(self) -> None:
        env = _base_env(
            INGRESS_QUEUE_NAME="wis-soap-ingress",
            INGRESS_SESSION_ID="wis-session",
        )

        with patch.dict(os.environ, env, clear=True):
            config = AppConfig.read_env_config()

        self.assertEqual(config.ingress_queue_name, "wis-soap-ingress")
        self.assertEqual(config.ingress_session_id, "wis-session")
        self.assertEqual(config.message_store_session_id, "wis-session")

    def test_reads_topic_subscription_ingress_config_with_replay_session(self) -> None:
        env = _base_env(
            INGRESS_TOPIC_NAME="soap-outbound-topic",
            INGRESS_SUBSCRIPTION_NAME="wis-sub",
            MESSAGE_STORE_QUEUE_NAME="message-store-queue",
            REPLAY_SESSION_ID="wis-replay-session",
        )

        with patch.dict(os.environ, env, clear=True):
            config = AppConfig.read_env_config()

        self.assertIsNone(config.ingress_queue_name)
        self.assertEqual(config.ingress_topic_name, "soap-outbound-topic")
        self.assertEqual(config.ingress_subscription_name, "wis-sub")
        self.assertIsNone(config.ingress_session_id)
        self.assertEqual(config.replay_session_id, "wis-replay-session")
        self.assertEqual(config.message_store_session_id, "wis-replay-session")

    def test_raises_when_neither_queue_nor_topic_configured(self) -> None:
        with patch.dict(os.environ, _base_env(), clear=True):
            with self.assertRaises(RuntimeError) as context:
                AppConfig.read_env_config()

        self.assertIn("INGRESS_QUEUE_NAME", str(context.exception))

    def test_raises_when_both_queue_and_topic_configured(self) -> None:
        env = _base_env(
            INGRESS_QUEUE_NAME="wis-soap-ingress",
            INGRESS_TOPIC_NAME="soap-outbound-topic",
            INGRESS_SUBSCRIPTION_NAME="wis-sub",
        )

        with patch.dict(os.environ, env, clear=True):
            with self.assertRaises(RuntimeError) as context:
                AppConfig.read_env_config()

        self.assertIn("cannot be set together", str(context.exception))

    def test_raises_when_topic_set_without_subscription(self) -> None:
        env = _base_env(INGRESS_TOPIC_NAME="soap-outbound-topic")

        with patch.dict(os.environ, env, clear=True):
            with self.assertRaises(RuntimeError) as context:
                AppConfig.read_env_config()

        self.assertIn("INGRESS_SUBSCRIPTION_NAME", str(context.exception))

    def test_raises_when_subscription_set_without_topic(self) -> None:
        env = _base_env(INGRESS_SUBSCRIPTION_NAME="wis-sub")

        with patch.dict(os.environ, env, clear=True):
            with self.assertRaises(RuntimeError) as context:
                AppConfig.read_env_config()

        self.assertIn("INGRESS_TOPIC_NAME", str(context.exception))

    def test_raises_when_message_store_configured_without_any_session_id(self) -> None:
        env = _base_env(
            INGRESS_TOPIC_NAME="soap-outbound-topic",
            INGRESS_SUBSCRIPTION_NAME="wis-sub",
            MESSAGE_STORE_QUEUE_NAME="message-store-queue",
        )

        with patch.dict(os.environ, env, clear=True):
            with self.assertRaises(RuntimeError) as context:
                AppConfig.read_env_config()

        self.assertIn("REPLAY_SESSION_ID", str(context.exception))

    def test_reads_accept_any_session_with_topic_and_message_store(self) -> None:
        env = _base_env(
            INGRESS_TOPIC_NAME="soap-outbound-topic",
            INGRESS_SUBSCRIPTION_NAME="wis-sub",
            INGRESS_ACCEPT_ANY_SESSION="true",
            MESSAGE_STORE_QUEUE_NAME="message-store-queue",
        )

        with patch.dict(os.environ, env, clear=True):
            config = AppConfig.read_env_config()

        self.assertTrue(config.ingress_accept_any_session)
        self.assertIsNone(config.ingress_session_id)

    def test_raises_when_accept_any_session_combined_with_ingress_session_id(self) -> None:
        env = _base_env(
            INGRESS_TOPIC_NAME="soap-outbound-topic",
            INGRESS_SUBSCRIPTION_NAME="wis-sub",
            INGRESS_ACCEPT_ANY_SESSION="true",
            INGRESS_SESSION_ID="wis-session",
        )

        with patch.dict(os.environ, env, clear=True):
            with self.assertRaises(RuntimeError) as context:
                AppConfig.read_env_config()

        self.assertIn("INGRESS_ACCEPT_ANY_SESSION", str(context.exception))


if __name__ == "__main__":
    unittest.main()
