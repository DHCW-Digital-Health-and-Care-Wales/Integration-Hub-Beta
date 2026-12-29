"""Exceptions raised by :mod:`lookup_client_lib`."""

from __future__ import annotations


class LookupClientError(Exception):
    """Base exception for lookup client failures."""


class LookupNotFoundError(LookupClientError):
    """Raised when ``lookup_service`` returns HTTP 404 (table or key not found)."""

    def __init__(self, message: str, *, table: str, error_code: str | None = None) -> None:
        super().__init__(message)
        self.table = table
        self.error_code = error_code


class LookupBackendError(LookupClientError):
    """Raised on configuration, authentication, transport, non-404 HTTP, or response-format errors."""

    def __init__(self, message: str, *, status_code: int | None = None) -> None:
        super().__init__(message)
        self.status_code = status_code
