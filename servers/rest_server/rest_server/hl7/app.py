"""Builds the ``hl7`` pipeline's FastAPI application from a pre-wired runtime context."""
from __future__ import annotations

import logging
from contextlib import AbstractAsyncContextManager
from typing import Callable, Optional

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from rest_server.hl7.api_constant import ApiConstants
from rest_server.hl7.routes import health, messages
from rest_server.hl7.runtime import Hl7RuntimeContext

logger = logging.getLogger(__name__)

LifespanFactory = Callable[[FastAPI], AbstractAsyncContextManager[None]]

# Worst-case UTF-8 expansion in valid JSON: 1 ASCII byte can be escaped as ``\u0041`` (6 bytes).
# Combined with wrapper headroom for ``{"messageContent": "..."}``, this prevents false-positive
# wire rejections on Unicode-escaped payloads while still bounding memory before JSON parsing.
# Exact decoded-content size enforcement still runs inside ``receive_hl7_message``.
JSON_ESCAPE_EXPANSION_FACTOR = 6
JSON_ENVELOPE_OVERHEAD_BYTES = 4096
_BODY_METHODS = frozenset({"POST", "PUT", "PATCH"})


def max_hl7_wire_body_bytes(max_request_size_bytes: int) -> int:
    """Return the raw HTTP wire-size cap corresponding to a decoded ``max_request_size_bytes`` limit."""
    return max_request_size_bytes * JSON_ESCAPE_EXPANSION_FACTOR + JSON_ENVELOPE_OVERHEAD_BYTES


class _BodyTooLargeError(Exception):
    """Internal control-flow signal raised when a streaming request body exceeds the wire cap."""


class _BodySizeLimitMiddleware:
    """Reject oversized HTTP request bodies while streaming, before FastAPI/Pydantic buffers JSON."""

    def __init__(self, app: ASGIApp, max_body_bytes: int) -> None:
        self.app = app
        self._max_body_bytes = max_body_bytes

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or scope.get("method") not in _BODY_METHODS:
            await self.app(scope, receive, send)
            return

        if self._content_length_exceeds_limit(scope):
            logger.warning("Rejected oversize request via Content-Length (wire limit: %s bytes)", self._max_body_bytes)
            await self._send_too_large(scope, receive, send)
            return

        received = 0
        exceeded = False
        too_large_sent = False

        async def limited_receive() -> Message:
            nonlocal received, exceeded
            message = await receive()
            if message["type"] == "http.request":
                received += len(message.get("body", b""))
                if received > self._max_body_bytes:
                    exceeded = True
                    logger.warning(
                        "Rejected oversize streaming request (wire limit: %s bytes)",
                        self._max_body_bytes,
                    )
                    raise _BodyTooLargeError()
            return message

        async def limited_send(message: Message) -> None:
            nonlocal too_large_sent
            if exceeded:
                if not too_large_sent:
                    too_large_sent = True
                    await self._send_too_large(scope, receive, send)
                return
            await send(message)

        try:
            await self.app(scope, limited_receive, limited_send)
        except _BodyTooLargeError:
            if not too_large_sent:
                too_large_sent = True
                await self._send_too_large(scope, receive, send)

    def _content_length_exceeds_limit(self, scope: Scope) -> bool:
        for name, value in scope.get("headers", ()):
            if name.lower() == b"content-length":
                try:
                    return int(value) > self._max_body_bytes
                except ValueError:
                    return False
        return False

    async def _send_too_large(self, scope: Scope, receive: Receive, send: Send) -> None:
        response = JSONResponse(
            status_code=400,
            content={"StatusCode": 400, "ErrorMessage": "Message exceeds the maximum allowed size."},
        )
        await response(scope, receive, send)


def create_hl7_app(context: Hl7RuntimeContext, lifespan: Optional[LifespanFactory] = None) -> FastAPI:
    swagger_enabled = context.config.swagger_enabled

    app = FastAPI(
        title=ApiConstants.APPLICATION_NAME,
        version=ApiConstants.VERSION,
        docs_url="/docs" if swagger_enabled else None,
        redoc_url="/redoc" if swagger_enabled else None,
        openapi_url="/openapi.json" if swagger_enabled else None,
        lifespan=lifespan,
    )
    app.state.context = context

    @app.exception_handler(RequestValidationError)
    async def handle_request_validation_error(request: Request, exc: RequestValidationError) -> JSONResponse:
        # Malformed / missing request body → 400 (not FastAPI's default 422).
        return JSONResponse(
            status_code=400,
            content={"StatusCode": 400, "ErrorMessage": "Invalid or missing request body."},
        )

    app.include_router(health.router)
    app.include_router(messages.router)
    app.add_middleware(
        _BodySizeLimitMiddleware,
        max_body_bytes=max_hl7_wire_body_bytes(context.config.max_request_size_bytes),
    )

    return app
