# When to Mock

Mock at **system boundaries** only:

- External APIs & Azure services (Azure Service Bus, Azure Monitor / Log Analytics, Cosmos DB, SOAP/HTTP endpoints, MLLP sockets)
- Databases (prefer local stand-ins or in-memory fakes when practical)
- Time / randomness
- File system (when isolating side effects)

Don't mock:

- Your own pure functions or domain helpers (e.g. HL7 parsers, mappers, flow-health calculators)
- Internal collaborators inside the module under test
- Anything you control that can run cheaply in-memory

## Designing for Mockability

At system boundaries, design interfaces that are easy to substitute in `unittest` / `pytest`:

**1. Use dependency injection**

Accept external clients as constructor or function arguments rather than instantiating them inside the function:

```python
# Easy to test (inject a fake/mock client at the seam)
def send_to_queue(payload: str, sender: QueueSender) -> None:
    sender.send_message(payload)

# Hard to test (constructs Azure client internally, forcing module patching)
def send_to_queue(payload: str) -> None:
    client = ServiceBusClient.from_connection_string(os.environ["SERVICE_BUS_CONNECTION_STRING"])
    with client.get_queue_sender("post-phw-transform") as sender:
        sender.send_message(payload)
```

**2. Prefer small typed protocols over generic request wrappers**

Expose focused methods for each external operation instead of one generic method with branching inside mocks:

```python
# GOOD: Each method is small, typed, and independently substitutable
class QueueMetricsClient(Protocol):
    def get_active_count(self, queue_name: str) -> int: ...
    def get_dead_letter_count(self, queue_name: str) -> int: ...

# BAD: Mocking requires conditional URL/action routing inside side_effect
class GenericAzureClient(Protocol):
    def request(self, method: str, url: str, **kwargs: object) -> dict[str, object]: ...
```

The focused protocol approach means:

- Each fake/mock returns one concrete shape
- No brittle `side_effect` branching in test setup
- Clearer MyPy checking across both `<pkg>/` and `tests/`
- Immediately obvious which external operations a test exercises
