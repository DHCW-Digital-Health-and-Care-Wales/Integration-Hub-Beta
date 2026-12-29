"""Shared HTTP client library for the NHS Wales Integration Hub ``lookup_service``."""

from lookup_client_lib.client import (
    DEFAULT_CACHE_MAX_ENTRIES,
    DEFAULT_CACHE_TTL_SECONDS,
    DEFAULT_MAX_RETRIES,
    DEFAULT_RETRY_BACKOFF_SECONDS,
    DEFAULT_TIMEOUT_SECONDS,
    HttpRequester,
    HttpResponse,
    LookupClient,
    LookupConfig,
    LookupKey,
    TokenCredential,
)
from lookup_client_lib.errors import (
    LookupBackendError,
    LookupClientError,
    LookupNotFoundError,
)

__all__ = [
    "DEFAULT_CACHE_MAX_ENTRIES",
    "DEFAULT_CACHE_TTL_SECONDS",
    "DEFAULT_MAX_RETRIES",
    "DEFAULT_RETRY_BACKOFF_SECONDS",
    "DEFAULT_TIMEOUT_SECONDS",
    "HttpRequester",
    "HttpResponse",
    "LookupBackendError",
    "LookupClient",
    "LookupClientError",
    "LookupConfig",
    "LookupKey",
    "LookupNotFoundError",
    "TokenCredential",
]
