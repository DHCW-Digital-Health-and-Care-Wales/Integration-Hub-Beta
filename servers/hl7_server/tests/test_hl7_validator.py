import unittest

from hl7apy.parser import parse_message

from hl7_server.exceptions.validation_exception import ValidationException
from hl7_server.hl7_validator import HL7Validator

VALID_A31_MESSAGE = (
    "MSH|^~\\&|192|192|200|200|20250624161510||ADT^A31|369913945290925|P|2.4|||NE|NE\r"
    "EVN|Sub|20250624161510\r"
    "PID|1|1000000001^^^^NH|1000000001^^^^NH~B1000001^^^^PAS||TEST^TEST^^^Mrs.||20000101000000|F|||"
    "1 TEST TEST TEST TEST^TEST^TEST^TEST^CF11 9AD||01000 000001^PRN|01000 000001^WPN||||||||||||||||||1\r"
    "PD1||||G7000001\r"
    "PV1||U\r"
)

VALID_PHW_A28_MESSAGE = (
    "MSH|^~\\&|252|252|100|100|2025-05-05 23:23:28||ADT^A28^ADT_A05|202505052323326666666666|P|2.5|||||GBR||EN\r"
    "EVN||20250502102000|20250505232328|||20250505232328\r"
    "PID|||8888888^^^252^PI~6666666666^^^NHS^NH||MYSURNAME^MYFNAME^MYMNAME^^MR||19920809|M|^^||"
    "ADDRESS1^ADDRESS2^ADDRESS3^ADDRESS4^XX99 9XX^^H~^^^^^^||^^^~|||||||||||||||||||01\r"
    "PD1|||^^W99999^|G7777777\r"
    "PV1||\r"
)

VALID_WDS_A28_MESSAGE = (
    "MSH|^~\\&|328||100||20260729095037||ADT^A28^ADT_A05|6778031837018553261|P|2.5|||AL|NE||UTF-8\r"
    "EVN|A28|20260729095037\r"
    "PID|1||B0000010612^^^328^PI|||Testpatient^Test^^^||20010909|M|||Welsh Parliament^Cardiff Bay^CARDIFF^^CF99 1SN\r"
    "PD1|||^UNK|UNK\r"
    "PV1||N"
)

VALID_WDS_A40_MESSAGE = (
    "MSH|^~\\&|328||100||20260729095037||ADT^A40^ADT_A39|6778031837018553262|P|2.5|||AL|NE||UTF-8\r"
    "EVN|A40|20260729095037\r"
    "PID|1||B0000010612^^^328^PI|||Testpatient^Test^^^||20010909|M|||Welsh Parliament^Cardiff Bay^CARDIFF^^CF99 1SN\r"
    "MRG|B0000010613^^^328^PI\r"
)

DISALLOWED_WDS_A05_MESSAGE = (
    "MSH|^~\\&|328||100||20260729095037||ADT^A05^ADT_A05|6778031837018553263|P|2.5|||AL|NE||UTF-8\r"
    "EVN|A05|20260729095037\r"
    "PID|1||B0000010612^^^328^PI|||Testpatient^Test^^^||20010909|M|||Welsh Parliament^Cardiff Bay^CARDIFF^^CF99 1SN\r"
)

VALID_PARIS_A28_MESSAGE = (
    "MSH|^~\\&|169|169|100|100|20250505232328||ADT^A28^ADT_A05|202505052323326666666666|P|2.5|||||GBR||EN\r"
    "EVN||20250502102000|20250505232328|||20250505232328\r"
    "PID|||8888888^^^169^PI~6666666666^^^NHS^NH||MYSURNAME^MYFNAME^MYMNAME^^MR||19920809|M|^^||"
    "ADDRESS1^ADDRESS2^ADDRESS3^ADDRESS4^XX99 9XX^^H~^^^^^^||^^^~|||||||||||||||||||01\r"
    "PD1|||^^W99999^|G7777777\r"
    "PV1||\r"
)

VALID_PARIS_A40_MESSAGE = (
    "MSH|^~\\&|169|169|100|100|20250505232328||ADT^A40^ADT_A39|202505052323326666666667|P|2.5|||||GBR||EN\r"
    "EVN||20250502102000|20250505232328|||20250505232328\r"
    "PID|||8888888^^^169^PI~6666666666^^^NHS^NH||MYSURNAME^MYFNAME^MYMNAME^^MR||19920809|M|^^||"
    "ADDRESS1^ADDRESS2^ADDRESS3^ADDRESS4^XX99 9XX^^H~^^^^^^||^^^~|||||||||||||||||||01\r"
    "MRG|8888889^^^169^PI\r"
    "PV1||\r"
)

DISALLOWED_PARIS_A05_MESSAGE = (
    "MSH|^~\\&|169|169|100|100|20250505232328||ADT^A05^ADT_A05|202505052323326666666668|P|2.5|||||GBR||EN\r"
    "EVN||20250502102000|20250505232328|||20250505232328\r"
    "PID|||8888888^^^169^PI~6666666666^^^NHS^NH||MYSURNAME^MYFNAME^MYMNAME^^MR||19920809|M|^^||"
    "ADDRESS1^ADDRESS2^ADDRESS3^ADDRESS4^XX99 9XX^^H~^^^^^^||^^^~|||||||||||||||||||01\r"
    "PD1|||^^W99999^|G7777777\r"
    "PV1||\r"
)


class TestHL7Validator(unittest.TestCase):
    def test_no_flow_name_skips_flow_specific_validation(self) -> None:
        msg = parse_message(VALID_A31_MESSAGE)

        validator = HL7Validator(hl7_version="2.4", sending_app="TestApp, 192, 255")

        validator.validate(msg)

    def test_without_validation(self) -> None:
        msg = parse_message(VALID_A31_MESSAGE)
        validator = HL7Validator()

        validator.validate(msg)

    def test_non_phw_flow_skips_phw_validation(self) -> None:
        msg = parse_message(VALID_A31_MESSAGE)

        validator = HL7Validator(hl7_version="2.4", sending_app="TestApp, 192, 255", flow_name="chemo")

        validator.validate(msg)

    def test_wds_flow_accepts_supported_a28_message_without_pid2_update_source(self) -> None:
        msg = parse_message(VALID_WDS_A28_MESSAGE)

        validator = HL7Validator(hl7_version="2.5", sending_app="328", flow_name="wds")

        validator.validate(msg)

    def test_wds_flow_accepts_a40_message(self) -> None:
        msg = parse_message(VALID_WDS_A40_MESSAGE)

        validator = HL7Validator(hl7_version="2.5", sending_app="328", flow_name="wds")

        validator.validate(msg)

    def test_wds_flow_rejects_unsupported_a05_message(self) -> None:
        msg = parse_message(DISALLOWED_WDS_A05_MESSAGE)

        validator = HL7Validator(hl7_version="2.5", sending_app="328", flow_name="wds")

        with self.assertRaises(ValidationException):
            validator.validate(msg)

    def test_paris_flow_accepts_a28_message(self) -> None:
        msg = parse_message(VALID_PARIS_A28_MESSAGE)

        validator = HL7Validator(hl7_version="2.5", sending_app="169", flow_name="paris")

        validator.validate(msg)

    def test_paris_flow_accepts_a40_message(self) -> None:
        msg = parse_message(VALID_PARIS_A40_MESSAGE)

        validator = HL7Validator(hl7_version="2.5", sending_app="169", flow_name="paris")

        validator.validate(msg)

    def test_paris_flow_rejects_unsupported_a05_message(self) -> None:
        msg = parse_message(DISALLOWED_PARIS_A05_MESSAGE)

        validator = HL7Validator(hl7_version="2.5", sending_app="169", flow_name="paris")

        with self.assertRaises(ValidationException):
            validator.validate(msg)

    def test_invalid_hl7version_raises_exception(self) -> None:
        msg = parse_message(VALID_A31_MESSAGE)
        validator = HL7Validator("2.3", "192")

        with self.assertRaises(ValidationException):
            validator.validate(msg)

    def test_invalid_sending_app_raises_exception(self) -> None:
        msg = parse_message(VALID_A31_MESSAGE)
        validator = HL7Validator("2.4", "101")

        with self.assertRaises(ValidationException):
            validator.validate(msg)

    def test_multiple_sending_apps_valid(self) -> None:
        msg = parse_message(VALID_A31_MESSAGE)
        validator = HL7Validator("2.4", "TestApp, 252, 192")

        validator.validate(msg)

    def test_multiple_sending_apps_none_match_raises_exception(self) -> None:
        msg = parse_message(VALID_A31_MESSAGE)
        validator = HL7Validator("2.4", "TestApp, 199, 255")

        with self.assertRaises(ValidationException):
            validator.validate(msg)

    def test_composite_msh3_matches_first_component_sending_app(self) -> None:
        composite_msg = VALID_A31_MESSAGE.replace("|192|192|", "|192^CHEMO|192|")
        msg = parse_message(composite_msg)

        HL7Validator("2.4", "192").validate(msg)

        with self.assertRaises(ValidationException):
            HL7Validator("2.4", "999").validate(msg)
