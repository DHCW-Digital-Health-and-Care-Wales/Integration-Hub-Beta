"""One-click PII anonymiser / scrubber for HL7 v2.x, XML, and JSON clinical messages."""
from __future__ import annotations

import json
import random
import re
from dataclasses import dataclass, field
from typing import Any

from ultra7.formats.fhir_dictionary import KNOWN_FHIR_RESOURCES
from ultra7.models import MessageFormat
from ultra7.nhs_number import generate_nhs_number

_SYNTHETIC_SURNAMES = ("TESTSMITH", "TESTJONES", "TESTDAVIES", "TESTEVANS", "TESTWILLIAMS", "TESTMORGAN")
_SYNTHETIC_GIVENS = ("ALICE", "DAVID", "RHIAN", "GARETH", "MEGAN", "OWEN")
_SYNTHETIC_STREETS = ("1 TEST STREET", "10 SAMPLE ROAD", "42 MOCK AVENUE", "7 DEMO CLOSE")
_SYNTHETIC_CITIES = ("CARDIFF", "SWANSEA", "NEWPORT", "BANGOR", "WREXHAM")
_SYNTHETIC_POSTCODES = ("CF10 1AA", "SA1 1AA", "NP20 1AA", "LL57 1AA", "LL11 1AA")
_SYNTHETIC_PHONES = ("07700900001", "07700900123", "07700900456", "02920180001")
_SYNTHETIC_DOBS = ("19800115", "19750622", "19910309", "19681130", "19850814")

_XML_PII_TAGS = {
    "nhsnumber",
    "nhs_number",
    "patientid",
    "crn",
    "mrn",
    "hospitalnumber",
    "patientname",
    "patientfirstname",
    "patientmiddlename",
    "patientsurname",
    "fullname",
    "family",
    "familyname",
    "surname",
    "lastname",
    "given",
    "givenname",
    "forename",
    "firstname",
    "middlename",
    "referrer_name",
    "referrername",
    "clinicianname",
    "dateofbirth",
    "dob",
    "dod",
    "deathdate",
    "birthdate",
    "deceaseddatetime",
    "address",
    "addressline",
    "addressline1",
    "addressline2",
    "addressline3",
    "buildingname",
    "street",
    "streetroadname",
    "city",
    "town",
    "posttown",
    "county",
    "postalcounty",
    "district",
    "postcode",
    "postalcode",
    "telephone",
    "phone",
    "mobile",
    "home_phone",
    "work_phone",
    "mobile_phone",
    "email",
}

_XML_VALUE_ATTR_RE = re.compile(r'(\bvalue\s*=\s*)(["\'])([^"\']*)\2')
_XML_CDATA_INNER_RE = re.compile(r"^(\s*<!\[CDATA\[)(.*?)(\]\]>\s*)$", re.DOTALL)
_XML_TOKEN_RE = re.compile(
    r"<!--.*?-->|<!\[CDATA\[.*?\]\]>|<\?.*?\?>|<!DOCTYPE\b[^>]*>|<!\[.*?\]>|"
    r"</([A-Za-z_][\w:.-]*)\s*>|"
    r"<([A-Za-z_][\w:.-]*)((?:\s(?:\"[^\"]*\"|'[^']*'|[^<>\"'/])*)?)(/?)>",
    re.DOTALL,
)


@dataclass
class _XmlElement:
    """Lightweight offset-preserving XML element node for structure-aware scrubbing."""

    full_name: str
    local_name: str
    local_lower: str
    open_start: int
    open_end: int
    attrs_start: int
    attrs_end: int
    self_closing: bool
    close_start: int
    close_end: int
    parent: _XmlElement | None = None
    children: list[_XmlElement] = field(default_factory=list)


def anonymise_message(content: str, message_format: MessageFormat, seed: int | None = None) -> str:
    """Replace clinical PII in *content* with realistic synthetic values.

    Preserves message structure, delimiters, and valid Mod-11 NHS numbers.
    """
    if not content.strip():
        return content
    rng = random.Random(seed)  # nosec B311 - synthetic test data only
    if message_format == "hl7":
        return _anonymise_hl7(content, rng)
    if message_format == "xml":
        return _anonymise_xml(content, rng)
    if message_format == "json":
        return _anonymise_json(content, rng)
    return content


def _synthetic_for_key(key: str, original: str, rng: random.Random) -> str:
    low = key.lower().replace("-", "").replace("_", "")
    if "nhs" in low:
        return generate_nhs_number(rng, spaced=" " in original)
    if "family" in low or "surname" in low or "lastname" in low:
        return rng.choice(_SYNTHETIC_SURNAMES)
    if "given" in low or "forename" in low or "firstname" in low or "middle" in low:
        return rng.choice(_SYNTHETIC_GIVENS)
    if "name" in low:
        return f"{rng.choice(_SYNTHETIC_GIVENS)} {rng.choice(_SYNTHETIC_SURNAMES)}"
    if "birth" in low or "dob" in low or "deceased" in low or "death" in low or low == "dod":
        dob = rng.choice(_SYNTHETIC_DOBS)
        if "T" in original:
            return f"{dob[:4]}-{dob[4:6]}-{dob[6:]}T00:00:00Z"
        return f"{dob[:4]}-{dob[4:6]}-{dob[6:]}" if "-" in original else dob
    if "post" in low or "zip" in low:
        return rng.choice(_SYNTHETIC_POSTCODES)
    if "city" in low or "town" in low or "county" in low or "district" in low:
        return rng.choice(_SYNTHETIC_CITIES)
    if "address" in low or "street" in low or "line" in low or "building" in low:
        return rng.choice(_SYNTHETIC_STREETS)
    if "email" in low:
        return "test.patient@example.test"
    if "phone" in low or "tel" in low or "mobile" in low:
        return rng.choice(_SYNTHETIC_PHONES)
    if low in ("patientid", "crn", "mrn", "hospitalnumber"):
        return f"TEST{rng.randint(100000, 999999)}"
    return original


# ---------------------------------------------------------------------------
# HL7 anonymiser
# ---------------------------------------------------------------------------

def _scrub_hl7_name(raw: str, comp_sep: str, rng: random.Random) -> str:
    if not raw.strip():
        return raw
    comps = raw.split(comp_sep)
    comps[0] = rng.choice(_SYNTHETIC_SURNAMES)
    if len(comps) > 1 and comps[1]:
        comps[1] = rng.choice(_SYNTHETIC_GIVENS)
    if len(comps) > 2 and comps[2]:
        comps[2] = "T"
    return comp_sep.join(comps)


def _scrub_hl7_address(raw: str, comp_sep: str, rng: random.Random) -> str:
    if not raw.strip():
        return raw
    comps = raw.split(comp_sep)
    comps[0] = rng.choice(_SYNTHETIC_STREETS)
    if len(comps) > 1 and comps[1]:
        comps[1] = ""
    if len(comps) > 2 and comps[2]:
        comps[2] = rng.choice(_SYNTHETIC_CITIES)
    if len(comps) > 4 and comps[4]:
        comps[4] = rng.choice(_SYNTHETIC_POSTCODES)
    return comp_sep.join(comps)


def _scrub_hl7_id_list(raw: str, comp_sep: str, rep_sep: str, rng: random.Random) -> str:
    if not raw.strip():
        return raw
    scrubbed_reps: list[str] = []
    for rep in raw.split(rep_sep):
        if not rep:
            scrubbed_reps.append(rep)
            continue
        comps = rep.split(comp_sep)
        id_val = comps[0]
        digits = "".join(ch for ch in id_val if ch.isdigit())
        is_nhs = (len(digits) == 10) or any("NHS" in c.upper() or c.upper() == "NH" for c in comps[1:])
        if is_nhs:
            comps[0] = generate_nhs_number(rng, spaced=" " in id_val)
        elif id_val:
            comps[0] = f"TEST{rng.randint(100000, 999999)}"
        scrubbed_reps.append(comp_sep.join(comps))
    return rep_sep.join(scrubbed_reps)


def _anonymise_hl7(content: str, rng: random.Random) -> str:
    field_sep = "|"
    comp_sep = "^"
    rep_sep = "~"
    for line in re.split(r"\r\n|\r|\n", content):
        if line.startswith("MSH") and len(line) >= 8:
            field_sep = line[3]
            comp_sep = line[4]
            rep_sep = line[5]
            break

    # Preserve original line separators exactly.
    tokens = re.split(r"(\r\n|\r|\n)", content)
    out: list[str] = []
    for token in tokens:
        if token in ("\r\n", "\r", "\n") or not token.strip():
            out.append(token)
            continue
        fields = token.split(field_sep)
        seg = fields[0].strip()

        if seg == "PID":
            if len(fields) > 2 and fields[2]:
                fields[2] = _scrub_hl7_id_list(fields[2], comp_sep, rep_sep, rng)
            if len(fields) > 3 and fields[3]:
                fields[3] = _scrub_hl7_id_list(fields[3], comp_sep, rep_sep, rng)
            for idx in (5, 6, 9):
                if len(fields) > idx and fields[idx]:
                    fields[idx] = rep_sep.join(
                        _scrub_hl7_name(r, comp_sep, rng) for r in fields[idx].split(rep_sep)
                    )
            if len(fields) > 7 and fields[7]:
                dob = rng.choice(_SYNTHETIC_DOBS)
                fields[7] = dob + fields[7][8:] if len(fields[7]) > 8 else dob
            if len(fields) > 11 and fields[11]:
                fields[11] = rep_sep.join(
                    _scrub_hl7_address(r, comp_sep, rng) for r in fields[11].split(rep_sep)
                )
            for idx in (13, 14):
                if len(fields) > idx and fields[idx]:
                    fields[idx] = rep_sep.join(
                        rng.choice(_SYNTHETIC_PHONES) if r.strip() else r for r in fields[idx].split(rep_sep)
                    )
            if len(fields) > 19 and fields[19]:
                fields[19] = generate_nhs_number(rng)
        elif seg == "NK1":
            if len(fields) > 2 and fields[2]:
                fields[2] = rep_sep.join(
                    _scrub_hl7_name(r, comp_sep, rng) for r in fields[2].split(rep_sep)
                )
            if len(fields) > 4 and fields[4]:
                fields[4] = rep_sep.join(
                    _scrub_hl7_address(r, comp_sep, rng) for r in fields[4].split(rep_sep)
                )
            if len(fields) > 5 and fields[5]:
                fields[5] = rep_sep.join(
                    rng.choice(_SYNTHETIC_PHONES) if r.strip() else r for r in fields[5].split(rep_sep)
                )
        elif seg == "MRG":
            if len(fields) > 1 and fields[1]:
                fields[1] = _scrub_hl7_id_list(fields[1], comp_sep, rep_sep, rng)
            if len(fields) > 7 and fields[7]:
                fields[7] = rep_sep.join(
                    _scrub_hl7_name(r, comp_sep, rng) for r in fields[7].split(rep_sep)
                )

        out.append(field_sep.join(fields))
    return "".join(out)


# ---------------------------------------------------------------------------
# XML anonymiser
# ---------------------------------------------------------------------------

def _parse_xml_elements(content: str) -> list[_XmlElement]:
    """Build an offset-preserving element tree without altering raw XML syntax or CDATA."""
    roots: list[_XmlElement] = []
    stack: list[_XmlElement] = []
    for match in _XML_TOKEN_RE.finditer(content):
        close_name, open_name, _attrs, slash = match.groups()
        if close_name is not None:
            for idx in range(len(stack) - 1, -1, -1):
                if stack[idx].full_name == close_name:
                    el = stack[idx]
                    el.close_start = match.start()
                    el.close_end = match.end()
                    del stack[idx:]
                    break
        elif open_name is not None:
            local = open_name.split(":")[-1]
            parent = stack[-1] if stack else None
            el = _XmlElement(
                full_name=open_name,
                local_name=local,
                local_lower=local.lower(),
                open_start=match.start(),
                open_end=match.end(),
                attrs_start=match.start(3),
                attrs_end=match.end(3),
                self_closing=bool(slash),
                close_start=match.end(),
                close_end=match.end(),
                parent=parent,
            )
            if parent is not None:
                parent.children.append(el)
            else:
                roots.append(el)
            if not el.self_closing:
                stack.append(el)
    return roots


def _get_xml_value_attr(content: str, elem: _XmlElement) -> str:
    attrs = content[elem.attrs_start:elem.attrs_end]
    match = _XML_VALUE_ATTR_RE.search(attrs)
    return match.group(3) if match is not None else ""


def _add_xml_value_attr_edit(
    content: str,
    elem: _XmlElement,
    replacement: str,
    edits: list[tuple[int, int, str]],
) -> None:
    attrs = content[elem.attrs_start:elem.attrs_end]
    match = _XML_VALUE_ATTR_RE.search(attrs)
    if match is None or not match.group(3).strip():
        return
    val_start = elem.attrs_start + match.start(3)
    val_end = elem.attrs_start + match.end(3)
    edits.append((val_start, val_end, replacement))


def _apply_non_overlapping_edits(content: str, edits: list[tuple[int, int, str]]) -> str:
    if not edits:
        return content
    # Outer spans win over inner spans; equal starts prefer the wider span.
    ordered = sorted(edits, key=lambda item: (item[0], -item[1]))
    kept: list[tuple[int, int, str]] = []
    last_end = -1
    for start, end, replacement in ordered:
        if start < last_end:
            continue
        kept.append((start, end, replacement))
        last_end = end
    result = content
    for start, end, replacement in reversed(kept):
        result = result[:start] + replacement + result[end:]
    return result


def _anonymise_xml(content: str, rng: random.Random) -> str:
    roots = _parse_xml_elements(content)
    edits: list[tuple[int, int, str]] = []

    def _walk(elem: _XmlElement, cur_resource: str = "") -> None:
        next_resource = elem.local_name if elem.local_name in KNOWN_FHIR_RESOURCES else cur_resource
        local_low = elem.local_lower
        child_names = {c.local_lower for c in elem.children}

        # 1. FHIR Narrative <text><div ...>...</div></text> — replace entire outer div body
        if local_low == "text":
            scrubbed_narrative = False
            for child in elem.children:
                if child.local_lower == "div" and not child.self_closing and child.close_start >= child.open_end:
                    edits.append((child.open_end, child.close_start, "Scrubbed narrative"))
                    scrubbed_narrative = True
            if scrubbed_narrative:
                return

        # 2. FHIR Reference (explicit <reference> or logical <identifier>) — scrub immediate <display>
        if (
            elem.local_name not in KNOWN_FHIR_RESOURCES
            and "display" in child_names
            and "code" not in child_names
            and ("reference" in child_names or "identifier" in child_names)
        ):
            for child in elem.children:
                if child.local_lower == "display":
                    _add_xml_value_attr_edit(
                        content,
                        child,
                        f"{rng.choice(_SYNTHETIC_SURNAMES)}, {rng.choice(_SYNTHETIC_GIVENS)}",
                        edits,
                    )

        # 3. FHIR Identifier (NHS number, PAS/CRN, or any Patient.identifier)
        if local_low == "identifier":
            sys_val = ""
            for child in elem.children:
                if child.local_lower == "system":
                    sys_val = _get_xml_value_attr(content, child).lower()
                    break
            is_patient_ident = elem.parent is not None and elem.parent.local_name == "Patient"
            for child in elem.children:
                if child.local_lower != "value":
                    continue
                old_val = _get_xml_value_attr(content, child)
                if not old_val.strip():
                    continue
                if "nhs-number" in sys_val:
                    _add_xml_value_attr_edit(
                        content, child, generate_nhs_number(rng, spaced=" " in old_val), edits
                    )
                elif (
                    "central-pas-identifier" in sys_val
                    or "/pas" in sys_val
                    or "/crn" in sys_val
                    or is_patient_ident
                ):
                    _add_xml_value_attr_edit(content, child, f"TEST{rng.randint(100000, 999999)}", edits)

        # 4. FHIR ContactPoint (<telecom>)
        if local_low == "telecom":
            sys_val = ""
            for child in elem.children:
                if child.local_lower == "system":
                    sys_val = _get_xml_value_attr(content, child).lower()
                    break
            if sys_val == "email":
                replacement = "test.patient@example.test"
            elif sys_val == "url":
                replacement = "https://example.test"
            else:
                replacement = rng.choice(_SYNTHETIC_PHONES)
            for child in elem.children:
                if child.local_lower == "value":
                    _add_xml_value_attr_edit(content, child, replacement, edits)

        # 5. FHIR HumanName (<name><text value="..."/>)
        if local_low == "name":
            for child in elem.children:
                if child.local_lower == "text":
                    _add_xml_value_attr_edit(
                        content,
                        child,
                        f"{rng.choice(_SYNTHETIC_SURNAMES)}, {rng.choice(_SYNTHETIC_GIVENS)}",
                        edits,
                    )

        # 6. FHIR Address (<address><line value="..."/><text value="..."/>)
        if local_low == "address":
            for child in elem.children:
                if child.local_lower == "line":
                    _add_xml_value_attr_edit(content, child, rng.choice(_SYNTHETIC_STREETS), edits)
                elif child.local_lower == "text":
                    _add_xml_value_attr_edit(
                        content,
                        child,
                        f"{rng.choice(_SYNTHETIC_STREETS)}, {rng.choice(_SYNTHETIC_CITIES)}",
                        edits,
                    )

        # 7. Standard PII tags (WPAS XML elements, CDATA leaves, and FHIR primitive value="...")
        if local_low in _XML_PII_TAGS:
            old_attr = _get_xml_value_attr(content, elem)
            if old_attr.strip():
                _add_xml_value_attr_edit(
                    content, elem, _synthetic_for_key(local_low, old_attr.strip(), rng), edits
                )
            elif not elem.children and not elem.self_closing and elem.close_start > elem.open_end:
                inner = content[elem.open_end:elem.close_start]
                cdata_match = _XML_CDATA_INNER_RE.match(inner)
                if cdata_match is not None:
                    cdata_text = cdata_match.group(2)
                    if cdata_text.strip():
                        scrubbed = _synthetic_for_key(local_low, cdata_text.strip(), rng)
                        edits.append(
                            (
                                elem.open_end + cdata_match.start(2),
                                elem.open_end + cdata_match.end(2),
                                scrubbed,
                            )
                        )
                elif inner.strip():
                    edits.append(
                        (elem.open_end, elem.close_start, _synthetic_for_key(local_low, inner.strip(), rng))
                    )

        for child in elem.children:
            _walk(child, next_resource)

    for root in roots:
        _walk(root)
    return _apply_non_overlapping_edits(content, edits)


# ---------------------------------------------------------------------------
# JSON anonymiser
# ---------------------------------------------------------------------------

_JSON_PII_KEYS = {
    "nhsnumber",
    "nhs_number",
    "family",
    "given",
    "surname",
    "forename",
    "patientname",
    "birthdate",
    "dateofbirth",
    "dob",
    "dod",
    "deathdate",
    "deceaseddatetime",
    "line",
    "street",
    "city",
    "district",
    "postalcode",
    "postcode",
    "phone",
    "telephone",
    "email",
}

def _is_fhir_reference_dict(node: dict[str, Any]) -> bool:
    """Detect a FHIR Reference object (explicit reference or logical identifier) without matching Coding."""
    if "code" in node or "coding" in node:
        return False
    return isinstance(node.get("reference"), str) or isinstance(node.get("identifier"), dict)


def _scrub_json_node(node: Any, rng: random.Random, parent_key: str = "", resource_type: str = "") -> Any:
    if isinstance(node, dict):
        result: dict[str, Any] = {}
        cur_resource = str(node.get("resourceType", "") or resource_type)
        is_ref = _is_fhir_reference_dict(node)
        # Handle FHIR Identifier (NHS number / PAS CRN), ContactPoint (telecom),
        # HumanName.text, Address.text, Reference.display, and Narrative text.div.
        system = str(node.get("system", "")).lower()
        for k, v in node.items():
            low = k.lower().replace("-", "")
            if k == "value" and isinstance(v, str) and v.strip():
                if "nhs-number" in system:
                    result[k] = generate_nhs_number(rng, spaced=" " in v)
                elif (
                    "central-pas-identifier" in system
                    or "/pas" in system
                    or "/crn" in system
                    or (cur_resource == "Patient" and parent_key == "identifier")
                ):
                    result[k] = f"TEST{rng.randint(100000, 999999)}"
                elif system in ("phone", "fax", "sms", "pager"):
                    result[k] = rng.choice(_SYNTHETIC_PHONES)
                elif system == "email":
                    result[k] = "test.patient@example.test"
                elif system == "url" and parent_key == "telecom":
                    result[k] = "https://example.test"
                elif parent_key == "telecom":
                    result[k] = rng.choice(_SYNTHETIC_PHONES)
                else:
                    result[k] = v
            elif k == "text" and isinstance(v, str) and v.strip() and parent_key == "name":
                result[k] = f"{rng.choice(_SYNTHETIC_SURNAMES)}, {rng.choice(_SYNTHETIC_GIVENS)}"
            elif k == "text" and isinstance(v, str) and v.strip() and parent_key == "address":
                result[k] = f"{rng.choice(_SYNTHETIC_STREETS)}, {rng.choice(_SYNTHETIC_CITIES)}"
            elif k == "display" and isinstance(v, str) and v.strip() and is_ref:
                result[k] = f"{rng.choice(_SYNTHETIC_SURNAMES)}, {rng.choice(_SYNTHETIC_GIVENS)}"
            elif k == "div" and isinstance(v, str) and parent_key == "text":
                result[k] = '<div xmlns="http://www.w3.org/1999/xhtml">Scrubbed narrative</div>'
            elif low in _JSON_PII_KEYS:
                result[k] = _scrub_json_value(low, v, rng)
            else:
                result[k] = _scrub_json_node(v, rng, parent_key=low, resource_type=cur_resource)
        return result
    if isinstance(node, list):
        return [_scrub_json_node(item, rng, parent_key=parent_key, resource_type=resource_type) for item in node]
    return node


def _scrub_json_value(key: str, value: Any, rng: random.Random) -> Any:
    if isinstance(value, str):
        return _synthetic_for_key(key, value, rng)
    if isinstance(value, list):
        return [_synthetic_for_key(key, item, rng) if isinstance(item, str) else item for item in value]
    return value


def _anonymise_json(content: str, rng: random.Random) -> str:
    try:
        parsed = json.loads(content)
    except json.JSONDecodeError:
        return content
    scrubbed = _scrub_json_node(parsed, rng)
    return json.dumps(scrubbed, indent=2)
