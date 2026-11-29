from __future__ import annotations

import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from lookup_service import __version__
from lookup_service.api import health, lookup, tables
from lookup_service.config import Settings
from lookup_service.errors import LookupServiceError, UploadTooLargeError
from lookup_service.gui import pages
from lookup_service.models import ErrorResponse
from lookup_service.resolver import LookupResolver
from lookup_service.security import SigningKeyProvider, TokenVerifier
from lookup_service.seed import import_missing_seed_tables
from lookup_service.store.base import TableStore
from lookup_service.store.cosmos_store import CosmosTableStore
from lookup_service.store.file_store import FileTableStore

logger = logging.getLogger(__name__)

APPLICATION_NAME = "Integration Hub Lookup Service"
VERSION = __version__
STATIC_DIR = Path(__file__).resolve().parent / "gui" / "static"
# Headroom above LOOKUP_MAX_UPLOAD_MB for multipart boundaries and JSON form fields (definition/mapping).
MULTIPART_OVERHEAD_BYTES = 256 * 1024
_BODY_METHODS = frozenset({"POST", "PUT", "PATCH"})


class _UploadSizeLimitMiddleware:
    """Reject oversized write bodies before Starlette buffers multipart uploads to disk."""

    def __init__(self, app: ASGIApp, max_body_bytes: int, max_upload_mb: int) -> None:
        self.app = app
        self._max_body_bytes = max_body_bytes
        self._max_upload_mb = max_upload_mb

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or scope.get("method") not in _BODY_METHODS:
            await self.app(scope, receive, send)
            return

        if self._content_length_exceeds_limit(scope):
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
                    raise UploadTooLargeError(f"File exceeds the {self._max_upload_mb} MB upload limit")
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
        except UploadTooLargeError:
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
            status_code=UploadTooLargeError.status_code,
            content={
                "error": UploadTooLargeError.error_code,
                "detail": f"File exceeds the {self._max_upload_mb} MB upload limit",
                "table": None,
            },
        )
        await response(scope, receive, send)


def build_store(settings: Settings) -> TableStore:
    """Cosmos when COSMOS_ENDPOINT is set; otherwise read-only tables from the seed files (none if unset)."""
    if settings.cosmos_endpoint:
        return CosmosTableStore(settings)
    if settings.seed_dir is None:
        logger.warning("Neither COSMOS_ENDPOINT nor LOOKUP_SEED_DIR is set; serving no tables")
        return FileTableStore({})
    logger.info("COSMOS_ENDPOINT not set; serving read-only tables from %s", settings.seed_dir)
    return FileTableStore.load(settings.seed_dir)


def create_app(
    settings: Settings | None = None,
    store: TableStore | None = None,
    signing_keys: SigningKeyProvider | None = None,
) -> FastAPI:
    """Build the FastAPI application.

    Args:
        settings: Configuration; read from the environment when omitted. Refused (RuntimeError) if the
            authentication configuration is unsafe.
        store: Pre-built table store (tests). When omitted, one is built from settings during startup.
            Either way, startup seeds a writable store and loads tables; the app reports not-ready
            until that completes.
        signing_keys: Token signing-key source (tests); defaults to the tenant's cached JWKS endpoint.
    """
    settings = settings or Settings.from_env()
    settings.validate()
    if settings.unauthenticated_deployment:
        logger.warning(
            "AUTHENTICATION IS DISABLED in %s (LOOKUP_AUTH_DISABLED): every caller can read, upload and change "
            "tables as Lookup.Admin. For the unauthenticated trial only; never use with real data.",
            settings.environment,
        )

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        owns_store = store is None
        active_store = store or build_store(settings)
        await active_store.open()
        try:
            await import_missing_seed_tables(active_store, settings.seed_dir)
            resolver = LookupResolver(active_store, settings.default_ttl_seconds, settings.cache_max_entries)
            await resolver.start()
            app.state.resolver = resolver
            yield
        finally:
            app.state.resolver = None
            if owns_store:
                await active_store.close()

    app = FastAPI(
        title=APPLICATION_NAME,
        version=VERSION,
        lifespan=lifespan,
        docs_url="/docs" if settings.swagger_enabled else None,
        redoc_url=None,
        openapi_url="/openapi.json" if settings.swagger_enabled else None,
    )
    app.state.settings = settings
    app.state.resolver = None
    app.state.token_verifier = (
        TokenVerifier(settings.auth_tenant_id or "", settings.auth_audience or "", signing_keys)
        if settings.auth_enabled
        else None
    )

    @app.exception_handler(LookupServiceError)
    async def handle_lookup_error(request: Request, exc: LookupServiceError) -> JSONResponse:
        body = ErrorResponse(error=exc.error_code, detail=exc.detail, table=exc.table, errors=exc.errors)
        content = body.model_dump()
        if body.errors is None:
            content.pop("errors")
        return JSONResponse(status_code=exc.status_code, content=content, headers=exc.headers)

    app.include_router(health.router)
    app.include_router(lookup.router)
    app.include_router(tables.router)
    app.include_router(pages.router)
    app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")
    app.add_middleware(
        _UploadSizeLimitMiddleware,
        max_body_bytes=settings.max_upload_bytes + MULTIPART_OVERHEAD_BYTES,
        max_upload_mb=settings.max_upload_mb,
    )
    return app
