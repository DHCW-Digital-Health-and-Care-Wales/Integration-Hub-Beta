"""Core data models for PromsLens reverse mapping, comparison, and verification."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Literal, Optional

MappingConfidence = Literal["exact", "inferred", "synthetic", "mismatch", "unmapped"]


@dataclass(frozen=True)
class LineSpan:
    """1-based inclusive line range in a code pane."""

    start_line: int
    end_line: int

    def contains(self, line: int) -> bool:
        return self.start_line <= line <= self.end_line

    @property
    def mid_line(self) -> float:
        return (self.start_line + self.end_line) / 2.0


@dataclass
class FieldLink:
    """Represents a relationship between a FHIR JSON block and an XML element."""

    link_id: str
    fhir_path: str
    fhir_label: str
    xml_tag: str
    xml_value: str
    fhir_value: str
    confidence: MappingConfidence
    mapper_source: str
    note: str
    fhir_span: Optional[LineSpan] = None
    xml_span: Optional[LineSpan] = None


@dataclass(frozen=True)
class ResourceEntryInfo:
    """Metadata for a single entry inside a FHIR Bundle."""

    entry_index: int
    resource_type: str
    role_label: str
    full_url: str
    resource_id: str
    display_summary: str
    fhir_span: LineSpan


@dataclass(frozen=True)
class BundleSummary:
    """At-a-glance human-readable summary decoded from a FHIR Bundle."""

    event_code: str = ""
    event_display: str = ""
    health_board_name: str = ""
    system_id: str = ""
    patient_name: str = ""
    nhs_number: str = ""
    crn: str = ""
    pathway: str = ""
    event_date: str = ""
    resource_count: int = 0


@dataclass
class ReverseResult:
    """Complete output of reverse-mapping (or comparing) a FHIR Bundle."""

    pretty_json: str
    xml_text: str
    summary: BundleSummary
    resources: list[ResourceEntryInfo] = field(default_factory=list)
    links: list[FieldLink] = field(default_factory=list)
    uuid_map: dict[str, ResourceEntryInfo] = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)
    mode: Literal["reverse", "compare"] = "reverse"


@dataclass(frozen=True)
class RoundTripResult:
    """Result of running reconstructed XML back through xml_fhir_proms_transformer."""

    matches: bool
    expected_json: str
    actual_json: str
    diff_lines: list[str] = field(default_factory=list)
    error: Optional[str] = None


@dataclass
class ForwardResult:
    """Result of transforming WPAS XML into a FHIR Bundle via xml_fhir_proms_transformer."""

    fhir_json: str
    error: Optional[str] = None
