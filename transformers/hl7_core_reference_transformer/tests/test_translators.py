"""Tests for WRDSCodeTranslator and LookupServiceCodeTranslator."""
from __future__ import annotations

import unittest
from unittest.mock import MagicMock

from lookup_client_lib import LookupBackendError, LookupNotFoundError

from hl7_core_reference_transformer.translators import (
    LookupServiceCodeTranslator,
    WRDSCodeTranslator,
)


class TestWRDSCodeTranslator(unittest.TestCase):
    def test_calls_get_result_set_once_and_maps_each_field(self) -> None:
        wrds_service = MagicMock()
        wrds_service.get_result_set.return_value = [
            {"FromCode": "1", "Type": "Sex", "ToCode": "M"},
            {"FromCode": "Mr.", "Type": "Title", "ToCode": "Mr"},
        ]
        wrds_service.get_to_code.side_effect = lambda rows, from_code, reference_type: next(
            (row["ToCode"] for row in rows if row["FromCode"] == from_code and row["Type"] == reference_type),
            "",
        )

        translator = WRDSCodeTranslator(wrds_service, "FioranoCodeTranslation")
        result = translator.translate_fields(
            {"pid_8": ("Sex", "1"), "pid_5.pid_5_5": ("Title", "Mr.")},
            from_system="349",
            to_system="100",
        )

        wrds_service.get_result_set.assert_called_once_with(
            lookup_table_name="FioranoCodeTranslation",
            attributes=[("FromSystem", "349"), ("ToSystem", "100")],
            attributes_to_retrieve=["FromCode", "type", "ToCode"],
            exact_match=True,
        )
        self.assertEqual(result, {"pid_8": "M", "pid_5.pid_5_5": "Mr"})


class TestLookupServiceCodeTranslator(unittest.TestCase):
    def test_translates_fields_using_positional_keys(self) -> None:
        lookup_client = MagicMock()
        lookup_client.get.side_effect = ["M", "Dr"]

        translator = LookupServiceCodeTranslator(lookup_client, "wds_to_cdr_codes")
        result = translator.translate_fields(
            {"pid_8": ("Sex", "M"), "pid_5.pid_5_5": ("Title", "DOCTOR")},
            from_system="129",
            to_system="100",
        )

        self.assertEqual(result, {"pid_8": "M", "pid_5.pid_5_5": "Dr"})
        self.assertEqual(lookup_client.get.call_count, 2)
        lookup_client.get.assert_any_call("wds_to_cdr_codes", ("Sex", "M"))
        lookup_client.get.assert_any_call("wds_to_cdr_codes", ("Title", "DOCTOR"))

    def test_key_not_found_returns_empty_string_matching_wrds_parity(self) -> None:
        lookup_client = MagicMock()
        lookup_client.get.side_effect = [
            "M",
            LookupNotFoundError("not found", table="wds_to_cdr_codes", error_code="key_not_found"),
        ]

        translator = LookupServiceCodeTranslator(lookup_client, "wds_to_cdr_codes")
        result = translator.translate_fields(
            {"pid_8": ("Sex", "M"), "pid_5.pid_5_5": ("Title", "UNKNOWN_TITLE")},
            from_system="129",
            to_system="100",
        )

        self.assertEqual(result, {"pid_8": "M", "pid_5.pid_5_5": ""})

    def test_explicit_blank_value_from_lookup_service_returns_empty_string(self) -> None:
        lookup_client = MagicMock()
        lookup_client.get.return_value = ""

        translator = LookupServiceCodeTranslator(lookup_client, "wds_to_cdr_codes")
        result = translator.translate_fields(
            {"pid_5.pid_5_5": ("Title", "Not Known")},
            from_system="129",
            to_system="100",
        )

        self.assertEqual(result, {"pid_5.pid_5_5": ""})

    def test_table_not_found_raises(self) -> None:
        lookup_client = MagicMock()
        lookup_client.get.side_effect = LookupNotFoundError(
            "missing table", table="missing_table", error_code="table_not_found"
        )

        translator = LookupServiceCodeTranslator(lookup_client, "missing_table")
        with self.assertRaises(LookupNotFoundError):
            translator.translate_fields(
                {"pid_8": ("Sex", "M")},
                from_system="349",
                to_system="100",
            )

    def test_unclassified_not_found_raises(self) -> None:
        lookup_client = MagicMock()
        lookup_client.get.side_effect = LookupNotFoundError(
            "not found", table="risp_to_mpi_codes", error_code=None
        )

        translator = LookupServiceCodeTranslator(lookup_client, "risp_to_mpi_codes")
        with self.assertRaises(LookupNotFoundError):
            translator.translate_fields(
                {"pid_8": ("Sex", "M")},
                from_system="349",
                to_system="100",
            )

    def test_backend_error_propagates(self) -> None:
        lookup_client = MagicMock()
        lookup_client.get.side_effect = LookupBackendError("service unavailable", status_code=503)

        translator = LookupServiceCodeTranslator(lookup_client, "risp_to_mpi_codes")
        with self.assertRaises(LookupBackendError):
            translator.translate_fields(
                {"pid_8": ("Sex", "M")},
                from_system="349",
                to_system="100",
            )


if __name__ == "__main__":
    unittest.main()
