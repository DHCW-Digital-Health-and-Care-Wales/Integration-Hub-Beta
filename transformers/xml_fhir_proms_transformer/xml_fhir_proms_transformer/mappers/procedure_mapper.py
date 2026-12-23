"""Procedure mapper - Bundle.entry[2] of a Surgery (WPAS eventCode SURGERY) bundle.

Implements the Procedure sheet of WPAS PROMS Mapping - Amy_Questions 2 against
the WPAS Procedure profile of the Promptly WPAS IG.
"""

from __future__ import annotations

from typing import Optional

from fhir.resources.R4B.codeableconcept import CodeableConcept
from fhir.resources.R4B.coding import Coding
from fhir.resources.R4B.identifier import Identifier
from fhir.resources.R4B.procedure import Procedure, ProcedurePerformer
from fhir.resources.R4B.reference import Reference

from ..fhir_constants import (
    PROCEDURE_STATUS_DEFAULT,
    WPAS_IG_PATHWAY_SYSTEM,
    WPAS_IG_PROCEDURE_IDENTIFIER_SYSTEM,
    WPAS_IG_PROCEDURE_PROFILE,
)
from ..proms_parser import PromsMessage
from .mapping_utils import profile_meta, urn_uuid
from .service_request_mapper import referral_based_on


def map_procedure(
    message: PromsMessage,
    procedure_uuid: str,
    patient_uuid: str,
    performer_uuid: Optional[str] = None,
) -> Procedure:
    """Build the Procedure resource for a Surgery bundle.

    - identifier: activityNotekey under the IG procedure system. The spreadsheet
      names no WPAS field, so this follows the Encounter sheet (DHCW decision).
      Required by the IG, so a missing/blank value raises ValueError.
    - status: always "completed" - the event is only sent once the surgery has
      taken place.
    - code: eventPathway under the PROMS pathway code system, as on the Referral
      ServiceRequest.
    - basedOn: the referral, by its pathway identifier.
    - performer.actor: the consultant Practitioner, when there is one.
    - performedDateTime is not sent: WPAS has yet to add the surgery date to the
      payload (it is optional in the IG).
    """
    procedure = Procedure(
        id=procedure_uuid,
        meta=profile_meta(WPAS_IG_PROCEDURE_PROFILE),
        status=PROCEDURE_STATUS_DEFAULT,
        subject=Reference(reference=urn_uuid(patient_uuid), type="Patient"),
    )

    # The IG requires the identifier (1..1) and Promptly rejects a bundle without one,
    # so fail the transform rather than forward a non-conformant bundle.
    activity_note_key = message.get("activityNotekey", "activity_note_key").strip()
    if not activity_note_key:
        raise ValueError("SURGERY message has no activityNotekey - required for Procedure.identifier")
    procedure.identifier = [Identifier(system=WPAS_IG_PROCEDURE_IDENTIFIER_SYSTEM, value=activity_note_key)]
    procedure.basedOn = referral_based_on(message)

    event_pathway = message.get("eventPathway", "event_pathway")
    if event_pathway:
        procedure.code = CodeableConcept(coding=[Coding(system=WPAS_IG_PATHWAY_SYSTEM, code=event_pathway)])

    if performer_uuid:
        procedure.performer = [
            ProcedurePerformer(actor=Reference(reference=urn_uuid(performer_uuid), type="Practitioner"))
        ]

    return procedure
