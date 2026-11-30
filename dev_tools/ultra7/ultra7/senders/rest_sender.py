"""REST (HTTP) sender — POSTs a message body to a configured URL (with FHIR media types)."""
from __future__ import annotations

from ultra7.formats.fhir_dictionary import inspect_fhir
from ultra7.models import Endpoint, Message
from ultra7.senders.base import SendResult
from ultra7.senders.http_sender import HttpSender

_CONTENT_TYPES = {
    "hl7": "application/hl7-v2",
    "xml": "application/xml",
    "json": "application/json",
}


def _has_header(headers: dict[str, str], name: str) -> bool:
    target = name.lower()
    return any(k.lower() == target for k in headers)


class RestSender(HttpSender):
    """Sends a message as an HTTP POST body, auto-selecting FHIR media types when detected."""

    def send(self, endpoint: Endpoint, message: Message) -> SendResult:
        validation_error = self._validate_url(endpoint)
        if validation_error is not None:
            return validation_error

        headers = dict(endpoint.headers)
        fhir_info = inspect_fhir(message.content, message.format)
        if fhir_info.is_fhir:
            fhir_media = "application/fhir+xml" if message.format == "xml" else "application/fhir+json"
            if not _has_header(headers, "Content-Type"):
                headers["Content-Type"] = fhir_media
            if not _has_header(headers, "Accept"):
                headers["Accept"] = fhir_media
        elif not _has_header(headers, "Content-Type"):
            headers["Content-Type"] = _CONTENT_TYPES.get(message.format, "text/plain")

        return self._send_http(endpoint, message.content.encode("utf-8"), headers)
