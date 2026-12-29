#!/usr/bin/env python3
"""Scan git diff added lines (and modified Dockerfiles) for common security regressions.

Zero-dependency local gate complementing Bandit and uv audit in pr-quality-gate.
Catches hardcoded secrets, TLS verification bypasses, unsafe web/XML/exec sinks,
new security suppressions (# nosec / CVE ignores), and Dockerfile non-root regressions.
"""

from __future__ import annotations

import argparse
import re
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

# Well-known public Azure Cosmos DB local emulator key (safe only inside local/ or tests/).
COSMOS_EMULATOR_KEY = (
    "C2y6yDjf5/R+ob0N8A7Cgv30VRDJIWEHLM+4QDU5DE2nQ9nDuVTqobD4b8mGGyPMbIZnqyMsEcaGQy67XIw/Jw=="
)

PLACEHOLDER_TOKENS = (
    "changeme",
    "replace",
    "example",
    "sample",
    "placeholder",
    "your_",
    "your-",
    "dummy",
    "fake",
    "mock",
    "test",
    "redacted",
    "localhost",
)

SELF_SKIP_SUFFIXES = (
    ".agents/skills/pr-quality-gate/scripts/check-security-diff.py",
    ".agents/skills/adr/scripts/validate_ado.py",
)


@dataclass(frozen=True)
class Finding:
    severity: str  # "ERROR" or "WARN"
    file_path: str
    line_no: int
    rule: str
    message: str


def is_test_path(path: str) -> bool:
    parts = Path(path).parts
    name = Path(path).name
    return (
        "tests" in parts
        or "test" in parts
        or name.startswith("test_")
        or name.endswith(("_test.py", ".spec.js", ".test.js"))
    )


def is_local_dev_path(path: str) -> bool:
    parts = Path(path).parts
    return bool(parts) and parts[0] == "local"


def is_doc_path(path: str) -> bool:
    suffix = Path(path).suffix.lower()
    return suffix in {".md", ".rst", ".txt"}


def is_placeholder_value(val: str) -> bool:
    cleaned = val.strip().strip("'\"`")
    if not cleaned:
        return True
    if cleaned.startswith(("${", "$(", "{{", "<", "%", "os.getenv", "os.environ")):
        return True
    if set(cleaned) <= {"*", "x", "X", ".", "-"}:
        return True
    lowered = cleaned.lower()
    return any(token in lowered for token in PLACEHOLDER_TOKENS)


# Rules checked on added lines.
PRIVATE_KEY_RE = re.compile(r"-----BEGIN (?:RSA |EC |DSA |OPENSSH |PGP )?PRIVATE KEY-----")
TOKEN_PATTERNS = [
    ("hardcoded-token", re.compile(r"\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{30,}\b"), "GitHub token detected"),
    ("hardcoded-token", re.compile(r"\bgithub_pat_[A-Za-z0-9_]{30,}\b"), "GitHub fine-grained PAT detected"),
    ("hardcoded-token", re.compile(r"\bAKIA[0-9A-Z]{16}\b"), "AWS access key ID detected"),
]
AZURE_CONN_KEY_RE = re.compile(
    r"(?i)\b(?:AccountKey|SharedAccessKey)\s*=\s*([A-Za-z0-9+/=_-]{16,})"
)
CODE_SUFFIXES = {".py", ".js", ".ts"}

SECRET_KEY_NAMES = (
    r"(?:AZURE_CLIENT_SECRET|FLASK_SECRET_KEY|COSMOS_KEY|API_KEY|CLIENT_SECRET|"
    r"SECRET_KEY|PRIVATE_KEY|DB_PASSWORD|SQL_PASSWORD)"
)
# In Python/JS/TS source files, require a quoted literal to avoid flagging expressions
# like `app.secret_key = config.FLASK_SECRET_KEY` or annotations like `api_key: Optional[str] = None`.
SECRET_ASSIGN_QUOTED_RE = re.compile(
    rf"(?i)\b{SECRET_KEY_NAMES}['\"]?\]?\s*[:=]\s*[rRbBuU]?(['\"])([^'\"\n]{{8,}})\1"
)
# In config formats (.env, YAML, Terraform, TOML, shell), also catch unquoted values.
SECRET_ASSIGN_CONFIG_RE = re.compile(
    rf"(?i)\b{SECRET_KEY_NAMES}\s*[:=]\s*(['\"]?)([^\s'\"#,;]{{8,}})\1"
)

DOCKER_FROM_RE = re.compile(r"(?i)^FROM\s+(?:--\S+\s+)*(\S+)(?:\s+AS\s+(\S+))?")
DOCKER_USER_RE = re.compile(r"(?i)^USER\s+(\S+)")

TLS_BYPASS_PATTERNS = [
    ("tls-bypass", re.compile(r"\bverify\s*=\s*False\b"), "TLS certificate verification disabled (`verify=False`)"),
    ("tls-bypass", re.compile(r"\bssl\.CERT_NONE\b"), "TLS verification disabled (`ssl.CERT_NONE`)"),
    ("tls-bypass", re.compile(r"\bcheck_hostname\s*=\s*False\b"), "TLS hostname check disabled"),
    (
        "tls-bypass",
        re.compile(r"\b_create_unverified_context\b"),
        "Unverified SSL context created (`_create_unverified_context`)",
    ),
]
COSMOS_SSL_DISABLE_RE = re.compile(
    r"(?i)\bCOSMOS_DISABLE_SSL_VERIFY\s*[:=]\s*['\"]?(?:true|1|yes)\b"
)

DANGEROUS_EXEC_PATTERNS = [
    ("unsafe-exec", re.compile(r"\bshell\s*=\s*True\b"), "Subprocess invoked with `shell=True`"),
    ("unsafe-deserialise", re.compile(r"\bpickle\.loads?\s*\("), "Unsafe `pickle.load`/`loads` deserialisation"),
]

WARN_WEB_PATTERNS = [
    ("xss-sink", re.compile(r"\|\s*safe\b"), "Jinja `|safe` bypasses HTML escaping; verify input is trusted/sanitised"),
    ("xss-sink", re.compile(r"\bMarkup\s*\("), "`Markup(...)` bypasses HTML escaping; verify input is trusted"),
    ("xss-sink", re.compile(r"\.(?:innerHTML|outerHTML)\s*="), "Direct `innerHTML`/`outerHTML` write; prefer `textContent` or sanitisation"),
    ("xss-sink", re.compile(r"\bdocument\.write\s*\("), "`document.write(...)` is an XSS sink"),
]

WARN_PYTHON_PATTERNS = [
    (
        "xml-parser",
        re.compile(r"\b(?:from\s+xml\.(?:etree|dom|sax)|import\s+xml\.(?:etree|dom|sax)|from\s+lxml\s+import\s+etree)\b"),
        "Stdlib/lxml XML parser imported; use `defusedxml` (or disable DTD/entities) if parsing untrusted XML/SOAP",
    ),
    (
        "unsafe-yaml",
        re.compile(r"\byaml\.load\s*\("),
        "`yaml.load(...)` found; use `yaml.safe_load(...)` unless SafeLoader is explicitly passed",
    ),
    ("dynamic-eval", re.compile(r"(?<![.\w])(?:eval|exec)\s*\("), "`eval`/`exec` detected; avoid on dynamic input"),
]

SUPPRESSION_PATTERNS = [
    ("security-suppression", re.compile(r"#\s*nosec\b"), "New `# nosec` suppression added; confirm justification"),
    ("security-suppression", re.compile(r"#\s*noqa\s*:\s*[^#\n]*\bS\d+"), "New Ruff security `# noqa: S...` suppression added"),
    (
        "cve-ignore",
        re.compile(r"--ignore(?:-vuln)?\s+(?:GHSA-|CVE-|PYSEC-)[A-Za-z0-9-]+"),
        "Vulnerability audit `--ignore` added; confirm no fix exists and track review date",
    ),
]


def scan_added_line(file_path: str, line_no: int, line: str) -> list[Finding]:
    findings: list[Finding] = []
    if any(file_path.endswith(suffix) for suffix in SELF_SKIP_SUFFIXES):
        return findings

    test_file = is_test_path(file_path)
    local_file = is_local_dev_path(file_path)
    doc_file = is_doc_path(file_path)
    suffix = Path(file_path).suffix.lower()

    # 1. Secrets & private keys (checked everywhere, including docs)
    if PRIVATE_KEY_RE.search(line):
        findings.append(
            Finding("ERROR", file_path, line_no, "private-key", "Private key material detected in diff")
        )

    for rule, pattern, msg in TOKEN_PATTERNS:
        if pattern.search(line):
            findings.append(Finding("ERROR", file_path, line_no, rule, msg))

    for match in AZURE_CONN_KEY_RE.finditer(line):
        key_val = match.group(1)
        if key_val == COSMOS_EMULATOR_KEY and (local_file or test_file):
            continue
        if not is_placeholder_value(key_val):
            findings.append(
                Finding(
                    "ERROR",
                    file_path,
                    line_no,
                    "azure-key",
                    "Possible hardcoded Azure AccountKey/SharedAccessKey in connection string",
                )
            )

    if not test_file and not local_file and not doc_file:
        secret_re = SECRET_ASSIGN_QUOTED_RE if suffix in CODE_SUFFIXES else SECRET_ASSIGN_CONFIG_RE
        for match in secret_re.finditer(line):
            val = match.group(2)
            if not is_placeholder_value(val):
                findings.append(
                    Finding(
                        "ERROR",
                        file_path,
                        line_no,
                        "hardcoded-secret",
                        "Possible hardcoded credential/secret assignment (use environment variables / Key Vault)",
                    )
                )

    if doc_file:
        return findings

    # 2. TLS bypasses (non-test, non-local)
    if not test_file and not local_file:
        for rule, pattern, msg in TLS_BYPASS_PATTERNS:
            if pattern.search(line):
                findings.append(Finding("ERROR", file_path, line_no, rule, msg))
        if COSMOS_SSL_DISABLE_RE.search(line):
            findings.append(
                Finding(
                    "ERROR",
                    file_path,
                    line_no,
                    "tls-bypass",
                    "`COSMOS_DISABLE_SSL_VERIFY=true` set outside `local/` or `tests/`",
                )
            )

    # 3. Dangerous exec / deserialisation (non-test Python)
    if suffix == ".py" and not test_file:
        stripped = line.lstrip()
        if not stripped.startswith("#"):
            for rule, pattern, msg in DANGEROUS_EXEC_PATTERNS:
                if pattern.search(line):
                    findings.append(Finding("ERROR", file_path, line_no, rule, msg))
            for rule, pattern, msg in WARN_PYTHON_PATTERNS:
                if pattern.search(line):
                    if rule == "unsafe-yaml" and "SafeLoader" in line:
                        continue
                    findings.append(Finding("WARN", file_path, line_no, rule, msg))

    # 4. Web XSS sinks (non-test templates / JS / Python)
    if not test_file and suffix in {".html", ".jinja", ".jinja2", ".js", ".ts", ".py"}:
        for rule, pattern, msg in WARN_WEB_PATTERNS:
            if pattern.search(line):
                findings.append(Finding("WARN", file_path, line_no, rule, msg))

    # 5. Security suppression audit
    for rule, pattern, msg in SUPPRESSION_PATTERNS:
        if pattern.search(line):
            findings.append(Finding("WARN", file_path, line_no, rule, msg))

    return findings


def scan_dockerfile(repo_root: Path, rel_path: str) -> list[Finding]:
    full_path = repo_root / rel_path
    if not full_path.is_file():
        return []
    findings: list[Finding] = []
    stage_users: dict[str, tuple[int, str] | None] = {}
    current_stage_name: str | None = None
    current_stage_line = 1
    current_user: tuple[int, str] | None = None

    for idx, raw_line in enumerate(full_path.read_text(encoding="utf-8", errors="replace").splitlines(), 1):
        stripped = raw_line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        from_match = DOCKER_FROM_RE.match(stripped)
        if from_match:
            base_name = from_match.group(1).lower()
            stage_name = from_match.group(2).lower() if from_match.group(2) else None
            current_stage_line = idx
            current_user = stage_users.get(base_name)
            current_stage_name = stage_name
            if stage_name:
                stage_users[stage_name] = current_user
            continue
        user_match = DOCKER_USER_RE.match(stripped)
        if user_match:
            current_user = (idx, user_match.group(1))
            if current_stage_name:
                stage_users[current_stage_name] = current_user

    if current_user is None:
        findings.append(
            Finding(
                "WARN",
                rel_path,
                current_stage_line,
                "dockerfile-nonroot",
                "Final Dockerfile stage has no `USER` instruction (repo convention requires non-root `USER appuser`)",
            )
        )
    else:
        last_line, last_user = current_user
        user_part = last_user.split(":", 1)[0].lower()
        if user_part in {"root", "0"}:
            findings.append(
                Finding(
                    "ERROR",
                    rel_path,
                    last_line,
                    "dockerfile-root",
                    "Final Dockerfile stage `USER` is root (repo convention requires non-root `USER appuser`)",
                )
            )
    return findings


def parse_unified_diff(diff_text: str) -> tuple[list[tuple[str, int, str]], set[str]]:
    """Return list of (file_path, new_line_no, added_line) and set of touched files."""
    added_lines: list[tuple[str, int, str]] = []
    touched_files: set[str] = set()
    current_file: str | None = None
    current_line = 0

    hunk_re = re.compile(r"^@@ -\d+(?:,\d+)? \+(\d+)(?:,\d+)? @@")

    for raw in diff_text.splitlines():
        if raw.startswith("+++ b/"):
            current_file = raw[6:]
            touched_files.add(current_file)
            continue
        if raw.startswith("+++ /dev/null"):
            current_file = None
            continue
        if current_file is None:
            continue
        hunk_match = hunk_re.match(raw)
        if hunk_match:
            current_line = int(hunk_match.group(1))
            continue
        if raw.startswith("+") and not raw.startswith("+++"):
            added_lines.append((current_file, current_line, raw[1:]))
            current_line += 1
        elif raw.startswith(" "):
            current_line += 1
    return added_lines, touched_files


def git_run(repo_root: Path, args: list[str]) -> str:
    result = subprocess.run(
        ["git", "-C", str(repo_root), *args],
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode != 0:
        raise RuntimeError(f"git {' '.join(args)} failed: {result.stderr.strip()}")
    return result.stdout


def main() -> int:
    parser = argparse.ArgumentParser(description="Scan git diff for security regressions.")
    parser.add_argument(
        "--base",
        default="HEAD",
        help="Git ref to diff working tree against (default: HEAD). Use e.g. origin/main for branch review.",
    )
    parser.add_argument(
        "--scope",
        default="",
        help="Optional repo-relative directory or file prefix to scope scanning.",
    )
    parser.add_argument(
        "--include-untracked",
        action="store_true",
        help="Also scan untracked non-ignored files within --scope.",
    )
    parser.add_argument(
        "--strict",
        action="store_true",
        help="Exit non-zero on warnings as well as errors.",
    )
    args = parser.parse_args()

    try:
        repo_root = Path(git_run(Path.cwd(), ["rev-parse", "--show-toplevel"]).strip())
    except RuntimeError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2

    diff_cmd = ["diff", "--unified=0", "--no-color", args.base]
    if args.scope:
        diff_cmd.extend(["--", args.scope])

    try:
        diff_output = git_run(repo_root, diff_cmd)
    except RuntimeError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2

    added_lines, touched_files = parse_unified_diff(diff_output)

    if args.include_untracked:
        untracked_cmd = ["ls-files", "--others", "--exclude-standard"]
        if args.scope:
            untracked_cmd.extend(["--", args.scope])
        untracked_output = git_run(repo_root, untracked_cmd)
        for rel in untracked_output.splitlines():
            if not rel:
                continue
            full = repo_root / rel
            if not full.is_file() or full.stat().st_size > 1_000_000:
                continue
            try:
                content = full.read_text(encoding="utf-8")
            except UnicodeDecodeError:
                continue
            touched_files.add(rel)
            for idx, line in enumerate(content.splitlines(), 1):
                added_lines.append((rel, idx, line))

    findings: list[Finding] = []
    for file_path, line_no, line in added_lines:
        findings.extend(scan_added_line(file_path, line_no, line))

    for rel_path in sorted(touched_files):
        if Path(rel_path).name.startswith("Dockerfile"):
            findings.extend(scan_dockerfile(repo_root, rel_path))

    errors = [f for f in findings if f.severity == "ERROR"]
    warnings = [f for f in findings if f.severity == "WARN"]

    scope_label = args.scope or "repo"
    print(f"Security diff scan ({scope_label}, base={args.base}): {len(errors)} error(s), {len(warnings)} warning(s)")
    for item in findings:
        print(f"  [{item.severity}] {item.file_path}:{item.line_no} ({item.rule}) {item.message}")

    if errors or (args.strict and warnings):
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
