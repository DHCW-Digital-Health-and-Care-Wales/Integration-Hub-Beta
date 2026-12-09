import os
import unittest
from unittest.mock import patch

from rest_sender.app_config import (
    AUTH_MODE_OAUTH2_JWT_BEARER,
    PROFILE_CDR_HL7_B64,
    PROFILE_FHIR_ASYNC,
    AppConfig,
)

BASE_ENV = {
    "INGRESS_QUEUE_NAME": "q",
    "INGRESS_SESSION_ID": "s",
    "REST_ENDPOINT_URL": "https://example.test/$process-message",
    "WORKFLOW_ID": "w",
    "MICROSERVICE_ID": "m",
    "HEALTH_BOARD": "h",
    "PEER_SERVICE": "p",
}


class AppConfigTests(unittest.TestCase):
    def _read(self, extra: dict[str, str] | None = None, base: dict[str, str] | None = None) -> AppConfig:
        env = {**(base if base is not None else BASE_ENV), **(extra or {})}
        with patch.dict(os.environ, env, clear=True):
            return AppConfig.read_env_config()

    def test_api_key_mode_requires_key(self) -> None:
        with self.assertRaises(RuntimeError):
            self._read()
        config = self._read({"REST_API_KEY": "k"})
        self.assertEqual(config.sender_profile, PROFILE_FHIR_ASYNC)
        self.assertEqual(config.auth_mode, "api_key")
        self.assertEqual(config.max_attempts, 3)
        self.assertEqual(config.ingress_session_id, "s")
        self.assertEqual(config.max_batch_size, 1)

    def test_legacy_fhir_env_vars_are_accepted_as_fallback(self) -> None:
        legacy_env = {
            "INGRESS_QUEUE_NAME": "q",
            "INGRESS_SESSION_ID": "s",
            "FHIR_ENDPOINT_URL": "https://legacy.test/$process-message",
            "FHIR_API_KEY": "legacy-key",
            "FHIR_MAX_ATTEMPTS": "5",
            "WORKFLOW_ID": "w",
            "MICROSERVICE_ID": "m",
            "HEALTH_BOARD": "h",
            "PEER_SERVICE": "p",
        }
        config = self._read(base=legacy_env)
        self.assertEqual(config.endpoint_url, "https://legacy.test/$process-message")
        self.assertEqual(config.api_key, "legacy-key")
        self.assertEqual(config.max_attempts, 5)

    def test_session_id_is_required_so_locks_are_auto_renewed(self) -> None:
        env = {k: v for k, v in BASE_ENV.items() if k != "INGRESS_SESSION_ID"}
        with self.assertRaises(RuntimeError):
            self._read({"REST_API_KEY": "k"}, base=env)

    def test_topic_subscription_ingress_supported(self) -> None:
        env = {k: v for k, v in BASE_ENV.items() if k != "INGRESS_QUEUE_NAME"}
        config = self._read(
            {
                "INGRESS_TOPIC_NAME": "sbt-wds-cdr-output",
                "INGRESS_SUBSCRIPTION_NAME": "sbs-wds-cdr-sender",
                "REST_SENDER_PROFILE": PROFILE_CDR_HL7_B64,
                "REST_AUTH_MODE": AUTH_MODE_OAUTH2_JWT_BEARER,
                "REST_OAUTH_TOKEN_URL": "https://sit.api.nhs.wales/auth/oauth/v0/token",
                "REST_OAUTH_CONSUMER_KEY": "consumer-key",
                "REST_OAUTH_PRIVATE_KEY": "pem-content",
            },
            base=env,
        )
        self.assertIsNone(config.ingress_queue_name)
        self.assertEqual(config.ingress_topic_name, "sbt-wds-cdr-output")
        self.assertEqual(config.ingress_subscription_name, "sbs-wds-cdr-sender")
        self.assertEqual(config.ingress_display_name, "sbt-wds-cdr-output/sbs-wds-cdr-sender")
        self.assertEqual(config.sender_profile, PROFILE_CDR_HL7_B64)
        self.assertEqual(config.auth_mode, AUTH_MODE_OAUTH2_JWT_BEARER)
        self.assertEqual(config.token_default_ttl_seconds, 1800)
        self.assertEqual(config.token_refresh_margin_seconds, 120)

    def test_both_queue_and_topic_ingress_rejected(self) -> None:
        with self.assertRaises(ValueError):
            self._read({
                "INGRESS_TOPIC_NAME": "t",
                "INGRESS_SUBSCRIPTION_NAME": "sub",
                "REST_API_KEY": "k",
            })

    def test_missing_ingress_rejected(self) -> None:
        env = {k: v for k, v in BASE_ENV.items() if k != "INGRESS_QUEUE_NAME"}
        with self.assertRaises(RuntimeError):
            self._read({"REST_API_KEY": "k"}, base=env)
        with self.assertRaises(RuntimeError):
            self._read({"INGRESS_TOPIC_NAME": "t", "REST_API_KEY": "k"}, base=env)

    def test_oauth2_mode_requires_all_oauth_settings(self) -> None:
        partial = {"REST_AUTH_MODE": "oauth2", "REST_OAUTH_TOKEN_URL": "https://auth.test/token"}
        with self.assertRaises(RuntimeError):
            self._read(partial)
        config = self._read({
            **partial,
            "REST_OAUTH_CLIENT_ID": "id",
            "REST_OAUTH_CLIENT_SECRET": "secret",
            "REST_OAUTH_SCOPE": "target-entity:1",
        })
        self.assertIsNone(config.api_key)

    def test_oauth2_jwt_bearer_requires_all_settings(self) -> None:
        with self.assertRaises(RuntimeError):
            self._read({
                "REST_AUTH_MODE": AUTH_MODE_OAUTH2_JWT_BEARER,
                "REST_OAUTH_TOKEN_URL": "https://sit.api.nhs.wales/auth/oauth/v0/token",
                "REST_OAUTH_CONSUMER_KEY": "ck",
            })

    def test_unknown_profile_auth_mode_and_non_positive_numbers_rejected(self) -> None:
        with self.assertRaises(ValueError):
            self._read({"REST_SENDER_PROFILE": "unknown", "REST_API_KEY": "k"})
        with self.assertRaises(ValueError):
            self._read({"REST_AUTH_MODE": "basic"})
        with self.assertRaises(ValueError):
            self._read({"REST_API_KEY": "k", "REST_MAX_ATTEMPTS": "0"})


if __name__ == "__main__":
    unittest.main()
