"""REST Sender — consumes messages from Service Bus (queue or topic subscription) and delivers them over HTTP/REST.

Supported profiles (``REST_SENDER_PROFILE``):
  - ``fhir_async``  : Promptly FHIR ``$process-message`` (202 Accepted + Content-Location polling)
  - ``cdr_hl7_b64`` : NHS Wales Apigee CDR HL7v2 ingestion (base64 JSON wrapper, synchronous 200 OK)

Outcome mapping per message:
  - delivered                      -> complete
  - permanent rejection / bad body -> dead-letter (400, 404, 409, 422, error OperationOutcome, invalid payload)
  - 401 / 403                      -> alert and abandon (no blind retry; redrive once credentials are fixed)
  - transient failure (retries exhausted in the client) -> abandon, so Service Bus redelivers later
  - accepted (202) but outcome unconfirmed -> dead-letter with traceId + statusUrl (never resent:
    Promptly treats each submission as a new message)
"""
from __future__ import annotations

import json
import logging
import os
from typing import Any

from azure.servicebus import ServiceBusMessage
from event_logger_lib import EventLogger
from health_check_lib.health_check_server import TCPHealthCheckServer
from message_bus_lib.connection_config import ConnectionConfig
from message_bus_lib.dead_letter import DeadLetterMessage
from message_bus_lib.metadata_utils import (
    correlation_id_for_logger,
    extract_metadata,
    get_metadata_log_values,
)
from message_bus_lib.servicebus_client_factory import ServiceBusClientFactory
from metric_sender_lib.metric_sender import MetricSender
from otel_lib import configure_otel
from processor_manager_lib import ProcessorManager

from rest_sender.app_config import (
    AUTH_MODE_OAUTH2,
    AUTH_MODE_OAUTH2_JWT_BEARER,
    PROFILE_CDR_HL7_B64,
    AppConfig,
)
from rest_sender.auth import (
    ApiKeyAuth,
    AuthProvider,
    OAuth2ClientCredentialsAuth,
    OAuth2JwtBearerAuth,
)
from rest_sender.errors import (
    AuthorizationDeliveryError,
    PermanentDeliveryError,
    TransientDeliveryError,
    UnconfirmedDeliveryError,
)
from rest_sender.rest_sender_client import RestSenderClient

logging.basicConfig(level=os.environ.get("LOG_LEVEL", "ERROR").upper())
azure_log_level_str = os.environ.get("AZURE_LOG_LEVEL", "WARN").upper()
azure_log_level = getattr(logging, azure_log_level_str, logging.WARN)
logging.getLogger("azure").setLevel(azure_log_level)
logger = logging.getLogger(__name__)

MAX_DEAD_LETTER_DESCRIPTION = 1000
UNCONFIRMED_REASON = "PromptlyUnconfirmed"


def _build_auth(app_config: AppConfig) -> AuthProvider:
    if app_config.auth_mode == AUTH_MODE_OAUTH2:
        if not (
            app_config.oauth_token_url
            and app_config.oauth_client_id
            and app_config.oauth_client_secret
            and app_config.oauth_scope
        ):
            raise RuntimeError("OAuth2 configuration is incomplete")
        return OAuth2ClientCredentialsAuth(
            app_config.oauth_token_url,
            app_config.oauth_client_id,
            app_config.oauth_client_secret,
            app_config.oauth_scope,
            timeout_seconds=app_config.request_timeout_seconds,
            allow_insecure_http=app_config.allow_insecure_http,
        )
    if app_config.auth_mode == AUTH_MODE_OAUTH2_JWT_BEARER:
        if not (
            app_config.oauth_token_url
            and app_config.oauth_consumer_key
            and app_config.oauth_private_key
        ):
            raise RuntimeError("OAuth2 JWT bearer configuration is incomplete")
        return OAuth2JwtBearerAuth(
            app_config.oauth_token_url,
            app_config.oauth_consumer_key,
            app_config.oauth_private_key,
            timeout_seconds=app_config.request_timeout_seconds,
            default_ttl_seconds=app_config.token_default_ttl_seconds,
            refresh_margin_seconds=app_config.token_refresh_margin_seconds,
            allow_insecure_http=app_config.allow_insecure_http,
        )
    if not app_config.api_key:
        raise RuntimeError("API key configuration is missing")
    return ApiKeyAuth(app_config.api_key)


def _build_client(app_config: AppConfig) -> RestSenderClient:
    return RestSenderClient(
        app_config.endpoint_url,
        _build_auth(app_config),
        profile=app_config.sender_profile,
        timeout_seconds=app_config.request_timeout_seconds,
        max_attempts=app_config.max_attempts,
        backoff_seconds=app_config.backoff_seconds,
        max_retry_after_seconds=app_config.max_retry_after_seconds,
        poll_interval_seconds=app_config.poll_interval_seconds,
        poll_timeout_seconds=app_config.poll_timeout_seconds,
        allow_insecure_http=app_config.allow_insecure_http,
    )


def _create_receiver(factory: ServiceBusClientFactory, app_config: AppConfig) -> Any:
    if app_config.ingress_queue_name:
        return factory.create_message_receiver_client(
            app_config.ingress_queue_name, app_config.ingress_session_id
        )
    if not app_config.ingress_topic_name or not app_config.ingress_subscription_name:
        raise RuntimeError("Topic and subscription names are required when queue ingress is not set")
    return factory.create_subscription_receiver_client(
        app_config.ingress_topic_name,
        app_config.ingress_subscription_name,
        app_config.ingress_session_id,
    )


def main() -> None:
    configure_otel("rest-sender")
    processor_manager = ProcessorManager()

    app_config = AppConfig.read_env_config()
    client_config = ConnectionConfig(app_config.connection_string, app_config.service_bus_namespace)
    factory = ServiceBusClientFactory(client_config)
    event_logger = EventLogger(app_config.workflow_id, app_config.microservice_id)
    metric_sender = MetricSender(
        app_config.workflow_id, app_config.microservice_id, app_config.health_board, app_config.peer_service
    )

    logger.info(
        "REST Sender starting — profile: %s, endpoint: %s, ingress: %s, auth: %s",
        app_config.sender_profile,
        app_config.endpoint_url,
        app_config.ingress_display_name,
        app_config.auth_mode,
    )

    # Bind the health probe first so the container reports healthy even if the target API is briefly unreachable.
    with TCPHealthCheckServer(
        app_config.health_check_hostname, app_config.health_check_port
    ) as health_check_server:
        health_check_server.start()
        processor_manager.register_shutdown_callback(health_check_server.stop)

        with (
            _create_receiver(factory, app_config) as receiver_client,
            _build_client(app_config) as rest_client,
        ):
            logger.info("REST Sender processor started.")
            receiver_client.configure_lifecycle(
                stop_event=processor_manager.shutdown_event,
                on_unhealthy=health_check_server.mark_unhealthy,
            )

            def message_processor(message: ServiceBusMessage) -> bool:
                return _process_message(message, rest_client, event_logger, metric_sender)

            wrapped_processor = processor_manager.wrap_handler(
                message_processor, "rest-sender", app_config.ingress_display_name
            )
            while processor_manager.is_running:
                receiver_client.receive_messages(app_config.max_batch_size, wrapped_processor)


def _validate_bundle(message_body: str) -> None:
    """Reject anything that is not a FHIR message Bundle before spending a request on it."""
    try:
        bundle = json.loads(message_body)
    except ValueError as exc:
        raise ValueError(f"Message body is not valid JSON: {exc}") from exc
    if not isinstance(bundle, dict) or bundle.get("resourceType") != "Bundle" or bundle.get("type") != "message":
        raise ValueError("Message body is not a FHIR Bundle of type 'message'")


def _validate_hl7_message(message_body: str) -> None:
    """Reject empty payloads or payloads not starting with an HL7v2 MSH segment."""
    if not message_body or not message_body.strip():
        raise ValueError("Message body is empty")
    if not message_body.startswith("MSH|"):
        raise ValueError("Message body is not a valid HL7v2 ER7 message (missing MSH| header)")


def _validate_payload(profile: str, message_body: str) -> tuple[str, str]:
    """Validate payload for ``profile``; returns ``(invalid_reason, rejected_reason)`` for dead-lettering."""
    if profile == PROFILE_CDR_HL7_B64:
        _validate_hl7_message(message_body)
        return ("InvalidHl7Message", "CdrRejected")
    _validate_bundle(message_body)
    return ("InvalidFhirBundle", "PromptlyRejected")


def _process_message(
    message: ServiceBusMessage,
    rest_client: RestSenderClient,
    event_logger: EventLogger,
    metric_sender: MetricSender,
) -> bool:
    message_body = b"".join(message.body).decode("utf-8")
    metadata = extract_metadata(message)
    meta = get_metadata_log_values(metadata)
    correlation_id = correlation_id_for_logger(meta)
    profile = rest_client.profile
    target_label = "CDR" if profile == PROFILE_CDR_HL7_B64 else "Promptly"

    logger.info(
        "Message received for REST sending (%s) — CorrelationId: %s, WorkflowID: %s, SourceSystem: %s",
        profile,
        meta["correlation_id"],
        meta["workflow_id"],
        meta["source_system"],
    )
    event_logger.log_message_received(
        message_body, f"Message received for REST sending ({profile})", correlation_id=correlation_id
    )

    invalid_reason = "InvalidHl7Message" if profile == PROFILE_CDR_HL7_B64 else "InvalidFhirBundle"
    rejected_reason = "CdrRejected" if profile == PROFILE_CDR_HL7_B64 else "PromptlyRejected"

    try:
        _validate_payload(profile, message_body)
    except ValueError as exc:
        event_logger.log_message_failed(
            message_body, str(exc), f"Invalid payload for {target_label} — dead-lettered", correlation_id=correlation_id
        )
        raise DeadLetterMessage(invalid_reason, str(exc)) from exc

    try:
        rest_client.send(message_body)
    except PermanentDeliveryError as exc:
        logger.error("%s rejected message — CorrelationId: %s: %s", target_label, meta["correlation_id"], exc)
        event_logger.log_message_failed(
            message_body,
            str(exc),
            f"{target_label} rejected the message — dead-lettered",
            correlation_id=correlation_id,
        )
        raise DeadLetterMessage(rejected_reason, str(exc)[:MAX_DEAD_LETTER_DESCRIPTION]) from exc
    except UnconfirmedDeliveryError as exc:
        logger.error(
            "%s accepted message but outcome is unconfirmed — CorrelationId: %s, traceId: %s, statusUrl: %s: %s",
            target_label,
            meta["correlation_id"],
            exc.trace_id,
            exc.status_url,
            exc.detail,
        )
        event_logger.log_message_failed(
            message_body,
            str(exc),
            f"{target_label} accepted the message but the outcome is unconfirmed — dead-lettered, not resent",
            correlation_id=correlation_id,
        )
        raise DeadLetterMessage(UNCONFIRMED_REASON, str(exc)[:MAX_DEAD_LETTER_DESCRIPTION]) from exc
    except AuthorizationDeliveryError as exc:
        logger.error("ALERT: %s credential/authorisation failure — %s", target_label, exc)
        event_logger.log_message_failed(
            message_body,
            str(exc),
            f"ALERT: {target_label} credential/authorisation failure",
            correlation_id=correlation_id,
        )
        return False
    except TransientDeliveryError as exc:
        logger.error("Delivery to %s failed — CorrelationId: %s: %s", target_label, meta["correlation_id"], exc)
        event_logger.log_message_failed(
            message_body, str(exc), f"Delivery to {target_label} failed", correlation_id=correlation_id
        )
        return False

    metric_sender.send_message_sent_metric()
    event_logger.log_message_processed(
        message_body, f"Message delivered to {target_label}", correlation_id=correlation_id
    )
    logger.info("Message delivered to %s — CorrelationId: %s", target_label, meta["correlation_id"])
    return True


if __name__ == "__main__":
    main()
