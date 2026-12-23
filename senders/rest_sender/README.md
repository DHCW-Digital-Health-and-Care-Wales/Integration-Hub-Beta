# rest_sender

Outbound HTTP/REST sender for Integration Hub. Supports consuming from either a Service Bus
**queue** (`INGRESS_QUEUE_NAME`) or a **topic subscription** (`INGRESS_TOPIC_NAME` +
`INGRESS_SUBSCRIPTION_NAME`), and delivers messages using a configurable delivery profile:

- **`fhir_async`** (default) — Promptly FHIR R4 `$process-message` asynchronous pattern
  (`POST` -> `202 Accepted` + status URL via `Content-Location` header or `statusUrl` JSON body
  field -> poll `GET` until `200` with either a bare `OperationOutcome` or Promptly's status
  wrapper `status` / `details.currentStage` / `details.operationOutcome`). Wrapper `status` of
  `VALIDATED` counts as delivered (Promptly has accepted it for integration). Once a `202` is
  received the bundle is **never re-POSTed**: Promptly treats every submission as a new message.
- **`cdr_hl7_b64`** — NHS Wales Apigee CDR HL7v2 ingestion (`POST` UTF-8 ER7 base64-encoded inside
  `{"message": {"data": "..."}}` -> synchronous `200 OK` Google Cloud Healthcare `Message` JSON).

## Authentication modes (`REST_AUTH_MODE`)

| Mode | Mechanism | Used by |
|---|---|---|
| `api_key` | `X-API-Key` header | Local mock / Promptly legacy |
| `oauth2` | OAuth 2.0 `client_credentials` (`client_id` + `client_secret` + `scope`) | Promptly FHIR |
| `oauth2_jwt_bearer` | RFC 7523 `jwt-bearer` client assertion signed with `RS512` + in-memory token cache | Apigee CDR |

## Outcome handling

| Result | Behaviour |
|---|---|
| `200`/`201` (CDR with non-empty `name`) or `200`/`202` -> `200` non-error OperationOutcome (FHIR) | Message completed |
| `202` -> poll returns wrapper `status` `VALIDATED` (any `currentStage`) | Message completed |
| `202` -> outcome unconfirmed (poll timeout, poll 5xx/network/auth failure, poll 404, no status URL) | Not resent; dead-lettered as `PromptlyUnconfirmed` with `traceId` + `statusUrl` for manual follow-up |
| `400`, `404`, `409`, `422`, any other 4xx, or error/fatal OperationOutcome | Not retried; message dead-lettered |
| `401` | OAuth2 modes: one retry with a fresh token; otherwise treated as `403` |
| `401` / `403` | `ALERT` logged, not retried; message abandoned (redrive after fixing credentials) |
| `429` | Retried after `Retry-After` (capped by `REST_MAX_RETRY_AFTER_SECONDS`) |
| `5xx`, network error, timeout (before the target accepts the message) | Exponential backoff up to `REST_MAX_ATTEMPTS`, then logged as failed and abandoned |
| Invalid payload (`fhir_async`: non-message Bundle; `cdr_hl7_b64`: missing `MSH\|`) | Dead-lettered without a request |

Safeguards: HTTPS is required (plain HTTP only with `REST_ALLOW_INSECURE_HTTP=true`, for local mocks);
redirects are never followed; FHIR status URLs must share the configured endpoint's origin; CDR logs
record only `x-request-id`, `name`, `messageType`, and `createTime` (never `data`, `patientIds`, or
`schematizedData`).

## Environment variables

Canonical `REST_*` names take precedence; legacy `FHIR_*` names are accepted as fallbacks.

| Variable | Default | Required | Description |
|---|---|---|---|
| `REST_SENDER_PROFILE` | `fhir_async` | No | `fhir_async` or `cdr_hl7_b64` |
| `REST_ENDPOINT_URL` | — | **Yes** | Target URL (e.g. `https://sit.api.nhs.wales/cdr/hl7v2/v0`) |
| `REST_AUTH_MODE` | `api_key` | No | `api_key`, `oauth2`, or `oauth2_jwt_bearer` |
| `REST_API_KEY` | — | `api_key` | Sent as `X-API-Key` |
| `REST_OAUTH_TOKEN_URL` | — | `oauth2*` | OAuth2 token endpoint URL |
| `REST_OAUTH_CLIENT_ID` / `REST_OAUTH_CLIENT_SECRET` / `REST_OAUTH_SCOPE` | — | `oauth2` | Client credentials |
| `REST_OAUTH_CONSUMER_KEY` / `REST_OAUTH_PRIVATE_KEY` | — | `oauth2_jwt_bearer` | Apigee consumer key and RSA private key PEM (PKCS#1 or PKCS#8) |
| `REST_TOKEN_DEFAULT_TTL_SECONDS` | `1800` | No | Fallback TTL if `expires_in` is absent/invalid |
| `REST_TOKEN_REFRESH_MARGIN_SECONDS` | `120` | No | Proactive refresh margin before token expiry |
| `REST_TIMEOUT_SECONDS` | `30` | No | Per-request timeout |
| `REST_MAX_ATTEMPTS` | `3` | No | Attempts per request for 429/5xx/network errors |
| `REST_BACKOFF_SECONDS` | `2` | No | Initial backoff (doubles each attempt) |
| `REST_MAX_RETRY_AFTER_SECONDS` | `60` | No | Cap on `Retry-After` waits |
| `REST_POLL_INTERVAL_SECONDS` / `REST_POLL_TIMEOUT_SECONDS` | `10` / `120` | No | `fhir_async` polling: minimum gap between polls (a `Retry-After` can lengthen but not shorten it; Promptly asks for ≥ 10 s) / total polling budget |
| `REST_ALLOW_INSECURE_HTTP` | `false` | No | Local development only |
| `INGRESS_QUEUE_NAME` | — | Either queue or topic+sub | Service Bus queue to consume from |
| `INGRESS_TOPIC_NAME` + `INGRESS_SUBSCRIPTION_NAME` | — | Either queue or topic+sub | Service Bus topic + subscription to consume from |
| `INGRESS_SESSION_ID` | — | **Yes** | Session ID (session-enabled ingress for lock auto-renewal) |
| `MAX_BATCH_SIZE` | `1` | No | Messages per receive |
| `SERVICE_BUS_CONNECTION_STRING` / `SERVICE_BUS_NAMESPACE` | — | One of | Local / Managed Identity |
| `WORKFLOW_ID`, `MICROSERVICE_ID`, `HEALTH_BOARD`, `PEER_SERVICE` | — | **Yes** | Observability identifiers |
| `HEALTH_CHECK_HOST`, `HEALTH_CHECK_PORT` | — | No | TCP health probe |

## Running tests and checks

```bash
uv run python -m unittest discover tests
bash check.sh
```
