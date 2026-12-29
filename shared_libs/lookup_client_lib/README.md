# lookup_client_lib

Shared thread-safe HTTP client for the NHS Wales Integration Hub `lookup_service`
(`GET /api/v1/lookup/{table}`).

## Features

- **Connection pooling & retries (`urllib3`)**: uses `urllib3.PoolManager` (honouring the OS CA trust
  store updated by `update-ca-certificates`) with exponential backoff retries on `429`, `502`, `503`,
  `504` and transient connect/read errors; never retries `404`.
- **Optional Entra ID bearer authentication**: when `LOOKUP_SERVICE_AUDIENCE` is set, acquires and
  caches bearer tokens via `azure-identity` (`DefaultAzureCredential`) for `{audience}/.default`,
  refreshing 60 seconds before expiry. On an unexpected `401` from a cached token, closes and
  recreates owned credentials (or calls `credential_factory`) so any in-process MSAL/Managed
  Identity cache is cleared before retrying once (an injected caching credential without a factory,
  or Azure's external Managed Identity endpoint cache, may still return the same unexpired token,
  in which case the duplicate request is skipped). When unset, sends no `Authorization` header
  (local Docker Compose / unauthenticated DEV trial).
- **No key/token logging**: tokens, keys, and values are never logged — including `urllib3` retry
  warnings, whose `/api/v1/lookup/...` query strings are automatically redacted.
- **Single & composite keys**: supports single `str`, positional `Sequence[str]`, and named
  `Mapping[str, str]` keys, plus `get()` (default value column) and `get_values()` (all columns).
- **Optional TTL micro-cache**: off by default (`LOOKUP_CLIENT_CACHE_TTL_SECONDS=0`) so table edits
  take effect immediately; configurable with bounded LRU eviction when needed.

## Usage

```python
from lookup_client_lib import LookupClient, LookupNotFoundError, LookupBackendError

client = LookupClient.from_env()

# Single key
hb = client.get("health_board_mapping", "224")

# Named composite key
gender = client.get("pims_to_mpi_codes", {"code_type": "gender", "pims_code": "F"})

# Positional composite key
gender = client.get("pims_to_mpi_codes", ["gender", "F"])

# Default on 404 (backend/auth errors still raise LookupBackendError)
ward = client.get("ward_map", "999", default="UNKNOWN")

# All value columns
row = client.get_values("ward_details", "W1")
```

## Environment Variables

| Variable | Default | Description |
|---|---|---|
| `LOOKUP_SERVICE_URL` | *(required on lookup)* | Base URL of `lookup_service` |
| `LOOKUP_SERVICE_AUDIENCE` | *(unset)* | Entra App ID URI (e.g. `api://<client-id>` or verified tenant domain URI) |
| `LOOKUP_SERVICE_TIMEOUT_SECONDS` | `2.0` | Per-request timeout in seconds |
| `LOOKUP_SERVICE_MAX_RETRIES` | `3` | Retry count on transient failures |
| `LOOKUP_SERVICE_RETRY_BACKOFF_SECONDS` | `0.5` | Exponential backoff factor |
| `LOOKUP_CLIENT_CACHE_TTL_SECONDS` | `0` | Optional client micro-cache TTL in seconds (`0` disables) |
| `LOOKUP_CLIENT_CACHE_MAX_ENTRIES` | `1000` | Maximum cached entries when micro-cache is enabled |

## Local Checks

```bash
bash check.sh
```
