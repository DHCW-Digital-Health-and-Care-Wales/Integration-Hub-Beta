"""
Azure Service Bus queue metrics via azure-mgmt-servicebus.
"""

from __future__ import annotations

import copy
import logging
import re
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from threading import Lock
from typing import Any

from azure.mgmt.servicebus import ServiceBusManagementClient
from azure.monitor.query import LogsQueryStatus

from dashboard import config
from dashboard.services.azure_monitor import _get_logs_client
from dashboard.services.credentials import get_azure_credential

log = logging.getLogger(__name__)

_SUBSCRIPTION_FETCH_MAX_WORKERS = 8
_NAME_CACHE_TTL_SECONDS = 300.0
# Bound how long last-known-good queue/topic snapshots are served during an Azure
# outage before expiring to empty (preventing indefinitely stale readings).
_LAST_GOOD_MAX_AGE_SECONDS = 300.0

_sb_client_lock = Lock()
_sb_clients: dict[str, ServiceBusManagementClient] = {}

_sb_cache_lock = Lock()
_queue_names_cache: tuple[list[str], float] | None = None
_topic_names_cache: tuple[list[str], float] | None = None
_last_good_queues: tuple[list[dict], float, str] | None = None
_last_good_topics: tuple[list[dict], float, str] | None = None


def _get_client() -> Any:
    """Return a cached ServiceBusManagementClient per subscription ID."""
    sub_id = config.AZURE_SUBSCRIPTION_ID
    cached = _sb_clients.get(sub_id)
    if cached is not None:
        return cached
    with _sb_client_lock:
        cached = _sb_clients.get(sub_id)
        if cached is None:
            cached = ServiceBusManagementClient(
                get_azure_credential(),
                sub_id,
                connection_timeout=10,
                read_timeout=20,
            )
            _sb_clients[sub_id] = cached
        return cached


def invalidate_name_caches() -> None:
    """Clear TTL caches for queue and topic names (used by manual refresh and tests)."""
    global _queue_names_cache, _topic_names_cache  # noqa: PLW0603
    with _sb_cache_lock:
        _queue_names_cache = None
        _topic_names_cache = None


def _reset_client_for_tests() -> None:
    """Clear cached Service Bus management clients and fallback snapshots (used by unit tests)."""
    global _queue_names_cache, _topic_names_cache, _last_good_queues, _last_good_topics  # noqa: PLW0603
    with _sb_client_lock:
        _sb_clients.clear()
    with _sb_cache_lock:
        _queue_names_cache = None
        _topic_names_cache = None
        _last_good_queues = None
        _last_good_topics = None


def get_queues() -> list[dict]:
    """
    Return a list of queue dicts. Falls back to an empty list if required
    Service Bus resource configuration is missing.
    """
    if config.DEMO_MODE:
        from dashboard.services.demo_data import DEMO_QUEUES  # noqa: PLC0415

        return DEMO_QUEUES

    if not all([config.AZURE_SUBSCRIPTION_ID, config.AZURE_RESOURCE_GROUP, config.AZURE_SERVICE_BUS_NAMESPACE]):
        log.warning("Service Bus resource configuration missing — returning empty list")
        return []

    try:
        client = _get_client()
        queues = client.queues.list_by_namespace(
            config.AZURE_RESOURCE_GROUP,
            config.AZURE_SERVICE_BUS_NAMESPACE,
        )
        result = []
        for q in queues:
            result.append(
                {
                    "name": q.name,
                    "status": str(q.status) if q.status else "Unknown",
                    "active_message_count": (q.count_details.active_message_count if q.count_details else 0) or 0,
                    "dead_letter_message_count": (q.count_details.dead_letter_message_count if q.count_details else 0)
                    or 0,
                    "scheduled_message_count": (q.count_details.scheduled_message_count if q.count_details else 0) or 0,
                    "message_count": q.message_count or 0,
                    "size_in_bytes": q.size_in_bytes or 0,
                    "max_size_in_megabytes": q.max_size_in_megabytes or 0,
                }
            )
        global _last_good_queues  # noqa: PLW0603
        observed_at = datetime.now(timezone.utc).isoformat()
        with _sb_cache_lock:
            _last_good_queues = (copy.deepcopy(result), time.monotonic(), observed_at)
        return result
    except Exception as exc:
        log.error("Failed to fetch Service Bus queues: %s", exc)
        with _sb_cache_lock:
            if _last_good_queues is not None:
                cached_queues, cached_ts, observed_at = _last_good_queues
                age = time.monotonic() - cached_ts
                if age <= _LAST_GOOD_MAX_AGE_SECONDS:
                    log.warning(
                        "Serving stale Service Bus queue snapshot (%d queues, age=%.0fs)",
                        len(cached_queues),
                        age,
                    )
                    return [
                        {**q, "stale": True, "observed_at": observed_at}
                        for q in copy.deepcopy(cached_queues)
                    ]
                _last_good_queues = None
        return []


def get_queue_names() -> list[str]:
    """Return the list of queue names from the Service Bus namespace (TTL-cached).

    Empty results are never cached so a transient startup failure recovers on the
    next call instead of poisoning the cache for the lifetime of the container.
    """
    global _queue_names_cache  # noqa: PLW0603
    now = time.monotonic()
    with _sb_cache_lock:
        if _queue_names_cache is not None and (now - _queue_names_cache[1]) < _NAME_CACHE_TTL_SECONDS:
            return list(_queue_names_cache[0])

    names = [q["name"] for q in get_queues() if q.get("name")]
    if names:
        with _sb_cache_lock:
            _queue_names_cache = (list(names), time.monotonic())
    return names


def resolve_by_suffix(names: list[str], suffix: str) -> str | None:
    """Find a name ending with *suffix* (case-insensitive).

    The Terraform naming convention produces predictable suffixes such as
    ``-sbq-phw-hl7-transformer`` or ``-sbt-mpi-hl7-input``.  This is more
    reliable than keyword-contains matching because queue names like
    ``…-sbq-hl7-sender`` (PHW's generic sender queue) have no system prefix.
    """
    suffix_lower = suffix.lower()
    for name in names:
        if name.lower().endswith(suffix_lower):
            return name
    return None


# ---------------------------------------------------------------------------
# Topic & subscription helpers
# ---------------------------------------------------------------------------


def get_topics() -> list[dict]:
    """Return a list of topic dicts from the Service Bus namespace."""
    if config.DEMO_MODE:
        from dashboard.services.demo_data import DEMO_TOPICS  # noqa: PLC0415

        return DEMO_TOPICS

    if not all([config.AZURE_SUBSCRIPTION_ID, config.AZURE_RESOURCE_GROUP, config.AZURE_SERVICE_BUS_NAMESPACE]):
        return []

    try:
        client = _get_client()
        topics = client.topics.list_by_namespace(
            config.AZURE_RESOURCE_GROUP,
            config.AZURE_SERVICE_BUS_NAMESPACE,
        )
        result = [
            {
                "name": t.name,
                "status": str(t.status) if t.status else "Unknown",
                "active_message_count": (t.count_details.active_message_count if t.count_details else 0) or 0,
                "dead_letter_message_count": (t.count_details.dead_letter_message_count if t.count_details else 0) or 0,
                "scheduled_message_count": (t.count_details.scheduled_message_count if t.count_details else 0) or 0,
                "subscription_count": t.subscription_count or 0,
                "size_in_bytes": t.size_in_bytes or 0,
                "max_size_in_megabytes": t.max_size_in_megabytes or 0,
            }
            for t in topics
        ]
        global _last_good_topics  # noqa: PLW0603
        observed_at = datetime.now(timezone.utc).isoformat()
        with _sb_cache_lock:
            _last_good_topics = (copy.deepcopy(result), time.monotonic(), observed_at)
        return result
    except Exception as exc:
        log.error("Failed to fetch Service Bus topics: %s", exc)
        with _sb_cache_lock:
            if _last_good_topics is not None:
                cached_topics, cached_ts, observed_at = _last_good_topics
                age = time.monotonic() - cached_ts
                if age <= _LAST_GOOD_MAX_AGE_SECONDS:
                    log.warning(
                        "Serving stale Service Bus topic snapshot (%d topics, age=%.0fs)",
                        len(cached_topics),
                        age,
                    )
                    return [
                        {**t, "stale": True, "observed_at": observed_at}
                        for t in copy.deepcopy(cached_topics)
                    ]
                _last_good_topics = None
        return []


def get_topic_names() -> list[str]:
    """Return topic names from the namespace (TTL-cached; empty results are never cached)."""
    global _topic_names_cache  # noqa: PLW0603
    now = time.monotonic()
    with _sb_cache_lock:
        if _topic_names_cache is not None and (now - _topic_names_cache[1]) < _NAME_CACHE_TTL_SECONDS:
            return list(_topic_names_cache[0])

    names = [t["name"] for t in get_topics() if t.get("name")]
    if names:
        with _sb_cache_lock:
            _topic_names_cache = (list(names), time.monotonic())
    return names


def get_subscriptions(topic_name: str) -> list[dict]:
    """Return subscription dicts for a given topic."""
    if config.DEMO_MODE:
        from dashboard.services.demo_data import DEMO_SUBSCRIPTIONS  # noqa: PLC0415

        return DEMO_SUBSCRIPTIONS.get(topic_name, [])

    if not all([config.AZURE_SUBSCRIPTION_ID, config.AZURE_RESOURCE_GROUP, config.AZURE_SERVICE_BUS_NAMESPACE]):
        return []

    try:
        client = _get_client()
        subs = client.subscriptions.list_by_topic(
            config.AZURE_RESOURCE_GROUP,
            config.AZURE_SERVICE_BUS_NAMESPACE,
            topic_name,
        )
        return [
            {
                "name": s.name,
                "status": str(s.status) if s.status else "Unknown",
                "active_message_count": (s.count_details.active_message_count if s.count_details else 0) or 0,
                "dead_letter_message_count": (s.count_details.dead_letter_message_count if s.count_details else 0) or 0,
                "message_count": s.message_count or 0,
            }
            for s in subs
        ]
    except Exception as exc:
        log.error("Failed to fetch subscriptions for topic %s: %s", topic_name, exc)
        return []


def _entity_health(active: int, dlq: int) -> str:
    if active >= config.QUEUE_CRITICAL_THRESHOLD:
        return "critical"
    if active >= config.QUEUE_WARNING_THRESHOLD or dlq >= config.DLQ_WARNING_THRESHOLD:
        return "warning"
    return "healthy"


def _merge_consumer_apps(subscription: dict, consumer_apps: list[dict]) -> None:
    existing_ids = {app.get("microservice_id") for app in subscription.get("consumer_apps", [])}
    for app in consumer_apps:
        microservice_id = app.get("microservice_id")
        if microservice_id in existing_ids:
            continue
        subscription.setdefault("consumer_apps", []).append(app)
        existing_ids.add(microservice_id)


def get_namespace_snapshot() -> dict:
    """Return a unified namespace snapshot covering queues, topics, and subscriptions."""
    from dashboard.services.arm import get_subscription_consumers_by_topic  # noqa: PLC0415

    # Fetch queues, topics, and ARM subscription-consumer metadata concurrently.
    with ThreadPoolExecutor(max_workers=3) as pool:
        fut_queues = pool.submit(get_queues)
        fut_topics = pool.submit(get_topics)
        fut_consumers = pool.submit(get_subscription_consumers_by_topic)
        raw_queues = fut_queues.result()
        raw_topics = fut_topics.result()
        consumers_by_topic = fut_consumers.result()

    queues = []
    for queue in raw_queues:
        active = queue.get("active_message_count", 0)
        dlq = queue.get("dead_letter_message_count", 0)
        queues.append(
            {
                **queue,
                "entity_type": "queue",
                "entity_name": queue["name"],
                "health": "unknown" if queue.get("stale") else _entity_health(active, dlq),
            }
        )

    # Fetch subscriptions for every topic in parallel instead of serially.
    subs_by_topic: dict[str, list[dict]] = {}
    if raw_topics:
        topic_names = [topic["name"] for topic in raw_topics]
        max_workers = min(_SUBSCRIPTION_FETCH_MAX_WORKERS, len(topic_names))
        with ThreadPoolExecutor(max_workers=max_workers) as pool:
            subs_lists = list(pool.map(get_subscriptions, topic_names))
        subs_by_topic = dict(zip(topic_names, subs_lists))

    topics: list[dict] = []
    subscription_active_total = 0
    subscription_dlq_total = 0

    for topic in raw_topics:
        active = topic.get("active_message_count", 0)
        dlq = topic.get("dead_letter_message_count", 0)
        subscriptions_by_name: dict[str, dict] = {}

        for consumer in consumers_by_topic.get(topic["name"], []):
            sub_name = consumer.get("name")
            if not sub_name:
                continue
            subscription = subscriptions_by_name.setdefault(
                sub_name,
                {
                    "name": sub_name,
                    "topic": topic["name"],
                    "entity_type": "subscription",
                    "entity_name": consumer.get("entity_name") or f"{topic['name']}/{sub_name}",
                    "status": "Unknown",
                    "active_message_count": 0,
                    "dead_letter_message_count": 0,
                    "message_count": 0,
                    "consumer_apps": [],
                },
            )
            subscription.update(
                {
                    "name": sub_name,
                    "topic": topic["name"],
                    "entity_type": "subscription",
                    "entity_name": consumer.get("entity_name") or f"{topic['name']}/{sub_name}",
                }
            )
            _merge_consumer_apps(subscription, consumer.get("consumer_apps", []))

        for subscription in subs_by_topic.get(topic["name"], []):
            sub_name = subscription.get("name")
            if not sub_name:
                continue
            existing = subscriptions_by_name.setdefault(
                sub_name,
                {
                    "name": sub_name,
                    "topic": topic["name"],
                    "entity_type": "subscription",
                    "entity_name": f"{topic['name']}/{sub_name}",
                    "consumer_apps": [],
                },
            )
            existing.update(subscription)
            existing["entity_type"] = "subscription"
            existing["entity_name"] = f"{topic['name']}/{sub_name}"
            existing["topic"] = topic["name"]

        subscriptions: list[dict] = []
        for subscription in sorted(subscriptions_by_name.values(), key=lambda item: item["name"]):
            sub_active = subscription.get("active_message_count", 0)
            sub_dlq = subscription.get("dead_letter_message_count", 0)
            subscription["health"] = (
                "unknown" if subscription.get("status") == "Unknown" else _entity_health(sub_active, sub_dlq)
            )
            subscription_active_total += sub_active
            subscription_dlq_total += sub_dlq
            subscriptions.append(subscription)

        topics.append(
            {
                **topic,
                "entity_type": "topic",
                "entity_name": topic["name"],
                "health": "unknown" if topic.get("stale") else _entity_health(active, dlq),
                "subscriptions": subscriptions,
            }
        )

    is_stale = any(bool(q.get("stale")) for q in queues) or any(bool(t.get("stale")) for t in topics)

    return {
        "queues": queues,
        "topics": topics,
        "stale": is_stale,
        "kpis": {
            "queue_active_messages": sum(q.get("active_message_count", 0) for q in queues),
            "queue_dead_letter_messages": sum(q.get("dead_letter_message_count", 0) for q in queues),
            "topic_active_messages": sum(t.get("active_message_count", 0) for t in topics),
            "topic_dead_letter_messages": sum(t.get("dead_letter_message_count", 0) for t in topics),
            "subscription_active_messages": subscription_active_total,
            "subscription_dead_letter_messages": subscription_dlq_total,
            "queue_count": len(queues),
            "topic_count": len(topics),
            "subscription_count": sum(len(topic.get("subscriptions", [])) for topic in topics),
        },
    }


# ---------------------------------------------------------------------------
# Service Bus metrics (Incoming / Outgoing messages over time)
# ---------------------------------------------------------------------------


def _zero_fill(points: list[dict], timespan_hours: int, bin_minutes: int) -> list[dict]:
    """Fill in explicit zero-value data points for all expected time bins.

    Log Analytics only returns bins where activity occurred, so gaps between
    real data points are left empty. Without zero-filling, the chart draws
    diagonal interpolation lines across those gaps, giving a false impression
    of steady message flow. This function generates every UTC-epoch-aligned
    bin across the timespan and inserts value=0 for any bin with no data,
    producing sharp spikes rather than ramps.
    """
    if not points:
        return points

    bin_secs = bin_minutes * 60
    now = datetime.now(timezone.utc)
    start = now - timedelta(hours=timespan_hours)

    # Snap start to the nearest UTC-epoch-aligned bin boundary (floor)
    start_epoch = int(start.timestamp())
    aligned_start_epoch = (start_epoch // bin_secs) * bin_secs

    # Build lookup: UTC-epoch-aligned bin epoch → value
    real: dict[int, int] = {}
    for p in points:
        try:
            t = datetime.fromisoformat(p["time"].replace("Z", "+00:00"))
            # Snap this point to its UTC-aligned bin boundary
            t_epoch = int(t.timestamp())
            bin_epoch = (t_epoch // bin_secs) * bin_secs
            # Sum values that fall in the same bin (shouldn't happen but be safe)
            real[bin_epoch] = real.get(bin_epoch, 0) + (int(p["value"]) if p["value"] else 0)
        except (ValueError, KeyError):
            pass

    if not real:
        return points

    # Generate every bin from aligned_start to the current bin, inserting 0 for gaps
    filled: list[dict] = []
    epoch = aligned_start_epoch
    end_epoch = (int(now.timestamp()) // bin_secs) * bin_secs
    while epoch <= end_epoch:
        ts = datetime.fromtimestamp(epoch, tz=timezone.utc)
        filled.append({"time": ts.isoformat(), "value": real.get(epoch, 0)})
        epoch += bin_secs

    return filled


def get_message_metrics(
    timespan_hours: int = 1,
    queue_name: str | None = None,
    entity_type: str | None = None,
    entity_name: str | None = None,
) -> dict:
    """Query Log Analytics for Service Bus IncomingMessages / OutgoingMessages.

    Uses a KQL query against the ``AzureMetrics`` table rather than the
    Azure Monitor Metrics REST API, because the installed SDK only ships
    the ``LogsQueryClient``.

    If *entity_type* and *entity_name* are provided the results are scoped to
    that queue, topic, or subscription. ``queue_name`` is kept for backward
    compatibility and maps to ``entity_type='queue'``.

    Returns a dict with ``incoming`` and ``outgoing`` lists of
    ``{"time": ISO-string, "value": int}`` data points, plus a
    ``timespan`` label.
    """
    empty: dict = {"incoming": [], "outgoing": [], "timespan": f"{timespan_hours}h"}

    if config.DEMO_MODE:
        return empty

    workspace_id = config.AZURE_LOG_ANALYTICS_WORKSPACE_ID
    if not workspace_id:
        log.warning("Log Analytics workspace not configured — skipping message metrics")
        return empty

    # Choose bin size based on timespan
    if timespan_hours <= 1:
        bin_size = "1m"
    elif timespan_hours <= 12:
        bin_size = "5m"
    elif timespan_hours <= 48:
        bin_size = "15m"
    else:
        bin_size = "1h"

    entity_filter_kql = ""
    entity_type = entity_type or ("queue" if queue_name else None)
    entity_name = entity_name or queue_name
    if entity_type and entity_name:
        safe_entity_type = entity_type.lower()
        if safe_entity_type == "queue":
            safe_queue = re.sub(r"[^a-zA-Z0-9\-_]", "", entity_name)
            if not safe_queue:
                return empty
            entity_filter_kql = f"| where ResourceId contains '/queues/{safe_queue}'\n"
        elif safe_entity_type == "topic":
            safe_topic = re.sub(r"[^a-zA-Z0-9\-_]", "", entity_name)
            if not safe_topic:
                return empty
            entity_filter_kql = (
                f"| where ResourceId contains '/topics/{safe_topic}'\n"
                "| where ResourceId !contains '/subscriptions/'\n"
            )
        elif safe_entity_type == "subscription":
            if "/" not in entity_name:
                return empty
            topic_name, subscription_name = entity_name.split("/", maxsplit=1)
            safe_topic = re.sub(r"[^a-zA-Z0-9\-_]", "", topic_name)
            safe_subscription = re.sub(r"[^a-zA-Z0-9\-_]", "", subscription_name)
            if not safe_topic or not safe_subscription:
                return empty
            entity_filter_kql = (
                f"| where ResourceId contains '/topics/{safe_topic}/'\n"
                f"| where ResourceId contains '/subscriptions/{safe_subscription}'\n"
            )

    # Scope to this environment's Service Bus namespace so that results are not
    # polluted by other environments sharing the same Log Analytics workspace.
    # KQL =~ and contains are already case-insensitive; avoiding tolower() lets
    # Kusto push filters down to column indexes.
    ns_filter_kql = ""
    if config.AZURE_SERVICE_BUS_NAMESPACE:
        safe_ns = re.sub(r"[^a-zA-Z0-9\-_]", "", config.AZURE_SERVICE_BUS_NAMESPACE)
        ns_filter_kql = f"| where Resource =~ '{safe_ns}'\n"

    kql = (
        "AzureMetrics\n"
        "| where ResourceProvider == 'MICROSOFT.SERVICEBUS'\n"
        "| where MetricName in ('IncomingMessages', 'OutgoingMessages')\n"
        f"| where TimeGenerated > ago({timespan_hours}h)\n"
        f"{ns_filter_kql}"
        f"{entity_filter_kql}"
        f"| summarize Value=sum(Total) by bin(TimeGenerated, {bin_size}), MetricName\n"
        "| order by TimeGenerated asc\n"
    )

    try:
        client = _get_logs_client()

        response = client.query_workspace(
            workspace_id=workspace_id,
            query=kql,
            timespan=timedelta(hours=timespan_hours),
        )

        if response.status != LogsQueryStatus.SUCCESS:
            log.error("Log Analytics query failed: %s", response.partial_error)
            return empty

        series: dict[str, Any] = {"incoming": [], "outgoing": []}
        key_map = {"IncomingMessages": "incoming", "OutgoingMessages": "outgoing"}

        for table in response.tables:
            for row in table.rows:
                time_generated = row[0]  # datetime
                metric_name = row[1]  # str
                value = row[2]  # float/int

                key = key_map.get(metric_name)
                if not key:
                    continue

                if isinstance(time_generated, datetime):
                    time_str = time_generated.astimezone(timezone.utc).isoformat()
                else:
                    time_str = str(time_generated)

                series[key].append(
                    {
                        "time": time_str,
                        "value": int(value) if value is not None else 0,
                    }
                )

        series["timespan"] = f"{timespan_hours}h"
        log.info(
            "Fetched %d incoming, %d outgoing message metric points",
            len(series["incoming"]),
            len(series["outgoing"]),
        )

        # Zero-fill: insert explicit 0 values for all expected time bins so the
        # chart shows flat zero during inactive periods rather than interpolating
        # across gaps between real data points.
        bin_minutes = {"1m": 1, "5m": 5, "15m": 15, "1h": 60}[bin_size]
        series["incoming"] = _zero_fill(series["incoming"], timespan_hours, bin_minutes)
        series["outgoing"] = _zero_fill(series["outgoing"], timespan_hours, bin_minutes)

        return series

    except Exception as exc:
        log.error("Failed to fetch Service Bus message metrics: %s", exc)
        return empty
