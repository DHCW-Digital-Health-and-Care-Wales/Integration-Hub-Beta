"""Unit tests for promslens.round_trip against xml_fhir_proms_transformer."""
from __future__ import annotations

import builtins
import json
import unittest
from typing import Any
from unittest import mock

from promslens.reverse_mapper import reverse_map_fhir_bundle
from promslens.round_trip import is_wpas_xml_empty, transform_xml_to_fhir, verify_round_trip
from promslens.ui.main_window import SAMPLE_REFERRAL_JSON


class TestRoundTrip(unittest.TestCase):
    """Tests for Round-Trip Verify using the real xml_fhir_proms_transformer."""

    def test_sample_referral_round_trips_cleanly(self) -> None:
        reversed_res = reverse_map_fhir_bundle(SAMPLE_REFERRAL_JSON)
        rt = verify_round_trip(reversed_res.pretty_json, reversed_res.xml_text)

        self.assertIsNone(rt.error, f"Unexpected round-trip error: {rt.error}")
        self.assertTrue(rt.matches, f"Round-trip diff:\n{''.join(rt.diff_lines)}")
        self.assertEqual(len(rt.diff_lines), 0)

    def test_tampered_xml_reports_diff(self) -> None:
        reversed_res = reverse_map_fhir_bundle(SAMPLE_REFERRAL_JSON)
        tampered_xml = reversed_res.xml_text.replace("9434765919", "1111111111")
        rt = verify_round_trip(reversed_res.pretty_json, tampered_xml)

        self.assertIsNone(rt.error)
        self.assertFalse(rt.matches)
        self.assertGreater(len(rt.diff_lines), 0)
        self.assertIn("1111111111", "".join(rt.diff_lines))

    def test_transformer_load_failure_is_reported_not_raised(self) -> None:
        # Frozen exe regression: hl7apy raised FileNotFoundError (not ImportError) at import time.
        reversed_res = reverse_map_fhir_bundle(SAMPLE_REFERRAL_JSON)
        real_import = builtins.__import__

        def _failing_import(name: str, *args: Any, **kwargs: Any) -> Any:
            if name.startswith("xml_fhir_proms_transformer"):
                raise FileNotFoundError("hl7apy folder missing")
            return real_import(name, *args, **kwargs)

        with mock.patch("builtins.__import__", side_effect=_failing_import):
            rt = verify_round_trip(reversed_res.pretty_json, reversed_res.xml_text)

        self.assertFalse(rt.matches)
        self.assertIsNotNone(rt.error)
        self.assertIn("FileNotFoundError", rt.error or "")

    def test_forward_transform_produces_bundle_from_xml(self) -> None:
        xml_text = reverse_map_fhir_bundle(SAMPLE_REFERRAL_JSON).xml_text
        result = transform_xml_to_fhir(xml_text)

        self.assertIsNone(result.error)
        self.assertEqual(json.loads(result.fhir_json)["resourceType"], "Bundle")
        self.assertIn("9434765919", result.fhir_json)

    def test_forward_transform_reports_empty_and_invalid_xml(self) -> None:
        placeholder = '<?xml version="1.0" encoding="UTF-8"?>\n<!-- hint -->\n<PromsEventRequest />\n'
        cases = {
            "": "No WPAS XML found",
            "   ": "No WPAS XML found",
            '<?xml version="1.0" encoding="UTF-8"?>\n': "No WPAS XML found",
            placeholder: "has no data",
            "<PromsEventRequest><a>": "not contain valid XML",
            "<PromsEventRequest><x>1</x></PromsEventRequest>": "Not a recognised WPAS event type",
        }
        for xml_text, expected in cases.items():
            with self.subTest(xml=xml_text):
                result = transform_xml_to_fhir(xml_text)
                self.assertEqual(result.fhir_json, "")
                self.assertIn(expected, result.error or "")

    def test_is_wpas_xml_empty(self) -> None:
        empty = ["", '<?xml version="1.0"?>\n<!-- note -->\n', "<PromsEventRequest />"]
        not_empty = ["<PromsEventRequest><a>", "<PromsEventRequest><x>1</x></PromsEventRequest>"]
        for xml_text in empty:
            with self.subTest(xml=xml_text):
                self.assertTrue(is_wpas_xml_empty(xml_text))
        for xml_text in not_empty:
            with self.subTest(xml=xml_text):
                self.assertFalse(is_wpas_xml_empty(xml_text))


if __name__ == "__main__":
    unittest.main()
