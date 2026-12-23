---
name: pr-quality-gate
description: >-
  Run the full Azure DevOps CI-equivalent code quality, security, type-checking,
  and test gates before committing or opening a pull request in Integration-Hub-Beta
  (and companion Integration-Hub-Terraform changes), then create PRs following team
  conventions. Use whenever preparing commits, validating changes before a PR, or
  creating/updating pull requests.
---

# PR Quality Gate — NHS Wales Integration Hub

Local `check.sh` scripts in this repo can lag behind Azure DevOps CI (for example,
ADO runs `mypy` on **both** `<pkg>/` and `tests/`, and runs `uv audit --locked` and
`bandit --severity-level medium`). Use this skill before committing or opening any PR
so CI failures are caught locally first.

## 1. Identify Affected Components

Check `git status` and `git diff --name-only` to list every modified service,
shared library, dashboard, JS file, or Terraform file.

- If `shared_libs/*` changed, validate the modified library **and** downstream
  services that depend on it.
- If `pyproject.toml` changed in any app, run `uv lock` first — CI runs
  `uv sync --locked` and fails on stale lockfiles.

## 2. Run CI-Equivalent Checks

Run the bundled helper script for each modified Python app/library directory:

```bash
bash .agents/skills/pr-quality-gate/scripts/check-app.sh <app_dir>
```

Examples:
- `bash .agents/skills/pr-quality-gate/scripts/check-app.sh dashboard`
- `bash .agents/skills/pr-quality-gate/scripts/check-app.sh servers/hl7_server`
- `bash .agents/skills/pr-quality-gate/scripts/check-app.sh shared_libs/message_bus_lib`

The script mirrors `pipeline-ado/pr-validation.yml` and
`pipeline-ado/templates/code-quality-template.yml`:

1. **Ruff:** `uv run ruff check .`
2. **Bandit:** `uv run bandit -r <pkg> tests --severity-level medium`
3. **Dependency audit:** `uv audit --locked --ignore GHSA-5239-wwwm-4pmq` *(temporary ignore for no-fix transitive Pygments advisory — review periodically and remove once upstream fixes it)*
4. **MyPy (package + tests):** `uv run mypy <pkg> tests --ignore-missing-imports`
5. **Unit tests:** `pytest tests -v` for `dashboard` and `mock_receivers/http_mock_receiver`;
   `python -m unittest discover tests -v` for all other apps and shared libs
6. **Security diff scan:** `python3 .agents/skills/pr-quality-gate/scripts/check-security-diff.py --scope <app_dir> --include-untracked`
   — checks added lines for hardcoded secrets/private keys/Azure keys, TLS bypasses (`verify=False`, `COSMOS_DISABLE_SSL_VERIFY=true` outside `local/`/`tests/`), unsafe exec/deserialisation, XSS sinks (`|safe`, `innerHTML`), raw XML parsers, new `# nosec`/CVE `--ignore` suppressions, and Dockerfile non-root `USER` hygiene.
   Also runs `gitleaks` and `hadolint` automatically when installed locally.
7. **JavaScript syntax (if `.js` files exist):** `node --check` on modified `.js` files

For whole-branch security diff validation before opening a PR (including changes outside a single Python app directory):

```bash
python3 .agents/skills/pr-quality-gate/scripts/check-security-diff.py --base origin/main
```

If the diff touches ingress servers, `dashboard/` routes/UI, auth/secrets, SQL/Cosmos queries, XML/HL7 parsers, Dockerfiles, or Terraform, also run the `security-review` skill (or `code-review`, which includes the Security axis).

### Companion Terraform Checks (if `Integration-Hub-Terraform` was modified)

```bash
cd ../Integration-Hub-Terraform
terraform fmt -check <modified_tf_files>
uv run --python 3.13 python -m unittest discover -s scripts/generate-flows/tests
# Run IaC security scan if trivy or checkov is installed:
command -v trivy >/dev/null && trivy config --severity HIGH,CRITICAL .
command -v checkov >/dev/null && checkov -d . --quiet --compact
```

## 3. Git & Pull Request Hygiene

Before committing and opening a PR:

1. **Sync base branch:** Run `git fetch origin` and check whether `origin/main`
   has moved (also confirm an existing PR wasn't already merged before pushing to
   its branch).
2. **Stage only intended files:** Never commit `.env` files, secrets, or unrelated
   untracked notes/review docs.
3. **Branch naming:** Use `fix/<short-slug>`, `feat/<short-slug>`, or
   `INTHUB-<ticket>-<description>` branched from `origin/main`.
4. **Commit trailer:** Include:
   ```text
   Co-authored-by: Copilot <223556219+Copilot@users.noreply.github.com>
   ```
5. **Reviewers:** Request the team's usual reviewers (`AlexJRichards`,
   `MattS1974`, `yoanaCh`, `mingletron` — excluding the PR author from
   `gh api user --jq '.login'`).
6. **PR description:** Use the PR Body Template in Section 4 below, including cross-links to any companion `Integration-Hub-Beta` / `Integration-Hub-Terraform` PR.

## 4. PR Body Template

*(Adapted from Matt Pocock's `pr` skill / Humanlayer `show-me`.)*

Skip preambles and keep prose brief. Use domain terms from `GLOSSARY.md` if present.

```markdown
## Summary

<smallest visual that makes the change clear: Mermaid flow/sequence diagram,
focused diff-sketch, call tree, pseudocode, or shallow file tree — plus 1–3
lines of root cause / context if needed>

## Evidence

- **Before:** <failing test / error output / screenshot>
- **After:** <passing `check-app.sh` summary / test run / screenshot>

## Merge Danger

- **Door:** <one-way or two-way> — <brief rollback note>
- **Blast Radius:** <one-word or short scope, e.g. dashboard-only, shared-lib, phw-flow>
  <backwards-compatibility notes, config/env var impacts, or companion Terraform PR link>
- **Cost Impact:** *(include when applicable, else omit or state `None`)* <marginal vs dedicated Azure cost impact across envs — e.g. new Container App replica, SKU/scaling change, new datastore/Private Endpoint, or higher Log Analytics/Cosmos RU volume>
```

### Visual & Evidence Guidance

- **Summary visual:** Pick one (or at most two) views that carry the point — Mermaid `flowchart`/`sequenceDiagram` for message/service flow changes, a shallow file tree or `diff` for structural changes, pseudocode or call tree for logic changes.
- **Evidence:** Screenshots for `dashboard/` or `dev_tools/ultra7` UI changes; concrete command + pass/fail output (including `check-app.sh` results) for backend and shared-lib changes.
- **Merge Danger:** Call out one-way doors explicitly (Service Bus queue/topic renames, Cosmos/SQL schema changes, breaking `shared_libs/` interface changes, Terraform state moves). Two-way doors are cheap to revert. Call out non-trivial Azure cost changes (consult `azure-cost-assessment` for estimates).
