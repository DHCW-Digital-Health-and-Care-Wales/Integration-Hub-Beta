#!/usr/bin/env python3
"""Validate a DHCW Architecture Design Overview (ADO) Markdown document.

Checks structural conformance against DHCW ADO Template v1.2, metadata validity,
removal of template guide text and placeholders, and basic sensitivity hygiene
aligned with the DHCW ADR Process.
"""

from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

REQUIRED_HEADINGS = [
    "## Document Details",
    "### Revision History",
    "### Approval/Scrutiny History",
    "## 1. Introduction and Goals",
    "### 1.1 Requirements Overview",
    "### 1.2 Quality Goals",
    "### 1.3 Stakeholders",
    "## 2. Architecture Constraints",
    "## 3. Context and Scope",
    "### 3.1 Business Context",
    "### 3.2 Technical Context",
    "## 4. Solution Strategy",
    "## 5. Building Block View",
    "### 5.1 C4 Level 1 View",
    "### 5.2 C4 Level 2 View",
    "## 6. Runtime View",
    "## 7. Deployment view",
    "## 8. Crosscutting Concepts",
    "### 8.1 Design Patterns",
    "### 8.2 Security",
    "### 8.3 Scalability",
    "### 8.4 Resilience",
    "### 8.5 Observability",
    "### 8.6 Regulatory & Compliance",
    "## 9. Architecture Decisions",
    "### 9.1 New ADRs",
    "### 9.2 Design History",
    "## 10. Quality Requirements",
    "## 11. Risks and Technical Debt",
    "### 11.1 Risks",
    "### 11.2 Technical Debt",
    "## 12. Glossary",
]

REQUIRED_METADATA = [
    "Document author",
    "Document version",
    "Status",
    "Approved by",
    "Date approved",
    "Review date",
    "Template version",
]

VALID_STATUSES = {"Draft", "Approved"}

PLACEHOLDER_PATTERNS = [
    (
        r"\{Programme/Project Name\}",
        "Unreplaced '{Programme/Project Name}' placeholder",
    ),
    (
        r"\{\s*Draft\s*\|\s*Approved\s*\}",
        "Unreplaced '{ Draft | Approved }' placeholder",
    ),
    (
        r"\{Draft / Approved / Approved with caveats / Not Approved\}",
        "Unreplaced approval outcome placeholder",
    ),
    (r"\{Low / Medium / High\}", "Unreplaced '{Low / Medium / High}' placeholder"),
    (r"\byyyy-mm-dd\b", "Unreplaced 'yyyy-mm-dd' date placeholder"),
    (r"\byyyy/mm/dd\b", "Unreplaced 'yyyy/mm/dd' review date placeholder"),
    (r"(?m)^[ \t]*\.\.\.[ \t]*$", "Standalone '...' placeholder line"),
    (r"\|[ \t]*\.\.\.[ \t]*\|", "Table cell containing '...' placeholder"),
    (r"\|[ \t]*#{4,5}[ \t]*\|", "Table cell containing '####'/'#####' ID placeholder"),
]

SENSITIVITY_PATTERNS = [
    (
        r"\b(?:10\.\d{1,3}\.\d{1,3}\.\d{1,3}|172\.(?:1[6-9]|2\d|3[01])\.\d{1,3}\.\d{1,3}|192\.168\.\d{1,3}\.\d{1,3})\b",
        "Private IPv4 address detected (avoid in public-facing DHCW architecture docs)",
    ),
    (
        r"(?i)\b(?:api[_-]?key|secret[_-]?key|client[_-]?secret|password|private[_-]?key)\s*[:=]\s*['\"]?[A-Za-z0-9_\-/.+=]{8,}",
        "Possible hardcoded secret, password, or API key detected",
    ),
    (
        r"-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----",
        "Private key material detected (must NEVER be committed to Git)",
    ),
]


def validate_ado(content: str, submission: bool) -> tuple[list[str], list[str]]:
    errors: list[str] = []
    warnings: list[str] = []
    lines = content.splitlines()

    # 1. Check H1 title
    h1_lines = [line.strip() for line in lines if line.startswith("# ")]
    if not h1_lines:
        errors.append(
            "Missing H1 title ('# Architecture Design Overview: <Programme/Project Name>')."
        )
    else:
        title = h1_lines[0]
        if not title.startswith("# Architecture Design Overview:"):
            errors.append(
                f"H1 title should start with '# Architecture Design Overview:'; found '{title}'."
            )

    # 2. Check required headings (case-insensitive warning for Deployment View capitalization)
    heading_set = {line.strip() for line in lines if line.startswith("#")}
    heading_lower = {h.lower(): h for h in heading_set}
    for heading in REQUIRED_HEADINGS:
        if heading not in heading_set:
            if heading.lower() in heading_lower:
                warnings.append(
                    f"Heading capitalization differs from template v1.2: expected '{heading}', found '{heading_lower[heading.lower()]}'."
                )
            else:
                errors.append(f"Missing required heading: '{heading}'.")

    # 3. Check required Document Details metadata
    for field in REQUIRED_METADATA:
        pattern = re.compile(rf"(?m)^\*\*{re.escape(field)}\*\*:[ \t]*(.*)$")
        match = pattern.search(content)
        if not match:
            errors.append(f"Missing metadata field: '**{field}**: ...'.")
            continue
        value = match.group(1).strip()
        if not value:
            errors.append(f"Empty metadata field: '**{field}**:'.")
        elif value == "...":
            msg = f"Unreplaced '...' placeholder in metadata field '**{field}**'."
            if submission:
                errors.append(msg)
            else:
                warnings.append(msg)
        elif field == "Status" and value not in VALID_STATUSES:
            msg = f"Invalid Status '{value}'; expected one of {sorted(VALID_STATUSES)}."
            if submission:
                errors.append(msg)
            else:
                warnings.append(msg)
        elif field == "Template version" and value != "1.2":
            warnings.append(
                f"Template version is '{value}' (official DHCW template version is '1.2')."
            )
        elif (
            field == "Review date"
            and value != "yyyy/mm/dd"
            and not re.fullmatch(r"\d{4}/\d{2}/\d{2}", value)
        ):
            warnings.append(
                f"Review date '{value}' does not match template format 'yyyy/mm/dd'."
            )

    # 4. Check for guide text blocks
    guide_matches = re.findall(
        r"(?i)Please delete guide text before submission", content
    )
    if guide_matches:
        msg = f"Found {len(guide_matches)} template guide text block(s) ('Please delete guide text before submission')."
        if submission:
            errors.append(msg)
        else:
            warnings.append(msg)

    # 5. Check for unreplaced placeholders
    for pattern, description in PLACEHOLDER_PATTERNS:
        matches = re.findall(pattern, content)
        if matches:
            msg = f"{description} ({len(matches)} occurrence(s))."
            if submission:
                errors.append(msg)
            else:
                warnings.append(msg)

    # 6. Basic sensitivity checks
    for pattern, description in SENSITIVITY_PATTERNS:
        if re.search(pattern, content):
            warnings.append(f"Sensitivity check: {description}.")

    return errors, warnings


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Validate a DHCW Architecture Design Overview (ADO) Markdown file."
    )
    parser.add_argument("path", type=Path, help="Path to the ADO Markdown file.")
    parser.add_argument(
        "--submission",
        action="store_true",
        help="Strict mode for TDAG/TDA submission (fails on leftover guide text or placeholders).",
    )
    args = parser.parse_args()

    if not args.path.is_file():
        print(f"ERROR: File not found: {args.path}", file=sys.stderr)
        return 2

    content = args.path.read_text(encoding="utf-8")
    errors, warnings = validate_ado(content, submission=args.submission)

    mode = "submission" if args.submission else "draft"
    print(f"Validating {args.path} ({mode} mode)")
    print(f"Errors: {len(errors)} | Warnings: {len(warnings)}")

    for err in errors:
        print(f"  [ERROR] {err}")
    for warn in warnings:
        print(f"  [WARN]  {warn}")

    if errors:
        return 1

    print("Validation passed.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
