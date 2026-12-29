import threading
import time
import unittest
from typing import Any, Callable, List, Sequence
from unittest.mock import MagicMock, call, patch

from azure.servicebus import ServiceBusMessage
from azure.servicebus.exceptions import (
    MessageSizeExceededError,
    OperationTimeoutError,
    ServiceBusError,
)

from message_bus_lib.message_sender_client import MessageSenderClient, warmup_senders


class TestMessageSenderClient(unittest.TestCase):
    def setUp(self) -> None:
        self.TOPIC_NAME = "test-topic"
        self.service_bus_sender_client = MagicMock()
        self.message_sender_client = MessageSenderClient(self.service_bus_sender_client, self.TOPIC_NAME)

    def test_send_message_sends_message_to_service_bus_without_session(self) -> None:
        # Arrange
        message = b"Test Message"

        # Act
        self.message_sender_client.send_message(message)

        # Assert
        self.service_bus_sender_client.send_messages.assert_called_once()
        messge_sent = self.service_bus_sender_client.send_messages.call_args[0][0]
        self.assertIsNone(messge_sent.session_id)

    def test_send_message_with_session(self) -> None:
        # Arrange
        message = b"Test Message"
        session_id = "test-session-id"
        message_sender_client = MessageSenderClient(
            self.service_bus_sender_client, self.TOPIC_NAME, session_id=session_id
        )

        # Act
        message_sender_client.send_message(message)

        # Assert
        self.service_bus_sender_client.send_messages.assert_called_once()
        messge_sent = self.service_bus_sender_client.send_messages.call_args[0][0]
        self.assertEqual(messge_sent.session_id, session_id)

    @patch("message_bus_lib.message_sender_client.time.sleep")
    def test_send_message_retries_and_raises_on_operation_timeout(self, mock_sleep: MagicMock) -> None:
        # Arrange
        message = b"Test Message"
        self.service_bus_sender_client.send_messages = MagicMock(
            side_effect=OperationTimeoutError(message="Send timed out")
        )

        # Act & Assert
        with self.assertRaises(OperationTimeoutError):
            self.message_sender_client.send_message(message)

        self.assertEqual(self.service_bus_sender_client.send_messages.call_count, 3)
        self.assertEqual(mock_sleep.call_args_list, [call(0.25), call(0.5)])

    @patch("message_bus_lib.message_sender_client.time.sleep")
    def test_send_message_succeeds_after_transient_operation_timeout(self, mock_sleep: MagicMock) -> None:
        # Arrange
        message = b"Test Message"
        self.service_bus_sender_client.send_messages = MagicMock(
            side_effect=[OperationTimeoutError(message="Transient timeout"), None]
        )

        # Act
        self.message_sender_client.send_message(message)

        # Assert
        self.assertEqual(self.service_bus_sender_client.send_messages.call_count, 2)
        mock_sleep.assert_called_once_with(0.25)

    def test_exit_service_bus_sender_client_closed(self) -> None:
        # Arrange
        exc_type = ValueError
        exc_value = ValueError("test error")
        exc_traceback = None

        # Act
        self.message_sender_client.__exit__(exc_type, exc_value, exc_traceback)

        # Assert
        self.service_bus_sender_client.close.assert_called_once()

    def _create_slow_operation(self) -> Callable[..., None]:
        """Creates a slow operation that fails if accessed concurrently."""
        lock = threading.Lock()
        is_running = False

        def slow_operation(*args: Any) -> None:
            nonlocal is_running
            with lock:
                if is_running:
                    raise AttributeError("'NoneType' object has no attribute 'client_ready'")
                is_running = True
            try:
                time.sleep(0.05)  # 50ms delay to ensure overlap would occur without lock
            finally:
                with lock:
                    is_running = False

        return slow_operation

    def _run_concurrent_operations(self, operations: List[Callable[[], None]]) -> List[Exception]:
        """Helper method to run multiple operations concurrently and collect errors."""
        errors: List[Exception] = []
        errors_lock = threading.Lock()
        threads: List[threading.Thread] = []

        def run_with_error_capture(operation: Callable[[], None]) -> None:
            try:
                operation()
            except Exception as e:
                with errors_lock:
                    errors.append(e)

        for operation in operations:
            thread = threading.Thread(target=run_with_error_capture, args=(operation,))
            threads.append(thread)

        for thread in threads:
            thread.start()

        for thread in threads:
            thread.join()

        return errors

    def test_send_message_thread_safety(self) -> None:
        """Test that concurrent send_message() calls are serialized by the lock."""
        # Arrange
        self.service_bus_sender_client.send_messages = MagicMock(side_effect=self._create_slow_operation())

        num_threads = 5
        operations = [lambda: self.message_sender_client.send_message(b"Thread Safe Test")] * num_threads

        # Act
        errors = self._run_concurrent_operations(operations)

        # Assert
        if errors:
            self.fail(f"Thread safety test failed. Concurrent access exceptions occurred: {errors[0]}")
        self.assertEqual(self.service_bus_sender_client.send_messages.call_count, num_threads)

    def test_close_thread_safety(self) -> None:
        """Test that concurrent close() calls are serialized by the lock."""
        # Arrange
        self.service_bus_sender_client.close = MagicMock(side_effect=self._create_slow_operation())

        num_threads = 5
        operations = [self.message_sender_client.close] * num_threads

        # Act
        errors = self._run_concurrent_operations(operations)

        # Assert
        if errors:
            self.fail(f"Thread safety test failed. Concurrent access exceptions occurred: {errors[0]}")
        self.assertEqual(self.service_bus_sender_client.close.call_count, num_threads)

    def test_send_text_message_sends_encoded_message(self) -> None:
        # Arrange
        message_text = "Hello World"

        # Act
        self.message_sender_client.send_text_message(message_text)

        # Assert
        self.service_bus_sender_client.send_messages.assert_called_once()

    def test_send_message_with_custom_properties(self) -> None:
        # Arrange
        message = b"Test Message"
        custom_properties = {"key": "value"}

        # Act
        self.message_sender_client.send_message(message, custom_properties)

        # Assert
        self.service_bus_sender_client.send_messages.assert_called_once()
        message_sent = self.service_bus_sender_client.send_messages.call_args[0][0]
        self.assertEqual(message_sent.application_properties, {"key": "value"})

    def test_send_message_sets_message_id(self) -> None:
        # Arrange
        message = b"Test Message"
        expected_message_id = "MSG-CONTROL-001"

        # Act
        self.message_sender_client.send_message(message, message_id=expected_message_id)

        # Assert
        self.service_bus_sender_client.send_messages.assert_called_once()
        message_sent = self.service_bus_sender_client.send_messages.call_args[0][0]
        self.assertEqual(message_sent.message_id, expected_message_id)

    def test_send_message_without_message_id_leaves_default(self) -> None:
        # Arrange
        message = b"Test Message"

        # Act
        self.message_sender_client.send_message(message)

        # Assert — when no message_id is supplied the SDK auto-generates one (a UUID);
        # we verify we are not overriding it with an explicit value.
        self.service_bus_sender_client.send_messages.assert_called_once()
        message_sent = self.service_bus_sender_client.send_messages.call_args[0][0]
        self.assertNotEqual(message_sent.message_id, "custom-id")

    def test_send_message_raises_message_size_exceeded_error(self) -> None:
        # Arrange
        message = b"Test Message"
        self.service_bus_sender_client.send_messages = MagicMock(side_effect=MessageSizeExceededError())

        # Act & Assert
        with self.assertRaises(MessageSizeExceededError):
            self.message_sender_client.send_message(message)

        # Verify it does not retry for MessageSizeExceededError
        self.assertEqual(self.service_bus_sender_client.send_messages.call_count, 1)

    @patch("message_bus_lib.message_sender_client.time.sleep")
    def test_send_message_raises_service_bus_error_after_retries(self, mock_sleep: MagicMock) -> None:
        # Arrange
        message = b"Test Message"
        self.service_bus_sender_client.send_messages = MagicMock(side_effect=ServiceBusError("Connection failed"))

        # Act & Assert
        with self.assertRaises(ServiceBusError):
            self.message_sender_client.send_message(message)

        # Verify it retried 3 times (MAX_SERVICE_BUS_RETRIES) with exponential backoff
        self.assertEqual(self.service_bus_sender_client.send_messages.call_count, 3)
        self.assertEqual(mock_sleep.call_args_list, [call(0.25), call(0.5)])

    def test_send_message_recreates_sender_on_stale_amqp_error(self) -> None:
        # Arrange
        stale_error = AttributeError("'NoneType' object has no attribute 'create_receiver_link'")
        replacement_sender = MagicMock()
        self.service_bus_sender_client.send_messages = MagicMock(side_effect=[stale_error, None])
        replacement_sender.send_messages = MagicMock(return_value=None)

        recreate_sender = MagicMock(return_value=replacement_sender)
        sender_client = MessageSenderClient(
            self.service_bus_sender_client,
            self.TOPIC_NAME,
            recreate_sender=recreate_sender,
        )

        # Act
        sender_client.send_message(b"Test Message")

        # Assert
        self.service_bus_sender_client.close.assert_called_once()
        recreate_sender.assert_called_once_with()
        replacement_sender.send_messages.assert_called_once()

    def test_send_message_raises_when_stale_amqp_error_and_recreate_unavailable(self) -> None:
        # Arrange
        stale_error = AttributeError("'NoneType' object has no attribute 'create_receiver_link'")
        self.service_bus_sender_client.send_messages = MagicMock(side_effect=stale_error)

        # Act / Assert
        with self.assertRaises(AttributeError):
            self.message_sender_client.send_message(b"Test Message")

    def test_send_message_raises_when_sender_recreate_fails(self) -> None:
        # Arrange
        stale_error = AttributeError("'NoneType' object has no attribute 'create_receiver_link'")
        self.service_bus_sender_client.send_messages = MagicMock(side_effect=stale_error)

        recreate_sender = MagicMock(side_effect=RuntimeError("recreate failed"))
        sender_client = MessageSenderClient(
            self.service_bus_sender_client,
            self.TOPIC_NAME,
            recreate_sender=recreate_sender,
        )

        # Act / Assert
        with self.assertRaises(AttributeError):
            sender_client.send_message(b"Test Message")

        recreate_sender.assert_called_once_with()

    def test_context_manager_enter(self) -> None:
        # Act
        result = self.message_sender_client.__enter__()

        # Assert
        self.assertEqual(result, self.message_sender_client)

    def test_close_method(self) -> None:
        # Act
        self.message_sender_client.close()

        # Assert
        self.service_bus_sender_client.close.assert_called_once()

    def test_warmup_opens_sender_via_create_message_batch(self) -> None:
        result = self.message_sender_client.warmup(timeout=2.0)

        self.assertTrue(result)
        self.service_bus_sender_client.create_message_batch.assert_called_once_with()

    def test_warmup_returns_false_and_does_not_raise_on_error(self) -> None:
        self.service_bus_sender_client.create_message_batch.side_effect = ServiceBusError("auth failed")

        result = self.message_sender_client.warmup(timeout=2.0)

        self.assertFalse(result)
        self.service_bus_sender_client.create_message_batch.assert_called_once_with()

    def test_warmup_returns_false_on_timeout_without_blocking_startup(self) -> None:
        release = threading.Event()
        recreate_sender = MagicMock(name="recreate_sender")
        self.service_bus_sender_client.create_message_batch.side_effect = lambda: release.wait(timeout=2.0)
        client = MessageSenderClient(
            self.service_bus_sender_client,
            self.TOPIC_NAME,
            recreate_sender=recreate_sender,
        )

        try:
            start = time.monotonic()
            result = client.warmup(timeout=0.05)
            elapsed = time.monotonic() - start
            self.assertFalse(result)
            self.assertLess(elapsed, 1.0)
            # Timeout must NOT call destructive recreate_sender (would close sibling senders on shared client).
            recreate_sender.assert_not_called()
            # close() must not block behind the stalled warm-up worker's lock.
            close_start = time.monotonic()
            client.close()
            self.assertLess(time.monotonic() - close_start, 1.0)
            self.service_bus_sender_client.close.assert_called_once()
        finally:
            release.set()

    def test_warmup_timeout_isolates_stalled_sender_and_allows_immediate_send_and_close(self) -> None:
        release = threading.Event()
        detached_closed = threading.Event()
        stalled_sender = MagicMock(name="stalled_sender")
        replacement_sender = MagicMock(name="replacement_sender")

        stalled_sender.create_message_batch.side_effect = lambda: release.wait(timeout=2.0)
        stalled_sender.close.side_effect = detached_closed.set

        client = MessageSenderClient(
            stalled_sender,
            self.TOPIC_NAME,
            create_fresh_sender=lambda: replacement_sender,
        )

        try:
            result = client.warmup(timeout=0.05)
            self.assertFalse(result)
            self.assertIs(client.sender, replacement_sender)

            # Live sends and close use the isolated replacement immediately without blocking.
            start = time.monotonic()
            client.send_message(b"live-payload")
            client.close()
            self.assertLess(time.monotonic() - start, 1.0)

            replacement_sender.send_messages.assert_called_once()
            replacement_sender.close.assert_called_once()
            stalled_sender.send_messages.assert_not_called()
            stalled_sender.close.assert_not_called()
        finally:
            release.set()

        # Once the stalled warm-up worker unwinds, it closes the detached sender to avoid leaks.
        self.assertTrue(detached_closed.wait(timeout=2.0))
        stalled_sender.close.assert_called_once()

    def test_warmup_timeout_handles_fresh_sender_builder_failure(self) -> None:
        release = threading.Event()
        stalled_sender = MagicMock(name="stalled_sender")
        stalled_sender.create_message_batch.side_effect = lambda: release.wait(timeout=2.0)

        def failing_builder() -> Any:
            raise RuntimeError("builder unavailable")

        client = MessageSenderClient(
            stalled_sender,
            self.TOPIC_NAME,
            create_fresh_sender=failing_builder,
        )
        try:
            result = client.warmup(timeout=0.05)
            self.assertFalse(result)
            self.assertIs(client.sender, stalled_sender)
        finally:
            release.set()

    def test_warmup_timeout_discards_unused_replacement_when_worker_finishes_in_race(self) -> None:
        release = threading.Event()
        worker_done = threading.Event()
        original_sender = MagicMock(name="original_sender")
        unused_replacement = MagicMock(name="unused_replacement")

        def slow_open() -> None:
            release.wait(timeout=2.0)
            worker_done.set()

        original_sender.create_message_batch.side_effect = slow_open

        def racing_builder() -> Any:
            # Simulate the worker finishing between join() timeout and taking state_lock.
            release.set()
            worker_done.wait(timeout=2.0)
            time.sleep(0.02)
            return unused_replacement

        client = MessageSenderClient(
            original_sender,
            self.TOPIC_NAME,
            create_fresh_sender=racing_builder,
        )

        result = client.warmup(timeout=0.05)
        self.assertTrue(result)
        self.assertIs(client.sender, original_sender)
        unused_replacement.close.assert_called_once()
        original_sender.close.assert_not_called()

    def test_warmup_senders_runs_multiple_clients_in_parallel(self) -> None:
        barrier = threading.Barrier(2, timeout=2.0)
        client_a = MagicMock()
        client_b = MagicMock()
        client_a.warmup.side_effect = barrier.wait
        client_b.warmup.side_effect = barrier.wait

        # Barrier only releases if both warmups execute concurrently on separate threads.
        warmup_senders([client_a, None, client_b])

        client_a.warmup.assert_called_once_with()
        client_b.warmup.assert_called_once_with()

    def test_warmup_rejects_non_positive_timeout(self) -> None:
        with self.assertRaises(ValueError):
            self.message_sender_client.warmup(timeout=0)
        with self.assertRaises(ValueError):
            self.message_sender_client.warmup(timeout=-1.0)


class TestSendMessageBatch(unittest.TestCase):
    """Tests for the send_message_batch auto-split batching method."""

    def setUp(self) -> None:
        self.queue_name = "test-queue"
        self.service_bus_sender = MagicMock()
        self.client = MessageSenderClient(self.service_bus_sender, self.queue_name)

    @staticmethod
    def _make_messages(count: int) -> Sequence[ServiceBusMessage]:
        return [ServiceBusMessage(body=f"payload-{i}") for i in range(count)]

    def test_send_message_batch_sends_all_in_single_batch(self) -> None:
        mock_batch = MagicMock()
        self.service_bus_sender.create_message_batch.return_value = mock_batch

        messages = self._make_messages(3)
        total = self.client.send_message_batch(messages)

        self.assertEqual(mock_batch.add_message.call_count, 3)
        self.service_bus_sender.send_messages.assert_called_once_with(mock_batch)
        self.assertEqual(total, 3)

    def test_send_message_batch_auto_splits_when_full(self) -> None:
        """When add_message raises MessageSizeExceededError, flush and start new batch."""
        mock_batch_1 = MagicMock()
        add_call_count = 0

        def add_side_effect(msg: Any) -> None:
            nonlocal add_call_count
            add_call_count += 1
            if add_call_count == 3:
                raise MessageSizeExceededError()

        mock_batch_1.add_message.side_effect = add_side_effect
        mock_batch_2 = MagicMock()
        self.service_bus_sender.create_message_batch.side_effect = [mock_batch_1, mock_batch_2]

        messages = self._make_messages(3)
        total = self.client.send_message_batch(messages)

        send_calls = self.service_bus_sender.send_messages.call_args_list
        self.assertEqual(len(send_calls), 2)
        self.assertEqual(total, 3)

    def test_send_message_batch_raises_when_single_message_too_large(self) -> None:
        """When a single message exceeds max size on an empty batch, raise ValueError."""
        mock_batch = MagicMock()
        mock_batch.add_message.side_effect = MessageSizeExceededError()
        self.service_bus_sender.create_message_batch.return_value = mock_batch

        messages = self._make_messages(1)
        with self.assertRaises(ValueError) as ctx:
            self.client.send_message_batch(messages)

        self.assertIn("exceeds Service Bus max message size", str(ctx.exception))

    def test_send_message_batch_raises_message_size_exceeded_when_oversized_message_follows_flush(self) -> None:
        """MessageSizeExceededError propagates uncaught when a message triggers a flush
        but is also too large for the fresh empty batch.
          - Message A fits in batch_1 (messages_in_batch = 1)
          - Message B fails on batch_1 because it is full — batch_1 is flushed, batch_2 created
          - Message B also fails on batch_2 (empty) — it is oversized
        MessageSizeExceededError is also a ValueError via inheritance.
        """
        mock_batch_1 = MagicMock()
        add_call_count = 0

        def batch_1_add_side_effect(msg: Any) -> None:
            nonlocal add_call_count
            add_call_count += 1
            if add_call_count == 2:
                raise MessageSizeExceededError()  # batch_1 is full; B does not fit

        mock_batch_1.add_message.side_effect = batch_1_add_side_effect

        # Message B is also too large — fails on the empty batch_2 too
        mock_batch_2 = MagicMock()
        mock_batch_2.add_message.side_effect = MessageSizeExceededError()

        self.service_bus_sender.create_message_batch.side_effect = [mock_batch_1, mock_batch_2]

        messages = self._make_messages(2)

        # MessageSizeExceededError from the unchecked add_message on batch_2
        with self.assertRaises(MessageSizeExceededError):
            self.client.send_message_batch(messages)

        # batch_1 (containing message A) was flushed before the error
        self.service_bus_sender.send_messages.assert_called_once_with(mock_batch_1)

    def test_send_message_batch_returns_zero_for_empty_list(self) -> None:
        mock_batch = MagicMock()
        self.service_bus_sender.create_message_batch.return_value = mock_batch

        total = self.client.send_message_batch([])

        self.assertEqual(total, 0)
        self.service_bus_sender.send_messages.assert_not_called()


if __name__ == "__main__":
    unittest.main()
