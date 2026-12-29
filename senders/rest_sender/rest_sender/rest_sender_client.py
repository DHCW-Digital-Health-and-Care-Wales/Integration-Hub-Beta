"""Outbound REST sender client supporting multiple delivery profiles.

Profiles:
  - ``fhir_async``  : Promptly FHIR ``$process-message`` asynchronous pattern (POST -> 202 Accepted
                      with a status URL -> poll GET until processing completes). Supports both the
                      IG form (``Content-Location`` header + bare ``OperationOutcome``) and
                      Promptly's status wrapper (``statusUrl`` in the 202 JSON body + ``status``,
                      ``details.currentStage``, and ``details.operationOutcome``). Status
                      ``VALIDATED`` counts as delivered. After a 202 the bundle is never resent
                      (Promptly treats each submission as a new message): if the outcome cannot be
                      confirmed, ``UnconfirmedDeliveryError`` is raised. Polls are at least
                      ``poll_interval_seconds`` apart (Promptly asks for no more than one per 10s).
  - ``cdr_hl7_b64`` : NHS Wales Apigee CDR HL7v2 ingestion (base64-encoded UTF-8 ER7 wrapped in
                      ``{"message": {"data": "..."}}`` -> synchronous 200/201 JSON response
                      containing a Google Cloud Healthcare ``Message`` resource ``name``).

Shared retry policy (applies to every HTTP request):
  - 429: wait for ``Retry-After`` (capped), then retry
  - 5xx / network errors / timeouts: exponential backoff, up to ``max_attempts``
  - 401: one retry with a fresh token when the auth provider supports it, otherwise fail
  - 400 / 403 / 404 / 409 / 422 and any other 4xx: never retried
  - ``fhir_async`` only: a 404 from the status URL after a 202 is reported as unconfirmed, not
    rejected, because the bundle was already accepted
"""
from __future__ import annotations

import base64
import json
import logging
import time
from typing import Any, Callable, Optional, Type
from urllib.parse import urljoin, urlparse

import requests

from rest_sender.app_config import PROFILE_CDR_HL7_B64, PROFILE_FHIR_ASYNC, VALID_PROFILES
from rest_sender.auth import AuthProvider
from rest_sender.errors import (
    AuthorizationDeliveryError,
    PermanentDeliveryError,
    TransientDeliveryError,
    UnconfirmedDeliveryError,
)

logger = logging.getLogger(__name__)

FHIR_JSON = "application/fhir+json"
APP_JSON = "application/json"
MAX_DETAIL_LENGTH = 500
# FHIR validation outcomes list one issue per failing element, and the useful one is often not the
# first (a closed-slice failure is reported before the reason the slice did not match). Keep enough
# to see every issue; App Insights accepts trace messages up to 32k characters.
MAX_OUTCOME_DETAIL_LENGTH = 8000
ERROR_SEVERITIES = {"error", "fatal"}
COMPLETE_STAGE = "COMPLETE"
# Promptly: passed validation and accepted for integration. Its onward integration may sit in the
# INTEGRATION stage, so this (not COMPLETE) is our delivered point.
VALIDATED_STATUS = "VALIDATED"
DEFAULT_POLL_INTERVAL_SECONDS = 10.0


class RestSenderClient:
    def __init__(
        self,
        endpoint_url: str,
        auth: AuthProvider,
        profile: str = PROFILE_FHIR_ASYNC,
        timeout_seconds: int = 30,
        max_attempts: int = 3,
        backoff_seconds: float = 2.0,
        max_retry_after_seconds: float = 60.0,
        poll_interval_seconds: float = DEFAULT_POLL_INTERVAL_SECONDS,
        poll_timeout_seconds: float = 120.0,
        allow_insecure_http: bool = False,
        session: requests.Session | None = None,
        sleep: Callable[[float], None] = time.sleep,
        monotonic: Callable[[], float] = time.monotonic,
    ) -> None:
        if max_attempts < 1:
            raise ValueError("max_attempts must be at least 1")
        if profile not in VALID_PROFILES:
            raise ValueError(f"Unsupported sender profile: {profile}")
        scheme = urlparse(endpoint_url).scheme.lower()
        if scheme != "https" and not (allow_insecure_http and scheme == "http"):
            raise ValueError("REST endpoint must use HTTPS")

        self.endpoint_url = endpoint_url
        self.profile = profile
        self._auth = auth
        self._timeout_seconds = timeout_seconds
        self._max_attempts = max_attempts
        self._backoff_seconds = backoff_seconds
        self._max_retry_after_seconds = max_retry_after_seconds
        self._poll_interval_seconds = poll_interval_seconds
        self._poll_timeout_seconds = poll_timeout_seconds
        self._session = session or requests.Session()
        self._sleep = sleep
        self._monotonic = monotonic

    def send(self, payload: str) -> None:
        """Deliver ``payload`` using the configured delivery profile."""
        if self.profile == PROFILE_CDR_HL7_B64:
            self.send_cdr_hl7(payload)
        else:
            self.send_bundle(payload)

    def send_bundle(self, bundle_json: str) -> None:
        """Submit a FHIR message Bundle and wait for Promptly to finish processing it.

        Raises:
            PermanentDeliveryError: rejected by target; do not retry.
            AuthorizationDeliveryError: credentials rejected before the message was accepted.
            TransientDeliveryError: the message was not accepted; safe to resend.
            UnconfirmedDeliveryError: accepted (202) but the outcome is unknown; never resend.
        """
        response = self._request("POST", self.endpoint_url, data=bundle_json.encode("utf-8"), media_type=FHIR_JSON)

        if response.status_code == 202:
            trace_id = _body_field(response, "traceId") or "n/a"
            logger.info("Promptly accepted message — traceId: %s", trace_id)
            status_url = ""
            try:
                status_url = self._resolve_status_url(response)
                self._poll(status_url)
            except (TransientDeliveryError, AuthorizationDeliveryError) as exc:
                raise UnconfirmedDeliveryError(trace_id, status_url or "n/a", str(exc)) from exc
            logger.info("Promptly confirmed message — traceId: %s", trace_id)
        elif response.status_code == 200:
            if not self._check_outcome(response):
                raise TransientDeliveryError("200 response reported processing still in progress")
        else:
            self._raise_for_status(response)

    def send_cdr_hl7(self, hl7_message: str) -> dict[str, Any]:
        """Submit an HL7v2 ER7 message to the Apigee CDR endpoint wrapped in base64 JSON.

        Returns non-PII delivery metadata (``name``, ``messageType``, ``createTime``, ``request_id``).
        Never logs ``data``, ``patientIds``, ``schematizedData``, or raw HL7 content.
        """
        raw_bytes = hl7_message.encode("utf-8")
        encoded = base64.b64encode(raw_bytes).decode("ascii")
        body = json.dumps({"message": {"data": encoded}}).encode("utf-8")
        logger.info(
            "Sending Base64-encoded HL7 to CDR — raw_bytes=%d, base64_chars=%d, json_bytes=%d",
            len(raw_bytes),
            len(encoded),
            len(body),
        )
        response = self._request("POST", self.endpoint_url, data=body, media_type=APP_JSON)

        if response.status_code not in (200, 201):
            self._raise_for_status(response, redact_body=True)

        return self._check_cdr_response(response)

    @staticmethod
    def _check_cdr_response(response: requests.Response) -> dict[str, Any]:
        """Validate the Google Cloud Healthcare Message JSON returned by Apigee CDR."""
        try:
            body = response.json()
        except ValueError as exc:
            raise TransientDeliveryError("CDR 200 response did not contain valid JSON") from exc

        if not isinstance(body, dict):
            raise TransientDeliveryError("CDR 200 response JSON was not an object")

        name = body.get("name")
        if not isinstance(name, str) or not name.strip():
            raise TransientDeliveryError("CDR 200 response did not contain a non-empty 'name'")

        # Extract strictly non-PII audit metadata — NEVER log data, patientIds, or schematizedData.
        metadata = {
            "request_id": response.headers.get("x-request-id") or response.headers.get("X-Request-Id") or "",
            "name": name,
            "messageType": body.get("messageType") or "",
            "createTime": body.get("createTime") or "",
        }
        logger.info(
            "CDR accepted HL7 message — request_id=%s, name=%s, messageType=%s, createTime=%s",
            metadata["request_id"],
            metadata["name"],
            metadata["messageType"],
            metadata["createTime"],
        )
        return metadata

    def _resolve_status_url(self, response: requests.Response) -> str:
        location = response.headers.get("Content-Location") or _body_field(response, "statusUrl")
        if not location:
            raise TransientDeliveryError("202 Accepted without a status URL (Content-Location or statusUrl)")
        status_url = urljoin(self.endpoint_url, location)
        # Credentials are sent to the status URL, so require the configured endpoint's origin.
        endpoint = urlparse(self.endpoint_url)
        status = urlparse(status_url)
        if (status.scheme.lower(), status.netloc.lower()) != (endpoint.scheme.lower(), endpoint.netloc.lower()):
            raise PermanentDeliveryError(202, "Status URL origin differs from the configured endpoint")
        return status_url

    def _poll(self, status_url: str) -> None:
        deadline = self._monotonic() + self._poll_timeout_seconds
        while True:
            response = self._request("GET", status_url, deadline=deadline, media_type=FHIR_JSON)
            if response.status_code == 200:
                if self._check_outcome(response):
                    return
            elif response.status_code == 404:
                # The bundle was already accepted (202); a missing status record (e.g. Promptly
                # unavailable or the record expired) says nothing about whether it was rejected.
                raise TransientDeliveryError(
                    f"Status URL returned HTTP 404 - outcome unknown: {_summarise_outcome(response)}"
                )
            elif response.status_code != 202:
                self._raise_for_status(response)

            # Retry-After can lengthen the wait but never shorten it below the poll interval.
            delay = max(self._retry_after_seconds(response) or 0.0, self._poll_interval_seconds)
            delay = min(delay, max(self._max_retry_after_seconds, self._poll_interval_seconds))
            if self._monotonic() + delay > deadline:
                raise TransientDeliveryError(
                    f"Processing not complete after {self._poll_timeout_seconds:.0f}s "
                    f"(X-Progress: {response.headers.get('X-Progress', 'n/a')})"
                )
            logger.debug("Message still processing; polling again in %.1fs", delay)
            self._sleep(delay)

    def _request(
        self,
        method: str,
        url: str,
        data: Optional[bytes] = None,
        deadline: Optional[float] = None,
        media_type: str = FHIR_JSON,
    ) -> requests.Response:
        """Send with retries; a deadline (monotonic seconds) bounds timeouts and waits so polling cannot overrun."""
        last_error = "no attempts made"
        token_refreshed = False
        attempt = 1
        while attempt <= self._max_attempts:
            timeout: float = self._timeout_seconds
            if deadline is not None:
                remaining = deadline - self._monotonic()
                if remaining <= 0:
                    raise TransientDeliveryError(
                        f"Polling deadline reached before {method} could complete: {last_error}"
                    )
                timeout = min(timeout, remaining)
            headers = {"Accept": media_type, **self._auth.headers()}
            if data is not None:
                headers["Content-Type"] = media_type

            try:
                response = self._session.request(
                    method, url, data=data, headers=headers,
                    timeout=timeout, allow_redirects=False,
                )
            except requests.exceptions.RequestException as exc:
                last_error = f"{type(exc).__name__}: {exc}"
                logger.warning("%s %s failed (attempt %d/%d): %s", method, url, attempt, self._max_attempts, last_error)
                self._backoff(attempt, deadline)
                attempt += 1
                continue

            status = response.status_code
            if status == 401 and not token_refreshed and self._auth.invalidate():
                token_refreshed = True
                logger.warning("Received 401; retrying once with fresh credentials")
                continue
            if status == 429:
                last_error = "HTTP 429 Too Many Requests"
                delay = self._retry_after_seconds(response) or self._backoff_delay(attempt)
                logger.warning("Rate limited (attempt %d/%d); waiting %.1fs", attempt, self._max_attempts, delay)
                if attempt < self._max_attempts:
                    self._wait(min(delay, self._max_retry_after_seconds), deadline)
                attempt += 1
                continue
            if status >= 500:
                detail = (
                    _summarise_cdr_error(response)
                    if self.profile == PROFILE_CDR_HL7_B64
                    else _summarise_outcome(response)
                )
                last_error = f"HTTP {status}: {detail}"
                logger.warning("%s %s returned %d (attempt %d/%d)", method, url, status, attempt, self._max_attempts)
                self._backoff(attempt, deadline)
                attempt += 1
                continue
            return response

        raise TransientDeliveryError(f"{method} failed after {self._max_attempts} attempt(s): {last_error}")

    def _backoff_delay(self, attempt: int) -> float:
        return self._backoff_seconds * (2 ** (attempt - 1))

    def _backoff(self, attempt: int, deadline: Optional[float] = None) -> None:
        if attempt < self._max_attempts:
            self._wait(self._backoff_delay(attempt), deadline)

    def _wait(self, delay: float, deadline: Optional[float]) -> None:
        if deadline is not None and self._monotonic() + delay >= deadline:
            raise TransientDeliveryError("Polling deadline would be exceeded while waiting to retry")
        self._sleep(delay)

    @staticmethod
    def _retry_after_seconds(response: requests.Response) -> float | None:
        value = response.headers.get("Retry-After")
        if value is None:
            return None
        try:
            seconds = float(value)
        except ValueError:
            return None
        return seconds if seconds > 0 else None

    @staticmethod
    def _raise_for_status(response: requests.Response, redact_body: bool = False) -> None:
        status = response.status_code
        detail = _summarise_cdr_error(response) if redact_body else _summarise_outcome(response)
        if status in (401, 403):
            raise AuthorizationDeliveryError(status, detail)
        raise PermanentDeliveryError(status, detail)

    @staticmethod
    def _check_outcome(response: requests.Response) -> bool:
        """Return True when processing completed successfully, False while it is still in progress.

        A 200 only means the status call succeeded; the OperationOutcome says whether processing did.
        Accepts a bare OperationOutcome (IG) or Promptly's status wrapper.
        """
        try:
            body = response.json()
        except ValueError as exc:
            raise TransientDeliveryError("200 response did not contain a valid OperationOutcome") from exc
        if not isinstance(body, dict):
            raise TransientDeliveryError("200 response did not contain an OperationOutcome")
        if body.get("resourceType") == "OperationOutcome":
            if _has_error_issue(body):
                raise PermanentDeliveryError(response.status_code, _summarise_outcome(response))
            return True

        details = body.get("details")
        if not isinstance(details, dict) or "currentStage" not in details:
            raise TransientDeliveryError("200 response did not contain an OperationOutcome")

        outcome = details.get("operationOutcome")
        status = str(body.get("status") or "")
        stage = details.get("currentStage")
        trace = f"traceId {body.get('traceId', 'n/a')}"
        if isinstance(outcome, dict) and _has_error_issue(outcome):
            raise PermanentDeliveryError(response.status_code, f"{status} ({trace}): {_summarise_body(outcome)}")
        if "FAIL" in status.upper():
            raise PermanentDeliveryError(response.status_code, f"{status} ({trace}): {body.get('message', '')}")
        if status.upper() == VALIDATED_STATUS:
            logger.info("Promptly validated message (%s, stage %s)", trace, stage)
            return True
        if stage != COMPLETE_STAGE:
            logger.debug("Promptly status %s, stage %s", status, stage)
            return False
        if not isinstance(outcome, dict):
            raise TransientDeliveryError(f"Processing completed with status {status!r} but no OperationOutcome")
        return True

    def close(self) -> None:
        self._session.close()

    def __enter__(self) -> "RestSenderClient":
        return self

    def __exit__(
        self,
        exc_type: Optional[Type[BaseException]],
        exc_val: Optional[BaseException],
        exc_tb: Optional[Any],
    ) -> None:
        self.close()


def _body_field(response: requests.Response, name: str) -> Optional[str]:
    """Read a top-level string field from a JSON response body, if present."""
    try:
        body = response.json()
    except ValueError:
        return None
    value = body.get(name) if isinstance(body, dict) else None
    return value if isinstance(value, str) and value else None


def _has_error_issue(outcome: dict[str, Any]) -> bool:
    issues = outcome.get("issue") or []
    return any(isinstance(i, dict) and i.get("severity") in ERROR_SEVERITIES for i in issues)


def _summarise_outcome(response: requests.Response) -> str:
    """Condense an OperationOutcome (or raw body) into a short log-safe string."""
    try:
        body = response.json()
    except ValueError:
        return (response.text or response.reason or "no body")[:MAX_OUTCOME_DETAIL_LENGTH]
    return _summarise_body(body)


def _summarise_body(body: Any) -> str:
    parts: list[str] = []
    issues = body.get("issue", []) if isinstance(body, dict) else []
    for issue in issues:
        if not isinstance(issue, dict):
            continue
        text = (issue.get("details") or {}).get("text") or issue.get("diagnostics") or ""
        where = issue.get("expression") or issue.get("location") or []
        at = f" @ {', '.join(str(w) for w in where)}" if isinstance(where, list) and where else ""
        parts.append(f"{issue.get('severity', '?')}/{issue.get('code', '?')}{at}: {text}".strip())
    summary = f"{len(parts)} issue(s): " + " | ".join(parts) if parts else json.dumps(body)
    return summary[:MAX_OUTCOME_DETAIL_LENGTH]


def _summarise_cdr_error(response: requests.Response) -> str:
    """Extract a concise, PII-safe error summary from an Apigee / Google Cloud Healthcare error response.

    Omit free-text fields (``error.message``, ``fault.faultstring``) because they can echo
    rejected patient identifiers or HL7 fields; retain only request IDs and structured status/code values.
    """
    request_id = response.headers.get("x-request-id") or response.headers.get("X-Request-Id") or ""
    prefix = f"[x-request-id={request_id}] " if request_id else ""
    try:
        body = response.json()
    except ValueError:
        return f"{prefix}{response.reason or 'non-JSON error response'}"[:MAX_DETAIL_LENGTH]

    if isinstance(body, dict):
        # Google Cloud Healthcare error shape: {"error": {"code": ..., "status": ..., "message": ...}}
        err = body.get("error")
        if isinstance(err, dict):
            status_code = err.get("status") or err.get("code")
            if status_code:
                return f"{prefix}{status_code}"[:MAX_DETAIL_LENGTH]
        # Apigee fault shape: {"fault": {"faultstring": ..., "detail": {"errorcode": ...}}}
        fault = body.get("fault")
        if isinstance(fault, dict):
            detail = fault.get("detail")
            error_code = detail.get("errorcode") if isinstance(detail, dict) else None
            if error_code:
                return f"{prefix}{error_code}"[:MAX_DETAIL_LENGTH]
    return f"{prefix}{response.reason or 'error response'}"[:MAX_DETAIL_LENGTH]
