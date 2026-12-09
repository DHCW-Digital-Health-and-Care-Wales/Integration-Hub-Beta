"""Drift guard: PromsLens' hand-written reverse mapper must stay in step with the real transformer.

Every WPAS fixture from the transformer's own test suite is pushed through
XML -> (real transformer) -> FHIR -> (reverse mapper) -> XML -> (real transformer) -> FHIR,
and also compared field-by-field against the original XML. When the transformer's mapping
changes and reverse_mapper.py / compare_engine.py are not updated, these tests fail and
name the affected fixture, instead of a tester discovering the drift in the GUI.
"""
from __future__ import annotations

import importlib.util
import logging
import unittest
from pathlib import Path
from types import ModuleType

from promslens.compare_engine import compare_xml_and_fhir
from promslens.reverse_mapper import reverse_map_fhir_bundle
from promslens.round_trip import transform_xml_to_fhir, verify_round_trip

_FIXTURES = (
    Path(__file__).resolve().parents[3] / "transformers" / "xml_fhir_proms_transformer" / "tests" / "wpas_messages.py"
)
# Fixtures the transformer deliberately rejects (covered by the transformer's own tests).
_NOT_ROUTABLE = {"UNROUTABLE_MESSAGE"}


def _load_fixtures() -> ModuleType:
    spec = importlib.util.spec_from_file_location("proms_wpas_fixtures", _FIXTURES)
    if spec is None or spec.loader is None:
        raise ImportError(f"Cannot load transformer fixtures from {_FIXTURES}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _routable_messages() -> dict[str, str]:
    module = _load_fixtures()
    return {
        name: getattr(module, name)
        for name in sorted(dir(module))
        if name.endswith("_MESSAGE") and name not in _NOT_ROUTABLE
    }


class TestTransformerDrift(unittest.TestCase):
    messages: dict[str, str]

    @classmethod
    def setUpClass(cls) -> None:
        logging.disable(logging.CRITICAL)  # transformer logs omitted-entry info for sparse fixtures
        cls.messages = _routable_messages()

    @classmethod
    def tearDownClass(cls) -> None:
        logging.disable(logging.NOTSET)

    def test_fixtures_were_found(self) -> None:
        self.assertGreater(len(self.messages), 10)

    def test_reverse_mapped_xml_reproduces_transformer_output(self) -> None:
        for name, xml in self.messages.items():
            with self.subTest(fixture=name):
                forward = transform_xml_to_fhir(xml)
                self.assertIsNone(forward.error)
                reversed_res = reverse_map_fhir_bundle(forward.fhir_json)
                rt = verify_round_trip(forward.fhir_json, reversed_res.xml_text)
                self.assertIsNone(rt.error)
                self.assertTrue(rt.matches, "reverse_mapper drift:\n" + "\n".join(rt.diff_lines[:40]))

    def test_compare_reports_no_mismatches_against_original_xml(self) -> None:
        for name, xml in self.messages.items():
            with self.subTest(fixture=name):
                forward = transform_xml_to_fhir(xml)
                result = compare_xml_and_fhir(forward.fhir_json, xml)
                mismatches = [link for link in result.links if link.confidence == "mismatch"]
                self.assertEqual(mismatches, [], "compare_engine drift")


if __name__ == "__main__":
    unittest.main()
