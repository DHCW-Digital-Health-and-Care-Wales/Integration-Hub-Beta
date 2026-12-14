import unittest
from unittest.mock import MagicMock, patch

from message_bus_lib.dead_letter import DeadLetterMessage

from rest_sender import application
from rest_sender.app_config import PROFILE_CDR_HL7_B64, PROFILE_FHIR_ASYNC
from rest_sender.errors import (
    AuthorizationDeliveryError,
    PermanentDeliveryError,
    TransientDeliveryError,
    UnconfirmedDeliveryError,
)

VALID_BUNDLE = '{"resourceType":"Bundle","type":"message","entry":[]}'
VALID_HL7 = "MSH|^~\\&|WDS|WDS|CDR|CDR|20260401120000||ADT^A28|MSG001|P|2.5\rPID|1||9999999999"


def _message(body: str) -> MagicMock:
    message = MagicMock()
    message.body = [body.encode("utf-8")]
    return message


class ProcessMessageTests(unittest.TestCase):
    def setUp(self) -> None:
        self.client = MagicMock()
        self.client.profile = PROFILE_FHIR_ASYNC
        self.event_logger = MagicMock()
        self.metric_sender = MagicMock()
        patcher = patch.object(application, "extract_metadata", return_value={"CorrelationId": "corr-1"})
        patcher.start()
        self.addCleanup(patcher.stop)

    def _process(self, body: str = VALID_BUNDLE) -> bool:
        return application._process_message(_message(body), self.client, self.event_logger, self.metric_sender)

    def test_delivered_message_is_completed_and_counted(self) -> None:
        self.assertTrue(self._process())
        self.client.send.assert_called_once_with(VALID_BUNDLE)
        self.metric_sender.send_message_sent_metric.assert_called_once()
        self.event_logger.log_message_processed.assert_called_once()

    def test_invalid_bundle_is_dead_lettered_without_sending(self) -> None:
        for body in ("not json", '{"resourceType":"Patient"}', '{"resourceType":"Bundle","type":"transaction"}', "[]"):
            with self.subTest(body=body), self.assertRaises(DeadLetterMessage) as ctx:
                self._process(body)
            self.assertEqual(ctx.exception.reason, "InvalidFhirBundle")
        self.client.send.assert_not_called()

    def test_permanent_rejection_is_dead_lettered_and_logged(self) -> None:
        self.client.send.side_effect = PermanentDeliveryError(400, "invalid/x: bad")
        with self.assertRaises(DeadLetterMessage) as ctx:
            self._process()
        self.assertEqual(ctx.exception.reason, "PromptlyRejected")
        self.assertIn("400", ctx.exception.description)
        self.event_logger.log_message_failed.assert_called_once()
        self.metric_sender.send_message_sent_metric.assert_not_called()

    def test_authorization_failure_alerts_and_abandons(self) -> None:
        self.client.send.side_effect = AuthorizationDeliveryError(403, "forbidden")
        with self.assertLogs(application.logger, level="ERROR") as logs:
            self.assertFalse(self._process())
        self.assertTrue(any("ALERT" in line for line in logs.output))

    def test_transient_failure_abandons(self) -> None:
        self.client.send.side_effect = TransientDeliveryError("gave up")
        self.assertFalse(self._process())
        self.event_logger.log_message_failed.assert_called_once()

    def test_unconfirmed_delivery_is_dead_lettered_not_abandoned(self) -> None:
        # Abandoning would redeliver and resend, and Promptly counts every submission as a new message.
        self.client.send.side_effect = UnconfirmedDeliveryError("trace-1", "https://p.test/status/1", "timed out")
        with self.assertRaises(DeadLetterMessage) as ctx:
            self._process()
        self.assertEqual(ctx.exception.reason, "PromptlyUnconfirmed")
        self.assertIn("trace-1", ctx.exception.description)
        self.assertIn("https://p.test/status/1", ctx.exception.description)
        self.event_logger.log_message_failed.assert_called_once()
        self.metric_sender.send_message_sent_metric.assert_not_called()

    def test_cdr_profile_delivers_valid_hl7_and_dead_letters_invalid(self) -> None:
        self.client.profile = PROFILE_CDR_HL7_B64
        self.assertTrue(self._process(VALID_HL7))
        self.client.send.assert_called_once_with(VALID_HL7)

        self.client.send.reset_mock()
        for bad in ("", "   ", "PID|1||no-msh", '{"not":"hl7"}'):
            with self.subTest(bad=bad), self.assertRaises(DeadLetterMessage) as ctx:
                self._process(bad)
            self.assertEqual(ctx.exception.reason, "InvalidHl7Message")
        self.client.send.assert_not_called()

    def test_cdr_permanent_rejection_uses_cdr_rejected_reason(self) -> None:
        self.client.profile = PROFILE_CDR_HL7_B64
        self.client.send.side_effect = PermanentDeliveryError(400, "bad hl7")
        with self.assertRaises(DeadLetterMessage) as ctx:
            self._process(VALID_HL7)
        self.assertEqual(ctx.exception.reason, "CdrRejected")


if __name__ == "__main__":
    unittest.main()
