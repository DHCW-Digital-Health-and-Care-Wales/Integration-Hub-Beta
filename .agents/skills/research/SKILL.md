---
name: research
description: Investigate a question against high-trust primary sources and capture the findings as a Markdown file in the repo. Use when the user wants a topic researched, docs or API facts gathered, or reading legwork delegated to a background agent.
---

Spin up a **background agent** to do the research, so you keep working while it reads. Start it with a fresh context window.

Its job:

1. Investigate the question against **primary sources** (official docs, source code, specs, first-party APIs), not a secondary write-up of them. Follow every claim back to the source that owns it. When evaluating Azure services, SKUs, or flow architectures, include primary GBP pricing for UK South / UK West (Azure Retail Prices API at `https://prices.azure.com/api/retail/prices` or official Azure pricing docs), cross-checked against existing SKUs in `Integration-Hub-Terraform` and structured per the `azure-cost-assessment` skill.
2. Write the findings to a single Markdown file, citing each claim's source.
3. Save it where the repo already keeps such notes — in this repo, platform spikes and evaluations live in `docs/` (e.g. `docs/<TOPIC>_SPIKE.md` or `docs/<TOPIC>_EVALUATION.md`), and component-scoped notes live under `<component>/docs/` (e.g. `dashboard/docs/`). Report the path when done.
