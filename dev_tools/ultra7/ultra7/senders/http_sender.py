"""Shared HTTP sender base class for REST and SOAP protocol clients."""
from __future__ import annotations

import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

from ultra7.formats.fhir_dictionary import parse_operation_outcome
from ultra7.models import Endpoint
from ultra7.senders.base import SendResult

_ALLOWED_SCHEMES = {"http", "https"}


def _extract_headers(headers_obj: object) -> dict[str, str]:
    if headers_obj is None or not hasattr(headers_obj, "items"):
        return {}
    return {str(k): str(v) for k, v in headers_obj.items()}  # type: ignore[union-attr]


def _origin_key(url: str) -> tuple[str, str, int | None]:
    parts = urllib.parse.urlsplit(url)
    scheme = parts.scheme.lower()
    host = (parts.hostname or "").lower()
    try:
        port = parts.port
    except ValueError:
        port = None
    if port is None:
        port = 443 if scheme == "https" else (80 if scheme == "http" else None)
    return (scheme, host, port)


class _SameOriginRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Reject cross-origin or HTTPS-to-HTTP downgrade redirects when polling with credentials."""

    def __init__(self, expected_origin: tuple[str, str, int | None]) -> None:
        super().__init__()
        self._expected_origin = expected_origin

    def redirect_request(
        self,
        req: urllib.request.Request,
        fp: Any,
        code: int,
        msg: str,
        headers: Any,
        newurl: str,
    ) -> urllib.request.Request | None:
        resolved = urllib.parse.urljoin(req.full_url, newurl)
        if _origin_key(resolved) != self._expected_origin:
            raise urllib.error.URLError(
                f"Blocked cross-origin redirect during status polling: {resolved}"
            )
        return super().redirect_request(req, fp, code, msg, headers, resolved)


def poll_status_url(
    base_url: str,
    content_location: str,
    headers: dict[str, str] | None = None,
    timeout_seconds: float = 5.0,
    origin_url: str | None = None,
) -> SendResult:
    """Perform a single same-origin HTTP GET against an async FHIR Content-Location status URL."""
    boundary_url = origin_url or base_url
    target = urllib.parse.urljoin(base_url, content_location.strip())
    scheme = urllib.parse.urlsplit(target).scheme.lower()
    if scheme not in _ALLOWED_SCHEMES:
        return SendResult(
            ok=False, latency_ms=0.0, response_summary="", error=f"Unsupported status URL scheme: {scheme}"
        )

    expected_origin = _origin_key(boundary_url)
    if _origin_key(target) != expected_origin:
        return SendResult(
            ok=False,
            latency_ms=0.0,
            response_summary="",
            error="Status URL origin differs from the originating endpoint (credentials not forwarded)",
            request_url=target,
            origin_url=boundary_url,
            request_headers=dict(headers or {}),
        )

    req_headers = dict(headers or {})
    if not any(k.lower() == "accept" for k in req_headers):
        req_headers["Accept"] = "application/fhir+json, application/json;q=0.9, */*;q=0.5"
    request = urllib.request.Request(target, headers=req_headers, method="GET")
    opener = urllib.request.build_opener(_SameOriginRedirectHandler(expected_origin))
    start = time.monotonic()
    try:
        with opener.open(request, timeout=timeout_seconds) as response:
            body = response.read().decode("utf-8", errors="replace")
            status = response.status
            resp_headers = _extract_headers(response.headers)
            effective_url = response.geturl() or target
    except urllib.error.HTTPError as exc:
        latency_ms = (time.monotonic() - start) * 1000
        body = exc.read().decode("utf-8", errors="replace")
        resp_headers = _extract_headers(exc.headers)
        effective_url = exc.geturl() or target
        outcome = parse_operation_outcome(body)
        err = f"HTTP {exc.code} — {outcome.primary_text}" if outcome else f"HTTP {exc.code}"
        return SendResult(
            ok=False,
            latency_ms=latency_ms,
            response_summary=body,
            error=err,
            status_code=exc.code,
            response_headers=resp_headers,
            request_url=effective_url,
            origin_url=boundary_url,
            request_headers=dict(headers or {}),
        )
    except (urllib.error.URLError, OSError, TimeoutError) as exc:
        latency_ms = (time.monotonic() - start) * 1000
        return SendResult(
            ok=False,
            latency_ms=latency_ms,
            response_summary="",
            error=str(exc),
            request_url=target,
            origin_url=boundary_url,
            request_headers=dict(headers or {}),
        )

    latency_ms = (time.monotonic() - start) * 1000
    outcome = parse_operation_outcome(body)
    if outcome is not None and outcome.has_error:
        return SendResult(
            ok=False,
            latency_ms=latency_ms,
            response_summary=f"HTTP {status}: {body}",
            error=f"HTTP {status} OperationOutcome — {outcome.primary_text}",
            status_code=status,
            response_headers=resp_headers,
            request_url=effective_url,
            origin_url=boundary_url,
            request_headers=dict(headers or {}),
        )
    return SendResult(
        ok=True,
        latency_ms=latency_ms,
        response_summary=f"HTTP {status}: {body}",
        status_code=status,
        response_headers=resp_headers,
        request_url=effective_url,
        origin_url=boundary_url,
        request_headers=dict(headers or {}),
    )


class HttpSender:
    """Base class for HTTP-based senders (REST, SOAP)."""

    def _validate_url(self, endpoint: Endpoint) -> SendResult | None:
        """Validate the endpoint URL. Returns an error SendResult if invalid, None if valid."""
        if not endpoint.url:
            return SendResult(ok=False, latency_ms=0.0, response_summary="", error="URL is required")

        parsed_scheme = endpoint.url.split("://", 1)[0].lower()
        if parsed_scheme not in _ALLOWED_SCHEMES:
            return SendResult(
                ok=False, latency_ms=0.0, response_summary="", error=f"Unsupported URL scheme: {parsed_scheme}"
            )
        return None

    def _send_http(
        self, endpoint: Endpoint, body: bytes, headers: dict[str, str]
    ) -> SendResult:
        """Send an HTTP POST request and return the result (including FHIR OperationOutcome parsing)."""
        request = urllib.request.Request(
            endpoint.url,
            data=body,
            headers=headers,
            method="POST",
        )
        headers_snapshot = dict(headers)

        start = time.monotonic()
        try:
            with urllib.request.urlopen(request, timeout=endpoint.timeout_seconds) as response:  # noqa: S310  # nosec B310
                response_body = response.read().decode("utf-8", errors="replace")
                status = response.status
                resp_headers = _extract_headers(response.headers)
                effective_url = response.geturl() or endpoint.url
        except urllib.error.HTTPError as exc:
            latency_ms = (time.monotonic() - start) * 1000
            response_body = exc.read().decode("utf-8", errors="replace")
            resp_headers = _extract_headers(exc.headers)
            effective_url = exc.geturl() or endpoint.url
            outcome = parse_operation_outcome(response_body)
            error_msg = f"HTTP {exc.code} — {outcome.primary_text}" if outcome else f"HTTP {exc.code}"
            return SendResult(
                ok=False,
                latency_ms=latency_ms,
                response_summary=response_body,
                error=error_msg,
                status_code=exc.code,
                response_headers=resp_headers,
                request_url=effective_url,
                origin_url=endpoint.url,
                request_headers=headers_snapshot,
            )
        except (urllib.error.URLError, OSError, TimeoutError) as exc:
            latency_ms = (time.monotonic() - start) * 1000
            return SendResult(
                ok=False,
                latency_ms=latency_ms,
                response_summary="",
                error=str(exc),
                request_url=endpoint.url,
                origin_url=endpoint.url,
                request_headers=headers_snapshot,
            )

        latency_ms = (time.monotonic() - start) * 1000
        outcome = parse_operation_outcome(response_body)
        if outcome is not None and outcome.has_error:
            return SendResult(
                ok=False,
                latency_ms=latency_ms,
                response_summary=f"HTTP {status}: {response_body}",
                error=f"HTTP {status} OperationOutcome — {outcome.primary_text}",
                status_code=status,
                response_headers=resp_headers,
                request_url=effective_url,
                origin_url=endpoint.url,
                request_headers=headers_snapshot,
            )

        return SendResult(
            ok=True,
            latency_ms=latency_ms,
            response_summary=f"HTTP {status}: {response_body}",
            status_code=status,
            response_headers=resp_headers,
            request_url=effective_url,
            origin_url=endpoint.url,
            request_headers=headers_snapshot,
        )
