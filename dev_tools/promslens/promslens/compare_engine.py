"""Compare Mode engine: align a real WPAS XML payload with a FHIR R4B Bundle."""
from __future__ import annotations

from promslens.formats import normalise_xml_key, pretty_print_xml_with_spans
from promslens.models import FieldLink, LineSpan, ReverseResult
from promslens.reverse_mapper import reverse_map_fhir_bundle

# Canonical aliases used by proms_parser.py so dialect differences still match cleanly
_TAG_ALIASES: dict[str, tuple[str, ...]] = {
    "system_id": ("system_id", "systemid", "hbcode", "hb_code"),
    "hbCode": ("hbcode", "hb_code"),
    "eventCode": ("eventcode", "event_code", "messagetype", "message_type", "msgtype"),
    "nhsNumber": ("nhsnumber", "nhs_number"),
    "NHS_CERTIFICATION": ("nhscertification", "nhs_certification"),
    "crn": ("crn", "unitnumber", "unit_number"),
    "patientFirstname": ("patientfirstname", "forename"),
    "patientMiddlename": ("patientmiddlename",),
    "patientSurname": ("patientsurname", "surname"),
    "gender": ("gender", "sex"),
    "dob": ("dob", "birthdate", "dateofbirth"),
    "DOD": ("dod", "deathdate"),
    "buildingName": ("buildingname", "address1", "address_1"),
    "streetRoadName": ("streetroadname",),
    "postTown": ("posttown", "address2", "address_2"),
    "postalCounty": ("postalcounty", "postal_county"),
    "postCode": ("postcode", "postalcode"),
    "home_phone": ("homephone", "home_phone", "telephoneday", "telephone_day"),
    "work_phone": ("workphone", "work_phone"),
    "mobile_phone": ("mobilephone", "mobile_phone"),
    "email": ("email",),
    "pathway": ("pathway", "uniquecode", "unique_code", "uniqueid"),
    "eventPathway": ("eventpathway", "event_pathway"),
    "eventDate": ("eventdate", "event_date"),
    "activityNotekey": ("activitynotekey", "activity_note_key"),
    "appointmentDate": ("appointmentdate", "appointment_date"),
    "appointmentTime": ("appointmenttime", "appointment_time"),
    "CONFIRM_APPT": ("confirmappt", "confirm_appt"),
    "consultant_code": ("consultantcode", "consultant_code"),
    "clinicianName": ("clinicianname", "clinician_name", "consname", "cons_name", "consultantname", "consultant_name"),
    "consultant_specialty": ("consultantspecialty", "consultant_specialty"),
    "main_specialty_name": ("mainspecialtyname", "main_specialty_name", "specialtyname", "specialty_name"),
    "referrer_code": ("referrercode", "referrer_code"),
    "referrer_name": ("referrername", "referrer_name"),
    "referrer_prac": ("referrerprac", "referrer_prac"),
    "referrer_location": ("referrerlocation", "referrer_location"),
    "referrer_postcode": ("referrerpostcode", "referrer_postcode"),
}

_GENDER_EQUIV: dict[str, str] = {
    "M": "M",
    "1": "M",
    "MALE": "M",
    "F": "F",
    "2": "F",
    "FEMALE": "F",
    "O": "O",
    "I": "O",
    "9": "O",
    "OTHER": "O",
    "U": "U",
    "0": "U",
    "X": "U",
    "UNKNOWN": "U",
}


_NAME_PART_TAGS = ("patientFirstname", "patientMiddlename")


def _lookup_leaf(
    leaves: dict[str, tuple[str, str, LineSpan]], xml_tag: str
) -> tuple[str, tuple[str, str, LineSpan]] | None:
    """Return (matched_key, leaf) for the first alias of `xml_tag` present in the pasted XML."""
    for key in _TAG_ALIASES.get(xml_tag, (normalise_xml_key(xml_tag),)):
        if key in leaves:
            return key, leaves[key]
    return None


def _real_joined_given(leaves: dict[str, tuple[str, str, LineSpan]]) -> str:
    """Join the real XML first + middle names exactly as patient_mapper._build_name does.

    The transformer emits a single space-joined Patient.name[0].given value, so the boundary
    between first and middle name can't be recovered from FHIR alone (e.g. first name
    'SCHEMA TEST' + middle 'MIDDLE'). Comparing the joined value avoids false mismatches.
    """
    parts: list[str] = []
    for tag in _NAME_PART_TAGS:
        hit = _lookup_leaf(leaves, tag)
        if hit and hit[1][1].strip():
            parts.append(hit[1][1].strip())
    return " ".join(parts)


def _values_equivalent(xml_tag: str, real_val: str, derived_val: str) -> bool:
    """Compare real XML value against FHIR-derived value with format tolerance."""
    a = real_val.strip()
    b = derived_val.strip()
    if a == b:
        return True
    if xml_tag == "eventCode" and a.upper() == b.upper():
        return True
    if xml_tag == "gender":
        return _GENDER_EQUIV.get(a.upper(), a.upper()) == _GENDER_EQUIV.get(b.upper(), b.upper())
    if xml_tag == "consultant_specialty":
        # Transformer uses first 3 characters of consultant_specialty
        return a[:3] == b[:3]
    if xml_tag == "hbCode":
        # Real XML may carry a SIT placeholder like X98 while Organization uses ODS from system_id
        return True
    if xml_tag == "appointmentTime":
        return a[:5] == b[:5]
    return False


def compare_xml_and_fhir(raw_fhir_json: str, raw_xml: str) -> ReverseResult:
    """Compare a real pasted WPAS XML payload against a FHIR R4B Bundle.

    Aligns every FHIR field link to the actual XML line span, flags value mismatches,
    and records any unmapped/dropped XML leaf tags.
    """
    base = reverse_map_fhir_bundle(raw_fhir_json)
    pretty_xml, leaves = pretty_print_xml_with_spans(raw_xml)
    real_given = _real_joined_given(leaves)

    matched_keys: set[str] = set()
    updated_links: list[FieldLink] = []

    for link in base.links:
        if not link.xml_tag:
            updated_links.append(link)
            continue

        is_name_part = link.xml_tag in _NAME_PART_TAGS
        name_join_matches = is_name_part and bool(real_given) and real_given == link.fhir_value.strip()

        candidate_keys = _TAG_ALIASES.get(link.xml_tag, (normalise_xml_key(link.xml_tag),))
        found = None
        found_key = ""
        for key in candidate_keys:
            if key in leaves:
                found = leaves[key]
                found_key = key
                break

        if found is None and name_join_matches:
            # e.g. no <patientMiddlename> tag, but <patientFirstname> alone already equals given.
            updated_links.append(
                FieldLink(
                    link_id=link.link_id,
                    fhir_path=link.fhir_path,
                    fhir_label=link.fhir_label,
                    xml_tag=link.xml_tag,
                    xml_value="(not in pasted XML)",
                    fhir_value=link.fhir_value,
                    confidence="exact",
                    mapper_source=link.mapper_source,
                    note=(
                        f"Matched: given '{real_given}' equals the joined XML first/middle names; "
                        f"<{link.xml_tag}> is not present."
                    ),
                    fhir_span=link.fhir_span,
                    xml_span=None,
                )
            )
            continue

        if found is None:
            # Tag not present in real XML (e.g. derived via lookup or missing)
            updated_links.append(
                FieldLink(
                    link_id=link.link_id,
                    fhir_path=link.fhir_path,
                    fhir_label=link.fhir_label,
                    xml_tag=link.xml_tag,
                    xml_value="(not in pasted XML)",
                    fhir_value=link.fhir_value,
                    confidence="inferred" if link.confidence != "synthetic" else "synthetic",
                    mapper_source=link.mapper_source,
                    note=f"Expected <{link.xml_tag}>='{link.xml_value}' not found in pasted XML. {link.note}",
                    fhir_span=link.fhir_span,
                    xml_span=None,
                )
            )
            continue

        orig_tag, real_val, real_span = found
        matched_keys.add(found_key)

        if name_join_matches:
            updated_links.append(
                FieldLink(
                    link_id=link.link_id,
                    fhir_path=link.fhir_path,
                    fhir_label=link.fhir_label,
                    xml_tag=orig_tag,
                    xml_value=real_val,
                    fhir_value=link.fhir_value,
                    confidence="exact",
                    mapper_source=link.mapper_source,
                    note=(
                        f"Matched <{orig_tag}>='{real_val}'. Transformer space-joins first + middle "
                        f"names into given '{real_given}'."
                    ),
                    fhir_span=link.fhir_span,
                    xml_span=real_span,
                )
            )
        elif _values_equivalent(link.xml_tag, real_val, link.xml_value):
            updated_links.append(
                FieldLink(
                    link_id=link.link_id,
                    fhir_path=link.fhir_path,
                    fhir_label=link.fhir_label,
                    xml_tag=orig_tag,
                    xml_value=real_val,
                    fhir_value=link.fhir_value,
                    confidence=link.confidence,
                    mapper_source=link.mapper_source,
                    note=f"Matched <{orig_tag}>='{real_val}'. {link.note}",
                    fhir_span=link.fhir_span,
                    xml_span=real_span,
                )
            )
        else:
            updated_links.append(
                FieldLink(
                    link_id=link.link_id,
                    fhir_path=link.fhir_path,
                    fhir_label=link.fhir_label,
                    xml_tag=orig_tag,
                    xml_value=real_val,
                    fhir_value=link.fhir_value,
                    confidence="mismatch",
                    mapper_source=link.mapper_source,
                    note=f"MISMATCH: Real XML <{orig_tag}>='{real_val}' vs FHIR-derived '{link.xml_value}'.",
                    fhir_span=link.fhir_span,
                    xml_span=real_span,
                )
            )

    # Record any non-empty XML leaf tags that were not mapped into the FHIR bundle
    unmapped_counter = 0
    for key, (orig_tag, real_val, real_span) in leaves.items():
        if key in matched_keys or not real_val:
            continue
        unmapped_counter += 1
        updated_links.append(
            FieldLink(
                link_id=f"unmapped-{unmapped_counter}",
                fhir_path="",
                fhir_label="(not mapped to FHIR)",
                xml_tag=orig_tag,
                xml_value=real_val,
                fhir_value="",
                confidence="unmapped",
                mapper_source="proms_transformer.py",
                note=f"<{orig_tag}>='{real_val}' is present in XML but not emitted in this FHIR bundle.",
                fhir_span=None,
                xml_span=real_span,
            )
        )

    return ReverseResult(
        pretty_json=base.pretty_json,
        xml_text=pretty_xml,
        summary=base.summary,
        resources=base.resources,
        links=updated_links,
        uuid_map=base.uuid_map,
        warnings=base.warnings,
        mode="compare",
    )
