# Good and Bad Tests

Match the test framework used by the component you're editing: `unittest` for services and `shared_libs/*`, `pytest` for `dashboard/` and `mock_receivers/http_mock_receiver/`.

## Good Tests

**Integration-style**: Test through real public interfaces, not mocks of internal collaborators.

```python
# GOOD: Tests observable behavior through the public interface
class TestMessageRouter(unittest.TestCase):
    def test_valid_adt_message_is_transformed_and_enqueued(self) -> None:
        bus = InMemoryMessageBus()
        processor = MessageProcessor(transformer=PhwTransformer(), bus=bus)

        result = processor.handle(SAMPLE_PHW_ADT_A01)

        self.assertEqual(result.status, "sent")
        self.assertEqual(len(bus.sent_messages("post-phw-transform")), 1)
```

Characteristics:

- Tests behavior callers/downstream systems care about
- Uses public interfaces only
- Survives internal refactors
- Describes WHAT, not HOW
- One logical assertion per test

## Bad Tests

**Implementation-detail tests**: Coupled to internal structure.

```python
# BAD: Tests internal call wiring rather than behavior
class TestMessageRouter(unittest.TestCase):
    def test_handle_calls_internal_helpers(self) -> None:
        processor = MessageProcessor(transformer=MagicMock(), bus=MagicMock())
        with patch.object(processor, "_parse_pid_segment") as mock_parse:
            processor.handle(SAMPLE_PHW_ADT_A01)
            mock_parse.assert_called_once()
```

Red flags:

- Mocking internal collaborators or private helpers (`_method`)
- Testing private methods directly
- Asserting on exact internal call counts/order when callers don't depend on them
- Test breaks when refactoring without behavior change
- Test name describes HOW not WHAT
- Verifying through external side channels instead of the interface

```python
# BAD: Bypasses the store interface to assert raw internal representation
def test_save_alarm_config_writes_document() -> None:
    store.save_alarm_config("alarm1", {"enabled": True})
    raw = fake_container._items["alarm1"]
    assert raw["enabled"] is True

# GOOD: Verifies through the public interface
def test_saved_alarm_config_is_retrievable() -> None:
    store.save_alarm_config("alarm1", {"enabled": True})
    assert store.get_alarm_config("alarm1") == {"enabled": True}
```

**Tautological tests**: Expected value restates the implementation, so the test passes by construction.

```python
# BAD: Expected value is recomputed the way the code computes it
def test_total_queue_depth_sums_counts(self) -> None:
    counts = [10, 5, 3]
    self.assertEqual(total_queue_depth(counts), sum(counts))

# GOOD: Expected value is an independent, known literal
def test_total_queue_depth_sums_counts(self) -> None:
    self.assertEqual(total_queue_depth([10, 5, 3]), 18)
```
