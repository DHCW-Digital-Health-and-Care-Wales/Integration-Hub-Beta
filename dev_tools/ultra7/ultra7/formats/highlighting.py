"""Token-aware syntax highlighting for a tkinter Text widget.

Uses single-pass combined regexes for JSON and XML so quoted strings (including
JSON array strings, ISO timestamps, NHS numbers, UUIDs, and XML namespace URLs)
are never partially overwritten by number, literal, or bracket rules.
"""
from __future__ import annotations

import re
import tkinter as tk
from dataclasses import dataclass
from typing import TYPE_CHECKING

from ultra7.models import MessageFormat

if TYPE_CHECKING:
    from ultra7.ui.themes import Theme


@dataclass(frozen=True)
class HighlightRule:
    tag: str
    pattern: re.Pattern[str]
    role: str
    """Which theme colour to use: 'keyword', 'punct', 'string', or 'accent'."""


_HL7_RULES = [
    HighlightRule("hl7-segment", re.compile(r"^[A-Z][A-Z0-9][A-Z0-9](?=\|)", re.MULTILINE), "keyword"),
    HighlightRule("hl7-delimiter", re.compile(r"[|^~\\&]"), "punct"),
]

# Combined single-pass tokenizers prevent inner-string corruption.
_JSON_TOKEN_RE = re.compile(
    r'(?P<json_key>"(?:\\.|[^"\\])*"(?=\s*:))'
    r'|(?P<json_string>"(?:\\.|[^"\\])*")'
    r"|(?P<json_number>-?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?\b)"
    r"|(?P<json_literal>\b(?:true|false|null)\b)"
)

_XML_TOKEN_RE = re.compile(
    r"(?P<xml_string>\"[^\"]*\"|'[^']*')"
    r"|(?P<xml_tag></?[A-Za-z_][\w:.-]*)"
    r"|(?P<xml_attr>\b[A-Za-z_][\w:.-]*(?=\s*=))"
    r"|(?P<xml_bracket>[<>/?])"
)

_TAG_ROLES: dict[str, str] = {
    "hl7-segment": "keyword",
    "hl7-delimiter": "punct",
    "xml-tag": "keyword",
    "xml-attr": "punct",
    "xml-string": "string",
    "xml-bracket": "accent",
    "json-key": "keyword",
    "json-string": "string",
    "json-number": "punct",
    "json-literal": "accent",
}

_GROUP_TO_TAG: dict[str, str] = {
    "json_key": "json-key",
    "json_string": "json-string",
    "json_number": "json-number",
    "json_literal": "json-literal",
    "xml_string": "xml-string",
    "xml_tag": "xml-tag",
    "xml_attr": "xml-attr",
    "xml_bracket": "xml-bracket",
}


def configure_tags(text_widget: tk.Text, theme: Theme) -> None:
    """(Re)configure the tk text tag colours for the given theme. Safe to call again on theme change."""
    role_colors = {
        "keyword": theme.syntax_keyword,
        "punct": theme.syntax_punct,
        "string": theme.syntax_string,
        "accent": theme.syntax_accent,
    }
    for tag, role in _TAG_ROLES.items():
        text_widget.tag_configure(tag, foreground=role_colors[role])


def highlight(text_widget: tk.Text, message_format: MessageFormat) -> None:
    """Re-apply syntax highlighting for *message_format* over the whole buffer."""
    for tag in _TAG_ROLES:
        text_widget.tag_remove(tag, "1.0", tk.END)

    content = text_widget.get("1.0", "end-1c")
    if not content:
        return

    if message_format == "hl7":
        for rule in _HL7_RULES:
            for match in rule.pattern.finditer(content):
                text_widget.tag_add(rule.tag, f"1.0+{match.start()}c", f"1.0+{match.end()}c")
        return

    token_re = _JSON_TOKEN_RE if message_format == "json" else _XML_TOKEN_RE
    for match in token_re.finditer(content):
        group = match.lastgroup
        if group is None:
            continue
        tag = _GROUP_TO_TAG[group]
        text_widget.tag_add(tag, f"1.0+{match.start()}c", f"1.0+{match.end()}c")
