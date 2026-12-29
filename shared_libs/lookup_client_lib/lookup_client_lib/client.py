"""Thread-safe HTTP client for the NHS Wales Integration Hub ``lookup_service``.

Supports single-key, positional composite-key, and named composite-key lookups against
``GET /api/v1/lookup/{table}``, optional Microsoft Entra ID bearer token authentication via
``azure-identity`` (Managed Identity in Azure Container Apps), automatic retries with exponential
backoff on transient errors (``429``, ``502``, ``503``, ``504``), and an optional bounded TTL
micro-cache (disabled by default).

Tokens, lookup keys, and lookup values are never written to logs (including ``urllib3`` retry
warnings, whose ``/api/v1/lookup/...`` query strings are redacted by a targeted log filter).
"""

from __future__ import annotations

import json
import logging
import os
import re
import threading
import time
from collections import OrderedDict
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Protocol, cast, overload, runtime_checkable
from urllib.parse import quote, urlencode

import urllib3
from azure.core.credentials import AccessToken
from azure.identity import DefaultAzureCredential
from urllib3.util.retry import Retry
from urllib3.util.timeout import Timeout

from lookup_client_lib.errors import LookupBackendError, LookupNotFoundError

logger = logging.getLogger(__name__)

DEFAULT_TIMEOUT_SECONDS = 2.0
DEFAULT_MAX_RETRIES = 3
DEFAULT_RETRY_BACKOFF_SECONDS = 0.5
DEFAULT_CACHE_TTL_SECONDS = 0.0
DEFAULT_CACHE_MAX_ENTRIES = 1000
DEFAULT_TOKEN_REFRESH_MARGIN_SECONDS = 60.0

_RETRYABLE_STATUSES = frozenset({429, 502, 503, 504})
_LOOKUP_QUERY_RE = re.compile(r"(/api/v1/lookup/[^?\s'\"\\]+)\?[^\s'\"\\]*")
_FILTER_INSTALL_LOCK = threading.Lock()

LookupKey = str | Sequence[str] | Mapping[str, str]


class _MissingSentinel:
    """Sentinel distinguishing an omitted ``default`` argument from ``default=None`` or ``""``."""


_MISSING = _MissingSentinel()


def _redact_lookup_query(text: str) -> str:
    return _LOOKUP_QUERY_RE.sub(r"\1?<redacted>", text)


class _LookupUrlRedactionFilter(logging.Filter):
    """Redact ``/api/v1/lookup/...`` query strings from ``urllib3.connectionpool`` logs.

    ``urllib3`` emits ``WARNING`` retry logs containing the request path and query string, which
    for ``lookup_service`` carries the lookup keys (``k`` / ``key.*``). This filter strips only
    the query string on lookup paths while leaving all unrelated ``urllib3`` logs intact.
    """

    def filter(self, record: logging.LogRecord) -> bool:
        if isinstance(record.msg, str) and "/api/v1/lookup/" in record.msg and "?" in record.msg:
            record.msg = _redact_lookup_query(record.msg)
        if isinstance(record.args, tuple):
            redacted_args: list[object] = []
            changed = False
            for arg in record.args:
                if isinstance(arg, str) and "/api/v1/lookup/" in arg and "?" in arg:
                    redacted_args.append(_redact_lookup_query(arg))
                    changed = True
                elif isinstance(arg, BaseException) and "/api/v1/lookup/" in str(arg) and "?" in str(arg):
                    redacted_args.append(_redact_lookup_query(str(arg)))
                    changed = True
                else:
                    redacted_args.append(arg)
            if changed:
                record.args = tuple(redacted_args)
        elif isinstance(record.args, dict):
            redacted_dict: dict[str, object] = {}
            dict_changed = False
            for key, val in record.args.items():
                if isinstance(val, str) and "/api/v1/lookup/" in val and "?" in val:
                    redacted_dict[key] = _redact_lookup_query(val)
                    dict_changed = True
                else:
                    redacted_dict[key] = val
            if dict_changed:
                record.args = redacted_dict
        return True


def _ensure_urllib3_log_filter() -> None:
    cp_logger = logging.getLogger("urllib3.connectionpool")
    with _FILTER_INSTALL_LOCK:
        if not any(isinstance(f, _LookupUrlRedactionFilter) for f in cp_logger.filters):
            cp_logger.addFilter(_LookupUrlRedactionFilter())


@runtime_checkable
class HttpResponse(Protocol):
    """Minimal HTTP response surface consumed by :class:`LookupClient`."""

    status: int
    data: bytes


@runtime_checkable
class HttpRequester(Protocol):
    """Minimal ``urllib3.PoolManager``-compatible transport interface (injectable for tests)."""

    def request(self, method: str, url: str, *, headers: Mapping[str, str], timeout: object) -> HttpResponse: ...


@runtime_checkable
class TokenCredential(Protocol):
    """Structural match for ``azure.core.credentials.TokenCredential`` (injectable for tests)."""

    def get_token(self, *scopes: str) -> AccessToken: ...


@dataclass(frozen=True)
class LookupConfig:
    """Configuration for :class:`LookupClient`."""

    base_url: str = ""
    audience: str | None = None
    timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS
    max_retries: int = DEFAULT_MAX_RETRIES
    retry_backoff_seconds: float = DEFAULT_RETRY_BACKOFF_SECONDS
    cache_ttl_seconds: float = DEFAULT_CACHE_TTL_SECONDS
    cache_max_entries: int = DEFAULT_CACHE_MAX_ENTRIES

    def __post_init__(self) -> None:
        if self.timeout_seconds <= 0:
            raise ValueError("timeout_seconds must be positive")
        if self.max_retries < 0:
            raise ValueError("max_retries must be zero or greater")
        if self.retry_backoff_seconds < 0:
            raise ValueError("retry_backoff_seconds must be zero or greater")
        if self.cache_ttl_seconds < 0:
            raise ValueError("cache_ttl_seconds must be zero or greater")
        if self.cache_max_entries < 1:
            raise ValueError("cache_max_entries must be at least 1")


@dataclass(frozen=True)
class _LookupPayload:
    value: str
    values: dict[str, str] | None


class _BearerTokenProvider:
    """Thread-safe cache for Entra ID bearer tokens targeting a single API scope.

    When forcing a refresh (for example after a cached token receives HTTP 401), owned credentials
    (or callers that pass ``credential_factory``) close and recreate the underlying credential
    instance so any in-process MSAL/Managed Identity cache is cleared. Note that an externally
    injected ``credential`` without a ``credential_factory`` — or Azure's external Managed Identity
    endpoint cache — may still return the same unexpired JWT until it expires.
    """

    def __init__(
        self,
        audience: str,
        *,
        credential: TokenCredential | None = None,
        credential_factory: Callable[[], TokenCredential] | None = None,
        clock: Callable[[], float] = time.time,
        refresh_margin_seconds: float = DEFAULT_TOKEN_REFRESH_MARGIN_SECONDS,
    ) -> None:
        cleaned = audience.strip().rstrip("/")
        self._scope = cleaned if cleaned.endswith("/.default") else f"{cleaned}/.default"
        self._credential: TokenCredential | None = credential
        self._owns_credential = credential is None
        self._factory: Callable[[], TokenCredential] | None = (
            credential_factory
            if credential_factory is not None
            else (DefaultAzureCredential if credential is None else None)
        )
        self._clock = clock
        self._refresh_margin_seconds = refresh_margin_seconds
        self._lock = threading.Lock()
        self._cached: AccessToken | None = None

    def get_token(self, *, force_refresh: bool = False) -> tuple[str, bool]:
        """Return ``(token, from_cache)``; refreshes when near expiry or ``force_refresh`` is set."""
        with self._lock:
            now = self._clock()
            if (
                not force_refresh
                and self._cached is not None
                and now < self._cached.expires_on - self._refresh_margin_seconds
            ):
                return self._cached.token, True

            if force_refresh:
                self._cached = None
                if self._factory is not None:
                    self._close_current_credential()
                    self._credential = self._factory()
                    self._owns_credential = True

            if self._credential is None:
                if self._factory is None:
                    raise LookupBackendError("No Entra credential or credential factory configured.")
                self._credential = self._factory()
                self._owns_credential = True

            try:
                token = self._credential.get_token(self._scope)
            except Exception as exc:
                logger.warning("Failed to acquire Entra bearer token for lookup_service: %s", type(exc).__name__)
                raise LookupBackendError(
                    f"Failed to acquire Entra bearer token for lookup_service ({type(exc).__name__})."
                ) from exc

            if not token.token:
                raise LookupBackendError("Entra credential returned an empty bearer token.")

            self._cached = token
            return token.token, False

    def invalidate(self) -> None:
        with self._lock:
            self._cached = None

    def close(self) -> None:
        with self._lock:
            self._cached = None
            self._close_current_credential()

    def _close_current_credential(self) -> None:
        if self._owns_credential and self._credential is not None:
            close_fn = getattr(self._credential, "close", None)
            if callable(close_fn):
                try:
                    close_fn()
                except Exception:
                    logger.debug("Ignoring error while closing Entra credential", exc_info=False)
            self._credential = None


class LookupClient:
    """Thread-safe HTTP client for ``lookup_service``.

    Create one instance per process (for example via :meth:`from_env`) and reuse it across
    messages to take advantage of HTTP keep-alive connection pooling and Entra bearer token caching.
    """

    def __init__(
        self,
        base_url: str | None = None,
        *,
        audience: str | None = None,
        timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS,
        max_retries: int = DEFAULT_MAX_RETRIES,
        retry_backoff_seconds: float = DEFAULT_RETRY_BACKOFF_SECONDS,
        cache_ttl_seconds: float = DEFAULT_CACHE_TTL_SECONDS,
        cache_max_entries: int = DEFAULT_CACHE_MAX_ENTRIES,
        extra_headers: Mapping[str, str] | None = None,
        http: HttpRequester | None = None,
        credential: TokenCredential | None = None,
        credential_factory: Callable[[], TokenCredential] | None = None,
        clock: Callable[[], float] = time.time,
        monotonic_clock: Callable[[], float] = time.monotonic,
    ) -> None:
        normalised_url = (base_url or "").strip().rstrip("/")
        normalised_audience = (audience or "").strip() or None
        self._config = LookupConfig(
            base_url=normalised_url,
            audience=normalised_audience,
            timeout_seconds=timeout_seconds,
            max_retries=max_retries,
            retry_backoff_seconds=retry_backoff_seconds,
            cache_ttl_seconds=cache_ttl_seconds,
            cache_max_entries=cache_max_entries,
        )
        self._timeout = Timeout(total=self._config.timeout_seconds)
        self._extra_headers: dict[str, str] = dict(extra_headers) if extra_headers else {}
        self._monotonic_clock = monotonic_clock

        self._owns_pool = http is None
        self._pool: urllib3.PoolManager | None = None
        self._http: HttpRequester
        if http is not None:
            self._http = http
        else:
            _ensure_urllib3_log_filter()
            retry = Retry(
                total=self._config.max_retries,
                connect=self._config.max_retries,
                read=self._config.max_retries,
                status=self._config.max_retries,
                backoff_factor=self._config.retry_backoff_seconds,
                status_forcelist=sorted(_RETRYABLE_STATUSES),
                allowed_methods=frozenset({"GET"}),
                raise_on_status=False,
            )
            self._pool = urllib3.PoolManager(retries=retry)
            self._http = cast(HttpRequester, self._pool)

        self._token_provider: _BearerTokenProvider | None = (
            _BearerTokenProvider(
                normalised_audience,
                credential=credential,
                credential_factory=credential_factory,
                clock=clock,
            )
            if normalised_audience is not None
            else None
        )

        self._cache_lock = threading.Lock()
        self._cache: OrderedDict[tuple[str, tuple[tuple[str, str], ...]], tuple[float, _LookupPayload]] = OrderedDict()

    @property
    def config(self) -> LookupConfig:
        """Return the immutable client configuration."""
        return self._config

    @classmethod
    def from_env(
        cls,
        *,
        fallback_url_env: str | None = None,
        default_timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS,
        fallback_timeout_env: str | None = None,
        fallback_max_retries_env: str | None = None,
        fallback_retry_backoff_env: str | None = None,
        extra_headers: Mapping[str, str] | None = None,
        http: HttpRequester | None = None,
        credential: TokenCredential | None = None,
        credential_factory: Callable[[], TokenCredential] | None = None,
    ) -> LookupClient:
        """Build a :class:`LookupClient` from environment variables.

        * ``LOOKUP_SERVICE_URL`` — base URL (falls back to ``fallback_url_env`` if provided).
          An empty URL is tolerated at construction so modules stay import-safe; lookups fail fast.
        * ``LOOKUP_SERVICE_AUDIENCE`` — optional Entra App ID URI (e.g.
          ``api://<client-id>`` or a verified tenant domain URI). When unset or blank, requests
          are sent without an ``Authorization`` header (local dev / unauthenticated trial).
        * ``LOOKUP_SERVICE_TIMEOUT_SECONDS`` — per-request timeout (default ``2.0``).
        * ``LOOKUP_SERVICE_MAX_RETRIES`` — retries on transient errors (default ``3``).
        * ``LOOKUP_SERVICE_RETRY_BACKOFF_SECONDS`` — exponential backoff factor (default ``0.5``).
        * ``LOOKUP_CLIENT_CACHE_TTL_SECONDS`` — optional client-side TTL micro-cache (default ``0`` = off).
        * ``LOOKUP_CLIENT_CACHE_MAX_ENTRIES`` — max entries in the optional micro-cache (default ``1000``).
        """
        base_url = _read_str_env("LOOKUP_SERVICE_URL", fallback_url_env)
        audience = _read_str_env("LOOKUP_SERVICE_AUDIENCE")
        timeout_seconds = _read_float_env(
            "LOOKUP_SERVICE_TIMEOUT_SECONDS", default_timeout_seconds, fallback_timeout_env
        )
        max_retries = _read_int_env("LOOKUP_SERVICE_MAX_RETRIES", DEFAULT_MAX_RETRIES, fallback_max_retries_env)
        retry_backoff_seconds = _read_float_env(
            "LOOKUP_SERVICE_RETRY_BACKOFF_SECONDS", DEFAULT_RETRY_BACKOFF_SECONDS, fallback_retry_backoff_env
        )
        cache_ttl_seconds = _read_float_env("LOOKUP_CLIENT_CACHE_TTL_SECONDS", DEFAULT_CACHE_TTL_SECONDS)
        cache_max_entries = _read_int_env("LOOKUP_CLIENT_CACHE_MAX_ENTRIES", DEFAULT_CACHE_MAX_ENTRIES)

        return cls(
            base_url,
            audience=audience,
            timeout_seconds=timeout_seconds,
            max_retries=max_retries,
            retry_backoff_seconds=retry_backoff_seconds,
            cache_ttl_seconds=cache_ttl_seconds,
            cache_max_entries=cache_max_entries,
            extra_headers=extra_headers,
            http=http,
            credential=credential,
            credential_factory=credential_factory,
        )

    def close(self) -> None:
        """Release pooled HTTP connections and owned credentials."""
        if self._owns_pool and self._pool is not None:
            self._pool.clear()
        if self._token_provider is not None:
            self._token_provider.close()

    def clear_cache(self) -> None:
        """Evict all entries from the optional client-side micro-cache."""
        with self._cache_lock:
            self._cache.clear()

    def __enter__(self) -> LookupClient:
        return self

    def __exit__(self, exc_type: object, exc: object, tb: object) -> None:
        self.close()

    @overload
    def get(self, table: str, key: LookupKey) -> str: ...

    @overload
    def get(self, table: str, key: LookupKey, *, default: str) -> str: ...

    @overload
    def get(self, table: str, key: LookupKey, *, default: None) -> str | None: ...

    def get(self, table: str, key: LookupKey, *, default: str | None | _MissingSentinel = _MISSING) -> str | None:
        """Resolve ``key`` in ``table`` and return the table's default value column as a string.

        When ``default`` is provided, HTTP 404 returns ``default`` instead of raising
        :class:`LookupNotFoundError`. Non-404 failures (network, timeout, auth, 5xx, malformed
        payload) always raise :class:`LookupBackendError`.
        """
        try:
            payload = self._resolve(table, key)
        except LookupNotFoundError:
            if not isinstance(default, _MissingSentinel):
                return default
            raise
        return payload.value

    def get_values(self, table: str, key: LookupKey) -> dict[str, str]:
        """Resolve ``key`` in ``table`` and return all value columns as a ``dict[str, str]``."""
        payload = self._resolve(table, key)
        if payload.values is None:
            raise LookupBackendError(f"Lookup service response for table '{table.strip()}' omitted 'values'.")
        return dict(payload.values)

    def _resolve(self, table: str, key: LookupKey) -> _LookupPayload:
        table_name = _normalise_table_name(table)
        query_pairs, cache_key_pairs = _encode_key(key)

        if not self._config.base_url:
            raise LookupBackendError(
                f"Lookup service is not configured (LOOKUP_SERVICE_URL is unset); cannot query table '{table_name}'."
            )

        cache_key = (table_name, cache_key_pairs)
        if self._config.cache_ttl_seconds > 0:
            cached = self._cache_get(cache_key)
            if cached is not None:
                return cached

        encoded_table = quote(table_name, safe="")
        url = f"{self._config.base_url}/api/v1/lookup/{encoded_table}?{urlencode(query_pairs)}"
        payload = self._fetch(table_name, url)

        if self._config.cache_ttl_seconds > 0:
            self._cache_put(cache_key, payload)

        return payload

    def _fetch(self, table_name: str, url: str) -> _LookupPayload:
        response = self._send_request(table_name, url)

        if response.status == 404:
            error_code = _extract_error_code(response.data)
            raise LookupNotFoundError(
                f"No lookup entry found in table '{table_name}' ({error_code or 'not_found'}).",
                table=table_name,
                error_code=error_code,
            )

        if response.status != 200:
            logger.warning("Lookup service returned HTTP %s for table '%s'", response.status, table_name)
            raise LookupBackendError(
                f"Lookup service returned HTTP {response.status} for table '{table_name}'.",
                status_code=response.status,
            )

        return _parse_payload(table_name, response.data)

    def _send_request(self, table_name: str, url: str) -> HttpResponse:
        headers = {"Accept": "application/json", **self._extra_headers}
        token: str | None = None
        token_from_cache = False
        if self._token_provider is not None:
            token, token_from_cache = self._token_provider.get_token()
            headers["Authorization"] = f"Bearer {token}"

        response = self._execute_http(table_name, url, headers)

        # If a cached token was rejected (e.g. clock skew or key rotation), clear the credential's
        # in-process cache and retry once — but skip a duplicate request if the credential returns
        # the exact same rejected token.
        if response.status == 401 and self._token_provider is not None:
            self._token_provider.invalidate()
            if token_from_cache:
                fresh_token, _ = self._token_provider.get_token(force_refresh=True)
                if fresh_token != token:
                    headers["Authorization"] = f"Bearer {fresh_token}"
                    response = self._execute_http(table_name, url, headers)

        return response

    def _execute_http(self, table_name: str, url: str, headers: Mapping[str, str]) -> HttpResponse:
        try:
            return self._http.request("GET", url, headers=headers, timeout=self._timeout)
        except urllib3.exceptions.HTTPError as exc:
            logger.warning("Lookup service HTTP request failed for table '%s': %s", table_name, type(exc).__name__)
            raise LookupBackendError(
                f"Lookup service request failed for table '{table_name}': {type(exc).__name__}."
            ) from exc

    def _cache_get(self, cache_key: tuple[str, tuple[tuple[str, str], ...]]) -> _LookupPayload | None:
        now = self._monotonic_clock()
        with self._cache_lock:
            entry = self._cache.get(cache_key)
            if entry is None:
                return None
            expires_at, payload = entry
            if now >= expires_at:
                del self._cache[cache_key]
                return None
            self._cache.move_to_end(cache_key)
            return payload

    def _cache_put(self, cache_key: tuple[str, tuple[tuple[str, str], ...]], payload: _LookupPayload) -> None:
        now = self._monotonic_clock()
        expires_at = now + self._config.cache_ttl_seconds
        with self._cache_lock:
            self._cache[cache_key] = (expires_at, payload)
            self._cache.move_to_end(cache_key)
            while len(self._cache) > self._config.cache_max_entries:
                self._cache.popitem(last=False)


def _normalise_table_name(table: str) -> str:
    if not isinstance(table, str) or not table.strip():
        raise ValueError("table name must be a non-empty string")
    return table.strip()


def _encode_key(key: LookupKey) -> tuple[list[tuple[str, str]], tuple[tuple[str, str], ...]]:
    if isinstance(key, str):
        if not key:
            raise ValueError("lookup key must be a non-empty string")
        pairs = [("k", key)]
        return pairs, tuple(pairs)

    if isinstance(key, Mapping):
        if not key:
            raise ValueError("named lookup key mapping must not be empty")
        pairs = []
        for column, value in key.items():
            if not isinstance(column, str) or not column.strip():
                raise ValueError("named lookup key column names must be non-empty strings")
            if not isinstance(value, str) or not value:
                raise ValueError(f"lookup key value for column '{column}' must be a non-empty string")
            pairs.append((f"key.{column.strip()}", value))
        return pairs, tuple(sorted(pairs))

    if isinstance(key, Sequence) and not isinstance(key, (bytes, bytearray)):
        if not key:
            raise ValueError("composite lookup key sequence must not be empty")
        pairs = []
        for part in key:
            if not isinstance(part, str) or not part:
                raise ValueError("composite lookup key parts must be non-empty strings")
            pairs.append(("k", part))
        return pairs, tuple(pairs)

    raise ValueError("lookup key must be a string, a sequence of strings, or a mapping of column names to strings")


def _extract_error_code(data: bytes) -> str | None:
    if not data:
        return None
    try:
        parsed = json.loads(data.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        return None
    if isinstance(parsed, dict):
        code = parsed.get("error")
        if isinstance(code, str) and code:
            return code
    return None


def _parse_payload(table_name: str, data: bytes) -> _LookupPayload:
    try:
        parsed = json.loads(data.decode("utf-8"))
    except (ValueError, UnicodeDecodeError) as exc:
        raise LookupBackendError(f"Lookup service returned an unparseable response for table '{table_name}'.") from exc

    if not isinstance(parsed, dict):
        raise LookupBackendError(f"Lookup service returned a non-object JSON response for table '{table_name}'.")

    value = parsed.get("value")
    if not isinstance(value, str):
        raise LookupBackendError(f"Lookup service response for table '{table_name}' contained no string 'value'.")

    raw_values = parsed.get("values")
    values: dict[str, str] | None = None
    if raw_values is not None:
        if not isinstance(raw_values, dict) or not all(
            isinstance(k, str) and isinstance(v, str) for k, v in raw_values.items()
        ):
            raise LookupBackendError(f"Lookup service response for table '{table_name}' contained malformed 'values'.")
        values = dict(raw_values)

    return _LookupPayload(value=value, values=values)


def _read_str_env(name: str, fallback: str | None = None) -> str | None:
    raw = os.getenv(name)
    if raw is not None and raw.strip() != "":
        return raw.strip()
    if fallback:
        fb_raw = os.getenv(fallback)
        if fb_raw is not None and fb_raw.strip() != "":
            return fb_raw.strip()
    return None


def _read_int_env(name: str, default: int, fallback: str | None = None) -> int:
    raw = _read_str_env(name, fallback)
    if raw is None:
        return default
    try:
        return int(raw)
    except ValueError as exc:
        raise RuntimeError(f"{name} must be an integer; got '{raw}'.") from exc


def _read_float_env(name: str, default: float, fallback: str | None = None) -> float:
    raw = _read_str_env(name, fallback)
    if raw is None:
        return default
    try:
        return float(raw)
    except ValueError as exc:
        raise RuntimeError(f"{name} must be a number; got '{raw}'.") from exc
