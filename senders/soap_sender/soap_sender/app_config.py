"""Configuration for the SOAP Sender service.

SOAP_ENDPOINT_URL is the only required field.  Auth fields (API key, client cert,
WS-Security) are nullable — they are stubbed here and activate only when set,
so the service can run against the local http_mock_receiver without any auth config.
"""
from __future__ import annotations

import os
from dataclasses import dataclass, field


@dataclass
class AppConfig:
    # Service Bus
    connection_string: str | None
    service_bus_namespace: str | None
    ingress_queue_name: str | None
    ingress_session_id: str | None
    message_store_queue_name: str | None
    # SOAP endpoint
    soap_endpoint_url: str
    soap_timeout_seconds: int
    # Envelope format — "wis" wraps payload in CaptureFromFiorona structure with HL7 v2 XML;
    # any other value (default) wraps ER7 in the legacy <SendHL7Message> structure.
    soap_envelope_format: str
    # Auth stubs — all nullable; no-op when absent
    soap_api_key: str | None           # Added to Authorization: ApiKey <key> header
    soap_client_cert_path: str | None  # Path to PEM client cert for mTLS
    ws_security_enabled: bool          # Reserved for WS-Security token injection (not yet implemented)
    # Health check
    health_check_hostname: str | None
    health_check_port: int | None
    # Observability
    workflow_id: str
    microservice_id: str
    health_board: str
    peer_service: str
    # Throttling
    max_messages_per_minute: int | None
    # Topic/subscription ingress & session selection (mirrors hl7_sender)
    ingress_topic_name: str | None = field(default=None, kw_only=True)
    ingress_subscription_name: str | None = field(default=None, kw_only=True)
    replay_session_id: str | None = field(default=None, kw_only=True)
    ingress_accept_any_session: bool = field(default=False, kw_only=True)

    @property
    def message_store_session_id(self) -> str | None:
        if self.ingress_session_id and self.ingress_session_id.strip():
            return self.ingress_session_id
        return self.replay_session_id

    @staticmethod
    def read_env_config() -> AppConfig:
        ingress_queue_name = (_read_env("INGRESS_QUEUE_NAME") or "").strip() or None
        ingress_topic_name = (_read_env("INGRESS_TOPIC_NAME") or "").strip() or None
        ingress_subscription_name = (_read_env("INGRESS_SUBSCRIPTION_NAME") or "").strip() or None
        ingress_session_id = (_read_env("INGRESS_SESSION_ID") or "").strip() or None
        message_store_queue_name = _read_env("MESSAGE_STORE_QUEUE_NAME")
        replay_session_id = (_read_env("REPLAY_SESSION_ID") or "").strip() or None
        ingress_accept_any_session = _read_bool_env("INGRESS_ACCEPT_ANY_SESSION", default=False)
        validate_ingress_config(ingress_queue_name, ingress_topic_name, ingress_subscription_name)

        if ingress_accept_any_session and ingress_session_id:
            raise RuntimeError(
                "Invalid configuration: INGRESS_SESSION_ID cannot be set together with "
                "INGRESS_ACCEPT_ANY_SESSION=true. Configure only one session-selection mode."
            )

        app_config = AppConfig(
            connection_string=_read_env("SERVICE_BUS_CONNECTION_STRING"),
            service_bus_namespace=_read_env("SERVICE_BUS_NAMESPACE"),
            ingress_queue_name=ingress_queue_name,
            ingress_session_id=ingress_session_id,
            message_store_queue_name=message_store_queue_name,
            soap_endpoint_url=_read_required_env("SOAP_ENDPOINT_URL"),
            soap_timeout_seconds=_read_int_env("SOAP_TIMEOUT_SECONDS") or 30,
            soap_envelope_format=os.getenv("SOAP_ENVELOPE_FORMAT", "default").lower().strip(),
            soap_api_key=_read_env("SOAP_API_KEY"),
            soap_client_cert_path=_read_env("SOAP_CLIENT_CERT_PATH"),
            ws_security_enabled=os.getenv("WS_SECURITY_ENABLED", "false").lower() == "true",
            health_check_hostname=_read_env("HEALTH_CHECK_HOST"),
            health_check_port=_read_int_env("HEALTH_CHECK_PORT"),
            workflow_id=_read_required_env("WORKFLOW_ID"),
            microservice_id=_read_required_env("MICROSERVICE_ID"),
            health_board=_read_required_env("HEALTH_BOARD"),
            peer_service=_read_required_env("PEER_SERVICE"),
            max_messages_per_minute=_read_positive_int_env("MAX_MESSAGES_PER_MINUTE"),
            ingress_topic_name=ingress_topic_name,
            ingress_subscription_name=ingress_subscription_name,
            replay_session_id=replay_session_id,
            ingress_accept_any_session=ingress_accept_any_session,
        )
        if message_store_queue_name and not (
            app_config.message_store_session_id or app_config.ingress_accept_any_session
        ):
            raise RuntimeError(
                "Missing required configuration: set REPLAY_SESSION_ID when MESSAGE_STORE_QUEUE_NAME is "
                "configured without INGRESS_SESSION_ID (unless INGRESS_ACCEPT_ANY_SESSION=true)."
            )
        return app_config


def validate_ingress_config(
    ingress_queue_name: str | None,
    ingress_topic_name: str | None,
    ingress_subscription_name: str | None,
) -> None:
    """Ensure ingress is configured as exactly one of: a queue, or a topic+subscription pair."""
    has_queue = bool(ingress_queue_name)
    has_topic = bool(ingress_topic_name) or bool(ingress_subscription_name)

    if has_queue and has_topic:
        raise RuntimeError(
            "Invalid ingress configuration: INGRESS_QUEUE_NAME cannot be set together with "
            "INGRESS_TOPIC_NAME/INGRESS_SUBSCRIPTION_NAME. Configure only one ingress transport."
        )

    if not has_queue and not has_topic:
        raise RuntimeError(
            "Missing required configuration: set either INGRESS_QUEUE_NAME, or both "
            "INGRESS_TOPIC_NAME and INGRESS_SUBSCRIPTION_NAME."
        )

    if has_topic and (not ingress_topic_name or not ingress_subscription_name):
        raise RuntimeError(
            "Missing required configuration: INGRESS_TOPIC_NAME and INGRESS_SUBSCRIPTION_NAME "
            "must both be set when using topic-based ingress."
        )


def _read_env(name: str) -> str | None:
    return os.getenv(name)


def _read_bool_env(name: str, default: bool) -> bool:
    """Read an environment variable and interpret it as a boolean.

    - Variable absent: returns `default`.
    - Variable set to "false" (case-insensitive): returns False.
    - Variable set to any other value: returns True, regardless of `default`.
    """
    value = os.getenv(name)
    if value is None:
        return default
    return value.strip().lower() != "false"


def _read_required_env(name: str) -> str:
    value = os.getenv(name)
    if value is None or value.strip() == "":
        raise RuntimeError(f"Missing required configuration: {name}")
    return value


def _read_int_env(name: str) -> int | None:
    value = os.getenv(name)
    if value is None or value.strip() == "":
        return None
    return int(value)


def _read_positive_int_env(name: str) -> int | None:
    value = _read_int_env(name)
    if value is None:
        return None
    if value <= 0:
        raise ValueError(f"{name} must be a positive integer when provided")
    return value


def _read_required_int_env(name: str) -> int:
    value = _read_required_env(name)
    try:
        return int(value)
    except ValueError:
        raise ValueError(f"Invalid integer value for configuration: {name}")
