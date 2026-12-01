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
import uuid
from collections.abc import Callable
from datetime import datetime, timedelta, timezone
from threading import Lock
from typing import Any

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


def update_config_atomic(
    partition_key: str,
    mutator: Callable[[dict], Any],
    config_doc_id: str = "config",
    *,
    max_attempts: int = 5,
) -> tuple[Any, bool]:
    """Read, mutate, and conditionally persist an alarm config using Cosmos ETag CAS.

    Retries up to *max_attempts* on :class:`~dashboard.services.cosmos_store.CosmosConflictError`
    so concurrent edits to different flows merge cleanly instead of clobbering each other.
    Raises :class:`~dashboard.services.cosmos_store.CosmosUnavailableError` on read failure
    and :class:`~dashboard.services.cosmos_store.CosmosConflictError` if retries are exhausted.
    """
    for attempt in range(max(1, max_attempts)):
        doc, etag = cosmos_store.get_document_with_etag(partition_key, config_doc_id, strict=True)
        cfg: dict = copy.deepcopy(doc) if doc else {"rules": {}}
        cfg.setdefault("rules", {})
        result = mutator(cfg)
        try:
            ok = cosmos_store.replace_document(
                partition_key,
                config_doc_id,
                cfg,
                etag=etag,
                doc_type="alarm_config",
            )
        except cosmos_store.CosmosConflictError:
            if attempt + 1 >= max(1, max_attempts):
                raise
            log.info(
                "Retrying alarm config save for %s/%s after concurrent update (attempt %d/%d)",
                partition_key,
                config_doc_id,
                attempt + 1,
                max_attempts,
            )
            continue
        invalidate_config_cache(partition_key, config_doc_id)
        return result, ok
    raise cosmos_store.CosmosConflictError(f"Failed to update {partition_key}/{config_doc_id} after retries.")


# ---------------------------------------------------------------------------
# Delivery-confirmed email leases & in-process fallback cooldowns
# ---------------------------------------------------------------------------

# Short lease held while ACS delivers an alert email. If the container is killed
# mid-send, the lease expires automatically so the next evaluation retries rather
# than silently suppressing alerts for the full 60-minute alerting gap.
_EMAIL_LEASE_SECONDS = 120
_CAS_MAX_ATTEMPTS = 5

_local_state_lock = Lock()
_local_cooldowns: dict[tuple[str, str], datetime] = {}
_local_leases: dict[tuple[str, str], tuple[str, datetime]] = {}


def reset_local_state_for_tests() -> None:
    """Clear in-process fallback cooldowns and leases (used by unit tests)."""
    with _local_state_lock:
        _local_cooldowns.clear()
        _local_leases.clear()


def clear_local_rule_state(partition_key: str, rule_id: str) -> None:
    """Drop in-process fallback cooldown/lease when a rule recovers to healthy."""
    key = (partition_key, rule_id)
    with _local_state_lock:
        _local_cooldowns.pop(key, None)
        _local_leases.pop(key, None)


def _active_cooldown_or_lease_remaining(
    rule_state: dict,
    alerting_gap_minutes: int,
    now: datetime,
    *,
    partition_key: str | None = None,
    rule_id: str | None = None,
) -> float | None:
    """Return remaining suppression minutes if *rule_state* is in cooldown or active lease, else None."""
    last_alarm_at = parse_log_analytics_datetime(rule_state.get("last_alarm_at"))
    lease_until = parse_log_analytics_datetime(rule_state.get("email_lease_until"))

    if partition_key and rule_id:
        key = (partition_key, rule_id)
        with _local_state_lock:
            local_last = _local_cooldowns.get(key)
            local_lease = _local_leases.get(key)
        if local_last and (last_alarm_at is None or local_last > last_alarm_at):
            last_alarm_at = local_last
        if local_lease and (lease_until is None or local_lease[1] > lease_until):
            lease_until = local_lease[1]

    if last_alarm_at is not None:
        mins_since = (now - last_alarm_at).total_seconds() / 60
        if mins_since < alerting_gap_minutes:
            return alerting_gap_minutes - mins_since

    if lease_until is not None and lease_until > now:
        return max(0.0, (lease_until - now).total_seconds() / 60)

    return None


def cooldown_remaining_minutes(
    rule_state: dict,
    alerting_gap_minutes: int,
    now: datetime,
    *,
    partition_key: str | None = None,
    rule_id: str | None = None,
) -> float | None:
    """Return remaining suppression minutes for a rule in cooldown or active email lease."""
    return _active_cooldown_or_lease_remaining(
        rule_state,
        alerting_gap_minutes,
        now,
        partition_key=partition_key,
        rule_id=rule_id,
    )


def claim_email_lease(
    partition_key: str,
    rule_id: str,
    alerting_gap_minutes: int,
    now: datetime,
    state_doc_id: str = "state",
) -> tuple[bool, str | None]:
    """Atomically claim the right to send an alert email for ``(partition_key, rule_id)``.

    Uses Cosmos ETag compare-and-swap when Cosmos is configured so only a single
    replica/thread dispatches an email across rolling deployments or concurrent polls.
    Falls back to an in-process lock/lease map when Cosmos is unconfigured or
    transiently unreachable, preventing 30-second alert email storms during outages.
    """
    lease_id = uuid.uuid4().hex
    lease_until = now + timedelta(seconds=_EMAIL_LEASE_SECONDS)
    key = (partition_key, rule_id)

    # Fast in-process guard against duplicate claims across local Gunicorn threads.
    with _local_state_lock:
        local_last = _local_cooldowns.get(key)
        if local_last is not None and (now - local_last).total_seconds() / 60 < alerting_gap_minutes:
            return False, None
        local_lease = _local_leases.get(key)
        if local_lease is not None and local_lease[1] > now:
            return False, None
        _local_leases[key] = (lease_id, lease_until)

    if not cosmos_store.is_configured():
        return True, lease_id

    for attempt in range(_CAS_MAX_ATTEMPTS):
        try:
            doc, etag = cosmos_store.get_document_with_etag(partition_key, state_doc_id, strict=True)
        except cosmos_store.CosmosUnavailableError:
            log.warning(
                "Cosmos unavailable claiming email lease for %s/%s — using local in-process lease",
                partition_key,
                rule_id,
            )
            return True, lease_id

        state: dict = copy.deepcopy(doc) if doc else {"rules": {}}
        state_rules: dict = state.setdefault("rules", {})
        rule_state: dict = state_rules.setdefault(rule_id, {})

        existing_last = parse_log_analytics_datetime(rule_state.get("last_alarm_at"))
        existing_lease = parse_log_analytics_datetime(rule_state.get("email_lease_until"))
        in_cooldown = existing_last is not None and (now - existing_last).total_seconds() / 60 < alerting_gap_minutes
        in_lease = existing_lease is not None and existing_lease > now
        if in_cooldown or in_lease:
            with _local_state_lock:
                cur = _local_leases.get(key)
                if cur and cur[0] == lease_id:
                    _local_leases.pop(key, None)
                if existing_last is not None:
                    _local_cooldowns[key] = existing_last
            return False, None

        rule_state["email_lease_id"] = lease_id
        rule_state["email_lease_until"] = lease_until.isoformat()
        try:
            ok = cosmos_store.replace_document(
                partition_key,
                state_doc_id,
                state,
                etag=etag,
                doc_type="alarm_state",
            )
        except cosmos_store.CosmosConflictError:
            if attempt + 1 >= _CAS_MAX_ATTEMPTS:
                with _local_state_lock:
                    cur = _local_leases.get(key)
                    if cur and cur[0] == lease_id:
                        _local_leases.pop(key, None)
                return False, None
            continue

        if not ok:
            log.warning(
                "Cosmos write failed claiming email lease for %s/%s — keeping local in-process lease",
                partition_key,
                rule_id,
            )
        return True, lease_id

    return False, None


def verify_and_renew_email_lease(
    partition_key: str,
    rule_id: str,
    lease_id: str,
    now: datetime | None = None,
    state_doc_id: str = "state",
) -> bool:
    """Verify this worker still owns *lease_id* and extend its TTL before sending/retrying.

    Prevents a queued or 429-retried email task from sending a duplicate alert if
    its original lease expired and another replica already took over or delivered.
    Returns ``True`` when ownership is confirmed (and renewed), ``False`` when
    ownership was lost and the caller must abort sending.
    """
    current_time = now or datetime.now(timezone.utc)
    new_until = current_time + timedelta(seconds=_EMAIL_LEASE_SECONDS)
    key = (partition_key, rule_id)

    with _local_state_lock:
        local_lease = _local_leases.get(key)
        if local_lease is not None and local_lease[0] != lease_id:
            return False
        _local_leases[key] = (lease_id, new_until)

    if not cosmos_store.is_configured():
        return True

    for attempt in range(_CAS_MAX_ATTEMPTS):
        try:
            doc, etag = cosmos_store.get_document_with_etag(partition_key, state_doc_id, strict=True)
        except cosmos_store.CosmosUnavailableError:
            # Cosmos blip mid-delivery — keep sending under our verified local lease.
            log.warning("Cosmos unavailable renewing email lease for %s/%s — continuing", partition_key, rule_id)
            return True

        state: dict = copy.deepcopy(doc) if doc else {"rules": {}}
        state_rules: dict = state.setdefault("rules", {})
        rule_state: dict = state_rules.get(rule_id, {})

        if rule_state.get("email_lease_id") != lease_id:
            # Lease was cleared (delivered/recovered) or superseded by another sender.
            with _local_state_lock:
                cur = _local_leases.get(key)
                if cur is not None and cur[0] == lease_id:
                    _local_leases.pop(key, None)
            return False

        rule_state["email_lease_until"] = new_until.isoformat()
        try:
            cosmos_store.replace_document(
                partition_key,
                state_doc_id,
                state,
                etag=etag,
                doc_type="alarm_state",
            )
            return True
        except cosmos_store.CosmosConflictError:
            if attempt + 1 >= _CAS_MAX_ATTEMPTS:
                log.warning("Exhausted ETag retries renewing email lease for %s/%s", partition_key, rule_id)
                return False
            continue
    return False


def commit_email_delivery(
    partition_key: str,
    rule_id: str,
    lease_id: str | None,
    delivered: bool,
    fired_at: datetime,
    state_doc_id: str = "state",
) -> None:
    """Finalise an email lease after delivery completes or fails.

    When *delivered* is ``True``, records ``last_alarm_at`` monotonically (never
    moving a newer cooldown timestamp backwards) and clears the lease fields ONLY
    if the stored ``email_lease_id`` still matches *lease_id* (so a late sender
    never deletes a newer sender's active lease). When ``False``, releases the
    matching lease without recording ``last_alarm_at`` so the next evaluation
    retries delivery rather than silently suppressing the alert for 60 minutes.
    """
    key = (partition_key, rule_id)
    with _local_state_lock:
        cur = _local_leases.get(key)
        if cur is not None and (lease_id is None or cur[0] == lease_id):
            _local_leases.pop(key, None)
        if delivered:
            existing_local = _local_cooldowns.get(key)
            if existing_local is None or fired_at > existing_local:
                _local_cooldowns[key] = fired_at

    if not cosmos_store.is_configured():
        return

    for attempt in range(_CAS_MAX_ATTEMPTS):
        try:
            doc, etag = cosmos_store.get_document_with_etag(partition_key, state_doc_id, strict=True)
        except cosmos_store.CosmosUnavailableError:
            log.warning("Cosmos unavailable committing email delivery for %s/%s", partition_key, rule_id)
            return

        state: dict = copy.deepcopy(doc) if doc else {"rules": {}}
        state_rules: dict = state.setdefault("rules", {})
        rule_state: dict = state_rules.get(rule_id, {})

        if delivered:
            rule_state = state_rules.setdefault(rule_id, {})
            existing_last = parse_log_analytics_datetime(rule_state.get("last_alarm_at"))
            changed = False
            if existing_last is None or fired_at > existing_last:
                rule_state["last_alarm_at"] = fired_at.isoformat()
                changed = True
            if lease_id is None or rule_state.get("email_lease_id") == lease_id:
                if "email_lease_id" in rule_state or "email_lease_until" in rule_state:
                    rule_state.pop("email_lease_id", None)
                    rule_state.pop("email_lease_until", None)
                    changed = True
            if not changed:
                return
        else:
            if not rule_state:
                return
            if lease_id is None or rule_state.get("email_lease_id") == lease_id:
                rule_state.pop("email_lease_id", None)
                rule_state.pop("email_lease_until", None)
                if not rule_state:
                    state_rules.pop(rule_id, None)
            else:
                return

        try:
            cosmos_store.replace_document(
                partition_key,
                state_doc_id,
                state,
                etag=etag,
                doc_type="alarm_state",
            )
            return
        except cosmos_store.CosmosConflictError:
            if attempt + 1 >= _CAS_MAX_ATTEMPTS:
                log.warning("Exhausted ETag retries committing email delivery for %s/%s", partition_key, rule_id)
                return
            continue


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


def update_state_atomic(
    partition_key: str,
    mutator: Callable[[dict], bool],
    state_doc_id: str = "state",
    *,
    max_attempts: int = 5,
) -> bool:
    """Read, mutate, and conditionally persist alarm state using Cosmos ETag CAS.

    ``mutator(state_rules)`` mutates ``state["rules"]`` in place and returns
    ``True`` if anything changed (``False`` skips the write). Uses strict ETag
    reads + ``If-Match`` writes so concurrent updates from other replicas (such
    as email leases or completions) are never overwritten by a stale full-doc
    upsert. Returns ``True`` on success or no-op, ``False`` on failure.
    """
    if not cosmos_store.is_configured():
        return True

    for attempt in range(max(1, max_attempts)):
        try:
            doc, etag = cosmos_store.get_document_with_etag(partition_key, state_doc_id, strict=True)
        except cosmos_store.CosmosUnavailableError:
            log.warning("Cosmos unavailable during atomic state update for %s/%s", partition_key, state_doc_id)
            return False

        state: dict = copy.deepcopy(doc) if doc else {"rules": {}}
        state_rules: dict = state.setdefault("rules", {})
        changed = mutator(state_rules)
        if not changed:
            return True

        try:
            return cosmos_store.replace_document(
                partition_key,
                state_doc_id,
                state,
                etag=etag,
                doc_type="alarm_state",
            )
        except cosmos_store.CosmosConflictError:
            if attempt + 1 >= max(1, max_attempts):
                log.warning(
                    "Exhausted ETag retries updating alarm state for %s/%s",
                    partition_key,
                    state_doc_id,
                )
                return False
            continue
    return False


def apply_state_deltas(
    partition_key: str,
    *,
    recovered_rids: list[str],
    expired_legacy_rids: list[str],
    non_email_fired_rids: list[str],
    now: datetime,
    state_doc_id: str = "state",
) -> bool:
    """Apply per-rule alarm state transitions atomically via Cosmos ETag CAS.

    Only touches the specific rule IDs that changed during this evaluation cycle,
    leaving concurrent email leases and cooldowns on other rules intact and never
    moving an existing ``last_alarm_at`` timestamp backwards.
    """
    if not (recovered_rids or expired_legacy_rids or non_email_fired_rids):
        return True

    def _mutate(state_rules: dict) -> bool:
        changed = False
        for rid in expired_legacy_rids:
            if clear_expired_legacy_pause(state_rules, rid, now):
                changed = True
        for rid in recovered_rids:
            if rid in state_rules:
                del state_rules[rid]
                changed = True
        for rid in non_email_fired_rids:
            rule_state = state_rules.setdefault(rid, {})
            existing_last = parse_log_analytics_datetime(rule_state.get("last_alarm_at"))
            if existing_last is None or now > existing_last:
                rule_state["last_alarm_at"] = now.isoformat()
                changed = True
        return changed

    return update_state_atomic(partition_key, _mutate, state_doc_id=state_doc_id)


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

    def _clear_legacy(state_rules: dict) -> bool:
        if "paused_until" not in state_rules.get(rule_id, {}):
            return False
        rule_state = state_rules.get(rule_id, {})
        rule_state.pop("paused_until", None)
        rule_state.pop("pause_reason", None)
        if rule_state:
            state_rules[rule_id] = rule_state
        elif rule_id in state_rules:
            del state_rules[rule_id]
        return True

    if cosmos_store.is_configured():
        cleared = False

        def _track_and_clear(state_rules: dict) -> bool:
            nonlocal cleared
            changed = _clear_legacy(state_rules)
            cleared = changed
            return changed

        update_state_atomic(partition_key, _track_and_clear, state_doc_id=state_doc_id)
        if cleared:
            log.info("%s rule %s unpaused", alarm_label, rule_id)
        return

    state = load_state(partition_key, state_doc_id)
    state_rules = state.get("rules", {})
    if not _clear_legacy(state_rules):
        return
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
