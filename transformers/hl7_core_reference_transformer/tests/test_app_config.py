"""Tests for WRDSConfig — env-var reading and defaults."""
from __future__ import annotations

import os
import unittest
from unittest.mock import patch

from hl7_core_reference_transformer.app_config import FlowConfig, WRDSConfig


class TestWRDSConfig(unittest.TestCase):
    def test_reads_required_and_optional_values(self) -> None:
        env = {
            "WRDS_ENDPOINT_URL": "https://example.test/wrdssoapservice",
            "WRDS_TIMEOUT_SECONDS": "45",
            "WRDS_CLIENT_CERT_PATH": "certs/client.pem",
            "WRDS_LOOKUP_TABLE_NAME": "SomeOtherTable",
            "WRDS_LOCAL_FIXTURE_PATH": "wrds_local_fixture.json",
        }
        with patch.dict(os.environ, env, clear=False):
            config = WRDSConfig.read_env_config()

        self.assertEqual(
            config.endpoint_url, env.get("WRDS_ENDPOINT_URL")
        )
        self.assertEqual(config.timeout_seconds, 45)
        self.assertEqual(config.client_cert_path, "certs/client.pem")
        self.assertEqual(config.lookup_table_name, "SomeOtherTable")
        self.assertEqual(config.local_fixture_path, "wrds_local_fixture.json")

    def test_applies_defaults_when_optional_values_missing(self) -> None:
        env = {"WRDS_ENDPOINT_URL": "https://example.test/wrdssoapservice"}
        with patch.dict(
            os.environ,
            env,
            clear=False,
        ):
            os.environ.pop("WRDS_TIMEOUT_SECONDS", None)
            os.environ.pop("WRDS_CLIENT_CERT_PATH", None)
            os.environ.pop("WRDS_LOOKUP_TABLE_NAME", None)
            os.environ.pop("WRDS_LOCAL_FIXTURE_PATH", None)

            config = WRDSConfig.read_env_config()

        self.assertEqual(config.timeout_seconds, 30)
        self.assertIsNone(config.client_cert_path)
        self.assertEqual(config.lookup_table_name, "FioranoCodeTranslation")
        self.assertIsNone(config.local_fixture_path)

    def test_missing_endpoint_url_raises(self) -> None:
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop("WRDS_ENDPOINT_URL", None)

            with self.assertRaises(ValueError):
                WRDSConfig.read_env_config()


class TestFlowConfig(unittest.TestCase):
    def test_reads_flow_overrides_from_env(self) -> None:
        env = {
            "TARGET_RECEIVING_APP": "370",
            "TARGET_RECEIVING_FACILITY": "370",
            "SUPPORTED_TRIGGER_EVENTS": "A28, A31",
            "WRDS_FROM_SYSTEM": "129",
            "WRDS_TO_SYSTEM": "100",
            "SUPPORTED_REFERENCE_TYPES": "Sex, Title",
        }
        with patch.dict(os.environ, env, clear=False):
            config = FlowConfig.read_env_config()

        self.assertEqual(config.target_receiving_app, "370")
        self.assertEqual(config.target_receiving_facility, "370")
        self.assertEqual(config.supported_trigger_events, frozenset({"A28", "A31"}))
        self.assertEqual(config.wrds_from_system, "129")
        self.assertEqual(config.wrds_to_system, "100")
        self.assertEqual(config.supported_reference_types, frozenset({"Sex", "Title"}))

    def test_reads_supported_reference_types_case_insensitively(self) -> None:
        with patch.dict(os.environ, {"SUPPORTED_REFERENCE_TYPES": "sex, TITLE"}, clear=False):
            config = FlowConfig.read_env_config()

        self.assertEqual(config.supported_reference_types, frozenset({"Sex", "Title"}))

    def test_invalid_supported_reference_type_raises(self) -> None:
        with patch.dict(os.environ, {"SUPPORTED_REFERENCE_TYPES": "Sex, UnknownType"}, clear=False):
            with self.assertRaises(ValueError):
                FlowConfig.read_env_config()

    def test_applies_defaults_when_flow_env_vars_missing(self) -> None:
        with patch.dict(os.environ, {}, clear=False):
            for key in (
                "TARGET_RECEIVING_APP",
                "TARGET_RECEIVING_FACILITY",
                "SUPPORTED_TRIGGER_EVENTS",
                "WRDS_FROM_SYSTEM",
                "WRDS_TO_SYSTEM",
                "SUPPORTED_REFERENCE_TYPES",
            ):
                os.environ.pop(key, None)

            config = FlowConfig.read_env_config()

        self.assertIsNone(config.target_receiving_app)
        self.assertIsNone(config.target_receiving_facility)
        self.assertEqual(config.supported_trigger_events, frozenset({"A28", "A31", "A40"}))
        self.assertIsNone(config.wrds_from_system)
        self.assertIsNone(config.wrds_to_system)
        self.assertIsNone(config.supported_reference_types)


if __name__ == "__main__":
    unittest.main()
