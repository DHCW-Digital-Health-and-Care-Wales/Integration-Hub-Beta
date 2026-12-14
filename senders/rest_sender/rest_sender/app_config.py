"""Configuration for the REST Sender service (all values come from environment variables).

Supports two delivery profiles:
  - ``fhir_async``  : Promptly FHIR ``$process-message`` (202 Accepted + Content-Location polling)
  - ``cdr_hl7_b64`` : Apigee CDR HL7v2 ingestion (base64 JSON wrapper, synchronous 200 OK)

Supports both queue ingress (``INGRESS_QUEUE_NAME``) and topic-subscription ingress
(``INGRESS_TOPIC_NAME`` + ``INGRESS_SUBSCRIPTION_NAME``).

Canonical ``REST_*`` environment variables take precedence; legacy ``FHIR_*`` names are
accepted as fallbacks so existing deployments transition without downtime.
"""
from __future__ import annotations

import os
from dataclasses import dataclass
from typing import Callable, TypeVar

_Number = TypeVar("_Number", int, float)

PROFILE_FHIR_ASYNC = "fhir_async"
PROFILE_CDR_HL7_B64 = "cdr_hl7_b64"
VALID_PROFILES = (PROFILE_FHIR_ASYNC, PROFILE_CDR_HL7_B64)

AUTH_MODE_API_KEY = "api_key"
AUTH_MODE_OAUTH2 = "oauth2"
AUTH_MODE_OAUTH2_JWT_BEARER = "oauth2_jwt_bearer"
VALID_AUTH_MODES = (AUTH_MODE_API_KEY, AUTH_MODE_OAUTH2, AUTH_MODE_OAUTH2_JWT_BEARER)


@dataclass
class AppConfig:
    # Service Bus
    connection_string: str | None
    service_bus_namespace: str | None
    ingress_queue_name: str | None
    ingress_topic_name: str | None
    ingress_subscription_name: str | None
    ingress_session_id: str | None
    max_batch_size: int
    # Target REST endpoint
    sender_profile: str
    endpoint_url: str
    allow_insecure_http: bool
    request_timeout_seconds: int
    max_attempts: int
    backoff_seconds: float
    max_retry_after_seconds: float
    poll_interval_seconds: float
    poll_timeout_seconds: float
    # Authentication: exactly one mechanism per environment
    auth_mode: str
    api_key: str | None
    oauth_token_url: str | None
    oauth_client_id: str | None
    oauth_client_secret: str | None
    oauth_scope: str | None
    oauth_consumer_key: str | None
    oauth_private_key: str | None
    token_default_ttl_seconds: int
    token_refresh_margin_seconds: int
    # Health check
    health_check_hostname: str | None
    health_check_port: int | None
    # Observability
    workflow_id: str
    microservice_id: str
    health_board: str
    peer_service: str

    @property
    def ingress_display_name(self) -> str:
        if self.ingress_queue_name:
            return self.ingress_queue_name
        return f"{self.ingress_topic_name}/{self.ingress_subscription_name}"

    @staticmethod
    def read_env_config() -> AppConfig:
        sender_profile = (_read_env("REST_SENDER_PROFILE") or PROFILE_FHIR_ASYNC).lower().strip()
        if sender_profile not in VALID_PROFILES:
            raise ValueError(f"REST_SENDER_PROFILE must be one of: {', '.join(VALID_PROFILES)}")

        # Ingress: either queue OR topic+subscription (mutually exclusive)
        ingress_queue_name = _read_env("INGRESS_QUEUE_NAME")
        ingress_topic_name = _read_env("INGRESS_TOPIC_NAME")
        ingress_subscription_name = _read_env("INGRESS_SUBSCRIPTION_NAME")
        has_queue = ingress_queue_name is not None
        has_topic_sub = ingress_topic_name is not None or ingress_subscription_name is not None
        if has_queue and has_topic_sub:
            raise ValueError(
                "Configure either INGRESS_QUEUE_NAME or INGRESS_TOPIC_NAME + INGRESS_SUBSCRIPTION_NAME, not both"
            )
        if not has_queue and not (ingress_topic_name and ingress_subscription_name):
            raise RuntimeError(
                "Missing required ingress configuration: set INGRESS_QUEUE_NAME or "
                "both INGRESS_TOPIC_NAME and INGRESS_SUBSCRIPTION_NAME"
            )

        auth_mode = (_read_env_any("REST_AUTH_MODE", "FHIR_AUTH_MODE") or AUTH_MODE_API_KEY).lower().strip()
        api_key: str | None = None
        oauth_token_url: str | None = None
        oauth_client_id: str | None = None
        oauth_client_secret: str | None = None
        oauth_scope: str | None = None
        oauth_consumer_key: str | None = None
        oauth_private_key: str | None = None

        if auth_mode == AUTH_MODE_API_KEY:
            api_key = _read_required_env_any("REST_API_KEY", "FHIR_API_KEY")
        elif auth_mode == AUTH_MODE_OAUTH2:
            oauth_token_url = _read_required_env_any("REST_OAUTH_TOKEN_URL", "FHIR_OAUTH_TOKEN_URL")
            oauth_client_id = _read_required_env_any("REST_OAUTH_CLIENT_ID", "FHIR_OAUTH_CLIENT_ID")
            oauth_client_secret = _read_required_env_any("REST_OAUTH_CLIENT_SECRET", "FHIR_OAUTH_CLIENT_SECRET")
            oauth_scope = _read_required_env_any("REST_OAUTH_SCOPE", "FHIR_OAUTH_SCOPE")
        elif auth_mode == AUTH_MODE_OAUTH2_JWT_BEARER:
            oauth_token_url = _read_required_env_any("REST_OAUTH_TOKEN_URL", "FHIR_OAUTH_TOKEN_URL")
            oauth_consumer_key = _read_required_env("REST_OAUTH_CONSUMER_KEY")
            oauth_private_key = _read_required_env("REST_OAUTH_PRIVATE_KEY")
        else:
            raise ValueError(f"REST_AUTH_MODE must be one of: {', '.join(VALID_AUTH_MODES)}")

        allow_insecure_raw = _read_env_any("REST_ALLOW_INSECURE_HTTP", "FHIR_ALLOW_INSECURE_HTTP") or "false"

        return AppConfig(
            connection_string=_read_env("SERVICE_BUS_CONNECTION_STRING"),
            service_bus_namespace=_read_env("SERVICE_BUS_NAMESPACE"),
            ingress_queue_name=ingress_queue_name,
            ingress_topic_name=ingress_topic_name,
            ingress_subscription_name=ingress_subscription_name,
            ingress_session_id=_read_required_env("INGRESS_SESSION_ID"),
            max_batch_size=_read_positive_number("MAX_BATCH_SIZE", 1, int),
            sender_profile=sender_profile,
            endpoint_url=_read_required_env_any("REST_ENDPOINT_URL", "FHIR_ENDPOINT_URL"),
            allow_insecure_http=allow_insecure_raw.lower().strip() == "true",
            request_timeout_seconds=_read_positive_number_any(
                ("REST_TIMEOUT_SECONDS", "FHIR_TIMEOUT_SECONDS"), 30, int
            ),
            max_attempts=_read_positive_number_any(("REST_MAX_ATTEMPTS", "FHIR_MAX_ATTEMPTS"), 3, int),
            backoff_seconds=_read_positive_number_any(("REST_BACKOFF_SECONDS", "FHIR_BACKOFF_SECONDS"), 2.0, float),
            max_retry_after_seconds=_read_positive_number_any(
                ("REST_MAX_RETRY_AFTER_SECONDS", "FHIR_MAX_RETRY_AFTER_SECONDS"), 60.0, float
            ),
            poll_interval_seconds=_read_positive_number_any(
                ("REST_POLL_INTERVAL_SECONDS", "FHIR_POLL_INTERVAL_SECONDS"), 10.0, float
            ),
            poll_timeout_seconds=_read_positive_number_any(
                ("REST_POLL_TIMEOUT_SECONDS", "FHIR_POLL_TIMEOUT_SECONDS"), 120.0, float
            ),
            auth_mode=auth_mode,
            api_key=api_key,
            oauth_token_url=oauth_token_url,
            oauth_client_id=oauth_client_id,
            oauth_client_secret=oauth_client_secret,
            oauth_scope=oauth_scope,
            oauth_consumer_key=oauth_consumer_key,
            oauth_private_key=oauth_private_key,
            token_default_ttl_seconds=_read_positive_number("REST_TOKEN_DEFAULT_TTL_SECONDS", 1800, int),
            token_refresh_margin_seconds=_read_positive_number("REST_TOKEN_REFRESH_MARGIN_SECONDS", 120, int),
            health_check_hostname=_read_env("HEALTH_CHECK_HOST"),
            health_check_port=_read_optional_int("HEALTH_CHECK_PORT"),
            workflow_id=_read_required_env("WORKFLOW_ID"),
            microservice_id=_read_required_env("MICROSERVICE_ID"),
            health_board=_read_required_env("HEALTH_BOARD"),
            peer_service=_read_required_env("PEER_SERVICE"),
        )


def _read_env(name: str) -> str | None:
    value = os.getenv(name)
    return value if value is not None and value.strip() != "" else None


def _read_env_any(*names: str) -> str | None:
    for name in names:
        value = _read_env(name)
        if value is not None:
            return value
    return None


def _read_required_env(name: str) -> str:
    value = _read_env(name)
    if value is None:
        raise RuntimeError(f"Missing required configuration: {name}")
    return value


def _read_required_env_any(*names: str) -> str:
    value = _read_env_any(*names)
    if value is None:
        raise RuntimeError(f"Missing required configuration: {names[0]}")
    return value


def _read_optional_int(name: str) -> int | None:
    value = _read_env(name)
    if value is None or value.strip() == "":
        return None
    try:
        return int(value)
    except ValueError:
        raise ValueError(f"Invalid integer value for configuration: {name}") from None


def _read_positive_number(name: str, default: _Number, cast: Callable[[str], _Number]) -> _Number:
    return _read_positive_number_any((name,), default, cast)


def _read_positive_number_any(names: tuple[str, ...], default: _Number, cast: Callable[[str], _Number]) -> _Number:
    for name in names:
        value = _read_env(name)
        if value is not None:
            try:
                number = cast(value)
            except ValueError:
                raise ValueError(f"Invalid numeric value for configuration: {name}") from None
            if number <= 0:
                raise ValueError(f"{name} must be a positive number")
            return number
    return default
