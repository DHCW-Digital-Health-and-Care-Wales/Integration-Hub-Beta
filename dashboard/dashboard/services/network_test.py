"""Network connectivity testing — TCP connect, DNS resolution, and latency checks.

Used by the "Network Test" dashboard page (see ``network_testing.md``) so support
staff can check connectivity from the dashboard's container (which runs inside the
same Container Apps environment/VNet as the flow servers) to flow source servers,
flow destinations (e.g. MPI), or an arbitrary host:port.

Deliberately implemented with plain ``socket`` calls only — no ``subprocess``/shell
commands and no raw sockets — so it needs no elevated container privileges. This
means real hop-by-hop traceroute is out of scope (see ``network_testing.md``).
"""

from __future__ import annotations

import concurrent.futures
import ipaddress
import logging
import re
import socket
import threading
import time
import zlib
from typing import Any

from dashboard.services import cosmos_store

log = logging.getLogger(__name__)

DEFAULT_TIMEOUT_SECONDS = 3.0
DEFAULT_ATTEMPTS = 4
DEFAULT_DNS_TIMEOUT_SECONDS = 3.0

# DNS lookups run on this executor so a slow/unresponsive resolver can be bounded by
# ``future.result(timeout=...)`` instead of hanging the request for the OS resolver's
# own (much longer, and not configurable from here) retry/timeout cycle. Sized at 2x
# ``_TEST_CONCURRENCY_SEMAPHORE`` so a burst of timed-out OS lookups cannot starve
# subsequent probes immediately.
_DNS_EXECUTOR = concurrent.futures.ThreadPoolExecutor(max_workers=8, thread_name_prefix="network-test-dns")

# Limit concurrent connectivity tests so slow/unresponsive endpoints cannot tie up
# all Gunicorn worker threads and starve /healthz or other dashboard routes.
_TEST_CONCURRENCY_SEMAPHORE = threading.BoundedSemaphore(4)

# Fixed stripe table of locks guarding read-modify-write history appends per endpoint
# so concurrent probes against the same host:port cannot drop each other's samples.
_HISTORY_LOCKS: tuple[threading.Lock, ...] = tuple(threading.Lock() for _ in range(32))

# Azure WireServer metadata/host endpoint — must never be probed from user input.
_BLOCKED_IPS = frozenset({ipaddress.ip_address("168.63.129.16")})
_BLOCKED_HOSTNAMES = frozenset({"localhost", "localhost.localdomain"})

# Cosmos partition + history sizing for latency graphing. This reuses the generic
# document store already used for alarm config/state (see cosmos_store.py) rather
# than introducing a new container.
_HISTORY_PK = "network-test"
_MAX_HISTORY_SAMPLES = 200

_HOSTNAME_RE = re.compile(r"^(?=.{1,253}$)(?!-)[A-Za-z0-9-]{1,63}(?<!-)(\.(?!-)[A-Za-z0-9-]{1,63}(?<!-))*$")


class InvalidTargetError(ValueError):
    """Raised when a supplied host or port fails validation."""


def _is_blocked_ip(ip_obj: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    """Return True for loopback, link-local (Azure IMDS), multicast, unspecified, or WireServer IPs."""
    if isinstance(ip_obj, ipaddress.IPv6Address) and ip_obj.ipv4_mapped is not None:
        ip_obj = ip_obj.ipv4_mapped
    return (
        ip_obj.is_loopback
        or ip_obj.is_link_local
        or ip_obj.is_multicast
        or ip_obj.is_unspecified
        or ip_obj in _BLOCKED_IPS
    )


def validate_host(host: str) -> str:
    """Validate a hostname or IP address, raising InvalidTargetError if malformed or blocked.

    Blocks loopback, link-local (Azure IMDS 169.254.169.254), Azure WireServer
    (168.63.129.16), multicast, and unspecified addresses while permitting normal
    VNet RFC1918 targets and hostnames.
    """
    if not isinstance(host, str):
        raise InvalidTargetError("Host must be a string")
    host = host.strip()
    if not host:
        raise InvalidTargetError("Host must not be empty")
    if len(host) > 253:
        raise InvalidTargetError("Host is too long")

    try:
        ip_obj = ipaddress.ip_address(host)
    except ValueError:
        if not _HOSTNAME_RE.match(host):
            raise InvalidTargetError("Invalid hostname or IP address") from None
        if host.lower() in _BLOCKED_HOSTNAMES:
            raise InvalidTargetError("Target host is not permitted") from None
    else:
        if _is_blocked_ip(ip_obj):
            raise InvalidTargetError("Target IP address is not permitted")

    return host


def validate_port(port: Any) -> int:
    """Validate a port number, raising InvalidTargetError if out of range."""
    if isinstance(port, bool):
        raise InvalidTargetError("Port must be a number")
    try:
        port_int = int(port)
    except (TypeError, ValueError) as exc:
        raise InvalidTargetError("Invalid port number") from exc

    if not 1 <= port_int <= 65535:
        raise InvalidTargetError("Port is out of range (1-65535)")

    return port_int


def resolve_host(host: str, timeout: float = DEFAULT_DNS_TIMEOUT_SECONDS) -> dict[str, Any]:
    """Resolve a hostname to its IP address(es), timing the lookup.

    The lookup runs on a background thread so a non-responsive DNS server can't hang
    the request beyond ``timeout`` seconds — the OS resolver's own retry/timeout cycle
    can otherwise take tens of seconds.
    """
    started = time.monotonic()
    future = _DNS_EXECUTOR.submit(socket.getaddrinfo, host, None)
    try:
        infos = future.result(timeout=timeout)
        addresses = sorted({info[4][0] for info in infos})
        return {
            "resolved": True,
            "addresses": addresses,
            "resolve_time_ms": round((time.monotonic() - started) * 1000, 2),
        }
    except socket.gaierror as exc:
        return {
            "resolved": False,
            "addresses": [],
            "resolve_time_ms": round((time.monotonic() - started) * 1000, 2),
            "error": str(exc),
        }
    except concurrent.futures.TimeoutError:
        return {
            "resolved": False,
            "addresses": [],
            "resolve_time_ms": round((time.monotonic() - started) * 1000, 2),
            "error": f"DNS resolution timed out after {timeout:g}s",
        }


def _tcp_connect_once(host: str, port: int, timeout: float) -> dict[str, Any]:
    """Attempt a single TCP connect, returning success/failure and latency."""
    started = time.monotonic()
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return {"success": True, "latency_ms": round((time.monotonic() - started) * 1000, 2), "error": None}
    except TimeoutError:
        return {"success": False, "latency_ms": None, "error": "Connection timed out"}
    except ConnectionRefusedError:
        return {"success": False, "latency_ms": None, "error": "Connection refused"}
    except OSError as exc:
        log.debug("TCP connect failed for %s:%d: %s", host, port, exc)
        return {"success": False, "latency_ms": None, "error": "Connection failed"}


def run_latency_test(
    host: str,
    port: Any,
    attempts: int = DEFAULT_ATTEMPTS,
    timeout: float = DEFAULT_TIMEOUT_SECONDS,
    dns_timeout: float = DEFAULT_DNS_TIMEOUT_SECONDS,
) -> dict[str, Any]:
    """Run repeated TCP connect attempts against host:port and summarise latency/loss.

    Raises InvalidTargetError if host/port fail validation or resolve to a blocked
    address (loopback, link-local / IMDS, WireServer) — callers should catch this
    and return a 400 rather than letting a malformed/blocked target reach socket calls.
    """
    validated_host = validate_host(host)
    validated_port = validate_port(port)

    # Reject immediately instead of waiting so excess probes never tie up Gunicorn threads.
    if not _TEST_CONCURRENCY_SEMAPHORE.acquire(blocking=False):
        raise InvalidTargetError("Too many concurrent network tests in progress — please retry shortly")

    try:
        dns = resolve_host(validated_host, timeout=dns_timeout)

        if dns["resolved"] and dns["addresses"]:
            # Re-validate resolved IP addresses to prevent DNS-rebinding SSRF to IMDS/loopback.
            for addr in dns["addresses"]:
                try:
                    ip_obj = ipaddress.ip_address(addr)
                except ValueError:
                    continue
                if _is_blocked_ip(ip_obj):
                    raise InvalidTargetError("Target resolved to a non-permitted IP address")
            # Connect using the already-resolved address so create_connection doesn't
            # repeat (and potentially hang on) DNS resolution for every attempt.
            connect_host = dns["addresses"][0]
            attempt_results = [
                _tcp_connect_once(connect_host, validated_port, timeout) for _ in range(max(1, attempts))
            ]
        elif dns["resolved"]:
            # getaddrinfo succeeded but returned no addresses at all — extremely unusual,
            # fall back to letting create_connection resolve the hostname itself.
            attempt_results = [
                _tcp_connect_once(validated_host, validated_port, timeout) for _ in range(max(1, attempts))
            ]
        else:
            # DNS resolution failed or timed out — every connect attempt would just repeat
            # the same (possibly slow) failure, so report it directly instead of retrying.
            dns_error = dns.get("error", "DNS resolution failed")
            attempt_results = [
                {"success": False, "latency_ms": None, "error": dns_error} for _ in range(max(1, attempts))
            ]
    finally:
        _TEST_CONCURRENCY_SEMAPHORE.release()

    latencies = [a["latency_ms"] for a in attempt_results if a["success"]]
    failures = [a for a in attempt_results if not a["success"]]

    return {
        "host": validated_host,
        "port": validated_port,
        "dns": dns,
        "attempts": attempt_results,
        "success_count": len(latencies),
        "failure_count": len(failures),
        "loss_percent": round((len(failures) / len(attempt_results)) * 100, 1) if attempt_results else 0.0,
        "min_latency_ms": round(min(latencies), 2) if latencies else None,
        "avg_latency_ms": round(sum(latencies) / len(latencies), 2) if latencies else None,
        "max_latency_ms": round(max(latencies), 2) if latencies else None,
        "success": bool(latencies),
        "timestamp": time.time(),
    }


def _history_doc_id(host: str, port: int) -> str:
    return f"history:{host}:{port}"


def _history_lock_for(doc_id: str) -> threading.Lock:
    return _HISTORY_LOCKS[zlib.crc32(doc_id.encode("utf-8")) % len(_HISTORY_LOCKS)]


def save_history_sample(host: str, port: int, result: dict[str, Any]) -> bool:
    """Append a test result to the endpoint's rolling history (for the latency graph).

    A no-op when Cosmos isn't configured — matches the alarm services' graceful
    degradation behaviour rather than failing the request. Returns ``True`` when the
    sample was persisted (or Cosmos isn't configured, so no persistence is expected —
    see ``cosmos_store.upsert_document``) and ``False`` when Cosmos is configured but
    unreachable, so the caller can tell the user the test itself is fine but its
    history wasn't saved.
    """
    doc_id = _history_doc_id(host, port)
    sample = {
        "timestamp": result["timestamp"],
        "success": result["success"],
        "avg_latency_ms": result["avg_latency_ms"],
        "min_latency_ms": result["min_latency_ms"],
        "max_latency_ms": result["max_latency_ms"],
        "loss_percent": result["loss_percent"],
    }
    with _history_lock_for(doc_id):
        existing = cosmos_store.get_document(_HISTORY_PK, doc_id) or {"samples": []}
        samples = list(existing.get("samples", []))
        samples.append(sample)
        samples = samples[-_MAX_HISTORY_SAMPLES:]
        return cosmos_store.upsert_document(
            _HISTORY_PK, doc_id, {"host": host, "port": port, "samples": samples}, doc_type="network_test_history"
        )


def get_history(host: str, port: int) -> list[dict[str, Any]]:
    """Return the rolling history of past test results for an endpoint."""
    doc = cosmos_store.get_document(_HISTORY_PK, _history_doc_id(host, port))
    return (doc or {}).get("samples", [])


def delete_history(host: str, port: int) -> None:
    """Permanently remove all stored test history for an endpoint.

    Used when a support user clears an endpoint from the "Tested Endpoints" list —
    the endpoint disappears entirely until it's tested again.
    """
    cosmos_store.delete_document(_HISTORY_PK, _history_doc_id(host, port))


def list_tested_endpoints() -> list[dict[str, Any]]:
    """Return every host:port that has been tested, with its most recent result.

    Powers the endpoint list on the network test page — most-recently-tested
    endpoint first. Endpoints with no samples (shouldn't normally happen) are
    skipped rather than shown with an empty "latest" result.
    """
    endpoints = []
    for doc in cosmos_store.query_documents(_HISTORY_PK):
        samples = doc.get("samples") or []
        if not samples:
            continue
        endpoints.append({"host": doc.get("host"), "port": doc.get("port"), "latest": samples[-1]})

    endpoints.sort(key=lambda endpoint: endpoint["latest"].get("timestamp", 0), reverse=True)
    return endpoints


def build_endpoint_options(
    flows: dict[str, dict],
    *,
    host_key: str,
    port_key: str,
    name_key: str,
) -> list[dict[str, Any]]:
    """Build deduplicated dropdown options (label, host, port) from flow definitions.

    Flows that share the same host:port (e.g. several flows all deliver to the same
    MPI endpoint) are merged into a single option with a combined label.
    """
    merged: dict[tuple[str, int], list[str]] = {}
    for flow in flows.values():
        host = flow.get(host_key)
        port = flow.get(port_key)
        name = flow.get(name_key)
        if not host or not port:
            continue
        key = (host, int(port))
        names = merged.setdefault(key, [])
        if name and name not in names:
            names.append(name)

    options = [
        {"label": f"{', '.join(names) if names else host} ({host}:{port})", "host": host, "port": port}
        for (host, port), names in merged.items()
    ]
    options.sort(key=lambda option: str(option["label"]))
    return options
