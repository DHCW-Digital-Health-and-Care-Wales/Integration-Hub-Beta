import os
import unittest
from unittest.mock import MagicMock, patch

from message_bus_lib.connection_config import ConnectionConfig
from message_bus_lib.message_store_client import MessageStoreClient
from message_bus_lib.servicebus_client_factory import ServiceBusClientFactory


def _make_factory() -> ServiceBusClientFactory:
    """Return a factory instance with a mocked underlying ServiceBusClient."""
    config = ConnectionConfig(
        connection_string="Endpoint=sb://localhost;SharedAccessKeyName=RootManageSharedAccessKey;SharedAccessKey=abc123",
        service_bus_namespace=None,
    )
    with patch("message_bus_lib.servicebus_client_factory.ServiceBusClient") as mock_sb_cls:
        mock_sb_cls.from_connection_string.return_value = MagicMock()
        factory = ServiceBusClientFactory(config)
    # Replace the internal servicebus_client with a fresh mock so queue-sender calls are tracked.
    factory.servicebus_client = MagicMock()  # type: ignore[assignment]
    return factory

class TestServiceBusClientFactoryClose(unittest.TestCase):
    """Tests for close() and context manager on ServiceBusClientFactory."""

    def setUp(self) -> None:
        self.factory = _make_factory()
        self.mock_sb_client: MagicMock = self.factory.servicebus_client  # type: ignore[assignment]

    @patch("message_bus_lib.servicebus_client_factory.ServiceBusClient")
    def test_build_client_sets_keep_alive(self, mock_sb_cls: MagicMock) -> None:
        mock_sb_cls.from_connection_string.return_value = MagicMock()
        config = ConnectionConfig(
            connection_string="Endpoint=sb://localhost;SharedAccessKeyName=RootManageSharedAccessKey;SharedAccessKey=abc123",
            service_bus_namespace=None,
        )
        ServiceBusClientFactory(config)
        call_kwargs = mock_sb_cls.from_connection_string.call_args[1]
        self.assertIn("keep_alive", call_kwargs)
        self.assertGreater(call_kwargs["keep_alive"], 0)

    def test_close_closes_underlying_client(self) -> None:
        self.factory.close()

        self.mock_sb_client.close.assert_called_once()

    def test_context_manager_closes_on_exit(self) -> None:
        with self.factory as f:
            self.assertIsInstance(f, ServiceBusClientFactory)

        self.mock_sb_client.close.assert_called_once()

    def test_context_manager_closes_on_exception(self) -> None:
        with self.assertRaises(RuntimeError):
            with self.factory:
                raise RuntimeError("boom")

        self.mock_sb_client.close.assert_called_once()

    @patch("message_bus_lib.servicebus_client_factory.ServiceBusClient")
    def test_rebuild_servicebus_client_replaces_underlying_client(self, mock_sb_cls: MagicMock) -> None:
        replacement_client = MagicMock()
        mock_sb_cls.from_connection_string.return_value = replacement_client

        rebuilt = self.factory._rebuild_servicebus_client()

        self.mock_sb_client.close.assert_called_once()
        self.assertIs(rebuilt, replacement_client)
        self.assertIs(self.factory.servicebus_client, replacement_client)
        # keep_alive should be passed on rebuild too
        call_kwargs = mock_sb_cls.from_connection_string.call_args[1]
        self.assertIn("keep_alive", call_kwargs)

    @patch("message_bus_lib.servicebus_client_factory.ServiceBusClient")
    def test_rebuild_servicebus_client_skips_when_already_replaced(self, mock_sb_cls: MagicMock) -> None:
        stale_client = MagicMock()
        current_client = self.factory.servicebus_client

        result = self.factory._rebuild_servicebus_client(expected_client=stale_client)

        self.assertIs(result, current_client)
        self.mock_sb_client.close.assert_not_called()
        mock_sb_cls.from_connection_string.assert_not_called()

class TestCreateMessageStoreClient(unittest.TestCase):
    """Tests for ServiceBusClientFactory.create_message_store_client."""

    def setUp(self) -> None:
        self.factory = _make_factory()
        # Capture as MagicMock so mypy can resolve assert_* methods on it.
        self.mock_sb_client: MagicMock = self.factory.servicebus_client  # type: ignore[assignment]

    @patch.dict(os.environ, {"MESSAGE_STORE_ENABLED": "true"})
    def test_create_message_store_client_enabled(self) -> None:
        """When MESSAGE_STORE_ENABLED=true a live sender is created and returned inside the client."""
        with patch.object(self.factory, "logger") as mock_logger:
            client = self.factory.create_message_store_client("store-queue", "svc-id", "peer-svc")

        self.assertIsInstance(client, MessageStoreClient)
        self.assertIsNotNone(client.sender_client)
        # The underlying Service Bus get_queue_sender should have been called once for the store queue.
        self.mock_sb_client.get_queue_sender.assert_called_once_with(queue_name="store-queue")
        mock_logger.info.assert_called_with(
            "Message store is enabled — configured queue: %s", "store-queue"
        )

    @patch.dict(os.environ, {"MESSAGE_STORE_ENABLED": "false"})
    def test_create_message_store_client_disabled(self) -> None:
        """When MESSAGE_STORE_ENABLED=false no sender is created and sender_client is None."""
        client = self.factory.create_message_store_client("store-queue", "svc-id", "peer-svc")

        self.assertIsInstance(client, MessageStoreClient)
        self.assertIsNone(client.sender_client)
        # No Service Bus sender should be opened when disabled.
        self.mock_sb_client.get_queue_sender.assert_not_called()

    @patch.dict(os.environ, {"MESSAGE_STORE_ENABLED": "FALSE"})
    def test_create_message_store_client_disabled_case_insensitive(self) -> None:
        """MESSAGE_STORE_ENABLED=FALSE (uppercase) is treated as disabled."""
        client = self.factory.create_message_store_client("store-queue", "svc-id", "peer-svc")

        self.assertIsNone(client.sender_client)
        self.mock_sb_client.get_queue_sender.assert_not_called()

    def test_create_message_store_client_disabled_by_default(self) -> None:
        """When MESSAGE_STORE_ENABLED is absent the message store is disabled by default."""
        env = {k: v for k, v in os.environ.items() if k != "MESSAGE_STORE_ENABLED"}
        with patch.dict(os.environ, env, clear=True):
            client = self.factory.create_message_store_client("store-queue", "svc-id", "peer-svc")

        self.assertIsNone(client.sender_client)
        self.mock_sb_client.get_queue_sender.assert_not_called()

    @patch.dict(os.environ, {"MESSAGE_STORE_ENABLED": "true"})
    def test_create_message_store_client_propagates_identifiers(self) -> None:
        """microservice_id and peer_service are forwarded to the MessageStoreClient."""
        client = self.factory.create_message_store_client("store-queue", "my-service", "my-peer")

        self.assertEqual(client.microservice_id, "my-service")
        self.assertEqual(client.peer_service, "my-peer")

    @patch.dict(os.environ, {"MESSAGE_STORE_ENABLED": "false"})
    def test_create_message_store_client_disabled_logs_warning(self) -> None:
        """A warning is emitted at startup when the message store is disabled."""
        with patch.object(self.factory, "logger") as mock_logger:
            self.factory.create_message_store_client("store-queue", "svc-id", "peer-svc")

        mock_logger.warning.assert_called_with(
            "Message store is disabled — no sender client will be created."
        )


class TestServiceBusClientFactorySenderRecovery(unittest.TestCase):
    def setUp(self) -> None:
        self.factory = _make_factory()
        self.mock_sb_client: MagicMock = self.factory.servicebus_client  # type: ignore[assignment]

    @patch("message_bus_lib.servicebus_client_factory.ServiceBusClient")
    def test_rebuild_queue_sender_refreshes_client_and_returns_sender(self, mock_sb_cls: MagicMock) -> None:
        replacement_client = MagicMock()
        replacement_sender = MagicMock()
        replacement_client.get_queue_sender.return_value = replacement_sender
        mock_sb_cls.from_connection_string.return_value = replacement_client

        sender = self.factory._rebuild_queue_sender("my-queue")

        self.mock_sb_client.close.assert_called_once()
        replacement_client.get_queue_sender.assert_called_once_with(queue_name="my-queue")
        self.assertIs(sender, replacement_sender)

    @patch("message_bus_lib.servicebus_client_factory.ServiceBusClient")
    def test_rebuild_topic_sender_refreshes_client_and_returns_sender(self, mock_sb_cls: MagicMock) -> None:
        replacement_client = MagicMock()
        replacement_sender = MagicMock()
        replacement_client.get_topic_sender.return_value = replacement_sender
        mock_sb_cls.from_connection_string.return_value = replacement_client

        sender = self.factory._rebuild_topic_sender("my-topic")

        self.mock_sb_client.close.assert_called_once()
        replacement_client.get_topic_sender.assert_called_once_with(topic_name="my-topic")
        self.assertIs(sender, replacement_sender)

    @patch("message_bus_lib.servicebus_client_factory.ServiceBusClient")
    def test_receiver_and_sender_recovering_from_same_client_trigger_single_rebuild(
        self, mock_sb_cls: MagicMock
    ) -> None:
        """When both a receiver and a sender fail on the same ServiceBusClient, only the first
        recovery rebuilds it and the second reuses the replacement without closing it."""
        replacement_client_1 = MagicMock()
        replacement_client_2 = MagicMock()
        replacement_sender_1 = MagicMock()
        replacement_sender_2 = MagicMock()
        replacement_client_1.get_queue_sender.return_value = replacement_sender_1
        replacement_client_2.get_queue_sender.return_value = replacement_sender_2
        mock_sb_cls.from_connection_string.side_effect = [replacement_client_1, replacement_client_2]

        receiver = self.factory.create_message_receiver_client("in-queue")
        sender = self.factory.create_queue_sender_client("out-queue")
        self.assertIsNotNone(receiver._recreate_sb_client)
        self.assertIsNotNone(sender._recreate_sender)

        # 1. Receiver recovers first -> closes original client, builds replacement_client_1.
        rebuilt_for_receiver = receiver._recreate_sb_client()  # type: ignore[misc]
        self.assertIs(rebuilt_for_receiver, replacement_client_1)
        self.mock_sb_client.close.assert_called_once()

        # 2. Sender recovers from the SAME original client -> must reuse replacement_client_1, NOT close it!
        rebuilt_sender = sender._recreate_sender()  # type: ignore[misc]
        self.assertIs(rebuilt_sender, replacement_sender_1)
        replacement_client_1.close.assert_not_called()
        self.assertEqual(mock_sb_cls.from_connection_string.call_count, 1)

        # 3. Later, if replacement_client_1 itself goes stale, sender's next recovery DOES rebuild to client_2.
        rebuilt_sender_again = sender._recreate_sender()  # type: ignore[misc]
        self.assertIs(rebuilt_sender_again, replacement_sender_2)
        replacement_client_1.close.assert_called_once()
        self.assertEqual(mock_sb_cls.from_connection_string.call_count, 2)

if __name__ == "__main__":
    unittest.main()
