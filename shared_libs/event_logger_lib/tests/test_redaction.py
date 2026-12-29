import unittest

from event_logger_lib.redaction import REDACTION_MASK, redact_hl7_message, redact_warning_details


class TestRedactHl7Message(unittest.TestCase):
    def _adt_message(self) -> str:
        return (
            "MSH|^~\\&|SENDING_APP|SENDING_FAC|RECV_APP|RECV_FAC|20250101120000||ADT^A28|MSG00001|P|2.5\r"
            "PID|1||123456^^^NHS^MR||SMITH^JOHN^A||19870101|M|||1 HIGH ST^^CARDIFF^^CF10 1AA\r"
            "NK1|1|SMITH^JANE|SPO\r"
            "PV1|1|I|WARD^BED^ROOM"
        )

    def test_msh_routing_fields_retained(self):
        redacted = redact_hl7_message(self._adt_message())

        # Encoding chars and routing/metadata fields are preserved.
        self.assertIn("MSH|^~\\&|SENDING_APP|SENDING_FAC|RECV_APP|RECV_FAC", redacted)
        self.assertIn("20250101120000", redacted)
        self.assertIn("ADT^A28", redacted)
        self.assertIn("MSG00001", redacted)
        self.assertIn("|P|2.5", redacted)

    def test_pii_segments_masked(self):
        redacted = redact_hl7_message(self._adt_message())

        for pii in ("SMITH", "JOHN", "19870101", "123456", "CARDIFF", "CF10 1AA", "JANE", "WARD"):
            self.assertNotIn(pii, redacted)

    def test_segment_structure_preserved(self):
        redacted = redact_hl7_message(self._adt_message())
        segments = redacted.split("\r")

        # Segment identifiers remain visible for debugging.
        self.assertEqual([seg[:3] for seg in segments], ["MSH", "PID", "NK1", "PV1"])
        # PID field values are masked but positions preserved.
        self.assertTrue(segments[1].startswith(f"PID|{REDACTION_MASK}|"))

    def test_empty_fields_left_empty(self):
        redacted = redact_hl7_message("MSH|^~\\&|APP|FAC|RCV|RFAC|20250101||ADT^A28|ID1|P|2.5\rPID|1||||SMITH")
        pid = redacted.split("\r")[1]

        # The empty PID.3/PID.4/PID.5 fields stay empty; the populated name is masked.
        self.assertEqual(pid, f"PID|{REDACTION_MASK}||||{REDACTION_MASK}")

    def test_newline_separated_segments_supported(self):
        redacted = redact_hl7_message(
            "MSH|^~\\&|APP|FAC|RCV|RFAC|20250101||ADT^A28|ID1|P|2.5\nPID|1||123456||SMITH^JOHN"
        )

        self.assertIn("ADT^A28", redacted)
        self.assertNotIn("SMITH", redacted)
        self.assertNotIn("123456", redacted)

    def test_non_hl7_content_fully_masked(self):
        self.assertEqual(redact_hl7_message("This is plain text, not HL7"), REDACTION_MASK)
        self.assertEqual(redact_hl7_message("Binary\x00\x01data"), REDACTION_MASK)

    def test_empty_and_whitespace_returned_unchanged(self):
        self.assertEqual(redact_hl7_message(""), "")
        self.assertEqual(redact_hl7_message("   "), "   ")

    def test_custom_field_separator_respected(self):
        redacted = redact_hl7_message("MSH#^~\\&#APP#FAC#RCV#RFAC#20250101##ADT^A28#ID1#P#2.5#\rPID#1#SMITH")

        self.assertIn("ADT^A28", redacted)
        self.assertNotIn("SMITH", redacted)

    def test_v27_five_char_encoding_characters_supported(self):
        redacted = redact_hl7_message(
            "MSH|^~\\&#|APP|FAC|RCV|RFAC|20250101||ADT^A28|ID1|P|2.7\rPID|1||9991234567||SMITH^JOHN"
        )

        self.assertIn("MSH|^~\\&#|APP|FAC|RCV|RFAC", redacted)
        self.assertNotIn("SMITH", redacted)
        self.assertNotIn("9991234567", redacted)

    def test_custom_z_segments_preserve_id_and_mask_fields(self):
        redacted = redact_hl7_message(
            "MSH|^~\\&|APP|FAC|RCV|RFAC|20250101||ADT^A28|ID1|P|2.5\r"
            "ZPD|1|SECRET_VALUE\r"
            "Z01|2|ANOTHER_SECRET"
        )

        segments = redacted.split("\r")
        self.assertEqual(segments[1], f"ZPD|{REDACTION_MASK}|{REDACTION_MASK}")
        self.assertEqual(segments[2], f"Z01|{REDACTION_MASK}|{REDACTION_MASK}")

    def test_multiline_field_continuation_lines_fully_masked(self):
        msg = (
            "MSH|^~\\&|APP|FAC|RCV|RFAC|20250101||ORU^R01|ID1|P|2.5\r"
            "OBX|1|TX|NOTE||First line\n"
            "Patient John Smith (NHS 9991234567) Cardiff\n"
            "John Smith|NHS 9991234567|extra"
        )

        redacted = redact_hl7_message(msg)
        segments = redacted.split("\r")

        self.assertEqual(segments[1], f"OBX|{REDACTION_MASK}|{REDACTION_MASK}|{REDACTION_MASK}||{REDACTION_MASK}")
        self.assertEqual(segments[2], REDACTION_MASK)
        self.assertEqual(segments[3], REDACTION_MASK)
        for pii in ("John", "Smith", "9991234567", "Cardiff", "extra"):
            self.assertNotIn(pii, redacted)

    def test_bare_three_char_continuation_line_without_delimiter_masked(self):
        msg = (
            "MSH|^~\\&|APP|FAC|RCV|RFAC|20250101||ORU^R01|ID1|P|2.5\r"
            "OBX|1|TX|NOTE||Address line 1\n"
            "CF1\n"
            "NHS"
        )

        redacted = redact_hl7_message(msg)
        segments = redacted.split("\r")

        self.assertEqual(segments[2], REDACTION_MASK)
        self.assertEqual(segments[3], REDACTION_MASK)
        self.assertNotIn("CF1", redacted)
        self.assertNotIn("NHS", redacted)

    def test_malformed_non_three_char_segment_ids_masked(self):
        for bad_segment in (
            "PID SMITH^JOHN 19870101",
            "PID1|1||123456||SMITH^JOHN",
            "PI|1|SMITH",
            "pid|1|SMITH",
            "123|1|SMITH",
            "P-D|1|SMITH",
            "|SMITH|JOHN",
        ):
            with self.subTest(bad_segment=bad_segment):
                msg = f"MSH|^~\\&|APP|FAC|RCV|RFAC|20250101||ADT^A28|ID1|P|2.5\r{bad_segment}"
                redacted = redact_hl7_message(msg)
                segments = redacted.split("\r")
                self.assertEqual(segments[1], REDACTION_MASK)
                self.assertNotIn("SMITH", redacted)
                self.assertNotIn("JOHN", redacted)
                self.assertNotIn("123456", redacted)

    def test_continuation_line_starting_with_msh_does_not_leak_pii(self):
        msg = (
            "MSH|^~\\&|APP|FAC|RCV|RFAC|20250101||ORU^R01|ID1|P|2.5\r"
            "OBX|1|TX|NOTE||Note\n"
            "MSHPatient John Smith\n"
            "MSH|John Smith|NHS 9991234567|Cardiff"
        )

        redacted = redact_hl7_message(msg)
        segments = redacted.split("\r")

        self.assertEqual(segments[2], REDACTION_MASK)
        self.assertEqual(segments[3], f"MSH|{REDACTION_MASK}|{REDACTION_MASK}|{REDACTION_MASK}")
        for pii in ("John", "Smith", "9991234567", "Cardiff"):
            self.assertNotIn(pii, redacted)

    def test_non_hl7_text_starting_with_msh_fully_masked(self):
        for non_hl7 in (
            "MSH",
            "MSH error: Patient John Smith NHS 9991234567",
            "MSH: Patient John Smith",
            "MSH_ERROR: John Smith",
            "MSH|1234|John Smith",
            "MSH|....|John Smith",
            "MSH|",
        ):
            with self.subTest(non_hl7=non_hl7):
                self.assertEqual(redact_hl7_message(non_hl7), REDACTION_MASK)

        # A valid minimal MSH header with proper encoding chars is still recognised.
        self.assertEqual(redact_hl7_message("MSH|^~\\&"), "MSH|^~\\&")

    def test_batch_with_second_valid_msh_retains_second_header_routing(self):
        msg = (
            "MSH|^~\\&|APP1|FAC1|RCV1|RFAC1|20250101||ADT^A28|ID1|P|2.5\r"
            "PID|1||123456||SMITH^JOHN\r"
            "MSH|^~\\&|APP2|FAC2|RCV2|RFAC2|20250102||ADT^A31|ID2|P|2.5\r"
            "PID|1||654321||JONES^JANE"
        )

        redacted = redact_hl7_message(msg)
        segments = redacted.split("\r")

        self.assertIn("ADT^A28", segments[0])
        self.assertIn("ADT^A31", segments[2])
        self.assertNotIn("SMITH", redacted)
        self.assertNotIn("JONES", redacted)
        self.assertNotIn("123456", redacted)
        self.assertNotIn("654321", redacted)


class TestRedactWarningDetails(unittest.TestCase):
    def test_table_value_warning_is_fully_masked(self):
        redacted = redact_warning_details("Value HOME not in table HL70190 in element PID_11.XAD_7")

        self.assertEqual(redacted, REDACTION_MASK)
        self.assertNotIn("HOME", redacted)

    def test_other_warning_formats_are_also_fully_masked(self):
        # Warning text isn't a stable contract - any non-empty warning is masked, not just known formats.
        self.assertEqual(redact_warning_details("Exceeded max length (20) of PID_5.XPN_1"), REDACTION_MASK)
        self.assertEqual(redact_warning_details("Some other warning containing SMITH"), REDACTION_MASK)

    def test_empty_and_whitespace_returned_unchanged(self):
        self.assertEqual(redact_warning_details(""), "")
        self.assertEqual(redact_warning_details("   "), "   ")


if __name__ == "__main__":
    unittest.main()
