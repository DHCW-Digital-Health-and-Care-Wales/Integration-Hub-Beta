"""Alarm 3 service — message processing failure monitoring.

Config and state are persisted to Azure Cosmos DB (see :mod:`dashboard.services.cosmos_store`).
Config is stored as the ``config`` document and per-rule alarm state (last-fired
timestamps) as the ``state`` document, both in the ``alarm3`` partition. Pauses
are separate records managed by :mod:`dashboard.services.alarm_pauses`.

Each rule monitors MESSAGE_FAILED events for a specific workflow_id and has
the following settings:
  alarm_enabled            – bool, whether Alarm 3 is active for this rule
  display_name             – human-readable label
  workflow_id              – customDimensions["workflow_id"] filter value
  window_duration_minutes  – lookback window for the failure count query
  threshold                – fire when MESSAGE_FAILED count >= this value
  alerting_gap_minutes     – cooldown before the alarm re-fires
  email_alerts_enabled     – bool, whether to send email on alarm

Status values returned per rule:
  'critical'   – failure count at/above threshold, cooldown has expired
  'suppressed' – failure count at/above threshold but within cooldown
  'healthy'    – failure count below threshold
  'unknown'    – query failed or no Log Analytics workspace configured
  'paused'     – covered by an active pause; not evaluated and no email sent
"""

from __future__ import annotations

import html
import logging
import re
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from typing import Any

from azure.monitor.query import LogsQueryStatus

from dashboard import config
from dashboard.services import alarm_base, alarm_pauses
from dashboard.services.azure_monitor import _get_logs_client
from dashboard.services.email_service import dispatch_email, send_alert_email

log = logging.getLogger(__name__)

# Cosmos partition (alarm namespace) and document ids for this alarm's config/state.
COSMOS_PK = "alarm3"
CONFIG_DOC_ID = "config"
STATE_DOC_ID = "state"

DEFAULT_WINDOW_MINUTES = 15
DEFAULT_THRESHOLD = 1
DEFAULT_ALERTING_GAP = 60

KNOWN_RULES: list[dict] = [
    {
        "id": "phw-to-mpi-failures",
        "display_name": "PHW → MPI Failures",
        "workflow_id": "phw-to-mpi",
    },
]


# ---------------------------------------------------------------------------
# Config / state persistence
# ---------------------------------------------------------------------------


def load_alarm3_config(*, strict: bool = False) -> dict:
    """Load Alarm 3 config from Cosmos DB. Returns empty config when none is stored."""
    return alarm_base.load_config(COSMOS_PK, CONFIG_DOC_ID, strict=strict)


def save_alarm3_config(cfg: dict) -> bool:
    """Persist Alarm 3 config to Cosmos DB."""
    return alarm_base.save_config(COSMOS_PK, cfg, CONFIG_DOC_ID)


def _load_alarm3_state() -> dict:
    """Load per-rule Alarm 3 state (last_alarm_at timestamps) from Cosmos. Returns empty state when none is stored."""
    return alarm_base.load_state(COSMOS_PK, STATE_DOC_ID)


def _save_alarm3_state(state: dict) -> None:
    """Persist per-rule Alarm 3 state to Cosmos DB."""
    alarm_base.save_state(COSMOS_PK, state, STATE_DOC_ID)


_DEFAULT_SAVE_ALARM3_STATE = _save_alarm3_state


# ---------------------------------------------------------------------------
# Pause / unpause helpers
# ---------------------------------------------------------------------------


def pause_alarm3_rule(
    rule_id: str, duration_minutes: int | None, reason: str, requested_by: str
) -> dict:
    """Pause a specific Alarm 3 rule from now, for ``duration_minutes`` or indefinitely (``None``)."""
    return alarm_base.pause_rule_now(
        COSMOS_PK, _known_rule_workflows(), rule_id, duration_minutes, reason, requested_by
    )


def unpause_alarm3_rule(rule_id: str) -> None:
    """Resume a specific Alarm 3 rule (raises ``PauseConflictError`` if paused by a wider pause)."""
    alarm_base.resume_rule(COSMOS_PK, _known_rule_workflows(), rule_id, "Alarm 3", STATE_DOC_ID)


def _known_rule_workflows() -> dict[str, str]:
    """Return ``{rule_id: workflow_id}`` for every known, non-deleted Alarm 3 rule."""
    return {r["id"]: (r.get("workflow_id") or "").strip() for r in get_alarm3_config_page_data()}


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _parse_dt(raw: object) -> datetime | None:
    """Parse a datetime from a Log Analytics row value or ISO string, normalising to UTC."""
    return alarm_base.parse_log_analytics_datetime(raw)


def _window_label(minutes: int) -> str:
    """Convert a window duration in minutes to a short human-readable string (e.g. ``"15 min"``)."""
    if minutes < 60:
        return f"{minutes} min"
    hours = minutes / 60
    if hours < 24:
        return f"{hours:.0f} hr{'s' if hours != 1 else ''}"
    days = hours / 24
    return f"{days:.0f} day{'s' if days != 1 else ''}"


# ---------------------------------------------------------------------------
# Log Analytics query
# ---------------------------------------------------------------------------


def _query_window_failures(window_minutes: int, window_rules: list[dict]) -> dict[str, int | None]:
    """Query MESSAGE_FAILED counts for a group of rules sharing *window_minutes*."""
    rule_safe_ids = {
        r["id"]: re.sub(r"[^a-zA-Z0-9_\-]", "", r.get("workflow_id") or "")
        for r in window_rules
    }
    safe_ids = list(dict.fromkeys(s for s in rule_safe_ids.values() if s))
    if not safe_ids:
        return {r["id"]: None for r in window_rules}

    ids_kql = ", ".join(f'"{s}"' for s in safe_ids)
    resource_filter = ""
    if config.AZURE_APP_INSIGHTS_RESOURCE_ID:
        resource_filter = f"\n        | where _ResourceId =~ '{config.AZURE_APP_INSIGHTS_RESOURCE_ID}'"

    # Pre-filter with KQL term-index `has` / `has_any` and parse JSON once per matching row
    # so >99% of non-failure traces skip parse_json(Properties) completely.
    query = f"""
    AppTraces
    | where TimeGenerated > ago({window_minutes}m){resource_filter}
    | where Message has "Integration Hub Event"
    | where Properties has "MESSAGE_FAILED"
    | where Properties has_any ({ids_kql})
    | extend props = parse_json(Properties)
    | extend workflow_id = tostring(props["workflow_id"]),
             event_type  = tostring(props["event_type"])
    | where workflow_id in ({ids_kql})
    | where event_type == "MESSAGE_FAILED"
    | summarize Total = count() by workflow_id
    """
    try:
        client = _get_logs_client()
        response = client.query_workspace(
            workspace_id=config.AZURE_LOG_ANALYTICS_WORKSPACE_ID,
            query=query,
            timespan=timedelta(minutes=window_minutes),
            server_timeout=20,
        )
        if response.status != LogsQueryStatus.SUCCESS:
            log.warning("alarm3 query partial/failed for window=%dm", window_minutes)
            return {r["id"]: None for r in window_rules}

        found: dict[str, int] = {}
        for table in response.tables:
            for row in table.rows:
                row_dict = dict(zip(table.columns, row))
                wid = (row_dict.get("workflow_id") or "").strip()
                val = row_dict.get("Total")
                if wid:
                    found[wid] = int(val) if val is not None else 0

        # Empty workflow_id → unknown (None); valid workflow with no rows → 0 failures.
        return {
            r["id"]: (found.get(rule_safe_ids[r["id"]], 0) if rule_safe_ids[r["id"]] else None)
            for r in window_rules
        }
    except Exception as exc:
        log.error("alarm3 query failed for window=%dm: %s", window_minutes, exc)
        return {r["id"]: None for r in window_rules}


def get_failure_counts(rules: list[dict]) -> dict[str, int | None]:
    """Query MESSAGE_FAILED count per workflow_id over each rule's window.

    Rules are grouped by window_duration_minutes to minimise round-trips, and
    distinct window buckets are queried concurrently.
    Returns {rule_id: count | None}.
    """
    if not config.AZURE_LOG_ANALYTICS_WORKSPACE_ID or not rules:
        return {r["id"]: None for r in rules}

    by_window: dict[int, list[dict]] = {}
    for rule in rules:
        w = int(rule.get("window_duration_minutes", DEFAULT_WINDOW_MINUTES))
        by_window.setdefault(w, []).append(rule)

    if len(by_window) == 1:
        (window_minutes, window_rules), = by_window.items()
        return _query_window_failures(window_minutes, window_rules)

    results: dict[str, int | None] = {}
    items = list(by_window.items())
    with ThreadPoolExecutor(max_workers=min(4, len(items))) as pool:
        for partial in pool.map(lambda pair: _query_window_failures(pair[0], pair[1]), items):
            results.update(partial)
    return results


# ---------------------------------------------------------------------------
# Email notification
# ---------------------------------------------------------------------------


def _send_alarm3_email(
    rule_id: str,
    display_name: str,
    failure_count: int,
    threshold: int,
    window_minutes: int,
    workflow_id: str,
    now: datetime,
    email_alerts_enabled: bool = False,
    *,
    async_send: bool = False,
    lease_id: str | None = None,
) -> None:
    """Send an HTML email via Azure Communication Services when Alarm 3 fires."""
    if not email_alerts_enabled:
        return

    window_label = _window_label(window_minutes)
    safe_subject_name = re.sub(r"[\r\n]+", " ", display_name).strip()
    escaped_name = html.escape(display_name, quote=True)
    escaped_wf = html.escape(workflow_id, quote=True)
    subject = f"[Integration Hub] Alarm 3 — {safe_subject_name} message failures ({failure_count} failed)"
    body = f"""<html><body style="font-family:Arial,sans-serif;color:#333;max-width:600px;">
<h2 style="color:#c0392b;border-bottom:2px solid #c0392b;padding-bottom:8px;">
  &#x26A0; Integration Hub — Alarm 3: Message Processing Failures
</h2>
<p style="color:#555;font-size:14px;">
  The following workflow has recorded MESSAGE_FAILED events above the configured threshold.
</p>
<table cellpadding="8" cellspacing="0"
       style="border-collapse:collapse;font-size:14px;width:100%;
              background:#f9f9f9;border:1px solid #ddd;border-radius:4px;">
  <tr style="background:#fff;">
    <td style="font-weight:bold;width:180px;border-bottom:1px solid #eee;">Rule</td>
    <td style="border-bottom:1px solid #eee;">{escaped_name}</td>
  </tr>
  <tr>
    <td style="font-weight:bold;border-bottom:1px solid #eee;">Workflow ID</td>
    <td style="border-bottom:1px solid #eee;font-family:monospace;">{escaped_wf}</td>
  </tr>
  <tr style="background:#fff;">
    <td style="font-weight:bold;border-bottom:1px solid #eee;">Failures Detected</td>
    <td style="border-bottom:1px solid #eee;color:#c0392b;font-weight:bold;">{failure_count:,}</td>
  </tr>
  <tr>
    <td style="font-weight:bold;border-bottom:1px solid #eee;">Threshold</td>
    <td style="border-bottom:1px solid #eee;">&gt;= {threshold:,}</td>
  </tr>
  <tr style="background:#fff;">
    <td style="font-weight:bold;border-bottom:1px solid #eee;">Lookback Window</td>
    <td style="border-bottom:1px solid #eee;">{window_label}</td>
  </tr>
  <tr>
    <td style="font-weight:bold;">Fired At (UTC)</td>
    <td>{now.strftime("%d %b %Y  %H:%M:%S UTC")}</td>
  </tr>
</table>
<p style="font-size:12px;color:#999;margin-top:24px;">
  NHS Wales Integration Hub — automated alarm notification
</p>
</body></html>"""

    def _deliver() -> None:
        if lease_id is not None:
            if not alarm_base.verify_and_renew_email_lease(COSMOS_PK, rule_id, lease_id):
                log.info("Skipping alarm 3 email for %s — lease %s no longer owned", rule_id, lease_id)
                return
            try:
                sent = send_alert_email(
                    subject,
                    body,
                    before_retry=lambda: alarm_base.verify_and_renew_email_lease(COSMOS_PK, rule_id, lease_id),
                )
            except TypeError:
                sent = send_alert_email(subject, body)
        else:
            sent = send_alert_email(subject, body)
        if not sent and config.ALERT_EMAIL_ENABLED:
            # send_alert_email() already logs a warning (missing config) or error (send
            # failure, e.g. ACS throttling) for real failure cases. When ALERT_EMAIL_ENABLED
            # is False, a False return is expected/intentional, so avoid a noisy log here.
            log.warning("Failed to send alarm 3 email for %s", rule_id)
        if lease_id is not None:
            delivered = sent or not config.ALERT_EMAIL_ENABLED
            alarm_base.commit_email_delivery(COSMOS_PK, rule_id, lease_id, delivered, now)

    if async_send:
        dispatch_email(_deliver)
    else:
        _deliver()


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------


def get_alarm3_status() -> list[dict]:
    """Evaluate Alarm 3 for all enabled rules and return their status rows.

    Status values:
        'critical'   – failure count >= threshold, cooldown expired
        'suppressed' – failure count >= threshold, within cooldown
        'healthy'    – failure count below threshold
        'unknown'    – query failed or Log Analytics not configured
        'paused'     – covered by an active pause; not evaluated and no email sent

    Every row carries the pause fields from ``alarm_base.EMPTY_PAUSE_FIELDS`` (filled
    in when paused) plus ``scheduled_pause`` — the next upcoming pause, or ``None``.
    """
    cfg = load_alarm3_config()
    rules_cfg = cfg.get("rules", {})

    all_rules = _all_known_rules(rules_cfg)
    enabled_rules = [r for r in all_rules if rules_cfg.get(r["id"], {}).get("alarm_enabled", False)]

    if not enabled_rules:
        return []

    counts = get_failure_counts(enabled_rules)
    now = datetime.now(timezone.utc)

    state = _load_alarm3_state()
    state_rules = state.setdefault("rules", {})
    state_dirty = False
    pauses = alarm_pauses.list_pauses()

    results: list[dict] = []
    pending_emails: list[dict[str, Any]] = []
    recovered_rids: list[str] = []
    expired_legacy_rids: list[str] = []
    non_email_fired_rids: list[str] = []

    for rule in enabled_rules:
        rid = rule["id"]
        rule_cfg = rules_cfg.get(rid, {})
        threshold = int(rule_cfg.get("threshold", DEFAULT_THRESHOLD))
        gap = int(rule_cfg.get("alerting_gap_minutes", DEFAULT_ALERTING_GAP))
        count = counts.get(rid)
        workflow_id = (rule_cfg.get("workflow_id", rule.get("workflow_id", "")) or "").strip()

        # Check for a pause before any alarm evaluation so no email can be sent.
        pause_fields = alarm_base.resolve_pause(
            state_rules.get(rid, {}), COSMOS_PK, rid, workflow_id, pauses, now
        )
        if pause_fields is not None:
            results.append(
                {
                    **_build_row(
                        rid, rule, rule_cfg, count=count, status="paused", cooldown_remaining=None, now=now
                    ),
                    **pause_fields,
                }
            )
            continue
        if alarm_base.clear_expired_legacy_pause(state_rules, rid, now):
            state_dirty = True
            expired_legacy_rids.append(rid)

        if count is None:
            results.append(
                _build_row(rid, rule, rule_cfg, count=None, status="unknown", cooldown_remaining=None, now=now)
            )
            continue

        in_alarm = count >= threshold

        if not in_alarm:
            alarm_base.clear_local_rule_state(COSMOS_PK, rid)
            if rid in state_rules:
                del state_rules[rid]
                state_dirty = True
                recovered_rids.append(rid)
            results.append(
                _build_row(rid, rule, rule_cfg, count=count, status="healthy", cooldown_remaining=None, now=now)
            )
            continue

        # --- In alarm condition ---
        remaining = alarm_base.cooldown_remaining_minutes(
            state_rules.get(rid, {}),
            gap,
            now,
            partition_key=COSMOS_PK,
            rule_id=rid,
        )

        if remaining is not None:
            results.append(
                _build_row(
                    rid, rule, rule_cfg, count=count, status="suppressed", cooldown_remaining=remaining, now=now
                )
            )
            continue

        row = _build_row(rid, rule, rule_cfg, count=count, status="critical", cooldown_remaining=None, now=now)
        results.append(row)

        if alarm_base.should_send_email(rule_cfg, now):
            pending_emails.append(
                {
                    "row": row,
                    "alerting_gap": gap,
                    "kwargs": {
                        "rule_id": rid,
                        "display_name": rule_cfg.get("display_name") or rule.get("display_name", rid),
                        "failure_count": count,
                        "threshold": threshold,
                        "window_minutes": int(rule_cfg.get("window_duration_minutes", DEFAULT_WINDOW_MINUTES)),
                        "workflow_id": rule_cfg.get("workflow_id", rule.get("workflow_id", "")),
                        "now": now,
                        "email_alerts_enabled": True,
                    },
                }
            )
        else:
            state_rules.setdefault(rid, {})["last_alarm_at"] = now.isoformat()
            state_dirty = True
            non_email_fired_rids.append(rid)

    if state_dirty:
        if alarm_base.cosmos_store.is_configured() and _save_alarm3_state is _DEFAULT_SAVE_ALARM3_STATE:
            alarm_base.apply_state_deltas(
                COSMOS_PK,
                recovered_rids=recovered_rids,
                expired_legacy_rids=expired_legacy_rids,
                non_email_fired_rids=non_email_fired_rids,
                now=now,
            )
        else:
            _save_alarm3_state({"rules": state_rules})

    for item in pending_emails:
        email_kwargs = item["kwargs"]
        alerting_gap = item["alerting_gap"]
        claimed, lease_id = alarm_base.claim_email_lease(
            COSMOS_PK, email_kwargs["rule_id"], alerting_gap, now
        )
        if not claimed:
            item["row"]["status"] = "suppressed"
            item["row"]["cooldown_remaining"] = round(float(alerting_gap), 0)
            continue
        _send_alarm3_email(**email_kwargs, lease_id=lease_id, async_send=True)

    alarm_pauses.annotate_scheduled(results, COSMOS_PK, pauses, now)
    _order = {"paused": 0, "critical": 1, "suppressed": 2, "unknown": 3, "healthy": 4}
    results.sort(key=lambda r: _order.get(r["status"], 9))
    return results


def _build_row(
    rid: str,
    rule_seed: dict,
    rule_cfg: dict,
    count: int | None,
    status: str,
    cooldown_remaining: float | None,
    now: datetime,
) -> dict:
    """Build the status-row dict for a single Alarm 3 rule."""
    window = int(rule_cfg.get("window_duration_minutes", DEFAULT_WINDOW_MINUTES))
    return {
        "id": rid,
        "display_name": rule_cfg.get("display_name") or rule_seed.get("display_name", rid),
        "workflow_id": rule_cfg.get("workflow_id", rule_seed.get("workflow_id", "")),
        "window_duration_minutes": window,
        "window_label": _window_label(window),
        "threshold": int(rule_cfg.get("threshold", DEFAULT_THRESHOLD)),
        "alerting_gap_minutes": int(rule_cfg.get("alerting_gap_minutes", DEFAULT_ALERTING_GAP)),
        "failure_count": count,
        "failure_display": f"{count:,}" if count is not None else "—",
        "status": status,
        "cooldown_remaining": round(cooldown_remaining, 0) if cooldown_remaining is not None else None,
        **alarm_base.EMPTY_PAUSE_FIELDS,
    }


def _all_known_rules(rules_cfg: dict) -> list[dict]:
    """Merge the seed list with any extra rules stored in config, skipping deleted ones."""
    seen: set[str] = set()
    merged: list[dict] = []
    for r in KNOWN_RULES:
        seen.add(r["id"])
        rule_data = rules_cfg.get(r["id"], {})
        if not rule_data.get("deleted", False):
            merged.append(
                {
                    **r,
                    "display_name": rule_data.get("display_name") or r.get("display_name", r["id"]),
                    "workflow_id": rule_data.get("workflow_id", r.get("workflow_id", "")),
                    "window_duration_minutes": int(rule_data.get("window_duration_minutes", DEFAULT_WINDOW_MINUTES)),
                }
            )
    for rid, rule_data in rules_cfg.items():
        if rid not in seen and not rule_data.get("deleted", False):
            merged.append(
                {
                    "id": rid,
                    "display_name": rule_data.get("display_name", rid),
                    "workflow_id": rule_data.get("workflow_id", ""),
                    "window_duration_minutes": int(rule_data.get("window_duration_minutes", DEFAULT_WINDOW_MINUTES)),
                }
            )
    return merged


def generate_rule_id(workflow_id: str, existing_ids: set[str]) -> str:
    """Generate a unique kebab-case rule ID from workflow_id."""
    base = re.sub(r"[^a-z0-9]+", "-", workflow_id.lower()).strip("-") + "-failures"
    rid = base
    i = 2
    while rid in existing_ids:
        rid = f"{base}-{i}"
        i += 1
    return rid


def get_alarm3_config_page_data() -> list[dict]:
    """Return all known rules with their current settings for the config form."""
    cfg = load_alarm3_config()
    rules_cfg = cfg.get("rules", {})
    return [
        {
            "id": r["id"],
            "display_name": rules_cfg.get(r["id"], {}).get("display_name") or r.get("display_name", r["id"]),
            "alarm_enabled": rules_cfg.get(r["id"], {}).get("alarm_enabled", False),
            "workflow_id": rules_cfg.get(r["id"], {}).get("workflow_id", r.get("workflow_id", "")),
            "window_duration_minutes": int(
                rules_cfg.get(r["id"], {}).get("window_duration_minutes", DEFAULT_WINDOW_MINUTES)
            ),
            "threshold": int(rules_cfg.get(r["id"], {}).get("threshold", DEFAULT_THRESHOLD)),
            "alerting_gap_minutes": int(rules_cfg.get(r["id"], {}).get("alerting_gap_minutes", DEFAULT_ALERTING_GAP)),
            "email_alerts_enabled": rules_cfg.get(r["id"], {}).get("email_alerts_enabled", False),
            "email_ooh_enabled": (
                rules_cfg.get(r["id"], {}).get("email_ooh_enabled", False)
                and rules_cfg.get(r["id"], {}).get("email_alerts_enabled", False)
            ),
        }
        for r in _all_known_rules(rules_cfg)
    ]
