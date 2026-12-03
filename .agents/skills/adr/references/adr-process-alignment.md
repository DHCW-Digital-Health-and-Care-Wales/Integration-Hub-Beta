# DHCW ADR Process & Governance Alignment

Reference distilled from the DHCW **Architecture Decision Record Process** (approved by DHCW TDA on 13/06/2025) and **TDAG Terms of Reference**. Use this reference when populating **Section 2 (Constraints)**, **Section 9 (Architecture Decisions)**, and preparing an ADO for TDAG/TDA review.

## 1. How the ADO and ADR Process Connect

- **Governance Review**: DHCW's **Technical Design Assurance Group (TDAG)** reviews and approves Architecture Design Overviews (ADOs), Architecture Decision Records (ADRs), and variances to agreed architecture, principles, and standards, escalating to the **Technical Design Authority (TDA)** or **WIAG** where required.
- **Compliance & Enforcement**: Architectural designs and proposals (including ADOs) submitted to TDA/TDAG **must align with `Accepted` ADRs**. TDA and TDAG have the authority to challenge or reject submissions that do not comply with, or adequately justify deviations from, `Accepted` ADRs.
- **Identifying New ADRs in Section 9.1**: While drafting an ADO, evaluate each significant technical choice against the DHCW definition of "Architecture" below and record required ADRs in **Section 9.1 New ADRs**.

---

## 2. What Warrants an ADR?

### Definition of Architecture (In Scope for ADRs)

Decisions that shape how systems are designed, built, and evolve over time, impacting:
1. **System Structure**: Organisation and interaction of components, services, or modules.
2. **Technical Standards**: Selection of technologies, frameworks, platforms, languages, and tools.
3. **Integration and Interfaces**: APIs, data formats, protocols, and integration patterns.
4. **Quality Attributes**: Performance, scalability, security, reliability, maintainability, accessibility.
5. **Cross-cutting Concerns**: Logging, monitoring, error handling, authentication, authorisation.
6. **Infrastructure and Deployment**: Hosting, cloud platforms, deployment strategies, operational models.
7. **Data Architecture**: Data structuring, storage, access, sharing, and governance.
8. **Financial Impact**: Significant licensing, infrastructure, development, training, or ongoing operational costs.

### What is NOT Architecture (No ADR Needed)

- Project management / administrative choices (sprint planning, team schedules).
- Minor implementation details (variable naming, formatting, localised refactoring not affecting interfaces/patterns).
- Routine operations following established standards without deviation.
- Minor UI/UX details without broader accessibility or technical implications.
- Explicitly temporary workarounds, short-lived experiments, or PoCs not intended for long-term adoption.
- Purely operational/business workflow decisions without technical system changes.
- Trivial one-off expenses that set no precedent.

### Litmus Test (When in Doubt)

An ADR is likely warranted if the answer to **most** of these is **yes**:
- Will this decision constrain or enable future technical choices?
- Will understanding "why" this decision was made be valuable to future teams?
- Does this decision require coordination across multiple teams or systems?
- Are there significant trade-offs, costs, or risks involved?
- Does this decision involve substantial financial commitment or ongoing costs?

---

## 3. Decision Levels & Review Process

When classifying new ADRs in ADO Section 9.1, assess **scope**, **impact**, **reversibility** (how easily stopped/undone), and **isolatability** (can it run in parallel without interference). Harder-to-reverse or harder-to-isolate decisions warrant a higher level.

| Level | Category | Scope & Characteristics | Review Mechanism & TDG Size | Default Timeframe | Approval & Notification | Escalation Path |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| **Level 1** | Project-Specific | Single project or tightly related components; easily reversible & isolatable. | PR peer review in `architecture-internal` (no TDG). | 1 week | Merge on consensus (or end of window with no major objections). Reported below the line to TDAG for info. | TDAG |
| **Level 2** | Cross-Project / Team | Multiple projects/teams; shared services or internal APIs consumed by several teams. | Flag to TDAG; form **TDG** with **≥ 2 reviewers + proposer** (min 3). | 2 weeks | TDG consensus automatically accepted by governance. Reported to TDAG for info. | TDAG |
| **Level 3** | Organisation-Wide | All projects/teams or org-wide landscape; harder to reverse/isolate (e.g., mandated languages, org security patterns). | Flag to TDAG; form **TDG** with **5 members (including proposer)**. | 2 weeks | TDG consensus automatically accepted. Reported to TDAG and TDA (below the line) for info. | TDAG |
| **Level 4** | Major / Significant | Strategic, high-risk/cost, or national-level impact (e.g., major cloud platform, core infrastructure, national interoperability/data standards). | Flag **directly to TDA** (bypasses TDAG for formation); form **TDG** with **5 members (including proposer)**. | 2 weeks | TDG consensus automatically accepted. Outcomes shared with TDAG for info. | TDA |

### ADR Lifecycle Statuses

`Proposed` → `Under Review` → `Accepted` (later `Superseded` or `Deprecated`) or `Rejected`.

### ADR Quality & Approval Criteria

Any ADR referenced or spun out from an ADO should satisfy:
1. **Clear Problem Articulation** (Summary & Drivers)
2. **Exploration of Alternatives** (factual Options considered)
3. **Documented Rationale and Trade-offs** (Options Analysis & Recommendation, pros/cons/consequences)
4. **Documented Involvement** (Proposer, Authors, Stakeholders/Reviewers in metadata)
5. **Financial Implications** (direct & indirect initial, ongoing, licensing, training, savings/avoidance — for Integration Hub Azure decisions, use the `azure-cost-assessment` skill to price UK South / UK West GBP run-rate across persistent environments, marginal vs dedicated cost, and engineering TCO)
6. **Stakeholder Engagement** (feedback sought & incorporated, or rationale if not)
7. **Sufficient Context and Linkages** (related ADRs, GitHub issues, ADOs, standards)
8. **Completeness and Clarity** (adheres to the approved DHCW ADR template and naming conventions: descriptive Title Case title without acronyms, kebab-case folder with `index.md` and `README.md -> index.md` symlink)

---

## 4. Repositories, Sensitivity & Public Publication Rules

Apply these DHCW information security rules to both ADRs and ADOs:

### Repository Split
- **Internal Repository (`architecture-internal`)**: Default home for all active development, GitHub Issues, PRs, discussions, and reviews (unless highly sensitive).
- **Public Repository (`architecture`)**: Read-only public mirror synchronised **only** for files explicitly listed in `sync-public.toml`.

### Public Publication Gate
Moving a document from internal to public requires:
1. Proposer requests public publication.
2. **TDAG** reviews suitability and agrees on a recommendation.
3. **CPTO** and **CISO** both review; **CISO holds final approval**.
4. Added to `sync-public.toml` for automated sync.

### Never Publish Publicly
Do **not** include the following in public-facing documents:
- Specific IP addresses or internal server/host names.
- Passwords, secrets, tokens, or API keys.
- Internal network topology details that aid attackers.
- Details of security/protection systems (e.g., firewall configurations).
- Unannounced commercial or strategic information.
- Personal data or specific staff names (unless explicitly agreed).
- Anything else helpful to someone with malicious intent.

*(Consider separating sensitive operational details from the architectural overview/decision so the core architecture can still be shared safely.)*

### Highly Sensitive Content
If content could reveal vulnerabilities or disclose critical infrastructure:
- **Never store in ANY Git repository** (not even `architecture-internal`).
- Request private process approval from **TDAG** (Level 2–3) or **TDA** (Level 4).
- Conduct discussions in a restricted forum and store the full document in a TDA/TDAG-designated secure, access-controlled location.
- Optionally create a non-sensitive **placeholder/summary** in `architecture-internal` (if approved by TDA/TDAG with security/IG stakeholders) indicating status and restricted storage location.

---

## 5. Key Governance Roles

- **Proposer / Author**: Initiates and drafts the ADO/ADR; ensures quality criteria, stakeholder engagement, and metadata accuracy.
- **Stakeholders / Reviewers**: Domain peers, security, operations, engineering, clinical, and business reviewers.
- **TDG Chair & Members**: Volunteers with domain expertise collaborating to reach consensus on Level 2–4 ADRs.
- **TDAG**: Assures ADOs/ADRs, approves variances, forms Level 2–3 TDGs, handles Level 1–3 escalations, recommends public publication.
- **TDA**: Owns Enterprise Architecture strategy, forms Level 4 TDGs, handles Level 4 escalations, provides ultimate governance oversight.
- **ADR Steward**: Maintains repository structure, templates, naming compliance, and lifecycle health.
