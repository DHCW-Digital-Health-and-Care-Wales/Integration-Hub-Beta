import json
import os
import unittest
from typing import Mapping, Optional
from unittest.mock import patch

import urllib3
from azure.core.credentials import AccessToken

from hl7_pims_transformer.clients.reference_data_client import (
    ReferenceDataLookupClient,
    ReferenceDataLookupError,
    ReferenceDataset,
)


class _FakeResponse:
    def __init__(self, status: int, body: Optional[bytes]) -> None:
        self.status = status
        self.data = body if body is not None else b""


class _FakeHttp:
    """Minimal ``urllib3.PoolManager`` stand-in that records the request and returns a canned
    response (or raises a supplied exception)."""

    def __init__(self, response: Optional[_FakeResponse] = None, error: Optional[Exception] = None) -> None:
        self._response = response
        self._error = error
        self.last_url: Optional[str] = None
        self.last_headers: Optional[Mapping[str, str]] = None

    def request(
        self, method: str, url: str, *, headers: Mapping[str, str], timeout: object
    ) -> _FakeResponse:
        self.last_url = url
        self.last_headers = headers
        if self._error is not None:
            raise self._error
        assert self._response is not None
        return self._response


class _FakeCredential:
    def __init__(self, token: str = "entra-token", expires_on: int = 9999999999) -> None:
        self._token = AccessToken(token, expires_on)
        self.requested_scopes: list[tuple[str, ...]] = []

    def get_token(self, *scopes: str) -> AccessToken:
        self.requested_scopes.append(scopes)
        return self._token


def _ok_body(target_code: str) -> bytes:
    return json.dumps({"table": "pims_to_mpi_codes", "key": ["gender", "F"], "value": target_code}).encode("utf-8")


_GENDER_F_URL = "/api/v1/lookup/pims_to_mpi_codes?key.code_type=gender&key.pims_code=F"


class TestReferenceDataLookupClient(unittest.TestCase):
    def test_successful_lookup_returns_target_code(self) -> None:
        http = _FakeHttp(_FakeResponse(200, _ok_body("2")))
        client = ReferenceDataLookupClient("http://ref-api:8080", http=http)

        result = client.lookup(ReferenceDataset.GENDER, "F")

        self.assertEqual(result, "2")
        self.assertEqual(http.last_url, "http://ref-api:8080" + _GENDER_F_URL)

    def test_base_url_trailing_slash_is_normalised(self) -> None:
        http = _FakeHttp(_FakeResponse(200, _ok_body("2")))
        client = ReferenceDataLookupClient("http://ref-api:8080/", http=http)

        client.lookup(ReferenceDataset.GENDER, "F")

        self.assertEqual(http.last_url, "http://ref-api:8080" + _GENDER_F_URL)

    def test_source_code_is_url_encoded(self) -> None:
        http = _FakeHttp(_FakeResponse(200, _ok_body("2")))
        client = ReferenceDataLookupClient("http://ref-api:8080", http=http)

        client.lookup(ReferenceDataset.GENDER, "a/b")

        self.assertEqual(
            http.last_url,
            "http://ref-api:8080/api/v1/lookup/pims_to_mpi_codes?key.code_type=gender&key.pims_code=a%2Fb",
        )

    def test_code_type_is_the_dataset_path(self) -> None:
        http = _FakeHttp(_FakeResponse(200, _ok_body("1")))
        client = ReferenceDataLookupClient("http://ref-api:8080", http=http)

        client.lookup(ReferenceDataset.NHS_STATUS, "NN")

        self.assertEqual(
            http.last_url,
            "http://ref-api:8080/api/v1/lookup/pims_to_mpi_codes?key.code_type=nhs-status&key.pims_code=NN",
        )

    def test_blank_target_code_resolves_to_empty_string(self) -> None:
        client = ReferenceDataLookupClient("http://ref-api:8080", http=_FakeHttp(_FakeResponse(200, _ok_body(""))))

        self.assertEqual(client.lookup(ReferenceDataset.MARITAL_STATUS, "U"), "")

    def test_api_key_is_sent_as_header(self) -> None:
        http = _FakeHttp(_FakeResponse(200, _ok_body("2")))
        client = ReferenceDataLookupClient("http://ref-api:8080", api_key="secret", http=http)

        client.lookup(ReferenceDataset.GENDER, "F")

        assert http.last_headers is not None
        self.assertEqual(http.last_headers.get("X-API-Key"), "secret")

    def test_audience_sends_entra_bearer_token(self) -> None:
        http = _FakeHttp(_FakeResponse(200, _ok_body("2")))
        cred = _FakeCredential("mi-jwt-token")
        client = ReferenceDataLookupClient(
            "https://uks-dev-lookup-service-ca.internal",
            audience="api://uks-dev-lookup-service-ca",
            http=http,
            credential=cred,
        )

        self.assertEqual(client.lookup(ReferenceDataset.GENDER, "F"), "2")
        assert http.last_headers is not None
        self.assertEqual(http.last_headers.get("Authorization"), "Bearer mi-jwt-token")
        self.assertEqual(cred.requested_scopes, [("api://uks-dev-lookup-service-ca/.default",)])

    def test_from_env_prefers_lookup_service_url_and_reads_audience(self) -> None:
        env = {
            "LOOKUP_SERVICE_URL": "https://lookup-primary",
            "REFERENCE_DATA_API_BASE_URL": "https://lookup-legacy",
            "LOOKUP_SERVICE_AUDIENCE": "api://uks-dev-lookup-service-ca",
        }
        with patch.dict(os.environ, env, clear=True):
            client = ReferenceDataLookupClient.from_env()

        self.assertEqual(client._client.config.base_url, "https://lookup-primary")
        self.assertEqual(client._client.config.audience, "api://uks-dev-lookup-service-ca")

    def test_from_env_falls_back_to_legacy_reference_data_env_vars(self) -> None:
        env = {
            "REFERENCE_DATA_API_BASE_URL": "https://lookup-legacy",
            "REFERENCE_DATA_API_TIMEOUT_SECONDS": "7.5",
            "REFERENCE_DATA_API_MAX_RETRIES": "4",
        }
        with patch.dict(os.environ, env, clear=True):
            client = ReferenceDataLookupClient.from_env()

        self.assertEqual(client._client.config.base_url, "https://lookup-legacy")
        self.assertIsNone(client._client.config.audience)
        self.assertEqual(client._client.config.timeout_seconds, 7.5)
        self.assertEqual(client._client.config.max_retries, 4)

    def test_missing_base_url_raises(self) -> None:
        client = ReferenceDataLookupClient("", http=_FakeHttp(_FakeResponse(200, _ok_body("2"))))

        with self.assertRaises(ReferenceDataLookupError):
            client.lookup(ReferenceDataset.GENDER, "F")

    def test_blank_source_code_raises(self) -> None:
        client = ReferenceDataLookupClient("http://ref-api:8080", http=_FakeHttp(_FakeResponse(200, _ok_body("2"))))

        with self.assertRaises(ReferenceDataLookupError):
            client.lookup(ReferenceDataset.GENDER, "   ")

    def test_404_raises_no_mapping(self) -> None:
        client = ReferenceDataLookupClient("http://ref-api:8080", http=_FakeHttp(_FakeResponse(404, b"")))

        with self.assertRaises(ReferenceDataLookupError):
            client.lookup(ReferenceDataset.GENDER, "F")

    def test_auth_error_raises_reference_data_lookup_error(self) -> None:
        for status in (401, 403):
            client = ReferenceDataLookupClient("http://ref-api:8080", http=_FakeHttp(_FakeResponse(status, b"")))
            with self.assertRaises(ReferenceDataLookupError):
                client.lookup(ReferenceDataset.GENDER, "F")

    def test_server_error_raises(self) -> None:
        client = ReferenceDataLookupClient("http://ref-api:8080", http=_FakeHttp(_FakeResponse(500, b"")))

        with self.assertRaises(ReferenceDataLookupError):
            client.lookup(ReferenceDataset.GENDER, "F")

    def test_network_error_raises(self) -> None:
        error = urllib3.exceptions.MaxRetryError(pool=None, url="http://ref-api:8080", reason=None)  # type: ignore[arg-type]
        client = ReferenceDataLookupClient("http://ref-api:8080", http=_FakeHttp(error=error))

        with self.assertRaises(ReferenceDataLookupError):
            client.lookup(ReferenceDataset.GENDER, "F")

    def test_unparseable_body_raises(self) -> None:
        client = ReferenceDataLookupClient("http://ref-api:8080", http=_FakeHttp(_FakeResponse(200, b"not-json")))

        with self.assertRaises(ReferenceDataLookupError):
            client.lookup(ReferenceDataset.GENDER, "F")

    def test_missing_target_code_raises(self) -> None:
        body = json.dumps({"table": "pims_to_mpi_codes"}).encode("utf-8")
        client = ReferenceDataLookupClient("http://ref-api:8080", http=_FakeHttp(_FakeResponse(200, body)))

        with self.assertRaises(ReferenceDataLookupError):
            client.lookup(ReferenceDataset.GENDER, "F")

    def test_invalid_format_target_code_raises(self) -> None:
        # Scenario 2: the API returns a value in an unexpected format (contains an HL7 delimiter).
        http = _FakeHttp(_FakeResponse(200, _ok_body("2^BAD")))
        client = ReferenceDataLookupClient("http://ref-api:8080", http=http)

        with self.assertRaises(ReferenceDataLookupError):
            client.lookup(ReferenceDataset.GENDER, "F")

    def test_nhs_status_requires_numeric_code(self) -> None:
        http = _FakeHttp(_FakeResponse(200, _ok_body("AB")))
        client = ReferenceDataLookupClient("http://ref-api:8080", http=http)

        with self.assertRaises(ReferenceDataLookupError):
            client.lookup(ReferenceDataset.NHS_STATUS, "03")


if __name__ == "__main__":
    unittest.main()
