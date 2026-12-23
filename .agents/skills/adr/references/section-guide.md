# Section-by-Section Authoring Guide

This guide explains how to populate each section of the DHCW **Architecture Design Overview (ADO)** template (v1.2, based on arc42). Always **delete every `> **Please delete guide text before submission**` blockquote** before submitting to TDAG or TDA.

## Document Header & Details

- **Title (`# Architecture Design Overview: {Programme/Project Name}`)**: Replace `{Programme/Project Name}` with the clear, full programme, platform, or product name (avoid unexplained acronyms).
- **Document author**: Primary architect/author (avoid personal data/names if preparing a public-facing version unless explicitly agreed).
- **Document version**: Semantic or incremental version matching the latest row in Revision History (e.g., `v0.1` for draft, `v1.0` for approved baseline).
- **Status**: Must be either `Draft` or `Approved`.
- **Approved by**: Approving body or role (e.g., `DHCW TDAG`, `DHCW TDA`, or `Pending` while `Draft`).
- **Date approved**: Approval date once approved, or `Pending` / `N/A` while `Draft`.
- **Review date**: Next scheduled review date in `yyyy/mm/dd` format (note slashes match the v1.2 template field).
- **Template version**: Keep `1.2` unchanged unless migrating to a newer official DHCW template.
- **Revision History**: Chronological log using `yyyy-mm-dd` dates, version (`v0.1`, `v0.2`, ...), author, and concise summary of changes.
- **Approval/Scrutiny History**: Track every governance touchpoint (e.g., `TDAG`, `TDA`, `WIAG`, `Cyber Security`, `Information Governance`) with date (`yyyy-mm-dd`) and exact outcome from `{Draft / Approved / Approved with caveats / Not Approved}`.

---

## 1. Introduction and Goals

Summarize the business problem, clinical/operational drivers, and why this architecture is needed.

- **1.1 Requirements Overview**: Summarize essential functional requirements, core capabilities, and links to source specifications (e.g., SRS, user needs, procurement specs). Keep it high-level—avoid copying full backlogs.
- **1.2 Quality Goals**: List the top 3–5 prioritized non-functional quality goals (e.g., clinical safety, availability, security, interoperability, accessibility, performance) with measurable targets. Less critical quality requirements belong in Section 10.
- **1.3 Stakeholders**: Populate the table (`Role/Name | Contact | Expectations`) covering clinical, operational, engineering, security, information governance, and assurance stakeholders (including TDAG/TDA where relevant).

## 2. Architecture Constraints

Capture technical, organisational, commercial, legal, and clinical constraints that limit design freedom, such as:
- Mandatory NHS Wales / DHCW principles, standards, and `Accepted` ADRs.
- Cloud/hosting policies, network boundaries, procurement/licensing constraints, or legacy interoperability requirements.
- Clinical safety (DCB0129/DCB0160), Welsh Language Standards, accessibility (WCAG), GDPR/IG, and timeline or budget constraints.

## 3. Context and Scope

Delimit the system boundary from external users and neighbouring systems.

- **3.1 Business Context**: Domain-level view of human actors (clinicians, patients, admins) and external business/clinical systems, detailing domain inputs and outputs across the boundary.
- **3.2 Technical Context**: Technical channels, protocols, data formats, and transport mechanisms (e.g., HL7 FHIR over HTTPS/TLS 1.3, OAuth2/OIDC, event bus, SFTP, API Gateway) mapped to the external interfaces in 3.1.

## 4. Solution Strategy

Provide a concise executive summary of the fundamental architectural decisions shaping the system:
- Key technology and platform selections.
- Top-level decomposition and architectural/design patterns (e.g., modular monolith, event-driven microservices, COTS/SaaS integration).
- How the architecture achieves the top quality goals from Section 1.2.
- Relevant organisational or delivery decisions (e.g., build vs. buy, third-party responsibilities, phased rollout).

## 5. Building Block View

Mandatory static decomposition of the system ("the floor plan") showing components and dependencies.

- **5.1 C4 Level 1 View (System Context)**: Show the system as a single box surrounded by its users/personas and external systems with labelled relationships. Accompany the diagram with a concise table or list describing each actor and external system.
- **5.2 C4 Level 2 View (Container View)**: Zoom into the system to show deployable/runnable containers (web apps, APIs, workers, databases, message brokers, identity providers) with technology choices and protocols. Explain each container's responsibility.

> **Diagram tip**: When authoring in Markdown/GitHub, prefer Mermaid diagrams with `accTitle:` and `accDescr:` accessibility metadata (matching DHCW repository conventions), or embed clear versioned diagrams alongside a text summary.

## 6. Runtime View

Document a **representative selection** of architecturally significant dynamic scenarios (not every CRUD flow):
- Core end-to-end clinical or business workflows.
- Critical external interface interactions (e.g., national demographics/MPI lookup, authentication flow).
- Operational lifecycle flows (startup, deployment/cutover, failover, batch/sync jobs).
- Error, timeout, retry, and exception-handling scenarios.

Sequence diagrams paired with brief step-by-step commentary work best here. *(Note: the upstream v1.2 template guide text has a minor typo `> representative selection`; delete the entire guide text block before submission.)*

## 7. Deployment view

*(Preserve exact template heading capitalisation: `## 7. Deployment view`.)*

Document:
- Environments (e.g., Development, Test/Staging, Pre-Production, Production, DR) and regions/landing zones.
- Infrastructure topology (compute, storage, networking, ingress/egress, managed services) sufficient to show how Section 5 building blocks map to runtime infrastructure.
- **Azure sizing & cost posture** *(Integration Hub Azure deployments)*: Summarise SKU/profile choices and marginal vs dedicated cost impact across environments (GBP, UK South / UK West) using the `azure-cost-assessment` skill so reviewers can see the whole-estate run-rate implications of the topology.
- **Sensitivity check**: Never include specific private IP addresses, internal server hostnames, firewall internals, or secrets in documents that may be published publicly (see [adr-process-alignment.md](./adr-process-alignment.md)).

## 8. Crosscutting Concepts

Capture principles, patterns, and rules that span multiple building blocks:

- **8.1 Design Patterns**: Domain modelling, API design standards, integration/messaging patterns, error handling, idempotency, configuration management.
- **8.2 Security**: Authentication, authorisation (RBAC/ABAC), encryption in transit and at rest, secrets management, threat model highlights, audit logging, vulnerability management.
- **8.3 Scalability**: Expected load profiles, peak demand, horizontal/vertical scaling strategy, caching, rate limiting, capacity planning.
- **8.4 Resilience**: High availability, RTO/RPO targets, backup/restore, graceful degradation, circuit breakers, disaster recovery testing.
- **8.5 Observability**: Structured logging, metrics, distributed tracing, health checks, alerting/SLOs, dashboards, clinical/security audit trails.
- **8.6 Regulatory & Compliance**: Clinical safety (DCB0129/DCB0160), UK GDPR / Data Protection / DPIA, NHS Wales IG & Cyber standards, Welsh Language Standards, WCAG 2.2 AA accessibility, records retention.

## 9. Architecture Decisions

Document important, expensive, large-scale, or risky architectural decisions and their rationales. Avoid duplicating Section 4—reference it for high-level strategy and use Section 9 to link to formal ADRs and track decision evolution.

- **Compliance with `Accepted` ADRs**: Explicitly note alignment with relevant DHCW `Accepted` ADRs and document rationale/mitigations for any proposed deviations (TDAG/TDA can challenge or reject unjustified deviations).
- **9.1 New ADRs**: List every new or updated ADR required by this design in the table (`ID | Impact`). Include the ADR title/identifier (note DHCW ADR naming conventions use descriptive Title Case names / kebab-case folders rather than sequential numbers when working in `architecture-internal`), recommended **Decision Level (1–4)**, current status, and architectural/financial/governance impact. For Integration Hub Azure service, SKU, datastore, or scaling decisions, ground the financial impact using the `azure-cost-assessment` skill (per-env monthly & whole-estate annual GBP, marginal vs dedicated cost, and engineering TCO).
- **9.2 Design History**: Chronological log (`Date | Impact | Rationale`) recording significant design pivots, TDAG/TDA review caveats addressed, and major trade-off decisions made as the design evolved.

See [adr-process-alignment.md](./adr-process-alignment.md) for the full DHCW ADR criteria, Decision Levels, and TDG/TDAG/TDA workflow.

## 10. Quality Requirements

Expand on Section 1.2 with a **quality tree** and concrete, testable **quality scenarios** (stimulus, source, environment, artifact, response, measurable response metric). Include lower-priority quality requirements here so they remain documented without crowding Section 1.2.

## 11. Risks and Technical Debt

> **Template v1.2 note**: In the upstream v1.2 template, Section 11's blockquote guide text accidentally duplicates Section 3's Context and Scope text. Delete that guide text block before submission and populate Section 11 strictly with **Risks** and **Technical Debt**.

- **11.1 Risks**: Populate (`ID | Impact | Mitigation / Plan | Owner`) using `Low`, `Medium`, or `High` for Impact. Cover technical, architectural, integration, security, vendor, operational, and delivery risks. Note any risks that require escalation to TDAG.
- **11.2 Technical Debt**: Populate (`ID | Impact | Mitigation / Plan | Owner`) using `Low`, `Medium`, or `High` for Impact. Distinguish deliberate, managed compromises (with clear repayment/revisit triggers and rationale) from inherited/legacy constraints, aligning with DHCW's Technical Debt approach.

## 12. Glossary

Populate (`Term | Definition`) alphabetically with domain, clinical, NHS Wales/DHCW governance (e.g., DHCW, TDA, TDAG, TDG, WIAG, ADR), and technical terms or acronyms used in the document so any reviewer can read the ADO unambiguously.
