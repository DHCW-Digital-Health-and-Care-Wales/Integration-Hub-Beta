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


def _sample_flow(
    flow_id: str,
    label: str,
    source: str,
    health: str = "healthy",
    pre_name: str | None = None,
    active: int = 0,
    dlq: int = 0,
) -> dict:
    return {
        "id": flow_id,
        "label": label,
        "source": source,
        "source_port": 2575,
        "destination": "MPI",
        "colour": "#3b82f6",
        "icon": "bi-heart-pulse",
        "health": health,
        "pre_queue": {
            "name": pre_name,
            "entity_type": "queue",
            "entity_name": pre_name,
            "active": active,
            "dlq": dlq,
            "health": health if pre_name else "healthy",
            "exists": bool(pre_name),
        },
        "post_queue": {"name": None, "active": 0, "dlq": 0, "health": "healthy", "exists": False},
        "topic_summary": {"name": None, "active": 0, "dlq": 0, "health": "healthy", "exists": False},
        "post_topic_summary": {"name": None, "active": 0, "dlq": 0, "health": "healthy", "exists": False},
        "subscriptions": [],
    }


def test_build_triage_summary_all_healthy() -> None:
    from dashboard.services.status_builder import build_triage_summary  # noqa: PLC0415

    status = {
        "system_health": "healthy",
        "kpis": {"total_active_messages": 2, "total_dlq_messages": 0, "exception_count_1h": 0},
        "flows": [
            _sample_flow("phw-to-mpi", "PHW → MPI", "PHW", pre_name="sbq-phw", active=2),
            _sample_flow("wds-to-mpi", "WDS → MPI", "WDS", pre_name="sbq-wds", active=0),
        ],
        "queues": [],
        "recent_exceptions": [],
        "retry_delays": [],
        "retry_delay_kpis": {"flows_over_1m": 0, "flows_reporting": 0},
    }
    a1 = [{"id": "wds-inactivity", "workflow_id": "wds-to-mpi", "status": "paused"}]

    triage = build_triage_summary(status, alarm1_rows=a1)

    assert triage["overall_health"] == "healthy"
    assert triage["issues"] == []
    assert triage["counts"]["flows_healthy"] == 2
    assert triage["counts"]["alarms_paused"] == 1
    by_id = {f["id"]: f for f in triage["healthy_flows"]}
    assert by_id["wds-to-mpi"]["has_paused_alarm"] is True
    assert by_id["phw-to-mpi"]["has_paused_alarm"] is False


def test_build_triage_summary_correlates_flow_signals_and_orphans() -> None:
    from dashboard.services.status_builder import build_triage_summary  # noqa: PLC0415

    status = {
        "system_health": "critical",
        "kpis": {"total_active_messages": 120, "total_dlq_messages": 5, "exception_count_1h": 2},
        "flows": [
            _sample_flow(
                "chemocare-to-mpi",
                "ChemoCare → MPI",
                "ChemoCare",
                health="critical",
                pre_name="sbq-chemo-pre",
                active=65,
                dlq=2,
            ),
            # Empty queues, but will be promoted by a firing Alarm 1 inactivity rule
            _sample_flow("phw-to-mpi", "PHW → MPI", "PHW", health="healthy", pre_name="sbq-phw-pre", active=0),
            _sample_flow("wds-to-mpi", "WDS → MPI", "WDS", health="healthy", pre_name="sbq-wds-pre", active=1),
        ],
        "queues": [
            {"name": "sbq-chemo-pre", "active_message_count": 65, "dead_letter_message_count": 2},
            # Orphaned queue not owned by any discovered flow
            {"name": "sbq-orphan-backlog", "active_message_count": 15, "dead_letter_message_count": 3},
        ],
        "recent_exceptions": [
            {
                "timestamp": "2026-12-02T09:57:00Z",
                "app": "chemo-hl7-transformer",
                "type": "HL7ParseError",
                "message": "Bad PID",
                "severity": 3,
                "operation_id": "1111222233334444",
            },
            {
                "timestamp": "2026-12-02T09:55:00Z",
                "app": "hl7-sender",
                "type": "ConnectionError",
                "message": "Timed out",
                "severity": 4,
                "operation_id": "aaaa222233334444",
            },
        ],
        "retry_delays": [
            {
                "workflow_id": "chemocare-to-mpi",
                "flow_label": "ChemoCare → MPI",
                "delay_seconds": 95,
                "delay_display": "95s",
                "attempt": 3,
                "queue": "sbq-chemo-pre",
                "timestamp": "2026-12-02T09:58:00Z",
                "status": "warning",
                "over_1m": True,
            }
        ],
        "retry_delay_kpis": {"flows_over_1m": 1, "flows_reporting": 1},
    }
    a1 = [
        {
            "id": "phw-inactivity",
            "display_name": "PHW Inactivity",
            "workflow_id": "phw-to-mpi",
            "status": "critical",
            "minutes_since": 90,
            "period_threshold_minutes": 60,
        },
        {
            "id": "legacy-inactivity",
            "display_name": "Legacy Feed",
            "workflow_id": "legacy-unknown-flow",
            "status": "suppressed",
            "minutes_since": 75,
            "period_threshold_minutes": 60,
            "cooldown_remaining": 15,
        },
    ]

    triage = build_triage_summary(status, alarm1_rows=a1)

    assert triage["overall_health"] == "critical"
    by_id = {item["id"]: item for item in triage["issues"]}

    # ChemoCare combines queue, retry, and matched exception into one card
    chemo = by_id["flow:chemocare-to-mpi"]
    assert chemo["severity"] == "critical"
    assert chemo["retry"]["delay_display"] == "95s"
    assert len(chemo["exceptions"]) == 1
    assert chemo["exceptions"][0]["type"] == "HL7ParseError"

    # PHW promoted into Needs Attention by firing Alarm 1 even though queue is empty
    phw = by_id["flow:phw-to-mpi"]
    assert phw["severity"] == "critical"
    assert "90m" in phw["alarms"][0]["detail"]

    # Orphan alarm, orphan queue, and shared hl7-sender exception are all preserved
    assert "alarm:legacy-unknown-flow" in by_id
    assert "queues:unmatched" in by_id
    assert by_id["queues:unmatched"]["entities"][0]["name"] == "sbq-orphan-backlog"
    assert "exceptions:shared" in by_id
    assert by_id["exceptions:shared"]["exceptions"][0]["app"] == "hl7-sender"

    # Only WDS remains in the healthy strip
    assert [f["id"] for f in triage["healthy_flows"]] == ["wds-to-mpi"]


def test_build_triage_summary_surfaces_unmatched_topics_and_subscriptions() -> None:
    from dashboard.services.status_builder import build_triage_summary  # noqa: PLC0415

    owned_topic_flow = {
        **_sample_flow("mpi-outbound", "MPI Outbound", "MPI", health="healthy"),
        "topic": "sbt-mpi-input",
        "topic_summary": {
            "name": "sbt-mpi-input",
            "entity_type": "topic",
            "entity_name": "sbt-mpi-input",
            "active": 0,
            "dlq": 0,
            "health": "healthy",
            "exists": True,
        },
        "subscriptions": [
            {
                "name": "sbs-owned-ok",
                "topic": "sbt-mpi-input",
                "entity_type": "subscription",
                "entity_name": "sbt-mpi-input/sbs-owned-ok",
                "active": 0,
                "dlq": 0,
                "health": "healthy",
            }
        ],
    }

    status = {
        "system_health": "healthy",
        "kpis": {"total_active_messages": 12, "total_dlq_messages": 4, "exception_count_1h": 0},
        "flows": [owned_topic_flow],
        "queues": [],
        "topics": [
            {
                "name": "sbt-mpi-input",
                "active_message_count": 0,
                "dead_letter_message_count": 0,
                "subscriptions": [
                    # Already owned by mpi-outbound — must not be duplicated
                    {
                        "name": "sbs-owned-ok",
                        "entity_name": "sbt-mpi-input/sbs-owned-ok",
                        "active_message_count": 0,
                        "dead_letter_message_count": 0,
                    },
                    # Undiscovered subscription on the same topic with DLQ messages
                    {
                        "name": "sbs-orphan-consumer",
                        "entity_name": "sbt-mpi-input/sbs-orphan-consumer",
                        "active_message_count": 0,
                        "dead_letter_message_count": 3,
                    },
                ],
            },
            # Undiscovered topic itself with backlog + DLQ
            {
                "name": "sbt-orphan-topic",
                "active_message_count": 12,
                "dead_letter_message_count": 1,
                "subscriptions": [],
            },
        ],
        "recent_exceptions": [],
        "retry_delays": [],
        "retry_delay_kpis": {"flows_over_1m": 0, "flows_reporting": 0},
    }

    triage = build_triage_summary(status)

    assert triage["overall_health"] == "warning"
    assert len(triage["issues"]) == 1
    orphan_issue = triage["issues"][0]
    assert orphan_issue["id"] == "queues:unmatched"
    assert orphan_issue["title"] == "Other Service Bus Entities"
    assert orphan_issue["dlq_messages"] == 4
    assert "dlq" in orphan_issue["categories"]
    entity_names = {e["name"] for e in orphan_issue["entities"]}
    assert entity_names == {"sbt-mpi-input/sbs-orphan-consumer", "sbt-orphan-topic"}


def test_build_overview_summary_handles_dlq_warning_unknown_and_paused_states() -> None:
    from dashboard.services.status_builder import build_overview_summary  # noqa: PLC0415

    # 1. Subscription-only DLQ in kpis must not turn queue-only summary red; DLQ-only queue is warning.
    status_dlq = {
        "kpis": {"total_active_messages": 99, "total_dlq_messages": 10},
        "flows": [_sample_flow("phw", "PHW", "PHW", health="unknown")],
        "queues": [
            {"name": "q-dlq-only", "active_message_count": 0, "dead_letter_message_count": 1},
            {"name": "q-ok", "active_message_count": 2, "dead_letter_message_count": 0},
        ],
    }
    ov = build_overview_summary(
        status_dlq,
        alarm1_rows=[{"id": "a1", "status": "paused"}],
        alarm2_rows=[{"id": "a2", "status": "paused"}],
        alarm3_rows=[],
    )
    # Unknown flow must NOT be reported as healthy
    assert ov["flows"]["state"] == "unknown"
    assert ov["flows"]["unknown"] == 1
    assert ov["flows"]["total"] == 1
    # Queue-only totals (2 active, 1 DLQ — ignores the 99/10 subscription KPIs) and warning state
    assert ov["queues"]["active"] == 2
    assert ov["queues"]["dlq"] == 1
    assert ov["queues"]["critical"] == 0
    assert ov["queues"]["warning"] == 1
    assert ov["queues"]["alerts"] == 1
    assert ov["queues"]["state"] == "warning"
    # Fully paused alarms -> state == "paused", unconfigured alarm3 pill -> "muted"
    assert ov["alarms"]["state"] == "paused"
    assert ov["alarms"]["paused"] == 2
    assert ov["alarms"]["pills"]["alarm1"]["state"] == "info"
    assert ov["alarms"]["pills"]["alarm3"]["state"] == "muted"

    # 2. Unknown alarm rows must NOT report healthy ("All OK")
    ov_unk_alarm = build_overview_summary(
        {"flows": [], "queues": []},
        alarm1_rows=[{"id": "a1", "status": "unknown"}],
        alarm2_rows=[],
        alarm3_rows=[],
    )
    assert ov_unk_alarm["alarms"]["state"] == "unknown"
    assert ov_unk_alarm["alarms"]["unknown"] == 1
    assert ov_unk_alarm["alarms"]["pills"]["alarm1"]["state"] == "unknown"

    # 3. Stale or unknown-health queues must NOT report healthy ("All Healthy")
    ov_stale_queues = build_overview_summary(
        {
            "flows": [],
            "queues": [
                {"name": "q-stale", "active_message_count": 0, "dead_letter_message_count": 0, "stale": True},
                {"name": "q-unk", "active_message_count": 0, "dead_letter_message_count": 0, "health": "unknown"},
            ],
        },
        alarm1_rows=[],
        alarm2_rows=[],
        alarm3_rows=[],
    )
    assert ov_stale_queues["queues"]["state"] == "unknown"
    assert ov_stale_queues["queues"]["unknown"] == 2
    assert ov_stale_queues["queues"]["alerts"] == 0
    assert ov_stale_queues["queues"]["total"] == 2
