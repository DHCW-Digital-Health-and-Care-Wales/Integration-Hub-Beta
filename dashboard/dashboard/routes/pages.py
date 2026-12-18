"""Page routes: full-page (HTML) views of the dashboard.

Extracted from ``dashboard.app`` as part of the route-module split. These are
plain view functions (no Flask ``Blueprint``) registered onto the app by
``register(app)`` with explicit endpoint names matching their original flat
names (e.g. ``endpoint="index"``), so existing ``url_for("index")``-style
calls in the Jinja templates continue to resolve without any template
changes.
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from urllib.parse import urlparse

from flask import Flask, Response, make_response, redirect, render_template, request, session, url_for

import dashboard.config as config
from dashboard.services import alarm_pauses, cache, contacts_store, flow_sources, network_test
from dashboard.services.alarm1 import get_alarm_status, load_alarm_config
from dashboard.services.alarm2 import get_alarm2_status, load_alarm2_config
from dashboard.services.alarm3 import get_alarm3_status, load_alarm3_config
from dashboard.services.arm import entity_to_microservice_ids
from dashboard.services.azure_monitor import get_exceptions, get_messages_today, get_throughput_filter_options
from dashboard.services.container_apps import get_container_apps_metrics
from dashboard.services.flows import build_flow_data, entity_to_flow_ids, get_flows
from dashboard.services.service_bus import get_namespace_snapshot
from dashboard.services.status_builder import (
    build_alarm_map,
    build_overview_summary,
    build_triage_summary,
    get_cached_status,
)
from dashboard.services.traces import get_trace


def set_language() -> Response:
    """Set the UI language preference in the session and redirect back to the referring page."""
    lang = request.form.get("lang", "en")
    if lang in ("en", "cy"):
        session["lang"] = lang

    # Never forward the raw Referer header to redirect(): it is client-supplied and
    # can be spoofed (and some browsers normalise "\" to "/" when resolving a
    # redirect, enabling a network-path-reference bypass e.g. "/\evil.com"). Instead
    # normalise backslashes and rebuild the target from only its path/query, which
    # discards any scheme/host entirely so the redirect can never leave this site.
    referrer = request.referrer
    if not referrer:
        return make_response(redirect(url_for("index")))

    parsed = urlparse(referrer.replace("\\", "/"))
    path = parsed.path or "/"
    # Reject scheme-relative redirects (e.g. "//evil.com" via "https://host/\evil.com")
    # and any path that does not start with a single "/".
    if not path.startswith("/") or path.startswith("//"):
        return make_response(redirect(url_for("index")))
    target = f"{path}?{parsed.query}" if parsed.query else path
    reparsed = urlparse(target)
    if reparsed.scheme or reparsed.netloc:
        return make_response(redirect(url_for("index")))
    return make_response(redirect(target))


def index() -> str:
    """Render the dashboard overview page with system status and alarm summaries."""
    batch_items = [
        ("alarms", get_alarm_status, config.API_CACHE_TTL),
        ("alarm2", get_alarm2_status, config.API_CACHE_TTL),
        ("alarm3", get_alarm3_status, config.API_CACHE_TTL),
        # Filter options change rarely (30-day KQL scan), so cache them for an hour.
        ("throughput_filters", get_throughput_filter_options, 3600),
    ]
    if cache.has_cached("status"):
        status = get_cached_status()
        alarm1_rows, alarm2_rows, alarm3_rows, throughput_filters_raw = cache.multi_cached_nowait(batch_items)
    else:
        with ThreadPoolExecutor(max_workers=2) as pool:
            fut_status = pool.submit(get_cached_status)
            fut_rest = pool.submit(cache.multi_cached_nowait, batch_items)
            status = fut_status.result()
            alarm1_rows, alarm2_rows, alarm3_rows, throughput_filters_raw = fut_rest.result()

    cfg1 = load_alarm_config()
    cfg2 = load_alarm2_config()
    cfg3 = load_alarm3_config()
    throughput_filters = (
        throughput_filters_raw
        if isinstance(throughput_filters_raw, dict)
        else {"health_boards": [], "services": []}
    )
    triage = build_triage_summary(
        status,
        alarm1_rows=alarm1_rows or [],
        alarm2_rows=alarm2_rows or [],
        alarm3_rows=alarm3_rows or [],
    )
    overview_summary = build_overview_summary(
        status,
        alarm1_rows=alarm1_rows or [],
        alarm2_rows=alarm2_rows or [],
        alarm3_rows=alarm3_rows or [],
    )
    return render_template(
        "index.html",
        status=status,
        triage=triage,
        overview_summary=overview_summary,
        refresh_interval=config.API_CACHE_TTL,
        data_is_stale=cache.is_cache_stale("status"),
        splash_enabled=config.SPLASH_SCREEN_ENABLED,
        alarm1_rows=alarm1_rows or [],
        alarm2_rows=alarm2_rows or [],
        alarm3_rows=alarm3_rows or [],
        no_alarm1_configured=not any(r.get("alarm_enabled", False) for r in cfg1.get("rules", {}).values()),
        no_alarm2_configured=not any(r.get("alarm_enabled", False) for r in cfg2.get("rules", {}).values()),
        no_alarm3_configured=not any(r.get("alarm_enabled", False) for r in cfg3.get("rules", {}).values()),
        pause_summary=alarm_pauses.current_summary(),
        queue_warn_threshold=config.QUEUE_WARNING_THRESHOLD,
        queue_crit_threshold=config.QUEUE_CRITICAL_THRESHOLD,
        throughput_filters=throughput_filters,
    )


def flows_page() -> str:
    """Render the Flows page with per-container metrics and alarm status overlay."""
    batch_items = [
        ("flows", get_container_apps_metrics, config.API_CACHE_TTL),
        ("flow_contacts", contacts_store.contacts_by_flow, config.API_CACHE_TTL),
        # Warm alarm status caches in the same parallel pass so build_alarm_map() hits hot cache.
        ("alarms", get_alarm_status, config.API_CACHE_TTL),
        ("alarm2", get_alarm2_status, config.API_CACHE_TTL),
        ("alarm3", get_alarm3_status, config.API_CACHE_TTL),
    ]
    if cache.has_cached("status"):
        status = get_cached_status()
        container_metrics, flow_contacts, _, _, _ = cache.multi_cached_nowait(batch_items)
    else:
        with ThreadPoolExecutor(max_workers=2) as pool:
            fut_status = pool.submit(get_cached_status)
            fut_rest = pool.submit(cache.multi_cached_nowait, batch_items)
            status = fut_status.result()
            container_metrics, flow_contacts, _, _, _ = fut_rest.result()

    return render_template(
        "flows.html",
        status=status,
        container_metrics=container_metrics if isinstance(container_metrics, dict) else {},
        flow_contacts=flow_contacts if isinstance(flow_contacts, dict) else {},
        alarm_map=build_alarm_map(),
        flow_pauses=alarm_pauses.current_flow_summary([f["id"] for f in status.get("flows", []) if f.get("id")]),
        refresh_interval=config.API_CACHE_TTL,
        data_is_stale=cache.is_cache_stale("status"),
        queue_warn_threshold=config.QUEUE_WARNING_THRESHOLD,
        queue_crit_threshold=config.QUEUE_CRITICAL_THRESHOLD,
    )


def exceptions_page() -> str:
    """Render the Exceptions page, filtered to the requested time window (default 24 h)."""
    hours_raw = request.args.get("hours", "24", type=str)
    allowed = {"1": 1, "6": 6, "12": 12, "24": 24, "48": 48, "72": 72}
    hours = allowed.get(hours_raw, 24)
    exceptions = cache.cached_nowait(
        f"exceptions_{hours}",
        lambda: get_exceptions(hours=hours),
        ttl=config.API_CACHE_TTL,
    )
    return render_template(
        "exceptions.html",
        exceptions=exceptions,
        hours=hours,
        config_ok=bool(config.AZURE_LOG_ANALYTICS_WORKSPACE_ID),
        data_is_stale=cache.is_cache_stale(f"exceptions_{hours}"),
    )


def service_bus_page() -> str:
    """Render the Service Bus page showing namespace inventory and topic drill-downs."""
    cached_sb = cache.cached_nowait(
        "servicebus",
        get_namespace_snapshot,
        ttl=config.API_CACHE_TTL,
    )
    queues = cached_sb["queues"]
    topics = cached_sb["topics"]
    flows = build_flow_data(queues, topics=topics)
    return render_template(
        "service_bus.html",
        namespace_snapshot=cached_sb,
        queues=queues,
        topics=topics,
        flows=flows,
        data_is_stale=cache.is_cache_stale("servicebus"),
    )


def messages_page() -> str:
    """Render the Messages page, optionally filtered to a Service Bus entity."""
    legacy_queue_filter = request.args.get("queue", "").strip()
    entity_type = request.args.get("entity_type", "").strip().lower() or ("queue" if legacy_queue_filter else "")
    entity_name = request.args.get("entity_name", "").strip() or legacy_queue_filter
    flow_label = None
    microservice_ids: list[str] | None = None

    if entity_type and entity_name:
        microservice_ids = entity_to_microservice_ids(entity_type, entity_name)
        if not microservice_ids:
            microservice_ids = ["__no_match__"]
        flow_ids = entity_to_flow_ids(entity_type, entity_name)
        if flow_ids:
            flows = get_flows()
            flow_label = ", ".join(flows.get(fid, {}).get("label", fid) for fid in flow_ids)

    # Vary the cache key by entity filter: the builder's result depends on
    # microservice_ids, so a fixed "messages" key would serve one filter's
    # cached data to a different filter.
    filter_cache_fragment = f"{entity_type}_{entity_name}" if entity_type and entity_name else "all"
    cache_key = f"messages_{filter_cache_fragment}"
    messages = cache.cached_nowait(
        cache_key,
        lambda: get_messages_today(microservice_ids=microservice_ids),
        ttl=config.API_CACHE_TTL,
    )
    return render_template(
        "messages.html",
        messages=messages,
        config_ok=bool(config.AZURE_LOG_ANALYTICS_WORKSPACE_ID),
        entity_type=entity_type,
        entity_name=entity_name,
        flow_label=flow_label,
        data_is_stale=cache.is_cache_stale(cache_key),
    )


def trace_page(operation_id: str) -> str | tuple[str, int]:
    """Render the distributed trace view for a given Application Insights operation ID."""
    trace_key = f"trace_{operation_id}"
    trace_data = cache.get_fresh(trace_key, ttl=300)
    if trace_data is None:
        trace_data = get_trace(operation_id)
        if trace_data.get("ok"):
            cache.set_cached(trace_key, trace_data)
    if not trace_data["ok"]:
        return render_template("trace.html", operation_id=operation_id, trace_data=trace_data), 404
    return render_template("trace.html", operation_id=operation_id, trace_data=trace_data)


def network_test_page() -> str:
    """Render the Network Test page for support staff to check connectivity to flow endpoints."""
    flows = get_flows()
    # Flow source servers are user-managed (see network_test_config_page) — deliberately
    # not sourced from ARM-discovered flow definitions.
    source_endpoints = flow_sources.list_sources_as_endpoint_options()
    destination_endpoints = network_test.build_endpoint_options(
        flows, host_key="destination_host", port_key="destination_port", name_key="destination"
    )
    return render_template(
        "network_test.html",
        source_endpoints=source_endpoints,
        destination_endpoints=destination_endpoints,
    )


def network_test_config_page() -> str:
    """Render the Flow Source Servers configuration screen (reached via the gear icon)."""
    return render_template("network_test_config.html", sources=flow_sources.list_sources())


def help_page() -> str:
    """Render the online Help & Runbook page (no Azure calls required)."""
    return render_template("help.html", refresh_interval=config.API_CACHE_TTL)


def register(app: Flask) -> None:
    """Register every page route onto ``app`` with its original flat endpoint name."""
    app.add_url_rule("/set-language", endpoint="set_language", view_func=set_language, methods=["POST"])
    app.add_url_rule("/", endpoint="index", view_func=index)
    app.add_url_rule("/flows", endpoint="flows_page", view_func=flows_page)
    app.add_url_rule("/exceptions", endpoint="exceptions_page", view_func=exceptions_page)
    app.add_url_rule("/service-bus", endpoint="service_bus_page", view_func=service_bus_page)
    app.add_url_rule("/messages", endpoint="messages_page", view_func=messages_page)
    app.add_url_rule("/trace/<operation_id>", endpoint="trace_page", view_func=trace_page)
    app.add_url_rule("/network-test", endpoint="network_test_page", view_func=network_test_page)
    app.add_url_rule(
        "/network-test/config", endpoint="network_test_config_page", view_func=network_test_config_page
    )
    app.add_url_rule("/help", endpoint="help_page", view_func=help_page)
