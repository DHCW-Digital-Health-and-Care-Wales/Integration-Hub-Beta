"""Unit tests for promslens.compare_engine."""
from __future__ import annotations

import json
import unittest

from promslens.compare_engine import compare_xml_and_fhir
from promslens.models import FieldLink
from promslens.ui.main_window import SAMPLE_REFERRAL_JSON


class TestCompareEngine(unittest.TestCase):
    """Tests for Compare Mode aligning real WPAS XML against FHIR JSON."""

    def test_compare_matching_xml_with_aliases_and_unmapped(self) -> None:
        real_xml = """<?xml version="1.0" encoding="UTF-8"?>
<PromsEventRequest>
  <systemId>149</systemId>
  <eventCode>REFERRAL</eventCode>
  <nhsNumber>9434765919</nhsNumber>
  <crn>SB0099887</crn>
  <surname>Bevan</surname>
  <forename>Aneurin</forename>
  <dateOfBirth>1897-11-15</dateOfBirth>
  <gender>1</gender>
  <postcode>NP22 3AA</postcode>
  <eventPathway>ORTHO</eventPathway>
  <pathway>7A22867970</pathway>
  <eventDate>2024-06-12</eventDate>
  <consultant_code>HANJO</consultant_code>
  <consultant_name>Jones, Hannah</consultant_name>
  <extraUnmappedField>WPAS-INTERNAL</extraUnmappedField>
</PromsEventRequest>"""

        result = compare_xml_and_fhir(SAMPLE_REFERRAL_JSON, real_xml)
        self.assertEqual(result.mode, "compare")

        mismatches = [lnk for lnk in result.links if lnk.confidence == "mismatch"]
        self.assertEqual(mismatches, [])

        # Aliased fields should resolve to their real XML tag names
        surname_links = [lnk for lnk in result.links if lnk.xml_tag == "surname"]
        self.assertEqual(len(surname_links), 1)
        self.assertEqual(surname_links[0].confidence, "exact")

        # Extra XML tag should be flagged as unmapped
        unmapped = [lnk for lnk in result.links if lnk.confidence == "unmapped"]
        self.assertEqual([u.xml_tag for u in unmapped], ["extraUnmappedField"])

    def test_compare_detects_value_mismatch(self) -> None:
        mismatched_xml = """<PromsEventRequest>
  <systemId>149</systemId>
  <eventType>REFERRAL</eventType>
  <nhsNumber>9999999999</nhsNumber>
  <patientSurname>Different</patientSurname>
</PromsEventRequest>"""

        result = compare_xml_and_fhir(SAMPLE_REFERRAL_JSON, mismatched_xml)
        mismatches = {lnk.xml_tag for lnk in result.links if lnk.confidence == "mismatch"}
        self.assertIn("nhsNumber", mismatches)
        self.assertIn("patientSurname", mismatches)

    def test_invalid_xml_raises_value_error(self) -> None:
        with self.assertRaises(ValueError):
            compare_xml_and_fhir(SAMPLE_REFERRAL_JSON, "<PromsEventRequest><unclosed>")

    @staticmethod
    def _bundle_with_given(given: str) -> str:
        bundle = json.loads(SAMPLE_REFERRAL_JSON)
        for entry in bundle["entry"]:
            if entry["resource"]["resourceType"] == "Patient":
                entry["resource"]["name"][0]["given"] = [given]
        return json.dumps(bundle)

    def _name_links(self, given: str, name_xml: str) -> list[FieldLink]:
        xml = f"<PromsEventRequest>{name_xml}<patientSurname>Bevan</patientSurname></PromsEventRequest>"
        result = compare_xml_and_fhir(self._bundle_with_given(given), xml)
        return [lnk for lnk in result.links if lnk.fhir_label.startswith("Patient.name[0].given")]

    def test_multi_word_first_name_plus_middle_name_is_not_a_mismatch(self) -> None:
        # The transformer space-joins first + middle, so the split point can't be recovered from FHIR.
        links = self._name_links(
            "SCHEMA TEST MIDDLE",
            "<patientFirstname>SCHEMA TEST</patientFirstname><patientMiddlename>MIDDLE</patientMiddlename>",
        )
        self.assertEqual(len(links), 2)
        self.assertTrue(all(lnk.confidence == "exact" for lnk in links), [lnk.note for lnk in links])

    def test_multi_word_first_name_without_middle_name_tag_is_not_a_mismatch(self) -> None:
        links = self._name_links("MARY ANN", "<patientFirstname>MARY ANN</patientFirstname>")
        self.assertTrue(links)
        self.assertTrue(all(lnk.confidence == "exact" for lnk in links), [lnk.note for lnk in links])

    def test_genuine_name_difference_is_still_a_mismatch(self) -> None:
        links = self._name_links(
            "SCHEMA TEST MIDDLE",
            "<patientFirstname>SCHEMA</patientFirstname><patientMiddlename>OTHER</patientMiddlename>",
        )
        self.assertTrue(any(lnk.confidence == "mismatch" for lnk in links))


if __name__ == "__main__":
    unittest.main()
