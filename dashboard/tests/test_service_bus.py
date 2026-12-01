from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from dashboard.services.service_bus import get_namespace_snapshot


def test_namespace_snapshot_keeps_all_subscription_consumers() -> None:
    topic = {
        "name": "topic-a",
        "status": "Active",
        "active_message_count": 0,
        "dead_letter_message_count": 0,
        "scheduled_message_count": 0,
        "subscription_count": 1,
        "size_in_bytes": 0,
        "max_size_in_megabytes": 0,
    }
    consumers = {
        "topic-a": [
            {
                "name": "sub-a",
                "entity_name": "topic-a/sub-a",
                "consumer_apps": [
                    {
                        "app_name": "sender-one",
                        "microservice_id": "sender_one",
                        "workflow_id": "mpi-to-topic",
                    }
                ],
            },
            {
                "name": "sub-a",
                "entity_name": "topic-a/sub-a",
                "consumer_apps": [
                    {
                        "app_name": "sender-two",
                        "microservice_id": "sender_two",
                        "workflow_id": "mpi-to-topic",
                    }
                ],
            },
        ]
    }

    with (
        patch("dashboard.services.service_bus.get_queues", return_value=[]),
        patch("dashboard.services.service_bus.get_topics", return_value=[topic]),
        patch("dashboard.services.service_bus.get_subscriptions", return_value=[]),
        patch("dashboard.services.arm.get_subscription_consumers_by_topic", return_value=consumers),
    ):
        snapshot = get_namespace_snapshot()

    subscription = snapshot["topics"][0]["subscriptions"][0]
    assert [app["app_name"] for app in subscription["consumer_apps"]] == ["sender-one", "sender-two"]


def test_namespace_snapshot_fetches_topic_subscriptions_in_parallel() -> None:
    import threading  # noqa: PLC0415

    topics = [
        {
            "name": f"topic-{i}",
            "status": "Active",
            "active_message_count": 0,
            "dead_letter_message_count": 0,
            "scheduled_message_count": 0,
            "subscription_count": 1,
            "size_in_bytes": 0,
            "max_size_in_megabytes": 0,
        }
        for i in range(3)
    ]
    barrier = threading.Barrier(3, timeout=2.0)

    def _parallel_get_subs(topic_name: str) -> list[dict]:
        barrier.wait()
        return [
            {
                "name": f"sub-{topic_name}",
                "status": "Active",
                "active_message_count": 1,
                "dead_letter_message_count": 0,
                "message_count": 1,
            }
        ]

    with (
        patch("dashboard.services.service_bus.get_queues", return_value=[]),
        patch("dashboard.services.service_bus.get_topics", return_value=topics),
        patch("dashboard.services.service_bus.get_subscriptions", side_effect=_parallel_get_subs),
        patch("dashboard.services.arm.get_subscription_consumers_by_topic", return_value={}),
    ):
        snapshot = get_namespace_snapshot()

    assert [t["name"] for t in snapshot["topics"]] == ["topic-0", "topic-1", "topic-2"]
    assert snapshot["kpis"]["subscription_count"] == 3
    assert snapshot["kpis"]["subscription_active_messages"] == 3


def test_get_client_reuses_singleton_per_subscription() -> None:
    from dashboard.services import service_bus  # noqa: PLC0415

    with (
        patch.object(service_bus.config, "AZURE_SUBSCRIPTION_ID", "sub-a"),
        patch("dashboard.services.service_bus.get_azure_credential", return_value=object()),
        patch("dashboard.services.service_bus.ServiceBusManagementClient") as mock_cls,
    ):
        c1 = service_bus._get_client()
        c2 = service_bus._get_client()

    assert c1 is c2
    mock_cls.assert_called_once()


def test_get_message_metrics_uses_shared_logs_client_without_tolower() -> None:
    from types import SimpleNamespace  # noqa: PLC0415
    from unittest.mock import MagicMock  # noqa: PLC0415

    from azure.monitor.query import LogsQueryStatus  # noqa: PLC0415

    from dashboard.services import service_bus  # noqa: PLC0415

    mock_client = MagicMock()
    mock_client.query_workspace.return_value = SimpleNamespace(
        status=LogsQueryStatus.SUCCESS,
        tables=[SimpleNamespace(rows=[])],
    )

    with (
        patch.object(service_bus.config, "AZURE_LOG_ANALYTICS_WORKSPACE_ID", "ws-1"),
        patch.object(service_bus.config, "AZURE_SERVICE_BUS_NAMESPACE", "sbns-dev"),
        patch("dashboard.services.service_bus._get_logs_client", return_value=mock_client),
    ):
        service_bus.get_message_metrics(timespan_hours=24, entity_type="queue", entity_name="pre-phw-transform")

    query = mock_client.query_workspace.call_args.kwargs["query"]
    assert "tolower(" not in query
    assert "Resource =~ 'sbns-dev'" in query
    assert "ResourceId endswith '/queues/pre-phw-transform'" in query


def test_get_message_metrics_uses_exact_suffix_for_topics_and_subscriptions() -> None:
    from azure.monitor.query import LogsQueryStatus  # noqa: PLC0415

    from dashboard.services import service_bus  # noqa: PLC0415

    mock_client = MagicMock()
    mock_client.query_workspace.return_value = SimpleNamespace(
        status=LogsQueryStatus.SUCCESS,
        tables=[SimpleNamespace(rows=[])],
    )

    with (
        patch.object(service_bus.config, "AZURE_LOG_ANALYTICS_WORKSPACE_ID", "ws-1"),
        patch.object(service_bus.config, "AZURE_SERVICE_BUS_NAMESPACE", "sbns-dev"),
        patch("dashboard.services.service_bus._get_logs_client", return_value=mock_client),
    ):
        service_bus.get_message_metrics(timespan_hours=6, entity_type="topic", entity_name="sbt-phw")
        topic_query = mock_client.query_workspace.call_args.kwargs["query"]

        service_bus.get_message_metrics(
            timespan_hours=6, entity_type="subscription", entity_name="sbt-phw/sbs-phw-tfmr"
        )
        sub_query = mock_client.query_workspace.call_args.kwargs["query"]

    assert "ResourceId endswith '/topics/sbt-phw'" in topic_query
    assert "contains '/topics/" not in topic_query
    assert "ResourceId endswith '/topics/sbt-phw/subscriptions/sbs-phw-tfmr'" in sub_query
    assert "contains '/subscriptions/" not in sub_query


def test_demo_mode_namespace_snapshot_includes_topics_subscriptions_and_consumers() -> None:
    from dashboard.services import service_bus  # noqa: PLC0415

    with patch.object(service_bus.config, "DEMO_MODE", True):
        snapshot = get_namespace_snapshot()

    assert len(snapshot["queues"]) > 0
    assert len(snapshot["topics"]) >= 2
    mpi_topic = next(t for t in snapshot["topics"] if t["name"] == "demo-sbt-mpi-hl7-input")
    sub_names = [s["name"] for s in mpi_topic["subscriptions"]]
    assert sub_names == ["downstream-a", "downstream-b", "downstream-c"]
    sub_a = next(s for s in mpi_topic["subscriptions"] if s["name"] == "downstream-a")
    assert len(sub_a["consumer_apps"]) == 1
    assert snapshot["kpis"]["subscription_count"] == 5


def test_get_queue_names_does_not_cache_empty_results_and_respects_invalidation() -> None:
    from dashboard.services import service_bus  # noqa: PLC0415

    with patch.object(
        service_bus,
        "get_queues",
        side_effect=[[], [{"name": "sbq-a"}], [{"name": "sbq-b"}]],
    ) as mock_get:
        assert service_bus.get_queue_names() == []
        # Empty result must not be cached — next call retries immediately.
        assert service_bus.get_queue_names() == ["sbq-a"]
        # Non-empty result is served from TTL cache.
        assert service_bus.get_queue_names() == ["sbq-a"]
        assert mock_get.call_count == 2

        service_bus.invalidate_name_caches()
        assert service_bus.get_queue_names() == ["sbq-b"]
        assert mock_get.call_count == 3


def test_get_queues_preserves_last_known_good_snapshot_on_transient_error() -> None:
    from dashboard.services import service_bus  # noqa: PLC0415

    q_obj = SimpleNamespace(
        name="sbq-phw",
        status="Active",
        count_details=SimpleNamespace(
            active_message_count=5,
            dead_letter_message_count=1,
            scheduled_message_count=0,
        ),
        message_count=6,
        size_in_bytes=1024,
        max_size_in_megabytes=1024,
    )
    client = SimpleNamespace(
        queues=SimpleNamespace(
            list_by_namespace=MagicMock(side_effect=[[q_obj], RuntimeError("ARM 503")])
        )
    )

    with (
        patch.object(service_bus.config, "AZURE_SUBSCRIPTION_ID", "sub-1"),
        patch.object(service_bus.config, "AZURE_RESOURCE_GROUP", "rg-1"),
        patch.object(service_bus.config, "AZURE_SERVICE_BUS_NAMESPACE", "sb-1"),
        patch.object(service_bus, "_get_client", return_value=client),
    ):
        first = service_bus.get_queues()
        second = service_bus.get_queues()

    assert len(first) == 1
    assert first[0]["name"] == "sbq-phw"
    assert "stale" not in first[0]
    assert len(second) == 1
    assert second[0]["stale"] is True
    assert second[0]["observed_at"]
    assert {k: v for k, v in second[0].items() if k not in ("stale", "observed_at")} == first[0]
    assert second is not first


def test_get_queues_expires_stale_fallback_after_max_age() -> None:
    from dashboard.services import service_bus  # noqa: PLC0415

    q_obj = SimpleNamespace(
        name="sbq-phw",
        status="Active",
        count_details=SimpleNamespace(
            active_message_count=0,
            dead_letter_message_count=0,
            scheduled_message_count=0,
        ),
        message_count=0,
        size_in_bytes=0,
        max_size_in_megabytes=1024,
    )
    client = SimpleNamespace(
        queues=SimpleNamespace(
            list_by_namespace=MagicMock(side_effect=[[q_obj], RuntimeError("ARM 503")])
        )
    )

    with (
        patch.object(service_bus.config, "AZURE_SUBSCRIPTION_ID", "sub-1"),
        patch.object(service_bus.config, "AZURE_RESOURCE_GROUP", "rg-1"),
        patch.object(service_bus.config, "AZURE_SERVICE_BUS_NAMESPACE", "sb-1"),
        patch.object(service_bus, "_get_client", return_value=client),
    ):
        assert len(service_bus.get_queues()) == 1
        # Simulate fallback cache older than _LAST_GOOD_MAX_AGE_SECONDS.
        assert service_bus._last_good_queues is not None
        items, _ts, observed_at = service_bus._last_good_queues
        service_bus._last_good_queues = (items, -service_bus._LAST_GOOD_MAX_AGE_SECONDS - 10.0, observed_at)
        assert service_bus.get_queues() == []
        assert service_bus._last_good_queues is None


def test_namespace_snapshot_marks_stale_entities_unknown() -> None:
    from dashboard.services import service_bus  # noqa: PLC0415

    stale_queue = {
        "name": "sbq-phw",
        "status": "Active",
        "active_message_count": 0,
        "dead_letter_message_count": 0,
        "stale": True,
        "observed_at": "2026-06-24T12:00:00+00:00",
    }
    stale_topic = {
        "name": "sbt-mpi",
        "status": "Active",
        "active_message_count": 0,
        "dead_letter_message_count": 0,
        "stale": True,
        "observed_at": "2026-06-24T12:00:00+00:00",
    }

    with (
        patch.object(service_bus, "get_queues", return_value=[stale_queue]),
        patch.object(service_bus, "get_topics", return_value=[stale_topic]),
        patch.object(service_bus, "get_subscriptions", return_value=[]),
        patch("dashboard.services.arm.get_subscription_consumers_by_topic", return_value={}),
    ):
        snapshot = service_bus.get_namespace_snapshot()

    assert snapshot["stale"] is True
    assert snapshot["queues"][0]["health"] == "unknown"
    assert snapshot["topics"][0]["health"] == "unknown"
