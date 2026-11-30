"""
Shared Cosmos DB config/state persistence and pause helpers for the alarm services
(alarm1.py, alarm2.py, alarm3.py).

Each alarm stores its rule config as a ``config`` document and per-rule alarm
state (last-fired timestamps) as a ``state`` document, both within a Cosmos
partition named after the alarm (``alarm1`` / ``alarm2`` / ``alarm3`` — see
:mod:`dashboard.services.cosmos_store`). This module factors out that previously
triplicated persistence logic; each alarm module keeps its own thin, public wrapper
functions (e.g. ``load_alarm_config``) so callers and tests are unaffected.

Pauses are stored as separate records by :mod:`dashboard.services.alarm_pauses`.
The helpers here adapt those records to the evaluators: :func:`resolve_pause` decides
whether a rule is paused right now, and :func:`pause_rule_now` / :func:`resume_rule`
back the single-rule Pause/Resume buttons. The older ``paused_until`` field in the
state document is no longer written, but is still honoured until it expires so pauses
created before the upgrade keep working.
"""

from __future__ import annotations

import copy
import logging
import time
from datetime import datetime, timezone
from threading import Lock

from dashboard import config
from dashboard.services import alarm_pauses, cosmos_store
from dashboard.services.alarm_time_utils import get_current_period

log = logging.getLogger(__name__)


def should_send_email(rule_cfg: dict, now: datetime) -> bool:
    """Return True when an alarm rule is permitted to send an alert email at *now*.

    Respects both ``email_alerts_enabled`` and ``email_ooh_enabled``: when
    ``email_ooh_enabled`` is False, alert emails are only sent during UK Day
    hours (Monday–Friday 09:00–17:00 UK time) and are suppressed during
    Evening and Weekend periods.
    """
    if not rule_cfg.get("email_alerts_enabled", False):
        return False
    if get_current_period(now) == "day":
        return True
    return bool(rule_cfg.get("email_ooh_enabled", False))

# Short-TTL in-memory cache for alarm config documents (invalidated on write).
# Prevents every page render (/, /flows, /alarms) from issuing 3 sequential
# Cosmos DB point reads when rules haven't changed.
_config_cache_lock = Lock()
_config_cache: dict[tuple[str, str], tuple[dict, float]] = {}
_config_cache_gen: dict[str, int] = {"n": 0}


def invalidate_config_cache(partition_key: str | None = None, config_doc_id: str = "config") -> None:
    """Clear cached alarm config for one alarm (or all alarms when ``partition_key`` is None)."""
    with _config_cache_lock:
        _config_cache_gen["n"] += 1
        if partition_key is None:
            _config_cache.clear()
        else:
            _config_cache.pop((partition_key, config_doc_id), None)


def load_config(partition_key: str, config_doc_id: str = "config", *, strict: bool = False) -> dict:
    """Load an alarm's rule config from Cosmos DB (short-TTL cached).

    With ``strict=True``, bypasses the cache and raises
    :class:`~dashboard.services.cosmos_store.CosmosUnavailableError` on a transient
    Cosmos read failure so write paths never merge into a fake empty dict and wipe
    other flows' rules. Non-strict reads never cache failed Cosmos reads.
    """
    cache_key = (partition_key, config_doc_id)
    ttl = config.API_CACHE_TTL
    stale_fallback: dict | None = None
    with _config_cache_lock:
        cached = _config_cache.get(cache_key)
        if not strict and cached is not None and (time.monotonic() - cached[1]) <= ttl:
            return copy.deepcopy(cached[0])
        if cached is not None:
            stale_fallback = copy.deepcopy(cached[0])
        read_gen = _config_cache_gen["n"]

    try:
        if strict or cosmos_store.is_configured():
            try:
                doc = cosmos_store.get_document(partition_key, config_doc_id, strict=True)
            except TypeError:
                # Compatible with unit tests that patch get_document without accepting strict=.
                doc = cosmos_store.get_document(partition_key, config_doc_id)
        else:
            doc = cosmos_store.get_document(partition_key, config_doc_id)
    except cosmos_store.CosmosUnavailableError:
        if strict:
            raise
        # Do not poison the cache with an empty config on transient Cosmos outages.
        return stale_fallback if stale_fallback is not None else {"rules": {}}

    if not doc:
        result: dict = {"rules": {}}
    else:
        doc.setdefault("rules", {})
        result = doc

    with _config_cache_lock:
        if _config_cache_gen["n"] == read_gen:
            _config_cache[cache_key] = (copy.deepcopy(result), time.monotonic())
    return result


def save_config(partition_key: str, cfg: dict, config_doc_id: str = "config") -> bool:
    """Persist an alarm's rule config to Cosmos DB and invalidate its cached copy."""
    ok = cosmos_store.upsert_document(partition_key, config_doc_id, cfg, doc_type="alarm_config")
    invalidate_config_cache(partition_key, config_doc_id)
    return ok


def load_state(partition_key: str, state_doc_id: str = "state") -> dict:
    """Load an alarm's per-rule state (last_alarm_at timestamps, pauses) from Cosmos.

    Returns empty state when none is stored.
    """
    doc = cosmos_store.get_document(partition_key, state_doc_id)
    if not doc:
        return {"rules": {}}
    doc.setdefault("rules", {})
    return doc


def save_state(partition_key: str, state: dict, state_doc_id: str = "state") -> None:
    """Persist an alarm's per-rule state to Cosmos DB."""
    cosmos_store.upsert_document(partition_key, state_doc_id, state, doc_type="alarm_state")


# Pause fields present on every status row; overwritten by resolve_pause() output when paused.
EMPTY_PAUSE_FIELDS: dict = {
    "pause_remaining": None,
    "pause_reason": "",
    "paused_until": None,
    "pause_id": None,
    "pause_scope": None,
    "paused_by": "",
    "pause_indefinite": False,
}


def pause_rule_now(
    alarm_type: str,
    known_rules: dict[str, str],
    rule_id: str,
    duration_minutes: int | None,
    reason: str,
    requested_by: str,
) -> dict:
    """Create a single-rule pause starting now; ``duration_minutes=None`` pauses until cancelled.

    ``known_rules`` maps this alarm type's rule ids to workflow ids. Raises
    ``alarm_pauses.PauseError`` / ``PausePersistenceError`` on invalid input or storage failure.
    """
    payload = {
        "scope_type": alarm_pauses.SCOPE_RULE,
        "targets": [{"alarm_type": alarm_type, "rule_id": rule_id}],
        "start": None,
        "end_mode": alarm_pauses.END_INDEFINITE if duration_minutes is None else alarm_pauses.END_DURATION,
        "duration_minutes": duration_minutes,
        "reason": reason,
        "requested_by": requested_by,
    }
    return alarm_pauses.create_pause(payload, {alarm_type: known_rules})


def resume_rule(
    alarm_type: str,
    known_rules: dict[str, str],
    rule_id: str,
    alarm_label: str,
    state_doc_id: str = "state",
) -> None:
    """Resume a rule: cancel its single-rule pause record, then clear any legacy pause.

    Raises ``alarm_pauses.PauseConflictError`` if the rule is covered by a wider pause,
    leaving the legacy pause untouched.
    """
    alarm_pauses.cancel_rule_pause(alarm_type, rule_id, known_rules.get(rule_id, ""))
    unpause_rule(alarm_type, rule_id, alarm_label, state_doc_id)


def resolve_pause(
    rule_state: dict,
    alarm_type: str,
    rule_id: str,
    workflow_id: str,
    pauses: list[dict],
    now: datetime,
) -> dict | None:
    """Return status-row pause fields if the rule is paused now, else ``None``.

    Checks pause records first, then the legacy per-rule ``paused_until`` state field
    (no longer written, honoured until it expires).
    """
    pause = alarm_pauses.active_pause_for(pauses, alarm_type, rule_id, workflow_id, now)
    if pause is not None:
        return alarm_pauses.pause_row_fields(pause, now)

    legacy_until = parse_log_analytics_datetime(rule_state.get("paused_until"))
    if legacy_until and legacy_until > now:
        return {
            "pause_remaining": round((legacy_until - now).total_seconds() / 60, 0),
            "pause_reason": rule_state.get("pause_reason", ""),
            "paused_until": alarm_pauses.format_london(legacy_until),
            "pause_id": None,
            "pause_scope": alarm_pauses.SCOPE_RULE,
            "paused_by": "",
            "pause_indefinite": False,
        }
    return None


def clear_expired_legacy_pause(state_rules: dict, rule_id: str, now: datetime) -> bool:
    """Drop an elapsed legacy ``paused_until`` from ``state_rules`` in place. Returns whether it changed."""
    rule_state = state_rules.get(rule_id, {})
    legacy_until = parse_log_analytics_datetime(rule_state.get("paused_until"))
    if not legacy_until or legacy_until > now:
        return False
    rule_state.pop("paused_until", None)
    rule_state.pop("pause_reason", None)
    if not rule_state:
        del state_rules[rule_id]
    return True


def unpause_rule(
    partition_key: str,
    rule_id: str,
    alarm_label: str,
    state_doc_id: str = "state",
) -> None:
    """Remove a legacy ``paused_until`` pause from a rule's state, restoring normal evaluation."""
    state = load_state(partition_key, state_doc_id)
    state_rules = state.get("rules", {})
    if "paused_until" not in state_rules.get(rule_id, {}):
        return
    rule_state = state_rules.get(rule_id, {})
    rule_state.pop("paused_until", None)
    rule_state.pop("pause_reason", None)
    if rule_state:
        state_rules[rule_id] = rule_state
    elif rule_id in state_rules:
        del state_rules[rule_id]
    save_state(partition_key, state, state_doc_id)
    log.info("%s rule %s unpaused", alarm_label, rule_id)


def parse_log_analytics_datetime(raw: object) -> datetime | None:
    """Parse a datetime from a Log Analytics row value or ISO string, normalising to UTC."""
    if raw is None:
        return None
    if isinstance(raw, datetime):
        return raw if raw.tzinfo else raw.replace(tzinfo=timezone.utc)
    try:
        dt = datetime.fromisoformat(str(raw))
        return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
    except (ValueError, TypeError):
        return None


def format_duration(minutes: float) -> str:
    """Format a duration in minutes as a human-readable string (e.g. ``"2.5 hours"``)."""
    if minutes < 1:
        return "< 1 minute"
    if minutes < 60:
        m = int(minutes)
        return f"{m} minute{'s' if m != 1 else ''}"
    hours = minutes / 60
    if hours < 24:
        return f"{hours:.1f} hour{'s' if hours != 1.0 else ''}"
    days = hours / 24
    return f"{days:.1f} day{'s' if days != 1.0 else ''}"
