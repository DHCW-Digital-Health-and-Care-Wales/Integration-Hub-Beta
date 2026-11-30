"""HTTP-level performance settings: response compression and static asset caching.

Static URLs get a ``?v=<mtime>`` fingerprint so they can be cached for a year; the
fingerprint changes whenever the file does (the image build sets the mtime), so a
deploy never serves stale CSS/JS.
"""

from __future__ import annotations

import os
from typing import Any
from urllib.parse import urlparse

from flask import Flask, Response, abort, has_request_context, request
from flask.sessions import SecureCookieSessionInterface
from flask_compress import Compress
from werkzeug.security import safe_join

# Fingerprinted URLs never change content for a given ?v=, so they are safe to mark immutable.
_FINGERPRINTED_CACHE_CONTROL = "public, max-age=31536000, immutable"
# Un-fingerprinted static URLs (e.g. fonts referenced from CSS) keep a short cache.
_DEFAULT_STATIC_CACHE_CONTROL = "public, max-age=3600"
_VERSION_CACHE_KEY = "http_performance_asset_versions"
_MUTATING_METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE"})


def _asset_version(app: Flask, filename: str) -> str | None:
    """Return a short fingerprint for a static file, or None if it cannot be resolved.

    In non-debug (production) mode, static files are immutable for the lifetime of
    the container, so fingerprints are cached per-app to avoid repeated ``stat()``
    syscalls on every ``url_for('static', ...)`` call. In debug mode, ``mtime`` is
    re-read on each call so local edits immediately bust the browser cache.
    """
    if not app.static_folder:
        return None
    cache: dict[str, str | None] | None = None
    if not app.debug:
        cache = app.extensions.setdefault(_VERSION_CACHE_KEY, {})
        if filename in cache:
            return cache[filename]

    path = safe_join(app.static_folder, filename)
    version: str | None
    if path is None or not os.path.isfile(path):
        version = None
    else:
        version = str(int(os.path.getmtime(path)))

    if cache is not None:
        cache[filename] = version
    return version


class _RequestAwareSessionInterface(SecureCookieSessionInterface):
    """Apply the ``Secure`` flag to Flask session cookies on HTTPS requests.

    Flask persists session cookies after ``after_request`` hooks run, so
    rewriting ``Set-Cookie`` headers in ``after_request`` misses the session
    cookie. Overriding ``get_cookie_secure`` ensures HTTPS requests (including
    TLS-terminated Azure Container Apps traffic via ``ProxyFix``) mark session
    cookies ``Secure`` while plain HTTP local dev and tests keep working.
    """

    def get_cookie_secure(self, app: Flask) -> bool:
        return bool(super().get_cookie_secure(app) or (has_request_context() and request.is_secure))


def register(app: Flask) -> None:
    """Enable response compression and fingerprinted, long-lived static asset caching."""
    Compress(app)
    if type(app.session_interface) is SecureCookieSessionInterface:
        app.session_interface = _RequestAwareSessionInterface()

    @app.url_defaults
    def _add_asset_version(endpoint: str, values: dict[str, Any]) -> None:
        if endpoint != "static" or "v" in values:
            return
        filename = values.get("filename")
        if not isinstance(filename, str):
            return
        version = _asset_version(app, filename)
        if version:
            values["v"] = version

    @app.before_request
    def _enforce_same_origin_csrf() -> None:
        """Block cross-site state-changing browser requests using Fetch Metadata / Origin headers."""
        if request.method not in _MUTATING_METHODS:
            return
        sec_fetch_site = (request.headers.get("Sec-Fetch-Site") or "").strip().lower()
        if sec_fetch_site and sec_fetch_site not in ("same-origin", "none"):
            abort(403)
        origin = (request.headers.get("Origin") or "").strip()
        if origin:
            origin_host = (urlparse(origin).netloc or "").lower()
            if not origin_host or origin_host != request.host.lower():
                abort(403)

    @app.after_request
    def _static_cache_and_security_headers(response: Response) -> Response:
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("X-Frame-Options", "DENY")
        response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
        response.headers.setdefault("Permissions-Policy", "geolocation=(), microphone=(), camera=()")
        if request.is_secure:
            response.headers.setdefault("Strict-Transport-Security", "max-age=31536000; includeSubDomains")
            # Ensure session cookies set over HTTPS carry the Secure flag without breaking HTTP dev/tests.
            cookies = response.headers.getlist("Set-Cookie")
            if cookies:
                updated_cookies = [
                    c if "; secure" in c.lower() else f"{c}; Secure"
                    for c in cookies
                ]
                del response.headers["Set-Cookie"]
                for cookie in updated_cookies:
                    response.headers.add("Set-Cookie", cookie)

        if request.endpoint == "static" and response.status_code in (200, 304):
            if "v" in request.args:
                response.headers["Cache-Control"] = _FINGERPRINTED_CACHE_CONTROL
            else:
                response.headers["Cache-Control"] = _DEFAULT_STATIC_CACHE_CONTROL
        elif request.endpoint != "static":
            response.headers.setdefault("Cache-Control", "no-store, max-age=0")
        return response
