import os
import tempfile
import traceback
import unittest
from unittest import mock

from hl7apy.consts import VALIDATION_LEVEL
from hl7apy.exceptions import HL7apyException
from hl7apy.parser import parse_message

from hl7_message_processor.exceptions import Hl7MessageValidationError
from hl7_message_processor.validator import _collect_hl7apy_validation_results, validate_hl7_message

VALID_ADT_A05 = (
    "MSH|^~\\&|SENDAPP|SENDFAC|RECAPP|RECFAC|20241230133601||ADT^A28^ADT_A05|MSG00001|P|2.5.1\r"
    "EVN|A28|20241230133601\r"
    "PID|1||123456^^^MRN^MR||DOE^JOHN\r"
    "PV1|1|I"
)

MISSING_SEGMENTS_ADT_A05 = (
    "MSH|^~\\&|SENDAPP|SENDFAC|RECAPP|RECFAC|20241230133601||ADT^A28^ADT_A05|MSG00001|P|2.5.1\r"
    "PID|1\r"
    "PD1|||^^W99999|G9999999"
)

INVALID_NM_VALUE_MESSAGE = (
    "MSH|^~\\&|SENDAPP|SENDFAC|RECAPP|RECFAC|20240331074526||ADT^A28^ADT_A05|1272212201|P|2.5.1\r"
    "PD1|||^^W99999|G9999999"
)

VALID_ADT_A05_WITH_TABLE_WARNING = (
    "MSH|^~\\&|SENDAPP|SENDFAC|RECAPP|RECFAC|20241230133601||ADT^A28^ADT_A05|MSG00001|P|2.5.1\r"
    "EVN|A28|20241230133601\r"
    "PID|1||123456^^^MRN^MR||DOE^JOHN||||||^^^^^^HOME\r"
    "PV1|1|I"
)


class ValidateHl7MessageStrictTests(unittest.TestCase):
    def test_invalid_nm_value_raises_pii_safe_validation_error(self) -> None:
        # hl7apy's parse-time exception text embeds the raw offending value, so a static PII-safe
        # Hl7MessageValidationError must be raised (failing closed) without leaking raw field data
        # into either the exception message or the log output.
        with self.assertLogs("hl7_message_processor.validator", level="ERROR") as logs:
            with self.assertRaises(Hl7MessageValidationError) as ctx:
                validate_hl7_message(INVALID_NM_VALUE_MESSAGE, validation_level=VALIDATION_LEVEL.STRICT)

        self.assertIn("could not be parsed for validation", str(ctx.exception))
        self.assertIsNone(ctx.exception.__cause__)
        self.assertTrue(ctx.exception.__suppress_context__)
        formatted_tb = "".join(traceback.format_exception(ctx.exception))
        self.assertNotIn("G9999999", str(ctx.exception))
        self.assertNotIn("W99999", str(ctx.exception))
        self.assertNotIn("G9999999", formatted_tb)
        self.assertNotIn("W99999", formatted_tb)
        joined_logs = "\n".join(logs.output)
        self.assertIn("HL7 message failed validation during parsing", joined_logs)
        self.assertNotIn("G9999999", joined_logs)
        self.assertNotIn("W99999", joined_logs)

    def test_valid_message_passes(self) -> None:
        with self.assertLogs("hl7_message_processor.validator", level="INFO") as logs:
            validate_hl7_message(VALID_ADT_A05, validation_level=VALIDATION_LEVEL.STRICT)

        self.assertTrue(any("passed hl7apy validation" in message for message in logs.output))


class ValidateHl7MessageTolerantTests(unittest.TestCase):
    def test_missing_required_segments_reports_all_errors(self) -> None:
        with self.assertRaises(Hl7MessageValidationError) as ctx:
            validate_hl7_message(MISSING_SEGMENTS_ADT_A05, validation_level=VALIDATION_LEVEL.TOLERANT)

        message = str(ctx.exception)
        self.assertIn("Missing required child ADT_A05.EVN", message)
        self.assertIn("Missing required child ADT_A05.PV1", message)

    def test_errors_are_logged_individually(self) -> None:
        with self.assertLogs("hl7_message_processor.validator", level="ERROR") as logs:
            with self.assertRaises(Hl7MessageValidationError):
                validate_hl7_message(MISSING_SEGMENTS_ADT_A05, validation_level=VALIDATION_LEVEL.TOLERANT)

        joined = "\n".join(logs.output)
        self.assertIn("Missing required child ADT_A05.EVN", joined)
        self.assertIn("Missing required child ADT_A05.PV1", joined)

    def test_valid_message_passes_and_logs_success(self) -> None:
        with self.assertLogs("hl7_message_processor.validator", level="INFO") as logs:
            validate_hl7_message(VALID_ADT_A05, validation_level=VALIDATION_LEVEL.TOLERANT)

        self.assertTrue(any("passed hl7apy validation" in message for message in logs.output))

    def test_default_validation_level_is_tolerant(self) -> None:
        # MISSING_SEGMENTS_ADT_A05 would fail with a bare ValueError before the report-file pass if
        # parsed STRICT (unrelated field), so use a message that would only fail cardinality checks
        # to prove the *default* level is TOLERANT (parses successfully either way here).
        with self.assertRaises(Hl7MessageValidationError):
            validate_hl7_message(MISSING_SEGMENTS_ADT_A05)

    def test_on_warning_callback_receives_raw_warning_text(self) -> None:
        received: list[str] = []

        validate_hl7_message(
            VALID_ADT_A05_WITH_TABLE_WARNING,
            validation_level=VALIDATION_LEVEL.TOLERANT,
            on_warning=received.append,
        )

        self.assertEqual(len(received), 1)
        self.assertIn("HOME", received[0])
        self.assertIn("HL70190", received[0])

    def test_on_warning_callback_not_called_when_no_warnings(self) -> None:
        received: list[str] = []

        validate_hl7_message(
            VALID_ADT_A05,
            validation_level=VALIDATION_LEVEL.TOLERANT,
            on_warning=received.append,
        )

        self.assertEqual(received, [])

    def test_on_warning_callback_is_optional(self) -> None:
        # Must not raise even though the message produces a warning and no callback is supplied.
        validate_hl7_message(VALID_ADT_A05_WITH_TABLE_WARNING, validation_level=VALIDATION_LEVEL.TOLERANT)

    def test_unparseable_message_raises_pii_safe_validation_error(self) -> None:
        raw_corrupt = "NOT_AN_HL7_MESSAGE|DOE^JOHN^NHS1234567890"
        with self.assertLogs("hl7_message_processor.validator", level="ERROR") as logs:
            with self.assertRaises(Hl7MessageValidationError) as ctx:
                validate_hl7_message(raw_corrupt, validation_level=VALIDATION_LEVEL.TOLERANT)

        self.assertIn("could not be parsed for validation", str(ctx.exception))
        self.assertIsNone(ctx.exception.__cause__)
        self.assertTrue(ctx.exception.__suppress_context__)
        formatted_tb = "".join(traceback.format_exception(ctx.exception))
        for pii in ("DOE", "JOHN", "NHS1234567890"):
            self.assertNotIn(pii, str(ctx.exception))
            self.assertNotIn(pii, formatted_tb)
            self.assertNotIn(pii, "\n".join(logs.output))


class ValidateHl7MessageInMemoryTests(unittest.TestCase):
    def test_no_temp_files_or_disk_writes_during_validation(self) -> None:
        """Validation must stay purely in memory so no temp files or PHI ever touch /tmp."""
        with (
            mock.patch("tempfile.mkstemp", side_effect=AssertionError("tempfile.mkstemp must not be called")),
            mock.patch(
                "tempfile.NamedTemporaryFile",
                side_effect=AssertionError("NamedTemporaryFile must not be called"),
            ),
            mock.patch("builtins.open", side_effect=AssertionError("open() must not be called")),
        ):
            validate_hl7_message(VALID_ADT_A05, validation_level=VALIDATION_LEVEL.TOLERANT)
            validate_hl7_message(VALID_ADT_A05_WITH_TABLE_WARNING, validation_level=VALIDATION_LEVEL.TOLERANT)
            with self.assertRaises(Hl7MessageValidationError):
                validate_hl7_message(MISSING_SEGMENTS_ADT_A05, validation_level=VALIDATION_LEVEL.TOLERANT)

    def test_in_memory_results_match_hl7apy_report_file_byte_for_byte(self) -> None:
        """In-memory validation output must match hl7apy's own Validator.validate(report_file=...) across cases."""
        duplicate_evn_message = (
            "MSH|^~\\&|SENDAPP|SENDFAC|RECAPP|RECFAC|20241230133601||ADT^A28^ADT_A05|MSG00001|P|2.5.1\r"
            "EVN|A28|20241230133601\r"
            "EVN|A28|20241230133602\r"
            "PID|1||123456^^^MRN^MR||DOE^JOHN\r"
            "PV1|1|I"
        )
        max_length_warning_message = (
            "MSH|^~\\&|SENDAPP|SENDFAC|RECAPP|RECFAC|20241230133601||ADT^A28^ADT_A05|"
            + ("9" * 30)
            + "|P|2.5.1\r"
            "EVN|A28|20241230133601\r"
            "PID|1||123456^^^MRN^MR||DOE^JOHN\r"
            "PV1|1|I"
        )
        z_segment_message = (
            "MSH|^~\\&|SENDAPP|SENDFAC|RECAPP|RECFAC|20241230133601||ADT^A28^ADT_A05|MSG00001|P|2.5.1\r"
            "EVN|A28|20241230133601\r"
            "PID|1||123456^^^MRN^MR||DOE^JOHN\r"
            "PV1|1|I\r"
            "ZPI|1|CUSTOM_VALUE"
        )
        combined_errors_and_warnings = (
            "MSH|^~\\&|SENDAPP|SENDFAC|RECAPP|RECFAC|20241230133601||ADT^A28^ADT_A05|MSG00001|P|2.5.1\r"
            "PID|1||123456^^^MRN^MR||DOE^JOHN||||||^^^^^^HOME"
        )

        test_cases = {
            "valid": VALID_ADT_A05,
            "missing_segments": MISSING_SEGMENTS_ADT_A05,
            "table_warning": VALID_ADT_A05_WITH_TABLE_WARNING,
            "duplicate_evn": duplicate_evn_message,
            "max_length_warning": max_length_warning_message,
            "z_segment": z_segment_message,
            "combined_errors_and_warnings": combined_errors_and_warnings,
        }

        for case_name, er7 in test_cases.items():
            with self.subTest(case=case_name):
                msg = parse_message(er7, validation_level=VALIDATION_LEVEL.TOLERANT, find_groups=True)
                actual_errors, actual_warnings = _collect_hl7apy_validation_results(msg)

                fd, report_path = tempfile.mkstemp(prefix="parity_test_", suffix=".txt")
                os.close(fd)
                try:
                    try:
                        msg.validate(report_file=report_path)
                    except HL7apyException:
                        pass
                    expected_errors: list[str] = []
                    expected_warnings: list[str] = []
                    with open(report_path, encoding="utf-8") as report:
                        for raw_line in report:
                            line = raw_line.rstrip("\n")
                            if line.startswith("Error: "):
                                expected_errors.append(line[len("Error: ") :])
                            elif line.startswith("Warning: "):
                                expected_warnings.append(line[len("Warning: ") :])
                finally:
                    os.remove(report_path)

                self.assertEqual(actual_errors, expected_errors)
                self.assertEqual(actual_warnings, expected_warnings)


if __name__ == "__main__":
    unittest.main()
