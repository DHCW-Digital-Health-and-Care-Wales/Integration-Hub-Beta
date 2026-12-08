"""Mock of the NHS Wales Apigee OAuth2 token endpoint and CDR HL7v2 ingestion API.

Endpoints served by ``http_mock_receiver/application.py``:
  - ``POST /auth/oauth/v0/token`` : RFC 7523 ``jwt-bearer`` token endpoint (returns Apigee JSON
                                    with string ``expires_in``)
  - ``POST /cdr/hl7v2/v0``        : Base64 HL7v2 ingestion endpoint (returns Google Cloud Healthcare
                                    ``Message`` JSON with ``x-request-id`` header)
"""
from __future__ import annotations

import base64
import json
import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any
from urllib.parse import parse_qs

JWT_CLIENT_ASSERTION_TYPE = "urn:ietf:params:oauth:client-assertion-type:jwt-bearer"


@dataclass
class CdrMockResult:
    status_code: int
    body: dict[str, Any]
    headers: dict[str, str] = field(default_factory=dict)
    decoded_hl7: str | None = None


def issue_mock_token(raw_form_body: str) -> CdrMockResult:
    """Validate RFC 7523 jwt-bearer form parameters and return an Apigee-shaped token response."""
    params = parse_qs(raw_form_body, keep_blank_values=False)
    grant_type = (params.get("grant_type") or [""])[0]
    assertion_type = (params.get("client_assertion_type") or [""])[0]
    assertion = (params.get("client_assertion") or [""])[0]

    if grant_type != "client_credentials" or assertion_type != JWT_CLIENT_ASSERTION_TYPE:
        return CdrMockResult(
            status_code=400,
            body={"error": "invalid_request", "error_description": "Invalid grant_type or client_assertion_type"},
        )
    if len(assertion.split(".")) != 3:
        return CdrMockResult(
            status_code=401,
            body={"error": "invalid_client", "error_description": "client_assertion must be a compact JWT"},
        )

    issued_at_ms = str(int(time.time() * 1000))
    return CdrMockResult(
        status_code=200,
        body={
            "access_token": f"mock-apigee-token-{uuid.uuid4().hex}",
            "expires_in": "3599",
            "token_type": "Bearer",
            "issued_at": issued_at_ms,
        },
    )


def handle_cdr_hl7(
    raw_body: str,
    authorization_header: str | None,
    api_key_header: str | None = None,
) -> CdrMockResult:
    """Validate bearer or API-key auth and ``{"message": {"data": "<b64>"}}`` and return a CDR Message JSON."""
    request_id = f"mock-cdr-{uuid.uuid4().hex[:12]}"
    headers = {"x-request-id": request_id}

    has_bearer = bool(authorization_header and authorization_header.startswith("Bearer "))
    has_api_key = bool(api_key_header and api_key_header.strip())
    if not has_bearer and not has_api_key:
        return CdrMockResult(
            status_code=401,
            headers=headers,
            body={"fault": {"faultstring": "Invalid Access Token"}},
        )

    try:
        payload = json.loads(raw_body)
    except ValueError:
        return CdrMockResult(
            status_code=400,
            headers=headers,
            body={"error": {"code": 400, "message": "Body is not valid JSON", "status": "INVALID_ARGUMENT"}},
        )

    message = payload.get("message") if isinstance(payload, dict) else None
    encoded = message.get("data") if isinstance(message, dict) else None
    if not isinstance(encoded, str) or not encoded.strip():
        return CdrMockResult(
            status_code=400,
            headers=headers,
            body={"error": {"code": 400, "message": "Missing message.data field", "status": "INVALID_ARGUMENT"}},
        )

    try:
        decoded_hl7 = base64.b64decode(encoded, validate=True).decode("utf-8")
    except Exception:
        return CdrMockResult(
            status_code=400,
            headers=headers,
            body={
                "error": {
                    "code": 400,
                    "message": "message.data is not valid base64 UTF-8",
                    "status": "INVALID_ARGUMENT",
                }
            },
        )

    if not decoded_hl7.startswith("MSH|"):
        return CdrMockResult(
            status_code=400,
            headers=headers,
            body={
                "error": {
                    "code": 400,
                    "message": "Decoded payload does not start with MSH|",
                    "status": "INVALID_ARGUMENT",
                }
            },
        )

    message_type = _extract_message_type(decoded_hl7)
    now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    msg_id = uuid.uuid4().hex
    return CdrMockResult(
        status_code=200,
        headers=headers,
        decoded_hl7=decoded_hl7,
        body={
            "name": f"projects/mock/locations/europe-west2/datasets/cdr/hl7V2Stores/wds/messages/{msg_id}",
            "data": encoded,
            "messageType": message_type,
            "createTime": now_iso,
        },
    )


def _extract_message_type(hl7_message: str) -> str:
    first_segment = hl7_message.split("\r", 1)[0]
    fields = first_segment.split("|")
    if len(fields) > 8 and fields[8]:
        return fields[8].split("^", 1)[0]
    return "HL7"
