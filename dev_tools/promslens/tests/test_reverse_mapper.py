"""Unit tests for promslens.reverse_mapper and promslens.formats."""
from __future__ import annotations

import json
import unittest

from promslens.formats import parse_fhir_json
from promslens.reverse_mapper import reverse_map_fhir_bundle
from promslens.ui.main_window import SAMPLE_REFERRAL_JSON


class TestReverseMapper(unittest.TestCase):
    """Tests for FHIR R4 Bundle -> WPAS XML reverse mapping."""

    def test_sample_referral_bundle(self) -> None:
        result = reverse_map_fhir_bundle(SAMPLE_REFERRAL_JSON)

        self.assertEqual(result.mode, "reverse")
        self.assertEqual(result.summary.event_code, "REFERRAL")
        self.assertEqual(result.summary.system_id, "149")
        self.assertEqual(result.summary.health_board_name, "Hywel Dda University Health Board")
        self.assertEqual(result.summary.nhs_number, "9434765919")
        self.assertEqual(result.summary.crn, "SB0099887")
        self.assertEqual(result.summary.pathway, "ORTHO / 7A22867970")
        self.assertEqual(result.summary.event_date, "2024-06-12")
        self.assertEqual(result.summary.resource_count, 6)

        # Verify reconstructed XML contains the expected WPAS tags
        self.assertIn("<system_id>149</system_id>", result.xml_text)
        self.assertIn("<eventCode>REFERRAL</eventCode>", result.xml_text)
        self.assertIn("<nhsNumber>9434765919</nhsNumber>", result.xml_text)
        self.assertIn("<crn>SB0099887</crn>", result.xml_text)
        self.assertIn("<patientSurname>Bevan</patientSurname>", result.xml_text)
        self.assertIn("<patientFirstname>Aneurin</patientFirstname>", result.xml_text)
        self.assertIn("<dob>1897-11-15</dob>", result.xml_text)
        self.assertIn("<gender>M</gender>", result.xml_text)
        self.assertIn("<postCode>NP22 3AA</postCode>", result.xml_text)
        self.assertIn("<eventPathway>ORTHO</eventPathway>", result.xml_text)
        self.assertIn("<pathway>7A22867970</pathway>", result.xml_text)
        self.assertIn("<consultant_code>HANJO</consultant_code>", result.xml_text)
        self.assertIn("<clinicianName>Jones, Hannah</clinicianName>", result.xml_text)

        # Verify line spans point to real lines in both panes
        xml_lines = result.xml_text.splitlines()
        json_lines = result.pretty_json.splitlines()
        nhs_links = [lnk for lnk in result.links if lnk.xml_tag == "nhsNumber"]
        self.assertEqual(len(nhs_links), 1)
        self.assertIsNotNone(nhs_links[0].xml_span)
        self.assertIsNotNone(nhs_links[0].fhir_span)
        assert nhs_links[0].xml_span is not None
        assert nhs_links[0].fhir_span is not None
        self.assertIn("9434765919", xml_lines[nhs_links[0].xml_span.start_line - 1])
        fhir_block = "\n".join(json_lines[nhs_links[0].fhir_span.start_line - 1 : nhs_links[0].fhir_span.end_line])
        self.assertIn("9434765919", fhir_block)

    def test_log_escaped_json_parses(self) -> None:
        # Simulate a JSON string copied from logs with outer quotes and escaped inner quotes
        escaped = json.dumps(SAMPLE_REFERRAL_JSON)
        parsed = parse_fhir_json(escaped)
        self.assertEqual(parsed["resourceType"], "Bundle")

    def test_surgery_bundle_with_location_and_inferred_fields(self) -> None:
        bundle = {
            "resourceType": "Bundle",
            "type": "message",
            "entry": [
                {
                    "fullUrl": "urn:uuid:11111111-1111-1111-1111-111111111111",
                    "resource": {
                        "resourceType": "MessageHeader",
                        "eventCoding": {"code": "procedure"},
                        "source": {
                            "name": "Swansea Bay University Health Board",
                            "endpoint": "https://fhir.nhs.uk/source-system/wpas/108",
                        },
                    },
                },
                {
                    "fullUrl": "urn:uuid:22222222-2222-2222-2222-222222222222",
                    "resource": {
                        "resourceType": "Patient",
                        "identifier": [
                            {"system": "https://fhir.nhs.uk/Id/nhs-number", "value": "1234567890"},
                            {"system": "https://fhir.sbuhb.nhs.wales/Id/pas-identifier", "value": "CRN123"},
                        ],
                        "name": [{"family": "Smith", "given": ["Jane Marie"], "prefix": ["Mrs"]}],
                        "gender": "female",
                        "birthDate": "1980-03-22",
                        "address": [{"line": ["Flat 4, 12 High Street"], "postalCode": "SA1 1AA"}],
                    },
                },
                {
                    "fullUrl": "urn:uuid:33333333-3333-3333-3333-333333333333",
                    "resource": {
                        "resourceType": "Procedure",
                        "identifier": [{"value": "31689171"}],
                        "code": {"coding": [{"code": "KNEE"}]},
                    },
                },
                {
                    "fullUrl": "urn:uuid:44444444-4444-4444-4444-444444444444",
                    "resource": {
                        "resourceType": "Location",
                        "identifier": [{"value": "7A3C1"}],
                        "name": "Morriston Hospital",
                        "address": {"text": "Heol Maes Eglwys, SA6 6NL", "postalCode": "SA6 6NL"},
                    },
                },
            ],
        }
        result = reverse_map_fhir_bundle(json.dumps(bundle))
        self.assertEqual(result.summary.event_code, "SURGERY")
        self.assertIn("<eventCode>SURGERY</eventCode>", result.xml_text)
        self.assertIn("<activityNotekey>31689171</activityNotekey>", result.xml_text)
        self.assertIn("<eventPathway>KNEE</eventPathway>", result.xml_text)
        self.assertIn("<patientFirstname>Jane</patientFirstname>", result.xml_text)
        self.assertIn("<patientMiddlename>Marie</patientMiddlename>", result.xml_text)
        self.assertIn("<buildingName>Flat 4</buildingName>", result.xml_text)
        self.assertIn("<streetRoadName>12 High Street</streetRoadName>", result.xml_text)
        self.assertIn("<referrer_prac>7A3C1</referrer_prac>", result.xml_text)
        self.assertIn("<referrer_location>Heol Maes Eglwys</referrer_location>", result.xml_text)
        self.assertIn("<referrer_postcode>SA6 6NL</referrer_postcode>", result.xml_text)

        # Inferred confidence on split fields
        mid_links = [lnk for lnk in result.links if lnk.xml_tag == "patientMiddlename"]
        self.assertEqual(len(mid_links), 1)
        self.assertEqual(mid_links[0].confidence, "inferred")

    def test_ig_encounter_event_resolved_from_encounter_class_and_status(self) -> None:
        def bundle(class_code: str, status: str) -> str:
            return json.dumps(
                {
                    "resourceType": "Bundle",
                    "type": "message",
                    "entry": [
                        {"resource": {"resourceType": "MessageHeader", "eventCoding": {"code": "encounter"}}},
                        {
                            "resource": {
                                "resourceType": "Encounter",
                                "identifier": [{"value": "ANK-1"}],
                                "status": status,
                                "class": {"code": class_code},
                            }
                        },
                    ],
                }
            )

        inpatient = reverse_map_fhir_bundle(bundle("IMP", "in-progress"))
        self.assertEqual(inpatient.summary.event_code, "INPATIENT")
        self.assertIn("<activityNotekey>ANK-1</activityNotekey>", inpatient.xml_text)
        self.assertEqual(reverse_map_fhir_bundle(bundle("PRENC", "planned")).summary.event_code, "TOCOMEIN")
        self.assertEqual(reverse_map_fhir_bundle(bundle("IMP", "finished")).summary.event_code, "DISCHARGE")
        # Combinations not yet migrated to the IG fall back to the upper-cased IG code.
        self.assertEqual(reverse_map_fhir_bundle(bundle("AMB", "finished")).summary.event_code, "ENCOUNTER")

    def test_ig_appointment_event_resolved_from_status_and_accepted_not_confirm_appt(self) -> None:
        def bundle(status: str) -> str:
            return json.dumps(
                {
                    "resourceType": "Bundle",
                    "type": "message",
                    "entry": [
                        {"resource": {"resourceType": "MessageHeader", "eventCoding": {"code": "appointment"}}},
                        {
                            "resource": {
                                "resourceType": "Appointment",
                                "meta": {
                                    "profile": [
                                        "https://wpas-integration-ig.tools.labs.promptly.health"
                                        "/StructureDefinition/wpas-appointment"
                                    ]
                                },
                                "status": status,
                                "participant": [{"actor": {"type": "Patient"}, "status": "accepted"}],
                            }
                        },
                    ],
                }
            )

        cancelled = reverse_map_fhir_bundle(bundle("cancelled"))
        self.assertEqual(cancelled.summary.event_code, "CANCELLED")
        # "accepted" is hardcoded for IG bundles, so it must not invent <CONFIRM_APPT>.
        self.assertNotIn("CONFIRM_APPT", cancelled.xml_text)
        self.assertEqual(reverse_map_fhir_bundle(bundle("booked")).summary.event_code, "APPOINTMENT")

    def test_invalid_json_raises_value_error(self) -> None:
        with self.assertRaises(ValueError):
            reverse_map_fhir_bundle("{not valid json")

    def test_non_bundle_raises_value_error(self) -> None:
        with self.assertRaises(ValueError):
            reverse_map_fhir_bundle(json.dumps({"resourceType": "Patient"}))


if __name__ == "__main__":
    unittest.main()
