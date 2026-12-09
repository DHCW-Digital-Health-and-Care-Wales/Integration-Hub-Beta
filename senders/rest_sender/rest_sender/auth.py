"""Authentication providers for outbound REST requests.

Supported mechanisms:
  - ``ApiKeyAuth``                   : ``X-API-Key`` header
  - ``OAuth2ClientCredentialsAuth``  : OAuth 2.0 client credentials (``client_id`` + ``client_secret``)
  - ``OAuth2JwtBearerAuth``          : RFC 7523 OAuth 2.0 ``jwt-bearer`` client assertion signed with
                                       RS512 (used by the NHS Wales Apigee gateway for CDR)
"""
from __future__ import annotations

import logging
import time
import uuid
from typing import Any, Callable, Protocol
from urllib.parse import urlparse

import jwt
import requests
from cryptography.hazmat.primitives.asymmetric.rsa import RSAPrivateKey
from cryptography.hazmat.primitives.serialization import load_pem_private_key

from rest_sender.errors import AuthorizationDeliveryError, TransientDeliveryError

logger = logging.getLogger(__name__)

DEFAULT_TOKEN_LIFETIME_SECONDS = 3600
DEFAULT_JWT_TOKEN_LIFETIME_SECONDS = 1800
TOKEN_REFRESH_MARGIN_SECONDS = 60
JWT_TOKEN_REFRESH_MARGIN_SECONDS = 120
JWT_ASSERTION_LIFETIME_SECONDS = 300
JWT_CLIENT_ASSERTION_TYPE = "urn:ietf:params:oauth:client-assertion-type:jwt-bearer"


class AuthProvider(Protocol):
    def headers(self) -> dict[str, str]:
        """Return the authentication headers for the next request."""
        ...

    def invalidate(self) -> bool:
        """Discard cached credentials after a 401; return True if a retry with fresh credentials is worthwhile."""
        ...


class ApiKeyAuth:
    def __init__(self, api_key: str) -> None:
        if not api_key.strip():
            raise ValueError("API key must not be empty")
        self._api_key = api_key

    def headers(self) -> dict[str, str]:
        return {"X-API-Key": self._api_key}

    def invalidate(self) -> bool:
        return False


def _validate_token_url(token_url: str, allow_insecure_http: bool) -> None:
    scheme = urlparse(token_url).scheme.lower()
    if scheme != "https" and not (allow_insecure_http and scheme == "http"):
        raise ValueError("OAuth2 token endpoint must use HTTPS")


def _parse_token_response(response: requests.Response, default_lifetime: float) -> tuple[str, float]:
    if response.status_code in (400, 401, 403):
        raise AuthorizationDeliveryError(response.status_code, "Token endpoint rejected the client credentials")
    if response.status_code != 200:
        raise TransientDeliveryError(f"Token endpoint returned HTTP {response.status_code}")

    try:
        payload: Any = response.json()
        token = payload["access_token"]
    except (ValueError, KeyError, TypeError) as exc:
        raise TransientDeliveryError("Token endpoint returned an unreadable response") from exc

    if not isinstance(token, str) or not token.strip():
        raise TransientDeliveryError("Token endpoint returned an empty access_token")

    # Apigee returns expires_in as a JSON string (e.g. "3599"); accept int/float/numeric string.
    raw_expires = payload.get("expires_in")
    lifetime = default_lifetime
    if raw_expires is not None:
        try:
            parsed = float(raw_expires)
            if parsed > 0:
                lifetime = parsed
        except (ValueError, TypeError):
            logger.warning("Unparseable expires_in from token endpoint; using default %.0fs", default_lifetime)

    return token, lifetime


class OAuth2ClientCredentialsAuth:
    """Fetches a bearer token once and reuses it until shortly before it expires."""

    def __init__(
        self,
        token_url: str,
        client_id: str,
        client_secret: str,
        scope: str,
        timeout_seconds: int = 30,
        allow_insecure_http: bool = False,
        session: requests.Session | None = None,
        monotonic: Callable[[], float] = time.monotonic,
    ) -> None:
        _validate_token_url(token_url, allow_insecure_http)
        self._token_url = token_url
        self._client_id = client_id
        self._client_secret = client_secret
        self._scope = scope
        self._timeout_seconds = timeout_seconds
        self._session = session or requests.Session()
        self._monotonic = monotonic
        self._token: str | None = None
        self._expires_at = 0.0

    def headers(self) -> dict[str, str]:
        if self._token is None or self._monotonic() >= self._expires_at - TOKEN_REFRESH_MARGIN_SECONDS:
            self._fetch_token()
        return {"Authorization": f"Bearer {self._token}"}

    def invalidate(self) -> bool:
        self._token = None
        return True

    def _fetch_token(self) -> None:
        try:
            response = self._session.post(
                self._token_url,
                data={
                    "grant_type": "client_credentials",
                    "client_id": self._client_id,
                    "client_secret": self._client_secret,
                    "scope": self._scope,
                },
                timeout=self._timeout_seconds,
                allow_redirects=False,
            )
        except requests.exceptions.RequestException as exc:
            raise TransientDeliveryError(f"Token request failed: {exc}") from exc

        token, lifetime = _parse_token_response(response, DEFAULT_TOKEN_LIFETIME_SECONDS)
        self._token = token
        self._expires_at = self._monotonic() + lifetime
        logger.info("Obtained OAuth2 access token (valid for %.0fs)", lifetime)


def _load_rsa_private_key(private_key_pem: str) -> RSAPrivateKey:
    """Load a PKCS#1 or PKCS#8 RSA private key PEM, normalising escaped newlines from env/Key Vault."""
    normalised = private_key_pem.replace("\\n", "\n").strip()
    if not normalised:
        raise ValueError("RSA private key PEM must not be empty")
    try:
        key = load_pem_private_key(normalised.encode("utf-8"), password=None)
    except Exception as exc:
        raise ValueError(f"Invalid RSA private key PEM: {exc}") from exc
    if not isinstance(key, RSAPrivateKey):
        raise ValueError("Private key must be an RSA key for RS512 signing")
    return key


class OAuth2JwtBearerAuth:
    """RFC 7523 OAuth 2.0 jwt-bearer client assertion auth (RS512) with in-memory token caching.

    Matches the NHS Wales Apigee token contract (no ``kid`` header, ``RS512``, 5-minute JWT assertion).
    Tokens are cached in memory until ``expires_at - refresh_margin_seconds`` and invalidated on HTTP 401.
    """

    def __init__(
        self,
        token_url: str,
        consumer_key: str,
        private_key_pem: str,
        timeout_seconds: int = 30,
        default_ttl_seconds: int = DEFAULT_JWT_TOKEN_LIFETIME_SECONDS,
        refresh_margin_seconds: int = JWT_TOKEN_REFRESH_MARGIN_SECONDS,
        assertion_lifetime_seconds: int = JWT_ASSERTION_LIFETIME_SECONDS,
        allow_insecure_http: bool = False,
        session: requests.Session | None = None,
        monotonic: Callable[[], float] = time.monotonic,
        wall_clock: Callable[[], float] = time.time,
    ) -> None:
        _validate_token_url(token_url, allow_insecure_http)
        if not consumer_key.strip():
            raise ValueError("OAuth2 consumer key must not be empty")
        self._token_url = token_url
        self._consumer_key = consumer_key.strip()
        self._private_key = _load_rsa_private_key(private_key_pem)
        self._timeout_seconds = timeout_seconds
        self._default_ttl_seconds = default_ttl_seconds
        self._refresh_margin_seconds = refresh_margin_seconds
        self._assertion_lifetime_seconds = assertion_lifetime_seconds
        self._session = session or requests.Session()
        self._monotonic = monotonic
        self._wall_clock = wall_clock
        self._token: str | None = None
        self._expires_at = 0.0

    def headers(self) -> dict[str, str]:
        if self._token is None or self._monotonic() >= self._expires_at - self._refresh_margin_seconds:
            self._fetch_token()
        return {"Authorization": f"Bearer {self._token}"}

    def invalidate(self) -> bool:
        self._token = None
        return True

    def _build_client_assertion(self) -> str:
        now = int(self._wall_clock())
        claims = {
            "aud": self._token_url,
            "iss": self._consumer_key,
            "sub": self._consumer_key,
            "iat": now,
            "nbf": now,
            "exp": now + self._assertion_lifetime_seconds,
            "jti": str(uuid.uuid4()),
        }
        return jwt.encode(claims, self._private_key, algorithm="RS512")

    def _fetch_token(self) -> None:
        assertion = self._build_client_assertion()
        try:
            response = self._session.post(
                self._token_url,
                data={
                    "grant_type": "client_credentials",
                    "client_assertion_type": JWT_CLIENT_ASSERTION_TYPE,
                    "client_assertion": assertion,
                },
                timeout=self._timeout_seconds,
                allow_redirects=False,
            )
        except requests.exceptions.RequestException as exc:
            raise TransientDeliveryError(f"Token request failed: {exc}") from exc

        token, lifetime = _parse_token_response(response, float(self._default_ttl_seconds))
        self._token = token
        self._expires_at = self._monotonic() + lifetime
        logger.info("Obtained Apigee OAuth2 access token (valid for %.0fs)", lifetime)
