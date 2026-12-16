---
name: azure-cost-assessment
description: >-
  Evaluate Azure run-rate cost and total cost of ownership (GBP, UK South / UK West)
  when designing new integration flows, choosing Azure services or SKUs, writing
  ADRs or evaluation spikes, or changing Container App scaling and telemetry patterns.
---

# Azure Cost Assessment — NHS Wales Integration Hub

Use this skill whenever an architectural decision introduces, replaces, or materially scales Azure resources — especially when designing a new integration flow, comparing Azure services in a spike/ADR, splitting services into new Container Apps, or changing logging/lookup patterns.

The goal is **grounded, marginal cost thinking** in GBP across the real NHS Wales Integration Hub estate, not rough cloud guesses.

---

## 1. Ground Rules (Facts, Not Guesses)

1. **Always price in GBP for UK South (`uksouth`)**, plus **UK West (`ukwest`)** for DR.
2. **Use primary pricing sources only:** query the public Azure Retail Prices API (`https://prices.azure.com/api/retail/prices`, filtered by `armRegionName eq 'uksouth'` and `currencyCode=GBP`) or official Azure pricing documentation. Never invent or recall prices from memory.
3. **Inspect actual Terraform SKUs first:** check the companion `Integration-Hub-Terraform` repo (`environments/app-platform-*.tfvars`, `components/app-platform/`) to see what is already provisioned and shared before pricing anything as net-new.
4. **Separate assumptions from facts:** state the pricing lookup date, expected daily/peak message volume, payload size, replica counts, and retention period. For usage-based services (Cosmos RUs, Log Analytics GB, Service Bus Standard ops), show a **Low / Expected / High** sensitivity range.
5. **Prompt to verify live telemetry on changes to existing workloads:** when evaluating a migration or optimisation of an existing service, name the exact Azure Monitor / Cost Management metric to pull (e.g. Cosmos `TotalRequestUnits`, Log Analytics GB/day, ACA node count) before committing.

---

## 2. Integration Hub Cost Model (Marginal vs Dedicated)

Always distinguish **marginal cost** (reusing existing headroom) from **dedicated cost** (provisioning new fixed-billing resources or crossing a capacity boundary).

### A. Multi-Environment Multiplier
Every fixed-cost decision multiplies across the estate:

| Tier | Environments | Region | Typical Cost Profile |
|---|---|---|---|
| Non-Prod (4) | `DEV`, `DTE`, `TST`, `UAT` | UK South | Lower SKUs (e.g. Service Bus Standard), scale-to-zero candidates |
| Prod-Tier (2) | `PPD`, `PRD` | UK South | Premium SKUs, Private Endpoints, zone redundancy (`PRD`) |
| DR (1) | `DR` | UK West | Mirror of `PRD` |
| Ephemeral | `LOAD` | UK South | Created and destroyed per performance test run |

Always report **per-environment monthly cost (Non-Prod vs Prod-tier)** AND **whole-estate annual cost (GBP/year)** across all applicable persistent environments (typically 7).

### B. Azure Container Apps (Dedicated Workload Profiles)
- Environments run on **Dedicated workload profiles** (e.g. `D4`: 4 vCPU / 16 GiB per node, configured in `environments/app-platform-*.tfvars`).
- **Nodes are billed, not individual containers.** Small RAM tweaks inside a fixed 0.5 GiB replica save £0.
- Adding a new always-on Container App (typically 0.25 vCPU / 0.5 GiB per replica) has **£0 marginal compute cost only while existing nodes have both allocatable vCPU and memory headroom**; once cumulative CPU or memory reservations cross a node boundary, it adds another full billed node across every environment where the flow runs.
- **Cost levers to check first:**
  1. Can the flow reuse an existing generic server or sender (`servers/hl7_server`, `servers/rest_server`, shared senders) instead of deploying a bespoke always-on Container App?
  2. Can Service Bus consumers use KEDA queue/subscription **scale-to-zero** in non-prod environments (`min_replicas = 0` + `sb_consumer_scale_rules`)?

### C. Azure Service Bus
- **Premium (`PPD`, `PRD`, `DR`, `LOAD`):** billed at a fixed hourly rate per Messaging Unit (MU, currently 1 MU in PRD). Adding queues, topics, or subscriptions on an **existing** Premium namespace is **£0 marginal cost** (within entity/MU limits), whereas adding a **new Premium namespace** or scaling Messaging Units is a significant fixed cost across environments and requires strong justification (isolation, throughput ceiling, or compliance).
- **Standard (lower envs: `DEV`, `DTE`, `TST`, `UAT`):** billed via a subscription-level base charge (covering the included operations tier) plus metered operations and brokered connections. Additional traffic through new entities can incur usage charges, while an extra Standard namespace in the same subscription does not add a second base charge — estimate Standard operation/connection usage separately and still prefer reusing existing namespaces to avoid operational overhead.

### D. Datastores & Reference Lookups
- **Cosmos DB Serverless** (used by `dashboard` and `lookup_service`): near-£0 idle cost, billed per RU + storage. Very cheap for point reads and preloaded lookup snapshots (`preload: true` in `lookup_service`), but watch **RU amplification** from per-message cross-partition queries, `OFFSET/LIMIT` scans on growing tables, or frequent bulk uploads.
- **Fixed-compute relational databases (Azure SQL / PostgreSQL Flexible Server):** billed continuously per vCore/SKU plus HA multiplier in Prod/DR and storage. Always compare:
  - *New dedicated server* vs *marginal cost on an existing shared server* (and whether sharing triggers a SKU upgrade or noisy-neighbour contention).
- **Static config:** For tiny, dev-owned, rarely changing code maps, a compile-time dict/config in the transformer has £0 Azure cost and zero runtime failure modes.

### E. Private Networking Overhead
- This estate is VNet-isolated (`public_network_access_enabled = false` in Prod-tier).
- Every **new Azure PaaS service** typically requires **Private Endpoints + Private DNS zone links** per applicable environment. Include Private Endpoint fixed hourly charges and NetOps/Terraform effort in the estimate.

### F. Observability (Log Analytics & Application Insights)
- Billed per **GB ingested** plus retention (90 days default logs, 365 days `AppMetrics`).
- Estimate log volume from expected daily message volume (`messages/day × avg log bytes/message`).
- Flag cost traps: verbose `INFO`/`DEBUG` logging on every message in hot loops, logging large payloads (also an IG/Caldicott Principle 3 violation), high-frequency health/polling metrics, or uncached Management API polling.

---

## 3. Total Cost of Ownership (TCO) Check

Azure infrastructure is only half the bill. Always weigh the **annual Azure run-rate delta** against:

- **One-off engineering / migration effort** (developer-days to build, test, migrate, and write Terraform).
- **Ongoing operational overhead** (extra data platform or service to patch, monitor, alert on, maintain Entra RBAC for, and emulate locally in `local/`).

If an option saves a few hundred pounds a year in Azure spend at the cost of weeks of engineering or a new data platform to operate, call that out plainly — don't optimise pennies of cloud spend with pounds of engineering time.

---

## 4. Standard Output Format

When presenting an Azure cost assessment (in a design doc, spike, ADR, or grilling summary), use this compact structure:

```markdown
### Azure Cost Assessment

**Pricing basis:** UK South / UK West (GBP), Azure Retail Prices API (checked YYYY-MM-DD)
**Workload assumptions:** <msgs/day, peak burst, payload size, envs deployed>

| Option | Per-Env Monthly (Non-Prod / Prod) | Whole-Estate Annual (GBP) | Primary Cost Driver (Marginal vs Dedicated) | Engineering / Ops TCO |
| --- | --- | --- | --- | --- |
| Option A (reuse existing) | £X / £Y | £Z/yr | Marginal — fits on existing ACA node & SB Premium MU | Low |
| Option B (new resource) | £X / £Y | £Z/yr | Dedicated — adds <SKU> + Private Endpoint × N envs | Medium |

**Cost verdict:** <1–3 sentences stating which option wins on run-rate, whether the difference is material vs engineering TCO, and any cliff/threshold where the verdict flips.>

**Verify before committing:** <exact Azure Cost Management / Monitor metrics or Terraform node headroom to check, if applicable.>
```
