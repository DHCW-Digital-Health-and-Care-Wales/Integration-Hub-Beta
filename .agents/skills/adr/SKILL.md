---
name: adr
description: >-
  ONLY use when the user explicitly invokes the `adr` skill by name (e.g.
  `/adr` or "use the adr skill"). Do not activate automatically. Guides
  creating, updating, reviewing, or preparing a Digital Health and Care Wales
  (DHCW / NHS Wales) Architecture Design Overview (ADO) from the official v1.2
  template, and aligning design decisions with the DHCW Architecture Decision
  Record (ADR) governance process for TDAG and TDA submission.
disable-model-invocation: true
---

# DHCW Architecture Design Overview (ADO) & ADR Governance Skill

This skill guides authoring, reviewing, and validating a DHCW **Architecture Design Overview** (`Template version: 1.2`) aligned with the DHCW **Architecture Decision Record (ADR) Process** (approved by TDA on 13/06/2025).

## Bundled Resources

- Official v1.2 template: [architecture-design-overview-template.md](./resources/architecture-design-overview-template.md)
- Section-by-section authoring guide: [section-guide.md](./references/section-guide.md)
- DHCW ADR process & governance alignment: [adr-process-alignment.md](./references/adr-process-alignment.md)
- Validation helper script: [validate_ado.py](./scripts/validate_ado.py)

---

## Workflow

### 1. Sensitivity & Repository Check

Before drafting or committing any content, classify its sensitivity per DHCW rules (see [adr-process-alignment.md](./references/adr-process-alignment.md#4-repositories-sensitivity--public-publication-rules)):

- **Default (Internal)**: Active authoring and review happen in `architecture-internal` (not the read-only public `architecture` mirror).
- **Public candidate**: Never include private IPs, internal hostnames, secrets/API keys, firewall/security internals, unannounced commercial/strategic details, or unagreed personal data/staff names. Public publication requires TDAG recommendation plus CPTO & CISO review (CISO has final approval) and listing in `sync-public.toml`.
- **Highly sensitive** (vulnerabilities, critical infrastructure disclosure): **Do NOT store in any Git repository.** Follow the private TDAG/TDA process using restricted forums and secure storage, with an optional non-sensitive placeholder if approved.

### 2. Gather Context & Check Existing Accepted ADRs

Collect the programme/project inputs needed to avoid inventing facts:
- Programme/project name, author(s), stakeholders, business goals, and key requirements.
- Technical, clinical, legal, regulatory, and organisational constraints.
- External actors/systems, protocols, C4 Level 1 & Level 2 architecture, runtime flows, and deployment environments.
- Quality goals, cross-cutting approaches, expected workload sizing/Azure cost drivers (consult the `azure-cost-assessment` skill for Integration Hub Azure services), risks, and technical debt.
- **Compliance check**: Identify relevant DHCW `Accepted` ADRs. Any design submitted to TDAG/TDA must comply with `Accepted` ADRs or explicitly document and justify deviations.

Ask concise clarifying questions if critical architectural details are missing rather than fabricating them.

### 3. Scaffold from the Official Template

Copy [architecture-design-overview-template.md](./resources/architecture-design-overview-template.md) as the starting structure:
- Replace `{Programme/Project Name}` in the H1 heading.
- Preserve `**Template version**: 1.2` and the exact 12-section heading hierarchy (`## 1. Introduction and Goals` through `## 12. Glossary`, including `## 7. Deployment view`).
- Set `**Status**` to `Draft` while authoring (`Approved` only after formal governance approval), and keep `Revision History` and `Approval/Scrutiny History` up to date.

### 4. Populate All 12 Sections

Read [section-guide.md](./references/section-guide.md) and complete every section concisely and accurately:
- **Sections 1–4**: Business goals, top 3–5 quality goals, stakeholders, constraints, business/technical context, and solution strategy.
- **Sections 5–7**: Mandatory Building Block View (`5.1 C4 Level 1 View`, `5.2 C4 Level 2 View`—use Mermaid diagrams with `accTitle` and `accDescr` where helpful), representative Runtime View scenarios, and Deployment view across relevant environments.
- **Section 8**: Crosscutting Concepts across all six subsections (`8.1 Design Patterns` through `8.6 Regulatory & Compliance`).
- **Sections 10–12**: Quality tree & testable scenarios (10), Risks (`11.1`) and Technical Debt (`11.2`) with `Low` / `Medium` / `High` impact, mitigation plan, and owner (note: ignore the upstream v1.2 copy-paste error in Section 11's guide text), and alphabetical Glossary (12).

### 5. Align Section 9 with the DHCW ADR Process

Read [adr-process-alignment.md](./references/adr-process-alignment.md) to complete **Section 9 (Architecture Decisions)**:
- Reference Section 4 for high-level strategy to avoid duplication.
- Explicitly confirm compliance with relevant `Accepted` ADRs and justify any variances.
- For every significant decision in the design, test it against the DHCW **Definition of Architecture** and **When to Create an ADR** criteria.
- Record every new or updated ADR needed in **9.1 New ADRs**, specifying:
  - Clear ADR identifier/title (following DHCW Title Case / no-acronym naming conventions where applicable),
  - Recommended **Decision Level (1–4)** based on scope, impact, reversibility, and isolatability,
  - Expected governance path (`Level 1`: 1-week PR peer review → TDAG info; `Level 2`: TDAG + TDG ≥ 3 [2 reviewers + proposer], 2 weeks; `Level 3`: TDAG + TDG of 5, 2 weeks → TDAG & TDA info; `Level 4`: direct to TDA + TDG of 5, 2 weeks → TDAG info),
  - Architectural, operational, and financial impact (for Integration Hub Azure choices — new services, SKUs, datastores, Private Endpoints, scaling, or telemetry volume — quantify GBP per-environment monthly & whole-estate annual impact, marginal vs dedicated cost, and engineering TCO using the `azure-cost-assessment` skill).
- Record major design changes and TDAG/TDA scrutiny outcomes in **9.2 Design History**.

### 6. Clean Up & Validate Before Submission

Before submitting to TDAG or TDA (or handing back a completed draft):
1. **Delete all guide text blockquotes** (`> **Please delete guide text before submission**` and their body lines) from Sections 1–11.
2. Ensure no template placeholders (`...`, `{Programme/Project Name}`, `{ Draft | Approved }`, `{Low / Medium / High}`, `yyyy-mm-dd`, `yyyy/mm/dd`, `#####`, `####`) remain.
3. Run the validation script from the skill directory (or with its full path):

```bash
# For a work-in-progress draft (checks structure, metadata, and sensitivity warnings)
python3 scripts/validate_ado.py <path-to-ado.md>

# For TDAG/TDA submission readiness (strict: fails if guide text or placeholders remain)
python3 scripts/validate_ado.py <path-to-ado.md> --submission
```

Fix every reported error and review all warnings before concluding.
