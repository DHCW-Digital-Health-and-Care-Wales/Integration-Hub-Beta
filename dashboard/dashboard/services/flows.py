"""
Flow definitions and health calculation for the Integration Hub.
Each flow represents an end-to-end HL7 message path.

Primary discovery: Container App environment variables via ``arm.discover_flows()``.
Fallback: static ``_FLOW_DEFS`` with suffix-based queue matching (used when the
Container Apps API is unavailable or not configured).
"""

from __future__ import annotations

import logging
import time
from concurrent.futures import ThreadPoolExecutor
from threading import Lock

from dashboard import config
from dashboard.services import service_bus
from dashboard.services.arm import (  # noqa: PLC0415 (deferred to avoid circular at load time)
    discover_flows,
    get_subscription_consumers_by_topic,
)
from dashboard.services.service_bus import (  # noqa: PLC0415
    get_queue_names,
    get_subscriptions,
    get_topic_names,
    resolve_by_suffix,
)

log = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Static fallback flow definitions
#
# Used only when Container App discovery is unavailable (e.g. local dev
# without Azure credentials).  Queue names are resolved by suffix matching
# against the Service Bus namespace using the Terraform naming convention:
#   queues:        lower("${prefix}-SBQ-{Part}")
#   topics:        lower("${prefix}-SBT-{Part}")
#   subscriptions: lower("${prefix}-SBS-{Part}")
# ---------------------------------------------------------------------------

_FLOW_DEFS: list[dict] = [
    {
        "id": "phw-to-mpi",
        "label": "PHW → MPI",
        "source": "PHW",
        "source_port": 2575,
        "pre_queue_suffix": "sbq-phw-hl7-transformer",
        "post_queue_suffix": "sbq-hl7-sender",
        "transformer": "PHW Transformer",
        "destination": "MPI",
        "colour": "#3b82f6",
        "icon": "bi-heart-pulse",
    },
    {
        "id": "paris-to-mpi",
        "label": "Paris → MPI",
        "source": "Paris",
        "source_port": 2577,
        "pre_queue_suffix": None,
        "post_queue_suffix": None,
        "transformer": None,
        "destination": "MPI",
        "colour": "#a855f7",
        "icon": "bi-activity",
    },
    {
        "id": "mosaiq-to-mpi",
        "label": "Mosaiq → MPI",
        "source": "Mosaiq",
        "source_port": 2583,
        "pre_queue_suffix": None,
        "post_queue_suffix": None,
        "transformer": None,
        "destination": "MPI",
        "colour": "#ec4899",
        "icon": "bi-radioactive",
    },
    {
        "id": "chemocare-to-mpi",
        "label": "ChemoCare → MPI",
        "source": "ChemoCare",
        "source_port": 2578,
        "pre_queue_suffix": "sbq-chemo-hl7-transformer",
        "post_queue_suffix": "sbq-chemo-hl7-sender",
        "transformer": "Chemo Transformer",
        "destination": "MPI",
        "colour": "#06b6d4",
        "icon": "bi-capsule",
    },
    {
        "id": "pims-to-mpi",
        "label": "PIMS → MPI",
        "source": "PIMS",
        "source_port": 2579,
        "pre_queue_suffix": "sbq-pims-hl7-transformer",
        "post_queue_suffix": "sbq-pims-hl7-sender",
        "transformer": "PIMS Transformer",
        "destination": "MPI",
        "colour": "#22c55e",
        "icon": "bi-clipboard2-pulse",
    },
    {
        "id": "wds-to-mpi",
        "label": "WDS → MPI",
        "source": "WDS",
        "source_port": 2582,
        "pre_queue_suffix": "sbq-wds-hl7-transformer",
        "post_queue_suffix": None,
        "transformer": None,
        "destination": "MPI",
        "colour": "#f97316",
        "icon": "bi-hospital",
    },
    {
        "id": "wds-to-cdr",
        "label": "WDS → CDR",
        "source": "WDS",
        "source_port": 2582,
        "topic_suffix": "sbt-wds-hl7-input",
        "pre_queue_suffix": None,
        "post_queue_suffix": None,
        "transformer": "Core Reference Transformer",
        "destination": "CDR",
        "colour": "#0ea5e9",
        "icon": "bi-database-check",
    },
    {
        "id": "mpi-outbound",
        "label": "MPI Outbound",
        "source": "MPI",
        "source_port": 2580,
        "topic_suffix": "sbt-mpi-hl7-input",
        "transformer": None,
        "destination": "Downstream Systems",
        "colour": "#f59e0b",
        "icon": "bi-broadcast",
    },
    {
        "id": "risp-to-mpi",
        "label": "RISP → MPI",
        "source": "RISP",
        "source_port": 2586,
        # RISP ingresses over HL7-over-REST (no MLLP port) and publishes to a topic, which the
        # shared core reference transformer consumes before egressing to the shared HL7 sender
        # queue — a hybrid topic->queue flow (see flow_health's hybrid handling).
        "topic_suffix": "sbt-risp-hl7-input",
        "pre_queue_suffix": None,
        "post_queue_suffix": "sbq-hl7-sender",
        "transformer": "Core Reference Transformer",
        "destination": "MPI",
        "colour": "#14b8a6",
        "icon": "bi-clipboard2-data",
    },
]


def _resolve_flows_from_suffix(queue_names: list[str], topic_names: list[str]) -> dict[str, dict]:
    """Fallback: build the FLOWS dict by resolving queue/topic names via suffix matching."""

    flows: dict[str, dict] = {}
    for defn in _FLOW_DEFS:
        # --- Topic-based flow (MPI Outbound, RISP → MPI) ---
        if "topic_suffix" in defn:
            topic_name = resolve_by_suffix(topic_names, defn["topic_suffix"]) if defn["topic_suffix"] else None
            subscriptions: list[dict] = []
            if topic_name:
                subscriptions = get_subscriptions(topic_name)
                log.info("Topic %s has %d subscriptions", topic_name, len(subscriptions))

            # Hybrid topic->queue flows (e.g. RISP: REST ingress -> topic -> transformer ->
            # shared egress queue) also resolve pre/post queue suffixes when present.
            pre_suffix = defn.get("pre_queue_suffix")
            post_suffix = defn.get("post_queue_suffix")
            pre_queue = resolve_by_suffix(queue_names, pre_suffix) if pre_suffix else None
            post_queue = resolve_by_suffix(queue_names, post_suffix) if post_suffix else None

            flows[defn["id"]] = {
                "label": defn["label"],
                "source": defn["source"],
                "source_port": defn["source_port"],
                "source_host": None,
                "destination_host": None,
                "destination_port": None,
                "pre_queue": pre_queue,
                "transformer": defn["transformer"],
                "post_queue": post_queue,
                "topic": topic_name,
                "post_topic": None,
                "subscriptions": subscriptions,
                "destination": defn["destination"],
                "colour": defn["colour"],
                "icon": defn["icon"],
            }
            continue

        # --- Queue-based flow (standard) ---
        pre_suffix = defn.get("pre_queue_suffix")
        post_suffix = defn.get("post_queue_suffix")

        pre_queue = resolve_by_suffix(queue_names, pre_suffix) if pre_suffix else None
        post_queue = resolve_by_suffix(queue_names, post_suffix) if post_suffix else None

        flows[defn["id"]] = {
            "label": defn["label"],
            "source": defn["source"],
            "source_port": defn["source_port"],
            "source_host": None,
            "destination_host": None,
            "destination_port": None,
            "pre_queue": pre_queue,
            "transformer": defn["transformer"],
            "post_queue": post_queue,
            "destination": defn["destination"],
            "colour": defn["colour"],
            "icon": defn["icon"],
        }
    return flows


def _group_subscriptions_by_topic(
    subscriptions: list[dict],
    default_topic: str | None,
    post_topic: str | None = None,
) -> list[tuple[str, list[dict]]]:
    """Group a flow's subscriptions by topic, keeping input topic before post_topic."""
    grouped: dict[str, list[dict]] = {}
    for sub in subscriptions:
        sub_topic = sub.get("topic") or default_topic
        if not sub_topic:
            continue
        grouped.setdefault(sub_topic, []).append(sub)

    ordered_topics: list[str] = []
    for preferred in (default_topic, post_topic):
        if preferred and preferred in grouped and preferred not in ordered_topics:
            ordered_topics.append(preferred)
    for topic_name in grouped:
        if topic_name not in ordered_topics:
            ordered_topics.append(topic_name)
    return [(topic_name, grouped[topic_name]) for topic_name in ordered_topics]


def _enrich_with_subscriptions(flows: dict[str, dict]) -> None:
    """Enrich each topic-based flow's own subscriptions with live Service Bus counts.

    ``get_subscriptions(topic)`` returns *every* subscription on the topic, and a
    topic may be shared by several flows, so the per-flow ownership filtering in
    :func:`_merge_subscription_records` is what keeps a subscription from
    appearing under a flow that does not own it.

    A Topic→Transformer→Topic→Sender flow has subscriptions on both ``topic``
    (input) and ``post_topic`` (output), so subscriptions are grouped by their
    own topic before merging.
    """

    consumers_by_topic = get_subscription_consumers_by_topic()

    # Collect all unique topics we need to query, then fetch them concurrently.
    flow_buckets: list[tuple[dict, str | None, list[tuple[str, list[dict]]]]] = []
    topics_to_fetch: list[str] = []
    seen_topics: set[str] = set()

    for flow in flows.values():
        topic = flow.get("topic")
        post_topic = flow.get("post_topic")
        if not topic and not post_topic:
            continue
        buckets = _group_subscriptions_by_topic(flow.get("subscriptions", []), topic, post_topic)
        flow_buckets.append((flow, topic, buckets))
        if not buckets:
            if topic and topic not in seen_topics:
                seen_topics.add(topic)
                topics_to_fetch.append(topic)
        else:
            for sub_topic, _ in buckets:
                if sub_topic not in seen_topics:
                    seen_topics.add(sub_topic)
                    topics_to_fetch.append(sub_topic)

    sb_subs_cache: dict[str, list[dict]] = {}
    if topics_to_fetch:
        max_workers = min(8, len(topics_to_fetch))
        with ThreadPoolExecutor(max_workers=max_workers) as pool:
            subs_lists = list(pool.map(get_subscriptions, topics_to_fetch))
        for topic_name, subs in zip(topics_to_fetch, subs_lists):
            sb_subs_cache[topic_name] = subs
            log.info("Topic %s has %d subscriptions", topic_name, len(subs))

    for flow, topic, buckets in flow_buckets:
        if not buckets:
            if topic:
                flow["subscriptions"] = []
            continue

        merged_subs: list[dict] = []
        for sub_topic, sub_bucket in buckets:
            merged_subs.extend(
                _merge_subscription_records(
                    sub_topic,
                    sub_bucket,
                    consumers_by_topic.get(sub_topic, []),
                    sb_subs_cache[sub_topic],
                )
            )
        flow["subscriptions"] = merged_subs


def _merge_subscription_records(
    topic_name: str,
    flow_subscriptions: list[dict],
    consumer_subscriptions: list[dict],
    service_bus_subscriptions: list[dict],
) -> list[dict]:
    """Merge discovery metadata with Service Bus subscription counts.

    A single topic can be shared by more than one flow — e.g. the WDS server
    publishes to ``sbt-wds-hl7-input``, which is consumed independently by the
    WDS→MPI sender (subscription-based ingress) and the WDS→WIS transformer.  Ownership is
    therefore taken from ``flow_subscriptions`` (the subscriptions Container App
    discovery attributed to *this* flow).  ``consumer_subscriptions`` and
    ``service_bus_subscriptions`` may list *every* subscription on the shared
    topic, so they are used only to enrich the owned subscriptions with consumer
    metadata and live counts — never to introduce a subscription that belongs to
    a different flow.
    """

    # Only subscriptions discovered for this flow are retained; this prevents a
    # subscription owned by one flow from leaking into every flow that shares
    # the topic.
    owned_names = {name for sub in flow_subscriptions if (name := sub.get("name"))}
    if not owned_names:
        return []

    merged: dict[str, dict] = {}

    def _seed(records: list[dict]) -> None:
        for record in records:
            name = record.get("name")
            if not name or name not in owned_names:
                continue
            current = merged.setdefault(
                name,
                {
                    "name": name,
                    "topic": topic_name,
                    "entity_name": f"{topic_name}/{name}",
                    "consumer_apps": [],
                },
            )
            for key, value in record.items():
                if key == "consumer_apps":
                    continue
                if value is not None:
                    current[key] = value
            existing_ids = {app.get("microservice_id") for app in current.get("consumer_apps", [])}
            for app in record.get("consumer_apps", []):
                microservice_id = app.get("microservice_id")
                if microservice_id in existing_ids:
                    continue
                current.setdefault("consumer_apps", []).append(app)
                existing_ids.add(microservice_id)

    _seed(flow_subscriptions)
    _seed(consumer_subscriptions)

    for sub in service_bus_subscriptions:
        name = sub.get("name")
        if not name or name not in owned_names:
            continue
        current = merged.setdefault(
            name,
            {
                "name": name,
                "topic": topic_name,
                "entity_name": f"{topic_name}/{name}",
                "consumer_apps": [],
            },
        )
        current.update(sub)
        current["topic"] = topic_name
        current["entity_name"] = f"{topic_name}/{name}"

    return [merged[name] for name in sorted(merged)]


# Module-level default — populated lazily on first access and refreshed after TTL
_FLOWS_TTL_SECONDS = 300.0
_FLOWS_DEGRADED_RETRY_SECONDS = 30.0
FLOWS: dict[str, dict] = {}
_flows_timestamp: float = float("-inf")
_flows_lock = Lock()


def _reset_flows_for_tests() -> None:
    """Clear cached flow definitions and TTL timestamp (used by unit tests)."""
    global FLOWS, _flows_timestamp  # noqa: PLW0603
    with _flows_lock:
        FLOWS = {}
        _flows_timestamp = float("-inf")


def get_flows() -> dict[str, dict]:
    """Return flow definitions, preferring Container App discovery.

    1. Try ``arm.discover_flows()`` — reads WORKFLOW_ID and queue/topic env
       vars from every deployed Container App.
    2. Fall back to static ``_FLOW_DEFS`` with suffix-based queue matching
       if the Container Apps API is not configured or unreachable.

    Results are cached in the module-level ``FLOWS`` dict for
    ``_FLOWS_TTL_SECONDS`` (or until ``refresh_flows()`` is called).
    """
    global FLOWS  # noqa: PLW0602
    now = time.monotonic()
    if FLOWS and (now - _flows_timestamp) < _FLOWS_TTL_SECONDS:
        return FLOWS
    with _flows_lock:
        if not FLOWS or (time.monotonic() - _flows_timestamp) >= _FLOWS_TTL_SECONDS:
            _refresh_flows_unlocked()
        return FLOWS


def _refresh_flows_unlocked() -> dict[str, dict]:
    """Re-discover flows and atomically replace ``FLOWS`` (caller holds ``_flows_lock``)."""
    global FLOWS, _flows_timestamp  # noqa: PLW0603

    # --- Demo mode: return synthetic flows without hitting Azure ---
    if config.DEMO_MODE:
        from dashboard.services.demo_data import DEMO_FLOWS  # noqa: PLC0415

        log.info("DEMO_MODE active — using %d synthetic flow(s)", len(DEMO_FLOWS))
        FLOWS = DEMO_FLOWS
        _flows_timestamp = time.monotonic()
        return FLOWS

    # --- Primary: Container App env var discovery ---
    discovered = discover_flows()
    if discovered:
        log.info("Using %d flow(s) from Container App discovery", len(discovered))
        _enrich_with_subscriptions(discovered)
        FLOWS = discovered
        _flows_timestamp = time.monotonic()
        return FLOWS

    # --- Fallback: static definitions + suffix matching ---
    log.info("Container App discovery unavailable — falling back to suffix matching")
    queue_names = get_queue_names()
    topic_names = get_topic_names()
    if queue_names or topic_names:
        log.info("Resolved %d queues and %d topics from Service Bus namespace", len(queue_names), len(topic_names))
        FLOWS = _resolve_flows_from_suffix(queue_names, topic_names)
        _flows_timestamp = time.monotonic()
    elif FLOWS:
        # Both ARM discovery and Service Bus name lookups returned empty; keep the
        # last-known-good flow map and retry again after a short degraded interval.
        log.warning("Transient discovery outage — retaining %d last-known-good flow(s)", len(FLOWS))
        _flows_timestamp = time.monotonic() - (_FLOWS_TTL_SECONDS - _FLOWS_DEGRADED_RETRY_SECONDS)
    else:
        log.warning("No queues or topics found — using flow definitions without queue mapping")
        FLOWS = _resolve_flows_from_suffix([], [])
        _flows_timestamp = time.monotonic() - (_FLOWS_TTL_SECONDS - _FLOWS_DEGRADED_RETRY_SECONDS)
    return FLOWS


def refresh_flows() -> dict[str, dict]:
    """Re-discover flows from Azure and update the cached FLOWS."""
    service_bus.invalidate_name_caches()
    with _flows_lock:
        return _refresh_flows_unlocked()


# ---------------------------------------------------------------------------
# Dynamic flow discovery
# ---------------------------------------------------------------------------


def get_active_flows(force_refresh: bool = False) -> dict[str, dict]:
    """
    Return flows that are currently deployed in Azure.

    When Container App discovery is active, all discovered flows are already
    filtered to deployed apps.  When using the static fallback, all statically
    defined flows are returned (no ARM tag filtering needed).

    Pass ``force_refresh=True`` to bypass caches (used by /api/refresh).
    """
    if force_refresh:
        refresh_flows()
    return get_flows()


# ---------------------------------------------------------------------------
# Health calculation helpers
# ---------------------------------------------------------------------------


def queue_health(active: int, dlq: int) -> str:
    """Return 'critical' | 'warning' | 'healthy' for a single queue."""
    if active >= config.QUEUE_CRITICAL_THRESHOLD:
        return "critical"
    if active >= config.QUEUE_WARNING_THRESHOLD or dlq >= config.DLQ_WARNING_THRESHOLD:
        return "warning"
    return "healthy"


def flow_health(
    flow_id: str,
    queues_by_name: dict[str, dict],
    flows: dict[str, dict] | None = None,
    topics_by_name: dict[str, dict] | None = None,
) -> str:
    """
    Return overall health for a flow given a mapping of queue-name → queue dict.
    Queue dicts must contain ``active_message_count`` and ``dead_letter_message_count``.

    For topic-based flows (MPI Outbound), health is derived from the
    subscription message counts stored directly in the flow definition, plus
    the backlog/dead-letter counts of the topic entity itself when a
    ``topics_by_name`` mapping is supplied.  A topic can be shared by several
    flows, so the topic entity's own backlog only counts towards the flow that
    *owns* the topic (the publisher, identified by ``source_port``); consumer
    flows on the same topic are judged solely on their subscription backlog.
    """
    if flows is None:
        flows = get_flows()
    flow = flows[flow_id]

    statuses: list[str] = []

    # Topic-based flow — check the topic entity's own backlog/DLQ, but only for
    # the flow that owns (publishes to) the topic to avoid counting a shared
    # topic's backlog against every consumer flow.
    topic_name = flow.get("topic")
    if topic_name and topics_by_name is not None and flow.get("source_port"):
        topic = topics_by_name.get(topic_name)
        if topic is None or topic.get("stale"):
            statuses.append("unknown")
        else:
            statuses.append(
                queue_health(
                    topic.get("active_message_count", 0),
                    topic.get("dead_letter_message_count", 0),
                )
            )

    # Topic→Transformer→Topic flow — check the transformer's output topic too.
    post_topic_name = flow.get("post_topic")
    if post_topic_name and topics_by_name is not None:
        post_topic = topics_by_name.get(post_topic_name)
        if post_topic is None or post_topic.get("stale"):
            statuses.append("unknown")
        else:
            statuses.append(
                queue_health(
                    post_topic.get("active_message_count", 0),
                    post_topic.get("dead_letter_message_count", 0),
                )
            )

    # Topic-based flow — check subscriptions
    subscriptions = flow.get("subscriptions", [])
    if subscriptions:
        for sub in subscriptions:
            if sub.get("status", "Unknown") == "Unknown" or sub.get("stale"):
                statuses.append("unknown")
                continue
            statuses.append(
                queue_health(
                    sub.get("active_message_count", 0),
                    sub.get("dead_letter_message_count", 0),
                )
            )

    # Queue-based or hybrid topic->queue flow — check pre/post queues too.
    relevant = [q for q in [flow.get("pre_queue"), flow.get("post_queue")] if q]
    for qname in relevant:
        q = queues_by_name.get(qname)
        if q is None or q.get("stale"):
            statuses.append("unknown")
            continue
        statuses.append(
            queue_health(
                q.get("active_message_count", 0),
                q.get("dead_letter_message_count", 0),
            )
        )
    if not statuses:
        return "unknown"
    if "critical" in statuses:
        return "critical"
    if "warning" in statuses:
        return "warning"
    if "unknown" in statuses:
        return "unknown"
    return "healthy"


def overall_health(flow_statuses: list[str]) -> str:
    """Roll up a list of per-flow health strings into one system-level status."""
    if not flow_statuses:
        return "unknown"
    if "critical" in flow_statuses:
        return "critical"
    if "warning" in flow_statuses:
        return "warning"
    if all(s == "healthy" for s in flow_statuses):
        return "healthy"
    return "unknown"


def build_flow_options(flows: dict[str, dict], alarm_rules: list[dict]) -> list[dict[str, str]]:
    """Return flow picker options for discovered flows plus any workflow referenced only by an alarm rule."""
    labels: dict[str, str] = {fid: flow.get("label") or fid for fid, flow in flows.items()}
    for rule in alarm_rules:
        wid = (rule.get("workflow_id") or "").strip()
        if wid and wid not in labels:
            labels[wid] = wid
    return sorted(({"id": k, "label": v} for k, v in labels.items()), key=lambda o: o["label"].lower())


def queue_to_workflow_id(queue_name: str) -> str | None:
    """Map a queue name back to the first workflow_id (flow ID) that uses it.

    Searches the active flow definitions for a flow whose ``pre_queue``
    or ``post_queue`` matches *queue_name* (case-insensitive).
    Returns ``None`` if no match is found.
    """
    return next(iter(entity_to_flow_ids("queue", queue_name)), None)


def entity_to_flow_ids(entity_type: str, entity_name: str) -> list[str]:
    """Map a queue, topic, or topic subscription to every flow that uses it.

    A topic published by a shared server (e.g. the WDS input topic) belongs to
    each flow that server feeds, so several flow IDs can match.
    """
    flows = get_flows()
    lower = entity_name.lower()
    entity_type_lower = entity_type.lower()
    topic_name, _, subscription_name = entity_name.partition("/")
    matches: list[str] = []
    for flow_id, flow in flows.items():
        pre = (flow.get("pre_queue") or "").lower()
        post = (flow.get("post_queue") or "").lower()
        topic = (flow.get("topic") or "").lower()
        post_topic = (flow.get("post_topic") or "").lower()

        matched = False
        if entity_type_lower == "queue":
            matched = bool(lower) and lower in (pre, post)
        elif entity_type_lower == "topic":
            matched = bool(lower) and lower in (topic, post_topic)
        elif entity_type_lower == "subscription" and subscription_name:
            matched = any(
                (sub.get("topic") or topic).lower() == topic_name.lower()
                and (sub.get("name") or "").lower() == subscription_name.lower()
                for sub in flow.get("subscriptions", [])
            )
        if matched:
            matches.append(flow_id)
    return matches


def build_flow_data(
    queues: list[dict],
    flows: dict[str, dict] | None = None,
    topics: list[dict] | None = None,
) -> list[dict]:
    """
    Given the raw list of queue dicts from service_bus.get_queues(),
    return a list of enriched flow dicts ready for the template / API.

    Pass an explicit ``flows`` dict (e.g. from ``get_active_flows()``) to
    restrict output to deployed flows.  Defaults to all flows if omitted.

    Pass the ``topics`` list (from ``get_namespace_snapshot()`` /
    ``get_topics()``) so topic-level backlog and dead-letter counts feed into
    each flow's health and per-flow totals.
    """
    if flows is None:
        flows = get_flows()
    queues_by_name: dict[str, dict] = {q["name"]: q for q in queues}
    topics_by_name: dict[str, dict] | None = None if topics is None else {t["name"]: t for t in topics}

    result = []
    for flow_id, flow in flows.items():
        pre_q = queues_by_name.get(flow.get("pre_queue", ""))
        post_q = queues_by_name.get(flow.get("post_queue", ""))
        subscriptions = flow.get("subscriptions", [])
        topic_name = flow.get("topic")
        post_topic_name = flow.get("post_topic")
        if topics_by_name is not None and (topic_name or post_topic_name) and subscriptions:
            buckets = _group_subscriptions_by_topic(subscriptions, topic_name, post_topic_name)
            merged_subs: list[dict] = []
            for sub_topic, sub_bucket in buckets:
                sb_topic = topics_by_name.get(sub_topic)
                if sb_topic is not None:
                    merged_subs.extend(
                        _merge_subscription_records(
                            sub_topic,
                            sub_bucket,
                            [],
                            sb_topic.get("subscriptions", []),
                        )
                    )
                else:
                    merged_subs.extend(sub_bucket)
            subscriptions = merged_subs
        flow_with_subscriptions = {**flow, "subscriptions": subscriptions}

        health = flow_health(flow_id, queues_by_name, {flow_id: flow_with_subscriptions}, topics_by_name)

        # Topic backlog/DLQ only counts for the flow that owns (publishes to)
        # the topic; a shared topic must not be counted against consumer flows.
        owns_topic = bool(topic_name and flow.get("source_port"))
        topic_summary = (
            _topic_summary(topic_name, (topics_by_name or {}).get(topic_name or ""))
            if owns_topic
            else _topic_summary(topic_name if flow.get("source_port") else None, None)
        )
        post_topic_summary = (
            _topic_summary(post_topic_name, (topics_by_name or {}).get(post_topic_name or ""))
            if post_topic_name
            else _topic_summary(None, None)
        )

        # Build subscription summaries for topic-based flows
        sub_summaries = []
        for sub in subscriptions:
            active = sub.get("active_message_count", 0)
            dlq = sub.get("dead_letter_message_count", 0)
            sub_topic_name = sub.get("topic") or topic_name
            parent_topic = (topics_by_name or {}).get(sub_topic_name or "")
            is_stale = bool(sub.get("stale") or (parent_topic and parent_topic.get("stale")))
            sub_entry = {
                "name": sub["name"],
                "topic": sub_topic_name,
                "entity_type": "subscription",
                "entity_name": (
                    sub.get("entity_name")
                    or f"{sub_topic_name}/{sub['name']}"
                    if sub_topic_name
                    else sub["name"]
                ),
                "active": active,
                "dlq": dlq,
                "status": sub.get("status", "Unknown"),
                "message_count": sub.get("message_count", 0),
                "consumer_apps": sub.get("consumer_apps", []),
                "health": (
                    "unknown"
                    if is_stale or sub.get("status", "Unknown") == "Unknown"
                    else queue_health(active, dlq)
                ),
            }
            if is_stale:
                sub_entry["stale"] = True
                observed_at = sub.get("observed_at") or (parent_topic or {}).get("observed_at")
                if observed_at:
                    sub_entry["observed_at"] = observed_at
            sub_summaries.append(sub_entry)

        result.append(
            {
                "id": flow_id,
                "label": flow["label"],
                "source": flow["source"],
                "source_port": flow.get("source_port"),
                "transformer": flow.get("transformer"),
                "destination": flow["destination"],
                "colour": flow["colour"],
                "icon": flow["icon"],
                "health": health,
                "pre_queue": _queue_summary(flow.get("pre_queue"), pre_q),
                "post_queue": _queue_summary(flow.get("post_queue"), post_q),
                "topic": topic_name,
                "topic_summary": topic_summary,
                "post_topic": post_topic_name,
                "post_topic_summary": post_topic_summary,
                "subscriptions": sub_summaries,
            }
        )
    return result


def _queue_summary(name: str | None, q: dict | None) -> dict:
    if not name:
        return {
            "name": None,
            "entity_type": "queue",
            "entity_name": None,
            "active": 0,
            "dlq": 0,
            "health": "healthy",
            "exists": False,
        }
    if q is None:
        return {
            "name": name,
            "entity_type": "queue",
            "entity_name": name,
            "active": 0,
            "dlq": 0,
            "health": "unknown",
            "exists": False,
        }
    active = q.get("active_message_count", 0)
    dlq = q.get("dead_letter_message_count", 0)
    is_stale = bool(q.get("stale"))
    summary: dict = {
        "name": name,
        "entity_type": "queue",
        "entity_name": name,
        "active": active,
        "dlq": dlq,
        "status": q.get("status", "Unknown"),
        "health": "unknown" if is_stale else queue_health(active, dlq),
        "exists": True,
    }
    if is_stale:
        summary["stale"] = True
        if q.get("observed_at"):
            summary["observed_at"] = q["observed_at"]
    return summary


def _topic_summary(name: str | None, topic: dict | None) -> dict:
    """Summarise a flow's topic entity (backlog/DLQ) for template + totals use."""
    if not name:
        return {
            "name": None,
            "entity_type": "topic",
            "entity_name": None,
            "active": 0,
            "dlq": 0,
            "health": "healthy",
            "exists": False,
        }
    if topic is None:
        return {
            "name": name,
            "entity_type": "topic",
            "entity_name": name,
            "active": 0,
            "dlq": 0,
            "health": "unknown",
            "exists": False,
        }
    active = topic.get("active_message_count", 0)
    dlq = topic.get("dead_letter_message_count", 0)
    is_stale = bool(topic.get("stale"))
    summary: dict = {
        "name": name,
        "entity_type": "topic",
        "entity_name": name,
        "active": active,
        "dlq": dlq,
        "health": "unknown" if is_stale else queue_health(active, dlq),
        "exists": True,
    }
    if is_stale:
        summary["stale"] = True
        if topic.get("observed_at"):
            summary["observed_at"] = topic["observed_at"]
    return summary
