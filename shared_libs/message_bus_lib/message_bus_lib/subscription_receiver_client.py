import logging
from contextlib import AbstractContextManager
from typing import Callable, Optional, Union

from azure.servicebus import (
    AutoLockRenewer,
    ServiceBusClient,
    ServiceBusReceiveMode,
    ServiceBusReceiver,
    ServiceBusSessionFilter,
)

from message_bus_lib.message_receiver_client import MessageReceiverClient

logger = logging.getLogger(__name__)


class SubscriptionReceiverClient(MessageReceiverClient):
    def __init__(
        self,
        sb_client: ServiceBusClient,
        topic_name: str,
        subscription_name: str,
        session_id: Optional[Union[str, ServiceBusSessionFilter]] = None,
        recreate_sb_client: Optional[Callable[[], ServiceBusClient]] = None,
        next_available_idle_wait_seconds: Optional[float] = None,
    ):
        super().__init__(
            sb_client,
            queue_name=f"{topic_name}/{subscription_name}",
            session_id=session_id,
            recreate_sb_client=recreate_sb_client,
            next_available_idle_wait_seconds=next_available_idle_wait_seconds,
        )
        self.topic_name = topic_name
        self.subscription_name = subscription_name

    def _get_receiver(
        self, autolock_renewer: Optional[AutoLockRenewer] | None
    ) -> AbstractContextManager[ServiceBusReceiver]:
        return self.sb_client.get_subscription_receiver(
            topic_name=self.topic_name,
            subscription_name=self.subscription_name,
            session_id=self.session_id,
            receive_mode=ServiceBusReceiveMode.PEEK_LOCK,
            auto_lock_renewer=autolock_renewer,
            max_wait_time=self.MAX_WAIT_TIME_SECONDS,
        )
