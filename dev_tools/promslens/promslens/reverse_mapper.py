"""Reverse-mapper from a PROMS FHIR R4 message Bundle back to WPAS <PromsEventRequest> XML.

Mirrors the forward transformation logic in `transformers/xml_fhir_proms_transformer/`
so every FHIR JSON block can be linked back to its originating WPAS XML element(s) with
confidence classification (`exact`, `inferred`, or `synthetic`).
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from promslens.formats import (
    find_span_for_path,
    format_json_with_spans,
    format_xml_with_spans,
    parse_fhir_json,
)
from promslens.models import (
    BundleSummary,
    FieldLink,
    LineSpan,
    MappingConfidence,
    ResourceEntryInfo,
    ReverseResult,
)


# --- Health board reference tables (mirrors source_systems.py) ----------------
@dataclass(frozen=True)
class _BoardInfo:
    system_id: str
    name: str
    ods_code: str
    domain: str


_BOARDS: tuple[_BoardInfo, ...] = (
    _BoardInfo("108", "Swansea Bay University Health Board", "7A3", "sbuhb"),
    _BoardInfo("109", "Betsi Cadwaladr University Health Board", "7A1", "bcuhb"),
    _BoardInfo("139", "Aneurin Bevan University Health Board", "7A6", "abuhb"),
    _BoardInfo("149", "Hywel Dda University Health Board", "7A2", "hduhb"),
    _BoardInfo("170", "Powys Teaching Health Board", "7A7", "pthb"),
    _BoardInfo("126", "Cwm Taf Morgannwg University Health Board", "7A5", "ctmuhb"),
    _BoardInfo("310", "Velindre University NHS Trust", "RQF", "vunhst"),
)

_BOARD_BY_ID: dict[str, _BoardInfo] = {b.system_id: b for b in _BOARDS}
_BOARD_BY_ODS: dict[str, _BoardInfo] = {b.ods_code.upper(): b for b in _BOARDS}
_BOARD_BY_DOMAIN: dict[str, _BoardInfo] = {b.domain.lower(): b for b in _BOARDS}

# WPAS IG event codes (lowercase) -> WPAS <eventCode>; mirrors message_types.py.
# Unlisted codes (pre-IG placeholders) are emitted verbatim and simply upper-cased.
_IG_EVENT_TO_WPAS: dict[str, str] = {
    "referral": "REFERRAL",
    "procedure": "SURGERY",
}

# The IG "encounter" event covers several WPAS eventCodes; Encounter (class, status) tells them apart.
# Only migrated bundle types are listed (mirrors encounter_mapper._ENCOUNTER_CLASS for wpas_ig types).
_IG_ENCOUNTER_TO_WPAS: dict[tuple[str, str], str] = {
    ("IMP", "in-progress"): "INPATIENT",
    ("PRENC", "planned"): "TOCOMEIN",
    ("IMP", "finished"): "DISCHARGE",
}


# The IG "appointment" event covers several WPAS eventCodes; Appointment.status tells them apart.
# Only migrated bundle types are listed (mirrors message_types.py appointment_status for wpas_ig types).
_IG_APPOINTMENT_TO_WPAS: dict[str, str] = {
    "cancelled": "CANCELLED",
}

_WPAS_IG_APPOINTMENT_PROFILE_SUFFIX = "/StructureDefinition/wpas-appointment"


def _first_appointment(entries: list[Any]) -> dict[str, Any]:
    """Return the first Appointment resource, or an empty dict if there is none."""
    for raw_entry in entries:
        res = _as_dict(_as_dict(raw_entry).get("resource"))
        if _as_str(res.get("resourceType")) == "Appointment":
            return res
    return {}


def _is_ig_appointment(res: dict[str, Any]) -> bool:
    profiles = _as_list(_as_dict(res.get("meta")).get("profile"))
    return any(_as_str(p).endswith(_WPAS_IG_APPOINTMENT_PROFILE_SUFFIX) for p in profiles)


def _first_encounter_key(entries: list[Any]) -> tuple[str, str]:
    """Return (class code, status) of the first Encounter entry, or blanks if there is none."""
    for raw_entry in entries:
        res = _as_dict(_as_dict(raw_entry).get("resource"))
        if _as_str(res.get("resourceType")) == "Encounter":
            return _as_str(_as_dict(res.get("class")).get("code")), _as_str(res.get("status"))
    return "", ""

# Canonical reverse map for FHIR AdministrativeGender -> WPAS gender code
_GENDER_REVERSE: dict[str, str] = {
    "male": "M",
    "female": "F",
    "other": "O",
    "unknown": "U",
}

# Canonical reverse map for Appointment participant status -> CONFIRM_APPT
_CONFIRM_APPT_REVERSE: dict[str, str] = {
    "accepted": "Y",
    "declined": "N",
}

# Known FHIR identifier systems
_NHS_NUMBER_SYSTEM = "https://fhir.nhs.uk/Id/nhs-number"
_ODS_SYSTEM = "https://fhir.nhs.uk/Id/ods-organization-code"
_NHS_CERT_EXT = "https://fhir.hl7.org.uk/StructureDefinition/Extension-UKCore-NHSNumberVerificationStatus"
_ETHNIC_EXT = "https://fhir.hl7.org.uk/StructureDefinition/Extension-UKCore-EthnicCategory"


def _as_dict(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _as_list(value: Any) -> list[Any]:
    return value if isinstance(value, list) else []


def _as_str(value: Any) -> str:
    if value is None:
        return ""
    return str(value).strip()


def _extract_system_id_from_endpoint(endpoint: str) -> str:
    if not endpoint:
        return ""
    tail = endpoint.rstrip("/").rsplit("/", 1)[-1].strip()
    if tail and tail.lower() != "unknown":
        return tail
    return ""


def _extract_system_id_from_url_domain(url: str) -> str:
    lowered = url.lower()
    for domain, board in _BOARD_BY_DOMAIN.items():
        if f".{domain}." in lowered:
            return board.system_id
    return ""


def _split_iso_datetime(raw: str) -> tuple[str, str]:
    """Split an ISO 8601 date/datetime into (YYYY-MM-DD, HH:MM or '')."""
    text = raw.strip()
    if not text:
        return "", ""
    if "T" in text:
        date_part, time_part = text.split("T", 1)
        # Strip timezone offset (+00:00 / Z) and seconds if :00
        clean_time = time_part.rstrip("Z")
        for sep in ("+", "-"):
            if sep in clean_time:
                clean_time = clean_time.split(sep, 1)[0]
        parts = clean_time.split(":")
        if len(parts) >= 2:
            if len(parts) >= 3 and parts[2].startswith("00"):
                return date_part, f"{parts[0]}:{parts[1]}"
            return date_part, clean_time
        return date_part, clean_time
    return text, ""


def _resource_display_summary(resource: dict[str, Any]) -> str:
    """Build a concise human-readable label for a resource (used in urn:uuid tooltips)."""
    rtype = _as_str(resource.get("resourceType"))
    if rtype == "Patient":
        names = _as_list(resource.get("name"))
        if names and isinstance(names[0], dict):
            given = " ".join(_as_str(g) for g in _as_list(names[0].get("given")))
            family = _as_str(names[0].get("family"))
            full = " ".join(p for p in (given, family) if p)
            if full:
                return f"Patient: {full}"
        return "Patient"
    if rtype == "Practitioner":
        names = _as_list(resource.get("name"))
        name_text = _as_str(names[0].get("text")) if names and isinstance(names[0], dict) else ""
        ids = _as_list(resource.get("identifier"))
        code = _as_str(ids[0].get("value")) if ids and isinstance(ids[0], dict) else ""
        if name_text and code:
            return f"Practitioner: {name_text} ({code})"
        return f"Practitioner: {name_text or code or 'unnamed'}"
    if rtype == "PractitionerRole":
        ids = _as_list(resource.get("identifier"))
        code = _as_str(ids[0].get("value")) if ids and isinstance(ids[0], dict) else ""
        return f"PractitionerRole ({code})" if code else "PractitionerRole"
    if rtype == "Organization":
        name = _as_str(resource.get("name"))
        ids = _as_list(resource.get("identifier"))
        ods = _as_str(ids[0].get("value")) if ids and isinstance(ids[0], dict) else ""
        if name and ods:
            return f"Organization: {name} ({ods})"
        return f"Organization: {name or ods or 'unnamed'}"
    if rtype == "ServiceRequest":
        ids = _as_list(resource.get("identifier"))
        val = _as_str(ids[0].get("value")) if ids and isinstance(ids[0], dict) else ""
        return f"ServiceRequest ({val})" if val else "ServiceRequest"
    if rtype == "Procedure":
        code_obj = _as_dict(resource.get("code"))
        codings = _as_list(code_obj.get("coding"))
        c = _as_str(codings[0].get("code")) if codings and isinstance(codings[0], dict) else ""
        return f"Procedure ({c})" if c else "Procedure"
    if rtype == "Appointment":
        status = _as_str(resource.get("status"))
        return f"Appointment ({status})" if status else "Appointment"
    if rtype == "Encounter":
        status = _as_str(resource.get("status"))
        return f"Encounter ({status})" if status else "Encounter"
    if rtype == "Location":
        ids = _as_list(resource.get("identifier"))
        val = _as_str(ids[0].get("value")) if ids and isinstance(ids[0], dict) else ""
        return f"Location ({val})" if val else "Location"
    if rtype == "MessageHeader":
        ev = _as_dict(resource.get("eventCoding"))
        code = _as_str(ev.get("code"))
        return f"MessageHeader ({code})" if code else "MessageHeader"
    return rtype or "Resource"


class _ReverseBuilder:
    """Collects reconstructed XML fields and FieldLinks while traversing a FHIR Bundle."""

    def __init__(self, bundle: dict[str, Any], json_spans: dict[str, LineSpan]) -> None:
        self.bundle = bundle
        self.json_spans = json_spans
        self.xml_fields: dict[str, str] = {}
        self.links: list[FieldLink] = []
        self.warnings: list[str] = []
        self.resources: list[ResourceEntryInfo] = []
        self.uuid_map: dict[str, ResourceEntryInfo] = {}
        self._link_counter = 0

        # Summary accumulators
        self.event_code = ""
        self.event_display = ""
        self.health_board_name = ""
        self.system_id = ""
        self.patient_name = ""
        self.nhs_number = ""
        self.crn = ""
        self.pathway = ""
        self.event_date = ""

        # Reference hints for distinguishing Referrer vs Consultant Practitioners
        self._requester_ref = ""
        self._performer_refs: set[str] = set()
        self._role_practitioner_refs: set[str] = set()
        # (class code, status) of the first Encounter; resolves the IG "encounter" event code
        self._encounter_key: tuple[str, str] = ("", "")
        # Status of the first Appointment; resolves the IG "appointment" event code
        self._appointment_status = ""

    def _set_xml(self, tag: str, value: str) -> None:
        if tag and value and tag not in self.xml_fields:
            self.xml_fields[tag] = value

    def _add_link(
        self,
        fhir_path: str,
        fhir_label: str,
        xml_tag: str,
        xml_value: str,
        fhir_value: str,
        confidence: MappingConfidence,
        mapper_source: str,
        note: str,
    ) -> None:
        self._link_counter += 1
        span = find_span_for_path(self.json_spans, fhir_path)
        self.links.append(
            FieldLink(
                link_id=f"link-{self._link_counter}",
                fhir_path=fhir_path,
                fhir_label=fhir_label,
                xml_tag=xml_tag,
                xml_value=xml_value,
                fhir_value=fhir_value,
                confidence=confidence,
                mapper_source=mapper_source,
                note=note,
                fhir_span=span,
                xml_span=None,
            )
        )

    def _collect_reference_hints(self, entries: list[Any]) -> None:
        """Pre-scan ServiceRequest and PractitionerRole to identify referrer vs consultant."""
        for raw_entry in entries:
            entry = _as_dict(raw_entry)
            res = _as_dict(entry.get("resource"))
            rtype = _as_str(res.get("resourceType"))
            if rtype == "ServiceRequest":
                req = _as_str(_as_dict(res.get("requester")).get("reference"))
                if req:
                    self._requester_ref = req
                for perf in _as_list(res.get("performer")):
                    ref = _as_str(_as_dict(perf).get("reference"))
                    if ref:
                        self._performer_refs.add(ref)
            elif rtype == "PractitionerRole":
                prac_ref = _as_str(_as_dict(res.get("practitioner")).get("reference"))
                if prac_ref:
                    self._role_practitioner_refs.add(prac_ref)

    def _classify_practitioner_role(self, full_url: str, resource: dict[str, Any], is_referral: bool) -> str:
        """Determine whether a Practitioner entry is Referrer, Consultant, or generic."""
        if not is_referral:
            return "Practitioner"
        if full_url and full_url == self._requester_ref:
            return "Practitioner (Referrer)"
        if full_url and (full_url in self._performer_refs or full_url in self._role_practitioner_refs):
            return "Practitioner (Consultant)"
        for ident in _as_list(resource.get("identifier")):
            sys_url = _as_str(_as_dict(ident).get("system")).lower()
            if "referrer" in sys_url:
                return "Practitioner (Referrer)"
            if "consultant" in sys_url:
                return "Practitioner (Consultant)"
        return "Practitioner (Consultant)"

    def run(self) -> ReverseResult:
        rtype = _as_str(self.bundle.get("resourceType"))
        if rtype and rtype != "Bundle":
            self.warnings.append(f"Expected resourceType 'Bundle', found {rtype!r}.")

        entries = _as_list(self.bundle.get("entry"))
        if not entries:
            self.warnings.append("Bundle has no entries.")

        self._collect_reference_hints(entries)
        self._encounter_key = _first_encounter_key(entries)
        self._appointment_status = _as_str(_first_appointment(entries).get("status"))

        # Detect whether this is a REFERRAL bundle
        is_referral = any(
            _as_str(_as_dict(_as_dict(e).get("resource")).get("resourceType")) == "ServiceRequest"
            for e in entries
        )

        # Top-level Bundle synthetic metadata
        if "meta" in self.bundle:
            self._add_link(
                "meta",
                "Bundle.meta",
                "",
                "",
                _as_str(_as_dict(self.bundle.get("meta")).get("profile")),
                "synthetic",
                "proms_transformer.py",
                "Transformer-generated FHIR profile metadata (no XML source).",
            )

        # First pass: index all resources and build uuid_map
        for idx, raw_entry in enumerate(entries):
            entry = _as_dict(raw_entry)
            res = _as_dict(entry.get("resource"))
            res_type = _as_str(res.get("resourceType")) or "Unknown"
            full_url = _as_str(entry.get("fullUrl"))
            res_id = _as_str(res.get("id"))
            entry_span = find_span_for_path(self.json_spans, f"entry[{idx}]") or LineSpan(1, 1)

            role_label = (
                self._classify_practitioner_role(full_url, res, is_referral)
                if res_type == "Practitioner"
                else res_type
            )
            info = ResourceEntryInfo(
                entry_index=idx,
                resource_type=res_type,
                role_label=role_label,
                full_url=full_url,
                resource_id=res_id,
                display_summary=_resource_display_summary(res),
                fhir_span=entry_span,
            )
            self.resources.append(info)
            if full_url:
                self.uuid_map[full_url] = info
            if res_id:
                self.uuid_map[f"urn:uuid:{res_id}"] = info

        # Second pass: reverse-map each resource
        for idx, raw_entry in enumerate(entries):
            entry = _as_dict(raw_entry)
            res = _as_dict(entry.get("resource"))
            res_type = _as_str(res.get("resourceType"))
            full_url = _as_str(entry.get("fullUrl"))
            base = f"entry[{idx}].resource"

            if res_type == "MessageHeader":
                self._map_message_header(res, base)
            elif res_type == "Patient":
                self._map_patient(res, base)
            elif res_type == "ServiceRequest":
                self._map_service_request(res, base)
            elif res_type == "Procedure":
                self._map_procedure(res, base)
            elif res_type == "Appointment":
                self._map_appointment(res, base)
            elif res_type == "Encounter":
                self._map_encounter(res, base)
            elif res_type == "PractitionerRole":
                self._map_practitioner_role(res, base)
            elif res_type == "Practitioner":
                role_label = self._classify_practitioner_role(full_url, res, is_referral)
                self._map_practitioner(res, base, is_referrer=(role_label == "Practitioner (Referrer)"))
            elif res_type == "Organization":
                self._map_organization(res, base)
            elif res_type == "Location":
                self._map_location(res, base)

        # Assemble grouped XML in logical WPAS PromsEventRequest order
        xml_text, xml_spans = self._render_xml()

        # Attach XML spans to all links
        for link in self.links:
            if link.xml_tag and link.xml_tag in xml_spans:
                link.xml_span = xml_spans[link.xml_tag]

        summary = BundleSummary(
            event_code=self.event_code,
            event_display=self.event_display,
            health_board_name=self.health_board_name,
            system_id=self.system_id,
            patient_name=self.patient_name,
            nhs_number=self.nhs_number,
            crn=self.crn,
            pathway=self.pathway,
            event_date=self.event_date,
            resource_count=len(self.resources),
        )

        pretty_json, _ = format_json_with_spans(self.bundle)
        return ReverseResult(
            pretty_json=pretty_json,
            xml_text=xml_text,
            summary=summary,
            resources=self.resources,
            links=self.links,
            uuid_map=self.uuid_map,
            warnings=self.warnings,
            mode="reverse",
        )

    # --- Per-resource reverse mappers ----------------------------------------

    def _map_message_header(self, res: dict[str, Any], base: str) -> None:
        ev = _as_dict(res.get("eventCoding"))
        raw_code = _as_str(ev.get("code"))
        ev_display = _as_str(ev.get("display"))
        if raw_code:
            # IG bundles emit lowercase IG event codes (e.g. "procedure"); WPAS XML uses its own uppercase codes
            if raw_code == "encounter" and self._encounter_key in _IG_ENCOUNTER_TO_WPAS:
                xml_event_code = _IG_ENCOUNTER_TO_WPAS[self._encounter_key]
            elif raw_code == "appointment" and self._appointment_status in _IG_APPOINTMENT_TO_WPAS:
                xml_event_code = _IG_APPOINTMENT_TO_WPAS[self._appointment_status]
            else:
                xml_event_code = _IG_EVENT_TO_WPAS.get(raw_code, raw_code.upper())
            self.event_code = xml_event_code
            self.event_display = ev_display
            self._set_xml("eventCode", xml_event_code)
            conf: MappingConfidence = "exact" if raw_code == xml_event_code else "inferred"
            note = (
                "Direct mapping from MessageHeader.eventCoding.code to <eventCode>."
                if conf == "exact"
                else f"WPAS IG event code '{raw_code}' restored to WPAS <eventCode> '{xml_event_code}'."
            )
            self._add_link(
                f"{base}.eventCoding",
                "MessageHeader.eventCoding",
                "eventCode",
                xml_event_code,
                raw_code,
                conf,
                "message_header_mapper.py",
                note,
            )

        src = _as_dict(res.get("source"))
        endpoint = _as_str(src.get("endpoint"))
        src_name = _as_str(src.get("name"))
        sys_id = _extract_system_id_from_endpoint(endpoint)
        if sys_id:
            self.system_id = sys_id
            self._set_xml("system_id", sys_id)
            board = _BOARD_BY_ID.get(sys_id)
            self.health_board_name = src_name or (board.name if board else "")
            self._add_link(
                f"{base}.source",
                "MessageHeader.source",
                "system_id",
                sys_id,
                endpoint,
                "exact",
                "message_header_mapper.py",
                f"Extracted system_id '{sys_id}' from source.endpoint ({self.health_board_name or 'custom board'}).",
            )
        elif src_name:
            self.health_board_name = src_name

        if "destination" in res:
            self._add_link(
                f"{base}.destination",
                "MessageHeader.destination",
                "",
                "",
                _as_str(_as_dict(_as_list(res.get("destination"))[0]).get("endpoint"))
                if _as_list(res.get("destination"))
                else "",
                "synthetic",
                "message_header_mapper.py",
                "Fixed Promptly Collect destination configured via environment variable (no XML source).",
            )
        if "sender" in res:
            self._add_link(
                f"{base}.sender",
                "MessageHeader.sender",
                "system_id" if self.system_id else "",
                self.system_id,
                _as_str(_as_dict(res.get("sender")).get("display")),
                "inferred" if self.system_id else "synthetic",
                "message_header_mapper.py",
                "References Organization entry derived from <system_id> / <hbCode>.",
            )
        if "focus" in res:
            self._add_link(
                f"{base}.focus",
                "MessageHeader.focus",
                "",
                "",
                f"{len(_as_list(res.get('focus')))} focus reference(s)",
                "synthetic",
                "message_header_mapper.py",
                "Bundle-internal urn:uuid references generated by the transformer.",
            )
        if "definition" in res:
            self._add_link(
                f"{base}.definition",
                "MessageHeader.definition",
                "eventCode" if self.event_code else "",
                self.event_code,
                _as_str(res.get("definition")),
                "inferred" if self.event_code else "synthetic",
                "message_header_mapper.py",
                "Canonical MessageDefinition URL derived from <eventCode>.",
            )

    def _map_patient(self, res: dict[str, Any], base: str) -> None:
        # Identifiers: NHS Number + PAS / CRN
        for i, raw_ident in enumerate(_as_list(res.get("identifier"))):
            ident = _as_dict(raw_ident)
            sys_url = _as_str(ident.get("system"))
            val = _as_str(ident.get("value"))
            ipath = f"{base}.identifier[{i}]"

            if sys_url == _NHS_NUMBER_SYSTEM:
                if val:
                    self.nhs_number = val
                    self._set_xml("nhsNumber", val)
                    self._add_link(
                        ipath,
                        "Patient.identifier (NHS Number)",
                        "nhsNumber",
                        val,
                        val,
                        "exact",
                        "patient_mapper.py",
                        "Direct 1:1 mapping from <nhsNumber>.",
                    )
                for e_idx, raw_ext in enumerate(_as_list(ident.get("extension"))):
                    ext = _as_dict(raw_ext)
                    if _as_str(ext.get("url")) == _NHS_CERT_EXT:
                        codings = _as_list(_as_dict(ext.get("valueCodeableConcept")).get("coding"))
                        cert_code = _as_str(_as_dict(codings[0]).get("code")) if codings else ""
                        if cert_code:
                            self._set_xml("NHS_CERTIFICATION", cert_code)
                            self._add_link(
                                f"{ipath}.extension[{e_idx}]",
                                "Patient.identifier.extension (NHS Verification)",
                                "NHS_CERTIFICATION",
                                cert_code,
                                cert_code,
                                "exact",
                                "patient_mapper.py",
                                "Direct 1:1 mapping from <NHS_CERTIFICATION>.",
                            )
            elif "pas-identifier" in sys_url.lower():
                if val:
                    self.crn = val
                    self._set_xml("crn", val)
                    self._add_link(
                        ipath,
                        "Patient.identifier (PAS / CRN)",
                        "crn",
                        val,
                        val,
                        "exact",
                        "patient_mapper.py",
                        "Direct 1:1 mapping from <crn> (or legacy UNIT_NUMBER).",
                    )
                if not self.system_id:
                    inferred_id = _extract_system_id_from_url_domain(sys_url)
                    if inferred_id:
                        self.system_id = inferred_id
                        self._set_xml("system_id", inferred_id)
                        board = _BOARD_BY_ID.get(inferred_id)
                        if board and not self.health_board_name:
                            self.health_board_name = board.name

        # Name
        names = _as_list(res.get("name"))
        if names:
            name0 = _as_dict(names[0])
            npath = f"{base}.name[0]"
            prefixes = _as_list(name0.get("prefix"))
            if prefixes and _as_str(prefixes[0]):
                title = _as_str(prefixes[0])
                self._set_xml("patientTitle", title)
                self._add_link(
                    f"{npath}.prefix",
                    "Patient.name[0].prefix",
                    "patientTitle",
                    title,
                    title,
                    "exact",
                    "patient_mapper.py",
                    "Direct 1:1 mapping from <patientTitle>.",
                )

            givens = _as_list(name0.get("given"))
            first_display = ""
            if givens and _as_str(givens[0]):
                given_str = _as_str(givens[0])
                first_display = given_str
                if " " in given_str:
                    first, middle = given_str.split(" ", 1)
                    self._set_xml("patientFirstname", first)
                    self._set_xml("patientMiddlename", middle)
                    self._add_link(
                        f"{npath}.given",
                        "Patient.name[0].given",
                        "patientFirstname",
                        first,
                        given_str,
                        "inferred",
                        "patient_mapper.py",
                        "Transformer space-joins <patientFirstname> + <patientMiddlename>; split on first space.",
                    )
                    self._add_link(
                        f"{npath}.given[0]",
                        "Patient.name[0].given (middle)",
                        "patientMiddlename",
                        middle,
                        given_str,
                        "inferred",
                        "patient_mapper.py",
                        "Inferred middle name after first space in Patient.name[0].given[0].",
                    )
                else:
                    self._set_xml("patientFirstname", given_str)
                    self._add_link(
                        f"{npath}.given",
                        "Patient.name[0].given",
                        "patientFirstname",
                        given_str,
                        given_str,
                        "exact",
                        "patient_mapper.py",
                        "Direct 1:1 mapping from <patientFirstname>.",
                    )

            family = _as_str(name0.get("family"))
            if family:
                self._set_xml("patientSurname", family)
                self._add_link(
                    f"{npath}.family",
                    "Patient.name[0].family",
                    "patientSurname",
                    family,
                    family,
                    "exact",
                    "patient_mapper.py",
                    "Direct 1:1 mapping from <patientSurname>.",
                )
            self.patient_name = " ".join(p for p in (first_display, family) if p)

        # Gender
        gender = _as_str(res.get("gender"))
        if gender:
            xml_gender = _GENDER_REVERSE.get(gender.lower(), gender)
            self._set_xml("gender", xml_gender)
            self._add_link(
                f"{base}.gender",
                "Patient.gender",
                "gender",
                xml_gender,
                gender,
                "inferred",
                "patient_mapper.py",
                f"Mapped '{gender}' -> '{xml_gender}' (original WPAS code could also be numeric e.g. 1/2).",
            )

        # Birth date
        birth_date = _as_str(res.get("birthDate"))
        if birth_date:
            self._set_xml("dob", birth_date)
            self._add_link(
                f"{base}.birthDate",
                "Patient.birthDate",
                "dob",
                birth_date,
                birth_date,
                "exact",
                "patient_mapper.py",
                "Direct 1:1 mapping from <dob>.",
            )

        # Deceased
        if "deceasedDateTime" in res:
            dod = _as_str(res.get("deceasedDateTime"))
            dod_date, _ = _split_iso_datetime(dod)
            self._set_xml("DOD", dod_date or dod)
            self._add_link(
                f"{base}.deceasedDateTime",
                "Patient.deceasedDateTime",
                "DOD",
                dod_date or dod,
                dod,
                "exact",
                "patient_mapper.py",
                "Mapped from <DOD> (or legacy <DEATHDATE>).",
            )
        elif res.get("deceasedBoolean") is True:
            self._set_xml("DOD", "UNKNOWN")
            self._add_link(
                f"{base}.deceasedBoolean",
                "Patient.deceasedBoolean",
                "DOD",
                "UNKNOWN",
                "true",
                "inferred",
                "patient_mapper.py",
                "Set to true when <DOD> was non-empty but unparseable as a date.",
            )

        # Address
        addresses = _as_list(res.get("address"))
        if addresses:
            addr = _as_dict(addresses[0])
            apath = f"{base}.address[0]"
            addr_lines = _as_list(addr.get("line"))
            if addr_lines and _as_str(addr_lines[0]):
                line0 = _as_str(addr_lines[0])
                if ", " in line0:
                    building, street = line0.split(", ", 1)
                    self._set_xml("buildingName", building)
                    self._set_xml("streetRoadName", street)
                    self._add_link(
                        f"{apath}.line",
                        "Patient.address[0].line",
                        "buildingName",
                        building,
                        line0,
                        "inferred",
                        "patient_mapper.py",
                        "Transformer comma-joins <buildingName> + <streetRoadName>; split on first ', '.",
                    )
                    self._add_link(
                        f"{apath}.line[0]",
                        "Patient.address[0].line (street)",
                        "streetRoadName",
                        street,
                        line0,
                        "inferred",
                        "patient_mapper.py",
                        "Inferred <streetRoadName> after ', ' in Patient.address[0].line[0].",
                    )
                else:
                    self._set_xml("buildingName", line0)
                    self._add_link(
                        f"{apath}.line",
                        "Patient.address[0].line",
                        "buildingName",
                        line0,
                        line0,
                        "inferred",
                        "patient_mapper.py",
                        "Single address line could originate from <buildingName> or <streetRoadName>.",
                    )

            city = _as_str(addr.get("city"))
            if city:
                self._set_xml("postTown", city)
                self._add_link(
                    f"{apath}.city",
                    "Patient.address[0].city",
                    "postTown",
                    city,
                    city,
                    "exact",
                    "patient_mapper.py",
                    "Direct 1:1 mapping from <postTown>.",
                )
            district = _as_str(addr.get("district"))
            if district:
                self._set_xml("postalCounty", district)
                self._add_link(
                    f"{apath}.district",
                    "Patient.address[0].district",
                    "postalCounty",
                    district,
                    district,
                    "exact",
                    "patient_mapper.py",
                    "Direct 1:1 mapping from <postalCounty>.",
                )
            postcode = _as_str(addr.get("postalCode"))
            if postcode:
                self._set_xml("postCode", postcode)
                self._add_link(
                    f"{apath}.postalCode",
                    "Patient.address[0].postalCode",
                    "postCode",
                    postcode,
                    postcode,
                    "exact",
                    "patient_mapper.py",
                    "Direct 1:1 mapping from <postCode>.",
                )

        # Telecom
        for t_idx, raw_cp in enumerate(_as_list(res.get("telecom"))):
            cp = _as_dict(raw_cp)
            sys_val = _as_str(cp.get("system")).lower()
            use_val = _as_str(cp.get("use")).lower()
            val = _as_str(cp.get("value"))
            if not val:
                continue
            tag = ""
            if sys_val == "email":
                tag = "email"
            elif sys_val == "phone":
                if use_val == "home":
                    tag = "home_phone"
                elif use_val == "work":
                    tag = "work_phone"
                elif use_val == "mobile":
                    tag = "mobile_phone"
                else:
                    tag = "home_phone"
            if tag:
                self._set_xml(tag, val)
                self._add_link(
                    f"{base}.telecom[{t_idx}]",
                    f"Patient.telecom[{t_idx}] ({tag})",
                    tag,
                    val,
                    val,
                    "exact",
                    "patient_mapper.py",
                    f"Direct 1:1 mapping from <{tag}>.",
                )

        # Ethnic category extension
        for e_idx, raw_ext in enumerate(_as_list(res.get("extension"))):
            ext = _as_dict(raw_ext)
            if _as_str(ext.get("url")) == _ETHNIC_EXT:
                vcc = _as_dict(ext.get("valueCodeableConcept"))
                codings = _as_list(vcc.get("coding"))
                c0 = _as_dict(codings[0]) if codings else {}
                ecode = _as_str(c0.get("code"))
                edisp = _as_str(c0.get("display")) or _as_str(vcc.get("text"))
                if ecode:
                    self._set_xml("ethnic_origin_code", ecode)
                    self._add_link(
                        f"{base}.extension[{e_idx}].valueCodeableConcept.coding[0].code",
                        "Patient.extension (Ethnic Code)",
                        "ethnic_origin_code",
                        ecode,
                        ecode,
                        "exact",
                        "patient_mapper.py",
                        "Direct 1:1 mapping from <ethnic_origin_code>.",
                    )
                if edisp:
                    self._set_xml("ethnic_origin", edisp)
                    self._add_link(
                        f"{base}.extension[{e_idx}].valueCodeableConcept.coding[0].display",
                        "Patient.extension (Ethnic Origin)",
                        "ethnic_origin",
                        edisp,
                        edisp,
                        "exact",
                        "patient_mapper.py",
                        "Direct 1:1 mapping from <ethnic_origin>.",
                    )

        # Communication / spoken language
        comms = _as_list(res.get("communication"))
        if comms:
            lang = _as_dict(_as_dict(comms[0]).get("language"))
            codings = _as_list(lang.get("coding"))
            c0 = _as_dict(codings[0]) if codings else {}
            lcode = _as_str(c0.get("code"))
            ldisp = _as_str(c0.get("display"))
            if lcode:
                self._set_xml("preferred_spoken_language_code", lcode)
                self._add_link(
                    f"{base}.communication[0].language.coding[0].code",
                    "Patient.communication (Language Code)",
                    "preferred_spoken_language_code",
                    lcode,
                    lcode,
                    "exact",
                    "patient_mapper.py",
                    "Direct 1:1 mapping from <preferred_spoken_language_code>.",
                )
            if ldisp:
                self._set_xml("spoken_language", ldisp)
                self._add_link(
                    f"{base}.communication[0].language.coding[0].display",
                    "Patient.communication (Spoken Language)",
                    "spoken_language",
                    ldisp,
                    ldisp,
                    "exact",
                    "patient_mapper.py",
                    "Direct 1:1 mapping from <spoken_language>.",
                )

        if "active" in res:
            self._add_link(
                f"{base}.active",
                "Patient.active",
                "",
                "",
                str(res.get("active")).lower(),
                "synthetic",
                "patient_mapper.py",
                "Hardcoded to true by patient_mapper.py (no XML source).",
            )

    def _map_service_request(self, res: dict[str, Any], base: str) -> None:
        ids = _as_list(res.get("identifier"))
        if ids:
            val = _as_str(_as_dict(ids[0]).get("value"))
            if val:
                self._set_xml("pathway", val)
                self.pathway = f"{self.pathway} / {val}".strip(" /") if self.pathway else val
                self._add_link(
                    f"{base}.identifier[0]",
                    "ServiceRequest.identifier[0]",
                    "pathway",
                    val,
                    val,
                    "exact",
                    "service_request_mapper.py",
                    "Direct 1:1 mapping from <pathway>.",
                )

        code = _as_dict(res.get("code"))
        codings = _as_list(code.get("coding"))
        if codings:
            ep = _as_str(_as_dict(codings[0]).get("code"))
            if ep:
                self._set_xml("eventPathway", ep)
                self.pathway = f"{ep} / {self.pathway}".strip(" /") if self.pathway else ep
                self._add_link(
                    f"{base}.code",
                    "ServiceRequest.code",
                    "eventPathway",
                    ep,
                    ep,
                    "exact",
                    "service_request_mapper.py",
                    "Direct 1:1 mapping from <eventPathway>.",
                )

        occ = _as_str(res.get("occurrenceDateTime"))
        if occ:
            occ_date, _ = _split_iso_datetime(occ)
            self.event_date = occ_date or occ
            self._set_xml("eventDate", self.event_date)
            self._add_link(
                f"{base}.occurrenceDateTime",
                "ServiceRequest.occurrenceDateTime",
                "eventDate",
                self.event_date,
                occ,
                "exact",
                "service_request_mapper.py",
                "Direct 1:1 mapping from <eventDate>.",
            )

        for field_name, note in (
            ("status", "Hardcoded to 'active' by service_request_mapper.py."),
            ("intent", "Hardcoded to 'order' by service_request_mapper.py."),
            ("doNotPerform", "Hardcoded to false by service_request_mapper.py."),
            ("subject", "Internal urn:uuid reference to Patient entry."),
            ("requester", "Internal urn:uuid reference to referring Practitioner entry."),
            ("performer", "Internal urn:uuid reference to consultant Practitioner entry."),
        ):
            if field_name in res:
                self._add_link(
                    f"{base}.{field_name}",
                    f"ServiceRequest.{field_name}",
                    "",
                    "",
                    _as_str(res.get(field_name)),
                    "synthetic",
                    "service_request_mapper.py",
                    note,
                )

    def _map_procedure(self, res: dict[str, Any], base: str) -> None:
        ids = _as_list(res.get("identifier"))
        if ids:
            val = _as_str(_as_dict(ids[0]).get("value"))
            if val:
                self._set_xml("activityNotekey", val)
                self._add_link(
                    f"{base}.identifier[0]",
                    "Procedure.identifier",
                    "activityNotekey",
                    val,
                    val,
                    "exact",
                    "procedure_mapper.py",
                    "Direct 1:1 mapping from <activityNotekey>.",
                )

        code = _as_dict(res.get("code"))
        codings = _as_list(code.get("coding"))
        if codings:
            ep = _as_str(_as_dict(codings[0]).get("code"))
            if ep:
                self._set_xml("eventPathway", ep)
                self.pathway = ep
                self._add_link(
                    f"{base}.code",
                    "Procedure.code",
                    "eventPathway",
                    ep,
                    ep,
                    "exact",
                    "procedure_mapper.py",
                    "Direct 1:1 mapping from <eventPathway>.",
                )

        for field_name, note in (
            ("status", "Hardcoded to 'completed' by procedure_mapper.py (no XML source)."),
            ("subject", "Internal urn:uuid reference to Patient entry."),
            ("performer", "Internal urn:uuid reference to consultant Practitioner entry."),
        ):
            if field_name in res:
                self._add_link(
                    f"{base}.{field_name}",
                    f"Procedure.{field_name}",
                    "",
                    "",
                    _as_str(res.get(field_name)),
                    "synthetic",
                    "procedure_mapper.py",
                    note,
                )

    def _map_appointment(self, res: dict[str, Any], base: str) -> None:
        ids = _as_list(res.get("identifier"))
        if ids:
            val = _as_str(_as_dict(ids[0]).get("value"))
            if val:
                self._set_xml("activityNotekey", val)
                self._add_link(
                    f"{base}.identifier[0]",
                    "Appointment.identifier[0]",
                    "activityNotekey",
                    val,
                    val,
                    "exact",
                    "appointment_mapper.py",
                    "Direct 1:1 mapping from <activityNotekey>.",
                )

        stypes = _as_list(res.get("serviceType"))
        if stypes:
            codings = _as_list(_as_dict(stypes[0]).get("coding"))
            disp = _as_str(_as_dict(codings[0]).get("display")) if codings else ""
            if disp:
                self._set_xml("main_specialty_name", disp)
                self._add_link(
                    f"{base}.serviceType[0]",
                    "Appointment.serviceType[0]",
                    "main_specialty_name",
                    disp,
                    disp,
                    "exact",
                    "appointment_mapper.py",
                    "Direct 1:1 mapping from <main_specialty_name>.",
                )

        start = _as_str(res.get("start"))
        if start:
            d, t = _split_iso_datetime(start)
            if d:
                self.event_date = d
                self._set_xml("appointmentDate", d)
                self._add_link(
                    f"{base}.start",
                    "Appointment.start (date)",
                    "appointmentDate",
                    d,
                    start,
                    "inferred" if t else "exact",
                    "appointment_mapper.py",
                    "Combined from <appointmentDate> + <appointmentTime>.",
                )
            if t:
                self._set_xml("appointmentTime", t)
                self._add_link(
                    f"{base}.start",
                    "Appointment.start (time)",
                    "appointmentTime",
                    t,
                    start,
                    "inferred",
                    "appointment_mapper.py",
                    "Time component extracted from Appointment.start.",
                )

        if "end" in res:
            self._add_link(
                f"{base}.end",
                "Appointment.end",
                "",
                "",
                _as_str(res.get("end")),
                "synthetic",
                "appointment_mapper.py",
                "Set equal to Appointment.start (WPAS does not supply an end time).",
            )

        is_ig = _is_ig_appointment(res)
        for p_idx, raw_p in enumerate(_as_list(res.get("participant"))):
            part = _as_dict(raw_p)
            actor_type = _as_str(_as_dict(part.get("actor")).get("type"))
            status = _as_str(part.get("status")).lower()
            if is_ig:
                # IG bundles hardcode "accepted"; it does not come from <CONFIRM_APPT>.
                self._add_link(
                    f"{base}.participant[{p_idx}].status",
                    f"Appointment.participant ({actor_type or 'actor'} status)",
                    "",
                    "",
                    status,
                    "synthetic",
                    "appointment_mapper.py",
                    "Hardcoded 'accepted' for WPAS IG bundles (no WPAS source field).",
                )
            elif actor_type == "Patient":
                confirm = _CONFIRM_APPT_REVERSE.get(status, "")
                if confirm:
                    self._set_xml("CONFIRM_APPT", confirm)
                    self._add_link(
                        f"{base}.participant[{p_idx}].status",
                        "Appointment.participant (Patient status)",
                        "CONFIRM_APPT",
                        confirm,
                        status,
                        "exact",
                        "appointment_mapper.py",
                        f"'{status}' maps back to <CONFIRM_APPT>{confirm}</CONFIRM_APPT>.",
                    )
                else:
                    self._add_link(
                        f"{base}.participant[{p_idx}].status",
                        "Appointment.participant (Patient status)",
                        "",
                        "",
                        status,
                        "synthetic",
                        "appointment_mapper.py",
                        "'tentative' is the default when <CONFIRM_APPT> is absent/empty.",
                    )

    def _map_encounter(self, res: dict[str, Any], base: str) -> None:
        ids = _as_list(res.get("identifier"))
        if ids:
            val = _as_str(_as_dict(ids[0]).get("value"))
            if val:
                self._set_xml("activityNotekey", val)
                self._add_link(
                    f"{base}.identifier[0]",
                    "Encounter.identifier[0]",
                    "activityNotekey",
                    val,
                    val,
                    "exact",
                    "encounter_mapper.py",
                    "Direct 1:1 mapping from <activityNotekey>.",
                )

        if "class" in res:
            self._add_link(
                f"{base}.class",
                "Encounter.class",
                "eventCode" if self.event_code else "",
                self.event_code,
                _as_str(_as_dict(res.get("class")).get("code")),
                "inferred" if self.event_code else "synthetic",
                "encounter_mapper.py",
                "Derived from <eventCode> routing table (IMP / PRENC / AMB).",
            )
        if "status" in res:
            self._add_link(
                f"{base}.status",
                "Encounter.status",
                "eventCode" if self.event_code else "",
                self.event_code,
                _as_str(res.get("status")),
                "inferred" if self.event_code else "synthetic",
                "encounter_mapper.py",
                "Derived from <eventCode> routing table (in-progress / planned / finished).",
            )

    def _map_practitioner_role(self, res: dict[str, Any], base: str) -> None:
        ids = _as_list(res.get("identifier"))
        if ids:
            val = _as_str(_as_dict(ids[0]).get("value"))
            if val:
                self._set_xml("consultant_code", val)
                self._add_link(
                    f"{base}.identifier[0]",
                    "PractitionerRole.identifier[0]",
                    "consultant_code",
                    val,
                    val,
                    "exact",
                    "practitioner_role_mapper.py",
                    "Direct 1:1 mapping from <consultant_code>.",
                )

        specs = _as_list(res.get("specialty"))
        if specs:
            codings = _as_list(_as_dict(specs[0]).get("coding"))
            if codings:
                c0 = _as_dict(codings[0])
                scode = _as_str(c0.get("code"))
                sdisp = _as_str(c0.get("display"))
                if scode:
                    self._set_xml("consultant_specialty", scode)
                    self._add_link(
                        f"{base}.specialty[0].coding[0].code",
                        "PractitionerRole.specialty (code)",
                        "consultant_specialty",
                        scode,
                        scode,
                        "exact",
                        "practitioner_role_mapper.py",
                        "First 3 digits of <consultant_specialty> (when in UKCore practice setting list).",
                    )
                if sdisp:
                    self._set_xml("main_specialty_name", sdisp)
                    self._add_link(
                        f"{base}.specialty[0].coding[0].display",
                        "PractitionerRole.specialty (display)",
                        "main_specialty_name",
                        sdisp,
                        sdisp,
                        "exact",
                        "practitioner_role_mapper.py",
                        "Mapped from <specialty_name> / <main_specialty_name>.",
                    )

    def _map_practitioner(self, res: dict[str, Any], base: str, is_referrer: bool) -> None:
        code_tag = "referrer_code" if is_referrer else "consultant_code"
        name_tag = "referrer_name" if is_referrer else "clinicianName"
        role_desc = "Referrer" if is_referrer else "Consultant"

        ids = _as_list(res.get("identifier"))
        if ids:
            val = _as_str(_as_dict(ids[0]).get("value"))
            if val:
                self._set_xml(code_tag, val)
                self._add_link(
                    f"{base}.identifier[0]",
                    f"Practitioner ({role_desc}).identifier[0]",
                    code_tag,
                    val,
                    val,
                    "exact",
                    "participant_mappers.py",
                    f"Direct 1:1 mapping from <{code_tag}>.",
                )

        names = _as_list(res.get("name"))
        if names:
            text = _as_str(_as_dict(names[0]).get("text"))
            if text:
                self._set_xml(name_tag, text)
                self._add_link(
                    f"{base}.name[0]",
                    f"Practitioner ({role_desc}).name[0]",
                    name_tag,
                    text,
                    text,
                    "exact",
                    "participant_mappers.py",
                    f"Direct 1:1 mapping from <{name_tag}> (free text).",
                )

    def _map_organization(self, res: dict[str, Any], base: str) -> None:
        ids = _as_list(res.get("identifier"))
        ods = ""
        if ids:
            ident0 = _as_dict(ids[0])
            if _as_str(ident0.get("system")) == _ODS_SYSTEM or _as_str(ident0.get("value")):
                ods = _as_str(ident0.get("value"))

        if ods:
            self._set_xml("hbCode", ods)
            board = _BOARD_BY_ODS.get(ods.upper())
            if board and not self.system_id:
                self.system_id = board.system_id
                self._set_xml("system_id", board.system_id)
            if board and not self.health_board_name:
                self.health_board_name = board.name
            self._add_link(
                f"{base}.identifier[0]",
                "Organization.identifier[0] (ODS)",
                "hbCode",
                ods,
                ods,
                "inferred" if self.system_id else "exact",
                "participant_mappers.py",
                "ODS code resolved from <system_id> lookup (or fallback <hbCode>).",
            )

        org_name = _as_str(res.get("name"))
        if org_name:
            if not self.health_board_name:
                self.health_board_name = org_name
            self._add_link(
                f"{base}.name",
                "Organization.name",
                "system_id" if self.system_id else "hbCode",
                self.system_id or ods,
                org_name,
                "inferred",
                "participant_mappers.py",
                "Health board name resolved via source_systems.py from <system_id>.",
            )

    def _map_location(self, res: dict[str, Any], base: str) -> None:
        ids = _as_list(res.get("identifier"))
        if ids:
            val = _as_str(_as_dict(ids[0]).get("value"))
            if val:
                self._set_xml("referrer_prac", val)
                self._add_link(
                    f"{base}.identifier[0]",
                    "Location.identifier[0]",
                    "referrer_prac",
                    val,
                    val,
                    "exact",
                    "location_mapper.py",
                    "Direct 1:1 mapping from <referrer_prac>.",
                )

        addr = _as_dict(res.get("address"))
        postcode = _as_str(addr.get("postalCode"))
        addr_text = _as_str(addr.get("text"))
        if postcode:
            self._set_xml("referrer_postcode", postcode)
            self._add_link(
                f"{base}.address.postalCode",
                "Location.address.postalCode",
                "referrer_postcode",
                postcode,
                postcode,
                "exact",
                "location_mapper.py",
                "Direct 1:1 mapping from <referrer_postcode>.",
            )
        if addr_text:
            # location_mapper joins referrer_location + " " + referrer_postcode
            loc_val = addr_text
            if postcode and loc_val.endswith(postcode) and len(loc_val) > len(postcode):
                loc_val = loc_val[: -len(postcode)].rstrip(" ,")
            if loc_val:
                self._set_xml("referrer_location", loc_val)
                self._add_link(
                    f"{base}.address.text",
                    "Location.address.text",
                    "referrer_location",
                    loc_val,
                    addr_text,
                    "inferred" if postcode else "exact",
                    "location_mapper.py",
                    "Location.address.text joins <referrer_location> + <referrer_postcode>.",
                )

    def _render_xml(self) -> tuple[str, dict[str, LineSpan]]:
        """Order reconstructed XML fields into clean, human-readable sections."""
        section_defs: list[tuple[str, tuple[str, ...]]] = [
            (
                "Event & Routing",
                (
                    "system_id",
                    "hbCode",
                    "eventCode",
                    "eventDate",
                    "eventPathway",
                    "pathway",
                    "activityNotekey",
                    "appointmentDate",
                    "appointmentTime",
                    "CONFIRM_APPT",
                ),
            ),
            (
                "Patient Demographics",
                (
                    "nhsNumber",
                    "NHS_CERTIFICATION",
                    "crn",
                    "patientTitle",
                    "patientFirstname",
                    "patientMiddlename",
                    "patientSurname",
                    "gender",
                    "dob",
                    "DOD",
                ),
            ),
            (
                "Patient Address & Contact",
                (
                    "buildingName",
                    "streetRoadName",
                    "postTown",
                    "postalCounty",
                    "postCode",
                    "home_phone",
                    "work_phone",
                    "mobile_phone",
                    "email",
                    "ethnic_origin_code",
                    "ethnic_origin",
                    "preferred_spoken_language_code",
                    "spoken_language",
                ),
            ),
            (
                "Referrer & Consultant",
                (
                    "referrer_prac",
                    "referrer_code",
                    "referrer_name",
                    "referrer_location",
                    "referrer_postcode",
                    "consultant_code",
                    "clinicianName",
                    "consultant_specialty",
                    "main_specialty_name",
                ),
            ),
        ]

        placed: set[str] = set()
        sections: list[tuple[str, list[tuple[str, str]]]] = []
        for title, tag_order in section_defs:
            items: list[tuple[str, str]] = []
            for tag in tag_order:
                if tag in self.xml_fields:
                    items.append((tag, self.xml_fields[tag]))
                    placed.add(tag)
            if items:
                sections.append((title, items))

        leftovers = [(k, v) for k, v in self.xml_fields.items() if k not in placed]
        if leftovers:
            sections.append(("Other", leftovers))

        return format_xml_with_spans(sections, root_tag="PromsEventRequest")


def reverse_map_fhir_bundle(raw_fhir_json: str) -> ReverseResult:
    """Parse a PROMS FHIR R4 Bundle JSON string and reconstruct its originating WPAS XML."""
    bundle = parse_fhir_json(raw_fhir_json)
    if bundle.get("resourceType") != "Bundle":
        raise ValueError(
            f"Expected a FHIR Bundle (resourceType='Bundle'), got resourceType={bundle.get('resourceType')!r}."
        )
    _, json_spans = format_json_with_spans(bundle)
    return _ReverseBuilder(bundle, json_spans).run()
