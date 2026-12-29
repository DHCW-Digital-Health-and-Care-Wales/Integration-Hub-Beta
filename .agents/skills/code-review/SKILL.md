---
name: code-review
description: "Review the changes since a fixed point (commit, branch, tag, or merge-base) along three axes: Standards (does the code follow this repo's documented coding standards?), Spec (does the code match what the originating issue/spec asked for?), and Security (does the code introduce PHI leakage, auth, injection, TLS, or container/IaC risks?). Runs all three reviews in parallel sub-agents and reports them side by side. Use when the user wants to review a branch, a PR, work-in-progress changes, or asks to \"review since X\"."
---

Three-axis review of the changes since a fixed point the user supplies (committed `HEAD`, or the working tree for work-in-progress reviews):

- **Standards**: does the code conform to this repo's documented coding standards?
- **Spec**: does the code faithfully implement the originating issue / spec?
- **Security**: does the change introduce security, clinical data (PHI/PII), auth, injection, TLS, or container/IaC risks?

All three axes run as **parallel sub-agents** so they don't pollute each other's context, then this skill aggregates their findings. Start every sub-agent with a fresh context window.

Mechanical CI checks (`ruff`, `bandit`, `mypy`, `uv audit`, `check-security-diff.py`, unit tests) are covered by the `pr-quality-gate` skill — don't duplicate them here.

## Process

### 1. Pin the fixed point

Whatever the user said is the fixed point (a commit SHA, branch name, tag, `main`, `HEAD`, `HEAD~5`, etc.). If they didn't specify one, ask for it.

First confirm the fixed point resolves (`git rev-parse <fixed-point>`). Then choose the diff command based on whether uncommitted work-in-progress changes are in scope:

- **Committed branch / PR review** (clean working tree, or user asks to review committed changes only): capture `git diff <fixed-point>...HEAD` (three-dot, comparing merge-base to `HEAD`).
- **Work-in-progress (WIP) review** (dirty working tree or user asks to review uncommitted changes): resolve `BASE=$(git merge-base <fixed-point> HEAD)` and capture `git diff "$BASE"` so committed branch changes plus staged and unstaged edits are all included (when `<fixed-point>` is `HEAD`, `git diff HEAD` is equivalent). Check `git status --short` for untracked files and include only the intended untracked files that belong to the change — confirm with the user if unrelated local scratch or doc files are present.

Also note the list of commits via `git log <fixed-point>..HEAD --oneline` (may be empty for uncommitted-only WIP).

Before going further, confirm there is something to review (the diff is non-empty, or at least one intended untracked file is included). A bad ref or empty review surface should fail here, not inside parallel sub-agents.

### 2. Identify the spec source

Look for the originating spec, in this order:

1. A path, ticket summary, or spec text the user passed in the conversation.
2. Issue/PR references in the commit messages or branch name (e.g. `#123` via `gh`, or `INTHUB-<ticket>` if a local doc matches).
3. A spec, spike, or plan file under `docs/`, `dashboard/docs/`, `specs/`, or `.scratch/` matching the branch name or feature.
4. If nothing is found, ask the user where the spec is. If they say there isn't one, the **Spec** sub-agent will skip and report "no spec available".

### 3. Identify the standards sources

Search the repo for every file that documents how code should be written — in this repo, check `AGENTS.md`, `CLAUDE.md`, `.github/copilot-instructions.md`, and any `CODING_STANDARDS.md`, `CONTRIBUTING.md`, or service-local `README.md` / `docs/adr/*.md` files relevant to the diff.

On top of whatever the repo documents, the Standards axis always carries the **smell baseline** below: a fixed set of Fowler code smells (_Refactoring_, ch.3) that applies even when a repo documents nothing. Two rules bind it:

- **The repo overrides.** A documented repo standard always wins; where it endorses something the baseline would flag, suppress the smell.
- **Always a judgement call.** Each smell is a labelled heuristic ("possible Feature Envy"), never a hard violation. Like any standard here, skip anything tooling already enforces.

Each smell reads *what it is* → *how to fix*; match it against the diff:

- **Mysterious Name**: a function, variable, or type whose name doesn't reveal what it does or holds. → rename it; if no honest name comes, the design's murky.
- **Duplicated Code**: the same logic shape appears in more than one hunk or file in the change. → extract the shared shape, call it from both.
- **Feature Envy**: a method that reaches into another object's data more than its own. → move the method onto the data it envies.
- **Data Clumps**: the same few fields or params keep travelling together (a type wanting to be born). → bundle them into one type, pass that.
- **Primitive Obsession**: a primitive or string standing in for a domain concept that deserves its own type. → give the concept its own small type.
- **Repeated Switches**: the same `switch`/`if`-cascade on the same type recurs across the change. → replace with polymorphism, or one map both sites share.
- **Shotgun Surgery**: one logical change forces scattered edits across many files in the diff. → gather what changes together into one module.
- **Divergent Change**: one file or module is edited for several unrelated reasons. → split so each module changes for one reason.
- **Speculative Generality**: abstraction, parameters, or hooks added for needs the spec doesn't have. → delete it; inline back until a real need shows.
- **Message Chains**: long `a.b().c().d()` navigation the caller shouldn't depend on. → hide the walk behind one method on the first object.
- **Middle Man**: a class or function that mostly just delegates onward. → cut it, call the real target direct.
- **Refused Bequest**: a subclass or implementer that ignores or overrides most of what it inherits. → drop the inheritance, use composition.

### 4. Spawn sub-agents in parallel

Issue all sub-agent calls together, in the foreground, and aggregate the reports they return.

**Standards sub-agent prompt** should include:

- The full diff command (plus any intended untracked file paths for WIP reviews) and commit list.
- The list of standards-source files you found in step 3, **plus the smell baseline from step 3** pasted in full (the sub-agent has no other access to it).
- The brief: "Report, per file/hunk where relevant, (a) every place the diff violates a documented standard: cite the standard (file + the rule); and (b) any baseline smell you spot: name it and quote the hunk. Distinguish hard violations from judgement calls: documented-standard breaches can be hard, but baseline smells are always judgement calls, and a documented repo standard overrides the baseline. Skip anything tooling enforces. Under 400 words."

**Spec sub-agent prompt** should include:

- The full diff command (plus any intended untracked file paths for WIP reviews) and commit list.
- The path or fetched contents of the spec.
- The brief: "Report: (a) requirements the spec asked for that are missing or partial; (b) behaviour in the diff that wasn't asked for (scope creep); (c) requirements that look implemented but where the implementation looks wrong. Quote the spec line for each finding. Under 400 words."

If the spec is missing, skip the Spec sub-agent and note this in the final report.

**Security sub-agent prompt** should include:

- The full diff command (plus any intended untracked file paths for WIP reviews) and commit list.
- Instruction to read and apply the checklist in `.agents/skills/security-review/SKILL.md` against the diff (evaluating only the categories relevant to the touched files).
- The brief: "Report concrete security findings grouped by severity (`Critical` / `High` / `Medium` / `Low` / `Hardening`) with `file:line`, attack/leakage scenario, and minimal fix. Pay special attention to NHS Wales clinical data (PHI/PII) logging or error leakage, authn/authz/CSRF, XXE/SQL/Cosmos/XSS injection, SSRF, TLS bypasses, `# nosec` suppressions, Dockerfile hardening, and Terraform exposure. Skip mechanical linter output already caught by `pr-quality-gate`. If clean, list the categories checked and report no findings. Under 400 words."

### 5. Aggregate

Present the three reports under `## Standards`, `## Spec`, and `## Security` headings, verbatim or lightly cleaned. Do **not** merge or rerank findings, because the three axes are deliberately separate (see _Why separate axes_).

End with a one-line summary: total findings per axis, and the worst issue _within each axis_ (if any). Don't pick a single winner across axes: that's the reranking the separation exists to prevent.

## Why separate axes

A change can pass some axes and fail another:

- Code that follows every standard and is secure but implements the wrong thing → **Standards pass, Security pass, Spec fail.**
- Code that matches the spec and style conventions but logs raw HL7 `PID` segments or skips auth on a new dashboard route → **Standards pass, Spec pass, Security fail.**

Reporting them separately stops one axis from masking another.
