"""HTTP Mock Receiver — FastAPI application.

Provides a SOAP endpoint for testing the soap_sender and soap_subscription_sender
services locally without requiring a real downstream SOAP system, a mock of the
Promptly FHIR ``$process-message`` async API, and a mock of the NHS Wales Apigee
OAuth2 + CDR HL7v2 ingestion API for testing rest_sender.

Endpoints:
  POST /soap                       — Accept a SOAP envelope, return ACK or fault
  POST /fhir/r4/$process-message   — Accept a FHIR message Bundle (202 + Content-Location)
  GET  /fhir/r4/status/{id}        — Poll a submitted Bundle (see fhir_handler for scenarios)
  POST /auth/oauth/v0/token        — Mock Apigee OAuth2 jwt-bearer token endpoint
  POST /cdr/hl7v2/v0               — Mock Apigee CDR base64 HL7v2 ingestion endpoint
  GET  /health                     — Simple liveness check

Service Bus forwarding is optional.  When EGRESS_QUEUE_NAME and the relevant
connection config are not set, the service operates in log-only mode — it still
returns valid SOAP responses.
"""
from __future__ import annotations

import json
import logging
import os
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, PlainTextResponse, Response

from http_mock_receiver.app_config import AppConfig
from http_mock_receiver.cdr_handler import handle_cdr_hl7, issue_mock_token
from http_mock_receiver.fhir_handler import FhirMockState, MockResponse
from http_mock_receiver.soap_handler import parse_soap_request
from http_mock_receiver.soap_response_builder import build_ack_response, build_fault_response

# ── Logging setup ──────────────────────────────────────────────────────────
# Attach a dedicated StreamHandler directly to this module's logger BEFORE uvicorn
# starts.  Uvicorn calls logging.config.dictConfig() on startup which reconfigures
# the root logger and would otherwise silence our request-time log() calls.
# Setting propagate=False keeps our handler independent of whatever uvicorn does.
log_level_str = os.getenv("LOG_LEVEL", "INFO").upper()
_log_level = getattr(logging, log_level_str, logging.INFO)
logging.basicConfig(
    level=_log_level,
    format="%(asctime)s [%(levelname)s] %(name)s — %(message)s",
)
azure_log_level = getattr(logging, os.getenv("AZURE_LOG_LEVEL", "WARN").upper(), logging.WARN)
logging.getLogger("azure").setLevel(azure_log_level)
logger = logging.getLogger(__name__)

_handler = logging.StreamHandler()
_handler.setFormatter(logging.Formatter("%(asctime)s [%(levelname)s] %(name)s — %(message)s"))
logger.addHandler(_handler)
logger.setLevel(_log_level)
logger.propagate = False  # Survives uvicorn's dictConfig reconfiguration

# ── Config & optional Service Bus sender ──────────────────────────────────
app_config = AppConfig.read_env_config()

# Initialise Service Bus sender lazily — only when config is present.
_sb_sender = None

if app_config.service_bus_enabled:
    try:
        from message_bus_lib.connection_config import ConnectionConfig
        from message_bus_lib.servicebus_client_factory import ServiceBusClientFactory

        _client_config = ConnectionConfig(
            app_config.service_bus_connection_string,
            app_config.service_bus_namespace,
        )
        _factory = ServiceBusClientFactory(_client_config)
        _sb_sender = _factory.create_queue_sender_client(
            app_config.egress_queue_name,
            app_config.egress_session_id,
        )
        logger.info("Service Bus sender initialised — queue: %s", app_config.egress_queue_name)
    except Exception as exc:
        logger.warning("Service Bus sender could not be initialised: %s — running in log-only mode.", exc)
else:
    logger.info("Service Bus config not provided — running in log-only mode.")


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncGenerator[None, None]:  # noqa: ARG001
    logger.info("HTTP Mock Receiver starting on %s:%s", app_config.host, app_config.port)
    yield
    if _sb_sender:
        try:
            _sb_sender.close()
            logger.info("Service Bus sender closed.")
        except Exception as exc:
            logger.warning("Error closing Service Bus sender: %s", exc)
    logger.info("HTTP Mock Receiver stopped.")


app = FastAPI(
    title="HTTP Mock Receiver",
    version="0.1.0",
    description="Mock HTTP/SOAP receiver for Integration Hub local testing",
    lifespan=lifespan,
)


# ── Health endpoint ────────────────────────────────────────────────────────

@app.get("/health", response_class=PlainTextResponse)
def health() -> str:
    """Liveness check — always returns 200 OK when the process is running."""
    return "OK"


# ── FHIR $process-message endpoints (Promptly mock) ───────────────────────

_fhir_state = FhirMockState()


def _fhir_response(result: MockResponse) -> Response:
    content = json.dumps(result.body) if result.body is not None else ""
    return Response(
        content=content,
        status_code=result.status_code,
        headers=result.headers,
        media_type="application/fhir+json" if result.body is not None else None,
    )


@app.post("/fhir/r4/$process-message")
async def fhir_process_message(request: Request) -> Response:
    """Accept a message Bundle asynchronously (202 + Content-Location); see fhir_handler for scenarios."""
    raw_body = (await request.body()).decode("utf-8", errors="replace")
    auth = "X-API-Key" if request.headers.get("x-api-key") else (
        "Bearer" if request.headers.get("authorization") else "none"
    )
    result = _fhir_state.submit(raw_body, str(request.base_url))
    logger.info("FHIR POST — %d bytes, auth=%s -> HTTP %d", len(raw_body), auth, result.status_code)
    # Only accepted Bundles are forwarded, so rejected-then-retried scenarios don't produce duplicates
    if result.status_code == 202 and _sb_sender:
        _forward_to_service_bus(raw_body, "FHIR Bundle")
    return _fhir_response(result)


@app.get("/fhir/r4/status/{job_id}")
def fhir_status(job_id: str) -> Response:
    result = _fhir_state.status(job_id)
    logger.info("FHIR status %s -> HTTP %d", job_id, result.status_code)
    return _fhir_response(result)


# ── Apigee OAuth2 + CDR HL7v2 mock endpoints ─────────────────────────────

@app.post("/auth/oauth/v0/token")
async def cdr_oauth_token(request: Request) -> Response:
    """Mock Apigee OAuth2 jwt-bearer token endpoint."""
    raw_body = (await request.body()).decode("utf-8", errors="replace")
    result = issue_mock_token(raw_body)
    logger.info("CDR OAuth token request -> HTTP %d", result.status_code)
    return JSONResponse(content=result.body, status_code=result.status_code, headers=result.headers)


@app.post("/cdr/hl7v2/v0")
async def cdr_hl7v2_ingest(request: Request) -> Response:
    """Mock Apigee CDR base64 HL7v2 ingestion endpoint."""
    raw_body = (await request.body()).decode("utf-8", errors="replace")
    auth_header = request.headers.get("authorization")
    api_key_header = request.headers.get("x-api-key")
    auth = "Bearer" if auth_header else ("X-API-Key" if api_key_header else "none")
    result = handle_cdr_hl7(raw_body, auth_header, api_key_header)
    logger.info(
        "CDR HL7 POST — %d bytes, auth=%s -> HTTP %d (request_id=%s)",
        len(raw_body),
        auth,
        result.status_code,
        result.headers.get("x-request-id", ""),
    )
    if result.status_code == 200 and result.decoded_hl7 and _sb_sender:
        _forward_to_service_bus(result.decoded_hl7, result.headers.get("x-request-id", "CDR HL7"))
    return JSONResponse(content=result.body, status_code=result.status_code, headers=result.headers)


# ── SOAP endpoint ─────────────────────────────────────────────────────────

@app.post("/soap")
async def soap_endpoint(request: Request) -> Response:
    """Accept an inbound SOAP envelope, log it, and return a SOAP ACK or fault.

    Fault behaviour (mirrors the MLLP mock receiver convention):
    - If the body contains the word "fail" → SOAP fault response
    - Otherwise → SOAP ACK with AA status

    Service Bus forwarding is attempted when configured; failures are logged
    but do not change the SOAP response returned to the caller.
    """
    raw_body = (await request.body()).decode("utf-8", errors="replace")

    print()
    print("── SOAP REQUEST ─────────────────────────────────────")
    logger.info(
        "Received — %d bytes, Content-Type: %s",
        len(raw_body),
        request.headers.get("content-type", "not set"),
    )
    logger.debug("SOAP body:\n%s", raw_body)

    result = parse_soap_request(raw_body)

    logger.info(
        "Parsed  — version=%s, control_id=%s, hl7_extracted=%s, fault_requested=%s",
        result.soap_version,
        result.message_control_id,
        result.hl7_payload is not None,
        result.is_fault_requested,
    )

    if result.hl7_payload:
        logger.info("HL7 payload extracted — %d bytes", len(result.hl7_payload))
        logger.debug("HL7 payload extracted:\n%s", result.hl7_payload.replace("\r", "\n"))

    # Optionally forward to Service Bus. Standard HL7 SOAP requests forward the
    # extracted ER7 payload. WIS SOAP requests (e.g. CaptureFromFiorona) have no
    # ER7 payload, so forward the extracted WIS business payload, falling back to
    # the raw SOAP envelope when it cannot be safely extracted. Malformed XML is
    # never forwarded.
    if _sb_sender and not result.is_fault_requested:
        if result.hl7_payload:
            _forward_to_service_bus(result.hl7_payload, result.message_control_id)
        elif result.is_well_formed_xml:
            wis_forward_payload = result.wis_payload or result.raw_body
            logger.info(
                "WIS payload forwarded — %d bytes (%s)",
                len(wis_forward_payload),
                "extracted" if result.wis_payload else "raw envelope fallback",
            )
            _forward_to_service_bus(wis_forward_payload, result.message_control_id)

    # Build and return the appropriate SOAP response, mirroring the canonical
    # HL7 mock receiver semantics: reject > fail > accept.
    body, content_type = build_ack_response(
        result.message_control_id,
        soap_version=result.soap_version,
        ack_code=result.ack_code,
    )

    if result.is_fault_requested:
        logger.warning(
            "Returning SOAP negative ACK — ack_code=%s, control_id=%s", result.ack_code, result.message_control_id
        )
        print("── END (NEGATIVE ACK) ───────────────────────────────")
        print()
        return Response(content=body, status_code=500, media_type=content_type)

    logger.info("Response — SOAP ACK sent, control_id=%s, ack_code=%s", result.message_control_id, result.ack_code)
    print("── END (ACK) ────────────────────────────────────────")
    print()
    return Response(content=body, status_code=200, media_type=content_type)


@app.exception_handler(Exception)
async def unhandled_exception_handler(request: Request, exc: Exception) -> Response:
    """Return a SOAP fault for /soap, otherwise a generic JSON error.

    Exception details are intentionally omitted from the response body to
    avoid leaking internal information to callers.
    """
    logger.exception("Unhandled exception in HTTP Mock Receiver")

    if request.url.path == "/soap":
        content_type_hdr = (request.headers.get("content-type") or "").lower()
        soap_version = "1.2" if "application/soap+xml" in content_type_hdr else "1.1"
        body, content_type = build_fault_response("Internal server error", soap_version=soap_version)
        return Response(content=body, status_code=500, media_type=content_type)

    return JSONResponse(status_code=500, content={"detail": "Internal server error"})


def _forward_to_service_bus(payload: str, message_control_id: str) -> None:
    """Forward a payload (HL7 ER7 or WIS business payload) to the configured Service Bus queue.

    Failures are logged but never propagated — the SOAP response is always
    determined by the message content, not by Service Bus availability.
    """
    try:
        _sb_sender.send_text_message(payload)  # type: ignore[union-attr]
        logger.info("Message %s forwarded to Service Bus.", message_control_id)
    except Exception as exc:
        logger.error("Failed to forward message %s to Service Bus: %s", message_control_id, exc)
