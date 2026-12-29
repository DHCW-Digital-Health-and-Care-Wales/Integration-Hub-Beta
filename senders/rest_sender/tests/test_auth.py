import unittest
from typing import Any
from unittest.mock import MagicMock

import jwt
import requests
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

from rest_sender.auth import (
    JWT_CLIENT_ASSERTION_TYPE,
    ApiKeyAuth,
    OAuth2ClientCredentialsAuth,
    OAuth2JwtBearerAuth,
)
from rest_sender.errors import AuthorizationDeliveryError, TransientDeliveryError


def _generate_rsa_pems() -> tuple[str, str, rsa.RSAPublicKey]:
    private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    pkcs8_pem = private_key.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    ).decode("utf-8")
    pkcs1_pem = private_key.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.TraditionalOpenSSL,
        encryption_algorithm=serialization.NoEncryption(),
    ).decode("utf-8")
    return pkcs8_pem, pkcs1_pem, private_key.public_key()


_PKCS8_PEM, _PKCS1_PEM, _PUBLIC_KEY = _generate_rsa_pems()


def _token_response(status: int = 200, body: Any = None) -> MagicMock:
    response = MagicMock(spec=requests.Response)
    response.status_code = status
    response.json.return_value = body if body is not None else {"access_token": "tok", "expires_in": 3600}
    return response


class ApiKeyAuthTests(unittest.TestCase):
    def test_sends_x_api_key_header(self) -> None:
        auth = ApiKeyAuth("abc")
        self.assertEqual(auth.headers(), {"X-API-Key": "abc"})
        self.assertFalse(auth.invalidate())

    def test_blank_key_rejected(self) -> None:
        with self.assertRaises(ValueError):
            ApiKeyAuth("  ")


class OAuth2AuthTests(unittest.TestCase):
    def setUp(self) -> None:
        self.session = MagicMock(spec=requests.Session)
        self.now = 0.0
        self.auth = OAuth2ClientCredentialsAuth(
            "https://auth.example.test/oauth2/token", "id", "secret", "target-entity:1",
            session=self.session, monotonic=lambda: self.now,
        )

    def test_plain_http_token_endpoint_rejected(self) -> None:
        with self.assertRaises(ValueError):
            OAuth2ClientCredentialsAuth("http://auth.example.test/token", "id", "secret", "scope")

    def test_requests_token_with_client_credentials_form(self) -> None:
        self.session.post.return_value = _token_response()

        self.assertEqual(self.auth.headers(), {"Authorization": "Bearer tok"})

        data = self.session.post.call_args.kwargs["data"]
        self.assertEqual(data["grant_type"], "client_credentials")
        self.assertEqual(data["scope"], "target-entity:1")

    def test_token_is_cached_until_near_expiry(self) -> None:
        self.session.post.return_value = _token_response()
        self.auth.headers()
        self.now = 3000
        self.auth.headers()
        self.assertEqual(self.session.post.call_count, 1)

        self.now = 3541  # inside the 60s refresh margin of the 3600s lifetime
        self.auth.headers()
        self.assertEqual(self.session.post.call_count, 2)

    def test_invalidate_forces_new_token(self) -> None:
        self.session.post.return_value = _token_response()
        self.auth.headers()
        self.assertTrue(self.auth.invalidate())
        self.auth.headers()
        self.assertEqual(self.session.post.call_count, 2)

    def test_rejected_credentials_raise_authorization_error(self) -> None:
        self.session.post.return_value = _token_response(401)
        with self.assertRaises(AuthorizationDeliveryError):
            self.auth.headers()

    def test_server_error_and_network_failure_are_transient(self) -> None:
        self.session.post.return_value = _token_response(503)
        with self.assertRaises(TransientDeliveryError):
            self.auth.headers()

        self.session.post.side_effect = requests.exceptions.ConnectionError("down")
        with self.assertRaises(TransientDeliveryError):
            self.auth.headers()

    def test_response_without_access_token_is_transient(self) -> None:
        self.session.post.return_value = _token_response(200, {"unexpected": True})
        with self.assertRaises(TransientDeliveryError):
            self.auth.headers()


class OAuth2JwtBearerAuthTests(unittest.TestCase):
    AUTH_ENDPOINT_URL = "https://sit.api.nhs.wales/auth/oauth/v0/token"

    def setUp(self) -> None:
        self.session = MagicMock(spec=requests.Session)
        self.now = 0.0
        self.wall = 1700000000.0
        self.auth = OAuth2JwtBearerAuth(
            self.AUTH_ENDPOINT_URL,
            consumer_key="my-consumer-key",
            private_key_pem=_PKCS8_PEM,
            default_ttl_seconds=1800,
            refresh_margin_seconds=120,
            session=self.session,
            monotonic=lambda: self.now,
            wall_clock=lambda: self.wall,
        )

    def test_signs_rs512_jwt_without_kid_and_sends_jwt_bearer_form(self) -> None:
        # Apigee returns expires_in as a JSON string
        self.session.post.return_value = _token_response(
            200,
            {"access_token": "apigee-tok", "expires_in": "3599", "token_type": "Bearer"},
        )

        self.assertEqual(self.auth.headers(), {"Authorization": "Bearer apigee-tok"})

        call = self.session.post.call_args
        self.assertEqual(call.args[0], self.AUTH_ENDPOINT_URL)
        self.assertFalse(call.kwargs["allow_redirects"])
        data = call.kwargs["data"]
        self.assertEqual(data["grant_type"], "client_credentials")
        self.assertEqual(data["client_assertion_type"], JWT_CLIENT_ASSERTION_TYPE)

        assertion = data["client_assertion"]
        header = jwt.get_unverified_header(assertion)
        self.assertEqual(header["alg"], "RS512")
        self.assertEqual(header["typ"], "JWT")
        self.assertNotIn("kid", header)

        decoded = jwt.decode(
            assertion,
            _PUBLIC_KEY,
            algorithms=["RS512"],
            audience=self.AUTH_ENDPOINT_URL,
            options={"verify_exp": False, "verify_nbf": False},
        )
        self.assertEqual(decoded["iss"], "my-consumer-key")
        self.assertEqual(decoded["sub"], "my-consumer-key")
        self.assertEqual(decoded["aud"], self.AUTH_ENDPOINT_URL)
        self.assertEqual(decoded["iat"], 1700000000)
        self.assertEqual(decoded["nbf"], 1700000000)
        self.assertEqual(decoded["exp"], 1700000300)
        self.assertTrue(decoded["jti"])

    def test_caches_token_using_string_expires_in_and_refreshes_before_margin(self) -> None:
        self.session.post.return_value = _token_response(
            200, {"access_token": "tok-1", "expires_in": "3599"}
        )
        self.auth.headers()
        self.now = 3400.0
        self.auth.headers()
        self.assertEqual(self.session.post.call_count, 1)

        self.now = 3480.0  # 3599 - 120 = 3479 -> proactive refresh triggered
        self.session.post.return_value = _token_response(
            200, {"access_token": "tok-2", "expires_in": "3599"}
        )
        self.assertEqual(self.auth.headers(), {"Authorization": "Bearer tok-2"})
        self.assertEqual(self.session.post.call_count, 2)

    def test_falls_back_to_default_ttl_when_expires_in_missing_or_invalid(self) -> None:
        self.session.post.return_value = _token_response(200, {"access_token": "tok", "expires_in": "bad"})
        self.auth.headers()
        self.now = 1600.0  # < 1800 - 120 = 1680
        self.auth.headers()
        self.assertEqual(self.session.post.call_count, 1)

        self.now = 1681.0
        self.auth.headers()
        self.assertEqual(self.session.post.call_count, 2)

    def test_accepts_pkcs1_and_escaped_newline_pem(self) -> None:
        escaped_pkcs1 = _PKCS1_PEM.replace("\n", "\\n")
        auth = OAuth2JwtBearerAuth(
            self.AUTH_ENDPOINT_URL, "ck", escaped_pkcs1, session=self.session
        )
        self.session.post.return_value = _token_response(200, {"access_token": "ok", "expires_in": "600"})
        self.assertEqual(auth.headers(), {"Authorization": "Bearer ok"})

    def test_invalid_pem_or_plain_http_rejected(self) -> None:
        with self.assertRaises(ValueError):
            OAuth2JwtBearerAuth(self.AUTH_ENDPOINT_URL, "ck", "not-a-pem")
        with self.assertRaises(ValueError):
            OAuth2JwtBearerAuth("http://localhost:8080/auth/oauth/v0/token", "ck", _PKCS8_PEM)
        # Opt-in for local mock receiver
        auth = OAuth2JwtBearerAuth(
            "http://localhost:8080/auth/oauth/v0/token",
            "ck",
            _PKCS8_PEM,
            allow_insecure_http=True,
            session=self.session,
        )
        self.assertIsNotNone(auth)

    def test_invalidate_forces_fresh_token(self) -> None:
        self.session.post.return_value = _token_response(200, {"access_token": "t1", "expires_in": "3599"})
        self.auth.headers()
        self.assertTrue(self.auth.invalidate())
        self.auth.headers()
        self.assertEqual(self.session.post.call_count, 2)


if __name__ == "__main__":
    unittest.main()
