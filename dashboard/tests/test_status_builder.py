from __future__ import annotations

from unittest.mock import patch

from dashboard.services.status_builder import build_status


def test_subscription_dlq_affects_namespace_kpis() -> None:
    namespace_snapshot = {
        "queues": [],
        "topics": [
            {
                "name": "topic-a",
                "active_message_count": 0,
                "dead_letter_message_count": 0,
                "subscriptions": [
                    {
                        "name": "sub-a",
                        "active_message_count": 3,
                        "dead_letter_message_count": 2,
                    }
                ],
            }
        ],
        "kpis": {
            "queue_active_messages": 0,
            "queue_dead_letter_messages": 0,
            "topic_active_messages": 0,
            "topic_dead_letter_messages": 0,
            "subscription_active_messages": 3,
            "subscription_dead_letter_messages": 2,
            "queue_count": 0,
            "topic_count": 1,
            "subscription_count": 1,
        },
    }

    with (
        patch("dashboard.services.status_builder.get_namespace_snapshot", return_value=namespace_snapshot),
        patch("dashboard.services.status_builder.get_active_flows", return_value={}),
        patch("dashboard.services.status_builder.get_exceptions", return_value=[]),
        patch("dashboard.services.status_builder.get_retry_delay_metrics_by_flow", return_value=[]),
    ):
        status = build_status()

    assert status["namespace_kpis"]["subscription_dead_letter_messages"] == 2
    assert status["kpis"]["total_dlq_messages"] == 2


def test_topic_backlog_and_dlq_included_in_totals() -> None:
    namespace_snapshot = {
        "queues": [],
        "topics": [
            {
                "name": "topic-a",
                "active_message_count": 5,
                "dead_letter_message_count": 3,
                "subscriptions": [],
            }
        ],
        "kpis": {
            "queue_active_messages": 4,
            "queue_dead_letter_messages": 1,
            "topic_active_messages": 5,
            "topic_dead_letter_messages": 3,
            "subscription_active_messages": 2,
            "subscription_dead_letter_messages": 6,
            "queue_count": 0,
            "topic_count": 1,
            "subscription_count": 0,
        },
    }

    with (
        patch("dashboard.services.status_builder.get_namespace_snapshot", return_value=namespace_snapshot),
        patch("dashboard.services.status_builder.get_active_flows", return_value={}),
        patch("dashboard.services.status_builder.get_exceptions", return_value=[]),
        patch("dashboard.services.status_builder.get_retry_delay_metrics_by_flow", return_value=[]),
    ):
        status = build_status()

    # queue(4) + topic(5) + subscription(2) = 11
    assert status["kpis"]["total_active_messages"] == 11
    # queue(1) + topic(3) + subscription(6) = 10
    assert status["kpis"]["total_dlq_messages"] == 10


def test_build_status_uses_snapshot_subscription_counts_for_flows() -> None:
    namespace_snapshot = {
        "queues": [],
        "topics": [
            {
                "name": "topic-a",
                "active_message_count": 0,
                "dead_letter_message_count": 0,
                "subscriptions": [
                    {
                        "name": "sub-a",
                        "topic": "topic-a",
                        "status": "Active",
                        "message_count": 5,
                        "active_message_count": 4,
                        "dead_letter_message_count": 1,
                        "consumer_apps": [],
                    }
                ],
            }
        ],
        "kpis": {
            "queue_active_messages": 0,
            "queue_dead_letter_messages": 0,
            "topic_active_messages": 0,
            "topic_dead_letter_messages": 0,
            "subscription_active_messages": 4,
            "subscription_dead_letter_messages": 1,
            "queue_count": 0,
            "topic_count": 1,
            "subscription_count": 1,
        },
    }
    active_flows = {
        "mpi-to-topic": {
            "label": "MPI Outbound",
            "source": "MPI",
            "source_port": 2580,
            "pre_queue": None,
            "transformer": None,
            "post_queue": None,
            "topic": "topic-a",
            "subscriptions": [
                {
                    "name": "sub-a",
                    "topic": "topic-a",
                    "status": "Active",
                    "message_count": 0,
                    "active_message_count": 0,
                    "dead_letter_message_count": 0,
                    "consumer_apps": [],
                }
            ],
            "destination": "Downstream Systems",
            "colour": "#0ea5e9",
            "icon": "bi-send",
        }
    }

    with (
        patch("dashboard.services.status_builder.get_namespace_snapshot", return_value=namespace_snapshot),
        patch("dashboard.services.status_builder.get_active_flows", return_value=active_flows),
        patch("dashboard.services.status_builder.get_exceptions", return_value=[]),
        patch("dashboard.services.status_builder.get_retry_delay_metrics_by_flow", return_value=[]),
    ):
        status = build_status()

    assert status["flows"][0]["subscriptions"][0]["active"] == 4
    assert status["flows"][0]["subscriptions"][0]["dlq"] == 1


def test_build_status_runs_retry_delay_concurrently_and_warms_servicebus_cache() -> None:
    import threading  # noqa: PLC0415

    from dashboard.services import cache  # noqa: PLC0415

    namespace_snapshot = {
        "queues": [],
        "topics": [],
        "kpis": {
            "queue_active_messages": 0,
            "queue_dead_letter_messages": 0,
            "topic_active_messages": 0,
            "topic_dead_letter_messages": 0,
            "subscription_active_messages": 0,
            "subscription_dead_letter_messages": 0,
            "queue_count": 0,
            "topic_count": 0,
            "subscription_count": 0,
        },
    }
    barrier = threading.Barrier(4, timeout=2.0)

    def _snap() -> dict:
        barrier.wait()
        return namespace_snapshot

    def _flows() -> dict:
        barrier.wait()
        return {}

    def _exc(**_kwargs: object) -> list:
        barrier.wait()
        return []

    def _retry(**_kwargs: object) -> list:
        barrier.wait()
        return []

    with (
        patch("dashboard.services.status_builder.get_namespace_snapshot", side_effect=_snap),
        patch("dashboard.services.status_builder.get_active_flows", side_effect=_flows),
        patch("dashboard.services.status_builder.get_exceptions", side_effect=_exc),
        patch("dashboard.services.status_builder.get_retry_delay_metrics_by_flow", side_effect=_retry),
    ):
        build_status()

    assert cache.get_fresh("servicebus") == namespace_snapshot


def test_build_alarm_map_keeps_worst_severity_and_enabled_rule_for_multi_rule_flows() -> None:
    from dashboard.services.status_builder import build_alarm_map  # noqa: PLC0415

    a1_cfg = [
        {"id": "r1", "workflow_id": "phw-to-mpi", "alarm_enabled": True},
        {"id": "r2", "workflow_id": "phw-to-mpi", "alarm_enabled": False},
    ]
    # Sorted most-severe first, healthy last — exactly as alarm1.get_alarm_status() returns.
    a1_rows = [
        {"id": "r1", "workflow_id": "phw-to-mpi", "status": "critical"},
        {"id": "r2", "workflow_id": "phw-to-mpi", "status": "healthy"},
    ]
    with (
        patch("dashboard.services.status_builder.get_config_page_data", return_value=a1_cfg),
        patch("dashboard.services.status_builder.get_alarm2_config_page_data", return_value=[]),
        patch("dashboard.services.status_builder.get_alarm3_config_page_data", return_value=[]),
        patch("dashboard.services.status_builder.cache.multi_cached_nowait", return_value=[a1_rows, [], []]),
    ):
        alarm_map = build_alarm_map()

    assert alarm_map["phw-to-mpi"]["alarm1"]["alarm_enabled"] is True
    assert alarm_map["phw-to-mpi"]["alarm1"]["status"] == "critical"
