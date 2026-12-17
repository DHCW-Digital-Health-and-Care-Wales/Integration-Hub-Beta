"""Tests for CoreReferenceTransformer — message-type filter and WRDS/lookup_service wiring."""
from __future__ import annotations

import os
import unittest
from unittest.mock import MagicMock, patch

from hl7apy.parser import parse_message

from hl7_core_reference_transformer.app_config import (
    CODE_TRANSLATION_SOURCE_LOOKUP,
    FlowConfig,
    LookupServiceConfig,
    WRDSConfig,
)
from hl7_core_reference_transformer.core_reference_transformer import CoreReferenceTransformer
from hl7_core_reference_transformer.translators import (
    LookupServiceCodeTranslator,
    WRDSCodeTranslator,
)
from tests.messages import A04_NOT_IN_SCOPE, A28_ALL_FIELDS_POPULATED, A40_SEX_HL7_NULL

_WRDS_CONFIG = WRDSConfig(
    endpoint_url="https://example.test/wrdssoapservice",
    timeout_seconds=30,
    client_cert_path=None,
    lookup_table_name="FioranoCodeTranslation",
)

_DEFAULT_FLOW_CONFIG = FlowConfig()


class TestCoreReferenceTransformer(unittest.TestCase):
    @patch("hl7_core_reference_transformer.core_reference_transformer.WRDSService")
    def test_in_scope_message_delegates_to_mapper(self, mock_wrds_service_cls: MagicMock) -> None:
        transformer = CoreReferenceTransformer(wrds_config=_WRDS_CONFIG, flow_config=_DEFAULT_FLOW_CONFIG)
        message = parse_message(A28_ALL_FIELDS_POPULATED)

        with patch(
            "hl7_core_reference_transformer.core_reference_transformer.apply_core_reference_mapping"
        ) as mock_apply:
            mock_apply.return_value = message

            result = transformer.transform_message(message)

            mock_apply.assert_called_once_with(
                message,
                transformer._translator,
                target_receiving_app=None,
                target_receiving_facility=None,
                override_from_system=None,
                override_to_system=None,
                supported_reference_types=None,
            )
            self.assertIsInstance(transformer._translator, WRDSCodeTranslator)
            self.assertIs(result, message)

    @patch("hl7_core_reference_transformer.core_reference_transformer.WRDSService")
    def test_out_of_scope_message_passes_through_unchanged(self, mock_wrds_service_cls: MagicMock) -> None:
        transformer = CoreReferenceTransformer(wrds_config=_WRDS_CONFIG, flow_config=_DEFAULT_FLOW_CONFIG)
        message = parse_message(A04_NOT_IN_SCOPE)

        with patch(
            "hl7_core_reference_transformer.core_reference_transformer.apply_core_reference_mapping"
        ) as mock_apply:
            result = transformer.transform_message(message)

            mock_apply.assert_not_called()
            self.assertIs(result, message)

    @patch("hl7_core_reference_transformer.core_reference_transformer.WRDSService")
    def test_custom_flow_config_filters_a40_and_passes_cdr_overrides(
        self, mock_wrds_service_cls: MagicMock
    ) -> None:
        cdr_flow_config = FlowConfig(
            target_receiving_app="370",
            target_receiving_facility="370",
            supported_trigger_events=frozenset({"A28", "A31"}),
            wrds_from_system="129",
            wrds_to_system="100",
            supported_reference_types=frozenset({"Sex", "Title"}),
        )
        transformer = CoreReferenceTransformer(wrds_config=_WRDS_CONFIG, flow_config=cdr_flow_config)
        a40_message = parse_message(A40_SEX_HL7_NULL)
        a28_message = parse_message(A28_ALL_FIELDS_POPULATED)

        with patch(
            "hl7_core_reference_transformer.core_reference_transformer.apply_core_reference_mapping"
        ) as mock_apply:
            mock_apply.return_value = a28_message

            transformer.transform_message(a40_message)
            mock_apply.assert_not_called()

            transformer.transform_message(a28_message)
            mock_apply.assert_called_once_with(
                a28_message,
                transformer._translator,
                target_receiving_app="370",
                target_receiving_facility="370",
                override_from_system="129",
                override_to_system="100",
                supported_reference_types=frozenset({"Sex", "Title"}),
            )

    @patch("hl7_core_reference_transformer.core_reference_transformer.WRDSService")
    def test_wrds_service_constructed_from_config(self, mock_wrds_service_cls: MagicMock) -> None:
        CoreReferenceTransformer(wrds_config=_WRDS_CONFIG)

        mock_wrds_service_cls.assert_called_once_with(
            endpoint_url="https://example.test/wrdssoapservice",
            timeout_seconds=30,
            client_cert_path=None,
        )

    @patch("hl7_core_reference_transformer.core_reference_transformer.WRDSService")
    def test_transformer_name_is_core_reference(self, mock_wrds_service_cls: MagicMock) -> None:
        transformer = CoreReferenceTransformer(wrds_config=_WRDS_CONFIG)

        self.assertEqual(transformer.transformer_name, "CoreReference")

    @patch("hl7_core_reference_transformer.core_reference_transformer.LookupClient.from_env")
    @patch("hl7_core_reference_transformer.core_reference_transformer.WRDSService")
    def test_lookup_source_wires_lookup_translator_without_wrds_endpoint(
        self,
        mock_wrds_service_cls: MagicMock,
        mock_lookup_from_env: MagicMock,
    ) -> None:
        mock_client = MagicMock()
        mock_lookup_from_env.return_value = mock_client
        env = {
            "CODE_TRANSLATION_SOURCE": CODE_TRANSLATION_SOURCE_LOOKUP,
            "LOOKUP_SERVICE_URL": "http://lookup-service:8080",
            "LOOKUP_TABLE_NAME": "wds_to_cdr_codes",
            "TARGET_RECEIVING_APP": "370",
            "TARGET_RECEIVING_FACILITY": "370",
            "SUPPORTED_TRIGGER_EVENTS": "A28,A31",
            "SUPPORTED_REFERENCE_TYPES": "Sex,Title",
        }
        with patch.dict(os.environ, env, clear=False):
            os.environ.pop("WRDS_ENDPOINT_URL", None)
            transformer = CoreReferenceTransformer()

        mock_wrds_service_cls.assert_not_called()
        mock_lookup_from_env.assert_called_once_with()
        self.assertIsInstance(transformer._translator, LookupServiceCodeTranslator)
        self.assertEqual(transformer._lookup_config, LookupServiceConfig(table_name="wds_to_cdr_codes"))
        self.assertEqual(transformer._flow_config.supported_reference_types, frozenset({"Sex", "Title"}))

    def test_lookup_source_with_injected_client_translates_message(self) -> None:
        mock_client = MagicMock()
        mock_client.get.side_effect = lambda table, key: {
            ("Sex", "1"): "M",
            ("Title", "Mr."): "Mr",
        }[key]
        cdr_flow_config = FlowConfig(
            target_receiving_app="370",
            target_receiving_facility="370",
            supported_trigger_events=frozenset({"A28", "A31"}),
            supported_reference_types=frozenset({"Sex", "Title"}),
        )
        transformer = CoreReferenceTransformer(
            flow_config=cdr_flow_config,
            lookup_config=LookupServiceConfig(table_name="wds_to_cdr_codes"),
            lookup_client=mock_client,
        )
        message = parse_message(A28_ALL_FIELDS_POPULATED)

        result = transformer.transform_message(message)

        self.assertEqual(result.pid.pid_8.value, "M")
        self.assertEqual(result.pid.pid_5.xpn_5.value, "Mr")
        self.assertEqual(result.pid.pid_15.ce_1.value, "EN")
        self.assertEqual(result.msh.msh_5.hd_1.value, "370")
        self.assertEqual(result.msh.msh_6.hd_1.value, "370")


if __name__ == "__main__":
    unittest.main()
