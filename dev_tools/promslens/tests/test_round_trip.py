"""Unit tests for promslens.round_trip against xml_fhir_proms_transformer."""
from __future__ import annotations

import builtins
import unittest
from typing import Any
from unittest import mock

from promslens.reverse_mapper import reverse_map_fhir_bundle
from promslens.round_trip import verify_round_trip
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


if __name__ == "__main__":
    unittest.main()
