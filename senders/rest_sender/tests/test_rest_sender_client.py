import base64
import json
import unittest
from typing import Any, Optional
from unittest.mock import MagicMock

import requests

from rest_sender.app_config import PROFILE_CDR_HL7_B64, PROFILE_FHIR_ASYNC
from rest_sender.auth import ApiKeyAuth
from rest_sender.errors import (
    AuthorizationDeliveryError,
    PermanentDeliveryError,
    TransientDeliveryError,
    UnconfirmedDeliveryError,
)
from rest_sender.rest_sender_client import RestSenderClient
from rest_sender.rest_sender_client import logger as client_logger

ENDPOINT = "https://wpas-fhir.example.test/fhir/r4/$process-message"
STATUS = "https://wpas-fhir.example.test/fhir/r4/status/12345"
BUNDLE = '{"resourceType":"Bundle","type":"message"}'

CDR_ENDPOINT = "https://sit.api.nhs.wales/cdr/hl7v2/v0"
SAMPLE_HL7 = "MSH|^~\\&|WDS|WDS|CDR|CDR|20260401120000||ADT^A28|MSG001|P|2.5\rPID|1||9999999999^^^NHS||SECRET^PATIENT"
CDR_SUCCESS_BODY = {
    "name": "projects/p/locations/europe-west2/datasets/d/hl7V2Stores/s/messages/msg-123",
    "data": base64.b64encode(SAMPLE_HL7.encode("utf-8")).decode("ascii"),
    "messageType": "ADT",
    "createTime": "2026-04-01T12:00:01Z",
    "patientIds": [{"value": "9999999999", "type": "NHS"}],
    "schematizedData": {"data": "SENSITIVE_PII_NAME"},
}


def _response(status: int, headers: Optional[dict[str, str]] = None, body: Optional[Any] = None) -> MagicMock:
    response = MagicMock(spec=requests.Response)
    response.status_code = status
    response.headers = headers or {}
    response.reason = "reason"
    response.text = "" if body is None else str(body)
    if body is None:
        response.json.side_effect = ValueError("no body")
    else:
        response.json.return_value = body
    return response


def _outcome(severity: str, text: str = "detail") -> dict[str, Any]:
    issue = {"severity": severity, "code": "x", "details": {"text": text}}
    return {"resourceType": "OperationOutcome", "issue": [issue]}


def _wrapper(status: str, stage: str, outcome: Optional[dict[str, Any]]) -> dict[str, Any]:
    """Promptly's status endpoint response shape (observed in staging)."""
    details: dict[str, Any] = {"currentStage": stage}
    if outcome is not None:
        details["operationOutcome"] = outcome
    return {"traceId": "12345", "status": status, "message": "m", "details": details}


class RestSenderClientFhirTests(unittest.TestCase):
    def setUp(self) -> None:
        self.session = MagicMock(spec=requests.Session)
        self.sleeps: list[float] = []
        self.clock = 0.0

    def _monotonic(self) -> float:
        return self.clock

    def _sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.clock += seconds

    def _client(self, **kwargs: Any) -> RestSenderClient:
        return RestSenderClient(
            ENDPOINT, ApiKeyAuth("key"), profile=PROFILE_FHIR_ASYNC, session=self.session,
            sleep=self._sleep, monotonic=self._monotonic, **kwargs,
        )

    def test_accepted_then_polled_to_success(self) -> None:
        self.session.request.side_effect = [
            _response(202, {"Content-Location": STATUS}),
            _response(202, {"Retry-After": "10", "X-Progress": "Processing"}),
            _response(200, body=_outcome("information")),
        ]

        self._client().send_bundle(BUNDLE)

        post_call = self.session.request.call_args_list[0]
        self.assertEqual(post_call.args, ("POST", ENDPOINT))
        self.assertEqual(post_call.kwargs["headers"]["Content-Type"], "application/fhir+json")
        self.assertEqual(post_call.kwargs["headers"]["Accept"], "application/fhir+json")
        self.assertEqual(post_call.kwargs["headers"]["X-API-Key"], "key")
        self.assertEqual(post_call.kwargs["data"], BUNDLE.encode())
        self.assertEqual(self.session.request.call_args_list[1].args, ("GET", STATUS))
        self.assertEqual(self.sleeps, [10.0])

    def test_relative_content_location_is_resolved(self) -> None:
        self.session.request.side_effect = [
            _response(202, {"Content-Location": "/fhir/r4/status/12345"}),
            _response(200, body=_outcome("information")),
        ]
        self._client().send_bundle(BUNDLE)
        self.assertEqual(self.session.request.call_args_list[1].args, ("GET", STATUS))

    def test_status_url_on_other_host_is_rejected(self) -> None:
        self.session.request.side_effect = [_response(202, {"Content-Location": "https://evil.test/status/1"})]
        with self.assertRaises(PermanentDeliveryError):
            self._client().send_bundle(BUNDLE)
        self.assertEqual(self.session.request.call_count, 1)

    def test_status_url_with_downgraded_scheme_is_rejected(self) -> None:
        self.session.request.side_effect = [
            _response(202, {"Content-Location": "http://wpas-fhir.example.test/status/1"})
        ]
        with self.assertRaises(PermanentDeliveryError):
            self._client().send_bundle(BUNDLE)
        self.assertEqual(self.session.request.call_count, 1)

    def test_missing_status_url_after_202_is_unconfirmed(self) -> None:
        self.session.request.side_effect = [_response(202, body={"traceId": "abc-123"})]
        with self.assertRaises(UnconfirmedDeliveryError) as ctx:
            self._client().send_bundle(BUNDLE)
        self.assertEqual(ctx.exception.trace_id, "abc-123")
        self.assertEqual(self.session.request.call_count, 1)

    def test_status_url_from_body_is_used_when_header_missing(self) -> None:
        self.session.request.side_effect = [
            _response(202, body={"status": "Accepted", "traceId": "abc-123", "statusUrl": STATUS}),
            _response(200, body=_outcome("information")),
        ]
        with self.assertLogs(client_logger, level="INFO") as logs:
            self._client().send_bundle(BUNDLE)
        self.assertEqual(self.session.request.call_args_list[1].args, ("GET", STATUS))
        self.assertIn("traceId: abc-123", logs.output[0])

    def test_status_url_from_body_on_other_host_is_rejected(self) -> None:
        self.session.request.side_effect = [_response(202, body={"statusUrl": "https://evil.test/status/1"})]
        with self.assertRaises(PermanentDeliveryError):
            self._client().send_bundle(BUNDLE)
        self.assertEqual(self.session.request.call_count, 1)

    def test_promptly_wrapper_polls_until_complete(self) -> None:
        self.session.request.side_effect = [
            _response(202, body={"statusUrl": STATUS}),
            _response(200, body=_wrapper("PROCESSING", "VALIDATING", None)),
            _response(200, body=_wrapper("COMPLETED", "COMPLETE", _outcome("information"))),
        ]
        self._client(poll_interval_seconds=5).send_bundle(BUNDLE)
        self.assertEqual(self.session.request.call_count, 3)
        self.assertEqual(self.sleeps, [5.0])

    def test_promptly_wrapper_validation_failure_is_permanent(self) -> None:
        self.session.request.side_effect = [
            _response(202, body={"statusUrl": STATUS}),
            _response(200, body=_wrapper("VALIDATION_FAILED", "COMPLETE", _outcome("error", "Bad slice"))),
        ]
        with self.assertRaises(PermanentDeliveryError) as ctx:
            self._client().send_bundle(BUNDLE)
        self.assertIn("VALIDATION_FAILED", ctx.exception.detail)
        self.assertIn("traceId 12345", ctx.exception.detail)
        self.assertIn("Bad slice", ctx.exception.detail)

    def test_validation_failure_keeps_every_issue_beyond_first_500_chars(self) -> None:
        # Promptly reports the closed-slice failure first; the real cause comes in a later issue.
        outcome = {
            "resourceType": "OperationOutcome",
            "issue": [
                {"severity": "error", "code": "invalid", "details": {"text": "Does not match slice " + "x" * 600}},
                {"severity": "error", "code": "invalid", "expression": ["Bundle.entry[0].resource.focus[2]"],
                 "details": {"text": "the real cause"}},
            ],
        }
        self.session.request.side_effect = [
            _response(202, body={"statusUrl": STATUS}),
            _response(200, body=_wrapper("VALIDATION_FAILED", "COMPLETE", outcome)),
        ]
        with self.assertRaises(PermanentDeliveryError) as ctx:
            self._client().send_bundle(BUNDLE)
        self.assertIn("2 issue(s)", ctx.exception.detail)
        self.assertIn("@ Bundle.entry[0].resource.focus[2]: the real cause", ctx.exception.detail)

    def test_promptly_wrapper_failed_status_without_error_issues_is_permanent(self) -> None:
        self.session.request.side_effect = [
            _response(202, body={"statusUrl": STATUS}),
            _response(200, body=_wrapper("PROCESSING_FAILED", "COMPLETE", None)),
        ]
        with self.assertRaises(PermanentDeliveryError):
            self._client().send_bundle(BUNDLE)

    def test_promptly_wrapper_complete_without_outcome_is_unconfirmed(self) -> None:
        self.session.request.side_effect = [
            _response(202, body={"statusUrl": STATUS}),
            _response(200, body=_wrapper("COMPLETED", "COMPLETE", None)),
        ]
        with self.assertRaises(UnconfirmedDeliveryError):
            self._client().send_bundle(BUNDLE)

    def test_validated_is_delivered_without_waiting_for_complete(self) -> None:
        # Promptly: VALIDATED = accepted for integration; INTEGRATION may not reach COMPLETE for a long time.
        self.session.request.side_effect = [
            _response(202, body={"traceId": "abc-123", "statusUrl": STATUS}),
            _response(200, body=_wrapper("PROCESSING", "VALIDATION", None)),
            _response(200, body=_wrapper("VALIDATED", "INTEGRATION", None)),
        ]
        self._client().send_bundle(BUNDLE)
        self.assertEqual(self.session.request.call_count, 3)

    def test_validation_failed_before_complete_is_permanent(self) -> None:
        self.session.request.side_effect = [
            _response(202, body={"statusUrl": STATUS}),
            _response(200, body=_wrapper("VALIDATION_FAILED", "VALIDATION", None)),
        ]
        with self.assertRaises(PermanentDeliveryError):
            self._client().send_bundle(BUNDLE)

    def test_server_errors_while_polling_are_unconfirmed_and_never_resend(self) -> None:
        self.session.request.side_effect = [
            _response(202, body={"traceId": "abc-123", "statusUrl": STATUS}),
        ] + [_response(503) for _ in range(3)]
        with self.assertRaises(UnconfirmedDeliveryError) as ctx:
            self._client(max_attempts=3).send_bundle(BUNDLE)
        self.assertEqual(ctx.exception.trace_id, "abc-123")
        self.assertEqual(ctx.exception.status_url, STATUS)
        posts = [c for c in self.session.request.call_args_list if c.args[0] == "POST"]
        self.assertEqual(len(posts), 1)

    def test_short_retry_after_cannot_poll_faster_than_interval(self) -> None:
        self.session.request.side_effect = [
            _response(202, body={"statusUrl": STATUS}),
            _response(202, {"Retry-After": "2"}),
            _response(200, body=_wrapper("VALIDATED", "INTEGRATION", None)),
        ]
        self._client().send_bundle(BUNDLE)
        self.assertEqual(self.sleeps, [10.0])

    def test_error_outcome_on_200_is_permanent(self) -> None:
        self.session.request.side_effect = [
            _response(202, {"Content-Location": STATUS}),
            _response(200, body=_outcome("error", "Invalid message format")),
        ]
        with self.assertRaises(PermanentDeliveryError) as ctx:
            self._client().send_bundle(BUNDLE)
        self.assertIn("Invalid message format", ctx.exception.detail)

    def test_200_without_operation_outcome_is_transient(self) -> None:
        for body in (None, {"resourceType": "Bundle"}, ["not", "a", "dict"]):
            with self.subTest(body=body):
                self.session.request.side_effect = [_response(200, body=body)]
                with self.assertRaises(TransientDeliveryError):
                    self._client().send_bundle(BUNDLE)

    def test_polled_200_without_operation_outcome_is_unconfirmed(self) -> None:
        self.session.request.side_effect = [_response(202, {"Content-Location": STATUS}), _response(200)]
        with self.assertRaises(UnconfirmedDeliveryError):
            self._client().send_bundle(BUNDLE)

    def test_poll_retry_wait_cannot_outlast_polling_deadline(self) -> None:
        self.session.request.side_effect = [
            _response(202, {"Content-Location": STATUS}),
            _response(429, {"Retry-After": "60"}),
        ]
        with self.assertRaises(UnconfirmedDeliveryError):
            self._client(poll_timeout_seconds=10).send_bundle(BUNDLE)
        self.assertEqual(self.sleeps, [])

    def test_poll_request_timeout_is_capped_by_remaining_budget(self) -> None:
        self.session.request.side_effect = [
            _response(202, {"Content-Location": STATUS}),
            _response(200, body=_outcome("information")),
        ]
        self._client(poll_timeout_seconds=10, timeout_seconds=30).send_bundle(BUNDLE)
        self.assertEqual(self.session.request.call_args_list[1].kwargs["timeout"], 10)

    def test_polling_gives_up_after_timeout(self) -> None:
        self.session.request.side_effect = [_response(202, {"Content-Location": STATUS})] + [
            _response(202, {"Retry-After": "30"}) for _ in range(10)
        ]
        with self.assertRaises(UnconfirmedDeliveryError):
            self._client(poll_timeout_seconds=60).send_bundle(BUNDLE)
        posts = [c for c in self.session.request.call_args_list if c.args[0] == "POST"]
        self.assertEqual(len(posts), 1)

    def test_poll_404_is_unconfirmed_not_rejected(self) -> None:
        # Seen when Promptly was unavailable after accepting the bundle; it must not be dead-lettered as rejected.
        self.session.request.side_effect = [
            _response(202, body={"traceId": "abc-123", "statusUrl": STATUS}),
            _response(404, body=_outcome("error", "not found")),
        ]
        with self.assertRaises(UnconfirmedDeliveryError) as ctx:
            self._client().send_bundle(BUNDLE)
        self.assertEqual(ctx.exception.trace_id, "abc-123")
        self.assertEqual(ctx.exception.status_url, STATUS)
        self.assertIn("404", ctx.exception.detail)
        self.assertEqual(self.session.request.call_count, 2)

    def test_poll_4xx_other_than_404_is_still_permanent(self) -> None:
        self.session.request.side_effect = [
            _response(202, {"Content-Location": STATUS}),
            _response(400, body=_outcome("error", "bad")),
        ]
        with self.assertRaises(PermanentDeliveryError):
            self._client().send_bundle(BUNDLE)

    def test_400_409_and_404_are_not_retried(self) -> None:
        for status in (400, 404, 409):
            with self.subTest(status=status):
                self.session.request.reset_mock()
                self.session.request.side_effect = [_response(status, body=_outcome("error", "nope"))]
                with self.assertRaises(PermanentDeliveryError) as ctx:
                    self._client().send_bundle(BUNDLE)
                self.assertEqual(ctx.exception.status_code, status)
                self.assertEqual(self.session.request.call_count, 1)

    def test_401_and_403_are_not_retried_with_api_key(self) -> None:
        for status in (401, 403):
            with self.subTest(status=status):
                self.session.request.reset_mock()
                self.session.request.side_effect = [_response(status)]
                with self.assertRaises(AuthorizationDeliveryError):
                    self._client().send_bundle(BUNDLE)
                self.assertEqual(self.session.request.call_count, 1)

    def test_401_with_oauth_refreshes_token_once(self) -> None:
        auth = MagicMock()
        auth.headers.return_value = {"Authorization": "Bearer t"}
        auth.invalidate.return_value = True
        self.session.request.side_effect = [_response(401), _response(401)]
        client = RestSenderClient(ENDPOINT, auth, session=self.session, sleep=self._sleep)

        with self.assertRaises(AuthorizationDeliveryError):
            client.send_bundle(BUNDLE)

        self.assertEqual(self.session.request.call_count, 2)
        auth.invalidate.assert_called_once()

    def test_429_waits_for_retry_after_then_succeeds(self) -> None:
        self.session.request.side_effect = [
            _response(429, {"Retry-After": "7"}),
            _response(202, {"Content-Location": STATUS}),
            _response(200, body=_outcome("information")),
        ]
        self._client().send_bundle(BUNDLE)
        self.assertEqual(self.sleeps, [7.0])

    def test_retry_after_is_capped(self) -> None:
        self.session.request.side_effect = [
            _response(429, {"Retry-After": "9999"}),
            _response(200, body=_outcome("information")),
        ]
        self._client(max_retry_after_seconds=60).send_bundle(BUNDLE)
        self.assertEqual(self.sleeps, [60.0])

    def test_500_retries_with_exponential_backoff_then_fails(self) -> None:
        self.session.request.side_effect = [_response(500, body=_outcome("error", "boom"))] * 3
        with self.assertRaises(TransientDeliveryError):
            self._client(max_attempts=3, backoff_seconds=2).send_bundle(BUNDLE)
        self.assertEqual(self.session.request.call_count, 3)
        self.assertEqual(self.sleeps, [2.0, 4.0])

    def test_network_error_is_retried_then_succeeds(self) -> None:
        self.session.request.side_effect = [
            requests.exceptions.ConnectionError("down"),
            requests.exceptions.Timeout("slow"),
            _response(200, body=_outcome("information")),
        ]
        self._client(max_attempts=3).send_bundle(BUNDLE)
        self.assertEqual(self.session.request.call_count, 3)

    def test_redirects_are_not_followed(self) -> None:
        self.session.request.side_effect = [_response(302, {"Location": "https://other.test"})]
        with self.assertRaises(PermanentDeliveryError):
            self._client().send_bundle(BUNDLE)
        self.assertFalse(self.session.request.call_args.kwargs["allow_redirects"])

    def test_plain_http_requires_explicit_opt_in(self) -> None:
        with self.assertRaises(ValueError):
            RestSenderClient("http://localhost/$process-message", ApiKeyAuth("key"))
        RestSenderClient("http://localhost/$process-message", ApiKeyAuth("key"), allow_insecure_http=True)


class RestSenderClientCdrTests(unittest.TestCase):
    def setUp(self) -> None:
        self.session = MagicMock(spec=requests.Session)
        self.auth = MagicMock()
        self.auth.headers.return_value = {"Authorization": "Bearer apigee-token"}
        self.auth.invalidate.return_value = True
        self.sleeps: list[float] = []

    def _client(self, **kwargs: Any) -> RestSenderClient:
        return RestSenderClient(
            CDR_ENDPOINT,
            self.auth,
            profile=PROFILE_CDR_HL7_B64,
            session=self.session,
            sleep=self.sleeps.append,
            **kwargs,
        )

    def test_encodes_hl7_as_base64_json_and_redacts_pii_from_logs(self) -> None:
        self.session.request.return_value = _response(
            200,
            headers={"x-request-id": "req-abc-123"},
            body=CDR_SUCCESS_BODY,
        )

        with self.assertLogs(client_logger, level="INFO") as logs:
            self._client().send(SAMPLE_HL7)

        call = self.session.request.call_args
        self.assertEqual(call.args, ("POST", CDR_ENDPOINT))
        self.assertEqual(call.kwargs["headers"]["Content-Type"], "application/json")
        self.assertEqual(call.kwargs["headers"]["Accept"], "application/json")
        self.assertEqual(call.kwargs["headers"]["Authorization"], "Bearer apigee-token")
        self.assertFalse(call.kwargs["allow_redirects"])

        sent_body = json.loads(call.kwargs["data"].decode("utf-8"))
        self.assertEqual(base64.b64decode(sent_body["message"]["data"]).decode("utf-8"), SAMPLE_HL7)

        combined_logs = "\n".join(logs.output)
        self.assertIn("req-abc-123", combined_logs)
        self.assertIn("messages/msg-123", combined_logs)
        self.assertIn("ADT", combined_logs)
        # PII MUST NOT be logged
        self.assertNotIn("9999999999", combined_logs)
        self.assertNotIn("SECRET^PATIENT", combined_logs)
        self.assertNotIn("SENSITIVE_PII_NAME", combined_logs)

    def test_missing_name_in_200_response_is_transient(self) -> None:
        for body in (None, {}, {"name": ""}, ["not-a-dict"]):
            with self.subTest(body=body):
                self.session.request.side_effect = [_response(200, body=body)]
                with self.assertRaises(TransientDeliveryError):
                    self._client().send(SAMPLE_HL7)

    def test_401_refreshes_token_once_and_succeeds(self) -> None:
        self.session.request.side_effect = [
            _response(401),
            _response(200, body=CDR_SUCCESS_BODY),
        ]
        self._client().send(SAMPLE_HL7)
        self.assertEqual(self.session.request.call_count, 2)
        self.auth.invalidate.assert_called_once()

    def test_400_and_422_raise_permanent_error_with_sanitised_detail(self) -> None:
        self.session.request.return_value = _response(
            400,
            headers={"x-request-id": "req-err-1"},
            body={
                "error": {
                    "code": 400,
                    "message": "Invalid HL7v2 message for 9999999999 SECRET^PATIENT",
                    "status": "INVALID_ARGUMENT",
                }
            },
        )
        with self.assertRaises(PermanentDeliveryError) as ctx:
            self._client().send(SAMPLE_HL7)
        self.assertEqual(ctx.exception.status_code, 400)
        self.assertIn("req-err-1", ctx.exception.detail)
        self.assertIn("INVALID_ARGUMENT", ctx.exception.detail)
        self.assertNotIn("9999999999", ctx.exception.detail)
        self.assertNotIn("SECRET^PATIENT", ctx.exception.detail)
        self.assertEqual(self.session.request.call_count, 1)

    def test_apigee_fault_omits_faultstring_and_retains_errorcode(self) -> None:
        self.session.request.return_value = _response(
            403,
            headers={"x-request-id": "req-fault-1"},
            body={
                "fault": {
                    "faultstring": "Rejected payload 9999999999 SECRET^PATIENT",
                    "detail": {"errorcode": "oauth.v2.InvalidAccessToken"},
                }
            },
        )
        with self.assertRaises(AuthorizationDeliveryError) as ctx:
            self._client().send(SAMPLE_HL7)
        self.assertIn("req-fault-1", ctx.exception.detail)
        self.assertIn("oauth.v2.InvalidAccessToken", ctx.exception.detail)
        self.assertNotIn("9999999999", ctx.exception.detail)
        self.assertNotIn("SECRET^PATIENT", ctx.exception.detail)

    def test_5xx_redacts_echoed_pii_from_transient_error(self) -> None:
        raw_500 = _response(500, headers={"x-request-id": "req-5xx-raw"})
        raw_500.text = f"Internal error echoing {SAMPLE_HL7}"
        json_500 = _response(
            502,
            headers={"x-request-id": "req-5xx-json"},
            body={"echoed": SAMPLE_HL7, "patient": "SECRET^PATIENT"},
        )
        for response, expected_req_id in ((raw_500, "req-5xx-raw"), (json_500, "req-5xx-json")):
            with self.subTest(request_id=expected_req_id):
                self.session.request.return_value = response
                with self.assertRaises(TransientDeliveryError) as ctx:
                    self._client(max_attempts=1).send(SAMPLE_HL7)
                msg = str(ctx.exception)
                self.assertIn(expected_req_id, msg)
                self.assertNotIn("9999999999", msg)
                self.assertNotIn("SECRET^PATIENT", msg)


if __name__ == "__main__":
    unittest.main()
