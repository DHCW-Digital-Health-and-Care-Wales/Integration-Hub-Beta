"""JSON and XML parsing, pretty-printing, and exact 1-based line-span indexing."""
from __future__ import annotations

import json
import re
from typing import Any, Optional
from xml.etree.ElementTree import Element, ParseError  # nosec B405
from xml.sax.saxutils import escape as xml_escape  # nosec B406

from defusedxml.ElementTree import fromstring

from promslens.models import LineSpan

_NAMESPACE_RE = re.compile(r"^\{[^}]*\}")
_NORMALISE_RE = re.compile(r"[^a-z0-9]")


def normalise_xml_key(tag: str) -> str:
    """Normalise an XML tag name to match proms_parser.normalise_key()."""
    stripped = _NAMESPACE_RE.sub("", tag)
    return _NORMALISE_RE.sub("", stripped.lower())


def parse_fhir_json(raw: str) -> dict[str, Any]:
    """Parse raw or log-escaped FHIR JSON into a dict.

    Handles:
      - Standard minified or pretty-printed JSON from Azure Service Bus Explorer
      - JSON wrapped in quotes / escaped quotes pasted from Application Insights logs
    """
    text = raw.strip()
    if not text:
        raise ValueError("FHIR JSON input is empty.")

    try:
        parsed: Any = json.loads(text)
    except json.JSONDecodeError as exc:
        # Try unescaping log-quoted JSON like "{\"resourceType\":\"Bundle\"...}"
        if '\\"' in text:
            unescaped = text.replace('\\"', '"').replace("\\\\", "\\")
            try:
                parsed = json.loads(unescaped)
            except json.JSONDecodeError:
                raise ValueError(f"Invalid JSON: {exc}") from exc
        else:
            raise ValueError(f"Invalid JSON: {exc}") from exc

    # Unwrap double-encoded JSON string (e.g. a JSON string containing a JSON object)
    if isinstance(parsed, str):
        try:
            parsed = json.loads(parsed)
        except json.JSONDecodeError as exc:
            raise ValueError(f"JSON string does not contain a valid JSON object: {exc}") from exc

    if not isinstance(parsed, dict):
        raise ValueError("Expected a JSON object (FHIR Bundle), got " + type(parsed).__name__)

    return parsed


def format_json_with_spans(data: Any, indent: int = 2) -> tuple[str, dict[str, LineSpan]]:
    """Pretty-print JSON while recording exact 1-based LineSpans for every path.

    Path syntax:
      - Root: ""
      - Dict key: "entry", "entry[0].resource.name[0].family"
      - List element: "entry[0]"
    """
    lines: list[str] = []
    spans: dict[str, LineSpan] = {}

    def _emit(value: Any, path: str, level: int, prefix: str = "", suffix: str = "") -> None:
        pad = " " * (level * indent)
        start_line = len(lines) + 1

        if isinstance(value, dict):
            if not value:
                lines.append(f"{pad}{prefix}{{}}{suffix}")
                spans[path] = LineSpan(start_line, start_line)
                return
            lines.append(f"{pad}{prefix}{{")
            items = list(value.items())
            for idx, (k, v) in enumerate(items):
                child_path = f"{path}.{k}" if path else k
                comma = "," if idx < len(items) - 1 else ""
                key_prefix = f"{json.dumps(k, ensure_ascii=False)}: "
                _emit(v, child_path, level + 1, prefix=key_prefix, suffix=comma)
            lines.append(f"{pad}}}{suffix}")
            spans[path] = LineSpan(start_line, len(lines))
            return

        if isinstance(value, list):
            if not value:
                lines.append(f"{pad}{prefix}[]{suffix}")
                spans[path] = LineSpan(start_line, start_line)
                return
            lines.append(f"{pad}{prefix}[")
            for idx, item in enumerate(value):
                child_path = f"{path}[{idx}]"
                comma = "," if idx < len(value) - 1 else ""
                _emit(item, child_path, level + 1, prefix="", suffix=comma)
            lines.append(f"{pad}]{suffix}")
            spans[path] = LineSpan(start_line, len(lines))
            return

        rendered = json.dumps(value, ensure_ascii=False)
        lines.append(f"{pad}{prefix}{rendered}{suffix}")
        spans[path] = LineSpan(start_line, start_line)

    _emit(data, "", 0)
    return "\n".join(lines), spans


def format_xml_with_spans(
    sections: list[tuple[str, list[tuple[str, str]]]],
    root_tag: str = "PromsEventRequest",
) -> tuple[str, dict[str, LineSpan]]:
    """Render a grouped <PromsEventRequest> XML document and return 1-based LineSpans per tag.

    `sections` is a list of `(section_comment, [(tag_name, text_value), ...])`.
    """
    lines: list[str] = ['<?xml version="1.0" encoding="UTF-8"?>', f"<{root_tag}>"]
    spans: dict[str, LineSpan] = {}

    for comment, fields in sections:
        if not fields:
            continue
        if comment:
            lines.append(f"  <!-- {comment} -->")
        for tag, value in fields:
            line_no = len(lines) + 1
            escaped = xml_escape(value)
            lines.append(f"  <{tag}>{escaped}</{tag}>")
            # Keep first span if a tag were ever repeated
            spans.setdefault(tag, LineSpan(line_no, line_no))

    lines.append(f"</{root_tag}>")
    return "\n".join(lines), spans


def pretty_print_xml_with_spans(raw_xml: str) -> tuple[str, dict[str, tuple[str, str, LineSpan]]]:
    """Parse and pretty-print a real WPAS XML payload, returning leaf spans.

    Returns:
      - pretty_xml: cleanly indented XML string
      - leaves: dict mapping normalised_key -> (original_tag, stripped_text, LineSpan)
    """
    if not raw_xml or not raw_xml.strip():
        raise ValueError("XML input is empty.")

    try:
        root = fromstring(raw_xml)
    except ParseError as exc:
        raise ValueError(f"Invalid XML: {exc}") from exc

    lines: list[str] = ['<?xml version="1.0" encoding="UTF-8"?>']
    leaves: dict[str, tuple[str, str, LineSpan]] = {}

    def _emit_element(elem: Element, level: int) -> None:
        pad = "  " * level
        tag = _NAMESPACE_RE.sub("", elem.tag)
        attrs = "".join(f' {k}="{xml_escape(v)}"' for k, v in elem.attrib.items())
        children = list(elem)
        if not children:
            text = (elem.text or "").strip()
            line_no = len(lines) + 1
            if text:
                lines.append(f"{pad}<{tag}{attrs}>{xml_escape(text)}</{tag}>")
            else:
                lines.append(f"{pad}<{tag}{attrs}></{tag}>")
            key = normalise_xml_key(tag)
            leaves.setdefault(key, (tag, text, LineSpan(line_no, line_no)))
            return

        lines.append(f"{pad}<{tag}{attrs}>")
        for child in children:
            _emit_element(child, level + 1)
        lines.append(f"{pad}</{tag}>")

    _emit_element(root, 0)
    return "\n".join(lines), leaves


def find_span_for_path(spans: dict[str, LineSpan], path: str) -> Optional[LineSpan]:
    """Look up a LineSpan for a JSON path, falling back to its nearest parent."""
    current = path
    while current:
        if current in spans:
            return spans[current]
        if "." in current:
            current = current.rsplit(".", 1)[0]
        elif "[" in current:
            current = current.rsplit("[", 1)[0]
        else:
            break
    return None
