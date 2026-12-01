"""Azure Cosmos DB persistence layer for dashboard alarm config and state.

This module replaces the previous JSON-file persistence used by the alarm services.
Each alarm namespace (``alarm1``/``alarm2``/``alarm3``) stores two small documents —
``config`` and ``state`` — in a single Cosmos container partitioned on ``/pk``.

Design notes:
  * A single :class:`~azure.cosmos.CosmosClient` is created lazily and reused as a
    process-wide singleton (SDK best practice — the client manages its own connection
    pool and should not be recreated per request).
  * Authentication is dual-mode:
      - When ``COSMOS_KEY`` is set (the local emulator, or key-based cloud access) the
        account key is used and the database/container are created on demand.
      - When ``COSMOS_KEY`` is empty the shared Azure credential (Managed Identity /
        service principal) is used for data-plane RBAC. In this mode the database and
        container are assumed to already exist (provisioned via Terraform), because
        creating them requires management-plane permissions the data-plane role lacks.
  * When ``COSMOS_ENDPOINT`` is not configured every operation is a no-op: reads return
    ``None`` and writes are skipped. This keeps the dashboard's graceful-degradation
    behaviour (alarm pages still render with empty config).

The partition key is the alarm namespace (low cardinality but the workload is tiny —
at most a handful of documents — so this keeps every read a single-partition point read).
"""

from __future__ import annotations

import logging
import threading
import time
from typing import Any
from urllib.parse import urlparse

from azure.core import MatchConditions
from azure.core.exceptions import AzureError, ServiceRequestError, ServiceResponseError
from azure.cosmos import CosmosClient, PartitionKey
from azure.cosmos.exceptions import (
    CosmosAccessConditionFailedError,
    CosmosHttpResponseError,
    CosmosResourceExistsError,
    CosmosResourceNotFoundError,
)

from dashboard import config
from dashboard.services.credentials import get_azure_credential

log = logging.getLogger(__name__)

# Cosmos reserves any property whose name starts with ``_`` (``_rid``, ``_etag`` …)
# plus the ``id``/``pk`` routing fields and the ``type`` discriminator. All are
# storage-managed metadata, so they are stripped from documents on read (and ignored
# in caller payloads on write) — callers get back exactly the payload they stored.
_RESERVED_KEYS = frozenset({"id", "pk", "type"})

# Single-element mutable cache holding the process-wide client. A dict is used (rather
# than a reassigned module global) so the singleton can be updated without ``global``.
_client_cache: dict[str, CosmosClient | None] = {"client": None}
_client_lock = threading.Lock()

# After a connectivity failure, skip Cosmos for this long so an unreachable account
# doesn't stall every request for the full SDK retry window.
_UNAVAILABLE_BACKOFF_SECONDS = 30.0
_unavailable_until: dict[str, float] = {"t": 0.0}

# Resolved container client; the first resolution is serialised so concurrent requests
# hitting a dead account fail once and then fall into the back-off window.
_container_cache: dict[str, Any] = {"container": None}
_container_lock = threading.Lock()


def _in_backoff() -> bool:
    return time.monotonic() < _unavailable_until["t"]


def _start_backoff() -> None:
    _unavailable_until["t"] = time.monotonic() + _UNAVAILABLE_BACKOFF_SECONDS


_LOCAL_EMULATOR_HOSTS = frozenset({"localhost", "127.0.0.1", "cosmos-emulator"})
_TRANSIENT_HTTP_STATUSES = frozenset({429, 500, 503})
_COSMOS_CONNECTION_TIMEOUT_SECONDS = 10


def _note_operation_failure(exc: AzureError) -> None:
    """Start back-off for connectivity failures and transient 429/500/503 responses."""
    if isinstance(exc, (ServiceRequestError, ServiceResponseError)):
        _start_backoff()
    elif isinstance(exc, CosmosHttpResponseError) and getattr(exc, "status_code", None) in _TRANSIENT_HTTP_STATUSES:
        _start_backoff()


class CosmosUnavailableError(RuntimeError):
    """Raised by strict reads when Cosmos is not configured or the read fails."""


class CosmosConflictError(RuntimeError):
    """Raised by conditional writes when the stored document's ETag changed concurrently."""


def is_configured() -> bool:
    """Return ``True`` when a Cosmos endpoint is configured and persistence is active."""
    return bool(config.COSMOS_ENDPOINT)


def _get_client() -> CosmosClient | None:
    """Return the process-wide singleton CosmosClient, building it on first use."""
    if not is_configured():
        return None
    if _client_cache["client"] is not None:
        return _client_cache["client"]

    with _client_lock:
        if _client_cache["client"] is not None:
            return _client_cache["client"]

        # The emulator uses a self-signed certificate; verification must be disabled
        # locally. Never disable verification against a real Cosmos account.
        client_kwargs: dict[str, Any] = {"connection_timeout": _COSMOS_CONNECTION_TIMEOUT_SECONDS}
        if config.COSMOS_DISABLE_SSL_VERIFY:
            hostname = (urlparse(config.COSMOS_ENDPOINT).hostname or "").lower()
            if hostname not in _LOCAL_EMULATOR_HOSTS:
                log.error(
                    "Refusing to disable Cosmos TLS verification for non-local endpoint: %s",
                    config.COSMOS_ENDPOINT,
                )
            else:
                client_kwargs["connection_verify"] = False
                # The Dockerised emulator advertises its internal container IP via endpoint
                # discovery, which the host cannot reach. Disabling discovery pins the client
                # to the configured gateway endpoint (localhost:8081).
                client_kwargs["enable_endpoint_discovery"] = False

        credential: Any = config.COSMOS_KEY or get_azure_credential()
        try:
            _client_cache["client"] = CosmosClient(config.COSMOS_ENDPOINT, credential=credential, **client_kwargs)
        except Exception as exc:  # noqa: BLE001 — surface as degraded, never crash the app
            log.error("Failed to initialise Cosmos client: %s", exc)
            _start_backoff()
            return None

    return _client_cache["client"]


def _get_container() -> Any | None:
    """Return the dashboard container client, creating the database/container in dev.

    When key-based auth is used (emulator / dev) the database and container are created
    on demand so a fresh emulator needs no manual setup. With RBAC auth they are assumed
    to already exist.
    """
    if _in_backoff():
        return None
    cached = _container_cache["container"]
    if cached is not None:
        return cached

    with _container_lock:
        if _in_backoff():
            return None
        if _container_cache["container"] is not None:
            return _container_cache["container"]
        container = _resolve_container()
        _container_cache["container"] = container
        return container


def _resolve_container() -> Any | None:
    client = _get_client()
    if client is None:
        return None

    try:
        if config.COSMOS_KEY:
            database = client.create_database_if_not_exists(id=config.COSMOS_DATABASE)
            return database.create_container_if_not_exists(
                id=config.COSMOS_CONTAINER,
                partition_key=PartitionKey(path="/pk"),
            )
        database = client.get_database_client(config.COSMOS_DATABASE)
        return database.get_container_client(config.COSMOS_CONTAINER)
    except CosmosResourceExistsError:
        # Multiple gunicorn workers can race to create the database/container on a
        # fresh emulator: all read a 404, all attempt to create, and the losers get a
        # 409 Conflict. That simply means the resource now exists, so return the
        # existing container client rather than degrading this worker's persistence.
        database = client.get_database_client(config.COSMOS_DATABASE)
        return database.get_container_client(config.COSMOS_CONTAINER)
    except AzureError as exc:
        # Covers both Cosmos-returned HTTP errors and connectivity failures (DNS,
        # timeouts, connection refused) — either way the container is unavailable.
        log.error("Failed to access Cosmos container '%s': %s", config.COSMOS_CONTAINER, exc)
        _start_backoff()
        return None


def get_document_with_etag(pk: str, doc_id: str, *, strict: bool = False) -> tuple[dict | None, str | None]:
    """Read a single document and its Cosmos ``_etag`` by partition key and id.

    Returns ``(payload, etag)`` where ``payload`` has Cosmos system fields and
    routing keys stripped, or ``(None, None)`` when the document does not exist
    (404), Cosmos is unconfigured, or a non-strict read fails. With
    ``strict=True``, unavailable/error cases raise :class:`CosmosUnavailableError`
    while 404 still returns ``(None, None)``.
    """
    container = _get_container()
    if container is None:
        if strict and is_configured():
            raise CosmosUnavailableError(f"Cosmos container unavailable while reading {pk}/{doc_id}.")
        return None, None

    try:
        item = container.read_item(item=doc_id, partition_key=pk)
    except CosmosResourceNotFoundError:
        return None, None
    except AzureError as exc:
        log.warning("Failed to read Cosmos document %s/%s: %s", pk, doc_id, exc)
        _note_operation_failure(exc)
        if strict:
            raise CosmosUnavailableError(f"Failed to read Cosmos document {pk}/{doc_id}.") from exc
        return None, None

    raw_etag = item.get("_etag")
    etag = str(raw_etag) if raw_etag is not None else None
    payload = {k: v for k, v in item.items() if k not in _RESERVED_KEYS and not k.startswith("_")}
    return payload, etag


def get_document(pk: str, doc_id: str, *, strict: bool = False) -> dict | None:
    """Read a single document by partition key and id.

    Returns the stored payload (Cosmos system fields and routing keys stripped) or
    ``None`` when the document is missing (404), Cosmos is not configured, or a read
    error occurs. With ``strict=True``, unavailable/error cases raise
    :class:`CosmosUnavailableError` instead (while 404 still returns ``None``), so
    write paths can distinguish a missing document from a transient Cosmos outage.
    """
    doc, _ = get_document_with_etag(pk, doc_id, strict=strict)
    return doc


def query_documents(pk: str, *, strict: bool = False) -> list[dict]:
    """Return every document in a partition, with system/routing fields stripped.

    Used where callers need to list all documents of a kind (e.g. every tested
    network endpoint) rather than read one by known id. Returns an empty list
    when Cosmos is not configured, the partition is empty, or a query error
    occurs — matching :func:`get_document`'s graceful degradation behaviour.
    With ``strict=True`` the unavailable/error cases raise :class:`CosmosUnavailableError`
    instead, so callers can tell an empty partition from a failed read.
    """
    container = _get_container()
    if container is None:
        if strict:
            raise CosmosUnavailableError("Cosmos is not configured or unreachable.")
        return []

    try:
        items = container.query_items(
            query="SELECT * FROM c WHERE c.pk = @pk",
            parameters=[{"name": "@pk", "value": pk}],
            partition_key=pk,
        )
        return [{k: v for k, v in item.items() if k not in _RESERVED_KEYS and not k.startswith("_")} for item in items]
    except AzureError as exc:
        log.warning("Failed to query Cosmos documents for partition %s: %s", pk, exc)
        _note_operation_failure(exc)
        if strict:
            raise CosmosUnavailableError(f"Failed to query Cosmos partition {pk}.") from exc
        return []


def upsert_document(pk: str, doc_id: str, data: dict, doc_type: str | None = None) -> bool:
    """Create or replace a document identified by ``pk``/``doc_id``.

    The ``data`` payload is stored verbatim alongside the ``id`` and ``pk`` routing
    fields and, when supplied, a ``type`` discriminator naming the kind of document
    (e.g. ``alarm_config``). The discriminator is storage-managed metadata: it lets the
    mixed-type container be queried/browsed by kind, and is stripped again on read so
    callers only see their own payload. Errors are logged and swallowed so a persistence
    outage never breaks a request — matching the previous JSON-file save behaviour.
    Returns ``True`` on a successful write and ``False`` otherwise, so callers that want
    to warn the user about a degraded persistence layer (rather than silently losing
    data) can do so.
    """
    container = _get_container()
    if container is None:
        if is_configured():
            log.error("Cannot persist Cosmos document %s/%s — container unavailable", pk, doc_id)
            return False
        return True

    document = {k: v for k, v in data.items() if k not in _RESERVED_KEYS}
    document["id"] = doc_id
    document["pk"] = pk
    if doc_type is not None:
        document["type"] = doc_type

    try:
        container.upsert_item(body=document)
    except AzureError as exc:
        log.error("Failed to persist Cosmos document %s/%s: %s", pk, doc_id, exc)
        _note_operation_failure(exc)
        return False

    return True


def replace_document(
    pk: str,
    doc_id: str,
    data: dict,
    etag: str | None,
    doc_type: str | None = None,
) -> bool:
    """Conditionally create or replace a document using optimistic concurrency.

    When *etag* is ``None``, creates the document with ``create_item`` and raises
    :class:`CosmosConflictError` on HTTP 409 (another writer created it first).
    When *etag* is provided, replaces the document with ``If-Match`` and raises
    :class:`CosmosConflictError` on HTTP 412 (another writer updated it first).
    Returns ``True`` on success (or when Cosmos is unconfigured) and ``False`` on
    transient storage failures.
    """
    container = _get_container()
    if container is None:
        if is_configured():
            log.error("Cannot conditionally persist Cosmos document %s/%s — container unavailable", pk, doc_id)
            return False
        return True

    document = {k: v for k, v in data.items() if k not in _RESERVED_KEYS and not k.startswith("_")}
    document["id"] = doc_id
    document["pk"] = pk
    if doc_type is not None:
        document["type"] = doc_type

    try:
        if etag is None:
            container.create_item(body=document)
        else:
            container.replace_item(
                item=doc_id,
                body=document,
                etag=etag,
                match_condition=MatchConditions.IfNotModified,
            )
    except (CosmosResourceExistsError, CosmosAccessConditionFailedError) as exc:
        raise CosmosConflictError(f"Concurrent modification detected on Cosmos document {pk}/{doc_id}.") from exc
    except CosmosHttpResponseError as exc:
        if getattr(exc, "status_code", None) in (409, 412):
            raise CosmosConflictError(f"Concurrent modification detected on Cosmos document {pk}/{doc_id}.") from exc
        log.error("Failed to conditionally persist Cosmos document %s/%s: %s", pk, doc_id, exc)
        _note_operation_failure(exc)
        return False
    except AzureError as exc:
        log.error("Failed to conditionally persist Cosmos document %s/%s: %s", pk, doc_id, exc)
        _note_operation_failure(exc)
        return False

    return True


def create_document(pk: str, doc_id: str, data: dict, doc_type: str | None = None) -> bool:
    """Create a new document identified by ``pk``/``doc_id``.

    Behaves like :func:`upsert_document`, except a duplicate ``pk``/``doc_id`` is
    surfaced to the caller via :class:`CosmosResourceExistsError` so the write path can
    distinguish "already exists" from an unavailable persistence layer.
    """
    container = _get_container()
    if container is None:
        if is_configured():
            log.error("Cannot create Cosmos document %s/%s — container unavailable", pk, doc_id)
            return False
        return True

    document = {k: v for k, v in data.items() if k not in _RESERVED_KEYS}
    document["id"] = doc_id
    document["pk"] = pk
    if doc_type is not None:
        document["type"] = doc_type

    try:
        container.create_item(body=document)
    except CosmosResourceExistsError:
        raise
    except AzureError as exc:
        log.error("Failed to create Cosmos document %s/%s: %s", pk, doc_id, exc)
        _note_operation_failure(exc)
        return False

    return True


def delete_document(pk: str, doc_id: str) -> bool:
    """Delete a single document identified by ``pk``/``doc_id``.

    A no-op (not an error) when the document is already missing or Cosmos isn't
    configured — matching the other helpers' graceful degradation behaviour.
    """
    container = _get_container()
    if container is None:
        if is_configured():
            log.error("Cannot delete Cosmos document %s/%s — container unavailable", pk, doc_id)
            return False
        return True

    try:
        container.delete_item(item=doc_id, partition_key=pk)
    except CosmosResourceNotFoundError:
        return True
    except AzureError as exc:
        log.error("Failed to delete Cosmos document %s/%s: %s", pk, doc_id, exc)
        _note_operation_failure(exc)
        return False

    return True


def _reset_client_for_tests() -> None:
    """Clear the cached client — used by unit tests to isolate configuration changes."""
    with _client_lock:
        _client_cache["client"] = None
    _container_cache["container"] = None
    _unavailable_until["t"] = 0.0
