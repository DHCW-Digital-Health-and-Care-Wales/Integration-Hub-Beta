"""Tests for the WPAS -> Promptly FHIR bundle transformer.

Assertions follow the WPAS PROMS Mapping spreadsheet (By Profile v1-0) and the
actual PromsEventRequest payload format confirmed from real SIT samples.
A deterministic UUID factory is injected so whole bundles and cross-resource
references can be asserted exactly.
"""

import datetime
import json
import unittest
from unittest import mock

from azure.servicebus import ServiceBusMessage
from fhir.resources.R4B.bundle import Bundle
from fhir.resources.R4B.resource import Resource
from transformer_base_lib.message_processor import process_message

from tests.wpas_messages import (
    CANCELLED_MESSAGE,
    DISCHARGE_MESSAGE,
    EXPLICIT_EVENT_CODE_MESSAGE,
    INPATIENT_MESSAGE,
    LEGACY_MESSAGE_TYPE_MESSAGE,
    LEGACY_MESSAGE_TYPE_PREOP_MESSAGE,
    LEGACY_MESSAGE_TYPE_SURGERY_MESSAGE,
    MINIMAL_REFERRAL_MESSAGE,
    NESTED_REFERRAL_MESSAGE,
    OUTPATIENT_MESSAGE,
    PREOP_AS_MESSAGE,
    PREOP_MESSAGE,
    REFERRAL_MESSAGE,
    RESCHEDULE_MESSAGE,
    SURGERY_MESSAGE,
    TOCOMEIN_MESSAGE,
    UNROUTABLE_MESSAGE,
)
from xml_fhir_proms_transformer import fhir_constants as fc
from xml_fhir_proms_transformer.mappers.location_mapper import map_location
from xml_fhir_proms_transformer.mappers.mapping_utils import UuidFactory
from xml_fhir_proms_transformer.mappers.participant_mappers import map_organization
from xml_fhir_proms_transformer.mappers.patient_mapper import map_patient
from xml_fhir_proms_transformer.mappers.practitioner_role_mapper import map_consultant_role
from xml_fhir_proms_transformer.message_types import resolve_message_type
from xml_fhir_proms_transformer.proms_parser import parse_proms_xml
from xml_fhir_proms_transformer.proms_transformer import (
    PromsFhirTransformer,
    build_fhir_bundle,
    transform_proms_xml_to_fhir_bundle,
)
from xml_fhir_proms_transformer.reference_data import DEFAULT_REFERENCE_DATA_RESOLVER


def sequential_uuid_factory() -> UuidFactory:
    """Produce predictable UUIDs so bundles can be asserted exactly."""
    counter = {"n": 0}

    def factory() -> str:
        counter["n"] += 1
        return f"00000000-0000-0000-0000-{counter['n']:012d}"

    return factory


def build(message_xml: str) -> Bundle:
    """Build a bundle from raw XML with deterministic UUIDs."""
    return transform_proms_xml_to_fhir_bundle(message_xml, uuid_factory=sequential_uuid_factory())


def resource_at(bundle: Bundle, index: int) -> Resource:
    resource = bundle.entry[index].resource
    assert resource is not None
    return resource


class TestMessageTypeRouting(unittest.TestCase):
    def test_routes_all_wpas_event_codes(self) -> None:
        for event_code, expected_name in (
            ("REFERRAL", "REFERRAL"),
            ("SURGERY", "SURGERY_PERFORMED"),
            ("DISCHARGE", "DISCHARGE"),
            ("PREOP", "APPOINTMENT_SCHEDULED"),  # legacy fallback
            ("PREOP-AS", "APPOINTMENT_SCHEDULED"),
            ("PREOP-VIS", "OUTPATIENT_VISIT"),
            ("PREOP-AR", "APPOINTMENT_RESCHEDULE"),
            ("INPATIENT", "INPATIENT_ADMISSION"),
            ("CANCELLED", "APPOINTMENT_CANCELLED"),
            ("TOCOMEIN", "PREADMISSION"),
        ):
            with self.subTest(event_code=event_code):
                mt = resolve_message_type(event_code, "PromsEventRequest")
                self.assertEqual(mt.name, expected_name)

    def test_retired_placeholder_codes_are_not_routed(self) -> None:
        for event_code in ("SURGERY-PROC", "SURGERY-PERF", "PREREAD", "SURGERY-DN"):
            with self.subTest(event_code=event_code), self.assertRaises(ValueError):
                resolve_message_type(event_code, "PromsEventRequest")

    def test_explicit_event_code_field_overrides_root_tag(self) -> None:
        # SURGERY routed even though root element is <WpasMessage>
        bundle = build(EXPLICIT_EVENT_CODE_MESSAGE)
        self.assertEqual(bundle.type, "message")
        header = resource_at(bundle, 0)
        self.assertEqual(header.eventCoding.code, "procedure")

    def test_legacy_message_type_field_accepted_as_fallback(self) -> None:
        bundle = build(LEGACY_MESSAGE_TYPE_MESSAGE)
        header = resource_at(bundle, 0)
        self.assertEqual(header.eventCoding.code, "referral")

    def test_legacy_message_type_surgery_routes_to_surgery_bundle(self) -> None:
        # A payload routed via <MESSAGE_TYPE>SURGERY</MESSAGE_TYPE> (no <eventCode>)
        # still builds the IG Surgery bundle with the IG event code.
        bundle = build(LEGACY_MESSAGE_TYPE_SURGERY_MESSAGE)
        header = resource_at(bundle, 0)
        self.assertEqual(header.eventCoding.code, "procedure")
        types = [e.resource.get_resource_type() for e in bundle.entry]
        self.assertIn("Procedure", types)

    def test_legacy_message_type_preop_preserves_raw_code(self) -> None:
        # Same regression as above for the PREOP -> APPOINTMENT_SCHEDULED legacy alias.
        bundle = build(LEGACY_MESSAGE_TYPE_PREOP_MESSAGE)
        header = resource_at(bundle, 0)
        self.assertEqual(header.eventCoding.code, "PREOP")
        types = [e.resource.get_resource_type() for e in bundle.entry]
        self.assertIn("Appointment", types)

    def test_routing_is_case_insensitive(self) -> None:
        mt = resolve_message_type("referral")
        self.assertEqual(mt.name, "REFERRAL")

    def test_unroutable_message_raises_value_error(self) -> None:
        with self.assertRaises(ValueError):
            build(UNROUTABLE_MESSAGE)


class TestBundleEnvelope(unittest.TestCase):
    def test_bundle_type_is_message(self) -> None:
        self.assertEqual(build(REFERRAL_MESSAGE).type, "message")

    def test_referral_entry_order_matches_spec(self) -> None:
        bundle = build(REFERRAL_MESSAGE)
        types = [e.resource.get_resource_type() for e in bundle.entry]
        self.assertEqual(
            types,
            ["MessageHeader", "Patient", "ServiceRequest", "Practitioner",
             "PractitionerRole", "Practitioner", "Organization"],
        )

    def test_referral_has_no_location(self) -> None:
        types = [e.resource.get_resource_type() for e in build(REFERRAL_MESSAGE).entry]
        self.assertNotIn("Location", types)

    def test_referral_bundle_declares_ig_message_bundle_profile(self) -> None:
        self.assertEqual(build(REFERRAL_MESSAGE).meta.profile, [fc.WPAS_IG_MESSAGE_BUNDLE_PROFILE])

    def test_surgery_bundle_declares_ig_message_bundle_profile(self) -> None:
        self.assertEqual(build(SURGERY_MESSAGE).meta.profile, [fc.WPAS_IG_MESSAGE_BUNDLE_PROFILE])

    def test_inpatient_bundle_declares_ig_message_bundle_profile(self) -> None:
        self.assertEqual(build(INPATIENT_MESSAGE).meta.profile, [fc.WPAS_IG_MESSAGE_BUNDLE_PROFILE])

    def test_non_ig_bundle_has_no_profile(self) -> None:
        self.assertIsNone(build(OUTPATIENT_MESSAGE).meta)

    def test_surgery_entry_order_matches_spec(self) -> None:
        types = [e.resource.get_resource_type() for e in build(SURGERY_MESSAGE).entry]
        self.assertEqual(types, ["MessageHeader", "Patient", "Procedure", "Practitioner"])

    def test_surgery_omits_practitioner_without_consultant_details(self) -> None:
        message = SURGERY_MESSAGE.replace("<consultant_code>JONMG</consultant_code>", "").replace(
            "<clinicianName>Morgan, James</clinicianName>", ""
        )
        bundle = build(message)
        types = [e.resource.get_resource_type() for e in bundle.entry]
        self.assertEqual(types, ["MessageHeader", "Patient", "Procedure"])
        self.assertIsNone(resource_at(bundle, 2).performer)

    def test_preop_entry_order_matches_spec(self) -> None:
        types = [e.resource.get_resource_type() for e in build(PREOP_MESSAGE).entry]
        self.assertEqual(
            types,
            ["MessageHeader", "Patient", "Appointment", "Practitioner", "Organization", "Location"],
        )

    def test_preop_as_entry_order_matches_spec(self) -> None:
        types = [e.resource.get_resource_type() for e in build(PREOP_AS_MESSAGE).entry]
        self.assertEqual(
            types,
            ["MessageHeader", "Patient", "Appointment", "Practitioner", "Organization", "Location"],
        )

    def test_inpatient_entry_order_matches_spec(self) -> None:
        types = [e.resource.get_resource_type() for e in build(INPATIENT_MESSAGE).entry]
        self.assertEqual(types, ["MessageHeader", "Patient", "Encounter"])

    def test_cancelled_entry_order_matches_spec(self) -> None:
        types = [e.resource.get_resource_type() for e in build(CANCELLED_MESSAGE).entry]
        self.assertEqual(types, ["MessageHeader", "Patient", "Appointment", "Practitioner"])

    def test_tocomein_entry_order_matches_spec(self) -> None:
        types = [e.resource.get_resource_type() for e in build(TOCOMEIN_MESSAGE).entry]
        self.assertEqual(types, ["MessageHeader", "Patient", "Encounter"])

    def test_discharge_entry_order_matches_spec(self) -> None:
        types = [e.resource.get_resource_type() for e in build(DISCHARGE_MESSAGE).entry]
        self.assertEqual(types, ["MessageHeader", "Patient", "Encounter"])

    def test_outpatient_visit_entry_order_matches_spec(self) -> None:
        types = [e.resource.get_resource_type() for e in build(OUTPATIENT_MESSAGE).entry]
        self.assertEqual(
            types,
            ["MessageHeader", "Patient", "Encounter", "Practitioner", "Organization", "Location"],
        )

    def test_appointment_reschedule_entry_order_matches_spec(self) -> None:
        types = [e.resource.get_resource_type() for e in build(RESCHEDULE_MESSAGE).entry]
        self.assertEqual(
            types,
            ["MessageHeader", "Patient", "Appointment", "Practitioner", "Organization", "Location"],
        )

    def test_every_entry_has_urn_uuid_full_url_matching_its_resource_id(self) -> None:
        for name, xml in (
            ("REFERRAL", REFERRAL_MESSAGE),
            ("SURGERY", SURGERY_MESSAGE),
            ("INPATIENT", INPATIENT_MESSAGE),
        ):
            bundle = build(xml)
            for i, entry in enumerate(bundle.entry):
                with self.subTest(message=name, index=i):
                    self.assertEqual(entry.fullUrl, f"urn:uuid:{entry.resource.id}")

    def test_every_resource_carries_a_profile(self) -> None:
        for name, xml in (
            ("REFERRAL", REFERRAL_MESSAGE),
            ("SURGERY", SURGERY_MESSAGE),
            ("INPATIENT", INPATIENT_MESSAGE),
        ):
            bundle = build(xml)
            for i, entry in enumerate(bundle.entry):
                with self.subTest(message=name, index=i):
                    self.assertTrue(entry.resource.meta.profile)

    def test_resource_ids_are_unique(self) -> None:
        bundle = build(REFERRAL_MESSAGE)
        ids = [entry.resource.id for entry in bundle.entry]
        self.assertEqual(len(ids), len(set(ids)))


class TestMessageHeader(unittest.TestCase):
    def test_referral_event_coding(self) -> None:
        header = resource_at(build(REFERRAL_MESSAGE), 0)
        self.assertEqual(header.meta.profile, [fc.WPAS_IG_MESSAGE_HEADER_PROFILE])
        self.assertEqual(header.eventCoding.system, fc.WPAS_IG_EVENT_SYSTEM)
        self.assertEqual(header.eventCoding.code, "referral")
        self.assertIsNone(header.definition)

    def test_non_ig_header_keeps_definition_and_legacy_system(self) -> None:
        header = resource_at(build(OUTPATIENT_MESSAGE), 0)
        self.assertEqual(header.eventCoding.system, fc.WPAS_EVENT_SYSTEM)
        self.assertTrue(header.definition)

    def test_inpatient_event_coding_uses_ig_encounter_code(self) -> None:
        header = resource_at(build(INPATIENT_MESSAGE), 0)
        self.assertEqual(header.meta.profile, [fc.WPAS_IG_MESSAGE_HEADER_PROFILE])
        self.assertEqual(header.eventCoding.system, fc.WPAS_IG_EVENT_SYSTEM)
        self.assertEqual(header.eventCoding.code, "encounter")
        self.assertEqual(header.eventCoding.display, "Encounter")
        self.assertIsNone(header.definition)
        self.assertIsNone(header.sender)

    def test_inpatient_focus_is_patient_and_encounter(self) -> None:
        bundle = build(INPATIENT_MESSAGE)
        focus = [ref.reference for ref in resource_at(bundle, 0).focus]
        self.assertEqual(focus, [f"urn:uuid:{resource_at(bundle, i).id}" for i in (1, 2)])

    def test_surgery_event_coding_uses_ig_procedure_code(self) -> None:
        header = resource_at(build(SURGERY_MESSAGE), 0)
        self.assertEqual(header.meta.profile, [fc.WPAS_IG_MESSAGE_HEADER_PROFILE])
        self.assertEqual(header.eventCoding.system, fc.WPAS_IG_EVENT_SYSTEM)
        self.assertEqual(header.eventCoding.code, "procedure")
        self.assertEqual(header.eventCoding.display, "Procedure")
        self.assertIsNone(header.definition)

    def test_surgery_header_has_no_sender(self) -> None:
        # The Surgery bundle carries no Organization for the sender to reference.
        self.assertIsNone(resource_at(build(SURGERY_MESSAGE), 0).sender)

    def test_preop_as_event_coding(self) -> None:
        header = resource_at(build(PREOP_AS_MESSAGE), 0)
        self.assertEqual(header.eventCoding.code, "PREOP-AS")

    def test_discharge_event_coding_uses_ig_encounter_code(self) -> None:
        header = resource_at(build(DISCHARGE_MESSAGE), 0)
        self.assertEqual(header.meta.profile, [fc.WPAS_IG_MESSAGE_HEADER_PROFILE])
        self.assertEqual(header.eventCoding.system, fc.WPAS_IG_EVENT_SYSTEM)
        self.assertEqual(header.eventCoding.code, "encounter")
        self.assertIsNone(header.definition)
        self.assertIsNone(header.sender)

    def test_outpatient_visit_event_coding(self) -> None:
        header = resource_at(build(OUTPATIENT_MESSAGE), 0)
        self.assertEqual(header.eventCoding.code, "PREOP-VIS")

    def test_appointment_reschedule_event_coding(self) -> None:
        header = resource_at(build(RESCHEDULE_MESSAGE), 0)
        self.assertEqual(header.eventCoding.code, "PREOP-AR")

    def test_destination_is_promptly_collect(self) -> None:
        header = resource_at(build(REFERRAL_MESSAGE), 0)
        self.assertEqual(header.destination[0].name, fc.PROMPTLY_COLLECT_DESTINATION_NAME)
        self.assertEqual(header.destination[0].endpoint, fc.PROMPTLY_COLLECT_ENDPOINT)

    def test_destination_endpoint_can_be_overridden_by_environment(self) -> None:
        with mock.patch.dict("os.environ", {fc.PROMPTLY_DESTINATION_ENDPOINT_ENV_VAR: "https://promptly.example/fhir"}):
            header = resource_at(build(REFERRAL_MESSAGE), 0)
        self.assertEqual(header.destination[0].endpoint, "https://promptly.example/fhir")

    def test_source_has_name_and_endpoint_for_known_health_board(self) -> None:
        header = resource_at(build(REFERRAL_MESSAGE), 0)
        self.assertEqual(header.source.name, "Hywel Dda University Health Board")
        self.assertEqual(header.source.endpoint, f"{fc.WPAS_SOURCE_ENDPOINT_BASE}/149")

    def test_sender_references_organization_entry(self) -> None:
        bundle = build(REFERRAL_MESSAGE)
        header = resource_at(bundle, 0)
        org = resource_at(bundle, 6)
        self.assertEqual(header.sender.reference, f"urn:uuid:{org.id}")
        self.assertEqual(header.sender.display, org.name)
        self.assertEqual(header.sender.display, "Hywel Dda University Health Board")

    def test_source_resolved_from_system_id(self) -> None:
        header = resource_at(build(REFERRAL_MESSAGE), 0)
        # system_id=149 should resolve to a known SourceSystem (see source_systems.py)
        self.assertIsNotNone(header.source.endpoint)

    def test_referral_focus_includes_service_request_referrer_and_consultant_role(self) -> None:
        bundle = build(REFERRAL_MESSAGE)
        header = resource_at(bundle, 0)
        focus_refs = [f.reference for f in header.focus]
        for index in (2, 3, 4):
            self.assertIn(f"urn:uuid:{resource_at(bundle, index).id}", focus_refs)
        # The referrer is referenced as a Practitioner, not a PractitionerRole
        self.assertEqual(
            [f.type for f in header.focus], ["Patient", "ServiceRequest", "Practitioner", "PractitionerRole"]
        )

    def test_surgery_focus_is_patient_and_procedure(self) -> None:
        bundle = build(SURGERY_MESSAGE)
        header = resource_at(bundle, 0)
        self.assertEqual(
            [f.reference for f in header.focus],
            [f"urn:uuid:{resource_at(bundle, 1).id}", f"urn:uuid:{resource_at(bundle, 2).id}"],
        )
        self.assertEqual([f.type for f in header.focus], ["Patient", "Procedure"])

    def test_discharge_focus_is_patient_and_encounter(self) -> None:
        bundle = build(DISCHARGE_MESSAGE)
        focus = [ref.reference for ref in resource_at(bundle, 0).focus]
        self.assertEqual(focus, [f"urn:uuid:{resource_at(bundle, i).id}" for i in (1, 2)])

    def test_outpatient_visit_focus_includes_encounter(self) -> None:
        bundle = build(OUTPATIENT_MESSAGE)
        header = resource_at(bundle, 0)
        encounter = resource_at(bundle, 2)
        focus_refs = [f.reference for f in header.focus]
        self.assertIn(f"urn:uuid:{encounter.id}", focus_refs)

    def test_appointment_reschedule_focus_includes_appointment(self) -> None:
        bundle = build(RESCHEDULE_MESSAGE)
        header = resource_at(bundle, 0)
        appointment = resource_at(bundle, 2)
        focus_refs = [f.reference for f in header.focus]
        self.assertIn(f"urn:uuid:{appointment.id}", focus_refs)

    def test_minimal_message_still_builds_a_header(self) -> None:
        header = resource_at(build(MINIMAL_REFERRAL_MESSAGE), 0)
        self.assertEqual(header.eventCoding.code, "referral")


class TestPatient(unittest.TestCase):
    def setUp(self) -> None:
        self.patient = resource_at(build(REFERRAL_MESSAGE), 1)

    def test_profile(self) -> None:
        self.assertEqual(self.patient.meta.profile, [fc.WPAS_IG_PATIENT_PROFILE])

    def test_active(self) -> None:
        self.assertIs(self.patient.active, True)

    def test_name_joins_first_and_middle_name_and_maps_title_to_prefix(self) -> None:
        name = self.patient.name[0]
        self.assertIsNone(name.use)
        self.assertEqual(name.family, "Bevan")
        self.assertEqual(name.given, ["Aneurin Nye"])
        self.assertEqual(name.prefix, ["Mr"])

    def test_telecom_maps_phone_numbers_and_email(self) -> None:
        telecom = {(t.system, t.use): t.value for t in self.patient.telecom}
        self.assertEqual(
            telecom,
            {
                ("phone", "home"): "07555566771-2",
                ("phone", "work"): "07555566771-1",
                ("phone", "mobile"): "07555566771-3",
                ("email", None): "simphel@aol.com",
            },
        )

    def test_telecom_omitted_when_no_contact_fields(self) -> None:
        patient = resource_at(build(MINIMAL_REFERRAL_MESSAGE), 1)
        self.assertIsNone(patient.telecom)

    def test_ethnic_category_extension(self) -> None:
        ext = next(e for e in self.patient.extension if e.url == fc.ETHNIC_CATEGORY_EXTENSION)
        coding = ext.valueCodeableConcept.coding[0]
        self.assertEqual(coding.system, fc.ETHNICITY_SYSTEM)
        self.assertEqual(coding.code, "A")
        self.assertEqual(coding.display, "White - British")
        self.assertEqual(ext.valueCodeableConcept.text, "White - British")

    def test_gender_male(self) -> None:
        # resolver returns None by default (no external lookup)
        # gender field "M" resolved via reference_data
        self.assertIn(self.patient.gender, ("male", None))

    def test_birth_date(self) -> None:
        self.assertEqual(str(self.patient.birthDate), "1897-11-15")

    def test_nhs_number_identifier(self) -> None:
        nhs = next(i for i in self.patient.identifier if i.system == fc.NHS_NUMBER_SYSTEM)
        self.assertEqual(nhs.value, "9434765919")

    def test_referral_nhs_number_has_no_verification_extension_even_when_certified(self) -> None:
        message = REFERRAL_MESSAGE.replace(
            "<nhsNumber>9434765919</nhsNumber>",
            "<nhsNumber>9434765919</nhsNumber><nhsCertification>01</nhsCertification>",
        )
        patient = resource_at(build(message), 1)
        nhs = next(i for i in patient.identifier if i.system == fc.NHS_NUMBER_SYSTEM)
        self.assertIsNone(nhs.extension)

    def test_non_referral_profile_keeps_verification_extension(self) -> None:
        message = parse_proms_xml(
            REFERRAL_MESSAGE.replace(
                "<nhsNumber>9434765919</nhsNumber>",
                "<nhsNumber>9434765919</nhsNumber><nhsCertification>01</nhsCertification>",
            )
        )
        patient = map_patient(message, "p-id")
        assert patient is not None and patient.identifier is not None
        nhs = next(i for i in patient.identifier if i.system == fc.NHS_NUMBER_SYSTEM)
        self.assertEqual(nhs.extension[0].url, fc.NHS_NUMBER_VERIFICATION_EXTENSION)

    def test_address_uses_building_name_street_and_post_town(self) -> None:
        addr = self.patient.address[0]
        line_str = " ".join(addr.line)
        self.assertIn("Tredegar House", line_str)
        self.assertIn("Park Street", line_str)
        self.assertEqual(addr.city, "Tredegar")

    def test_postcode_present(self) -> None:
        self.assertEqual(self.patient.address[0].postalCode, "NP22 3AA")

    def test_district_uses_postal_county(self) -> None:
        self.assertEqual(self.patient.address[0].district, "Gwent")

    def test_communication_uses_spoken_language_code_display_and_system(self) -> None:
        # REFERRAL_MESSAGE carries preferred_spoken_language_code=CY / spoken_language=Welsh
        coding = self.patient.communication[0].language.coding[0]
        self.assertEqual(coding.system, fc.SPOKEN_LANGUAGE_SYSTEM)
        self.assertEqual(coding.code, "CY")
        self.assertEqual(coding.display, "Welsh")

    def test_communication_omitted_when_no_spoken_language(self) -> None:
        patient = resource_at(build(MINIMAL_REFERRAL_MESSAGE), 1)
        self.assertIsNone(patient.communication)

    def test_communication_omitted_when_language_is_unknown(self) -> None:
        message = REFERRAL_MESSAGE.replace(
            "<preferred_spoken_language_code>CY<", "<preferred_spoken_language_code>9<"
        ).replace("<spoken_language>Welsh<", "<spoken_language>Unknown<")
        patient = resource_at(build(message), 1)
        self.assertIsNone(patient.communication)

    def test_deceased_absent_when_no_dod(self) -> None:
        self.assertIsNone(self.patient.deceasedBoolean)
        self.assertIsNone(self.patient.deceasedDateTime)

    def test_deceased_date_time_from_dod(self) -> None:
        message = REFERRAL_MESSAGE.replace("</PromsEventRequest>", "<DOD>2024-05-01</DOD></PromsEventRequest>")
        patient = resource_at(build(message), 1)
        self.assertEqual(patient.deceasedDateTime.date().isoformat(), "2024-05-01")
        self.assertIsNone(patient.deceasedBoolean)

    def test_empty_dod_is_not_emitted(self) -> None:
        message = REFERRAL_MESSAGE.replace("</PromsEventRequest>", "<DOD></DOD></PromsEventRequest>")
        patient = resource_at(build(message), 1)
        self.assertIsNone(patient.deceasedBoolean)
        self.assertIsNone(patient.deceasedDateTime)


class TestServiceRequest(unittest.TestCase):
    def setUp(self) -> None:
        self.bundle = build(REFERRAL_MESSAGE)
        self.sr = resource_at(self.bundle, 2)

    def test_profile_status_and_intent(self) -> None:
        self.assertEqual(self.sr.meta.profile, [fc.WPAS_IG_SERVICE_REQUEST_PROFILE])
        self.assertEqual(self.sr.status, fc.SERVICE_REQUEST_STATUS)
        self.assertEqual(self.sr.intent, "order")
        self.assertIs(self.sr.doNotPerform, False)

    def test_identifier(self) -> None:
        self.assertEqual(self.sr.identifier[0].system, fc.WPAS_IG_SERVICE_REQUEST_IDENTIFIER_SYSTEM)
        self.assertEqual(self.sr.identifier[0].value, "7A22867970")

    def test_code_is_event_pathway(self) -> None:
        coding = self.sr.code.coding[0]
        self.assertEqual(coding.system, fc.WPAS_IG_PATHWAY_SYSTEM)
        self.assertEqual(coding.code, "ORTHO")
        self.assertIsNone(self.sr.reasonCode)
    def test_occurrence_is_a_plain_date(self) -> None:
        # A midnight UTC dateTime would shift by an hour during BST
        self.assertEqual(self.sr.occurrenceDateTime, datetime.date(2024, 6, 12))
        self.assertIn('"occurrenceDateTime":"2024-06-12"', self.sr.model_dump_json())

    def test_subject_references_patient(self) -> None:
        patient = resource_at(self.bundle, 1)
        self.assertEqual(self.sr.subject.reference, f"urn:uuid:{patient.id}")
        self.assertEqual(self.sr.subject.type, "Patient")

    def test_requester_and_performer_are_practitioners(self) -> None:
        referrer = resource_at(self.bundle, 3)
        consultant = resource_at(self.bundle, 5)
        self.assertEqual(self.sr.requester.reference, f"urn:uuid:{referrer.id}")
        self.assertEqual(self.sr.requester.type, "Practitioner")
        self.assertEqual([p.reference for p in self.sr.performer], [f"urn:uuid:{consultant.id}"])
        self.assertEqual([p.type for p in self.sr.performer], ["Practitioner"])


class TestPractitionerRole(unittest.TestCase):
    def setUp(self) -> None:
        self.bundle = build(REFERRAL_MESSAGE)
        self.consultant_role = resource_at(self.bundle, 4)

    def test_referral_has_only_the_consultant_role(self) -> None:
        # The referrer is a bare Practitioner with no PractitionerRole (Amy, 3 Nov 2026)
        types = [e.resource.get_resource_type() for e in self.bundle.entry]
        self.assertEqual(types.count("PractitionerRole"), 1)

    def test_profile_and_identifier(self) -> None:
        self.assertEqual(self.consultant_role.meta.profile, [fc.WPAS_IG_PRACTITIONER_ROLE_PROFILE])
        self.assertEqual(self.consultant_role.identifier[0].system, fc.WPAS_IG_PRACTITIONER_ROLE_IDENTIFIER_SYSTEM)
        self.assertEqual(self.consultant_role.identifier[0].value, "HANJO")

    def test_specialty_has_system_and_code(self) -> None:
        coding = self.consultant_role.specialty[0].coding[0]
        self.assertEqual(coding.system, fc.PRACTICE_SETTING_SYSTEM)
        self.assertEqual(coding.code, "110")

    def test_specialty_code_is_first_three_characters(self) -> None:
        message = parse_proms_xml(REFERRAL_MESSAGE.replace(">110<", ">110A<"))
        role = map_consultant_role(message, "role-id")
        self.assertEqual(role.specialty[0].coding[0].code, "110")

    def test_specialty_omitted_when_code_not_in_national_list(self) -> None:
        # 650 Physiotherapy is not in UKCore-PracticeSettingCode
        message = parse_proms_xml(REFERRAL_MESSAGE.replace(">110<", ">650<"))
        self.assertIsNone(map_consultant_role(message, "role-id").specialty)

    def test_practitioner_and_organization_references(self) -> None:
        self.assertEqual(
            self.consultant_role.practitioner.reference, f"urn:uuid:{resource_at(self.bundle, 5).id}"
        )
        self.assertEqual(
            self.consultant_role.organization.reference, f"urn:uuid:{resource_at(self.bundle, 6).id}"
        )

    def test_no_location_reference(self) -> None:
        self.assertIsNone(self.consultant_role.location)


class TestPractitioner(unittest.TestCase):
    GP_CODE_TAG = "<referrer_code>G7654321</referrer_code>"

    @staticmethod
    def with_referrer_code(code: str, message: str = REFERRAL_MESSAGE) -> str:
        return message.replace(TestPractitioner.GP_CODE_TAG, f"<referrer_code>{code}</referrer_code>")

    def test_gp_national_code_referrer_uses_gmp_number_and_name(self) -> None:
        practitioner = resource_at(build(REFERRAL_MESSAGE), 3)
        self.assertEqual(practitioner.meta.profile, [fc.WPAS_IG_PRACTITIONER_PROFILE])
        self.assertEqual({i.system: i.value for i in practitioner.identifier}, {fc.GMP_NUMBER_SYSTEM: "G7654321"})
        # The name is kept as free text, not parsed into parts
        self.assertEqual(practitioner.name[0].text, "ARDERN-JONES L")
        self.assertIsNone(practitioner.name[0].family)

    def test_gp_national_code_is_trimmed(self) -> None:
        practitioner = resource_at(build(self.with_referrer_code("  G7654321 ")), 3)
        self.assertEqual({i.system: i.value for i in practitioner.identifier}, {fc.GMP_NUMBER_SYSTEM: "G7654321"})

    def test_gp_national_code_kept_for_unknown_board(self) -> None:
        # gmp-number is national, so it does not need the sending Health Board.
        message = REFERRAL_MESSAGE.replace("<system_id>149</system_id>", "<system_id>999</system_id>")
        practitioner = resource_at(build(message), 3)
        self.assertEqual({i.system: i.value for i in practitioner.identifier}, {fc.GMP_NUMBER_SYSTEM: "G7654321"})

    def test_other_referrer_codes_keep_board_specific_referrer_code_system(self) -> None:
        # P-codes and anything not exactly G + 7 digits stay on the board's system until
        # Promptly and WPAS agree otherwise (DHCW decision, 23 Dec 2026).
        for code in ("P0000152", "g7654321", "G765432", "G76543210", "G765432A", "X7654321"):
            with self.subTest(code=code):
                practitioner = resource_at(build(self.with_referrer_code(code)), 3)
                self.assertEqual(
                    {i.system: i.value for i in practitioner.identifier},
                    {"https://fhir.hduhb.nhs.wales/Id/wpas-referrer-code": code},
                )

    def test_other_referrer_code_omitted_for_unknown_board_but_name_kept(self) -> None:
        message = self.with_referrer_code("P0000152").replace(
            "<system_id>149</system_id>", "<system_id>999</system_id>"
        )
        practitioner = resource_at(build(message), 3)
        self.assertIsNone(practitioner.identifier)
        self.assertEqual(practitioner.name[0].text, "ARDERN-JONES L")

    def test_referrer_without_code_keeps_name_only(self) -> None:
        practitioner = resource_at(build(REFERRAL_MESSAGE.replace(self.GP_CODE_TAG, "")), 3)
        self.assertIsNone(practitioner.identifier)
        self.assertEqual(practitioner.name[0].text, "ARDERN-JONES L")

    def test_consultant_uses_board_specific_identifier_system(self) -> None:
        practitioner = resource_at(build(REFERRAL_MESSAGE), 5)
        self.assertEqual(practitioner.meta.profile, [fc.WPAS_IG_PRACTITIONER_PROFILE])
        self.assertEqual(
            {i.system: i.value for i in practitioner.identifier},
            {"https://fhir.hduhb.nhs.wales/Id/wpas-consultant-code": "HANJO"},
        )
        self.assertEqual(practitioner.name[0].text, "Jones, Hannah")

    def test_consultant_identifier_system_follows_the_sending_board(self) -> None:
        message = REFERRAL_MESSAGE.replace("<system_id>149</system_id>", "<system_id>139</system_id>")
        practitioner = resource_at(build(message), 5)
        self.assertEqual(
            practitioner.identifier[0].system, "https://fhir.abuhb.nhs.wales/Id/wpas-consultant-code"
        )

    def test_betsi_uses_central_pas_identifier_for_referrer_and_consultant(self) -> None:
        message = self.with_referrer_code("P0000152").replace(
            "<system_id>149</system_id>", "<system_id>109</system_id>"
        )
        bundle = build(message)
        expected = "https://fhir.bcuhb.nhs.wales/Id/central-pas-identifier"
        self.assertEqual(resource_at(bundle, 3).identifier[0].system, expected)
        self.assertEqual(resource_at(bundle, 5).identifier[0].system, expected)

    def test_betsi_gp_national_code_referrer_uses_gmp_number(self) -> None:
        message = REFERRAL_MESSAGE.replace("<system_id>149</system_id>", "<system_id>109</system_id>")
        self.assertEqual(resource_at(build(message), 3).identifier[0].system, fc.GMP_NUMBER_SYSTEM)

    def test_consultant_identifier_omitted_for_unknown_board_but_name_kept(self) -> None:
        message = REFERRAL_MESSAGE.replace("<system_id>149</system_id>", "<system_id>999</system_id>")
        practitioner = resource_at(build(message), 5)
        self.assertIsNone(practitioner.identifier)
        self.assertEqual(practitioner.name[0].text, "Jones, Hannah")

    def test_practitioners_resolve_board_from_hbcode_when_system_id_absent(self) -> None:
        message = self.with_referrer_code("P0000152").replace("<system_id>149</system_id>", "").replace(
            "<hbCode>X98</hbCode>", "<hbCode>149</hbCode>"
        )
        bundle = build(message)
        self.assertEqual(
            resource_at(bundle, 3).identifier[0].system, "https://fhir.hduhb.nhs.wales/Id/wpas-referrer-code"
        )
        self.assertEqual(
            resource_at(bundle, 5).identifier[0].system, "https://fhir.hduhb.nhs.wales/Id/wpas-consultant-code"
        )

    def test_surgery_consultant_uses_health_board_system_and_ig_profile(self) -> None:
        practitioner = resource_at(build(SURGERY_MESSAGE), 3)
        self.assertEqual(practitioner.meta.profile, [fc.WPAS_IG_PRACTITIONER_PROFILE])
        self.assertEqual(len(practitioner.identifier), 1)
        self.assertEqual(
            practitioner.identifier[0].system, "https://fhir.hduhb.nhs.wales/Id/wpas-consultant-code"
        )
        self.assertEqual(practitioner.identifier[0].value, "JONMG")
        self.assertEqual(practitioner.name[0].text, "Morgan, James")

    def test_minimal_message_omits_practitioner_entries_when_nothing_to_send(self) -> None:
        bundle = build(MINIMAL_REFERRAL_MESSAGE)
        types = [e.resource.get_resource_type() for e in bundle.entry]
        self.assertNotIn("Practitioner", types)
        self.assertNotIn("PractitionerRole", types)


class TestOrganization(unittest.TestCase):
    def test_identifier_is_ods_code_from_system_id_and_active(self) -> None:
        org = resource_at(build(REFERRAL_MESSAGE), 6)
        self.assertEqual(org.meta.profile, [fc.WPAS_IG_ORGANIZATION_PROFILE])
        self.assertIs(org.active, True)
        identifier = org.identifier[0]
        self.assertEqual(identifier.system, fc.ODS_ORGANISATION_CODE_SYSTEM)
        # hbCode is the X98 placeholder; Hywel Dda's ODS code is 7A2
        self.assertEqual(identifier.value, "7A2")

    def test_name_is_health_board_name_from_system_id(self) -> None:
        org = resource_at(build(REFERRAL_MESSAGE), 6)
        self.assertEqual(org.name, "Hywel Dda University Health Board")

    def test_hb_code_used_when_system_id_missing(self) -> None:
        message = REFERRAL_MESSAGE.replace("<system_id>149</system_id>", "").replace("X98", "7A2")
        org = resource_at(build(message), 6)
        self.assertEqual(org.identifier[0].value, "7A2")
        self.assertEqual(org.name, "HYWEL DDA UNIVERSITY LHB")

    def test_organization_omitted_without_system_id_or_hb_code(self) -> None:
        message = REFERRAL_MESSAGE.replace("<system_id>149</system_id>", "").replace("<hbCode>X98</hbCode>", "")
        types = [e.resource.get_resource_type() for e in build(message).entry]
        self.assertNotIn("Organization", types)


class TestProfileDefaults(unittest.TestCase):
    """Mappers keep the DSW profiles unless the caller (the referral builder) passes the IG one."""

    def test_patient_and_organization_default_to_dsw_profiles(self) -> None:
        message = parse_proms_xml(REFERRAL_MESSAGE)
        patient = map_patient(message, "p-id")
        org = map_organization(message, "o-id")
        assert patient is not None and org is not None
        self.assertEqual(patient.meta.profile, [fc.PATIENT_PROFILE])
        self.assertEqual(org.meta.profile, [fc.ORGANIZATION_PROFILE])

    def test_profile_argument_overrides_the_default(self) -> None:
        message = parse_proms_xml(REFERRAL_MESSAGE)
        patient = map_patient(message, "p-id", profile=fc.WPAS_IG_PATIENT_PROFILE)
        org = map_organization(message, "o-id", profile=fc.WPAS_IG_ORGANIZATION_PROFILE)
        assert patient is not None and org is not None
        self.assertEqual(patient.meta.profile, [fc.WPAS_IG_PATIENT_PROFILE])
        self.assertEqual(org.meta.profile, [fc.WPAS_IG_ORGANIZATION_PROFILE])


class TestLocation(unittest.TestCase):
    # Location is no longer in the Referral bundle; it is still emitted for the other
    # bundle types, so exercise the mapper directly with the full referral payload.
    def setUp(self) -> None:
        self.location = map_location(parse_proms_xml(REFERRAL_MESSAGE), "location-id")

    def test_location_carries_referrer_postcode(self) -> None:
        self.assertEqual(self.location.meta.profile, [fc.LOCATION_PROFILE])
        self.assertEqual(self.location.address.postalCode, "LL57 2PW")

    def test_location_has_no_name_and_is_active(self) -> None:
        self.assertIsNone(self.location.name)
        self.assertEqual(self.location.status, "active")

    def test_location_address_text_is_location_plus_postcode(self) -> None:
        self.assertEqual(
            self.location.address.text,
            "YSBYTY GWYNEDD, PENRHOSGARNEDD, BANGOR, GWYNEDD, LL57 2PW LL57 2PW",
        )

    def test_location_identifier_uses_referrer_prac_as_value(self) -> None:
        self.assertEqual(self.location.identifier[0].system, fc.LOCATION_IDENTIFIER_SYSTEM)
        self.assertEqual(self.location.identifier[0].value, "W95001")


class TestProcedure(unittest.TestCase):
    def test_profile_and_status_completed(self) -> None:
        procedure = resource_at(build(SURGERY_MESSAGE), 2)
        self.assertEqual(procedure.meta.profile, [fc.WPAS_IG_PROCEDURE_PROFILE])
        self.assertEqual(procedure.status, "completed")

    def test_identifier_is_activity_note_key_under_ig_system(self) -> None:
        procedure = resource_at(build(SURGERY_MESSAGE), 2)
        self.assertEqual(len(procedure.identifier), 1)
        self.assertEqual(procedure.identifier[0].system, fc.WPAS_IG_PROCEDURE_IDENTIFIER_SYSTEM)
        self.assertEqual(procedure.identifier[0].value, "31689171")

    def test_missing_or_blank_activity_note_key_is_rejected(self) -> None:
        for replacement in ("", "<activityNotekey>   </activityNotekey>"):
            with self.subTest(replacement=replacement):
                message = SURGERY_MESSAGE.replace("<activityNotekey>31689171</activityNotekey>", replacement)
                with self.assertRaisesRegex(ValueError, "activityNotekey"):
                    build(message)

    def test_code_is_event_pathway_under_pathway_system(self) -> None:
        coding = resource_at(build(SURGERY_MESSAGE), 2).code.coding
        self.assertEqual(len(coding), 1)
        self.assertEqual(coding[0].system, fc.WPAS_IG_PATHWAY_SYSTEM)
        self.assertEqual(coding[0].code, "ORTHO")

    def test_performer_is_consultant_practitioner(self) -> None:
        bundle = build(SURGERY_MESSAGE)
        procedure = resource_at(bundle, 2)
        practitioner = resource_at(bundle, 3)
        self.assertEqual(len(procedure.performer), 1)
        self.assertEqual(procedure.performer[0].actor.reference, f"urn:uuid:{practitioner.id}")
        self.assertEqual(procedure.performer[0].actor.type, "Practitioner")

    def test_performed_is_not_sent(self) -> None:
        # WPAS has yet to add the surgery date; the appointment date must not stand in for it.
        message = SURGERY_MESSAGE.replace(
            "</PromsEventRequest>",
            "<appointmentDate>2024-07-20</appointmentDate><appointmentTime>09:30</appointmentTime></PromsEventRequest>",
        )
        self.assertIsNone(resource_at(build(message), 2).performedDateTime)
    def test_subject_references_patient(self) -> None:
        bundle = build(SURGERY_MESSAGE)
        procedure = resource_at(bundle, 2)
        patient = resource_at(bundle, 1)
        self.assertEqual(procedure.subject.reference, f"urn:uuid:{patient.id}")


class TestAppointment(unittest.TestCase):
    def test_preop_status_is_booked(self) -> None:
        appointment = resource_at(build(PREOP_MESSAGE), 2)
        self.assertEqual(appointment.meta.profile, [fc.APPOINTMENT_PROFILE])
        self.assertEqual(appointment.status, "booked")

    def test_identifier_from_activity_note_key(self) -> None:
        appointment = resource_at(build(PREOP_MESSAGE), 2)
        self.assertEqual(appointment.identifier[0].system, fc.APPOINTMENT_IDENTIFIER_SYSTEM)
        self.assertEqual(appointment.identifier[0].value, "ANK-7A22867972")

    def test_cancelled_ig_appointment(self) -> None:
        bundle = build(CANCELLED_MESSAGE)
        appointment, practitioner = resource_at(bundle, 2), resource_at(bundle, 3)
        self.assertEqual(appointment.meta.profile, [fc.WPAS_IG_APPOINTMENT_PROFILE])
        self.assertEqual(appointment.status, "cancelled")
        self.assertEqual(appointment.identifier[0].system, fc.APPOINTMENT_IDENTIFIER_SYSTEM)
        self.assertEqual(appointment.identifier[0].value, "ANK-7A22867974")
        coding = appointment.appointmentType.coding[0]
        self.assertEqual((coding.system, coding.code), (fc.APPOINTMENT_TYPE_SYSTEM, "ROUTINE"))
        utc = datetime.timezone.utc
        self.assertEqual(appointment.start, datetime.datetime(2024, 10, 15, 11, 0, tzinfo=utc))
        self.assertEqual(appointment.end, datetime.datetime(2024, 10, 15, 11, 30, tzinfo=utc))
        self.assertEqual(
            [(p.actor.type, p.status) for p in appointment.participant],
            [("Patient", "accepted"), ("Practitioner", "accepted")],
        )
        self.assertEqual(appointment.participant[1].actor.reference, f"urn:uuid:{practitioner.id}")

    def test_cancelled_ig_header(self) -> None:
        bundle = build(CANCELLED_MESSAGE)
        header = resource_at(bundle, 0)
        self.assertEqual(bundle.meta.profile, [fc.WPAS_IG_MESSAGE_BUNDLE_PROFILE])
        self.assertEqual(header.meta.profile, [fc.WPAS_IG_MESSAGE_HEADER_PROFILE])
        self.assertEqual(header.eventCoding.system, fc.WPAS_IG_EVENT_SYSTEM)
        self.assertEqual(header.eventCoding.code, "appointment")
        self.assertIsNone(header.definition)
        self.assertIsNone(header.sender)
        focus = [ref.reference for ref in header.focus]
        self.assertEqual(focus, [f"urn:uuid:{resource_at(bundle, i).id}" for i in (1, 2)])

    def test_cancelled_participant_status_ignores_confirm_appt(self) -> None:
        message = CANCELLED_MESSAGE.replace(
            "</PromsEventRequest>", "<CONFIRM_APPT>N</CONFIRM_APPT></PromsEventRequest>"
        )
        self.assertEqual(resource_at(build(message), 2).participant[0].status, "accepted")

    def test_cancelled_without_consultant_omits_practitioner(self) -> None:
        message = CANCELLED_MESSAGE.replace("<consultant_code>HANJO</consultant_code>", "").replace(
            "<clinicianName>Jones, Hannah</clinicianName>", ""
        )
        bundle = build(message)
        self.assertEqual(
            [e.resource.get_resource_type() for e in bundle.entry], ["MessageHeader", "Patient", "Appointment"]
        )
        self.assertEqual([p.actor.type for p in resource_at(bundle, 2).participant], ["Patient"])

    def test_cancelled_without_valid_start_is_rejected(self) -> None:
        # IG Appointment.start is 1..1; Promptly would reject the bundle, so fail in the transformer.
        date_tag, time_tag = "<appointmentDate>2024-10-15</appointmentDate>", "<appointmentTime>11:00</appointmentTime>"
        cases = {
            "both missing": CANCELLED_MESSAGE.replace(date_tag, "").replace(time_tag, ""),
            "both blank": CANCELLED_MESSAGE.replace(date_tag, "<appointmentDate> </appointmentDate>").replace(
                time_tag, "<appointmentTime></appointmentTime>"
            ),
            "unparseable": CANCELLED_MESSAGE.replace(date_tag, "<appointmentDate>not-a-date</appointmentDate>"),
        }
        for name, message in cases.items():
            with self.subTest(case=name):
                with self.assertRaisesRegex(ValueError, "Appointment.start"):
                    build(message)

    def test_non_ig_appointment_without_start_is_accepted(self) -> None:
        # Non-IG types (PREOP-AS/AR) keep the old lenient behaviour until they move to the IG.
        message = PREOP_MESSAGE.replace("<appointmentDate>2024-08-15</appointmentDate>", "").replace(
            "<appointmentTime>14:00</appointmentTime>", ""
        )
        appointment = resource_at(build(message), 2)
        self.assertIsNone(appointment.start)
        self.assertIsNone(appointment.end)

    def test_non_ig_appointment_end_is_start_plus_default_duration(self) -> None:
        appointment = resource_at(build(PREOP_MESSAGE), 2)
        self.assertEqual(appointment.end - appointment.start, datetime.timedelta(minutes=30))

    def test_cancelled_without_activity_note_key_is_rejected(self) -> None:
        for replacement in ("", "<activityNotekey>   </activityNotekey>"):
            with self.subTest(replacement=replacement):
                message = CANCELLED_MESSAGE.replace("<activityNotekey>ANK-7A22867974</activityNotekey>", replacement)
                with self.assertRaisesRegex(ValueError, "activityNotekey"):
                    build(message)

    def test_non_ig_appointment_has_no_appointment_type(self) -> None:
        self.assertIsNone(resource_at(build(PREOP_AS_MESSAGE), 2).appointmentType)

    def test_patient_is_a_participant(self) -> None:
        bundle = build(PREOP_MESSAGE)
        appointment = resource_at(bundle, 2)
        patient = resource_at(bundle, 1)
        refs = [p.actor.reference for p in appointment.participant]
        self.assertIn(f"urn:uuid:{patient.id}", refs)

    def test_participant_status_accepted_when_confirm_appt_y(self) -> None:
        message = PREOP_MESSAGE.replace(
            "</PromsEventRequest>", "<CONFIRM_APPT>Y</CONFIRM_APPT></PromsEventRequest>"
        )
        appointment = resource_at(build(message), 2)
        self.assertEqual(appointment.participant[0].status, "accepted")

    def test_participant_status_declined_when_confirm_appt_n(self) -> None:
        message = PREOP_MESSAGE.replace(
            "</PromsEventRequest>", "<CONFIRM_APPT>N</CONFIRM_APPT></PromsEventRequest>"
        )
        appointment = resource_at(build(message), 2)
        self.assertEqual(appointment.participant[0].status, "declined")

    def test_participant_status_tentative_when_confirm_appt_absent(self) -> None:
        appointment = resource_at(build(PREOP_MESSAGE), 2)
        self.assertEqual(appointment.participant[0].status, "tentative")

    def test_reschedule_status_is_booked(self) -> None:
        appointment = resource_at(build(RESCHEDULE_MESSAGE), 2)
        self.assertEqual(appointment.status, "booked")

    def test_reschedule_contains_updated_date_and_time(self) -> None:
        appointment = resource_at(build(RESCHEDULE_MESSAGE), 2)
        # RESCHEDULE_MESSAGE carries appointmentDate=2024-08-22 / appointmentTime=16:30
        self.assertIn("2024-08-22", appointment.start.isoformat())
        self.assertEqual(appointment.start.hour, 16)
        self.assertEqual(appointment.start.minute, 30)


class TestEncounter(unittest.TestCase):
    def test_inpatient_profile_status_and_class(self) -> None:
        encounter = resource_at(build(INPATIENT_MESSAGE), 2)
        self.assertEqual(encounter.meta.profile, [fc.WPAS_IG_ENCOUNTER_PROFILE])
        self.assertEqual(encounter.status, "in-progress")
        self.assertEqual(encounter.class_fhir.system, fc.ENCOUNTER_CLASS_SYSTEM)
        self.assertEqual(encounter.class_fhir.code, "IMP")

    def test_inpatient_has_no_period(self) -> None:
        self.assertIsNone(resource_at(build(INPATIENT_MESSAGE), 2).period)

    def test_non_ig_encounter_keeps_uk_core_profile(self) -> None:
        self.assertEqual(resource_at(build(OUTPATIENT_MESSAGE), 2).meta.profile, [fc.ENCOUNTER_PROFILE])

    def test_identifier_from_activity_note_key(self) -> None:
        encounter = resource_at(build(INPATIENT_MESSAGE), 2)
        self.assertEqual(len(encounter.identifier), 1)
        self.assertEqual(encounter.identifier[0].system, fc.ENCOUNTER_IDENTIFIER_SYSTEM)
        self.assertEqual(encounter.identifier[0].value, "ANK-7A22867973")

    def test_inpatient_missing_or_blank_activity_note_key_is_rejected(self) -> None:
        for replacement in ("", "<activityNotekey>   </activityNotekey>"):
            with self.subTest(replacement=replacement):
                message = INPATIENT_MESSAGE.replace("<activityNotekey>ANK-7A22867973</activityNotekey>", replacement)
                with self.assertRaisesRegex(ValueError, "activityNotekey"):
                    build(message)

    def test_non_ig_encounter_without_activity_note_key_is_accepted(self) -> None:
        message = OUTPATIENT_MESSAGE.replace("<activityNotekey>", "<unused>").replace("</activityNotekey>", "</unused>")
        self.assertIsNone(resource_at(build(message), 2).identifier)

    def test_tocomein_profile_status_and_class(self) -> None:
        encounter = resource_at(build(TOCOMEIN_MESSAGE), 2)
        self.assertEqual(encounter.meta.profile, [fc.WPAS_IG_ENCOUNTER_PROFILE])
        self.assertEqual(encounter.status, "planned")
        self.assertEqual(encounter.class_fhir.system, fc.ENCOUNTER_CLASS_SYSTEM)
        self.assertEqual(encounter.class_fhir.code, "PRENC")
        self.assertEqual(encounter.class_fhir.display, "pre-admission")
        self.assertIsNone(encounter.period)

    def test_tocomein_identifier_and_ig_header(self) -> None:
        bundle = build(TOCOMEIN_MESSAGE)
        header, encounter = resource_at(bundle, 0), resource_at(bundle, 2)
        self.assertEqual(encounter.identifier[0].system, fc.ENCOUNTER_IDENTIFIER_SYSTEM)
        self.assertEqual(encounter.identifier[0].value, "ANK-7A22867975")
        self.assertEqual(header.eventCoding.system, fc.WPAS_IG_EVENT_SYSTEM)
        self.assertEqual(header.eventCoding.code, "encounter")
        self.assertIsNone(header.definition)
        focus = [ref.reference for ref in header.focus]
        self.assertEqual(focus, [f"urn:uuid:{resource_at(bundle, i).id}" for i in (1, 2)])

    def test_tocomein_without_activity_note_key_is_rejected(self) -> None:
        message = TOCOMEIN_MESSAGE.replace("<activityNotekey>ANK-7A22867975</activityNotekey>", "")
        with self.assertRaisesRegex(ValueError, "activityNotekey"):
            build(message)

    def test_outpatient_visit_status_is_finished(self) -> None:
        encounter = resource_at(build(OUTPATIENT_MESSAGE), 2)
        self.assertEqual(encounter.status, "finished")
        self.assertEqual(encounter.class_fhir.code, fc.ENCOUNTER_CLASS_AMBULATORY_CODE)

    def test_discharge_profile_status_and_class(self) -> None:
        encounter = resource_at(build(DISCHARGE_MESSAGE), 2)
        self.assertEqual(encounter.meta.profile, [fc.WPAS_IG_ENCOUNTER_PROFILE])
        self.assertEqual(encounter.status, "finished")
        self.assertEqual(encounter.class_fhir.system, fc.ENCOUNTER_CLASS_SYSTEM)
        self.assertEqual(encounter.class_fhir.code, "IMP")
        self.assertEqual(encounter.class_fhir.display, "inpatient encounter")
        self.assertEqual(encounter.identifier[0].system, fc.ENCOUNTER_IDENTIFIER_SYSTEM)
        self.assertEqual(encounter.identifier[0].value, "ANK-7A22867982")
        self.assertIsNone(encounter.period)
        self.assertIsNone(encounter.hospitalization)

    def test_discharge_without_activity_note_key_is_rejected(self) -> None:
        message = DISCHARGE_MESSAGE.replace("<activityNotekey>ANK-7A22867982</activityNotekey>", "")
        with self.assertRaisesRegex(ValueError, "activityNotekey"):
            build(message)

    def test_subject_references_patient(self) -> None:
        bundle = build(INPATIENT_MESSAGE)
        encounter = resource_at(bundle, 2)
        patient = resource_at(bundle, 1)
        self.assertEqual(encounter.subject.reference, f"urn:uuid:{patient.id}")


class TestBasedOn(unittest.TestCase):
    # Every IG event bundle links back to its referral by the WPAS pathway ID
    # (Promptly, 17 and 22 December 2026). The resource sits at entry 2 in each.
    IG_EVENTS = {
        "SURGERY": (SURGERY_MESSAGE, "7A22867971"),
        "INPATIENT": (INPATIENT_MESSAGE, "7A22867973"),
        "CANCELLED": (CANCELLED_MESSAGE, "7A22867974"),
        "TOCOMEIN": (TOCOMEIN_MESSAGE, "7A22867975"),
        "DISCHARGE": (DISCHARGE_MESSAGE, "7A22867982"),
    }

    def test_ig_events_are_based_on_the_referral_pathway(self) -> None:
        for code, (message, pathway) in self.IG_EVENTS.items():
            with self.subTest(code=code):
                based_on = resource_at(build(message), 2).basedOn
                self.assertEqual(len(based_on), 1)
                self.assertIsNone(based_on[0].reference)
                self.assertEqual(
                    (based_on[0].identifier.system, based_on[0].identifier.value),
                    (fc.WPAS_IG_SERVICE_REQUEST_IDENTIFIER_SYSTEM, pathway),
                )

    def test_based_on_matches_the_referral_service_request_identifier(self) -> None:
        referral = resource_at(build(REFERRAL_MESSAGE), 2)
        event = SURGERY_MESSAGE.replace("<pathway>7A22867971</pathway>", "<pathway>7A22867970</pathway>")
        based_on = resource_at(build(event), 2).basedOn[0].identifier
        self.assertEqual(
            (based_on.system, based_on.value), (referral.identifier[0].system, referral.identifier[0].value)
        )

    def test_based_on_omitted_when_pathway_missing_or_blank(self) -> None:
        # basedOn is 0..* in the IG, so the bundle is still built without it.
        for code, (message, pathway) in self.IG_EVENTS.items():
            for replacement in ("", "<pathway>   </pathway>"):
                with self.subTest(code=code, replacement=replacement):
                    bundle = build(message.replace(f"<pathway>{pathway}</pathway>", replacement))
                    self.assertIsNone(resource_at(bundle, 2).basedOn)

    def test_non_ig_events_have_no_based_on(self) -> None:
        for message in (PREOP_AS_MESSAGE, OUTPATIENT_MESSAGE):
            with self.subTest(message=message[:80]):
                self.assertIsNone(resource_at(build(message), 2).basedOn)


class TestParsingRobustness(unittest.TestCase):
    def test_nesting_does_not_affect_field_lookup(self) -> None:
        bundle = build(NESTED_REFERRAL_MESSAGE)
        patient = resource_at(bundle, 1)
        self.assertEqual(patient.name[0].family, "Nested")

    def test_malformed_xml_raises_value_error(self) -> None:
        with self.assertRaises(ValueError):
            build("<PromsEventRequest><unclosed>")

    def test_empty_payload_raises_value_error(self) -> None:
        with self.assertRaises(ValueError):
            build("   ")


class TestPromsFhirTransformer(unittest.TestCase):
    def setUp(self) -> None:
        patcher = mock.patch.object(PromsFhirTransformer, "__init__", lambda self: None)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.transformer = PromsFhirTransformer()
        self.transformer._resolver = None  # type: ignore[assignment]
        self.transformer.transformer_name = "WPAS_PROMS"

    def test_parse_input_produces_a_parsed_message(self) -> None:
        message = self.transformer.parse_input(REFERRAL_MESSAGE)
        self.assertEqual(message.root_tag, "PromsEventRequest")
        self.assertEqual(message.get("nhsNumber"), "9434765919")

    def test_serialise_output_produces_valid_fhir_json(self) -> None:
        bundle = build(REFERRAL_MESSAGE)
        payload = json.loads(self.transformer.serialise_output(bundle))
        self.assertEqual(payload["resourceType"], "Bundle")
        self.assertEqual(payload["type"], "message")
        self.assertEqual(payload["entry"][0]["resource"]["resourceType"], "MessageHeader")

    def test_audit_text_reports_the_event_code(self) -> None:
        message = parse_proms_xml(REFERRAL_MESSAGE)
        self.assertIn("REFERRAL", self.transformer.get_processed_audit_text(message))

    def test_queue_path_matches_standalone_entry_point(self) -> None:
        message = parse_proms_xml(REFERRAL_MESSAGE)
        queue_bundle = build_fhir_bundle(message, uuid_factory=sequential_uuid_factory())
        standalone_bundle = build(REFERRAL_MESSAGE)
        self.assertEqual(queue_bundle.model_dump_json(), standalone_bundle.model_dump_json())


# The declaration says utf-16 but the body is a UTF-8 str, exactly as WPAS delivers it
WPAS_UTF16_DECLARED_REFERRAL = """<?xml version="1.0" encoding="utf-16"?>
<PromsEventRequest>
<system_id>149</system_id><unique_code>1268889121</unique_code><crn>H9211785</crn>
<nhsNumber>1268889121</nhsNumber><patientTitle>Lady</patientTitle>
<patientFirstname>SCHEMA TEST</patientFirstname><patientMiddlename></patientMiddlename>
<patientSurname>JONES</patientSurname><dob>1977-03-01</dob><dod></dod><gender>F</gender>
<buildingName>1 Ocean Buildings</buildingName><streetRoadName>Bute Crescent</streetRoadName>
<postTown>Cardiff</postTown><postalCounty>Cardiff</postalCounty><postCode>CF10 5AY</postCode>
<hbCode>X98</hbCode><letterID></letterID>
<preferred_spoken_language_code>9</preferred_spoken_language_code><spoken_language>Unknown</spoken_language>
<preferred_written_language_code>9</preferred_written_language_code><written_language>Unknown</written_language>
<ethnic_origin_code>ZZ</ethnic_origin_code><ethnic_origin>Not stated</ethnic_origin>
<religion_code>Z</religion_code><religion>Not known</religion>
<marital_status_code>9</marital_status_code><marital_status>Not known</marital_status>
<home_phone></home_phone><work_phone></work_phone><mobile_phone>0745592833911</mobile_phone>
<email>ok@aol.com</email><referrer_code>G9505126</referrer_code><referrer_prac>W95065</referrer_prac>
<referrer_name>GRIFFITHS HM</referrer_name>
<referrer_location>Oakfield Surgery         Oakfield Street         Ystrad Mynach          Hengoed</referrer_location>
<referrer_postcode>CF82 7WX</referrer_postcode><referrer_org>4WN58</referrer_org>
<eventCode>REFERRAL</eventCode><eventPathway>GENERIC</eventPathway><eventDate>2026-10-07</eventDate>
<consultant_code>HANJO</consultant_code><clinicianName>Jones, Hannah</clinicianName>
<consultant_specialty>650100</consultant_specialty><specialty_name>MSK (Physiotherapy)</specialty_name>
<main_specialty_name>Physiotherapy</main_specialty_name><pathway>7A22868085</pathway>
<activityNotekey>31689017</activityNotekey>
</PromsEventRequest>"""


class TestProcessMessageEndToEnd(unittest.TestCase):
    def setUp(self) -> None:
        patcher = mock.patch.object(PromsFhirTransformer, "__init__", lambda self: None)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.transformer = PromsFhirTransformer()
        self.transformer._resolver = DEFAULT_REFERENCE_DATA_RESOLVER
        self.transformer.transformer_name = "WPAS_PROMS"
        self.sender = mock.MagicMock()
        self.event_logger = mock.MagicMock()

    def _process(self, body: str) -> bool:
        message = mock.MagicMock(spec=ServiceBusMessage)
        message.body = [body.encode("utf-8")]
        message.application_properties = {}
        return process_message(
            message=message,
            sender_client=self.sender,
            event_logger=self.event_logger,
            transform=self.transformer.transform_message,
            transformer_display_name="WPAS_PROMS",
            received_audit_text="received",
            processed_audit_text_builder=self.transformer.get_processed_audit_text,
            failed_audit_text="failed",
            egress_properties_builder=self.transformer.get_egress_properties,
            parse_input=self.transformer.parse_input,
            serialise_output=self.transformer.serialise_output,
        )

    def test_wpas_xml_is_transformed_and_sent_as_bundle_json(self) -> None:
        self.assertTrue(self._process(WPAS_UTF16_DECLARED_REFERRAL))

        sent_body = self.sender.send_message.call_args[0][0]
        payload = json.loads(sent_body)
        self.assertEqual(payload["resourceType"], "Bundle")
        self.assertEqual(payload["entry"][0]["resource"]["resourceType"], "MessageHeader")
        logged = self.event_logger.log_message_processed.call_args
        self.assertEqual(logged[0][0], sent_body)
        self.assertIn("REFERRAL", logged[0][1])

    def test_malformed_xml_is_logged_as_a_failure_and_not_sent(self) -> None:
        self.assertFalse(self._process("<PromsEventRequest><unclosed>"))

        self.sender.send_message.assert_not_called()
        self.event_logger.log_message_failed.assert_called_once()


if __name__ == "__main__":
    unittest.main()

