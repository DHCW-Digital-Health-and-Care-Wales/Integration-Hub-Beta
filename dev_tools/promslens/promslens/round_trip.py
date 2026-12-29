"""Round-trip verification: run reconstructed XML through xml_fhir_proms_transformer."""
from __future__ import annotations

import difflib
import json
import re
from typing import Any, Optional
from xml.etree.ElementTree import ParseError  # nosec B405

from defusedxml.ElementTree import fromstring

from promslens.formats import parse_fhir_json
from promslens.models import ForwardResult, RoundTripResult

_UUID_RE = re.compile(
    r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}"
)


def _normalise_uuids(obj: Any) -> Any:
    """Replace every unique UUID string with deterministic placeholders (UUID-001, ...)."""
    seen: dict[str, str] = {}

    def _replace_str(text: str) -> str:
        def _sub(match: re.Match[str]) -> str:
            raw = match.group(0).lower()
            if raw not in seen:
                seen[raw] = f"UUID-{len(seen) + 1:03d}"
            return seen[raw]

        return _UUID_RE.sub(_sub, text)

    def _walk(value: Any) -> Any:
        if isinstance(value, dict):
            return {k: _walk(v) for k, v in value.items()}
        if isinstance(value, list):
            return [_walk(v) for v in value]
        if isinstance(value, str):
            return _replace_str(value)
        return value

    return _walk(obj)


def _run_transformer(xml_text: str) -> tuple[Optional[dict[str, Any]], Optional[str]]:
    """Run WPAS XML through the real xml_fhir_proms_transformer.

    Calling the installed transformer (rather than re-implementing it) means the forward
    direction always reflects the current transformer code. Returns (bundle_dict, error).
    """
    try:
        from xml_fhir_proms_transformer.proms_transformer import (  # noqa: PLC0415
            transform_proms_xml_to_fhir_bundle,
        )
    except ImportError as exc:
        return None, (
            "xml_fhir_proms_transformer is not installed in this environment. "
            f"Run `uv sync` inside dev_tools/promslens to enable transformer features. ({exc})"
        )
    except Exception as exc:  # noqa: BLE001
        # e.g. hl7apy scans its package folder at import time and fails if not bundled in the exe.
        return None, f"Could not load xml_fhir_proms_transformer: {type(exc).__name__}: {exc}"

    try:
        bundle = transform_proms_xml_to_fhir_bundle(xml_text)
        return json.loads(bundle.model_dump_json()), None
    except Exception as exc:  # noqa: BLE001
        return None, f"Transformer failed on XML: {exc}"


_PROLOG_RE = re.compile(r"<\?xml[^>]*\?>|<!--.*?-->", re.DOTALL)


def is_wpas_xml_empty(xml_text: str) -> bool:
    """True when there's nothing to transform: blank, only a declaration/comments, or an empty root element."""
    if not _PROLOG_RE.sub("", xml_text).strip():
        return True
    try:
        return len(fromstring(xml_text)) == 0
    except ParseError:
        return False


def check_wpas_xml(xml_text: str) -> Optional[str]:
    """Return a user-facing reason why `xml_text` can't be transformed, or None if it is worth trying.

    Catches the cheap cases (blank pane, the empty-state placeholder, malformed XML) before
    the transformer is called, so users get guidance rather than a transformer stack message.
    """
    if not _PROLOG_RE.sub("", xml_text).strip():
        return "No WPAS XML found. Paste or load a WPAS message into the left pane first."
    try:
        root = fromstring(xml_text)
    except ParseError as exc:
        return f"The left pane does not contain valid XML: {exc}"
    if len(root) == 0:
        return "The WPAS XML has no data. Paste or load a WPAS message into the left pane first."
    return None


def transform_xml_to_fhir(xml_text: str) -> ForwardResult:
    """Transform WPAS XML into a pretty-printed FHIR Bundle using the real transformer."""
    problem = check_wpas_xml(xml_text)
    if problem:
        return ForwardResult(fhir_json="", error=problem)
    bundle, error = _run_transformer(xml_text)
    if bundle is None:
        if error and "Cannot route WPAS message" in error:
            error = "Not a recognised WPAS event type, so the transformer can't route it.\n\n" + error
        return ForwardResult(fhir_json="", error=error)
    return ForwardResult(fhir_json=json.dumps(bundle, indent=2, ensure_ascii=False))


def verify_round_trip(pasted_fhir_json: str, xml_text: str) -> RoundTripResult:
    """Transform `xml_text` via xml_fhir_proms_transformer and diff against `pasted_fhir_json`.

    Random UUIDs in `id`, `fullUrl`, and `urn:uuid:` references are normalised in order of
    appearance so genuine structural/value differences stand out cleanly.
    """
    actual_obj, error = _run_transformer(xml_text)
    if actual_obj is None:
        return RoundTripResult(matches=False, expected_json="", actual_json="", error=error)

    try:
        expected_obj = parse_fhir_json(pasted_fhir_json)
    except ValueError as exc:
        return RoundTripResult(matches=False, expected_json="", actual_json="", error=str(exc))

    norm_expected = json.dumps(_normalise_uuids(expected_obj), indent=2, ensure_ascii=False)
    norm_actual = json.dumps(_normalise_uuids(actual_obj), indent=2, ensure_ascii=False)

    diff = list(
        difflib.unified_diff(
            norm_expected.splitlines(),
            norm_actual.splitlines(),
            fromfile="Pasted FHIR Bundle (UUIDs normalised)",
            tofile="Re-transformed from XML (UUIDs normalised)",
            lineterm="",
        )
    )

    return RoundTripResult(
        matches=(norm_expected == norm_actual),
        expected_json=norm_expected,
        actual_json=norm_actual,
        diff_lines=diff,
    )
