import base64
import json
import unittest

from http_mock_receiver.cdr_handler import (
    JWT_CLIENT_ASSERTION_TYPE,
    handle_cdr_hl7,
    issue_mock_token,
)

SAMPLE_HL7 = "MSH|^~\\&|WDS|WDS|CDR|CDR|20260401120000||ADT^A28|MSG001|P|2.5\rPID|1||9999999999"


class CdrHandlerTests(unittest.TestCase):
    def test_issue_mock_token_returns_apigee_shape(self) -> None:
        form = (
            f"grant_type=client_credentials"
            f"&client_assertion_type={JWT_CLIENT_ASSERTION_TYPE}"
            f"&client_assertion=hdr.payload.sig"
        )
        result = issue_mock_token(form)
        self.assertEqual(result.status_code, 200)
        self.assertEqual(result.body["expires_in"], "3599")
        self.assertEqual(result.body["token_type"], "Bearer")
        self.assertTrue(result.body["access_token"].startswith("mock-apigee-token-"))

    def test_issue_mock_token_rejects_bad_grant_or_jwt(self) -> None:
        self.assertEqual(issue_mock_token("grant_type=password").status_code, 400)
        bad_jwt = (
            f"grant_type=client_credentials"
            f"&client_assertion_type={JWT_CLIENT_ASSERTION_TYPE}"
            f"&client_assertion=not-a-jwt"
        )
        self.assertEqual(issue_mock_token(bad_jwt).status_code, 401)

    def test_handle_cdr_hl7_accepts_valid_payload(self) -> None:
        encoded = base64.b64encode(SAMPLE_HL7.encode("utf-8")).decode("ascii")
        body = json.dumps({"message": {"data": encoded}})
        result = handle_cdr_hl7(body, "Bearer mock-tok")
        self.assertEqual(result.status_code, 200)
        self.assertEqual(result.decoded_hl7, SAMPLE_HL7)
        self.assertEqual(result.body["messageType"], "ADT")
        self.assertTrue(result.body["name"].startswith("projects/mock/"))
        self.assertIn("x-request-id", result.headers)

    def test_handle_cdr_hl7_accepts_api_key_auth(self) -> None:
        encoded = base64.b64encode(SAMPLE_HL7.encode("utf-8")).decode("ascii")
        body = json.dumps({"message": {"data": encoded}})
        result = handle_cdr_hl7(body, None, "local-dev-key")
        self.assertEqual(result.status_code, 200)
        self.assertEqual(result.decoded_hl7, SAMPLE_HL7)

    def test_handle_cdr_hl7_requires_auth_and_valid_msh(self) -> None:
        encoded = base64.b64encode(SAMPLE_HL7.encode("utf-8")).decode("ascii")
        self.assertEqual(handle_cdr_hl7(json.dumps({"message": {"data": encoded}}), None).status_code, 401)
        self.assertEqual(handle_cdr_hl7(json.dumps({"message": {"data": encoded}}), None, "   ").status_code, 401)
        bad_hl7 = base64.b64encode(b"PID|1||no-msh").decode("ascii")
        self.assertEqual(handle_cdr_hl7(json.dumps({"message": {"data": bad_hl7}}), "Bearer tok").status_code, 400)

    def test_handle_cdr_hl7_rejects_non_object_envelope_with_400(self) -> None:
        for raw_body in ('{"message":"invalid"}', '{"message":[1]}', '{"message":null}', "[1]"):
            with self.subTest(raw_body=raw_body):
                result = handle_cdr_hl7(raw_body, "Bearer tok")
                self.assertEqual(result.status_code, 400)
                self.assertEqual(result.body["error"]["status"], "INVALID_ARGUMENT")


if __name__ == "__main__":
    unittest.main()
