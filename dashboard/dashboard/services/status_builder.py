"""
System-status and alarm-map builders shared across page routes and blueprints.

Extracted from ``dashboard.app`` so both the (soon-to-be) Flask blueprint
modules and ``app.py`` itself can import these pure/cache-backed helpers
without creating a circular import (blueprints import ``app`` to register
themselves; if these helpers stayed in ``app.py`` the blueprints could not
import them back).

These functions have no Flask dependency — they do not touch ``request``,
``session`` or ``render_template`` — so they are safe to import from any
module.
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from zoneinfo import ZoneInfo

import dashboard.config as config
from dashboard.services import cache
from dashboard.services.alarm1 import get_alarm_status, get_config_page_data
from dashboard.services.alarm2 import get_alarm2_config_page_data, get_alarm2_status
from dashboard.services.alarm3 import get_alarm3_config_page_data, get_alarm3_status
from dashboard.services.azure_monitor import get_exceptions, get_retry_delay_metrics_by_flow
from dashboard.services.flows import build_flow_data, get_active_flows, overall_health, queue_health
from dashboard.services.service_bus import get_namespace_snapshot

LONDON_TZ = ZoneInfo("Europe/London")


def get_cached_status(force: bool = False) -> dict:
    """Return the cached system status dict, optionally forcing a fresh rebuild."""
    if force:
        return cache.cached("status", build_status, force=True)
    return cache.cached_nowait("status", build_status)


def build_status() -> dict:
    """Fetch live Azure data and build the full system-status payload.

    Runs queue/topic snapshot, active-flow, exception, and retry-delay queries
    concurrently to minimise latency on a cold-cache rebuild.
    """
    # Run all four independent Azure API calls concurrently to cut cold-cache
    # latency from ~4× to ~1× round-trip time.
    with ThreadPoolExecutor(max_workers=4) as pool:
        fut_snapshot = pool.submit(get_namespace_snapshot)
        fut_flows = pool.submit(get_active_flows)
        fut_exc = pool.submit(get_exceptions, hours=1)
        fut_retry = pool.submit(get_retry_delay_metrics_by_flow, hours=1, min_delay_seconds=60)
        namespace_snapshot = fut_snapshot.result()
        queues = namespace_snapshot["queues"]
        active_flows = fut_flows.result()
        exceptions_1h = fut_exc.result()
        retry_metrics = fut_retry.result()

    # Share the freshly fetched namespace snapshot with the Service Bus page
    # cache so navigating to /service-bus avoids a duplicate ARM/SB crawl.
    cache.set_cached("servicebus", namespace_snapshot)

    flows = build_flow_data(queues, active_flows, namespace_snapshot["topics"])

    namespace_kpis = namespace_snapshot["kpis"]
    total_active = (
        namespace_kpis["queue_active_messages"]
        + namespace_kpis["topic_active_messages"]
        + namespace_kpis["subscription_active_messages"]
    )
    total_dlq = (
        namespace_kpis["queue_dead_letter_messages"]
        + namespace_kpis["topic_dead_letter_messages"]
        + namespace_kpis["subscription_dead_letter_messages"]
    )

    exception_count = len(exceptions_1h)

    flow_statuses = [f["health"] for f in flows]
    sys_health = overall_health(flow_statuses)
    healthy_count = flow_statuses.count("healthy")
    warning_count = flow_statuses.count("warning")
    critical_count = flow_statuses.count("critical")

    flow_labels = {flow.get("id"): flow.get("label", flow.get("id")) for flow in flows}
    retry_rows: list[dict] = []
    flows_over_1m = 0

    for metric in retry_metrics:
        flow_id = metric.get("workflow_id")
        delay_seconds = metric.get("delay_seconds")
        has_metric = delay_seconds is not None and isinstance(delay_seconds, (int, float))
        over_1m = bool(has_metric and delay_seconds and delay_seconds > 60)
        if over_1m:
            flows_over_1m += 1

        delay_display = (
            f"{int(delay_seconds)}s" if has_metric and delay_seconds is not None
            else "Metric unavailable"
        )
        retry_rows.append(
            {
                "workflow_id": flow_id,
                "flow_label": flow_labels.get(flow_id, flow_id),
                "delay_seconds": delay_seconds,
                "delay_display": delay_display,
                "attempt": metric.get("attempt"),
                "queue": metric.get("queue") or "",
                "microservice_id": metric.get("microservice_id") or "",
                "timestamp": metric.get("timestamp") or "",
                "status": "warning" if over_1m else "healthy",
                "over_1m": over_1m,
            }
        )

    return {
        "refreshed_at": datetime.now(LONDON_TZ).isoformat(),
        "system_health": sys_health,
        "namespace_kpis": namespace_kpis,
        "flow_kpis": {
            "flows_healthy": healthy_count,
            "flows_warning": warning_count,
            "flows_critical": critical_count,
        },
        "kpis": {
            "total_active_messages": total_active,
            "total_dlq_messages": total_dlq,
            "exception_count_1h": exception_count,
            "flows_healthy": healthy_count,
            "flows_warning": warning_count,
            "flows_critical": critical_count,
        },
        "flows": flows,
        "queues": queues,
        "topics": namespace_snapshot["topics"],
        "recent_exceptions": exceptions_1h[:5],
        "retry_delays": retry_rows,
        "retry_delay_kpis": {
            "flows_over_1m": flows_over_1m,
            "flows_reporting": len(retry_rows),
        },
    }


_ALARM_STATUS_PRIORITY = {
    "critical": 0,
    "suppressed": 1,
    "paused": 2,
    "unknown": 3,
    "healthy": 4,
}


def _index_config_by_workflow(rules: list[dict]) -> dict[str, dict]:
    """Map workflow_id → config entry, preferring an enabled rule when multiple rules exist."""
    indexed: dict[str, dict] = {}
    for rule in rules:
        wid = rule.get("workflow_id")
        if not wid:
            continue
        existing = indexed.get(wid)
        if existing is None or (rule.get("alarm_enabled") and not existing.get("alarm_enabled")):
            indexed[wid] = rule
    return indexed


def _worst_status_by_workflow(rows: list[dict] | None) -> dict[str, str]:
    """Map workflow_id → highest-severity status when a flow has multiple rules of one alarm type."""
    statuses: dict[str, str] = {}
    for row in rows or []:
        wid = row.get("workflow_id")
        status = row.get("status")
        if not wid or not status:
            continue
        current = statuses.get(wid)
        if current is None or _ALARM_STATUS_PRIORITY.get(status, 9) < _ALARM_STATUS_PRIORITY.get(current, 9):
            statuses[wid] = status
    return statuses


def build_alarm_map() -> dict[str, dict]:
    """Build a {workflow_id: {alarm1, alarm2, alarm3}} map for the Flows page.

    Config is read directly from JSON (fast).
    Live status is pulled from cache — non-blocking, may be absent on first load.
    """
    a1_cfg = _index_config_by_workflow(get_config_page_data())
    a2_cfg = _index_config_by_workflow(get_alarm2_config_page_data())
    a3_cfg = _index_config_by_workflow(get_alarm3_config_page_data())

    a1_rows, a2_rows, a3_rows = cache.multi_cached_nowait(
        [
            ("alarms", get_alarm_status, config.API_CACHE_TTL),
            ("alarm2", get_alarm2_status, config.API_CACHE_TTL),
            ("alarm3", get_alarm3_status, config.API_CACHE_TTL),
        ]
    )
    a1_status = _worst_status_by_workflow(a1_rows)
    a2_status = _worst_status_by_workflow(a2_rows)
    a3_status = _worst_status_by_workflow(a3_rows)

    result: dict[str, dict] = {}
    for wid in set(a1_cfg) | set(a2_cfg) | set(a3_cfg):
        result[wid] = {
            "alarm1": {**a1_cfg[wid], "status": a1_status.get(wid)} if wid in a1_cfg else None,
            "alarm2": {**a2_cfg[wid], "status": a2_status.get(wid)} if wid in a2_cfg else None,
            "alarm3": {**a3_cfg[wid], "status": a3_status.get(wid)} if wid in a3_cfg else None,
        }
    return result


def email_alerts_configured() -> bool:
    """Whether alert emails can plausibly be sent (used to enable/disable UI controls).

    Does not perform a live Key Vault fetch — just checks that either a local ACS
    connection string or a Key Vault URL is configured, alongside a sender and recipient.
    Must mirror the guard in email_service.send_alert_email() so the UI never enables
    controls for a configuration that will silently fail to send.
    """
    acs_source_configured = bool(config.ACS_CONNECTION_STRING or config.AZURE_KEY_VAULT_URL)
    return bool(
        config.ALERT_EMAIL_ENABLED and acs_source_configured and config.ALERT_EMAIL_TO and config.ALERT_EMAIL_FROM
    )


def alarm_summary(rows: list[dict] | None) -> dict:
    """Compute a compact status count dict from an alarm rows list."""
    rows = rows or []
    return {
        "critical": sum(1 for r in rows if r.get("status") == "critical"),
        "suppressed": sum(1 for r in rows if r.get("status") == "suppressed"),
        "paused": sum(1 for r in rows if r.get("status") == "paused"),
        "unknown": sum(1 for r in rows if r.get("status") == "unknown"),
        "healthy": sum(1 for r in rows if r.get("status") == "healthy"),
        "total": len(rows),
    }


def _alarm_pill_state(summary: dict) -> str:
    """Derive a single alarm-type pill state without reporting unknown rows as healthy."""
    if summary["critical"] > 0:
        return "critical"
    if summary["suppressed"] > 0:
        return "warning"
    if summary["unknown"] > 0:
        return "unknown"
    if summary["paused"] > 0 and summary["healthy"] == 0:
        return "info"
    if summary["healthy"] > 0:
        return "healthy"
    return "muted"


def build_overview_summary(
    status: dict,
    *,
    alarm1_rows: list[dict] | None = None,
    alarm2_rows: list[dict] | None = None,
    alarm3_rows: list[dict] | None = None,
) -> dict:
    """Build the single-source-of-truth payload for the Overview top 3-card summary strip.

    Shared between SSR (``pages.index``) and live polling (``api.api_status``) so
    threshold precedence, queue-only scoping, and unknown/paused handling never drift
    between Jinja and JavaScript.
    """
    flows = status.get("flows") or []
    kpis = status.get("kpis") or {}

    if flows:
        f_healthy = sum(1 for f in flows if f.get("health") == "healthy")
        f_warning = sum(1 for f in flows if f.get("health") == "warning")
        f_critical = sum(1 for f in flows if f.get("health") == "critical")
        f_unknown = sum(1 for f in flows if f.get("health") not in ("healthy", "warning", "critical"))
        f_total = len(flows)
    else:
        f_healthy = int(kpis.get("flows_healthy", 0) or 0)
        f_warning = int(kpis.get("flows_warning", 0) or 0)
        f_critical = int(kpis.get("flows_critical", 0) or 0)
        f_unknown = 0
        f_total = f_healthy + f_warning + f_critical

    if f_critical > 0:
        f_state = "critical"
    elif f_warning > 0:
        f_state = "warning"
    elif f_total == 0 or f_unknown > 0:
        f_state = "unknown"
    else:
        f_state = "healthy"

    # Queue-only population: totals and alert counts always describe the same set of queues.
    queues = status.get("queues") or []
    q_total = len(queues)
    q_active = 0
    q_dlq = 0
    q_critical = 0
    q_warning = 0
    q_unknown = 0
    for q in queues:
        active = int(q.get("active_message_count", 0) or 0)
        dlq = int(q.get("dead_letter_message_count", 0) or 0)
        q_active += active
        q_dlq += dlq
        if q.get("stale") or q.get("health") == "unknown":
            q_unknown += 1
            continue
        q_health = queue_health(active, dlq)
        if q_health == "critical":
            q_critical += 1
        elif q_health == "warning":
            q_warning += 1

    q_alerts = q_critical + q_warning
    if q_critical > 0:
        q_state = "critical"
    elif q_warning > 0:
        q_state = "warning"
    elif q_total == 0 or q_unknown > 0:
        q_state = "unknown"
    else:
        q_state = "healthy"

    a1 = alarm_summary(alarm1_rows)
    a2 = alarm_summary(alarm2_rows)
    a3 = alarm_summary(alarm3_rows)
    a_crit = a1["critical"] + a2["critical"] + a3["critical"]
    a_supp = a1["suppressed"] + a2["suppressed"] + a3["suppressed"]
    a_paus = a1["paused"] + a2["paused"] + a3["paused"]
    a_unk = a1["unknown"] + a2["unknown"] + a3["unknown"]
    a_hlth = a1["healthy"] + a2["healthy"] + a3["healthy"]
    a_tot = a1["total"] + a2["total"] + a3["total"]

    if a_crit > 0:
        a_state = "critical"
    elif a_supp > 0:
        a_state = "suppressed"
    elif a_unk > 0:
        a_state = "unknown"
    elif a_paus > 0 and a_hlth == 0:
        a_state = "paused"
    elif a_hlth > 0:
        a_state = "healthy"
    else:
        a_state = "unknown"

    return {
        "flows": {
            "state": f_state,
            "healthy": f_healthy,
            "warning": f_warning,
            "critical": f_critical,
            "unknown": f_unknown,
            "total": f_total,
        },
        "queues": {
            "state": q_state,
            "active": q_active,
            "dlq": q_dlq,
            "critical": q_critical,
            "warning": q_warning,
            "unknown": q_unknown,
            "alerts": q_alerts,
            "total": q_total,
        },
        "alarms": {
            "state": a_state,
            "critical": a_crit,
            "suppressed": a_supp,
            "paused": a_paus,
            "unknown": a_unk,
            "healthy": a_hlth,
            "total": a_tot,
            "pills": {
                "alarm1": {"state": _alarm_pill_state(a1), "critical": a1["critical"], "total": a1["total"]},
                "alarm2": {"state": _alarm_pill_state(a2), "critical": a2["critical"], "total": a2["total"]},
                "alarm3": {"state": _alarm_pill_state(a3), "critical": a3["critical"], "total": a3["total"]},
            },
        },
    }


def _format_alarm_triage_item(alarm_num: int, alarm_type: str, route: str, row: dict) -> dict:
    """Normalise an Alarm 1/2/3 status row into a compact triage summary dict."""
    status = str(row.get("status") or "unknown")
    workflow_id = str(row.get("workflow_id") or "").strip()
    display_name = str(row.get("display_name") or workflow_id or row.get("id") or f"Alarm {alarm_num}")

    if alarm_num in (1, 2):
        minutes_since = row.get("minutes_since")
        limit = row.get("period_threshold_minutes")
        if minutes_since is not None and limit is not None:
            mins = int(round(float(minutes_since)))
            direction = "inbound" if alarm_num == 1 else "outbound"
            detail = f"No {direction} messages for {mins}m (limit {limit}m)"
        elif status == "paused":
            detail = "Paused"
        else:
            detail = "No recent messages observed"
    else:
        failure_display = row.get("failure_display")
        threshold = row.get("threshold")
        window_label = row.get("window_label") or f"{row.get('window_duration_minutes', 15)}m"
        if failure_display is not None and threshold is not None:
            detail = f"{failure_display} failures in {window_label} (threshold {threshold})"
        elif status == "paused":
            detail = "Paused"
        else:
            detail = "Processing failures threshold breached"

    cooldown = row.get("cooldown_remaining")
    if status == "suppressed" and cooldown is not None:
        detail = f"{detail} · cooldown {int(round(float(cooldown)))}m"

    return {
        "alarm_num": alarm_num,
        "alarm_label": f"Alarm {alarm_num}",
        "alarm_type": alarm_type,
        "route": route,
        "id": str(row.get("id") or ""),
        "display_name": display_name,
        "workflow_id": workflow_id,
        "status": status,
        "detail": detail,
    }


def _flow_entities(flow: dict) -> tuple[int, int, list[dict], list[dict]]:
    """Collect active/DLQ totals, all entities, and offending entities for a single flow."""
    all_entities: list[dict] = []

    for key, entity_type in (
        ("pre_queue", "queue"),
        ("post_queue", "queue"),
        ("topic_summary", "topic"),
        ("post_topic_summary", "topic"),
    ):
        ent = flow.get(key)
        if not isinstance(ent, dict):
            continue
        name = ent.get("name")
        if not name:
            continue
        all_entities.append(
            {
                "name": str(name),
                "entity_type": str(ent.get("entity_type") or entity_type),
                "entity_name": str(ent.get("entity_name") or name),
                "active": int(ent.get("active") or 0),
                "dlq": int(ent.get("dlq") or 0),
                "health": str(ent.get("health") or "unknown"),
                "exists": bool(ent.get("exists", True)),
            }
        )

    for sub in flow.get("subscriptions") or []:
        if not isinstance(sub, dict):
            continue
        name = sub.get("entity_name") or sub.get("name")
        if not name:
            continue
        all_entities.append(
            {
                "name": str(name),
                "entity_type": "subscription",
                "entity_name": str(sub.get("entity_name") or name),
                "active": int(sub.get("active") or 0),
                "dlq": int(sub.get("dlq") or 0),
                "health": str(sub.get("health") or "unknown"),
                "exists": True,
            }
        )

    total_active = sum(e["active"] for e in all_entities)
    total_dlq = sum(e["dlq"] for e in all_entities)

    offending = [
        e
        for e in all_entities
        if e["health"] in ("critical", "warning")
        or e["active"] >= config.QUEUE_WARNING_THRESHOLD
        or e["dlq"] >= config.DLQ_WARNING_THRESHOLD
    ]
    offending.sort(key=lambda e: (0 if e["health"] == "critical" else 1, -e["dlq"], -e["active"], e["name"]))
    return total_active, total_dlq, all_entities, offending


def _match_exception_to_flow(exc: dict, flows: list[dict]) -> str | None:
    """Associate an exception with a flow when the app name unambiguously belongs to one."""
    app_name = str(exc.get("app") or "").strip().lower()
    if not app_name:
        return None

    # 1. Exact match against subscription consumer Container Apps
    consumer_matches: set[str] = set()
    for flow in flows:
        fid = flow.get("id")
        if not fid:
            continue
        for sub in flow.get("subscriptions") or []:
            for consumer in sub.get("consumer_apps") or []:
                cname = str(consumer.get("app_name") or "").strip().lower()
                if cname and cname == app_name:
                    consumer_matches.add(str(fid))
    if len(consumer_matches) == 1:
        return next(iter(consumer_matches))

    # 2. Unambiguous token match against flow id / source prefix (e.g. "chemo" -> chemocare-to-mpi)
    app_tokens = [tok for tok in app_name.replace("_", "-").split("-") if len(tok) >= 3]
    generic_tokens = {
        "hl7", "server", "sender", "transformer", "app", "service",
        "uks", "dev", "test", "prod", "ca", "mpi",
    }
    specific_app_tokens = [tok for tok in app_tokens if tok not in generic_tokens]
    if not specific_app_tokens:
        return None

    token_matches: set[str] = set()
    for flow in flows:
        fid = str(flow.get("id") or "")
        source = str(flow.get("source") or "").strip().lower()
        fid_head = fid.lower().split("-to-")[0]
        if not fid:
            continue
        for tok in specific_app_tokens:
            prefix_hit = len(tok) >= 4 and (source.startswith(tok) or fid_head.startswith(tok))
            if tok == source or tok == fid_head or prefix_hit:
                token_matches.add(fid)
                break
    if len(token_matches) == 1:
        return next(iter(token_matches))
    return None


def _format_exception_triage(exc: dict) -> dict:
    """Compact, template/JSON-safe representation of an exception row."""
    raw_type = str(exc.get("type") or "")
    short_type = raw_type.rsplit(".", maxsplit=1)[-1] if raw_type else "Exception"
    op_id = str(exc.get("operation_id") or "")
    has_trace = bool(op_id and op_id.replace("0", ""))
    ts = str(exc.get("timestamp") or "").replace("T", " ")[:19]
    return {
        "timestamp": ts,
        "app": str(exc.get("app") or "—"),
        "type": short_type,
        "message": str(exc.get("message") or "—"),
        "severity": int(exc.get("severity") or 0),
        "operation_id": op_id if has_trace else "",
    }


def build_triage_summary(
    status: dict,
    alarm1_rows: list[dict] | None = None,
    alarm2_rows: list[dict] | None = None,
    alarm3_rows: list[dict] | None = None,
) -> dict:
    """Build an exception-first triage payload for the Overview page and ``/api/status``.

    Correlates degraded flows, active/suppressed alarms, retry delays (>60s),
    orphaned Service Bus queue backlogs, and recent exceptions into a single
    prioritised ``issues`` feed, while rolling healthy flows into a compact strip.
    """
    flows: list[dict] = list(status.get("flows") or [])
    queues: list[dict] = list(status.get("queues") or [])
    topics: list[dict] = list(status.get("topics") or [])
    recent_exceptions: list[dict] = list(status.get("recent_exceptions") or [])
    retry_delays: list[dict] = list(status.get("retry_delays") or [])
    kpis: dict = dict(status.get("kpis") or {})

    # 1. Index alarms by workflow_id
    attention_alarms_by_flow: dict[str, list[dict]] = {}
    paused_alarms_by_flow: dict[str, list[dict]] = {}
    alarms_firing = 0
    alarms_suppressed = 0
    alarms_paused = 0

    for alarm_num, alarm_type, route, rows in (
        (1, "Message Inactivity", "/alarm", alarm1_rows or []),
        (2, "Outgoing Inactivity", "/alarm2", alarm2_rows or []),
        (3, "Processing Failures", "/alarm3", alarm3_rows or []),
    ):
        for row in rows:
            item = _format_alarm_triage_item(alarm_num, alarm_type, route, row)
            st = item["status"]
            wid = item["workflow_id"]
            if st == "critical":
                alarms_firing += 1
                attention_alarms_by_flow.setdefault(wid, []).append(item)
            elif st == "suppressed":
                alarms_suppressed += 1
                attention_alarms_by_flow.setdefault(wid, []).append(item)
            elif st == "paused":
                alarms_paused += 1
                if wid:
                    paused_alarms_by_flow.setdefault(wid, []).append(item)

    # 2. Index retry delays >60s by workflow_id
    retries_by_flow: dict[str, dict] = {}
    for retry in retry_delays:
        if not retry.get("over_1m"):
            continue
        wid = str(retry.get("workflow_id") or "").strip()
        if not wid:
            continue
        existing = retries_by_flow.get(wid)
        if existing is None or (retry.get("delay_seconds") or 0) > (existing.get("delay_seconds") or 0):
            retries_by_flow[wid] = {
                "workflow_id": wid,
                "flow_label": str(retry.get("flow_label") or wid),
                "delay_display": str(retry.get("delay_display") or "1 min +"),
                "delay_seconds": retry.get("delay_seconds"),
                "attempt": retry.get("attempt"),
                "queue": str(retry.get("queue") or ""),
                "timestamp": str(retry.get("timestamp") or "").replace("T", " ")[:19],
            }

    # 3. Map exceptions to flows when unambiguous
    exceptions_by_flow: dict[str, list[dict]] = {}
    unmatched_exceptions: list[dict] = []
    for exc in recent_exceptions:
        formatted = _format_exception_triage(exc)
        matched_fid = _match_exception_to_flow(exc, flows)
        if matched_fid:
            exceptions_by_flow.setdefault(matched_fid, []).append(formatted)
        else:
            unmatched_exceptions.append(formatted)

    # 4. Walk discovered flows -> Needs Attention vs Healthy strip
    issues: list[dict] = []
    healthy_flows: list[dict] = []
    owned_queues: set[str] = set()
    owned_topics: set[str] = set()
    owned_subscriptions: set[str] = set()

    for flow in flows:
        fid = str(flow.get("id") or "")
        label = str(flow.get("label") or fid)
        source = str(flow.get("source") or "")
        source_port = flow.get("source_port")
        destination = str(flow.get("destination") or "")
        port_part = f":{source_port} {source_port}" if source_port else ""
        route_text = f"{source}{f' :{source_port}' if source_port else ''} → {destination}".strip()
        search_text = f"{label} {source} {destination} {port_part} {fid}".lower()

        total_active, total_dlq, all_entities, offending_entities = _flow_entities(flow)
        for ent in all_entities:
            ent_name_l = ent["entity_name"].lower()
            raw_name_l = ent["name"].lower()
            if ent["entity_type"] == "queue":
                owned_queues.add(ent_name_l)
                owned_queues.add(raw_name_l)
            elif ent["entity_type"] == "topic" and ent["exists"]:
                owned_topics.add(ent_name_l)
                owned_topics.add(raw_name_l)
            elif ent["entity_type"] == "subscription":
                owned_subscriptions.add(ent_name_l)
                owned_subscriptions.add(raw_name_l)

        flow_health_val = str(flow.get("health") or "unknown")
        flow_alarms = attention_alarms_by_flow.pop(fid, [])
        flow_retry = retries_by_flow.pop(fid, None)
        flow_excs = exceptions_by_flow.get(fid, [])
        has_paused = bool(paused_alarms_by_flow.get(fid))

        has_queue_issue = flow_health_val in ("critical", "warning") or bool(offending_entities)
        has_alarm_issue = bool(flow_alarms)
        has_retry_issue = flow_retry is not None
        has_sev4_exc = any(e["severity"] >= 4 for e in flow_excs)

        if has_queue_issue or has_alarm_issue or has_retry_issue or has_sev4_exc:
            is_critical = (
                flow_health_val == "critical"
                or any(a["status"] == "critical" for a in flow_alarms)
                or any(e["health"] == "critical" for e in offending_entities)
                or has_sev4_exc
            )
            severity = "critical" if is_critical else "warning"
            categories: list[str] = [severity]
            if has_alarm_issue:
                categories.append("alarms")
            if total_dlq >= config.DLQ_WARNING_THRESHOLD:
                categories.append("dlq")
            if has_queue_issue:
                categories.append("queues")
            if has_retry_issue:
                categories.append("retries")
            if flow_excs:
                categories.append("exceptions")

            display_entities = offending_entities[:3] if offending_entities else all_entities[:2]
            issues.append(
                {
                    "id": f"flow:{fid}",
                    "kind": "flow",
                    "flow_id": fid,
                    "title": label,
                    "subtitle": route_text,
                    "icon": str(flow.get("icon") or "bi-diagram-3"),
                    "colour": str(flow.get("colour") or "#12A3C9"),
                    "severity": severity,
                    "categories": categories,
                    "active_messages": total_active,
                    "dlq_messages": total_dlq,
                    "entities": display_entities,
                    "alarms": flow_alarms,
                    "retry": flow_retry,
                    "exceptions": flow_excs[:3],
                    "has_paused_alarm": has_paused,
                    "search_text": search_text,
                }
            )
        else:
            # Keep any lower-severity exceptions on an otherwise healthy flow visible
            if flow_excs:
                unmatched_exceptions.extend(flow_excs)
            healthy_flows.append(
                {
                    "id": fid,
                    "label": label,
                    "source": source,
                    "source_port": source_port,
                    "destination": destination,
                    "icon": str(flow.get("icon") or "bi-diagram-3"),
                    "colour": str(flow.get("colour") or "#22c55e"),
                    "active": total_active,
                    "health": flow_health_val,
                    "has_paused_alarm": has_paused,
                    "search_text": search_text,
                }
            )

    # 5. Any firing/suppressed alarms whose workflow_id wasn't in discovered flows
    for wid, orphan_alarms in attention_alarms_by_flow.items():
        if not orphan_alarms:
            continue
        is_crit = any(a["status"] == "critical" for a in orphan_alarms)
        sev = "critical" if is_crit else "warning"
        title = wid or orphan_alarms[0]["display_name"]
        orphan_retry = retries_by_flow.pop(wid, None) if wid else None
        cats = [sev, "alarms"] + (["retries"] if orphan_retry else [])
        issues.append(
            {
                "id": f"alarm:{wid or orphan_alarms[0]['id']}",
                "kind": "alarm",
                "flow_id": wid or None,
                "title": title,
                "subtitle": "Alarm rule",
                "icon": "bi-bell-fill",
                "colour": "#ef4444" if is_crit else "#f59e0b",
                "severity": sev,
                "categories": cats,
                "active_messages": 0,
                "dlq_messages": 0,
                "entities": [],
                "alarms": orphan_alarms,
                "retry": orphan_retry,
                "exceptions": [],
                "has_paused_alarm": False,
                "search_text": f"{title} {' '.join(a['display_name'] for a in orphan_alarms)}".lower(),
            }
        )

    # 6. Any retry delays >60s not matched to a discovered flow
    for wid, orphan_retry in retries_by_flow.items():
        issues.append(
            {
                "id": f"retry:{wid}",
                "kind": "retry",
                "flow_id": wid,
                "title": orphan_retry["flow_label"],
                "subtitle": orphan_retry["queue"] or "Retry delay observed",
                "icon": "bi-hourglass-split",
                "colour": "#f59e0b",
                "severity": "warning",
                "categories": ["warning", "retries"],
                "active_messages": 0,
                "dlq_messages": 0,
                "entities": [],
                "alarms": [],
                "retry": orphan_retry,
                "exceptions": [],
                "has_paused_alarm": False,
                "search_text": f"{orphan_retry['flow_label']} {orphan_retry['queue']} {wid}".lower(),
            }
        )

    # 7. Any non-healthy Service Bus queues, topics, or subscriptions not owned by a discovered flow
    unmatched_entities: list[dict] = []
    seen_unmatched: set[tuple[str, str]] = set()
    for q in queues:
        qname = str(q.get("name") or "")
        if not qname or qname.lower() in owned_queues:
            continue
        active = int(q.get("active_message_count") or 0)
        dlq = int(q.get("dead_letter_message_count") or 0)
        qh = queue_health(active, dlq)
        if qh in ("critical", "warning"):
            key = ("queue", qname.lower())
            if key not in seen_unmatched:
                seen_unmatched.add(key)
                unmatched_entities.append(
                    {
                        "name": qname,
                        "entity_type": "queue",
                        "entity_name": qname,
                        "active": active,
                        "dlq": dlq,
                        "health": qh,
                        "exists": True,
                    }
                )
    for topic in topics:
        tname = str(topic.get("name") or "")
        if tname and tname.lower() not in owned_topics:
            t_active = int(topic.get("active_message_count") or 0)
            t_dlq = int(topic.get("dead_letter_message_count") or 0)
            th = queue_health(t_active, t_dlq)
            if th in ("critical", "warning"):
                key = ("topic", tname.lower())
                if key not in seen_unmatched:
                    seen_unmatched.add(key)
                    unmatched_entities.append(
                        {
                            "name": tname,
                            "entity_type": "topic",
                            "entity_name": tname,
                            "active": t_active,
                            "dlq": t_dlq,
                            "health": th,
                            "exists": True,
                        }
                    )
        for sub in topic.get("subscriptions") or []:
            if not isinstance(sub, dict):
                continue
            sname = str(sub.get("name") or "")
            if not sname:
                continue
            sub_entity = str(sub.get("entity_name") or (f"{tname}/{sname}" if tname else sname))
            if sub_entity.lower() in owned_subscriptions or sname.lower() in owned_subscriptions:
                continue
            s_active = int(sub.get("active_message_count") or 0)
            s_dlq = int(sub.get("dead_letter_message_count") or 0)
            sh = queue_health(s_active, s_dlq)
            if sh in ("critical", "warning"):
                key = ("subscription", sub_entity.lower())
                if key not in seen_unmatched:
                    seen_unmatched.add(key)
                    unmatched_entities.append(
                        {
                            "name": sub_entity,
                            "entity_type": "subscription",
                            "entity_name": sub_entity,
                            "active": s_active,
                            "dlq": s_dlq,
                            "health": sh,
                            "exists": True,
                        }
                    )
    if unmatched_entities:
        unmatched_entities.sort(
            key=lambda e: (0 if e["health"] == "critical" else 1, -e["dlq"], -e["active"], e["name"])
        )
        is_crit = any(e["health"] == "critical" for e in unmatched_entities)
        sev = "critical" if is_crit else "warning"
        uq_active = sum(e["active"] for e in unmatched_entities)
        uq_dlq = sum(e["dlq"] for e in unmatched_entities)
        cats = [sev, "queues"] + (["dlq"] if uq_dlq >= config.DLQ_WARNING_THRESHOLD else [])
        has_non_queue = any(e["entity_type"] != "queue" for e in unmatched_entities)
        title = "Other Service Bus Entities" if has_non_queue else "Other Service Bus Queues"
        noun = "entity" if has_non_queue else "queue"
        plural = "entities" if has_non_queue else "queues"
        count_label = f"{len(unmatched_entities)} {plural if len(unmatched_entities) != 1 else noun} over threshold"
        ent_names = " ".join(e["name"] for e in unmatched_entities)
        issues.append(
            {
                "id": "queues:unmatched",
                "kind": "queues",
                "flow_id": None,
                "title": title,
                "subtitle": count_label,
                "icon": "bi-stack",
                "colour": "#ef4444" if is_crit else "#f59e0b",
                "severity": sev,
                "categories": cats,
                "active_messages": uq_active,
                "dlq_messages": uq_dlq,
                "entities": unmatched_entities[:4],
                "alarms": [],
                "retry": None,
                "exceptions": [],
                "has_paused_alarm": False,
                "search_text": f"service bus queues topics subscriptions {ent_names}".lower(),
            }
        )

    # 8. Shared / unmatched recent exceptions (last 1h)
    if unmatched_exceptions:
        unmatched_exceptions.sort(key=lambda e: e["timestamp"], reverse=True)
        unmatched_exceptions.sort(key=lambda e: e["severity"], reverse=True)
        is_crit = any(e["severity"] >= 4 for e in unmatched_exceptions)
        sev = "critical" if is_crit else "warning"
        apps = sorted({e["app"] for e in unmatched_exceptions if e["app"] and e["app"] != "—"})
        exc_types = " ".join(e["type"] for e in unmatched_exceptions)
        issues.append(
            {
                "id": "exceptions:shared",
                "kind": "exceptions",
                "flow_id": None,
                "title": "Service Exceptions (Last 1h)",
                "subtitle": ", ".join(apps[:3]) if apps else "Application Insights",
                "icon": "bi-bug-fill",
                "colour": "#ef4444" if is_crit else "#f59e0b",
                "severity": sev,
                "categories": [sev, "exceptions"],
                "active_messages": 0,
                "dlq_messages": 0,
                "entities": [],
                "alarms": [],
                "retry": None,
                "exceptions": unmatched_exceptions[:4],
                "has_paused_alarm": False,
                "search_text": f"exceptions {' '.join(apps)} {exc_types}".lower(),
            }
        )

    # Sort issues: critical first, then alarms firing, then DLQ desc, then active desc, then title
    issues.sort(
        key=lambda item: (
            0 if item["severity"] == "critical" else 1,
            0 if any(a["status"] == "critical" for a in item["alarms"]) else 1,
            -item["dlq_messages"],
            -item["active_messages"],
            item["title"].lower(),
        )
    )

    crit_issues = sum(1 for i in issues if i["severity"] == "critical")
    warn_issues = sum(1 for i in issues if i["severity"] == "warning")
    flows_healthy_count = sum(1 for f in healthy_flows if f["health"] == "healthy")
    flows_unknown_count = sum(1 for f in healthy_flows if f["health"] == "unknown")
    flows_degraded_count = sum(1 for i in issues if i["kind"] == "flow")

    if crit_issues > 0:
        overall = "critical"
    elif warn_issues > 0:
        overall = "warning"
    elif flows_healthy_count > 0 and flows_unknown_count == 0:
        overall = "healthy"
    elif status.get("system_health") == "healthy":
        overall = "healthy"
    else:
        overall = "unknown"

    return {
        "overall_health": overall,
        "counts": {
            "issues": len(issues),
            "critical": crit_issues,
            "warning": warn_issues,
            "alarms_firing": alarms_firing,
            "alarms_suppressed": alarms_suppressed,
            "alarms_attention": alarms_firing + alarms_suppressed,
            "alarms_paused": alarms_paused,
            "dlq_total": int(kpis.get("total_dlq_messages") or 0),
            "active_total": int(kpis.get("total_active_messages") or 0),
            "exceptions_1h": int(kpis.get("exception_count_1h") or 0),
            "retries_over_1m": int((status.get("retry_delay_kpis") or {}).get("flows_over_1m") or 0),
            "flows_total": len(flows),
            "flows_healthy": flows_healthy_count,
            "flows_unknown": flows_unknown_count,
            "flows_degraded": flows_degraded_count,
        },
        "issues": issues,
        "healthy_flows": healthy_flows,
    }
