# HL7 Core Reference Transformer

HL7v2 Core Reference (RISP → MPI) transformer — translates six coded PID fields (Sex, Title,
Language, Marital Status, Religion, Ethnicity) between code systems using the standalone
[`wrds_service`](../shared_libs/wrds_service) SOAP client, and forwards the (otherwise unchanged) message to the
shared MPI sender.

## Features

- **Message-type filter**: only processes ADT `A28`/`A31`/`A40` triggers (defence-in-depth; other
  message types pass through unmodified).
- **In-place field mutation**: parses the message once and mutates only the six target PID fields —
  everything else in the message (segments, field order, `MSH` values, custom segments, etc.) passes
  through byte-for-byte unchanged.
- **Single bulk WRDS lookup per message**: one `GetResultSet` call filtered on `FromSystem`/`ToSystem`
  (from `MSH-3.1`/`MSH-5.1`), retrieving `FromCode`/`type`/`ToCode` for the whole translation table;
  each field is then translated client-side with no further network calls.
- **Empty-value rules**: an empty/HL7-null source field is left untouched (no lookup performed); a
  looked-up field with no matching row, or an empty `ToCode`, is replaced with an empty value.

## Field Mapping

| Field (label) | `type` string | HL7 path (v2.5) | Replacement scope |
|---|---|---|---|
| Sex | `Sex` | `PID-8` | Whole field |
| Title | `Title` | `PID-5.5` | `XPN.5` sub-component only |
| Language | `Language` | `PID-15.1` | `CE.1` component only |
| Marital Status | `Marital Status` | `PID-16.1` | `CE.1` component only |
| Religion | `Religion` | `PID-17.1` | `CE.1` component only |
| Ethnicity | `Ethnicity` | `PID-22.1` | `CE.1` component only |

## Configuration

In addition to the standard transformer env vars (`INGRESS_QUEUE_NAME`, `INGRESS_SESSION_ID`,
`EGRESS_QUEUE_NAME`, `EGRESS_SESSION_ID`, `WORKFLOW_ID`, `MICROSERVICE_ID`, `SERVICE_BUS_CONNECTION_STRING`
or `SERVICE_BUS_NAMESPACE`, `HEALTH_CHECK_HOST`, `HEALTH_CHECK_PORT`), this transformer reads:

| Env var | Purpose | Default |
|---|---|---|
| `CODE_TRANSLATION_SOURCE` | Code translation backend: `wrds` (WRDS SOAP) or `lookup` (`lookup_service` HTTP via `lookup_client_lib`) | `wrds` |
| `LOOKUP_SERVICE_URL` | Base URL for `lookup_service` (required when `CODE_TRANSLATION_SOURCE=lookup`) | *(none)* |
| `LOOKUP_TABLE_NAME` | Table name in `lookup_service` (e.g. `risp_to_mpi_codes` or `wds_to_cdr_codes`; required when `CODE_TRANSLATION_SOURCE=lookup`) | *(none)* |
| `LOOKUP_SERVICE_AUDIENCE` | Optional Entra App ID URI for Managed Identity bearer tokens (leave unset locally) | *(none)* |
| `WRDS_ENDPOINT_URL` | WRDS SOAP POST endpoint (required when `CODE_TRANSLATION_SOURCE=wrds`) | *(none)* |
| `WRDS_TIMEOUT_SECONDS` | SOAP call timeout, in seconds | `30` |
| `WRDS_CLIENT_CERT_PATH` | Optional PEM client cert path for mTLS | *(none)* |
| `WRDS_LOOKUP_TABLE_NAME` | WRDS `LookupTable` name | `FioranoCodeTranslation` |
| `WRDS_FROM_SYSTEM` | Optional override for WRDS `FromSystem` (defaults to `MSH-3.1`) | *(none)* |
| `WRDS_TO_SYSTEM` | Optional override for WRDS `ToSystem` (defaults to `MSH-5.1`) | *(none)* |
| `TARGET_RECEIVING_APP` | Optional replacement value for `MSH-5.1` after WRDS translation | *(none)* |
| `TARGET_RECEIVING_FACILITY` | Optional replacement value for `MSH-6.1` after WRDS translation | *(none)* |
| `SUPPORTED_TRIGGER_EVENTS` | Comma-separated ADT trigger events to process (others pass through unchanged) | `A28,A31,A40` |
| `SUPPORTED_REFERENCE_TYPES` | Optional comma-separated subset of reference types to translate (`Sex`, `Title`, `Language`, `Marital Status`, `Religion`, `Ethnicity`). Unlisted fields keep their original message values untouched (e.g. `Sex,Title` for WDS → CDR). | *(all 6 types)* |

## Development

### Dependencies

- [uv](https://docs.astral.sh/uv/) - Python package and project manager
- macOS: `brew install uv`
- Other platforms: See [uv installation guide](https://docs.astral.sh/uv/getting-started/installation/)

### Build / checks

In the [hl7_core_reference_transformer](.) folder, to create a virtual environment and install project
dependencies:

```bash
uv sync
```

Run code quality checks and unit tests:

```bash
bash check.sh
```
