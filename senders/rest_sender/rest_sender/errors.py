"""Delivery failure categories raised by the REST sender client.

The application maps each category to a Service Bus outcome:
  - PermanentDeliveryError      -> dead-letter (retrying cannot help)
  - AuthorizationDeliveryError  -> alert, abandon (fix credentials, then redrive)
  - TransientDeliveryError      -> abandon (retries already exhausted in the client)
  - UnconfirmedDeliveryError    -> dead-letter (target accepted the message; resending would duplicate it)
"""
from __future__ import annotations


class DeliveryError(Exception):
    """Base class for all delivery failures."""


class PermanentDeliveryError(DeliveryError):
    """Target API rejected the message (e.g. 400, 404, 409, 422 on submission) or reported an error OperationOutcome."""

    def __init__(self, status_code: int, detail: str) -> None:
        super().__init__(f"HTTP {status_code}: {detail}")
        self.status_code = status_code
        self.detail = detail


class AuthorizationDeliveryError(DeliveryError):
    """Credentials were rejected (401/403) or a token could not be obtained."""

    def __init__(self, status_code: int, detail: str) -> None:
        super().__init__(f"HTTP {status_code}: {detail}")
        self.status_code = status_code
        self.detail = detail


class TransientDeliveryError(DeliveryError):
    """Delivery failed before the target accepted the message (network, 429/5xx) after all attempts."""


class UnconfirmedDeliveryError(DeliveryError):
    """Target accepted the message (202) but its outcome could not be confirmed.

    Promptly treats every submission as a new message, so this must never be retried by resending;
    the traceId and status URL let an operator check the outcome before any deliberate redrive.
    """

    def __init__(self, trace_id: str, status_url: str, detail: str) -> None:
        super().__init__(f"Accepted but unconfirmed (traceId {trace_id}, statusUrl {status_url}): {detail}")
        self.trace_id = trace_id
        self.status_url = status_url
        self.detail = detail
