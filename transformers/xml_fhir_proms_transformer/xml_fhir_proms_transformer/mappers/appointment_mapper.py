"""Appointment mapper — used for PREOP-AS, PREOP-AR and CANCELLED bundle types.

IG bundle types (MessageType.wpas_ig) follow the Appointment sheet of WPAS PROMS
Mapping - Amy_Questions 2 against the WPAS Appointment profile of the Promptly
WPAS IG; the rest keep the earlier UK Core shape until they are migrated.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Optional

from fhir.resources.R4B.appointment import Appointment, AppointmentParticipant
from fhir.resources.R4B.codeableconcept import CodeableConcept
from fhir.resources.R4B.coding import Coding
from fhir.resources.R4B.identifier import Identifier
from fhir.resources.R4B.reference import Reference

from ..fhir_constants import (
    APPOINTMENT_IDENTIFIER_SYSTEM,
    APPOINTMENT_PROFILE,
    APPOINTMENT_TYPE_ROUTINE_CODE,
    APPOINTMENT_TYPE_ROUTINE_DISPLAY,
    APPOINTMENT_TYPE_SYSTEM,
    WPAS_IG_APPOINTMENT_PROFILE,
)
from ..message_types import MessageType
from ..proms_parser import PromsMessage
from .mapping_utils import profile_meta, to_fhir_datetime
from .service_request_mapper import referral_based_on

# WPAS sends no participant status; the spreadsheet hardcodes "accepted" for IG bundles.
_IG_PARTICIPANT_STATUS = "accepted"

# WPAS sends no end time or duration; 30 minutes matches every IG Appointment example.
APPOINTMENT_DEFAULT_DURATION_MINUTES = 30


def _patient_participant_status(message: PromsMessage) -> str:
    """Derive Appointment.participant.status for the Patient participant.

    Confirmed business rule from the WelshPAS PROMs mapping spreadsheet:
      CONFIRM_APPT = 'Y' -> accepted
      CONFIRM_APPT = 'N' -> declined
      CONFIRM_APPT is null/absent -> tentative
    """
    confirm_appt = message.get("CONFIRM_APPT", "confirmAppt", "confirm_appt")
    normalised = confirm_appt.strip().upper()
    if normalised == "Y":
        return "accepted"
    if normalised == "N":
        return "declined"
    return "tentative"


def map_appointment(
    message: PromsMessage,
    appointment_uuid: str,
    patient_uuid: str,
    message_type: MessageType,
    practitioner_uuid: Optional[str] = None,
) -> Appointment:
    """Build the Appointment resource for PREOP-AS, PREOP-AR or CANCELLED bundles.

    For IG bundle types:
    - identifier: activityNotekey under the IG appointment system. Required by the
      IG (1..1), so a missing/blank value raises ValueError.
    - participant.status: "accepted" for Patient and Practitioner.
    - appointmentType: ROUTINE.
    - start: required; a missing or unparseable appointmentDate/Time raises ValueError.
    - end: start + APPOINTMENT_DEFAULT_DURATION_MINUTES (all bundle types).
    - basedOn: the referral, by its pathway identifier.
    """
    uses_ig = message_type.wpas_ig
    participants = [
        AppointmentParticipant(
            actor=Reference(reference=f"urn:uuid:{patient_uuid}", type="Patient"),
            status=_IG_PARTICIPANT_STATUS if uses_ig else _patient_participant_status(message),
        )
    ]
    if practitioner_uuid:
        # SPEC GAP: no CONFIRM_APPT-equivalent rule is defined for the
        # practitioner participant. "accepted" is used as the default since
        # the practitioner is the appointment owner, not the invitee.
        participants.append(
            AppointmentParticipant(
                actor=Reference(reference=f"urn:uuid:{practitioner_uuid}", type="Practitioner"),
                status="accepted",
            )
        )

    appointment = Appointment(
        id=appointment_uuid,
        meta=profile_meta(WPAS_IG_APPOINTMENT_PROFILE if uses_ig else APPOINTMENT_PROFILE),
        status=message_type.appointment_status or "booked",
        participant=participants,
    )

    # identifier — from activityNotekey (confirmed in the v2 WelshPAS mapping spreadsheet)
    activity_note_key = message.get("activityNotekey", "activity_note_key").strip()
    if activity_note_key:
        appointment.identifier = [
            Identifier(system=APPOINTMENT_IDENTIFIER_SYSTEM, value=activity_note_key)
        ]
    elif uses_ig:
        # Promptly rejects a bundle without it, so fail rather than forward a non-conformant bundle.
        raise ValueError(
            f"{message_type.code} message has no activityNotekey - required for Appointment.identifier"
        )

    if uses_ig:
        appointment.basedOn = referral_based_on(message)
        appointment.appointmentType = CodeableConcept(
            coding=[
                Coding(
                    system=APPOINTMENT_TYPE_SYSTEM,
                    code=APPOINTMENT_TYPE_ROUTINE_CODE,
                    display=APPOINTMENT_TYPE_ROUTINE_DISPLAY,
                )
            ]
        )

    # serviceType — from main_specialty_name
    service_type = message.get("main_specialty_name", "mainSpecialtyName", "specialty_name")
    if service_type:
        appointment.serviceType = [
            CodeableConcept(
                coding=[Coding(display=service_type)]
            )
        ]

    # start/end — WPAS sends one date/time (appointmentDate + appointmentTime) with no
    # duration. The IG needs start (1..1), and FHIR app-2 then needs end too, so end is
    # start + a fixed duration matching the IG examples (DHCW decision, 23 Dec 2026).
    has_date = bool(message.get("appointmentDate", "appointment_date").strip())
    has_time = bool(message.get("appointmentTime", "appointment_time").strip())
    start = _appointment_start(message) if not uses_ig or (has_date and has_time) else None
    if start:
        appointment.start = start
        appointment.end = start + timedelta(minutes=APPOINTMENT_DEFAULT_DURATION_MINUTES)
    elif uses_ig:
        raise ValueError(
            f"{message_type.code} message has no valid appointmentDate/appointmentTime - "
            "required for Appointment.start"
        )

    return appointment


def _appointment_start(message: PromsMessage) -> Optional[datetime]:
    """Combine appointmentDate and appointmentTime; None if both are blank or unparseable."""
    date_raw = message.get("appointmentDate", "appointment_date").strip()
    time_raw = message.get("appointmentTime", "appointment_time").strip()
    combined = f"{date_raw} {time_raw}".strip()
    return to_fhir_datetime(combined) if combined else None
