"""Deep multi-format message validation for HL7 v2.x, FHIR R4/R4B, WPAS PROMS XML, RISP, and SOAP.

Combines fast live structural/clinical checks (safe for real-time editor feedback) with
on-demand NHS Wales Integration Hub XSD flow schemas and HL7 v2 standard validation via
``hl7_validation_lib``.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Any, Literal
from urllib.parse import urlparse

from defusedxml import DefusedXmlException
from defusedxml import ElementTree as ET

from ultra7.formats.fhir_dictionary import (
    FHIR_XML_NAMESPACE,
    KNOWN_FHIR_RESOURCES,
    extract_hl7_message_type,
    inspect_fhir,
    parse_operation_outcome,
)
from ultra7.formats.structure import StructureNode, parse_json_structure
from ultra7.models import Endpoint, Message, MessageFormat
from ultra7.nhs_number import is_valid_nhs_number

try:
    import hl7_validation as _hl7_val
    from hl7_validation.schemas import list_schemas_for_group as _list_flow_schemas
    from hl7_validation.utils.message_utils import parse_er7_message as _parse_er7_message

    HAS_HL7_VALIDATION_LIB = True
except ImportError:  # pragma: no cover - optional fallback if shared lib unavailable
    _hl7_val = None  # type: ignore[assignment]
    _list_flow_schemas = None  # type: ignore[assignment]
    _parse_er7_message = None  # type: ignore[assignment]
    HAS_HL7_VALIDATION_LIB = False

ValidationSeverity = Literal["error", "warning", "info"]
ValidationProfile = Literal[
    "auto",
    "standard",
    "phw",
    "chemo",
    "mosaiq",
    "paris",
    "pims",
    "wds",
    "risp",
    "fhir",
    "proms_xml",
]

VALIDATION_PROFILE_LABELS: dict[ValidationProfile, str] = {
    "auto": "Auto (Endpoint / Payload)",
    "standard": "HL7 v2 Standard (hl7apy)",
    "phw": "PHW → MPI (Flow XSD)",
    "chemo": "ChemoCare → MPI (Flow XSD)",
    "mosaiq": "Mosaiq → MPI (Flow XSD)",
    "paris": "CAV Paris → MPI (Flow XSD)",
    "pims": "PIMS → MPI (Flow XSD)",
    "wds": "MPI / WDS (Flow XSD)",
    "risp": "RISP → WRRS / MPI (Rules + XSD)",
    "fhir": "FHIR R4 / R4B (JSON & XML)",
    "proms_xml": "WPAS / PROMS XML",
}

FLOW_XSD_PROFILES: frozenset[ValidationProfile] = frozenset(
    {"phw", "chemo", "mosaiq", "paris", "pims", "wds"}
)

_KNOWN_HL7_VERSIONS = frozenset({"2.3", "2.3.1", "2.4", "2.5", "2.5.1", "2.6", "2.7", "2.8"})
_STANDARD_HL7_VERSIONS = frozenset({"2.4", "2.5", "2.5.1", "2.6"})
_VALID_HL7_PROCESSING_IDS = frozenset({"P", "T", "D"})
_HL7_SEGMENT_ID_RE = re.compile(r"^[A-Z][A-Z0-9]{2}$")
_HL7_TS_RE = re.compile(r"^\d{4}(?:\d{2}(?:\d{2}(?:\d{2}(?:\d{2}(?:\d{2}(?:\.\d{1,4})?)?)?)?)?)?(?:[+-]\d{4})?$")
_FHIR_DATE_RE = re.compile(r"^\d{4}(?:-(?:0[1-9]|1[0-2])(?:-(?:0[1-9]|[12]\d|3[01]))?)?$")
_FHIR_DATETIME_RE = re.compile(
    r"^\d{4}(?:-(?:0[1-9]|1[0-2])(?:-(?:0[1-9]|[12]\d|3[01])"
    r"(?:T(?:[01]\d|2[0-3]):[0-5]\d:[0-5]\d(?:\.\d+)?(?:Z|[+-](?:[01]\d|2[0-3]):[0-5]\d))?)?)?$"
)
_UK_OR_ISO_DATE_RE = re.compile(
    r"^(?:\d{4}-\d{2}-\d{2}(?:[T ]\d{2}:\d{2}(?::\d{2})?(?:Z|[+-]\d{2}:?\d{2})?)?|\d{2}/\d{2}/\d{4}|\d{8})$"
)
_XPATH_SEG_RE = re.compile(r"\(path:\s*([^)]+)\)")
_VALID_BUNDLE_TYPES = frozenset({
    "document",
    "message",
    "transaction",
    "transaction-response",
    "batch",
    "batch-response",
    "history",
    "searchset",
    "collection",
})
_VALID_WPAS_EVENT_CODES = frozenset({
    "REFERRAL",
    "SURGERY",
    "SURGERY-PROC",
    "SURGERY-PERF",
    "SURGERY-DN",
    "PREOP",
    "PREOP-AS",
    "PREOP-VIS",
    "PREOP-AR",
    "INPATIENT",
    "CANCELLED",
    "PREREAD",
})
_RISP_ADT_TRIGGERS = frozenset({"A28", "A31", "A40"})
_RISP_ORU_OMG_STRUCTURES = frozenset({"ORU_R01", "OMG_O19"})
_NORMALISE_XML_KEY_RE = re.compile(r"[^a-z0-9]")

_PORT_TO_FLOW: dict[int, ValidationProfile] = {
    2575: "phw",
    2577: "paris",
    2578: "chemo",
    2579: "pims",
    2583: "mosaiq",
}


@dataclass(frozen=True)
class ValidationIssue:
    """Single validation diagnostic with optional editor line and character offsets."""

    severity: ValidationSeverity
    code: str
    path: str
    message: str
    line: int | None = None
    start: int | None = None
    end: int | None = None
    source: str = "builtin"


@dataclass(frozen=True)
class ValidationReport:
    """Complete validation outcome for a single message under a given profile."""

    profile: ValidationProfile
    effective_profile: str
    detected_kind: str
    issues: tuple[ValidationIssue, ...]

    @property
    def error_count(self) -> int:
        return sum(1 for i in self.issues if i.severity == "error")

    @property
    def warning_count(self) -> int:
        return sum(1 for i in self.issues if i.severity == "warning")

    @property
    def info_count(self) -> int:
        return sum(1 for i in self.issues if i.severity == "info")

    @property
    def is_valid(self) -> bool:
        return self.error_count == 0

    @property
    def badge_label(self) -> str:
        if self.detected_kind.endswith("Empty"):
            return self.detected_kind
        if self.error_count > 0:
            suffix = "err" if self.error_count == 1 else "errs"
            return f"✗ {self.detected_kind} ({self.error_count} {suffix})"
        if self.warning_count > 0:
            suffix = "warn" if self.warning_count == 1 else "warns"
            return f"⚠ {self.detected_kind} ({self.warning_count} {suffix})"
        return f"✓ {self.detected_kind}"

    @property
    def badge_tone(self) -> str:
        if self.detected_kind.endswith("Empty"):
            return "muted"
        if self.error_count > 0:
            return "error"
        if self.warning_count > 0:
            return "warn"
        if self.detected_kind.startswith("FHIR"):
            return "info"
        return "ok"

    def format_text(self, message_name: str = "") -> str:
        """Format a human-readable Markdown summary for clipboard export."""
        header = f"Ultra7 Validation Report — {message_name}" if message_name else "Ultra7 Validation Report"
        status = (
            "VALID"
            if self.is_valid and self.warning_count == 0
            else (
                f"VALID WITH {self.warning_count} WARNING(S)"
                if self.is_valid
                else f"INVALID ({self.error_count} error(s), {self.warning_count} warning(s))"
            )
        )
        lines = [
            header,
            f"Status: {status}",
            f"Detected: {self.detected_kind}",
            f"Profile: {self.effective_profile}",
            "",
        ]
        if not self.issues:
            lines.append("No issues found.")
        else:
            for issue in self.issues:
                loc = f"Ln {issue.line} · " if issue.line is not None else ""
                path = f"{issue.path} — " if issue.path else ""
                lines.append(f"[{issue.severity.upper()}] {issue.code} ({loc}{issue.source}): {path}{issue.message}")
        return "\n".join(lines)


def infer_profile_from_endpoint(endpoint: Endpoint | None) -> ValidationProfile:
    """Suggest the matching NHS Wales Integration Hub validation profile from an Endpoint."""
    if endpoint is None or not endpoint.is_configured:
        return "auto"
    if endpoint.kind == "mllp":
        return _PORT_TO_FLOW.get(endpoint.port, "auto") if endpoint.port is not None else "auto"
    url_low = (endpoint.url or "").lower()
    try:
        parsed = urlparse(url_low)
        port = parsed.port
    except ValueError:
        return "auto"
    if port == 8084 or "/proms" in url_low:
        return "proms_xml"
    if port == 8085 or "/risp" in url_low:
        return "risp"
    if port == 8086 or "/fhir" in url_low or "$process-message" in url_low:
        return "fhir"
    return "auto"


def validate_message(
    content: str,
    fmt: MessageFormat,
    *,
    profile: ValidationProfile = "auto",
    endpoint: Endpoint | None = None,
    include_schema: bool = True,
) -> ValidationReport:
    """Validate a single message payload and return a structured ``ValidationReport``."""
    stripped = content.strip()
    if not stripped:
        return ValidationReport(
            profile=profile,
            effective_profile=VALIDATION_PROFILE_LABELS.get(profile, profile),
            detected_kind=f"{fmt.upper()} · Empty",
            issues=(),
        )

    effective_profile: ValidationProfile = profile
    if profile == "auto" and endpoint is not None:
        inferred = infer_profile_from_endpoint(endpoint)
        # Only adopt an endpoint profile that is compatible with the message's format
        if _profile_compatible_with_format(inferred, fmt):
            effective_profile = inferred

    if fmt == "json":
        return _validate_json(content, effective_profile, profile, include_schema=include_schema)
    if fmt == "xml":
        return _validate_xml(content, effective_profile, profile, include_schema=include_schema)
    return _validate_hl7(content, effective_profile, profile, include_schema=include_schema)


def validate_project_messages(
    messages: list[Message],
    *,
    profile: ValidationProfile = "auto",
    endpoint: Endpoint | None = None,
    include_schema: bool = True,
    enabled_only: bool = False,
) -> list[tuple[int, Message, ValidationReport]]:
    """Validate multiple messages (e.g. an entire project) and return ``(index, msg, report)`` tuples."""
    results: list[tuple[int, Message, ValidationReport]] = []
    for idx, msg in enumerate(messages):
        if enabled_only and not msg.enabled:
            continue
        report = validate_message(
            msg.content,
            msg.format,
            profile=profile,
            endpoint=endpoint,
            include_schema=include_schema,
        )
        results.append((idx, msg, report))
    return results


def _profile_compatible_with_format(profile: ValidationProfile, fmt: MessageFormat) -> bool:
    if profile == "auto":
        return True
    if profile == "fhir":
        return fmt in ("json", "xml")
    if profile == "proms_xml":
        return fmt == "xml"
    if profile == "risp":
        return fmt in ("hl7", "json")
    return fmt == "hl7"


# ---------------------------------------------------------------------------
# Line / offset helpers
# ---------------------------------------------------------------------------

def _offset_to_line(content: str, offset: int) -> int:
    return content.count("\n", 0, max(0, offset)) + 1


def _find_xml_tag_line(content: str, tag_name: str) -> tuple[int | None, int | None, int | None]:
    pattern = re.compile(rf"<(?:[A-Za-z_][\w.-]*:)?{re.escape(tag_name)}\b", re.IGNORECASE)
    match = pattern.search(content)
    if match is None:
        return None, None, None
    return _offset_to_line(content, match.start()), match.start(), match.end()


def _find_value_line(content: str, needle: str) -> tuple[int | None, int | None, int | None]:
    if not needle:
        return None, None, None
    idx = content.find(needle)
    if idx < 0:
        return None, None, None
    return _offset_to_line(content, idx), idx, idx + len(needle)


# ---------------------------------------------------------------------------
# HL7 v2.x ER7 validator (built-in + RISP + hl7_validation_lib XSD/Standard)
# ---------------------------------------------------------------------------

def _split_hl7_segments_with_spans(content: str) -> list[tuple[str, int, int, int]]:
    """Return ``(segment_text, line_num, start_offset, end_offset)`` for each non-empty HL7 line."""
    segments: list[tuple[str, int, int, int]] = []
    pos = 0
    line_num = 1
    for raw_line in re.split(r"(\r\n|\r|\n)", content):
        if raw_line in ("\r\n", "\r", "\n"):
            pos += len(raw_line)
            line_num += 1
            continue
        start = pos
        end = pos + len(raw_line)
        if raw_line.strip():
            segments.append((raw_line, line_num, start, end))
        pos = end
    return segments


def _hl7_field_span(seg_text: str, seg_start: int, field_sep: str, field_index: int) -> tuple[int, int]:
    """Compute character ``(start, end)`` of 1-based HL7 field *field_index* within *seg_text*."""
    seg_id = seg_text[:3]
    parts = seg_text.split(field_sep)
    # For MSH, field 1 is the separator itself and parts[1] is MSH-2 (encoding chars)
    part_idx = field_index - 1 if seg_id == "MSH" else field_index
    if part_idx < 0 or part_idx >= len(parts):
        return seg_start, seg_start + len(seg_text)
    offset = seg_start
    for i in range(part_idx):
        offset += len(parts[i]) + len(field_sep)
    val = parts[part_idx]
    return offset, offset + max(len(val), 1)


def _validate_hl7(
    content: str,
    effective_profile: ValidationProfile,
    requested_profile: ValidationProfile,
    *,
    include_schema: bool,
    path_prefix: str = "",
) -> ValidationReport:
    issues: list[ValidationIssue] = []
    segments = _split_hl7_segments_with_spans(content)
    prefix = f"{path_prefix} · " if path_prefix else ""

    if not segments:
        return ValidationReport(
            profile=requested_profile,
            effective_profile=VALIDATION_PROFILE_LABELS.get(effective_profile, effective_profile),
            detected_kind="HL7 · Empty",
            issues=(),
        )

    first_seg, first_line, first_start, first_end = segments[0]
    if not first_seg.startswith("MSH") or len(first_seg) < 4:
        issues.append(
            ValidationIssue(
                severity="error",
                code="HL7-MSH-MISSING",
                path=f"{prefix}MSH",
                message=(
                    "HL7 message must begin with an MSH header segment followed by a field separator "
                    "(e.g. MSH|^~\\&|)."
                ),
                line=first_line,
                start=first_start,
                end=first_end,
            )
        )
        return ValidationReport(
            profile=requested_profile,
            effective_profile=VALIDATION_PROFILE_LABELS.get(effective_profile, effective_profile),
            detected_kind="HL7 · No MSH",
            issues=tuple(issues),
        )

    field_sep = first_seg[3]
    msh_parts = first_seg.split(field_sep)
    encoding_chars = msh_parts[1] if len(msh_parts) > 1 else ""
    comp_sep = encoding_chars[0] if len(encoding_chars) >= 1 else "^"
    rep_sep = encoding_chars[1] if len(encoding_chars) >= 2 else "~"

    if encoding_chars != "^~\\&":
        s, e = _hl7_field_span(first_seg, first_start, field_sep, 2)
        issues.append(
            ValidationIssue(
                severity="warning" if len(encoding_chars) == 4 else "error",
                code="HL7-MSH2-ENC",
                path=f"{prefix}MSH-2",
                message=(
                    f"Non-standard HL7 encoding characters '{encoding_chars}' (expected '^~\\&')."
                    if len(encoding_chars) == 4
                    else f"MSH-2 encoding characters must be 4 characters (got '{encoding_chars}')."
                ),
                line=first_line,
                start=s,
                end=e,
            )
        )

    def _msh(field_num: int) -> str:
        idx = field_num - 1
        return msh_parts[idx].strip() if len(msh_parts) > idx else ""

    msh3 = _msh(3)
    msh5 = _msh(5)
    msh7 = _msh(7)
    msh9 = _msh(9)
    msh10 = _msh(10)
    msh11 = _msh(11)
    msh12 = _msh(12)

    if not msh3:
        s, e = _hl7_field_span(first_seg, first_start, field_sep, 3)
        issues.append(
            ValidationIssue(
                severity="warning",
                code="HL7-MSH3-EMPTY",
                path=f"{prefix}MSH-3",
                message="MSH-3 (Sending Application) is empty.",
                line=first_line,
                start=s,
                end=e,
            )
        )

    if not msh5:
        s, e = _hl7_field_span(first_seg, first_start, field_sep, 5)
        issues.append(
            ValidationIssue(
                severity="warning",
                code="HL7-MSH5-EMPTY",
                path=f"{prefix}MSH-5",
                message="MSH-5 (Receiving Application) is empty.",
                line=first_line,
                start=s,
                end=e,
            )
        )

    if not msh7:
        s, e = _hl7_field_span(first_seg, first_start, field_sep, 7)
        issues.append(
            ValidationIssue(
                severity="warning",
                code="HL7-MSH7-EMPTY",
                path=f"{prefix}MSH-7",
                message="MSH-7 (Date/Time of Message) is empty.",
                line=first_line,
                start=s,
                end=e,
            )
        )
    elif not _HL7_TS_RE.match(msh7.split(comp_sep)[0]):
        s, e = _hl7_field_span(first_seg, first_start, field_sep, 7)
        issues.append(
            ValidationIssue(
                severity="error",
                code="HL7-MSH7-FORMAT",
                path=f"{prefix}MSH-7",
                message=f"MSH-7 timestamp '{msh7}' is not a valid HL7 DTM value (expected YYYY[MM[DD[HH[MM[SS]]]]]).",
                line=first_line,
                start=s,
                end=e,
            )
        )

    msh9_comps = msh9.split(comp_sep) if msh9 else []
    msg_code = msh9_comps[0] if len(msh9_comps) >= 1 else ""
    trigger = msh9_comps[1] if len(msh9_comps) >= 2 else ""
    structure = msh9_comps[2] if len(msh9_comps) >= 3 else (f"{msg_code}_{trigger}" if msg_code and trigger else "")
    if not msg_code or not trigger:
        s, e = _hl7_field_span(first_seg, first_start, field_sep, 9)
        issues.append(
            ValidationIssue(
                severity="error",
                code="HL7-MSH9-MISSING",
                path=f"{prefix}MSH-9",
                message="MSH-9 (Message Type) must specify both message code and trigger event (e.g. ADT^A01).",
                line=first_line,
                start=s,
                end=e,
            )
        )

    if not msh10:
        s, e = _hl7_field_span(first_seg, first_start, field_sep, 10)
        issues.append(
            ValidationIssue(
                severity="error",
                code="HL7-MSH10-EMPTY",
                path=f"{prefix}MSH-10",
                message="MSH-10 (Message Control ID) is required by HL7 v2.x.",
                line=first_line,
                start=s,
                end=e,
            )
        )

    if not msh11:
        s, e = _hl7_field_span(first_seg, first_start, field_sep, 11)
        issues.append(
            ValidationIssue(
                severity="warning",
                code="HL7-MSH11-EMPTY",
                path=f"{prefix}MSH-11",
                message="MSH-11 (Processing ID) is empty (expected P, T, or D).",
                line=first_line,
                start=s,
                end=e,
            )
        )
    elif msh11.split(comp_sep)[0] not in _VALID_HL7_PROCESSING_IDS:
        s, e = _hl7_field_span(first_seg, first_start, field_sep, 11)
        issues.append(
            ValidationIssue(
                severity="warning",
                code="HL7-MSH11-VALUE",
                path=f"{prefix}MSH-11",
                message=f"MSH-11 Processing ID '{msh11}' is not a standard HL7 value (P, T, or D).",
                line=first_line,
                start=s,
                end=e,
            )
        )

    msh12_ver = msh12.split(comp_sep)[0] if msh12 else ""
    if not msh12_ver:
        s, e = _hl7_field_span(first_seg, first_start, field_sep, 12)
        issues.append(
            ValidationIssue(
                severity="error",
                code="HL7-MSH12-EMPTY",
                path=f"{prefix}MSH-12",
                message="MSH-12 (Version ID) is required (e.g. 2.5 or 2.5.1).",
                line=first_line,
                start=s,
                end=e,
            )
        )
    elif msh12_ver not in _KNOWN_HL7_VERSIONS:
        s, e = _hl7_field_span(first_seg, first_start, field_sep, 12)
        issues.append(
            ValidationIssue(
                severity="warning",
                code="HL7-MSH12-VERSION",
                path=f"{prefix}MSH-12",
                message=(
                    f"Unrecognised HL7 version '{msh12_ver}' "
                    f"(expected one of {', '.join(sorted(_KNOWN_HL7_VERSIONS))})."
                ),
                line=first_line,
                start=s,
                end=e,
            )
        )

    # Walk all segments: check segment IDs, track presence, and validate PID clinical fields
    present_segments: dict[str, tuple[int, int, int]] = {}
    for seg_text, line_num, seg_start, seg_end in segments:
        seg_parts = seg_text.split(field_sep)
        seg_id = seg_parts[0]
        if not _HL7_SEGMENT_ID_RE.match(seg_id):
            issues.append(
                ValidationIssue(
                    severity="error",
                    code="HL7-SEG-ID",
                    path=f"{prefix}Line {line_num}",
                    message=f"Invalid HL7 segment ID '{seg_id}' (expected 3 uppercase alphanumeric characters).",
                    line=line_num,
                    start=seg_start,
                    end=min(seg_start + max(len(seg_id), 1), seg_end),
                )
            )
            continue
        present_segments.setdefault(seg_id, (line_num, seg_start, seg_end))

        if seg_id == "PID":
            _validate_hl7_pid(seg_text, seg_parts, line_num, seg_start, field_sep, comp_sep, rep_sep, prefix, issues)

    # Expected segments by message type
    if msg_code == "ADT":
        if "PID" not in present_segments:
            issues.append(
                ValidationIssue(
                    severity="error",
                    code="HL7-SEG-MISSING",
                    path=f"{prefix}PID",
                    message=f"ADT^{trigger} message is missing a required PID segment.",
                    line=first_line,
                )
            )
        if trigger in ("A40", "A39") and "MRG" not in present_segments:
            issues.append(
                ValidationIssue(
                    severity="error",
                    code="HL7-SEG-MISSING",
                    path=f"{prefix}MRG",
                    message=f"ADT^{trigger} merge message is missing a required MRG segment.",
                    line=first_line,
                )
            )
        if trigger in ("A01", "A04", "A05", "A08", "A28", "A31") and "EVN" not in present_segments:
            issues.append(
                ValidationIssue(
                    severity="warning",
                    code="HL7-EVN-MISSING",
                    path=f"{prefix}EVN",
                    message=f"ADT^{trigger} message does not contain an EVN segment.",
                    line=first_line,
                )
            )
    elif msg_code == "ORU":
        for req_seg in ("PID", "OBR"):
            if req_seg not in present_segments:
                issues.append(
                    ValidationIssue(
                        severity="error",
                        code="HL7-SEG-MISSING",
                        path=f"{prefix}{req_seg}",
                        message=f"ORU^{trigger} message is missing a required {req_seg} segment.",
                        line=first_line,
                    )
                )
        if "OBX" not in present_segments:
            issues.append(
                ValidationIssue(
                    severity="warning",
                    code="HL7-OBX-MISSING",
                    path=f"{prefix}OBX",
                    message=f"ORU^{trigger} result message has no OBX observation segments.",
                    line=first_line,
                )
            )

    # RISP custom rules (matches servers/rest_server/rest_server/hl7/custom_validation/risp_validation.py)
    if effective_profile == "risp":
        _validate_risp_rules(
            first_seg=first_seg,
            first_line=first_line,
            first_start=first_start,
            field_sep=field_sep,
            msh3=msh3.split(comp_sep)[0] if msh3 else "",
            msh12_ver=msh12_ver,
            trigger=trigger,
            structure=structure,
            prefix=prefix,
            issues=issues,
        )

    # Deep schema validation via shared_libs/hl7_validation
    if include_schema and HAS_HL7_VALIDATION_LIB:
        er7_cr = "\r".join(seg_text for seg_text, _, _, _ in segments)
        if effective_profile in FLOW_XSD_PROFILES:
            _run_hl7_flow_xsd(er7_cr, effective_profile, present_segments, prefix, issues)
        elif effective_profile == "risp" and structure in _RISP_ORU_OMG_STRUCTURES:
            _run_hl7_structure_xsd(er7_cr, "2_5_1", f"{structure}_2_5_1", present_segments, prefix, issues)
        elif effective_profile == "standard":
            _run_hl7_standard(er7_cr, msh12_ver or "2.5", first_line, prefix, issues)

    msg_type_label = extract_hl7_message_type(content)
    detected = f"HL7 · {msg_type_label}" if msg_type_label else "HL7"
    eff_label = (
        f"{VALIDATION_PROFILE_LABELS[effective_profile]}"
        if effective_profile != "auto"
        else f"HL7 v{msh12_ver or '2.x'} (Built-in)"
    )
    return ValidationReport(
        profile=requested_profile,
        effective_profile=eff_label,
        detected_kind=detected,
        issues=tuple(issues),
    )


def _validate_hl7_pid(
    seg_text: str,
    seg_parts: list[str],
    line_num: int,
    seg_start: int,
    field_sep: str,
    comp_sep: str,
    rep_sep: str,
    prefix: str,
    issues: list[ValidationIssue],
) -> None:
    # PID-3 Patient Identifier List -> verify Mod-11 check digit on NHS numbers
    if len(seg_parts) > 3 and seg_parts[3].strip():
        s, e = _hl7_field_span(seg_text, seg_start, field_sep, 3)
        for rep_idx, rep in enumerate(seg_parts[3].split(rep_sep), start=1):
            comps = rep.split(comp_sep)
            id_val = comps[0].strip() if comps else ""
            authority = comps[3].upper() if len(comps) > 3 else ""
            id_type = comps[4].upper() if len(comps) > 4 else ""
            is_nhs_candidate = "NHS" in authority or id_type in ("NH", "NHS")
            if id_val and is_nhs_candidate and not is_valid_nhs_number(id_val):
                issues.append(
                    ValidationIssue(
                        severity="error",
                        code="NHS-MOD11",
                        path=f"{prefix}PID-3[{rep_idx}].1",
                        message=f"NHS number '{id_val}' fails Mod-11 checksum validation.",
                        line=line_num,
                        start=s,
                        end=e,
                    )
                )
    else:
        s, e = _hl7_field_span(seg_text, seg_start, field_sep, 3)
        issues.append(
            ValidationIssue(
                severity="warning",
                code="HL7-PID3-EMPTY",
                path=f"{prefix}PID-3",
                message="PID-3 (Patient Identifier List) is empty.",
                line=line_num,
                start=s,
                end=e,
            )
        )

    # PID-7 Date/Time of Birth
    if len(seg_parts) > 7 and seg_parts[7].strip():
        dob = seg_parts[7].strip().split(comp_sep)[0]
        if not _HL7_TS_RE.match(dob):
            s, e = _hl7_field_span(seg_text, seg_start, field_sep, 7)
            issues.append(
                ValidationIssue(
                    severity="warning",
                    code="HL7-PID7-FORMAT",
                    path=f"{prefix}PID-7",
                    message=f"PID-7 Date of Birth '{dob}' is not a valid HL7 date/timestamp.",
                    line=line_num,
                    start=s,
                    end=e,
                )
            )

    # PID-19 SSN / NHS Number (legacy field)
    if len(seg_parts) > 19 and seg_parts[19].strip():
        nhs19 = seg_parts[19].strip()
        if nhs19.replace(" ", "").isdigit() and not is_valid_nhs_number(nhs19):
            s, e = _hl7_field_span(seg_text, seg_start, field_sep, 19)
            issues.append(
                ValidationIssue(
                    severity="error",
                    code="NHS-MOD11",
                    path=f"{prefix}PID-19",
                    message=f"PID-19 NHS number '{nhs19}' fails Mod-11 checksum validation.",
                    line=line_num,
                    start=s,
                    end=e,
                )
            )


def _validate_risp_rules(
    *,
    first_seg: str,
    first_line: int,
    first_start: int,
    field_sep: str,
    msh3: str,
    msh12_ver: str,
    trigger: str,
    structure: str,
    prefix: str,
    issues: list[ValidationIssue],
) -> None:
    if msh12_ver != "2.5.1":
        s, e = _hl7_field_span(first_seg, first_start, field_sep, 12)
        issues.append(
            ValidationIssue(
                severity="error",
                code="RISP-VERSION",
                path=f"{prefix}MSH-12",
                message=f"RISP requires HL7 version '2.5.1' (got '{msh12_ver or '<empty>'}').",
                line=first_line,
                start=s,
                end=e,
                source="risp",
            )
        )
    if trigger in _RISP_ADT_TRIGGERS:
        if msh3 != "349":
            s, e = _hl7_field_span(first_seg, first_start, field_sep, 3)
            issues.append(
                ValidationIssue(
                    severity="error",
                    code="RISP-MSH3",
                    path=f"{prefix}MSH-3",
                    message=f"RISP ADT^{trigger} requires sending facility MSH-3 = '349' (got '{msh3 or '<empty>'}').",
                    line=first_line,
                    start=s,
                    end=e,
                    source="risp",
                )
            )
    elif structure in _RISP_ORU_OMG_STRUCTURES:
        if not (msh3.isdigit() and 350 <= int(msh3) <= 358):
            s, e = _hl7_field_span(first_seg, first_start, field_sep, 3)
            issues.append(
                ValidationIssue(
                    severity="error",
                    code="RISP-MSH3",
                    path=f"{prefix}MSH-3",
                    message=(
                        f"RISP {structure} requires sending facility MSH-3 in range 350–358 "
                        f"(got '{msh3 or '<empty>'}')."
                    ),
                    line=first_line,
                    start=s,
                    end=e,
                    source="risp",
                )
            )
    else:
        s, e = _hl7_field_span(first_seg, first_start, field_sep, 9)
        issues.append(
            ValidationIssue(
                severity="error",
                code="RISP-TYPE",
                path=f"{prefix}MSH-9",
                message=(
                    f"Unsupported RISP message type '{structure or trigger or '<empty>'}' "
                    "(expected ADT A28/A31/A40 or ORU_R01/OMG_O19)."
                ),
                line=first_line,
                start=s,
                end=e,
                source="risp",
            )
        )


def _locate_xpath_segment(
    xpath: str, present_segments: dict[str, tuple[int, int, int]]
) -> tuple[int | None, int | None, int | None]:
    for part in reversed(xpath.split("/")):
        clean = part.split("[", 1)[0].split(".", 1)[0].strip()
        if clean in present_segments:
            return present_segments[clean]
    return None, None, None


def _append_xsd_error_lines(
    raw_error: str,
    code: str,
    source: str,
    present_segments: dict[str, tuple[int, int, int]],
    prefix: str,
    issues: list[ValidationIssue],
) -> None:
    for err_line in [ln.strip() for ln in raw_error.splitlines() if ln.strip()]:
        path_match = _XPATH_SEG_RE.search(err_line)
        xpath = path_match.group(1).strip() if path_match else ""
        line_num, start, end = _locate_xpath_segment(xpath, present_segments) if xpath else (None, None, None)
        clean_msg = _XPATH_SEG_RE.sub("", err_line).strip() if path_match else err_line
        issues.append(
            ValidationIssue(
                severity="error",
                code=code,
                path=f"{prefix}{xpath}" if xpath else f"{prefix}XSD",
                message=clean_msg,
                line=line_num,
                start=start,
                end=end,
                source=source,
            )
        )


def _run_hl7_flow_xsd(
    er7_cr: str,
    flow_name: str,
    present_segments: dict[str, tuple[int, int, int]],
    prefix: str,
    issues: list[ValidationIssue],
) -> None:
    if _hl7_val is None:
        return
    try:
        _hl7_val.validate_er7_with_flow_schema(er7_cr, flow_name)
    except ValueError as exc:
        available = ""
        if _list_flow_schemas is not None:
            schemas = [k for k in sorted(_list_flow_schemas(flow_name).keys()) if not k[0].isdigit()]
            if schemas:
                available = f" Available flow schemas: {', '.join(schemas)}."
        issues.append(
            ValidationIssue(
                severity="warning",
                code="HL7-XSD-NO-SCHEMA",
                path=f"{prefix}MSH-9",
                message=f"{exc}.{available}" if available and str(exc).endswith(")") is False else str(exc),
                line=1,
                source="hl7_xsd",
            )
        )
    except _hl7_val.XmlValidationError as exc:
        _append_xsd_error_lines(str(exc), "HL7-XSD", "hl7_xsd", present_segments, prefix, issues)
    except Exception as exc:  # noqa: BLE001
        issues.append(
            ValidationIssue(
                severity="error",
                code="HL7-XSD",
                path=f"{prefix}XSD",
                message=str(exc),
                line=1,
                source="hl7_xsd",
            )
        )


def _run_hl7_structure_xsd(
    er7_cr: str,
    schema_dir: str,
    schema_name: str,
    present_segments: dict[str, tuple[int, int, int]],
    prefix: str,
    issues: list[ValidationIssue],
) -> None:
    if _hl7_val is None or _parse_er7_message is None:
        return
    try:
        parsed_msg = _parse_er7_message(er7_cr, find_groups=False)
        val_result = _hl7_val.validate_and_convert_parsed_message_with_structure_schema(
            parsed_msg, er7_cr, schema_dir, schema_name
        )
        if not val_result.is_valid:
            _append_xsd_error_lines(
                val_result.error_message or "XML schema validation failed",
                "HL7-XSD",
                "hl7_xsd",
                present_segments,
                prefix,
                issues,
            )
    except ValueError as exc:
        issues.append(
            ValidationIssue(
                severity="warning",
                code="HL7-XSD-NO-SCHEMA",
                path=f"{prefix}MSH-9",
                message=str(exc),
                line=1,
                source="hl7_xsd",
            )
        )
    except _hl7_val.XmlValidationError as exc:
        _append_xsd_error_lines(str(exc), "HL7-XSD", "hl7_xsd", present_segments, prefix, issues)
    except Exception as exc:  # noqa: BLE001
        issues.append(
            ValidationIssue(
                severity="error",
                code="HL7-XSD",
                path=f"{prefix}XSD",
                message=str(exc),
                line=1,
                source="hl7_xsd",
            )
        )


def _run_hl7_standard(
    er7_cr: str,
    version: str,
    first_line: int,
    prefix: str,
    issues: list[ValidationIssue],
) -> None:
    if _hl7_val is None:
        return
    if version not in _STANDARD_HL7_VERSIONS:
        issues.append(
            ValidationIssue(
                severity="warning",
                code="HL7-STD-VERSION",
                path=f"{prefix}MSH-12",
                message=(
                    f"hl7apy standard validation supports versions {', '.join(sorted(_STANDARD_HL7_VERSIONS))} "
                    f"(message declares '{version}')."
                ),
                line=first_line,
                source="hl7_standard",
            )
        )
        return
    try:
        _hl7_val.validate_er7_with_standard(er7_cr, version)
    except _hl7_val.XmlValidationError as exc:
        issues.append(
            ValidationIssue(
                severity="error",
                code="HL7-STD",
                path=f"{prefix}HL7 v{version}",
                message=str(exc),
                line=first_line,
                source="hl7_standard",
            )
        )


# ---------------------------------------------------------------------------
# JSON / FHIR JSON / RISP JSON validator
# ---------------------------------------------------------------------------

def _index_structure_paths(nodes: list[StructureNode]) -> dict[str, StructureNode]:
    index: dict[str, StructureNode] = {}

    def _walk(node: StructureNode) -> None:
        if node.path and node.path not in index:
            index[node.path] = node
        for child in node.children:
            _walk(child)

    for root in nodes:
        _walk(root)
    return index


def _validate_json(
    content: str,
    effective_profile: ValidationProfile,
    requested_profile: ValidationProfile,
    *,
    include_schema: bool,
) -> ValidationReport:
    try:
        parsed = json.loads(content)
    except json.JSONDecodeError as exc:
        return ValidationReport(
            profile=requested_profile,
            effective_profile=VALIDATION_PROFILE_LABELS.get(effective_profile, effective_profile),
            detected_kind=f"JSON Ln {exc.lineno}",
            issues=(
                ValidationIssue(
                    severity="error",
                    code="JSON-SYNTAX",
                    path=f"Line {exc.lineno}, Col {exc.colno}",
                    message=f"Invalid JSON syntax: {exc.msg}",
                    line=exc.lineno,
                    start=exc.pos,
                    end=min(exc.pos + 1, len(content)),
                ),
            ),
        )

    # RISP REST JSON envelope: {"messageContent": "MSH|..."}
    has_risp_str = isinstance(parsed, dict) and isinstance(parsed.get("messageContent"), str)
    if effective_profile == "risp" and (not has_risp_str or not parsed["messageContent"].strip()):
        mc_line, mc_start, mc_end = _find_value_line(content, '"messageContent"')
        return ValidationReport(
            profile=requested_profile,
            effective_profile=VALIDATION_PROFILE_LABELS["risp"],
            detected_kind="RISP JSON",
            issues=(
                ValidationIssue(
                    severity="error",
                    code="RISP-ENVELOPE",
                    path="$.messageContent",
                    message=(
                        "RISP REST JSON payload must be an object containing a non-empty "
                        "string 'messageContent' field."
                    ),
                    line=mc_line or 1,
                    start=mc_start,
                    end=mc_end,
                    source="risp",
                ),
            ),
        )

    if has_risp_str:
        inner_hl7 = parsed["messageContent"]
        inner_profile: ValidationProfile = (
            effective_profile if effective_profile in (*FLOW_XSD_PROFILES, "risp", "standard") else "risp"
        )
        inner_report = _validate_hl7(
            inner_hl7,
            inner_profile,
            requested_profile,
            include_schema=include_schema,
            path_prefix="$.messageContent",
        )
        # Re-map line numbers onto the JSON line containing "messageContent"
        mc_line, mc_start, mc_end = _find_value_line(content, '"messageContent"')
        remapped = tuple(
            ValidationIssue(
                severity=iss.severity,
                code=iss.code,
                path=iss.path,
                message=iss.message,
                line=mc_line,
                start=mc_start,
                end=mc_end,
                source=iss.source,
            )
            for iss in inner_report.issues
        )
        hl7_type = extract_hl7_message_type(inner_hl7)
        detected = f"RISP JSON · {hl7_type}" if hl7_type else "RISP JSON"
        return ValidationReport(
            profile=requested_profile,
            effective_profile=VALIDATION_PROFILE_LABELS.get(inner_profile, inner_profile),
            detected_kind=detected,
            issues=remapped,
        )

    fhir_info = inspect_fhir(content, "json")
    if fhir_info.is_fhir or effective_profile == "fhir":
        return _validate_fhir_json(content, parsed, fhir_info.badge_label, requested_profile)

    return ValidationReport(
        profile=requested_profile,
        effective_profile="JSON (Syntax)",
        detected_kind="JSON",
        issues=(),
    )


def _validate_fhir_json(
    content: str,
    parsed: Any,
    fhir_badge: str,
    requested_profile: ValidationProfile,
) -> ValidationReport:
    issues: list[ValidationIssue] = []
    nodes, _ = parse_json_structure(content)
    path_index = _index_structure_paths(nodes)

    def _loc(path: str) -> tuple[int | None, int | None, int | None]:
        node = path_index.get(path)
        if node is None:
            return None, None, None
        return _offset_to_line(content, node.start), node.start, node.end

    if not isinstance(parsed, dict):
        issues.append(
            ValidationIssue(
                severity="error",
                code="FHIR-ROOT",
                path="$",
                message="FHIR JSON payload must be a JSON object with a 'resourceType' property.",
                line=1,
                source="fhir",
            )
        )
        return ValidationReport(
            profile=requested_profile,
            effective_profile="FHIR R4 / R4B (JSON)",
            detected_kind="FHIR",
            issues=tuple(issues),
        )

    rtype = parsed.get("resourceType")
    if not isinstance(rtype, str) or rtype not in KNOWN_FHIR_RESOURCES:
        line, start, end = _loc("$.resourceType")
        issues.append(
            ValidationIssue(
                severity="error",
                code="FHIR-RESOURCE-TYPE",
                path="$.resourceType",
                message=f"Missing or unknown FHIR R4/R4B resourceType '{rtype or ''}'.",
                line=line or 1,
                start=start,
                end=end,
                source="fhir",
            )
        )
        return ValidationReport(
            profile=requested_profile,
            effective_profile="FHIR R4 / R4B (JSON)",
            detected_kind="FHIR",
            issues=tuple(issues),
        )

    # Validate Bundle envelope & build strict reference index
    bundle_refs: set[str] = set()
    if rtype == "Bundle":
        btype = parsed.get("type")
        if not isinstance(btype, str) or btype not in _VALID_BUNDLE_TYPES:
            line, start, end = _loc("$.type")
            issues.append(
                ValidationIssue(
                    severity="error",
                    code="FHIR-BUNDLE-TYPE",
                    path="$.type",
                    message=f"Bundle.type must be a valid FHIR BundleType (got '{btype or ''}').",
                    line=line or 1,
                    start=start,
                    end=end,
                    source="fhir",
                )
            )
        entries = parsed.get("entry")
        if not isinstance(entries, list) or not entries:
            line, start, end = _loc("$.entry")
            issues.append(
                ValidationIssue(
                    severity="error" if btype == "message" else "warning",
                    code="FHIR-BUNDLE-EMPTY",
                    path="$.entry",
                    message="Bundle has no entries.",
                    line=line or 1,
                    start=start,
                    end=end,
                    source="fhir",
                )
            )
        else:
            for idx, entry in enumerate(entries):
                epath = f"$.entry[{idx}]"
                if not isinstance(entry, dict):
                    line, start, end = _loc(epath)
                    issues.append(
                        ValidationIssue(
                            severity="error",
                            code="FHIR-ENTRY-TYPE",
                            path=epath,
                            message="Bundle entry must be a JSON object.",
                            line=line,
                            start=start,
                            end=end,
                            source="fhir",
                        )
                    )
                    continue
                full_url = entry.get("fullUrl")
                if isinstance(full_url, str) and full_url:
                    bundle_refs.add(full_url)
                elif btype == "message":
                    line, start, end = _loc(epath)
                    issues.append(
                        ValidationIssue(
                            severity="warning",
                            code="FHIR-FULLURL-MISSING",
                            path=f"{epath}.fullUrl",
                            message=(
                                "Message Bundle entry is missing 'fullUrl' "
                                "(needed for urn:uuid reference resolution)."
                            ),
                            line=line,
                            start=start,
                            end=end,
                            source="fhir",
                        )
                    )
                res = entry.get("resource")
                req_obj = entry.get("request")
                req_method = str(req_obj.get("method", "")).upper() if isinstance(req_obj, dict) else ""
                resource_optional = (
                    btype in ("transaction-response", "batch-response")
                    or (btype in ("transaction", "batch") and req_method in ("DELETE", "GET", "HEAD"))
                )
                if res is None:
                    if not resource_optional:
                        line, start, end = _loc(epath)
                        issues.append(
                            ValidationIssue(
                                severity="error",
                                code="FHIR-ENTRY-RESOURCE",
                                path=f"{epath}.resource",
                                message="Bundle entry is missing a 'resource' object.",
                                line=line,
                                start=start,
                                end=end,
                                source="fhir",
                            )
                        )
                    continue
                if not isinstance(res, dict):
                    line, start, end = _loc(f"{epath}.resource")
                    issues.append(
                        ValidationIssue(
                            severity="error",
                            code="FHIR-ENTRY-RESOURCE",
                            path=f"{epath}.resource",
                            message="Bundle entry 'resource' must be a JSON object.",
                            line=line,
                            start=start,
                            end=end,
                            source="fhir",
                        )
                    )
                    continue
                res_type = res.get("resourceType")
                res_id = res.get("id")
                if isinstance(res_type, str) and isinstance(res_id, str) and res_type and res_id:
                    bundle_refs.add(f"{res_type}/{res_id}")
                if idx == 0 and btype == "message" and res_type != "MessageHeader":
                    line, start, end = _loc(f"{epath}.resource.resourceType")
                    issues.append(
                        ValidationIssue(
                            severity="error",
                            code="FHIR-MESSAGE-FIRST",
                            path=f"{epath}.resource.resourceType",
                            message=(
                                "FHIR message Bundle must have a 'MessageHeader' as entry[0] "
                                f"(found '{res_type or '<missing>'}')."
                            ),
                            line=line,
                            start=start,
                            end=end,
                            source="fhir",
                        )
                    )
                _validate_fhir_json_resource(res, f"{epath}.resource", _loc, issues)
    else:
        _validate_fhir_json_resource(parsed, "$", _loc, issues)

    # Walk the entire JSON tree for NHS number Mod-11 checks and Bundle urn:uuid reference integrity
    def _walk_fhir(node: Any, path: str) -> None:
        if isinstance(node, dict):
            sys_val = str(node.get("system", "")).lower()
            val = node.get("value")
            if "nhs-number" in sys_val and isinstance(val, str) and val.strip():
                if not is_valid_nhs_number(val):
                    line, start, end = _loc(f"{path}.value")
                    issues.append(
                        ValidationIssue(
                            severity="error",
                            code="NHS-MOD11",
                            path=f"{path}.value",
                            message=f"NHS number '{val}' fails Mod-11 checksum validation.",
                            line=line,
                            start=start,
                            end=end,
                            source="fhir",
                        )
                    )
            ref = node.get("reference")
            if rtype == "Bundle" and isinstance(ref, str) and ref.startswith("urn:uuid:"):
                if ref not in bundle_refs:
                    line, start, end = _loc(f"{path}.reference")
                    issues.append(
                        ValidationIssue(
                            severity="error",
                            code="FHIR-REF-UNRESOLVED",
                            path=f"{path}.reference",
                            message=f"Unresolved Bundle reference '{ref}' (no entry has matching fullUrl).",
                            line=line,
                            start=start,
                            end=end,
                            source="fhir",
                        )
                    )
            for k, v in node.items():
                _walk_fhir(v, f"{path}.{k}")
        elif isinstance(node, list):
            for idx, item in enumerate(node):
                _walk_fhir(item, f"{path}[{idx}]")

    _walk_fhir(parsed, "$")

    return ValidationReport(
        profile=requested_profile,
        effective_profile="FHIR R4 / R4B (JSON)",
        detected_kind=fhir_badge or f"FHIR · {rtype}",
        issues=tuple(issues),
    )


def _validate_fhir_json_resource(
    res: dict[str, Any],
    base_path: str,
    loc_fn: Any,
    issues: list[ValidationIssue],
) -> None:
    rtype = res.get("resourceType")
    if not isinstance(rtype, str) or rtype not in KNOWN_FHIR_RESOURCES:
        line, start, end = loc_fn(f"{base_path}.resourceType")
        issues.append(
            ValidationIssue(
                severity="error",
                code="FHIR-RESOURCE-TYPE",
                path=f"{base_path}.resourceType",
                message=f"Unknown FHIR R4/R4B resourceType '{rtype or ''}'.",
                line=line,
                start=start,
                end=end,
                source="fhir",
            )
        )
        return

    if rtype == "MessageHeader":
        if not res.get("eventCoding") and not res.get("eventUri"):
            line, start, end = loc_fn(base_path)
            issues.append(
                ValidationIssue(
                    severity="error",
                    code="FHIR-REQUIRED",
                    path=f"{base_path}.eventCoding",
                    message="MessageHeader requires 'eventCoding' or 'eventUri'.",
                    line=line,
                    start=start,
                    end=end,
                    source="fhir",
                )
            )
        src = res.get("source")
        if not isinstance(src, dict) or not src.get("endpoint"):
            line, start, end = loc_fn(f"{base_path}.source")
            issues.append(
                ValidationIssue(
                    severity="error",
                    code="FHIR-REQUIRED",
                    path=f"{base_path}.source.endpoint",
                    message="MessageHeader.source.endpoint is required.",
                    line=line,
                    start=start,
                    end=end,
                    source="fhir",
                )
            )
    elif rtype == "Patient":
        if not res.get("identifier") and not res.get("name"):
            line, start, end = loc_fn(base_path)
            issues.append(
                ValidationIssue(
                    severity="warning",
                    code="FHIR-PATIENT-ID",
                    path=base_path,
                    message="Patient resource has neither 'identifier' nor 'name'.",
                    line=line,
                    start=start,
                    end=end,
                    source="fhir",
                )
            )
        bdate = res.get("birthDate")
        if isinstance(bdate, str) and bdate.strip() and not _FHIR_DATE_RE.match(bdate.strip()):
            line, start, end = loc_fn(f"{base_path}.birthDate")
            issues.append(
                ValidationIssue(
                    severity="error",
                    code="FHIR-DATE-FORMAT",
                    path=f"{base_path}.birthDate",
                    message=f"Patient.birthDate '{bdate}' must use FHIR date format YYYY[-MM[-DD]].",
                    line=line,
                    start=start,
                    end=end,
                    source="fhir",
                )
            )
        ddt = res.get("deceasedDateTime")
        if isinstance(ddt, str) and ddt.strip() and not _FHIR_DATETIME_RE.match(ddt.strip()):
            line, start, end = loc_fn(f"{base_path}.deceasedDateTime")
            issues.append(
                ValidationIssue(
                    severity="error",
                    code="FHIR-DATETIME-FORMAT",
                    path=f"{base_path}.deceasedDateTime",
                    message=f"Patient.deceasedDateTime '{ddt}' is not a valid FHIR dateTime.",
                    line=line,
                    start=start,
                    end=end,
                    source="fhir",
                )
            )
    elif rtype == "ServiceRequest":
        for req in ("status", "intent", "subject"):
            if not res.get(req):
                line, start, end = loc_fn(base_path)
                issues.append(
                    ValidationIssue(
                        severity="error",
                        code="FHIR-REQUIRED",
                        path=f"{base_path}.{req}",
                        message=f"ServiceRequest.{req} is required.",
                        line=line,
                        start=start,
                        end=end,
                        source="fhir",
                    )
                )
    elif rtype == "Appointment":
        for req in ("status", "participant"):
            if not res.get(req):
                line, start, end = loc_fn(base_path)
                issues.append(
                    ValidationIssue(
                        severity="error",
                        code="FHIR-REQUIRED",
                        path=f"{base_path}.{req}",
                        message=f"Appointment.{req} is required.",
                        line=line,
                        start=start,
                        end=end,
                        source="fhir",
                    )
                )
    elif rtype == "Encounter":
        for req in ("status", "class"):
            if not res.get(req):
                line, start, end = loc_fn(base_path)
                issues.append(
                    ValidationIssue(
                        severity="error",
                        code="FHIR-REQUIRED",
                        path=f"{base_path}.{req}",
                        message=f"Encounter.{req} is required.",
                        line=line,
                        start=start,
                        end=end,
                        source="fhir",
                    )
                )
    elif rtype == "Procedure":
        for req in ("status", "subject"):
            if not res.get(req):
                line, start, end = loc_fn(base_path)
                issues.append(
                    ValidationIssue(
                        severity="error",
                        code="FHIR-REQUIRED",
                        path=f"{base_path}.{req}",
                        message=f"Procedure.{req} is required.",
                        line=line,
                        start=start,
                        end=end,
                        source="fhir",
                    )
                )
    elif rtype == "OperationOutcome":
        outcome = parse_operation_outcome(json.dumps(res))
        if outcome is not None and outcome.has_error:
            line, start, end = loc_fn(base_path)
            issues.append(
                ValidationIssue(
                    severity="warning",
                    code="FHIR-OUTCOME-ERROR",
                    path=base_path,
                    message=f"OperationOutcome contains error/fatal issue: {outcome.primary_text}",
                    line=line,
                    start=start,
                    end=end,
                    source="fhir",
                )
            )


# ---------------------------------------------------------------------------
# XML / FHIR XML / WPAS PROMS XML / SOAP XML validator
# ---------------------------------------------------------------------------

def _strip_ns(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def _validate_xml(
    content: str,
    effective_profile: ValidationProfile,
    requested_profile: ValidationProfile,
    *,
    include_schema: bool,
) -> ValidationReport:
    try:
        root = ET.fromstring(content)
    except ET.ParseError as exc:
        line = exc.position[0] if getattr(exc, "position", None) else 1
        return ValidationReport(
            profile=requested_profile,
            effective_profile=VALIDATION_PROFILE_LABELS.get(effective_profile, effective_profile),
            detected_kind=f"XML Ln {line}",
            issues=(
                ValidationIssue(
                    severity="error",
                    code="XML-SYNTAX",
                    path=f"Line {line}",
                    message=f"Malformed XML: {exc}",
                    line=line,
                ),
            ),
        )
    except DefusedXmlException as exc:
        return ValidationReport(
            profile=requested_profile,
            effective_profile=VALIDATION_PROFILE_LABELS.get(effective_profile, effective_profile),
            detected_kind="XML unsafe",
            issues=(
                ValidationIssue(
                    severity="error",
                    code="XML-UNSAFE",
                    path="XML",
                    message=f"Disallowed XML construct (DTD/entity): {exc}",
                    line=1,
                ),
            ),
        )

    root_local = _strip_ns(root.tag)
    fhir_info = inspect_fhir(content, "xml")
    if fhir_info.is_fhir or effective_profile == "fhir":
        return _validate_fhir_xml(content, root, fhir_info.badge_label, requested_profile)

    if root_local.lower() == "promseventrequest" or effective_profile == "proms_xml":
        return _validate_proms_xml(content, root, requested_profile)

    if root_local.lower() == "envelope":
        return _validate_soap_xml(content, root, requested_profile, include_schema=include_schema)

    return ValidationReport(
        profile=requested_profile,
        effective_profile="XML (Well-formedness)",
        detected_kind=f"XML · {root_local}",
        issues=(),
    )


def _validate_fhir_xml(
    content: str,
    root: Any,
    fhir_badge: str,
    requested_profile: ValidationProfile,
) -> ValidationReport:
    issues: list[ValidationIssue] = []
    tag = root.tag
    ns = tag[1:].split("}", 1)[0] if tag.startswith("{") and "}" in tag else ""
    local = _strip_ns(tag)

    if local not in KNOWN_FHIR_RESOURCES:
        issues.append(
            ValidationIssue(
                severity="error",
                code="FHIR-RESOURCE-TYPE",
                path=local,
                message=f"Unknown FHIR R4/R4B XML root resource '{local}'.",
                line=1,
                source="fhir",
            )
        )
        return ValidationReport(
            profile=requested_profile,
            effective_profile="FHIR R4 / R4B (XML)",
            detected_kind=f"XML · {local}",
            issues=tuple(issues),
        )

    if ns != FHIR_XML_NAMESPACE:
        issues.append(
            ValidationIssue(
                severity="warning",
                code="FHIR-XML-NS",
                path=local,
                message=f"FHIR XML root should declare xmlns=\"{FHIR_XML_NAMESPACE}\".",
                line=1,
                source="fhir",
            )
        )

    # Collect Bundle fullUrls for urn:uuid reference checks
    bundle_refs: set[str] = set()
    if local == "Bundle":
        btype = ""
        entries: list[Any] = []
        for child in root:
            cname = _strip_ns(child.tag)
            if cname == "type":
                btype = child.attrib.get("value", "")
            elif cname == "entry":
                entries.append(child)
        if btype not in _VALID_BUNDLE_TYPES:
            ln, st, en = _find_xml_tag_line(content, "type")
            issues.append(
                ValidationIssue(
                    severity="error",
                    code="FHIR-BUNDLE-TYPE",
                    path="Bundle/type",
                    message=f"Bundle.type must be a valid FHIR BundleType (got '{btype}').",
                    line=ln or 1,
                    start=st,
                    end=en,
                    source="fhir",
                )
            )
        if not entries:
            issues.append(
                ValidationIssue(
                    severity="error" if btype == "message" else "warning",
                    code="FHIR-BUNDLE-EMPTY",
                    path="Bundle/entry",
                    message="Bundle has no entries.",
                    line=1,
                    source="fhir",
                )
            )
        for idx, entry in enumerate(entries):
            res_elem: Any = None
            req_method = ""
            for child in entry:
                cname = _strip_ns(child.tag)
                if cname == "fullUrl" and child.attrib.get("value"):
                    bundle_refs.add(child.attrib["value"])
                elif cname == "request":
                    for rch in child:
                        if _strip_ns(rch.tag) == "method":
                            req_method = rch.attrib.get("value", "").upper()
                elif cname == "resource":
                    res_children = list(child)
                    if res_children:
                        res_elem = res_children[0]

            resource_optional = (
                btype in ("transaction-response", "batch-response")
                or (btype in ("transaction", "batch") and req_method in ("DELETE", "GET", "HEAD"))
            )
            if res_elem is None:
                if not resource_optional:
                    ln, st, en = _find_xml_tag_line(content, "entry")
                    issues.append(
                        ValidationIssue(
                            severity="error",
                            code="FHIR-ENTRY-RESOURCE",
                            path=f"Bundle/entry[{idx}]/resource",
                            message="Bundle entry is missing a <resource> element.",
                            line=ln or 1,
                            start=st,
                            end=en,
                            source="fhir",
                        )
                    )
                if idx == 0 and btype == "message":
                    ln, st, en = _find_xml_tag_line(content, "entry")
                    issues.append(
                        ValidationIssue(
                            severity="error",
                            code="FHIR-MESSAGE-FIRST",
                            path="Bundle/entry[0]/resource",
                            message="FHIR message Bundle must have a MessageHeader as entry[0].",
                            line=ln or 1,
                            start=st,
                            end=en,
                            source="fhir",
                        )
                    )
                continue

            res_local = _strip_ns(res_elem.tag)
            if idx == 0 and btype == "message" and res_local != "MessageHeader":
                ln, st, en = _find_xml_tag_line(content, res_local)
                issues.append(
                    ValidationIssue(
                        severity="error",
                        code="FHIR-MESSAGE-FIRST",
                        path="Bundle/entry[0]/resource",
                        message=(
                            "FHIR message Bundle must have a MessageHeader as entry[0] "
                            f"(found '{res_local}')."
                        ),
                        line=ln or 1,
                        start=st,
                        end=en,
                        source="fhir",
                    )
                )
            _validate_fhir_xml_resource(content, res_elem, f"Bundle/entry[{idx}]/{res_local}", issues)
    else:
        _validate_fhir_xml_resource(content, root, local, issues)

    # Walk all XML elements for NHS Mod-11 and Bundle urn:uuid references
    for elem in root.iter():
        ename = _strip_ns(elem.tag)
        if ename == "identifier":
            sys_val = ""
            id_val = ""
            for ch in elem:
                ch_name = _strip_ns(ch.tag)
                if ch_name == "system":
                    sys_val = ch.attrib.get("value", "").lower()
                elif ch_name == "value":
                    id_val = ch.attrib.get("value", "")
            if "nhs-number" in sys_val and id_val.strip() and not is_valid_nhs_number(id_val):
                ln, st, en = _find_value_line(content, id_val)
                issues.append(
                    ValidationIssue(
                        severity="error",
                        code="NHS-MOD11",
                        path="identifier/value",
                        message=f"NHS number '{id_val}' fails Mod-11 checksum validation.",
                        line=ln,
                        start=st,
                        end=en,
                        source="fhir",
                    )
                )
        elif local == "Bundle" and ename == "reference":
            ref_val = elem.attrib.get("value", "")
            if ref_val.startswith("urn:uuid:") and ref_val not in bundle_refs:
                ln, st, en = _find_value_line(content, ref_val)
                issues.append(
                    ValidationIssue(
                        severity="error",
                        code="FHIR-REF-UNRESOLVED",
                        path="reference",
                        message=f"Unresolved Bundle reference '{ref_val}' (no entry has matching fullUrl).",
                        line=ln,
                        start=st,
                        end=en,
                        source="fhir",
                    )
                )

    return ValidationReport(
        profile=requested_profile,
        effective_profile="FHIR R4 / R4B (XML)",
        detected_kind=fhir_badge or f"FHIR · {local}",
        issues=tuple(issues),
    )


def _xml_direct_children(elem: Any) -> dict[str, list[Any]]:
    children: dict[str, list[Any]] = {}
    for ch in elem:
        children.setdefault(_strip_ns(ch.tag), []).append(ch)
    return children


def _xml_has_value_or_children(elems: list[Any]) -> bool:
    for el in elems:
        if el.attrib.get("value", "").strip() or list(el):
            return True
    return False


def _validate_fhir_xml_resource(
    content: str,
    res_elem: Any,
    base_path: str,
    issues: list[ValidationIssue],
) -> None:
    rtype = _strip_ns(res_elem.tag)
    if rtype not in KNOWN_FHIR_RESOURCES:
        ln, st, en = _find_xml_tag_line(content, rtype)
        issues.append(
            ValidationIssue(
                severity="error",
                code="FHIR-RESOURCE-TYPE",
                path=base_path,
                message=f"Unknown FHIR R4/R4B XML resource '{rtype}'.",
                line=ln or 1,
                start=st,
                end=en,
                source="fhir",
            )
        )
        return

    children = _xml_direct_children(res_elem)
    res_ln, res_st, res_en = _find_xml_tag_line(content, rtype)

    if rtype == "MessageHeader":
        if not _xml_has_value_or_children(children.get("eventCoding", [])) and not _xml_has_value_or_children(
            children.get("eventUri", [])
        ):
            issues.append(
                ValidationIssue(
                    severity="error",
                    code="FHIR-REQUIRED",
                    path=f"{base_path}/eventCoding",
                    message="MessageHeader requires <eventCoding> or <eventUri>.",
                    line=res_ln or 1,
                    start=res_st,
                    end=res_en,
                    source="fhir",
                )
            )
        has_endpoint = False
        for src in children.get("source", []):
            src_children = _xml_direct_children(src)
            if _xml_has_value_or_children(src_children.get("endpoint", [])):
                has_endpoint = True
                break
        if not has_endpoint:
            issues.append(
                ValidationIssue(
                    severity="error",
                    code="FHIR-REQUIRED",
                    path=f"{base_path}/source/endpoint",
                    message="MessageHeader.source.endpoint is required.",
                    line=res_ln or 1,
                    start=res_st,
                    end=res_en,
                    source="fhir",
                )
            )
    elif rtype == "Patient":
        if not children.get("identifier") and not children.get("name"):
            issues.append(
                ValidationIssue(
                    severity="warning",
                    code="FHIR-PATIENT-ID",
                    path=base_path,
                    message="Patient resource has neither <identifier> nor <name>.",
                    line=res_ln or 1,
                    start=res_st,
                    end=res_en,
                    source="fhir",
                )
            )
        for bd in children.get("birthDate", []):
            bdate = bd.attrib.get("value", "").strip()
            if bdate and not _FHIR_DATE_RE.match(bdate):
                ln, st, en = _find_value_line(content, bdate)
                issues.append(
                    ValidationIssue(
                        severity="error",
                        code="FHIR-DATE-FORMAT",
                        path=f"{base_path}/birthDate",
                        message=f"Patient.birthDate '{bdate}' must use FHIR date format YYYY[-MM[-DD]].",
                        line=ln or res_ln or 1,
                        start=st,
                        end=en,
                        source="fhir",
                    )
                )
        for dd in children.get("deceasedDateTime", []):
            ddt = dd.attrib.get("value", "").strip()
            if ddt and not _FHIR_DATETIME_RE.match(ddt):
                ln, st, en = _find_value_line(content, ddt)
                issues.append(
                    ValidationIssue(
                        severity="error",
                        code="FHIR-DATETIME-FORMAT",
                        path=f"{base_path}/deceasedDateTime",
                        message=f"Patient.deceasedDateTime '{ddt}' is not a valid FHIR dateTime.",
                        line=ln or res_ln or 1,
                        start=st,
                        end=en,
                        source="fhir",
                    )
                )
    elif rtype == "ServiceRequest":
        for req in ("status", "intent", "subject"):
            if not _xml_has_value_or_children(children.get(req, [])):
                issues.append(
                    ValidationIssue(
                        severity="error",
                        code="FHIR-REQUIRED",
                        path=f"{base_path}/{req}",
                        message=f"ServiceRequest.{req} is required.",
                        line=res_ln or 1,
                        start=res_st,
                        end=res_en,
                        source="fhir",
                    )
                )
    elif rtype == "Appointment":
        for req in ("status", "participant"):
            if not _xml_has_value_or_children(children.get(req, [])):
                issues.append(
                    ValidationIssue(
                        severity="error",
                        code="FHIR-REQUIRED",
                        path=f"{base_path}/{req}",
                        message=f"Appointment.{req} is required.",
                        line=res_ln or 1,
                        start=res_st,
                        end=res_en,
                        source="fhir",
                    )
                )
    elif rtype == "Encounter":
        for req in ("status", "class"):
            if not _xml_has_value_or_children(children.get(req, [])):
                issues.append(
                    ValidationIssue(
                        severity="error",
                        code="FHIR-REQUIRED",
                        path=f"{base_path}/{req}",
                        message=f"Encounter.{req} is required.",
                        line=res_ln or 1,
                        start=res_st,
                        end=res_en,
                        source="fhir",
                    )
                )
    elif rtype == "Procedure":
        for req in ("status", "subject"):
            if not _xml_has_value_or_children(children.get(req, [])):
                issues.append(
                    ValidationIssue(
                        severity="error",
                        code="FHIR-REQUIRED",
                        path=f"{base_path}/{req}",
                        message=f"Procedure.{req} is required.",
                        line=res_ln or 1,
                        start=res_st,
                        end=res_en,
                        source="fhir",
                    )
                )
    elif rtype == "OperationOutcome":
        outcome = parse_operation_outcome(content)
        if outcome is not None and outcome.has_error:
            issues.append(
                ValidationIssue(
                    severity="warning",
                    code="FHIR-OUTCOME-ERROR",
                    path=base_path,
                    message=f"OperationOutcome contains error/fatal issue: {outcome.primary_text}",
                    line=res_ln or 1,
                    start=res_st,
                    end=res_en,
                    source="fhir",
                )
            )


def _validate_proms_xml(
    content: str,
    root: Any,
    requested_profile: ValidationProfile,
) -> ValidationReport:
    issues: list[ValidationIssue] = []
    root_local = _strip_ns(root.tag)

    # Index leaf values using the same normalised key convention as xml_fhir_proms_transformer
    fields: dict[str, tuple[str, str]] = {}
    for elem in root.iter():
        if list(elem):
            continue
        text = (elem.text or "").strip()
        if not text:
            continue
        raw_tag = _strip_ns(elem.tag)
        norm = _NORMALISE_XML_KEY_RE.sub("", raw_tag.lower())
        fields.setdefault(norm, (raw_tag, text))

    def _get(*aliases: str) -> tuple[str, str]:
        for alias in aliases:
            norm = _NORMALISE_XML_KEY_RE.sub("", alias.lower())
            if norm in fields:
                return fields[norm]
        return "", ""

    ev_tag, ev_code = _get("eventCode", "EVENT_CODE")
    if not ev_code:
        issues.append(
            ValidationIssue(
                severity="warning",
                code="PROMS-EVENT-MISSING",
                path=f"{root_local}/eventCode",
                message="WPAS/PROMS payload is missing <eventCode> (e.g. REFERRAL, PREOP-AS, SURGERY-PROC).",
                line=1,
                source="proms",
            )
        )
    elif ev_code.upper() not in _VALID_WPAS_EVENT_CODES:
        ln, st, en = _find_xml_tag_line(content, ev_tag)
        issues.append(
            ValidationIssue(
                severity="warning",
                code="PROMS-EVENT-UNKNOWN",
                path=f"{root_local}/{ev_tag}",
                message=(
                    f"Unrecognised WPAS eventCode '{ev_code}' "
                    f"(expected one of {', '.join(sorted(_VALID_WPAS_EVENT_CODES))})."
                ),
                line=ln,
                start=st,
                end=en,
                source="proms",
            )
        )

    nhs_tag, nhs_val = _get("nhsNumber", "NHS_NUMBER")
    _, crn_val = _get("crn", "CRN", "unitNumber", "UNIT_NUMBER", "patientId")
    if not nhs_val and not crn_val:
        issues.append(
            ValidationIssue(
                severity="error",
                code="PROMS-ID-MISSING",
                path=f"{root_local}/nhsNumber",
                message="WPAS/PROMS payload must include at least <nhsNumber>, <crn>, or <unitNumber>.",
                line=1,
                source="proms",
            )
        )
    elif nhs_val and not is_valid_nhs_number(nhs_val):
        ln, st, en = _find_value_line(content, nhs_val)
        issues.append(
            ValidationIssue(
                severity="error",
                code="NHS-MOD11",
                path=f"{root_local}/{nhs_tag}",
                message=f"NHS number '{nhs_val}' fails Mod-11 checksum validation.",
                line=ln,
                start=st,
                end=en,
                source="proms",
            )
        )

    _, surname = _get("patientSurname", "surname", "SURNAME")
    _, forename = _get("patientFirstname", "forename", "FORENAME")
    if not surname or not forename:
        issues.append(
            ValidationIssue(
                severity="warning",
                code="PROMS-NAME-MISSING",
                path=f"{root_local}/patientSurname",
                message="WPAS/PROMS payload is missing patient surname or forename.",
                line=1,
                source="proms",
            )
        )

    for label, aliases in (
        ("Date of Birth", ("dateOfBirth", "dob", "DOB", "birthDate")),
        ("Date of Death", ("dod", "DOD", "deathDate", "DEATHDATE")),
        ("Event Date", ("eventDate", "referralDate")),
    ):
        d_tag, d_val = _get(*aliases)
        if d_val and not _UK_OR_ISO_DATE_RE.match(d_val):
            ln, st, en = _find_value_line(content, d_val)
            issues.append(
                ValidationIssue(
                    severity="error",
                    code="PROMS-DATE-FORMAT",
                    path=f"{root_local}/{d_tag}",
                    message=f"{label} '{d_val}' is not a valid ISO (YYYY-MM-DD) or UK (DD/MM/YYYY) date.",
                    line=ln,
                    start=st,
                    end=en,
                    source="proms",
                )
            )

    detected = f"WPAS · {ev_code.upper()}" if ev_code else f"XML · {root_local}"
    return ValidationReport(
        profile=requested_profile,
        effective_profile="WPAS / PROMS XML",
        detected_kind=detected,
        issues=tuple(issues),
    )


def _validate_soap_xml(
    content: str,
    root: Any,
    requested_profile: ValidationProfile,
    *,
    include_schema: bool,
) -> ValidationReport:
    issues: list[ValidationIssue] = []
    body = next((ch for ch in root if _strip_ns(ch.tag).lower() == "body"), None)
    if body is None:
        issues.append(
            ValidationIssue(
                severity="error",
                code="SOAP-BODY-MISSING",
                path="Envelope/Body",
                message="SOAP Envelope is missing a <Body> child element.",
                line=1,
            )
        )
    else:
        # Check for embedded HL7 payload inside SOAP Body leaf nodes
        for elem in body.iter():
            if not list(elem) and elem.text and elem.text.strip().startswith("MSH"):
                hl7_rep = _validate_hl7(
                    elem.text.strip(),
                    "auto",
                    requested_profile,
                    include_schema=include_schema,
                    path_prefix=_strip_ns(elem.tag),
                )
                ln, st, en = _find_xml_tag_line(content, _strip_ns(elem.tag))
                for iss in hl7_rep.issues:
                    issues.append(
                        ValidationIssue(
                            severity=iss.severity,
                            code=iss.code,
                            path=iss.path,
                            message=iss.message,
                            line=ln,
                            start=st,
                            end=en,
                            source=iss.source,
                        )
                    )
                break

    return ValidationReport(
        profile=requested_profile,
        effective_profile="SOAP XML",
        detected_kind="SOAP · Envelope",
        issues=tuple(issues),
    )
