import logging
import os
import threading
from types import TracebackType
from typing import Callable, Optional, Union

from azure.identity import DefaultAzureCredential
from azure.servicebus import (
    ServiceBusClient,
    ServiceBusSender,
    ServiceBusSessionFilter,
)

from message_bus_lib.connection_config import ConnectionConfig
from message_bus_lib.message_receiver_client import MessageReceiverClient
from message_bus_lib.message_sender_client import MessageSenderClient
from message_bus_lib.message_store_client import MessageStoreClient
from message_bus_lib.subscription_receiver_client import SubscriptionReceiverClient

SERVICEBUS_NAMESPACE_SUFFIX = ".servicebus.windows.net"
MAX_LOCK_RENEWAL_DURATION = 300  # 5 minutes
AMQP_KEEP_ALIVE_INTERVAL = 30  # seconds — prevents idle AMQP connections being silently dropped by Azure



def _read_bool_env(name: str, default: bool) -> bool:
    """Read an environment variable and interpret it as a boolean.

    - Variable absent: returns `default`.
    - Variable set to "false" (case-insensitive): returns False.
    - Variable set to any other value: returns True, regardless of `default`.
    """
    value = os.environ.get(name)
    if value is None:
        return default
    return value.strip().lower() != "false"


class ServiceBusClientFactory:
    def __init__(self, config: ConnectionConfig):
        self.logger = logging.getLogger(__name__)
        self.config = config
        self._client_lock = threading.Lock()
        self.servicebus_client = self._build_service_bus_client()
        self._receiver_clients: dict[int, ServiceBusClient] = {}

    def _build_service_bus_client(self) -> ServiceBusClient:
        if self.config.is_using_connection_string():
            return ServiceBusClient.from_connection_string(
                self.config.connection_string,  # type: ignore
                keep_alive=AMQP_KEEP_ALIVE_INTERVAL,
            )
        else:
            fully_qualified_namespace = self.config.service_bus_namespace + SERVICEBUS_NAMESPACE_SUFFIX  # type: ignore
            credential = DefaultAzureCredential()
            return ServiceBusClient(fully_qualified_namespace, credential, keep_alive=AMQP_KEEP_ALIVE_INTERVAL)

    def create_topic_sender_client(self, topic_name: str, session_id: Optional[str] = None) -> MessageSenderClient:
        self.logger.debug("Creating message sender client for topic '%s' with session_id '%s'", topic_name, session_id)

        def sender_builder(client: ServiceBusClient) -> ServiceBusSender:
            return client.get_topic_sender(topic_name=topic_name)

        with self._client_lock:
            initial_client = self.servicebus_client
            sender: ServiceBusSender = sender_builder(initial_client)
        return MessageSenderClient(
            sender,
            topic_name,
            session_id,
            recreate_sender=self._make_sender_recreator(initial_client, sender_builder),
            create_fresh_sender=self._make_fresh_sender_builder(sender_builder),
        )

    def create_queue_sender_client(self, queue_name: str, session_id: Optional[str] = None) -> MessageSenderClient:
        self.logger.debug("Creating message sender client for queue '%s' with session_id '%s'", queue_name, session_id)

        def sender_builder(client: ServiceBusClient) -> ServiceBusSender:
            return client.get_queue_sender(queue_name=queue_name)

        with self._client_lock:
            initial_client = self.servicebus_client
            sender: ServiceBusSender = sender_builder(initial_client)
        return MessageSenderClient(
            sender,
            queue_name,
            session_id,
            recreate_sender=self._make_sender_recreator(initial_client, sender_builder),
            create_fresh_sender=self._make_fresh_sender_builder(sender_builder),
        )

    def _create_isolated_receiver_client(self) -> tuple[ServiceBusClient, Callable[[], ServiceBusClient]]:
        """Create a dedicated ServiceBusClient for a receiver and its isolated recovery callback.

        Keeping receiver clients separate from ``self.servicebus_client`` (used by senders)
        ensures sender recovery never tears down an active receiver while its AutoLockRenewer
        background thread is running.
        """
        receiver_client = self._build_service_bus_client()
        with self._client_lock:
            self._receiver_clients[id(receiver_client)] = receiver_client
        return receiver_client, self._make_isolated_client_recreator(receiver_client)

    def _make_isolated_client_recreator(self, initial_client: ServiceBusClient) -> Callable[[], ServiceBusClient]:
        """Return a recovery callback that closes and replaces only this receiver's own client."""
        current = [initial_client]

        def recreate() -> ServiceBusClient:
            with self._client_lock:
                old_client = current[0]
                self._receiver_clients.pop(id(old_client), None)
                try:
                    old_client.close()
                except Exception as exc:
                    self.logger.warning(
                        "Failed to close existing receiver ServiceBusClient before rebuild: %s", exc
                    )
                new_client = self._build_service_bus_client()
                current[0] = new_client
                self._receiver_clients[id(new_client)] = new_client
                return new_client

        return recreate

    def _make_sender_recreator(
        self,
        initial_client: ServiceBusClient,
        sender_builder: Callable[[ServiceBusClient], ServiceBusSender],
    ) -> Callable[[], ServiceBusSender]:
        """Return a stateful sender recovery callback that passes the failed client identity."""
        last_seen = [initial_client]

        def recreate() -> ServiceBusSender:
            with self._client_lock:
                rebuilt = self._rebuild_servicebus_client_locked(expected_client=last_seen[0])
                last_seen[0] = rebuilt
                return sender_builder(rebuilt)

        return recreate

    def _make_fresh_sender_builder(
        self,
        sender_builder: Callable[[ServiceBusClient], ServiceBusSender],
    ) -> Callable[[], ServiceBusSender]:
        """Return a callback that creates a fresh ServiceBusSender on the current client
        without closing the shared ServiceBusClient or disrupting sibling senders."""

        def build() -> ServiceBusSender:
            with self._client_lock:
                return sender_builder(self.servicebus_client)

        return build

    def _rebuild_queue_sender(
        self, queue_name: str, expected_client: Optional[ServiceBusClient] = None
    ) -> ServiceBusSender:
        with self._client_lock:
            client = self._rebuild_servicebus_client_locked(expected_client=expected_client)
            return client.get_queue_sender(queue_name=queue_name)

    def _rebuild_topic_sender(
        self, topic_name: str, expected_client: Optional[ServiceBusClient] = None
    ) -> ServiceBusSender:
        with self._client_lock:
            client = self._rebuild_servicebus_client_locked(expected_client=expected_client)
            return client.get_topic_sender(topic_name=topic_name)

    def create_message_receiver_client(
        self,
        queue_name: str,
        session_id: Optional[Union[str, ServiceBusSessionFilter]] = None,
        next_available_idle_wait_seconds: Optional[float] = None,
    ) -> MessageReceiverClient:
        self.logger.debug(
            "Creating message receiver client for queue '%s' with session_id '%s'", queue_name, session_id
        )
        receiver_client, recreate_cb = self._create_isolated_receiver_client()
        return MessageReceiverClient(
            receiver_client,
            queue_name,
            session_id,
            recreate_sb_client=recreate_cb,
            next_available_idle_wait_seconds=next_available_idle_wait_seconds,
        )

    def create_subscription_receiver_client(
        self,
        topic_name: str,
        subscription_name: str,
        session_id: Optional[Union[str, ServiceBusSessionFilter]] = None,
        next_available_idle_wait_seconds: Optional[float] = None,
    ) -> SubscriptionReceiverClient:
        self.logger.debug(
            "Creating message receiver client for topic '%s', subscription '%s' with session_id '%s'",
            topic_name,
            subscription_name,
            session_id,
        )
        receiver_client, recreate_cb = self._create_isolated_receiver_client()
        return SubscriptionReceiverClient(
            receiver_client,
            topic_name,
            subscription_name,
            session_id,
            recreate_sb_client=recreate_cb,
            next_available_idle_wait_seconds=next_available_idle_wait_seconds,
        )

    def _rebuild_servicebus_client(
        self, expected_client: Optional[ServiceBusClient] = None
    ) -> ServiceBusClient:
        """Replace the underlying ServiceBusClient with a fresh instance under a lock.

        If ``expected_client`` is supplied and another thread has already replaced
        ``self.servicebus_client``, returns the already-rebuilt client instead of tearing it down.
        """
        with self._client_lock:
            return self._rebuild_servicebus_client_locked(expected_client=expected_client)

    def _rebuild_servicebus_client_locked(
        self, expected_client: Optional[ServiceBusClient] = None
    ) -> ServiceBusClient:
        if expected_client is not None and self.servicebus_client is not expected_client:
            return self.servicebus_client

        try:
            if self.servicebus_client:
                self.servicebus_client.close()
        except Exception as exc:
            self.logger.warning("Failed to close existing ServiceBusClient before rebuild: %s", exc)

        self.servicebus_client = self._build_service_bus_client()
        return self.servicebus_client

    def create_message_store_client(
        self, queue_name: Optional[str], microservice_id: str, peer_service: str
    ) -> MessageStoreClient:
        """Create a MessageStoreClient. The message store is disabled by default — a disabled instance
        is returned and send_to_store calls on it will be no-ops that log a warning, unless
        MESSAGE_STORE_ENABLED is explicitly set to a value other than "false" (case-insensitive).
        """
        is_enabled = _read_bool_env("MESSAGE_STORE_ENABLED", default=False)
        sender = None

        if is_enabled and queue_name:
            sender = self.create_queue_sender_client(queue_name)
            self.logger.info("Message store is enabled — configured queue: %s", queue_name)
        else:
            self.logger.warning("Message store is disabled — no sender client will be created.")

        return MessageStoreClient(sender, microservice_id, peer_service)


    def close(self) -> None:
        """Close the sender ServiceBusClient and any isolated receiver ServiceBusClients."""
        with self._client_lock:
            try:
                if self.servicebus_client:
                    self.servicebus_client.close()
            finally:
                for receiver_client in list(self._receiver_clients.values()):
                    try:
                        receiver_client.close()
                    except Exception as exc:
                        self.logger.warning("Failed to close receiver ServiceBusClient: %s", exc)
                self._receiver_clients.clear()
                self.logger.debug("ServiceBusClientFactory closed")

    def __enter__(self) -> "ServiceBusClientFactory":
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc_value: BaseException | None,
        exc_traceback: TracebackType | None,
    ) -> None:
        self.close()
