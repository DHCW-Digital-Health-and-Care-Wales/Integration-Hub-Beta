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
    def test_two_senders_recovering_from_same_client_trigger_single_rebuild(
        self, mock_sb_cls: MagicMock
    ) -> None:
        """When two senders fail on the same sender ServiceBusClient, only the first
        recovery rebuilds it and the second reuses the replacement without closing it."""
        replacement_client_1 = MagicMock()
        replacement_client_2 = MagicMock()
        replacement_sender_a1 = MagicMock()
        replacement_sender_b1 = MagicMock()
        replacement_sender_b2 = MagicMock()
        replacement_client_1.get_queue_sender.side_effect = [replacement_sender_a1, replacement_sender_b1]
        replacement_client_2.get_queue_sender.return_value = replacement_sender_b2
        mock_sb_cls.from_connection_string.side_effect = [replacement_client_1, replacement_client_2]

        sender_a = self.factory.create_queue_sender_client("egress-queue")
        sender_b = self.factory.create_queue_sender_client("store-queue")
        self.assertIsNotNone(sender_a._recreate_sender)
        self.assertIsNotNone(sender_b._recreate_sender)

        # 1. sender_a recovers first -> closes original client, builds replacement_client_1.
        rebuilt_a = sender_a._recreate_sender()  # type: ignore[misc]
        self.assertIs(rebuilt_a, replacement_sender_a1)
        self.mock_sb_client.close.assert_called_once()

        # 2. sender_b recovers from the SAME original client -> must reuse replacement_client_1, NOT close it.
        rebuilt_b = sender_b._recreate_sender()  # type: ignore[misc]
        self.assertIs(rebuilt_b, replacement_sender_b1)
        replacement_client_1.close.assert_not_called()
        self.assertEqual(mock_sb_cls.from_connection_string.call_count, 1)

        # 3. Later, if replacement_client_1 itself goes stale, sender_b's next recovery DOES rebuild to client_2.
        rebuilt_b_again = sender_b._recreate_sender()  # type: ignore[misc]
        self.assertIs(rebuilt_b_again, replacement_sender_b2)
        replacement_client_1.close.assert_called_once()
        self.assertEqual(mock_sb_cls.from_connection_string.call_count, 2)

    @patch("message_bus_lib.servicebus_client_factory.ServiceBusClient")
    def test_sender_recovery_is_isolated_from_receiver_clients_and_close_cleans_all(
        self, mock_sb_cls: MagicMock
    ) -> None:
        """Receiver clients use dedicated ServiceBusClient instances so sender recovery cannot
        tear down an active receiver while its AutoLockRenewer thread is running."""
        queue_rx_client = MagicMock(name="queue_rx_client")
        sub_rx_client = MagicMock(name="sub_rx_client")
        rebuilt_sender_client = MagicMock(name="rebuilt_sender_client")
        rebuilt_queue_rx_client = MagicMock(name="rebuilt_queue_rx_client")
        mock_sb_cls.from_connection_string.side_effect = [
            queue_rx_client,
            sub_rx_client,
            rebuilt_sender_client,
            rebuilt_queue_rx_client,
        ]

        queue_receiver = self.factory.create_message_receiver_client("in-queue", session_id="sess-1")
        sub_receiver = self.factory.create_subscription_receiver_client("in-topic", "sub-1")
        sender = self.factory.create_queue_sender_client("out-queue")

        self.assertIs(queue_receiver.sb_client, queue_rx_client)
        self.assertIs(sub_receiver.sb_client, sub_rx_client)
        self.assertIsNot(queue_receiver.sb_client, self.factory.servicebus_client)
        self.assertIsNot(sub_receiver.sb_client, self.factory.servicebus_client)

        # Sender recovery rebuilds only the sender client; neither receiver client is touched.
        sender._recreate_sender()  # type: ignore[misc]
        self.mock_sb_client.close.assert_called_once()
        self.assertIs(self.factory.servicebus_client, rebuilt_sender_client)
        queue_rx_client.close.assert_not_called()
        sub_rx_client.close.assert_not_called()

        # Receiver recovery replaces only its own isolated client; sender & other receiver are untouched.
        rebuilt_rx = queue_receiver._recreate_sb_client()  # type: ignore[misc]
        self.assertIs(rebuilt_rx, rebuilt_queue_rx_client)
        queue_rx_client.close.assert_called_once()
        rebuilt_sender_client.close.assert_not_called()
        sub_rx_client.close.assert_not_called()

        # Factory close cleans up the current sender client AND all active isolated receiver clients.
        self.factory.close()
        rebuilt_sender_client.close.assert_called_once()
        rebuilt_queue_rx_client.close.assert_called_once()
        sub_rx_client.close.assert_called_once()

    @patch("message_bus_lib.servicebus_client_factory.ServiceBusClient")
    def test_close_still_closes_receiver_clients_when_sender_close_raises(
        self, mock_sb_cls: MagicMock
    ) -> None:
        """Receiver clients must still be closed even if closing the sender client raises."""
        rx_client_1 = MagicMock(name="rx_client_1")
        rx_client_2 = MagicMock(name="rx_client_2")
        mock_sb_cls.from_connection_string.side_effect = [rx_client_1, rx_client_2]

        self.factory.create_message_receiver_client("in-queue")
        self.factory.create_subscription_receiver_client("in-topic", "sub-1")
        self.mock_sb_client.close.side_effect = RuntimeError("sender close failed")

        with self.assertRaisesRegex(RuntimeError, "sender close failed"):
            self.factory.close()

        rx_client_1.close.assert_called_once()
        rx_client_2.close.assert_called_once()

    def test_create_topic_and_queue_senders_wire_non_destructive_fresh_sender_builder(self) -> None:
        """Warm-up timeout isolation creates a fresh sender on the current ServiceBusClient
        without closing the shared client or disrupting sibling senders."""
        initial_topic_sender = MagicMock(name="initial_topic_sender")
        fresh_topic_sender = MagicMock(name="fresh_topic_sender")
        initial_queue_sender = MagicMock(name="initial_queue_sender")
        fresh_queue_sender = MagicMock(name="fresh_queue_sender")
        self.mock_sb_client.get_topic_sender.side_effect = [initial_topic_sender, fresh_topic_sender]
        self.mock_sb_client.get_queue_sender.side_effect = [initial_queue_sender, fresh_queue_sender]

        topic_client = self.factory.create_topic_sender_client("my-topic")
        queue_client = self.factory.create_queue_sender_client("my-queue")

        self.assertIsNotNone(topic_client._create_fresh_sender)
        self.assertIsNotNone(queue_client._create_fresh_sender)
        self.assertIs(topic_client._create_fresh_sender(), fresh_topic_sender)  # type: ignore[misc]
        self.assertIs(queue_client._create_fresh_sender(), fresh_queue_sender)  # type: ignore[misc]
        # Shared ServiceBusClient must remain open (sibling senders stay intact).
        self.mock_sb_client.close.assert_not_called()

if __name__ == "__main__":
    unittest.main()
