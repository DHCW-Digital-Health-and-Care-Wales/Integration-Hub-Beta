"""Per-flow alarm configuration page (GET/POST) for Alarms 1-3.

Alarm rules are grouped by flow (``workflow_id``) rather than by alarm type: one
screen shows and edits every Alarm 1, 2 and 3 rule for the selected flow, and new
rules are added for that flow from the same screen. Plain view functions (no
Flask ``Blueprint`` — see ``dashboard.routes`` module docstring for why),
registered by ``register(app)``.

Form fields for each alarm type are namespaced with ``a1-``/``a2-``/``a3-``
because rule ids are generated independently per alarm type and can collide.
The retired per-alarm URLs (``/alarm-config`` etc.) redirect here and keep their
endpoint names so existing ``url_for(...)`` references still resolve.
"""

from __future__ import annotations

import re
from collections.abc import Callable

from flask import Flask, abort, redirect, render_template, request, url_for
from werkzeug.datastructures import ImmutableMultiDict, MultiDict
from werkzeug.wrappers import Response

import dashboard.config as config
from dashboard.services import cache
from dashboard.services.alarm1 import (
    generate_rule_id as generate_alarm1_rule_id,
)
from dashboard.services.alarm1 import (
    get_config_page_data,
    load_alarm_config,
    save_alarm_config,
)
from dashboard.services.alarm2 import (
    KNOWN_RULES as ALARM2_KNOWN_RULES,
)
from dashboard.services.alarm2 import (
    generate_rule_id,
    get_alarm2_config_page_data,
    load_alarm2_config,
    save_alarm2_config,
)
from dashboard.services.alarm3 import (
    KNOWN_RULES as ALARM3_KNOWN_RULES,
)
from dashboard.services.alarm3 import (
    generate_rule_id as generate_alarm3_rule_id,
)
from dashboard.services.alarm3 import (
    get_alarm3_config_page_data,
    load_alarm3_config,
    save_alarm3_config,
)
from dashboard.services.flows import build_flow_options, get_flows
from dashboard.services.form_utils import parse_int_form_field
from dashboard.services.status_builder import email_alerts_configured

ALARM_PREFIXES: dict[int, str] = {1: "a1-", 2: "a2-", 3: "a3-"}

# Custom workflow ids must survive the alarms' KQL sanitiser ([^a-zA-Z0-9_-] is stripped) unchanged.
_WORKFLOW_ID_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,119}")

ApplyFn = Callable[[ImmutableMultiDict, dict, str], str | None]


# ---------------------------------------------------------------------------
# Form application — one function per alarm type, operating on an un-prefixed form
# ---------------------------------------------------------------------------


def _scoped_form(form: MultiDict, prefix: str) -> ImmutableMultiDict:
    """Return the fields starting with ``prefix``, with the prefix stripped."""
    return ImmutableMultiDict([(k[len(prefix) :], v) for k, v in form.items(multi=True) if k.startswith(prefix)])


def _seed_known_rules(rules_cfg: dict, known_rules: list[dict], workflow_id: str) -> None:
    """Store this flow's built-in seed rules so they pass the ownership check and can be edited."""
    for rule in known_rules:
        if (rule.get("workflow_id") or "").strip() != workflow_id:
            continue
        entry = rules_cfg.setdefault(rule["id"], {})
        entry.setdefault("workflow_id", workflow_id)
        entry.setdefault("display_name", rule.get("display_name", rule["id"]))


def _owned_by_flow(rules_cfg: dict, rid: str, workflow_id: str) -> bool:
    # Enforced server-side so a crafted POST cannot edit or create rules for another flow.
    return (rules_cfg.get(rid, {}).get("workflow_id") or "").strip() == workflow_id


def _apply_deletions(form: ImmutableMultiDict, rules_cfg: dict, workflow_id: str) -> None:
    for key in form:
        if key.startswith("delete_"):
            rid = key[len("delete_") :]
            if _owned_by_flow(rules_cfg, rid, workflow_id):
                rules_cfg[rid]["deleted"] = True
                rules_cfg[rid]["alarm_enabled"] = False


def _submitted_rule_ids(form: ImmutableMultiDict, rules_cfg: dict, workflow_id: str) -> list[str]:
    ids = [key[len("alerting_gap_") :] for key in form if key.startswith("alerting_gap_")]
    return [
        rid for rid in ids if _owned_by_flow(rules_cfg, rid, workflow_id) and not rules_cfg[rid].get("deleted")
    ]


def _add_requested(form: ImmutableMultiDict) -> bool:
    # The hidden field only signals that the add panel was opened; its value is not trusted.
    return bool((form.get("new_workflow_id") or "").strip())


_MAX_DISPLAY_NAME_LEN = 120
_MAX_THRESHOLD_MINUTES = 43200  # 30 days (matches Log Analytics lookback window)
_MAX_ALERTING_GAP_MINUTES = 10080  # 7 days


def _clean_display_name(raw: str | None, fallback: str = "") -> str:
    cleaned = re.sub(r"[\r\n\t]+", " ", (raw or "")).strip()[:_MAX_DISPLAY_NAME_LEN]
    return cleaned or fallback


def _apply_common_fields(entry: dict, form: ImmutableMultiDict, rid: str) -> None:
    entry["alarm_enabled"] = f"enabled_{rid}" in form
    entry["email_alerts_enabled"] = f"email_{rid}" in form
    entry["email_ooh_enabled"] = f"email_ooh_{rid}" in form and entry["email_alerts_enabled"]
    entry["display_name"] = _clean_display_name(form.get(f"display_name_{rid}"))


def _apply_alarm1_form(form: ImmutableMultiDict, rules_cfg: dict, workflow_id: str) -> str | None:
    """Apply Alarm 1 (inactivity) deletions/updates/addition; return the new rule id, if any."""
    _apply_deletions(form, rules_cfg, workflow_id)
    for rid in _submitted_rule_ids(form, rules_cfg, workflow_id):
        entry = rules_cfg[rid]
        _apply_common_fields(entry, form, rid)
        entry["alerting_gap_minutes"] = parse_int_form_field(
            form, f"alerting_gap_{rid}", 60, maximum=_MAX_ALERTING_GAP_MINUTES
        )
        entry["day_threshold_minutes"] = parse_int_form_field(
            form, f"day_threshold_{rid}", 60, maximum=_MAX_THRESHOLD_MINUTES
        )
        entry["evening_threshold_minutes"] = parse_int_form_field(
            form, f"evening_threshold_{rid}", 120, maximum=_MAX_THRESHOLD_MINUTES
        )
        entry["weekend_threshold_minutes"] = parse_int_form_field(
            form, f"weekend_threshold_{rid}", 240, maximum=_MAX_THRESHOLD_MINUTES
        )

    if not _add_requested(form):
        return None
    new_rid = generate_alarm1_rule_id(workflow_id, set(rules_cfg))
    rules_cfg[new_rid] = {
        "display_name": _clean_display_name(form.get("new_display_name")),
        "alarm_enabled": "new_enabled" in form,
        "workflow_id": workflow_id,
        "day_threshold_minutes": parse_int_form_field(form, "new_day_threshold", 60, maximum=_MAX_THRESHOLD_MINUTES),
        "evening_threshold_minutes": parse_int_form_field(
            form, "new_evening_threshold", 120, maximum=_MAX_THRESHOLD_MINUTES
        ),
        "weekend_threshold_minutes": parse_int_form_field(
            form, "new_weekend_threshold", 240, maximum=_MAX_THRESHOLD_MINUTES
        ),
        "alerting_gap_minutes": parse_int_form_field(
            form, "new_alerting_gap", 60, maximum=_MAX_ALERTING_GAP_MINUTES
        ),
        "email_alerts_enabled": False,
        "email_ooh_enabled": False,
    }
    return new_rid


def _apply_alarm2_form(form: ImmutableMultiDict, rules_cfg: dict, workflow_id: str) -> str | None:
    """Apply Alarm 2 (outgoing inactivity) deletions/updates/addition; return the new rule id, if any."""
    _apply_deletions(form, rules_cfg, workflow_id)
    for rid in _submitted_rule_ids(form, rules_cfg, workflow_id):
        entry = rules_cfg[rid]
        _apply_common_fields(entry, form, rid)
        entry["day_threshold_minutes"] = parse_int_form_field(
            form, f"day_threshold_{rid}", 60, minimum=1, maximum=_MAX_THRESHOLD_MINUTES
        )
        entry["evening_threshold_minutes"] = parse_int_form_field(
            form, f"evening_threshold_{rid}", 120, minimum=1, maximum=_MAX_THRESHOLD_MINUTES
        )
        entry["weekend_threshold_minutes"] = parse_int_form_field(
            form, f"weekend_threshold_{rid}", 240, minimum=1, maximum=_MAX_THRESHOLD_MINUTES
        )
        entry["alerting_gap_minutes"] = parse_int_form_field(
            form, f"alerting_gap_{rid}", 60, minimum=1, maximum=_MAX_ALERTING_GAP_MINUTES
        )

    if not _add_requested(form):
        return None
    new_rid = generate_rule_id(workflow_id, set(rules_cfg))
    rules_cfg[new_rid] = {
        "display_name": _clean_display_name(form.get("new_display_name"), fallback=workflow_id),
        "alarm_enabled": "new_enabled" in form,
        "workflow_id": workflow_id,
        "day_threshold_minutes": parse_int_form_field(
            form, "new_day_threshold", 60, minimum=1, maximum=_MAX_THRESHOLD_MINUTES
        ),
        "evening_threshold_minutes": parse_int_form_field(
            form, "new_evening_threshold", 120, minimum=1, maximum=_MAX_THRESHOLD_MINUTES
        ),
        "weekend_threshold_minutes": parse_int_form_field(
            form, "new_weekend_threshold", 240, minimum=1, maximum=_MAX_THRESHOLD_MINUTES
        ),
        "alerting_gap_minutes": parse_int_form_field(
            form, "new_alerting_gap", 60, minimum=1, maximum=_MAX_ALERTING_GAP_MINUTES
        ),
        "email_alerts_enabled": False,
        "email_ooh_enabled": False,
    }
    return new_rid


def _apply_alarm3_form(form: ImmutableMultiDict, rules_cfg: dict, workflow_id: str) -> str | None:
    """Apply Alarm 3 (failures) deletions/updates/addition; return the new rule id, if any."""
    _apply_deletions(form, rules_cfg, workflow_id)
    for rid in _submitted_rule_ids(form, rules_cfg, workflow_id):
        entry = rules_cfg[rid]
        _apply_common_fields(entry, form, rid)
        entry["window_duration_minutes"] = parse_int_form_field(
            form, f"window_duration_{rid}", 15, minimum=1, maximum=_MAX_THRESHOLD_MINUTES
        )
        entry["threshold"] = parse_int_form_field(form, f"threshold_{rid}", 1, minimum=1, maximum=1_000_000)
        entry["alerting_gap_minutes"] = parse_int_form_field(
            form, f"alerting_gap_{rid}", 60, minimum=1, maximum=_MAX_ALERTING_GAP_MINUTES
        )

    if not _add_requested(form):
        return None
    new_rid = generate_alarm3_rule_id(workflow_id, set(rules_cfg))
    rules_cfg[new_rid] = {
        "display_name": _clean_display_name(form.get("new_display_name"), fallback=f"{workflow_id} Failures"),
        "alarm_enabled": "new_enabled" in form,
        "workflow_id": workflow_id,
        "window_duration_minutes": parse_int_form_field(
            form, "new_window_duration", 15, minimum=1, maximum=_MAX_THRESHOLD_MINUTES
        ),
        "threshold": parse_int_form_field(form, "new_threshold", 1, minimum=1, maximum=1_000_000),
        "alerting_gap_minutes": parse_int_form_field(
            form, "new_alerting_gap", 60, minimum=1, maximum=_MAX_ALERTING_GAP_MINUTES
        ),
        "email_alerts_enabled": False,
        "email_ooh_enabled": False,
    }
    return new_rid


class AlarmConfigPersistenceError(RuntimeError):
    """Raised when alarm config cannot be safely read from or persisted to Cosmos DB."""


def _alarm_handlers() -> dict[int, tuple[str, Callable[..., dict], Callable[[dict], bool | None], ApplyFn, list[dict]]]:
    # Built per call (not at import) so tests can patch the module-level load/save names.
    return {
        1: ("alarms", load_alarm_config, save_alarm_config, _apply_alarm1_form, []),
        2: ("alarm2", load_alarm2_config, save_alarm2_config, _apply_alarm2_form, ALARM2_KNOWN_RULES),
        3: ("alarm3", load_alarm3_config, save_alarm3_config, _apply_alarm3_form, ALARM3_KNOWN_RULES),
    }


def _load_config_strict(load: Callable[..., dict]) -> dict:
    """Load config with ``strict=True`` (falling back to 0-arg call for test lambdas)."""
    try:
        return load(strict=True)
    except TypeError:
        return load()


def save_flow_alarm_form(form: MultiDict, workflow_id: str) -> dict[int, str | None]:
    """Apply each alarm type's namespaced fields to ``workflow_id``'s rules; only alarm types in the form are saved.

    Returns ``{alarm_no: new_rule_id_or_None}`` for every alarm type that was saved.
    Raises :class:`AlarmConfigPersistenceError` if Cosmos cannot be read or written so
    a transient read outage never overwrites other flows' rules with an empty config.
    When Cosmos DB is active and handlers are unmocked, uses ETag optimistic concurrency
    so concurrent edits to different flows merge cleanly instead of clobbering each other.
    """
    from dashboard.services import alarm1, alarm2, alarm3, alarm_base, cosmos_store  # noqa: PLC0415

    partition_keys = {1: alarm1.COSMOS_PK, 2: alarm2.COSMOS_PK, 3: alarm3.COSMOS_PK}
    real_loaders = {
        1: alarm1.load_alarm_config,
        2: alarm2.load_alarm2_config,
        3: alarm3.load_alarm3_config,
    }
    real_savers = {
        1: alarm1.save_alarm_config,
        2: alarm2.save_alarm2_config,
        3: alarm3.save_alarm3_config,
    }

    new_ids: dict[int, str | None] = {}
    for alarm_no, (cache_key, load, save, apply, known_rules) in _alarm_handlers().items():
        scoped = _scoped_form(form, ALARM_PREFIXES[alarm_no])
        if not scoped:
            continue

        use_atomic_etag = (
            cosmos_store.is_configured()
            and load is real_loaders[alarm_no]
            and save is real_savers[alarm_no]
        )

        if use_atomic_etag:
            def _mutate(
                cfg: dict,
                *,
                _scoped: ImmutableMultiDict = scoped,
                _apply: Callable[[ImmutableMultiDict, dict, str], str | None] = apply,
                _known: list[dict] = known_rules,
            ) -> str | None:
                rules_cfg = cfg.setdefault("rules", {})
                _seed_known_rules(rules_cfg, _known, workflow_id)
                return _apply(_scoped, rules_cfg, workflow_id)

            try:
                created_id, saved_ok = alarm_base.update_config_atomic(partition_keys[alarm_no], _mutate)
            except cosmos_store.CosmosUnavailableError as exc:
                raise AlarmConfigPersistenceError(
                    "Could not load existing alarm configuration from storage — save aborted to prevent data loss."
                ) from exc
            except cosmos_store.CosmosConflictError as exc:
                raise AlarmConfigPersistenceError(
                    "Alarm configuration was modified concurrently — please retry."
                ) from exc
            if not saved_ok:
                raise AlarmConfigPersistenceError("Could not persist alarm configuration to storage. Please retry.")
            new_ids[alarm_no] = created_id
        else:
            try:
                cfg = _load_config_strict(load)
            except cosmos_store.CosmosUnavailableError as exc:
                raise AlarmConfigPersistenceError(
                    "Could not load existing alarm configuration from storage — save aborted to prevent data loss."
                ) from exc
            rules_cfg = cfg.setdefault("rules", {})
            _seed_known_rules(rules_cfg, known_rules, workflow_id)
            new_ids[alarm_no] = apply(scoped, rules_cfg, workflow_id)
            if save(cfg) is False:
                raise AlarmConfigPersistenceError("Could not persist alarm configuration to storage. Please retry.")

        with cache.cache_lock:
            cache.cache_data[cache_key]["ts"] = 0.0
            cache.cache_data[cache_key]["data"] = None
    return new_ids


# ---------------------------------------------------------------------------
# Page
# ---------------------------------------------------------------------------


def _resolve_flow(requested: str, flow_options: list[dict[str, str]]) -> tuple[dict | None, bool]:
    """Return ``(selected_flow, invalid)`` for a requested workflow id.

    Known flows resolve to their option; an unknown but well-formed id is accepted as a
    new flow (``is_new``) so alarms can be added for flows not yet discovered.
    """
    if not requested:
        return None, False
    match = next((o for o in flow_options if o["id"] == requested), None)
    if match:
        return {**match, "is_new": False}, False
    if not _WORKFLOW_ID_RE.fullmatch(requested):
        return None, True
    return {"id": requested, "label": requested, "is_new": True}, False


def _rules_for_flow(rules: list[dict], workflow_id: str) -> list[dict]:
    return [r for r in rules if (r.get("workflow_id") or "").strip() == workflow_id]


def alarm_flow_config_page() -> str | tuple[str, int]:
    """Render and process the per-flow alarm configuration screen (Alarms 1, 2 and 3).

    GET  – ``?flow=<workflow_id>`` shows that flow's rules for all three alarm types.
    POST – applies deletions/updates/additions for the selected flow, then re-renders.
    """
    requested = request.args.get("flow", "").strip()
    alarm1_rules = get_config_page_data()
    alarm2_rules = get_alarm2_config_page_data()
    alarm3_rules = get_alarm3_config_page_data()
    flows = get_flows()
    flow_options = build_flow_options(flows, alarm1_rules + alarm2_rules + alarm3_rules)
    selected_flow, flow_invalid = _resolve_flow(requested, flow_options)

    saved = False
    save_error: str | None = None
    new_rule_anchor: str | None = None
    status_code = 200
    if request.method == "POST":
        if selected_flow is None:
            return abort(400)
        try:
            new_ids = save_flow_alarm_form(request.form, selected_flow["id"])
            saved = True
            new_rule_anchor = next(
                (f"{ALARM_PREFIXES[n]}rule-{rid}" for n, rid in sorted(new_ids.items()) if rid), None
            )
            alarm1_rules = get_config_page_data()
            alarm2_rules = get_alarm2_config_page_data()
            alarm3_rules = get_alarm3_config_page_data()
            flow_options = build_flow_options(flows, alarm1_rules + alarm2_rules + alarm3_rules)
            # Re-resolve so a newly added custom flow is no longer flagged as new.
            selected_flow, _ = _resolve_flow(selected_flow["id"], flow_options)
        except AlarmConfigPersistenceError as exc:
            save_error = str(exc)
            status_code = 503

    flow_id = selected_flow["id"] if selected_flow else ""
    rendered = render_template(
        "alarm_flow_config.html",
        flow_options=flow_options,
        selected_flow=selected_flow,
        flow_invalid=flow_invalid,
        alarm1_rules=_rules_for_flow(alarm1_rules, flow_id) if flow_id else [],
        alarm2_rules=_rules_for_flow(alarm2_rules, flow_id) if flow_id else [],
        alarm3_rules=_rules_for_flow(alarm3_rules, flow_id) if flow_id else [],
        saved=saved,
        save_error=save_error,
        new_rule_anchor=new_rule_anchor,
        config_ok=bool(config.AZURE_LOG_ANALYTICS_WORKSPACE_ID),
        smtp_configured=email_alerts_configured(),
    )
    return (rendered, status_code) if status_code != 200 else rendered


def legacy_alarm_config_redirect() -> Response:
    """Redirect the retired per-alarm config URLs to the per-flow screen, preserving ``?flow=``."""
    flow = request.args.get("flow", "").strip()
    return redirect(url_for("alarm_flow_config_page", flow=flow or None))


def register(app: Flask) -> None:
    """Register the per-flow alarm config route and the legacy per-alarm redirects onto ``app``."""
    app.add_url_rule(
        "/alarms/config",
        endpoint="alarm_flow_config_page",
        view_func=alarm_flow_config_page,
        methods=["GET", "POST"],
    )
    for url, endpoint in (
        ("/alarm-config", "alarm_config_page"),
        ("/alarm2-config", "alarm2_config_page"),
        ("/alarm3-config", "alarm3_config_page"),
    ):
        app.add_url_rule(url, endpoint=endpoint, view_func=legacy_alarm_config_redirect)
