---
name: security-review
description: >-
  Run a targeted security review of code, container, or Terraform changes in the
  NHS Wales Integration Hub. Use when reviewing PRs or diffs touching ingress
  servers (MLLP/REST/SOAP), outbound senders, HL7/XML/FHIR transformers, the
  Flask dashboard, SQL/Cosmos persistence, authentication/secrets, Dockerfiles,
  or companion Terraform, or whenever the user asks for a security review or
  threat check.
---

# Security Review — NHS Wales Integration Hub

Focused security review for a clinical integration platform routing live NHS Wales
patient data (HL7, XML, FHIR) across Azure Container Apps, Azure Service Bus,
Azure SQL, Cosmos DB, and the NOC Flask dashboard.

Mechanical scans (`bandit`, `uv audit`, `check-security-diff.py`) live in the
`pr-quality-gate` skill. This skill catches design, logic, and domain-specific
vulnerabilities that static linters miss.

## 1. Identify the Review Surface

Pin the diff being reviewed (branch vs `origin/main`, commit range, or working
tree) and list which security-sensitive surfaces are touched:

- **Ingress & web**: `servers/*`, `dashboard/`, `network_test_app/`
- **Parsers & transformers**: `transformers/*`, `shared_libs/hl7_*`, `shared_libs/field_utils_lib`
- **Outbound & persistence**: `senders/*`, `message_processing/*`, `dashboard/services/cosmos_store.py`
- **Cross-cutting & logging**: `shared_libs/event_logger_lib`, `shared_libs/otel_lib`, `shared_libs/message_bus_lib`
- **Containers, CI & IaC**: `**/Dockerfile*`, `pipeline-ado/**`, `local/**`, companion `Integration-Hub-Terraform/**`

Only apply checklist categories relevant to the touched files. Skip unrelated
categories rather than padding the report.

## 2. Security Checklist

### A. Clinical Data (PHI / PII) & UK GDPR / NHS Wales IG
- **No clinical payloads in logs, traces, or metrics**: HL7 patient segments
  (`PID`, `NK1`, `OBX`, `NTE`), XML/PROMS clinical bodies, and FHIR patient
  resources must not be logged via `event_logger_lib`, `logging`, `print`, or
  attached to `otel_lib` spans/attributes. Log safe metadata only (message
  control ID `MSH-10`, correlation ID, flow name, message type, counts).
- **Safe error responses**: HTTP 4xx/5xx responses, HL7 NACKs, and `dashboard/`
  API errors must not echo raw clinical payloads, stack traces, internal
  hostnames, or connection strings.
- **Retention & storage**: Persisted messages (`message_store_service`,
  `cosmos_store.py`) must only store intended fields with appropriate partition
  isolation and no unintended debug dumps to disk.

### B. Authentication, Authorisation & Web Security
- **Endpoint protection**: Every new or modified route in `dashboard/`,
  `servers/rest_server`, `servers/hl7_rest_server`, `servers/hl7_soap_server`,
  or lookup APIs has explicit authentication and authorisation checks (no
  accidental unauthenticated admin, replay, or network-test endpoints).
- **Identity over static secrets**: Cloud services prefer Azure Managed Identity
  / RBAC over static keys (`COSMOS_KEY` empty in cloud, Service Bus / SQL RBAC).
- **Flask / browser controls (`dashboard/`)**:
  - State-changing routes (`POST`/`PUT`/`PATCH`/`DELETE`) enforce CSRF protection
    and input validation.
  - Session cookies use `HttpOnly`, `Secure` (in non-local env), and `SameSite`.
  - No XSS sinks: reject unescaped `|safe`, `Markup(...)`, `.innerHTML`,
    `.outerHTML`, or `document.write` fed by dynamic/external data.

### C. Injection & Unsafe Parsing
- **XML / SOAP safety**: Untrusted XML (`hl7_soap_server`,
  `xml_fhir_proms_transformer`, `soap_sender*`) must use `defusedxml` or an
  explicitly hardened parser (DTD and external entity resolution disabled) to
  prevent XXE and entity-expansion (billion laughs) DoS.
- **SQL & Cosmos DB queries**: Parameterised queries only (`db_sender*`,
  `message_store_service`, `message_replay_job`, `cosmos_store.py`). Never build
  SQL or Cosmos SQL strings with f-strings, `%`, or `.format()` using message
  content or request parameters.
- **HL7 / MLLP framing & bounds**: Inbound servers enforce message size caps,
  read timeouts, and bounded buffers so malformed or oversized frames cannot
  exhaust memory or sockets.
- **Command & deserialisation safety**: No `subprocess(..., shell=True)`,
  `eval`, `exec`, `pickle.loads`, or unsafe `yaml.load` on untrusted data.

### D. Network, Transport & SSRF
- **TLS verification intact**: Never introduce `verify=False`, `ssl.CERT_NONE`,
  `check_hostname = False`, or `COSMOS_DISABLE_SSL_VERIFY=true` in production
  code or cloud config (local emulator use must remain strictly gated to `local/`).
- **SSRF prevention**: Outbound HTTP/SOAP/TCP targets (`senders/`,
  `network_test_app/`, `dashboard/` network test tools) must come from trusted
  configuration or a strict allowlist — never arbitrary user-supplied URLs or
  IPs/hostnames that can reach Azure IMDS (`169.254.169.254`) or internal VNet
  admin endpoints.
- **MLLP transport**: Flag any new plaintext MLLP listener/sender exposure
  outside trusted private VNet boundaries (see `docs/MLLP_ENCRYPTION_SPIKE.md`).

### E. Secrets, Dependencies, Containers & IaC
- **Zero secrets in repo**: No hardcoded keys, SAS tokens, Azure connection
  strings, client secrets, private keys, or committed `.env` files.
- **Suppression scrutiny**: Every newly added `# nosec`, `# noqa`, or CVE
  `--ignore` must have a concrete justification and not hide a real flaw.
- **Dockerfiles**: Match repo convention — `python:3.13-slim-bookworm`,
  `uv --native-tls sync --locked --no-dev`, non-root `USER appuser` (UID 5678),
  no `.env` or dev tooling copied into the final image, corporate certs only via
  `ca-certs`.
- **Companion Terraform (`Integration-Hub-Terraform`)**: Least-privilege Managed
  Identity role assignments, private ingress/VNet rules where required, minimum
  TLS 1.2+, secrets stored in Key Vault rather than plain Container App env vars.

## 3. Report Format

Report only grounded, concrete findings from the actual diff. Do not invent
hypothetical issues or restate linter output already caught by `pr-quality-gate`.

For each finding, state:
1. **Severity**: `Critical`, `High`, `Medium`, `Low`, or `Hardening`
2. **Location**: `file:line` (and symbol/route name)
3. **Issue & Attack Scenario**: What is wrong and how it could be abused or leak data
4. **Recommended Fix**: Smallest concrete code or config change to resolve it

If no issues are found in the checked categories, state clearly which categories
were checked and report **No security findings**.
