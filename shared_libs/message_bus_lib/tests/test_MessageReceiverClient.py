import unittest
from typing import Any
from unittest.mock import MagicMock, patch

from azure.servicebus import ServiceBusMessage, ServiceBusSessionFilter
from azure.servicebus.exceptions import ServiceBusError, SessionCannotBeLockedError

from message_bus_lib.dead_letter import DeadLetterMessage
from message_bus_lib.message_receiver_client import MessageReceiverClient


def create_message(message_id: str) -> MagicMock:
    message = MagicMock(spec=ServiceBusMessage)
    message.message_id = message_id
    return message


TIMESTAMP_IN_PAST = 1760047200.0  # Fixed timestamp for testing


class TestMessageReceiverClient(unittest.TestCase):
    def setUp(self) -> None:
        self.service_bus_client = MagicMock()
        self.service_bus_receiver_client = (
            self.service_bus_client.get_queue_receiver.return_value.__enter__.return_value
        )
        queue_name = "test-queue"
        self.message_receiver_client = MessageReceiverClient(self.service_bus_client, queue_name)

    @patch("time.sleep", return_value=None)
    def test_receive_messages_calls_complete_when_valid_message(self, sleep_mock: MagicMock) -> None:
        # Arrange
        message = create_message("123")
        self.service_bus_receiver_client.receive_messages.return_value = [message]

        def processor(msg: Any) -> bool:
            return True

        # Act
        self.message_receiver_client.receive_messages(1, processor)

        # Assert
        self.service_bus_receiver_client.complete_message.assert_called_once_with(message)
        self.service_bus_receiver_client.abandon_message.assert_not_called()
        sleep_mock.assert_not_called()

    @patch("time.sleep", return_value=None)
    def test_receive_messages_complete_and_abandon(self, sleep_mock: MagicMock) -> None:
        # Arrange
        message1 = create_message("123")
        message2 = create_message("456")
        self.service_bus_receiver_client.receive_messages.side_effect = [[message1, message2], []]

        def processor(msg: Any) -> bool:
            return msg.message_id == "123"

        # Act
        self.message_receiver_client.receive_messages(2, processor)

        # Assert
        self.service_bus_receiver_client.complete_message.assert_called_once_with(message1)
        self.service_bus_receiver_client.abandon_message.assert_called_once_with(message2)

    @patch("time.sleep", return_value=None)
    def test_receive_messages_abandons_all_subsequent_messages_on_failure(self, sleep_mock: MagicMock) -> None:
        # Arrange
        message1 = create_message("123")
        message2 = create_message("456")
        message3 = create_message("789")
        self.service_bus_receiver_client.receive_messages.side_effect = [[message1, message2, message3], []]

        def processor(msg: Any) -> bool:
            return msg.message_id == "123"

        # Act
        self.message_receiver_client.receive_messages(4, processor)

        # Assert
        self.service_bus_receiver_client.complete_message.assert_called_once_with(message1)

        self.assertEqual(self.service_bus_receiver_client.abandon_message.call_count, 2)
        self.service_bus_receiver_client.abandon_message.assert_any_call(message2)
        self.service_bus_receiver_client.abandon_message.assert_any_call(message3)
        self.assertIsNotNone(self.message_receiver_client.next_retry_time)

    @patch("time.sleep", return_value=None)
    def test_receive_messages_abandons_all_subsequent_on_exception(self, sleep_mock: MagicMock) -> None:
        # Arrange
        message1 = create_message("123")
        message2 = create_message("456")
        message3 = create_message("789")
        self.service_bus_receiver_client.receive_messages.side_effect = [[message1, message2, message3], []]

        def processor(msg: Any) -> bool:
            if msg.message_id == "456":
                raise RuntimeError("Processing failed")
            return True

        # Act
        self.message_receiver_client.receive_messages(3, processor)

        # Assert
        self.service_bus_receiver_client.complete_message.assert_called_once_with(message1)

        self.assertEqual(self.service_bus_receiver_client.abandon_message.call_count, 2)
        self.service_bus_receiver_client.abandon_message.assert_any_call(message2)
        self.service_bus_receiver_client.abandon_message.assert_any_call(message3)
        self.assertIsNotNone(self.message_receiver_client.next_retry_time)

    @patch("time.sleep", return_value=None)
    def test_receive_messages_dead_letters_message_on_dead_letter_signal(self, sleep_mock: MagicMock) -> None:
        # Arrange
        message1 = create_message("123")
        message2 = create_message("456")
        self.service_bus_receiver_client.receive_messages.side_effect = [[message1, message2], []]

        def processor(msg: Any) -> bool:
            if msg.message_id == "123":
                raise DeadLetterMessage(reason="AR", description="Application Reject ACK")
            return True

        # Act
        self.message_receiver_client.receive_messages(2, processor)

        # Assert
        self.service_bus_receiver_client.dead_letter_message.assert_called_once_with(
            message1, reason="AR", error_description="Application Reject ACK"
        )
        self.service_bus_receiver_client.abandon_message.assert_called_once_with(message2)
        self.service_bus_receiver_client.complete_message.assert_not_called()

    @patch("time.sleep", return_value=None)
    def test_receiveMessages_backoff_doubles_delay_on_each_retry(self, sleep_mock: MagicMock) -> None:
        # Arrange
        message = create_message("123")

        # Simulate previous failure
        self.message_receiver_client.retry_attempt = 1
        self.message_receiver_client.next_retry_time = TIMESTAMP_IN_PAST
        self.message_receiver_client.delay = 10

        # Simulate 3 rounds: 2 failures, 1 empty to exit
        self.service_bus_receiver_client.receive_messages.return_value = [message]

        def always_fail_processor(msg: Any) -> bool:
            return False

        # Act
        self.message_receiver_client.receive_messages(1, always_fail_processor)

        # Assert
        self.assertEqual(self.message_receiver_client.delay, 10 * 2)

    @patch("time.sleep", return_value=None)
    def test_receiveMessages_backoff_called_on_exception(self, sleep_mock: MagicMock) -> None:
        # Arrange
        message = create_message("123")

        # Simulate 2 rounds: 1 exception, then exit
        self.service_bus_receiver_client.receive_messages.side_effect = [[message], []]

        def error_processor(msg: Any) -> bool:
            raise RuntimeError("Processing failed")

        # Act
        self.message_receiver_client.receive_messages(1, error_processor)
        self.message_receiver_client.receive_messages(1, error_processor)

        # Assert
        self.assertEqual(self.message_receiver_client.retry_attempt, 1)
        self.assertEqual(self.message_receiver_client.delay, self.message_receiver_client.INITIAL_DELAY_SECONDS * 2)
        self.assertIsNotNone(self.message_receiver_client.next_retry_time)

    @patch("time.sleep", return_value=None)
    def test_receive_messages_sets_retry_delay_on_service_bus_error(self, sleep_mock: MagicMock) -> None:
        # Arrange
        self.service_bus_receiver_client.receive_messages.side_effect = ServiceBusError("Transient receive failure")

        # Act
        self.message_receiver_client.receive_messages(1, lambda msg: True)

        # Assert
        self.assertEqual(self.message_receiver_client.retry_attempt, 1)
        self.assertEqual(self.message_receiver_client.delay, self.message_receiver_client.INITIAL_DELAY_SECONDS * 2)
        self.assertIsNotNone(self.message_receiver_client.next_retry_time)

    @patch("time.sleep", return_value=None)
    def test_receive_messages_recreates_client_on_stale_session_error(self, _sleep_mock: MagicMock) -> None:
        # Arrange — recreate_sb_client owns closing and replacing the shared ServiceBusClient
        stale_error = AttributeError("'NoneType' object has no attribute 'create_receiver_link'")
        self.service_bus_client.get_queue_receiver.return_value.__enter__.side_effect = stale_error
        replacement_client = MagicMock()
        recreate_client = MagicMock(return_value=replacement_client)
        self.message_receiver_client._recreate_sb_client = recreate_client

        # Act
        self.message_receiver_client.receive_messages(1, lambda msg: True)

        # Assert — no duplicate close() on sb_client when recreate_sb_client is wired
        self.service_bus_client.close.assert_not_called()
        recreate_client.assert_called_once_with()
        self.assertIs(self.message_receiver_client.sb_client, replacement_client)
        self.assertIsNotNone(self.message_receiver_client.next_retry_time)

    @patch("time.sleep", return_value=None)
    def test_receive_messages_closes_client_on_stale_session_error_without_recreator(
        self, _sleep_mock: MagicMock
    ) -> None:
        stale_error = AttributeError("'NoneType' object has no attribute 'create_receiver_link'")
        self.service_bus_client.get_queue_receiver.return_value.__enter__.side_effect = stale_error
        self.message_receiver_client._recreate_sb_client = None

        self.message_receiver_client.receive_messages(1, lambda msg: True)

        self.service_bus_client.close.assert_called_once()
        self.assertIsNotNone(self.message_receiver_client.next_retry_time)

    def test_retry_delay_metric_omits_unbounded_attempt_attribute(self) -> None:
        self.message_receiver_client.metric_sender = MagicMock()

        for _ in range(5):
            self.message_receiver_client._set_delay_before_retry()

        self.assertEqual(self.message_receiver_client.metric_sender.send_gauge_metric.call_count, 5)
        for call in self.message_receiver_client.metric_sender.send_gauge_metric.call_args_list:
            self.assertEqual(call.kwargs["key"], "retry_delay_seconds")
            self.assertEqual(call.kwargs["attributes"], {"queue": "test-queue"})
            self.assertNotIn("attempt", call.kwargs["attributes"])

    @patch("time.sleep", return_value=None)
    def test_receiveMessages_backoff_delay_does_not_exceed_max(self, sleep_mock: MagicMock) -> None:
        # Arrange
        message = create_message("123")
        # Simulate previous failure
        self.message_receiver_client.retry_attempt = 1
        self.message_receiver_client.next_retry_time = TIMESTAMP_IN_PAST
        self.message_receiver_client.delay = self.message_receiver_client.MAX_DELAY_SECONDS - 1

        # Simulate 10 failed receives, then exit
        self.service_bus_receiver_client.receive_messages.return_value = [message]

        def fail_processor(msg: Any) -> bool:
            return False

        # Act
        self.message_receiver_client.receive_messages(1, fail_processor)

        # Assert
        final_delay = self.message_receiver_client.delay
        self.assertLessEqual(final_delay, self.message_receiver_client.MAX_DELAY_SECONDS)

    @patch("time.sleep", return_value=None)
    def test_receiveMessages_backoff_delay_exits_after_success(self, sleep_mock: MagicMock) -> None:
        # Arrange
        message = create_message("123")
        self.service_bus_receiver_client.receive_messages.side_effect = [[message]]
        # Simulate previous failure
        self.message_receiver_client.retry_attempt = 1
        self.message_receiver_client.next_retry_time = TIMESTAMP_IN_PAST
        self.message_receiver_client.delay = self.message_receiver_client.INITIAL_DELAY_SECONDS * 2

        def processor(msg: ServiceBusMessage) -> bool:
            return msg.message_id != "456"

        # Act
        self.message_receiver_client.receive_messages(4, processor)

        # Assert
        self.assertEqual(1, self.service_bus_receiver_client.complete_message.call_count)

        # Ensure delay is reset after last success
        self.assertEqual(self.message_receiver_client.delay, self.message_receiver_client.INITIAL_DELAY_SECONDS)
        # Final retry_attempt should also reset to 0
        self.assertEqual(self.message_receiver_client.retry_attempt, 0)
        # there should be no retry planned
        self.assertIsNone(self.message_receiver_client.next_retry_time)


class TestReceiveMessagesBatch(unittest.TestCase):
    """Tests for MessageReceiverClient.receive_messages_batch with batch callback."""

    def setUp(self) -> None:
        self.service_bus_client = MagicMock()
        self.sb_receiver = self.service_bus_client.get_queue_receiver.return_value.__enter__.return_value
        self.message_receiver_client = MessageReceiverClient(self.service_bus_client, "test-queue")

    @patch("time.sleep", return_value=None)
    def test_receive_messages_batch_completes_all_on_success(self, sleep_mock: MagicMock) -> None:
        """When batch_processor returns True, all messages should be completed."""
        messages = [create_message("1"), create_message("2"), create_message("3")]
        self.sb_receiver.receive_messages.return_value = messages

        def processor(msgs: list) -> bool:
            self.assertEqual(len(msgs), 3)
            return True

        self.message_receiver_client.receive_messages_batch(num_of_messages=10, batch_processor=processor)

        self.assertEqual(self.sb_receiver.complete_message.call_count, 3)
        self.sb_receiver.complete_message.assert_any_call(messages[0])
        self.sb_receiver.complete_message.assert_any_call(messages[1])
        self.sb_receiver.complete_message.assert_any_call(messages[2])
        self.sb_receiver.abandon_message.assert_not_called()

    @patch("time.sleep", return_value=None)
    def test_receive_messages_batch_abandons_all_on_failure(self, sleep_mock: MagicMock) -> None:
        """When batch_processor returns False, all messages should be abandoned."""
        messages = [create_message("1"), create_message("2")]
        self.sb_receiver.receive_messages.return_value = messages

        def processor(msgs: list) -> bool:
            return False

        self.message_receiver_client.receive_messages_batch(num_of_messages=10, batch_processor=processor)

        self.assertEqual(self.sb_receiver.abandon_message.call_count, 2)
        self.sb_receiver.abandon_message.assert_any_call(messages[0])
        self.sb_receiver.abandon_message.assert_any_call(messages[1])
        self.sb_receiver.complete_message.assert_not_called()

    @patch("time.sleep", return_value=None)
    def test_receive_messages_batch_abandons_all_on_exception(self, sleep_mock: MagicMock) -> None:
        """When batch_processor raises an exception, all messages should be abandoned."""
        messages = [create_message("1"), create_message("2")]
        self.sb_receiver.receive_messages.return_value = messages

        def processor(msgs: list) -> bool:
            raise RuntimeError("Processing failed")

        self.message_receiver_client.receive_messages_batch(num_of_messages=10, batch_processor=processor)

        self.assertEqual(self.sb_receiver.abandon_message.call_count, 2)
        self.sb_receiver.complete_message.assert_not_called()

    @patch("time.sleep", return_value=None)
    def test_receive_messages_batch_skips_processing_when_no_messages(self, sleep_mock: MagicMock) -> None:
        """When no messages are received, batch_processor should not be called."""
        self.sb_receiver.receive_messages.return_value = []

        processor = MagicMock(return_value=True)

        self.message_receiver_client.receive_messages_batch(num_of_messages=10, batch_processor=processor)

        processor.assert_not_called()
        self.sb_receiver.complete_message.assert_not_called()
        self.sb_receiver.abandon_message.assert_not_called()


class TestAutoLockRenewerLifecycle(unittest.TestCase):
    """
    Tests that AutoLockRenewer.close() is always called when a session_id is provided,
    regardless of whether processing succeeds, fails, or raises an unexpected exception.
    This ensures background lock-renewal threads are never leaked.
    """

    def setUp(self) -> None:
        self.service_bus_client = MagicMock()
        self.sb_receiver = self.service_bus_client.get_queue_receiver.return_value.__enter__.return_value
        # Use a session_id so that AutoLockRenewer is instantiated inside _receive_and_process.
        self.message_receiver_client = MessageReceiverClient(
            self.service_bus_client, "test-queue", session_id="session-1"
        )

    @patch("message_bus_lib.message_receiver_client.AutoLockRenewer")
    @patch("time.sleep", return_value=None)
    def test_autolock_renewer_closed_on_failure_and_reused_on_success(
        self, _sleep: MagicMock, mock_renewer_cls: MagicMock
    ) -> None:
        """Persistent receiver/renewer stay open across successful polls and close immediately on failure/exception."""

        def raising_processor(msg: Any) -> bool:
            raise RuntimeError("Unexpected processing error")

        # On failure or exception, the renewer must be closed immediately before retry backoff.
        for scenario, processor in [("failure", lambda msg: False), ("exception", raising_processor)]:
            with self.subTest(scenario=scenario):
                mock_renewer = MagicMock()
                mock_renewer_cls.reset_mock()
                mock_renewer_cls.return_value = mock_renewer

                self.message_receiver_client.next_retry_time = None
                self.message_receiver_client.retry_attempt = 0
                self.sb_receiver.receive_messages.return_value = [create_message("1")]

                self.message_receiver_client.receive_messages(1, processor)

                mock_renewer.close.assert_called_once_with(wait=True)

        # On consecutive successful polls, the same receiver and AutoLockRenewer are reused until close().
        mock_renewer = MagicMock()
        mock_renewer_cls.reset_mock()
        mock_renewer_cls.return_value = mock_renewer
        self.service_bus_client.get_queue_receiver.reset_mock()
        self.message_receiver_client.next_retry_time = None
        self.message_receiver_client.retry_attempt = 0
        self.sb_receiver.receive_messages.return_value = [create_message("1")]

        for _ in range(3):
            self.message_receiver_client.receive_messages(1, lambda msg: True)

        self.service_bus_client.get_queue_receiver.assert_called_once()
        mock_renewer_cls.assert_called_once_with(
            max_lock_renewal_duration=self.message_receiver_client.SESSION_LOCK_RENEWAL_DURATION_SECONDS
        )
        mock_renewer.close.assert_not_called()

        self.message_receiver_client.close()
        mock_renewer.close.assert_called_once_with(wait=True)

    @patch("message_bus_lib.message_receiver_client.AutoLockRenewer")
    @patch("time.sleep", return_value=None)
    def test_autolock_renewer_closed_before_receiver(self, _sleep: MagicMock, mock_renewer_cls: MagicMock) -> None:
        """The renewer must be shut down while the receiver's AMQP handler is still open.

        Closing it afterwards allows an in-flight session-lock renewal to issue a management
        request against a closed AMQP session, which the SDK reports as
        AttributeError("'NoneType' object has no attribute 'create_receiver_link'").
        """
        call_order: list[str] = []
        mock_renewer = MagicMock()
        mock_renewer.close.side_effect = lambda *args, **kwargs: call_order.append("renewer_closed")
        mock_renewer_cls.return_value = mock_renewer

        receiver_cm = self.service_bus_client.get_queue_receiver.return_value
        receiver_cm.__exit__.side_effect = lambda *args: call_order.append("receiver_closed")
        self.sb_receiver.receive_messages.return_value = [create_message("1")]

        # Closing on shutdown must tear down renewer strictly before receiver.
        self.message_receiver_client.receive_messages(1, lambda msg: True)
        self.assertEqual([], call_order)

        self.message_receiver_client.close()
        self.assertEqual(["renewer_closed", "receiver_closed"], call_order)

    @patch("message_bus_lib.message_receiver_client.AutoLockRenewer")
    @patch("time.sleep", return_value=None)
    def test_next_available_session_rotates_when_drained(
        self, _sleep: MagicMock, mock_renewer_cls: MagicMock
    ) -> None:
        """NEXT_AVAILABLE reuses the open receiver while messages arrive, then closes when drained."""
        mock_renewer_1 = MagicMock()
        mock_renewer_2 = MagicMock()
        mock_renewer_cls.side_effect = [mock_renewer_1, mock_renewer_2]

        client = MessageReceiverClient(
            self.service_bus_client,
            "test-queue",
            session_id=ServiceBusSessionFilter.NEXT_AVAILABLE,
        )
        self.sb_receiver.receive_messages.side_effect = [
            [create_message("1")],
            [create_message("2")],
            [],  # Session drained -> must release lock and close receiver
            [create_message("3")],  # Next poll opens a new receiver for the next session
        ]

        client.receive_messages(1, lambda msg: True)
        client.receive_messages(1, lambda msg: True)
        self.assertEqual(self.service_bus_client.get_queue_receiver.call_count, 1)
        mock_renewer_1.close.assert_not_called()

        client.receive_messages(1, lambda msg: True)
        mock_renewer_1.close.assert_called_once_with(wait=True)

        client.receive_messages(1, lambda msg: True)
        self.assertEqual(self.service_bus_client.get_queue_receiver.call_count, 2)
        client.close()
        mock_renewer_2.close.assert_called_once_with(wait=True)

    @patch("message_bus_lib.message_receiver_client.AutoLockRenewer")
    @patch("time.sleep", return_value=None)
    def test_next_available_reused_receiver_uses_short_idle_timeout_for_queued_second_session(
        self, _sleep: MagicMock, mock_renewer_cls: MagicMock
    ) -> None:
        """When session A has one message and session B is queued, reusing session A's receiver
        must poll with the short idle timeout so session A releases quickly and session B is
        accepted on the next poll with the full wait time."""
        mock_renewer_a = MagicMock()
        mock_renewer_b = MagicMock()
        mock_renewer_cls.side_effect = [mock_renewer_a, mock_renewer_b]

        session_a_receiver = MagicMock(name="session_a_receiver")
        session_b_receiver = MagicMock(name="session_b_receiver")
        session_a_cm = MagicMock()
        session_a_cm.__enter__.return_value = session_a_receiver
        session_b_cm = MagicMock()
        session_b_cm.__enter__.return_value = session_b_receiver
        self.service_bus_client.get_queue_receiver.side_effect = [session_a_cm, session_b_cm]

        msg_a = create_message("session-a-msg-1")
        msg_b = create_message("session-b-msg-1")
        session_a_receiver.receive_messages.side_effect = [[msg_a], []]
        session_b_receiver.receive_messages.side_effect = [[msg_b]]

        processed: list[str] = []

        def record_message(msg: ServiceBusMessage) -> bool:
            processed.append(str(msg.message_id))
            return True

        client = MessageReceiverClient(
            self.service_bus_client,
            "test-queue",
            session_id=ServiceBusSessionFilter.NEXT_AVAILABLE,
            next_available_idle_wait_seconds=0.5,
        )

        # Poll 1: fresh NEXT_AVAILABLE receiver acquires session A using full MAX_WAIT_TIME_SECONDS.
        client.receive_messages(1, record_message)
        session_a_receiver.receive_messages.assert_called_with(
            max_message_count=1, max_wait_time=client.MAX_WAIT_TIME_SECONDS
        )
        mock_renewer_a.close.assert_not_called()

        # Poll 2: reused session A receiver uses short idle timeout (0.5s), sees empty, releases A.
        client.receive_messages(1, record_message)
        session_a_receiver.receive_messages.assert_called_with(max_message_count=1, max_wait_time=0.5)
        mock_renewer_a.close.assert_called_once_with(wait=True)

        # Poll 3: fresh NEXT_AVAILABLE receiver acquires queued session B using full MAX_WAIT_TIME_SECONDS.
        client.receive_messages(1, record_message)
        self.assertEqual(self.service_bus_client.get_queue_receiver.call_count, 2)
        session_b_receiver.receive_messages.assert_called_once_with(
            max_message_count=1, max_wait_time=client.MAX_WAIT_TIME_SECONDS
        )
        self.assertEqual(processed, ["session-a-msg-1", "session-b-msg-1"])

        client.close()
        mock_renewer_b.close.assert_called_once_with(wait=True)

    @patch("message_bus_lib.message_receiver_client.AutoLockRenewer")
    @patch("time.sleep", return_value=None)
    def test_fixed_session_reused_receiver_keeps_full_max_wait_time(
        self, _sleep: MagicMock, mock_renewer_cls: MagicMock
    ) -> None:
        """Reused fixed-session receivers continue using MAX_WAIT_TIME_SECONDS (not the short NEXT_AVAILABLE wait)."""
        mock_renewer_cls.return_value = MagicMock()
        self.sb_receiver.receive_messages.side_effect = [[create_message("1")], [create_message("2")]]

        self.message_receiver_client.receive_messages(1, lambda msg: True)
        self.message_receiver_client.receive_messages(1, lambda msg: True)

        self.assertEqual(
            [c.kwargs["max_wait_time"] for c in self.sb_receiver.receive_messages.call_args_list],
            [self.message_receiver_client.MAX_WAIT_TIME_SECONDS, self.message_receiver_client.MAX_WAIT_TIME_SECONDS],
        )
        self.message_receiver_client.close()

    @patch("message_bus_lib.message_receiver_client.time.monotonic")
    @patch("message_bus_lib.message_receiver_client.AutoLockRenewer")
    @patch("time.sleep", return_value=None)
    def test_session_receiver_recycled_proactively_before_renewal_ceiling(
        self, _sleep: MagicMock, mock_renewer_cls: MagicMock, mock_monotonic: MagicMock
    ) -> None:
        """Fixed-session receivers recycle once SESSION_RECEIVER_MAX_AGE_SECONDS elapses."""
        mock_renewer_1 = MagicMock()
        mock_renewer_2 = MagicMock()
        mock_renewer_cls.side_effect = [mock_renewer_1, mock_renewer_2]

        max_age = self.message_receiver_client.SESSION_RECEIVER_MAX_AGE_SECONDS
        # Poll 1 opens at t=100; Poll 2 at t=150 reuses; Poll 3 at t=100+max_age recycles and reopens.
        mock_monotonic.side_effect = [100.0, 150.0, 100.0 + max_age, 100.0 + max_age]
        self.sb_receiver.receive_messages.return_value = [create_message("1")]

        self.message_receiver_client.receive_messages(1, lambda msg: True)
        self.message_receiver_client.receive_messages(1, lambda msg: True)
        self.assertEqual(self.service_bus_client.get_queue_receiver.call_count, 1)
        mock_renewer_1.close.assert_not_called()

        self.message_receiver_client.receive_messages(1, lambda msg: True)
        mock_renewer_1.close.assert_called_once_with(wait=True)
        self.assertEqual(self.service_bus_client.get_queue_receiver.call_count, 2)
        self.message_receiver_client.close()
        mock_renewer_2.close.assert_called_once_with(wait=True)

    @patch("message_bus_lib.message_receiver_client.AutoLockRenewer")
    @patch("time.sleep", return_value=None)
    def test_autolock_renewer_closed_when_receiver_creation_raises(
        self, _sleep: MagicMock, mock_renewer_cls: MagicMock
    ) -> None:
        """AutoLockRenewer must be closed and retry scheduled when receiver creation raises."""
        mock_renewer = MagicMock()
        mock_renewer_cls.return_value = mock_renewer

        # Simulate an error during receiver __enter__ (e.g., network failure)
        self.service_bus_client.get_queue_receiver.return_value.__enter__.side_effect = RuntimeError(
            "Receiver creation failed"
        )

        # Should NOT raise — unexpected exceptions are now caught and retried
        self.message_receiver_client.receive_messages(1, lambda msg: True)

        # AutoLockRenewer must still be closed via the finally block
        mock_renewer.close.assert_called_once()
        # A retry must have been scheduled
        self.assertIsNotNone(self.message_receiver_client.next_retry_time)

    @patch("message_bus_lib.message_receiver_client.AutoLockRenewer")
    @patch("time.sleep", return_value=None)
    def test_autolock_renewer_closed_when_get_receiver_constructor_raises(
        self, _sleep: MagicMock, mock_renewer_cls: MagicMock
    ) -> None:
        """AutoLockRenewer must also be closed if get_queue_receiver() itself raises before __enter__."""
        mock_renewer = MagicMock()
        mock_renewer_cls.return_value = mock_renewer
        self.service_bus_client.get_queue_receiver.side_effect = RuntimeError("get_queue_receiver failed")

        self.message_receiver_client.receive_messages(1, lambda msg: True)

        mock_renewer.close.assert_called_once_with(wait=True)
        self.assertIsNotNone(self.message_receiver_client.next_retry_time)

    @patch("message_bus_lib.message_receiver_client.AutoLockRenewer")
    @patch("time.sleep", return_value=None)
    def test_autolock_renewer_closed_on_session_cannot_be_locked(
        self, _sleep: MagicMock, mock_renewer_cls: MagicMock
    ) -> None:
        """AutoLockRenewer must be closed when SessionCannotBeLockedError is raised."""
        mock_renewer = MagicMock()
        mock_renewer_cls.return_value = mock_renewer

        self.service_bus_client.get_queue_receiver.return_value.__enter__.side_effect = SessionCannotBeLockedError()

        # SessionCannotBeLockedError is caught internally; no exception should propagate.
        self.message_receiver_client.receive_messages(1, lambda msg: True)

        mock_renewer.close.assert_called_once()

    @patch("message_bus_lib.message_receiver_client.AutoLockRenewer")
    @patch("time.sleep", return_value=None)
    def test_autolock_renewer_not_created_without_session_id(
        self, _sleep: MagicMock, mock_renewer_cls: MagicMock
    ) -> None:
        """AutoLockRenewer must NOT be created when no session_id is provided."""
        # Create a client without a session_id
        client_without_session = MessageReceiverClient(self.service_bus_client, "test-queue")
        sb_receiver = self.service_bus_client.get_queue_receiver.return_value.__enter__.return_value
        sb_receiver.receive_messages.return_value = []

        client_without_session.receive_messages(1, lambda msg: True)

        mock_renewer_cls.assert_not_called()


class TestInvokeWithTraceContext(unittest.TestCase):
    """Tests for _invoke_with_trace_context value-normalisation logic."""

    def _make_client(self) -> MessageReceiverClient:
        sb_client = MagicMock()
        return MessageReceiverClient(sb_client, "test-queue", propagate_trace_context=True)

    def _make_message(self, props: dict | None) -> MagicMock:
        msg = MagicMock()
        msg.application_properties = props
        return msg

    @patch("message_bus_lib.message_receiver_client.otel_context.attach", return_value=object())
    @patch("message_bus_lib.message_receiver_client.otel_context.detach")
    @patch("message_bus_lib.message_receiver_client.extract_trace_context")
    def test_integer_value_in_application_properties_does_not_raise(
        self, mock_extract: MagicMock, _detach: MagicMock, _attach: MagicMock
    ) -> None:
        """Integer values in application_properties must be silently dropped so the
        W3C propagator never receives a non-string carrier value (regression for
        TypeError: expected string or bytes-like object, got 'int')."""
        mock_extract.return_value = MagicMock()

        client = self._make_client()
        # Use a real propagation header key to ensure the regression is exercised.
        msg = self._make_message({"traceparent": 42, "OtherProp": "hello"})

        result = client._invoke_with_trace_context(lambda m: True, msg)

        self.assertTrue(result)
        mock_extract.assert_called_once_with({"OtherProp": "hello"})
    def test_bytes_key_and_value_are_decoded(self) -> None:
        """Bytes keys and values should be decoded to str before being passed to extract."""
        client = self._make_client()
        msg = self._make_message({b"SomeProp": b"some-value"})

        result = client._invoke_with_trace_context(lambda m: True, msg)

        self.assertTrue(result)

    @patch("message_bus_lib.message_receiver_client.otel_context.attach", return_value=object())
    @patch("message_bus_lib.message_receiver_client.otel_context.detach")
    @patch("message_bus_lib.message_receiver_client.extract_trace_context")
    def test_none_application_properties_does_not_raise(
        self, mock_extract: MagicMock, _detach: MagicMock, _attach: MagicMock
    ) -> None:
        """None application_properties should be handled gracefully."""
        mock_extract.return_value = MagicMock()

        client = self._make_client()
        msg = self._make_message(None)

        result = client._invoke_with_trace_context(lambda m: True, msg)

        self.assertTrue(result)
        mock_extract.assert_called_once_with({})


class TestReceiverLifecycleAndHealth(unittest.TestCase):
    def setUp(self) -> None:
        self.sb_client = MagicMock()
        self.sb_receiver = self.sb_client.get_queue_receiver.return_value.__enter__.return_value

    def test_permanent_service_bus_errors_trigger_unhealthy_callback_at_threshold(self) -> None:
        from azure.servicebus.exceptions import ServiceBusAuthorizationError  # noqa: PLC0415

        on_unhealthy = MagicMock()
        client = MessageReceiverClient(self.sb_client, "test-queue")
        client.configure_lifecycle(on_unhealthy=on_unhealthy)
        self.sb_receiver.receive_messages.side_effect = ServiceBusAuthorizationError(message="RBAC missing")

        for _ in range(client.FATAL_ERROR_THRESHOLD - 1):
            client.next_retry_time = None
            client.receive_messages(1, lambda msg: True)
        on_unhealthy.assert_not_called()

        client.next_retry_time = None
        client.receive_messages(1, lambda msg: True)
        on_unhealthy.assert_called_once()
        self.assertIn("test-queue", on_unhealthy.call_args[0][0])

    def test_successful_poll_resets_consecutive_fatal_errors(self) -> None:
        from azure.servicebus.exceptions import MessagingEntityNotFoundError  # noqa: PLC0415

        on_unhealthy = MagicMock()
        client = MessageReceiverClient(self.sb_client, "test-queue")
        client.configure_lifecycle(on_unhealthy=on_unhealthy)
        self.sb_receiver.receive_messages.side_effect = [
            MessagingEntityNotFoundError(message="missing"),
            MessagingEntityNotFoundError(message="missing"),
            [],
            MessagingEntityNotFoundError(message="missing"),
        ]

        for _ in range(4):
            client.next_retry_time = None
            client.receive_messages(1, lambda msg: True)

        on_unhealthy.assert_not_called()

    def test_stop_event_interrupts_retry_sleep(self) -> None:
        import threading  # noqa: PLC0415
        import time  # noqa: PLC0415

        stop_event = threading.Event()
        stop_event.set()
        client = MessageReceiverClient(self.sb_client, "test-queue")
        client.configure_lifecycle(stop_event=stop_event)
        client.next_retry_time = time.time() + 60

        start = time.monotonic()
        ready = client._apply_delay_and_check_if_its_retry_time()
        elapsed = time.monotonic() - start

        self.assertFalse(ready)
        self.assertLess(elapsed, 0.5)


if __name__ == "__main__":
    unittest.main()
