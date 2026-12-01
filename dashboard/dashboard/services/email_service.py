"""Shared Azure Communication Services (ACS) email sending.

Single source of truth used by Alarm 1 / Alarm 2 / Alarm 3 (and any future
callers) to send alert emails. Responsible for:

1. Resolving the ACS connection string — preferring Key Vault (read via the
   container's managed identity, ``AZURE_CLIENT_ID``) with an in-memory TTL
   cache, and falling back to the ``ACS_CONNECTION_STRING`` env var for local
   development where Key Vault may not be reachable/configured.
2. Sending the email via the ACS ``EmailClient``.

All failures are caught and logged — email delivery must never raise and
break an alarm evaluation cycle.
"""

from __future__ import annotations

import logging
import math
import re
import time
from collections.abc import Callable
from concurrent.futures import Future, ThreadPoolExecutor
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from threading import Lock
from typing import Any

from dashboard import config
from dashboard.services.credentials import get_azure_credential

log = logging.getLogger(__name__)

_secret_cache: str | None = None
_secret_cache_expiry: float = 0.0
_cache_lock = Lock()

_email_client_lock = Lock()
_email_clients: dict[str, Any] = {}

_secret_client_lock = Lock()
_secret_clients: dict[str, Any] = {}

_MAX_RETRY_WAIT_SECONDS = 60.0
_POLLER_TIMEOUT_SECONDS = 30
_AZURE_SDK_CONNECTION_TIMEOUT = 10
_AZURE_SDK_READ_TIMEOUT = 20

# Bounded daemon pool for background alert email delivery so ACS polling and
# 429 retry-backoff sleeps never block alarm evaluation or HTTP worker threads.
_EMAIL_EXECUTOR = ThreadPoolExecutor(max_workers=2, thread_name_prefix="alert-email")


def _get_email_client(connection_string: str) -> Any:
    """Return a cached ACS EmailClient per connection string (reuses HTTP pool)."""
    cached = _email_clients.get(connection_string)
    if cached is not None:
        return cached
    with _email_client_lock:
        cached = _email_clients.get(connection_string)
        if cached is None:
            from azure.communication.email import EmailClient  # noqa: PLC0415

            cached = EmailClient.from_connection_string(connection_string)
            _email_clients[connection_string] = cached
        return cached


def _get_secret_client(vault_url: str) -> Any:
    """Return a cached Key Vault SecretClient per vault URL."""
    cached = _secret_clients.get(vault_url)
    if cached is not None:
        return cached
    with _secret_client_lock:
        cached = _secret_clients.get(vault_url)
        if cached is None:
            from azure.keyvault.secrets import SecretClient  # noqa: PLC0415

            cached = SecretClient(
                vault_url=vault_url,
                credential=get_azure_credential(),
                connection_timeout=_AZURE_SDK_CONNECTION_TIMEOUT,
                read_timeout=_AZURE_SDK_READ_TIMEOUT,
            )
            _secret_clients[vault_url] = cached
        return cached


def _reset_clients_for_tests() -> None:
    """Clear cached ACS EmailClient and Key Vault SecretClient instances (used by unit tests)."""
    with _email_client_lock:
        _email_clients.clear()
    with _secret_client_lock:
        _secret_clients.clear()


def dispatch_email(task: Callable[[], None]) -> Future[None]:
    """Run an email delivery callable on the background daemon pool."""

    def _run() -> None:
        try:
            task()
        except Exception as exc:  # noqa: BLE001 - background email must never surface unhandled
            log.error("Background alert email task failed: %s", exc, exc_info=True)

    return _EMAIL_EXECUTOR.submit(_run)


def _fetch_from_key_vault() -> str | None:
    """Fetch the ACS connection string secret from Key Vault. Returns None on failure."""
    try:
        client = _get_secret_client(config.AZURE_KEY_VAULT_URL)
        secret = client.get_secret(config.ACS_EMAIL_SECRET_NAME)
        return secret.value
    except Exception as exc:
        log.error("Failed to fetch ACS connection string from Key Vault: %s", exc, exc_info=True)
        return None


def get_acs_connection_string() -> str:
    """Resolve the ACS connection string, preferring a cached Key Vault fetch.

    Falls back to a previously cached Key Vault secret on transient refresh failures
    (keeping alert delivery alive through brief Key Vault blips), or to
    ``config.ACS_CONNECTION_STRING`` when Key Vault is unconfigured or has never succeeded.
    """
    global _secret_cache, _secret_cache_expiry  # noqa: PLW0603

    if not config.AZURE_KEY_VAULT_URL:
        return config.ACS_CONNECTION_STRING

    stale_secret: str | None = None
    with _cache_lock:
        now = time.monotonic()
        if _secret_cache and now < _secret_cache_expiry:
            return _secret_cache
        stale_secret = _secret_cache

    fetched = _fetch_from_key_vault()
    if fetched:
        with _cache_lock:
            _secret_cache = fetched
            _secret_cache_expiry = time.monotonic() + config.ACS_SECRET_CACHE_TTL
        return fetched

    if stale_secret:
        log.warning("Key Vault refresh failed — continuing with previously cached ACS connection string")
        return stale_secret

    # Key Vault fetch failed with no cached secret — fall back to env var (may be empty).
    log.warning("Falling back to ACS_CONNECTION_STRING env var after Key Vault fetch failure")
    return config.ACS_CONNECTION_STRING


def _retry_after_seconds(exc: Exception, attempt: int) -> float:
    """Determine how long to wait before retrying after a throttling error.

    Prefers the server-provided ``Retry-After`` header (delta-seconds or RFC 9110
    HTTP-date) capped to ``_MAX_RETRY_WAIT_SECONDS``, falling back to capped
    exponential backoff based on ``ALERT_EMAIL_RETRY_BACKOFF_SECONDS``.
    """
    response = getattr(exc, "response", None)
    headers = getattr(response, "headers", None) if response is not None else None
    if headers:
        retry_after = headers.get("Retry-After") or headers.get("retry-after")
        if retry_after:
            try:
                parsed_float = float(retry_after)
                if math.isfinite(parsed_float):
                    return min(max(parsed_float, 0.0), _MAX_RETRY_WAIT_SECONDS)
            except ValueError:
                try:
                    retry_dt = parsedate_to_datetime(str(retry_after))
                    if retry_dt.tzinfo is None:
                        retry_dt = retry_dt.replace(tzinfo=timezone.utc)
                    delta = (retry_dt - datetime.now(timezone.utc)).total_seconds()
                    return min(max(delta, 0.0), _MAX_RETRY_WAIT_SECONDS)
                except (TypeError, ValueError):
                    pass

    return min(config.ALERT_EMAIL_RETRY_BACKOFF_SECONDS * (2**attempt), _MAX_RETRY_WAIT_SECONDS)


def _is_throttling_error(exc: Exception) -> bool:
    """Return True if the exception represents an ACS 429 TooManyRequests response."""
    status_code = getattr(exc, "status_code", None)
    if status_code == 429:
        return True
    response = getattr(exc, "response", None)
    return getattr(response, "status_code", None) == 429


def _parse_recipients(raw: str) -> list[str]:
    """Split a comma- or semicolon-delimited recipient string into deduplicated addresses."""
    seen: set[str] = set()
    recipients: list[str] = []
    for part in re.split(r"[,;]+", raw):
        addr = part.strip()
        if not addr:
            continue
        key = addr.lower()
        if key not in seen:
            seen.add(key)
            recipients.append(addr)
    return recipients


def send_alert_email(
    subject: str,
    html_body: str,
    *,
    before_retry: Callable[[], bool] | None = None,
) -> bool:
    """Send an HTML alert email via Azure Communication Services.

    Returns True on success, False otherwise (never raises). Callers should
    treat a False return as "email not sent" and continue — alarm evaluation
    must not be blocked by email delivery issues.

    Retries with backoff on ACS 429 (TooManyRequests) responses, since the ACS
    Email sandbox domain has a low, fixed per-minute/per-hour send quota that
    multiple alarms firing in the same evaluation cycle can easily exceed.
    If *before_retry* is provided, it is called before each retry attempt to
    renew/verify lease ownership; returning ``False`` aborts retrying cleanly.
    """
    if not config.ALERT_EMAIL_ENABLED:
        return False

    recipients = _parse_recipients(config.ALERT_EMAIL_TO)
    connection_string = get_acs_connection_string()
    if not connection_string or not recipients or not config.ALERT_EMAIL_FROM:
        log.warning("Alert email enabled but ACS connection string / ALERT_EMAIL_TO / ALERT_EMAIL_FROM not set")
        return False

    try:
        client = _get_email_client(connection_string)
        message = {
            "senderAddress": config.ALERT_EMAIL_FROM,
            "recipients": {"to": [{"address": addr} for addr in recipients]},
            "content": {"subject": subject, "html": html_body},
        }

        max_retries = config.ALERT_EMAIL_MAX_RETRIES
        for attempt in range(max_retries + 1):
            try:
                poller = client.begin_send(message)
                poller.result(timeout=_POLLER_TIMEOUT_SECONDS)
                if not poller.done():
                    log.error(
                        "Alert email send did not complete within %ss timeout (%s)",
                        _POLLER_TIMEOUT_SECONDS,
                        subject,
                    )
                    return False
                log.info("Alert email sent to %s: %s", ", ".join(recipients), subject)
                return True
            except Exception as exc:
                if _is_throttling_error(exc) and attempt < max_retries:
                    wait_seconds = _retry_after_seconds(exc, attempt)
                    log.warning(
                        "ACS throttled alert email (%s), retrying in %.1fs (attempt %d/%d): %s",
                        subject,
                        wait_seconds,
                        attempt + 1,
                        max_retries,
                        exc,
                    )
                    time.sleep(wait_seconds)
                    if before_retry is not None and not before_retry():
                        log.info("Aborting alert email retry (%s) — lease ownership lost", subject)
                        return False
                    continue
                raise
    except Exception as exc:
        log.error("Failed to send alert email (%s): %s", subject, exc, exc_info=True)
        return False

    return False
