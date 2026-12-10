"""Encounter mapper — used for INPATIENT, TOCOMEIN (pre-admission), PREOP-VIS (outpatient) and
SURGERY-DN (discharge) bundle types.

IG bundle types (MessageType.wpas_ig) follow the Encounter sheet of WPAS PROMS
Mapping - Amy_Questions 2 against the WPAS Encounter profile of the Promptly
WPAS IG; the rest keep the earlier UK Core shape until they are migrated.
"""

from __future__ import annotations

from typing import Any

from fhir.resources.R4B.coding import Coding
from fhir.resources.R4B.encounter import Encounter
from fhir.resources.R4B.identifier import Identifier
from fhir.resources.R4B.reference import Reference

from ..fhir_constants import (
    ENCOUNTER_CLASS_AMBULATORY_CODE,
    ENCOUNTER_CLASS_AMBULATORY_DISPLAY,
    ENCOUNTER_CLASS_DISCHARGE_CODE,
    ENCOUNTER_CLASS_DISCHARGE_DISPLAY,
    ENCOUNTER_CLASS_SYSTEM,
    ENCOUNTER_IDENTIFIER_SYSTEM,
    ENCOUNTER_PROFILE,
    WPAS_IG_ENCOUNTER_PROFILE,
)
from ..message_types import MessageType
from ..proms_parser import PromsMessage
from .mapping_utils import profile_meta

# Map MessageType.name → (class code, class display, encounter status)
# Confirmed by the WPAS PROMS Mapping - FHIR Review (By Profile v1-0 - Final)
# spreadsheet, Encounter sheet: inpatient/preadmission/outpatient/discharge
# each have their own class code/display and status.
_ENCOUNTER_CLASS: dict[str, tuple[str, str, str]] = {
    "INPATIENT_ADMISSION": ("IMP", "inpatient encounter", "in-progress"),
    "PREADMISSION": ("PRENC", "pre-admission", "planned"),
    "OUTPATIENT_VISIT": (ENCOUNTER_CLASS_AMBULATORY_CODE, ENCOUNTER_CLASS_AMBULATORY_DISPLAY, "finished"),
    # TEMP: placeholder pending WPAS/spec owner confirmation (red/bold addition
    # in WPAS PROMS Mapping - Final.xlsx, Encounter sheet). Class code reuses
    # IMP (see fhir_constants.ENCOUNTER_CLASS_DISCHARGE_CODE) since v3 ActCode
    # has no dedicated "discharge" class — only status differs ("finished").
    "DISCHARGE": (ENCOUNTER_CLASS_DISCHARGE_CODE, ENCOUNTER_CLASS_DISCHARGE_DISPLAY, "finished"),
}
_DEFAULT_CLASS = ("AMB", "ambulatory", "in-progress")


def map_encounter(
    message: PromsMessage,
    encounter_uuid: str,
    patient_uuid: str,
    message_type: MessageType,
) -> Encounter:
    """Build the Encounter resource for INPATIENT, TOCOMEIN, outpatient-visit or discharge bundles.

    - identifier: activityNotekey under the IG encounter system. Required by the IG
      (1..1), so for IG bundle types a missing/blank value raises ValueError.
    - status/class: fixed per bundle type (see _ENCOUNTER_CLASS).
    - subject: the Patient entry.
    - period is not sent: the spreadsheet does not map it (0..1 in the IG).
    """
    type_name = message_type.name
    class_code, class_display, status = _ENCOUNTER_CLASS.get(type_name, _DEFAULT_CLASS)
    uses_ig = message_type.wpas_ig

    # `class` is a reserved Python keyword so we pass it by alias via **{}.
    # class_fhir is required at construction time — pydantic validates on __init__.
    class_coding = Coding(system=ENCOUNTER_CLASS_SYSTEM, code=class_code, display=class_display)
    encounter_kwargs: dict[str, Any] = {
        "id": encounter_uuid,
        "meta": profile_meta(WPAS_IG_ENCOUNTER_PROFILE if uses_ig else ENCOUNTER_PROFILE),
        "status": status,
        "class": class_coding,
        "subject": Reference(reference=f"urn:uuid:{patient_uuid}", type="Patient"),
    }
    encounter = Encounter(**encounter_kwargs)

    activity_note_key = message.get("activityNotekey", "activity_note_key").strip()
    if activity_note_key:
        encounter.identifier = [
            Identifier(system=ENCOUNTER_IDENTIFIER_SYSTEM, value=activity_note_key)
        ]
    elif uses_ig:
        # Promptly rejects a bundle without it, so fail rather than forward a non-conformant bundle.
        raise ValueError(f"{message_type.code} message has no activityNotekey - required for Encounter.identifier")

    return encounter
