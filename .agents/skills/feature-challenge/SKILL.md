---
name: feature-challenge
description: >-
  Critically evaluate a feature request or plan before writing code. Use BEFORE
  planning or implementing any new feature, service, sender, server, transformer,
  or library—especially when the user asks to create something new. Checks the
  existing codebase for reusable or configurable equivalents, proposes simpler or
  more efficient alternatives, checks security and clinical data boundaries, and
  advises on suitable libraries or frameworks.
---

# Feature Challenge (Think Before Building)

Do not blindly implement a requested design if a simpler, cleaner, or more
reusable approach exists. Before planning or writing code for a non-trivial
feature or new component, run this check and present your findings concisely.

## 1. Search for Existing Equivalents First

Inspect the codebase (`senders/`, `servers/`, `transformers/`, `shared_libs/`,
`message_processing/`, `dashboard/`) for components that already solve a similar
problem or share the same transport, protocol, or lifecycle (for example,
existing HTTP/REST/SOAP/FHIR senders in `senders/` or servers in `servers/`).

Ask:
- Does an existing service or library already do 70%+ of what is needed?
- Could small, backwards-compatible configuration changes (e.g. environment
  variables, a configurable adapter/strategy, or extracting shared behaviour into
  `shared_libs/`) support both the existing and new use cases without duplicating
  a service, Dockerfile, CI pipeline, and Terraform configuration?
- What is the coupling and operational trade-off of generalising vs. keeping them
  separate (e.g. shared blast radius, independent scaling, conditional sprawl)?

## 2. Challenge the Approach & Propose Better Alternatives

Step back from *what was asked* to the *underlying goal*:
- Is there a simpler or more efficient way to solve the problem (e.g. reusing
  Azure Service Bus topics/subscriptions/routing instead of adding another
  container, removing an unnecessary hop, or simplifying data flow)?
- Are there hidden edge cases, operational burdens, or maintainability risks in
  the requested approach?
- Propose 1–2 concrete alternatives when a meaningfully better path exists.

## 3. Security & Clinical Data Boundary Check

Before committing to a design, verify the security posture proportional to the
change:
- **Data classification (PHI / PII)**: Will this component handle NHS Wales
  clinical or patient-identifiable data (HL7 `PID`/`OBX`/`NTE`, XML/PROMS, FHIR)?
  If yes, ensure raw payloads are excluded from logs (`event_logger_lib`),
  traces (`otel_lib`), metrics, and HTTP/NACK error responses.
- **Trust boundary & identity**: What calls this component and what does it call?
  - Prefer Azure Managed Identity / RBAC over static keys or connection strings
    in cloud deployments.
  - Require explicit authentication and authorisation on any new HTTP/REST/SOAP
    or `dashboard/` route (plus CSRF protection on state-changing web routes).
  - Require verified TLS/mTLS in transit (never plan around `verify=False` or
    `COSMOS_DISABLE_SSL_VERIFY=true` outside `local/`).
- **Untrusted input & abuse surface**: How are hostile, malformed, or oversized
  inputs contained?
  - XML/SOAP parsing must use `defusedxml` or hardened parsers (no XXE / DTD).
  - SQL and Cosmos queries must be parameterised.
  - Inbound MLLP/HTTP servers must bound message size, read timeouts, and
    concurrency; outbound HTTP/TCP senders must not allow SSRF via untrusted URLs.

## 4. Advise on Libraries or Frameworks (Pragmatically)

Consider whether an established library or framework would eliminate custom
boilerplate or reduce risk (e.g. HTTP clients, retry/resilience, validation,
parsing, schema handling, or protocol support).
- Weigh suggestions against repo constraints: Python 3.13, `uv` lockfiles,
  `uv audit` and `bandit` security gates, container image size, and avoiding new
  dependencies for trivial logic.
- Prefer security-hardened libraries where relevant (e.g. `defusedxml` for
  untrusted XML) and only recommend a new dependency when it clearly outperforms
  stdlib or existing `shared_libs/` utilities.

## 5. Present a Clear Recommendation

Keep the response concise and opinionated—give a strong recommendation rather
than a passive menu:

1. **What already exists**: exact file/directory paths to similar components or
   patterns found in the repo.
2. **Extend existing vs. build new**: clear recommendation with concrete
   trade-offs.
3. **Security & data boundary**: PHI exposure, auth/identity, transport, and
   input-hardening requirements (one concise bullet when low-risk).
4. **Better alternatives / libraries**: only include when genuinely worthwhile.
5. **Proposed next step**: state what you recommend doing and wait for user
   confirmation before implementing if it differs from their original request.

## Guardrails

- **Be proportional**: for trivial fixes or tiny isolated changes, skip this
  check or limit it to a 1–2 sentence note.
- **Don't over-abstract**: extending an existing service is only better when the
  shared abstraction stays clean; avoid forcing unrelated responsibilities into
  one service just to avoid a new directory.
- **Stay grounded**: verify by reading real files in the repo rather than
  guessing what existing services do.
