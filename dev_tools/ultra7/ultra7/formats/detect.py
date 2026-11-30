"""Sniff message format and produce concise live validation summaries."""
from __future__ import annotations

import json

from defusedxml import DefusedXmlException
from defusedxml import ElementTree as ET

from ultra7.formats.fhir_dictionary import extract_hl7_message_type, inspect_fhir
from ultra7.models import MessageFormat


def detect_format(content: str) -> MessageFormat:
    """Best-effort detection of the message format from its raw text.

    Order of preference: JSON, then XML, then fall back to HL7 (the default
    for anything that isn't valid JSON/XML, since ER7 has no strict "starts
    with" marker once MSH field separators vary).
    """
    stripped = content.strip()
    if not stripped:
        return "hl7"

    if stripped[0] in "{[":
        try:
            json.loads(stripped)
        except (ValueError, TypeError):
            pass
        else:
            return "json"

    if stripped.startswith("<"):
        try:
            ET.fromstring(stripped)
        except (ET.ParseError, DefusedXmlException):
            pass
        else:
            return "xml"

    return "hl7"


def validate_payload(content: str, fmt: MessageFormat) -> tuple[bool, str]:
    """Return ``(is_valid, short_badge_label)`` for live display in the editor toolbar."""
    stripped = content.strip()
    if not stripped:
        return True, f"{fmt.upper()} · Empty"

    if fmt == "json":
        try:
            json.loads(stripped)
        except json.JSONDecodeError as exc:
            return False, f"✗ JSON Ln {exc.lineno}"
        fhir = inspect_fhir(stripped, "json")
        if fhir.is_fhir:
            return True, f"✓ {fhir.badge_label}"
        return True, "✓ JSON"

    if fmt == "xml":
        try:
            root = ET.fromstring(stripped)
        except ET.ParseError as exc:
            line = exc.position[0] if getattr(exc, "position", None) else 1
            return False, f"✗ XML Ln {line}"
        except DefusedXmlException:
            return False, "✗ XML unsafe"
        fhir = inspect_fhir(stripped, "xml")
        if fhir.is_fhir:
            return True, f"✓ {fhir.badge_label}"
        root_name = root.tag.rsplit("}", 1)[-1]
        return True, f"✓ XML · {root_name}"

    # HL7 v2.x ER7
    msg_type = extract_hl7_message_type(stripped)
    if msg_type:
        return True, f"✓ HL7 · {msg_type}"
    if stripped.startswith("MSH"):
        return True, "✓ HL7"
    return False, "⚠ HL7 · No MSH"
