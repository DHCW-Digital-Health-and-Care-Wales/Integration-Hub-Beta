from __future__ import annotations

import io
import json
import logging
import os
import threading
import unittest
from collections.abc import Mapping
from unittest.mock import patch

import urllib3
from azure.core.credentials import AccessToken
from urllib3.response import HTTPResponse

from lookup_client_lib import (
    LookupBackendError,
    LookupClient,
    LookupConfig,
    LookupNotFoundError,
)


class _FakeResponse:
    def __init__(self, status: int, body: bytes | None = None) -> None:
        self.status = status
        self.data = body if body is not None else b""


class _FakeHttp:
    def __init__(
        self,
        responses: list[_FakeResponse] | None = None,
        error: Exception | None = None,
    ) -> None:
        self._responses = list(responses or [])
        self._error = error
        self.calls: list[tuple[str, str, dict[str, str]]] = []
        self._lock = threading.Lock()

    def request(self, method: str, url: str, *, headers: Mapping[str, str], timeout: object) -> _FakeResponse:
        with self._lock:
            self.calls.append((method, url, dict(headers)))
            if self._error is not None:
                raise self._error
            if len(self._responses) > 1:
                return self._responses.pop(0)
            if not self._responses:
                raise AssertionError("No fake HTTP responses configured")
            return self._responses[0]


class _FakeCredential:
    def __init__(
        self,
        tokens: list[AccessToken] | None = None,
        error: Exception | None = None,
    ) -> None:
        self._tokens = list(tokens or [])
        self._error = error
        self.requested_scopes: list[tuple[str, ...]] = []
        self._lock = threading.Lock()

    def get_token(self, *scopes: str) -> AccessToken:
        with self._lock:
            self.requested_scopes.append(scopes)
            if self._error is not None:
                raise self._error
            if len(self._tokens) > 1:
                return self._tokens.pop(0)
            if not self._tokens:
                raise AssertionError("No fake tokens configured")
            return self._tokens[0]


def _ok_body(value: str, values: dict[str, str] | None = None) -> bytes:
    payload: dict[str, object] = {"table": "t", "key": ["k"], "value": value, "source": "cosmos", "cached": True}
    if values is not None:
        payload["values"] = values
    return json.dumps(payload).encode("utf-8")


class TestLookupClientKeysAndResponses(unittest.TestCase):
    def test_single_key_lookup(self) -> None:
        http = _FakeHttp([_FakeResponse(200, _ok_body("Betsi Cadwaladr"))])
        client = LookupClient("https://lookup.local/", http=http)

        self.assertEqual(client.get("health_board_mapping", "224"), "Betsi Cadwaladr")
        self.assertEqual(http.calls[0][0], "GET")
        self.assertEqual(http.calls[0][1], "https://lookup.local/api/v1/lookup/health_board_mapping?k=224")
        self.assertNotIn("Authorization", http.calls[0][2])

    def test_positional_composite_key_lookup(self) -> None:
        http = _FakeHttp([_FakeResponse(200, _ok_body("2"))])
        client = LookupClient("https://lookup.local", http=http)

        self.assertEqual(client.get("pims_to_mpi_codes", ["gender", "F"]), "2")
        self.assertEqual(
            http.calls[0][1],
            "https://lookup.local/api/v1/lookup/pims_to_mpi_codes?k=gender&k=F",
        )

    def test_named_composite_key_lookup_and_url_encoding(self) -> None:
        http = _FakeHttp([_FakeResponse(200, _ok_body("2"))])
        client = LookupClient("https://lookup.local", http=http)

        result = client.get("pims_to_mpi_codes", {"code_type": "gender", "pims_code": "a/b "})

        self.assertEqual(result, "2")
        self.assertEqual(
            http.calls[0][1],
            "https://lookup.local/api/v1/lookup/pims_to_mpi_codes?key.code_type=gender&key.pims_code=a%2Fb+",
        )

    def test_table_name_is_url_quoted(self) -> None:
        http = _FakeHttp([_FakeResponse(200, _ok_body("ok"))])
        client = LookupClient("https://lookup.local", http=http)

        client.get("a/b", "1")

        self.assertEqual(http.calls[0][1], "https://lookup.local/api/v1/lookup/a%2Fb?k=1")

    def test_empty_string_value_is_valid(self) -> None:
        http = _FakeHttp([_FakeResponse(200, _ok_body(""))])
        client = LookupClient("https://lookup.local", http=http)

        self.assertEqual(client.get("pims_to_mpi_codes", {"code_type": "marital-status", "pims_code": "U"}), "")

    def test_get_values_returns_dict_copy(self) -> None:
        http = _FakeHttp([_FakeResponse(200, _ok_body("7A1", {"hb_code": "7A1", "hb_name": "BCU"}))])
        client = LookupClient("https://lookup.local", http=http)

        values = client.get_values("health_board_mapping", "224")

        self.assertEqual(values, {"hb_code": "7A1", "hb_name": "BCU"})

    def test_get_values_raises_when_values_missing(self) -> None:
        http = _FakeHttp([_FakeResponse(200, _ok_body("7A1"))])
        client = LookupClient("https://lookup.local", http=http)

        with self.assertRaises(LookupBackendError):
            client.get_values("health_board_mapping", "224")

    def test_404_raises_not_found_with_error_code(self) -> None:
        body = json.dumps({"error": "key_not_found", "detail": "missing"}).encode("utf-8")
        client = LookupClient("https://lookup.local", http=_FakeHttp([_FakeResponse(404, body)]))

        with self.assertRaises(LookupNotFoundError) as ctx:
            client.get("ward_map", "MISSING")

        self.assertEqual(ctx.exception.table, "ward_map")
        self.assertEqual(ctx.exception.error_code, "key_not_found")

    def test_404_returns_default_when_supplied(self) -> None:
        client = LookupClient("https://lookup.local", http=_FakeHttp([_FakeResponse(404, b"")]))

        self.assertEqual(client.get("ward_map", "MISSING", default="UNKNOWN"), "UNKNOWN")
        self.assertIsNone(client.get("ward_map", "MISSING", default=None))
        self.assertEqual(client.get("ward_map", "MISSING", default=""), "")

    def test_non_404_errors_never_return_default(self) -> None:
        for status in (401, 403, 422, 500, 503):
            client = LookupClient("https://lookup.local", http=_FakeHttp([_FakeResponse(status, b"err")]))
            with self.assertRaises(LookupBackendError) as ctx:
                client.get("ward_map", "W1", default="FALLBACK")
            self.assertEqual(ctx.exception.status_code, status)

    def test_network_error_raises_backend_error(self) -> None:
        err = urllib3.exceptions.MaxRetryError(pool=None, url="https://lookup.local", reason=None)  # type: ignore[arg-type]
        client = LookupClient("https://lookup.local", http=_FakeHttp(error=err))

        with self.assertRaises(LookupBackendError):
            client.get("ward_map", "W1")

    def test_malformed_json_and_payload_raise_backend_error(self) -> None:
        bad_payloads = [
            b"not-json",
            b'["not-an-object"]',
            b'{"table": "t"}',
            b'{"value": 123}',
            b'{"value": "ok", "values": ["not-a-dict"]}',
            b'{"value": "ok", "values": {"a": 1}}',
        ]
        for body in bad_payloads:
            client = LookupClient("https://lookup.local", http=_FakeHttp([_FakeResponse(200, body)]))
            with self.assertRaises(LookupBackendError):
                client.get("ward_map", "W1")

    def test_unconfigured_base_url_is_import_safe_and_fails_on_lookup(self) -> None:
        client = LookupClient("", http=_FakeHttp([_FakeResponse(200, _ok_body("x"))]))

        with self.assertRaises(LookupBackendError):
            client.get("ward_map", "W1")

    def test_invalid_inputs_and_config_raise_value_error(self) -> None:
        client = LookupClient("https://lookup.local", http=_FakeHttp([_FakeResponse(200, _ok_body("x"))]))

        with self.assertRaises(ValueError):
            client.get("   ", "W1")
        with self.assertRaises(ValueError):
            client.get("ward_map", "")
        with self.assertRaises(ValueError):
            client.get("ward_map", [])
        with self.assertRaises(ValueError):
            client.get("ward_map", ["a", ""])
        with self.assertRaises(ValueError):
            client.get("ward_map", {})
        with self.assertRaises(ValueError):
            client.get("ward_map", {"": "a"})
        with self.assertRaises(ValueError):
            client.get("ward_map", {"col": ""})
        with self.assertRaises(ValueError):
            client.get("ward_map", b"raw")  # type: ignore[arg-type]

        with self.assertRaises(ValueError):
            LookupConfig(timeout_seconds=0)
        with self.assertRaises(ValueError):
            LookupConfig(max_retries=-1)
        with self.assertRaises(ValueError):
            LookupConfig(retry_backoff_seconds=-0.1)
        with self.assertRaises(ValueError):
            LookupConfig(cache_ttl_seconds=-1)
        with self.assertRaises(ValueError):
            LookupConfig(cache_max_entries=0)

    def test_extra_headers_sent(self) -> None:
        http = _FakeHttp([_FakeResponse(200, _ok_body("2"))])
        client = LookupClient("https://lookup.local", extra_headers={"X-API-Key": "k1"}, http=http)

        client.get("ward_map", "W1")

        self.assertEqual(http.calls[0][2]["X-API-Key"], "k1")


class TestLookupClientEntraAuth(unittest.TestCase):
    def test_acquires_caches_and_refreshes_token_before_expiry(self) -> None:
        now = 1000.0
        cred = _FakeCredential(
            [
                AccessToken("tok-1", 1200),
                AccessToken("tok-2", 2000),
            ]
        )
        http = _FakeHttp([_FakeResponse(200, _ok_body("2"))])
        client = LookupClient(
            "https://lookup.local",
            audience="api://uks-dev-lookup-service-ca",
            http=http,
            credential=cred,
            clock=lambda: now,
        )

        client.get("t", "1")
        now = 1100.0  # still 100s before expiry (> 60s margin)
        client.get("t", "2")
        now = 1145.0  # within 60s margin -> refresh
        client.get("t", "3")

        self.assertEqual(cred.requested_scopes, [("api://uks-dev-lookup-service-ca/.default",)] * 2)
        self.assertEqual(http.calls[0][2]["Authorization"], "Bearer tok-1")
        self.assertEqual(http.calls[1][2]["Authorization"], "Bearer tok-1")
        self.assertEqual(http.calls[2][2]["Authorization"], "Bearer tok-2")

    def test_audience_already_having_default_suffix_is_not_doubled(self) -> None:
        cred = _FakeCredential([AccessToken("tok-1", 5000)])
        http = _FakeHttp([_FakeResponse(200, _ok_body("2"))])
        client = LookupClient(
            "https://lookup.local",
            audience="api://uks-dev-lookup-service-ca/.default",
            http=http,
            credential=cred,
            clock=lambda: 1000.0,
        )

        client.get("t", "1")

        self.assertEqual(cred.requested_scopes, [("api://uks-dev-lookup-service-ca/.default",)])

    def test_401_on_cached_token_refreshes_once_and_succeeds(self) -> None:
        cred = _FakeCredential([AccessToken("stale-tok", 5000), AccessToken("fresh-tok", 9000)])
        http = _FakeHttp(
            [
                _FakeResponse(200, _ok_body("first")),
                _FakeResponse(401, b""),
                _FakeResponse(200, _ok_body("second")),
            ]
        )
        client = LookupClient(
            "https://lookup.local",
            audience="api://uks-dev-lookup-service-ca",
            http=http,
            credential=cred,
            clock=lambda: 1000.0,
        )

        self.assertEqual(client.get("t", "1"), "first")
        self.assertEqual(client.get("t", "2"), "second")
        self.assertEqual(len(cred.requested_scopes), 2)
        self.assertEqual(http.calls[1][2]["Authorization"], "Bearer stale-tok")
        self.assertEqual(http.calls[2][2]["Authorization"], "Bearer fresh-tok")

    def test_401_recreates_owned_caching_credential_to_bypass_internal_cache(self) -> None:
        closed_instances: list[int] = []
        created: list[int] = []

        class _CachingCredential:
            def __init__(self, instance_id: int, token_value: str) -> None:
                self._id = instance_id
                self._cached_token = AccessToken(token_value, 9000)

            def get_token(self, *scopes: str) -> AccessToken:
                # Simulates DefaultAzureCredential returning its own cached token forever.
                return self._cached_token

            def close(self) -> None:
                closed_instances.append(self._id)

        tokens = iter([(1, "cached-stale-tok"), (2, "brand-new-tok")])

        def factory() -> _CachingCredential:
            inst_id, tok = next(tokens)
            created.append(inst_id)
            return _CachingCredential(inst_id, tok)

        http = _FakeHttp(
            [
                _FakeResponse(200, _ok_body("first")),
                _FakeResponse(401, b""),
                _FakeResponse(200, _ok_body("second")),
            ]
        )
        with LookupClient(
            "https://lookup.local",
            audience="api://11111111-2222-3333-4444-555555555555",
            http=http,
            credential_factory=factory,
            clock=lambda: 1000.0,
        ) as client:
            self.assertEqual(client.get("t", "1"), "first")
            self.assertEqual(client.get("t", "2"), "second")

        self.assertEqual(created, [1, 2])
        self.assertEqual(closed_instances, [1, 2])
        self.assertEqual(http.calls[1][2]["Authorization"], "Bearer cached-stale-tok")
        self.assertEqual(http.calls[2][2]["Authorization"], "Bearer brand-new-tok")

    def test_401_skips_duplicate_retry_when_injected_credential_returns_same_token(self) -> None:
        cred = _FakeCredential([AccessToken("unchanged-tok", 5000)])
        http = _FakeHttp(
            [
                _FakeResponse(200, _ok_body("first")),
                _FakeResponse(401, b""),
            ]
        )
        client = LookupClient(
            "https://lookup.local",
            audience="api://11111111-2222-3333-4444-555555555555",
            http=http,
            credential=cred,
            clock=lambda: 1000.0,
        )

        self.assertEqual(client.get("t", "1"), "first")
        with self.assertRaises(LookupBackendError) as ctx:
            client.get("t", "2")

        self.assertEqual(ctx.exception.status_code, 401)
        # No redundant third HTTP request with the exact same rejected token.
        self.assertEqual(len(http.calls), 2)
        self.assertEqual(len(cred.requested_scopes), 2)

    def test_401_on_fresh_token_does_not_retry_loop(self) -> None:
        cred = _FakeCredential([AccessToken("bad-tok", 5000)])
        http = _FakeHttp([_FakeResponse(401, b"")])
        client = LookupClient(
            "https://lookup.local",
            audience="api://uks-dev-lookup-service-ca",
            http=http,
            credential=cred,
            clock=lambda: 1000.0,
        )

        with self.assertRaises(LookupBackendError) as ctx:
            client.get("t", "1")

        self.assertEqual(ctx.exception.status_code, 401)
        self.assertEqual(len(http.calls), 1)

    def test_credential_error_raises_backend_error(self) -> None:
        cred = _FakeCredential(error=RuntimeError("imds down"))
        http = _FakeHttp([_FakeResponse(200, _ok_body("2"))])
        client = LookupClient(
            "https://lookup.local",
            audience="api://uks-dev-lookup-service-ca",
            http=http,
            credential=cred,
        )

        with self.assertRaises(LookupBackendError):
            client.get("t", "1")
        self.assertEqual(http.calls, [])

    def test_empty_token_raises_backend_error(self) -> None:
        cred = _FakeCredential([AccessToken("", 5000)])
        client = LookupClient(
            "https://lookup.local",
            audience="api://uks-dev-lookup-service-ca",
            http=_FakeHttp([_FakeResponse(200, _ok_body("2"))]),
            credential=cred,
            clock=lambda: 1000.0,
        )

        with self.assertRaises(LookupBackendError):
            client.get("t", "1")

    def test_blank_audience_disables_auth(self) -> None:
        cred = _FakeCredential([AccessToken("should-not-use", 5000)])
        http = _FakeHttp([_FakeResponse(200, _ok_body("2"))])
        client = LookupClient("https://lookup.local", audience="   ", http=http, credential=cred)

        client.get("t", "1")

        self.assertEqual(cred.requested_scopes, [])
        self.assertNotIn("Authorization", http.calls[0][2])


class TestLookupClientMicroCache(unittest.TestCase):
    def test_cache_disabled_by_default(self) -> None:
        http = _FakeHttp([_FakeResponse(200, _ok_body("v1")), _FakeResponse(200, _ok_body("v2"))])
        client = LookupClient("https://lookup.local", http=http)

        self.assertEqual(client.get("t", "1"), "v1")
        self.assertEqual(client.get("t", "1"), "v2")
        self.assertEqual(len(http.calls), 2)

    def test_cache_hit_normalised_named_keys_expiry_and_eviction(self) -> None:
        now = 100.0
        http = _FakeHttp(
            [
                _FakeResponse(200, _ok_body("v1", {"a": "v1"})),
                _FakeResponse(200, _ok_body("v2", {"a": "v2"})),
                _FakeResponse(200, _ok_body("v3", {"a": "v3"})),
                _FakeResponse(200, _ok_body("v4", {"a": "v4"})),
            ]
        )
        client = LookupClient(
            "https://lookup.local",
            cache_ttl_seconds=10.0,
            cache_max_entries=2,
            http=http,
            monotonic_clock=lambda: now,
        )

        # Named key order is normalised in cache key; returned dict is a defensive copy.
        first = client.get_values("t", {"x": "1", "y": "2"})
        first["a"] = "mutated"
        self.assertEqual(client.get_values("t", {"y": "2", "x": "1"}), {"a": "v1"})
        self.assertEqual(len(http.calls), 1)

        # Fill second entry and evict oldest on third entry.
        self.assertEqual(client.get("t", "k2"), "v2")
        self.assertEqual(client.get("t", "k3"), "v3")
        self.assertEqual(len(http.calls), 3)

        # Expire remaining entries after TTL.
        now = 115.0
        self.assertEqual(client.get("t", "k3"), "v4")
        self.assertEqual(len(http.calls), 4)

        client.clear_cache()

    def test_404_is_never_cached(self) -> None:
        http = _FakeHttp([_FakeResponse(404, b""), _FakeResponse(200, _ok_body("found"))])
        client = LookupClient("https://lookup.local", cache_ttl_seconds=60.0, http=http)

        self.assertIsNone(client.get("t", "1", default=None))
        self.assertEqual(client.get("t", "1"), "found")
        self.assertEqual(len(http.calls), 2)


class TestLookupClientEnvAndTransport(unittest.TestCase):
    def test_from_env_uses_primary_and_fallback_vars(self) -> None:
        env = {
            "REFERENCE_DATA_API_BASE_URL": "https://fallback.local",
            "LOOKUP_SERVICE_AUDIENCE": "api://uks-dev-lookup-service-ca",
            "LOOKUP_SERVICE_TIMEOUT_SECONDS": "4.5",
            "LOOKUP_SERVICE_MAX_RETRIES": "2",
            "LOOKUP_SERVICE_RETRY_BACKOFF_SECONDS": "0.25",
            "LOOKUP_CLIENT_CACHE_TTL_SECONDS": "30",
            "LOOKUP_CLIENT_CACHE_MAX_ENTRIES": "250",
        }
        with patch.dict(os.environ, env, clear=True):
            client = LookupClient.from_env(fallback_url_env="REFERENCE_DATA_API_BASE_URL")

        self.assertEqual(client.config.base_url, "https://fallback.local")
        self.assertEqual(client.config.audience, "api://uks-dev-lookup-service-ca")
        self.assertEqual(client.config.timeout_seconds, 4.5)
        self.assertEqual(client.config.max_retries, 2)
        self.assertEqual(client.config.retry_backoff_seconds, 0.25)
        self.assertEqual(client.config.cache_ttl_seconds, 30.0)
        self.assertEqual(client.config.cache_max_entries, 250)
        client.close()

    def test_from_env_primary_url_takes_precedence_over_fallback(self) -> None:
        env = {
            "LOOKUP_SERVICE_URL": "https://primary.local",
            "REFERENCE_DATA_API_BASE_URL": "https://fallback.local",
        }
        with patch.dict(os.environ, env, clear=True):
            client = LookupClient.from_env(fallback_url_env="REFERENCE_DATA_API_BASE_URL")

        self.assertEqual(client.config.base_url, "https://primary.local")
        client.close()

    def test_from_env_invalid_numeric_raises_runtime_error(self) -> None:
        with patch.dict(os.environ, {"LOOKUP_SERVICE_MAX_RETRIES": "abc"}, clear=True):
            with self.assertRaises(RuntimeError):
                LookupClient.from_env()

        with patch.dict(os.environ, {"LOOKUP_SERVICE_TIMEOUT_SECONDS": "abc"}, clear=True):
            with self.assertRaises(RuntimeError):
                LookupClient.from_env()

    def test_default_pool_configures_retry_without_404(self) -> None:
        with LookupClient("https://lookup.local", max_retries=4, retry_backoff_seconds=0.75) as client:
            self.assertIsNotNone(client._pool)
            if client._pool is None:
                self.fail("Expected LookupClient to create a urllib3.PoolManager")
            retries = client._pool.connection_pool_kw["retries"]
            self.assertEqual(retries.total, 4)
            self.assertEqual(retries.backoff_factor, 0.75)
            self.assertEqual(retries.status_forcelist, [429, 502, 503, 504])
            self.assertNotIn(404, retries.status_forcelist)
            self.assertEqual(retries.allowed_methods, frozenset({"GET"}))

    def test_thread_safety_under_concurrent_lookups(self) -> None:
        cred = _FakeCredential([AccessToken("shared-tok", 9999999999)])
        http = _FakeHttp([_FakeResponse(200, _ok_body("OK"))])
        client = LookupClient(
            "https://lookup.local",
            audience="api://uks-dev-lookup-service-ca",
            cache_ttl_seconds=60.0,
            http=http,
            credential=cred,
        )
        results: list[str] = []
        errors: list[Exception] = []

        def worker(idx: int) -> None:
            try:
                results.append(client.get("t", f"k{idx % 3}"))
            except Exception as exc:  # pragma: no cover
                errors.append(exc)

        threads = [threading.Thread(target=worker, args=(i,)) for i in range(12)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()

        self.assertEqual(errors, [])
        self.assertEqual(results, ["OK"] * 12)
        self.assertEqual(len(cred.requested_scopes), 1)

    def test_urllib3_retry_warning_redacts_lookup_query_keys(self) -> None:
        body = _ok_body("2")
        attempts = 0

        def fake_make_request(
            self_pool: object, conn: object, method: str, url: str, **kwargs: object
        ) -> HTTPResponse:
            nonlocal attempts
            attempts += 1
            if attempts == 1:
                raise urllib3.exceptions.ProtocolError("Connection aborted.")
            return HTTPResponse(
                body=io.BytesIO(body),
                headers={"Content-Type": "application/json"},
                status=200,
                preload_content=True,
            )

        with LookupClient("http://lookup.local", max_retries=1, retry_backoff_seconds=0.0) as client:
            with (
                patch.object(urllib3.connectionpool.HTTPConnectionPool, "_make_request", fake_make_request),
                self.assertLogs("urllib3.connectionpool", level="WARNING") as captured,
            ):
                result = client.get(
                    "pims_to_mpi_codes",
                    {"code_type": "gender", "pims_code": "SENSITIVE_KEY_123"},
                )

        self.assertEqual(result, "2")
        self.assertEqual(attempts, 2)
        combined_logs = "\n".join(captured.output)
        self.assertIn("/api/v1/lookup/pims_to_mpi_codes?<redacted>", combined_logs)
        self.assertNotIn("SENSITIVE_KEY_123", combined_logs)
        self.assertNotIn("pims_code", combined_logs)

        # Unrelated urllib3 log messages must pass through untouched.
        cp_logger = logging.getLogger("urllib3.connectionpool")
        with self.assertLogs("urllib3.connectionpool", level="WARNING") as other_logs:
            cp_logger.warning("Retrying after error: %s", "/other/service?keep=visible")
        self.assertIn("/other/service?keep=visible", "\n".join(other_logs.output))


if __name__ == "__main__":
    unittest.main()
