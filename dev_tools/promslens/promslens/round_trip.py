"""Round-trip verification: run reconstructed XML through xml_fhir_proms_transformer."""
from __future__ import annotations

import difflib
import json
import re
from typing import Any

from promslens.formats import parse_fhir_json
from promslens.models import RoundTripResult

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


def verify_round_trip(pasted_fhir_json: str, xml_text: str) -> RoundTripResult:
    """Transform `xml_text` via xml_fhir_proms_transformer and diff against `pasted_fhir_json`.

    Random UUIDs in `id`, `fullUrl`, and `urn:uuid:` references are normalised in order of
    appearance so genuine structural/value differences stand out cleanly.
    """
    try:
        from xml_fhir_proms_transformer.proms_transformer import (  # noqa: PLC0415
            transform_proms_xml_to_fhir_bundle,
        )
    except ImportError as exc:
        return RoundTripResult(
            matches=False,
            expected_json="",
            actual_json="",
            error=(
                "xml_fhir_proms_transformer is not installed in this environment. "
                f"Run `uv sync` inside dev_tools/promslens to enable Round-Trip Verify. ({exc})"
            ),
        )
    except Exception as exc:  # noqa: BLE001
        # e.g. hl7apy scans its package folder at import time and fails if not bundled in the exe.
        return RoundTripResult(
            matches=False,
            expected_json="",
            actual_json="",
            error=f"Could not load xml_fhir_proms_transformer: {type(exc).__name__}: {exc}",
        )

    try:
        expected_obj = parse_fhir_json(pasted_fhir_json)
    except ValueError as exc:
        return RoundTripResult(matches=False, expected_json="", actual_json="", error=str(exc))

    try:
        bundle = transform_proms_xml_to_fhir_bundle(xml_text)
        actual_obj = json.loads(bundle.model_dump_json())
    except Exception as exc:  # noqa: BLE001
        return RoundTripResult(
            matches=False,
            expected_json="",
            actual_json="",
            error=f"Transformer failed on XML: {exc}",
        )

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
