import unittest
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from hl7apy.core import Message

from rest_server.hl7.custom_message_properties import (
    FLOW_PROPERTY_BUILDERS,
    build_mpi_properties,
)


def _rep_with_hd1(code: str) -> SimpleNamespace:
    return SimpleNamespace(
        cx_4=SimpleNamespace(
            hd_1=SimpleNamespace(
                value=SimpleNamespace(value=code),
            )
        )
    )


class TestCustomMessageProperties(unittest.TestCase):
    def test_mpi_flow_is_registered_in_property_builders(self) -> None:
        self.assertIn("mpi", FLOW_PROPERTY_BUILDERS)
        self.assertIs(FLOW_PROPERTY_BUILDERS["mpi"], build_mpi_properties)

    def test_build_mpi_properties_returns_expected_fields(self) -> None:
        mock_msg = MagicMock(spec=Message)
        mock_msg.pid = SimpleNamespace(
            pid_2=[_rep_with_hd1("108")],
            pid_3=[_rep_with_hd1("NHS")],
        )

        with patch("rest_server.hl7.custom_message_properties.get_hl7_field_value") as mock_get_field:
            mock_get_field.side_effect = lambda msg, path: {
                "msh.msh_9.msh_9_2": "A28",
                "pid.pid_29.ts_1": "2023-01-15",
                "pid.pid_30": "Y",
            }.get(path, "")

            props = build_mpi_properties(mock_msg)

        self.assertEqual(
            props,
            {
                "MessageType": "A28",
                "UpdateSources": "|108|",
                "AssigningAuthorities": "|NHS|",
                "DateDeath": "2023-01-15",
                "ReasonDeath": "Y",
            },
        )

    def test_build_mpi_properties_normalises_date_death(self) -> None:
        mock_msg = MagicMock(spec=Message)
        mock_msg.pid = SimpleNamespace(pid_2=[], pid_3=[])

        cases = [
            ("", ""),
            ("   ", ""),
            ('""', ""),
            ('  ""  ', ""),
            ("RESURREC", ""),
            ("resurrec", ""),
            ("  Resurrec  ", ""),
            ("  2023-01-15  ", "2023-01-15"),
            ("20241231000000", "20241231000000"),
        ]

        for raw_value, expected in cases:
            with self.subTest(raw_value=raw_value):
                with patch("rest_server.hl7.custom_message_properties.get_hl7_field_value") as mock_get_field:
                    mock_get_field.side_effect = lambda msg, path, val=raw_value: {
                        "msh.msh_9.msh_9_2": "A31",
                        "pid.pid_29.ts_1": val,
                        "pid.pid_30": "",
                    }.get(path, "")

                    props = build_mpi_properties(mock_msg)

                self.assertEqual(props["DateDeath"], expected)

    def test_build_mpi_properties_normalises_reason_death(self) -> None:
        mock_msg = MagicMock(spec=Message)
        mock_msg.pid = SimpleNamespace(pid_2=[], pid_3=[])

        cases = [
            ("", ""),
            ("   ", ""),
            ('""', ""),
            ('  ""  ', ""),
            (" Y ", "Y"),
            ("N", "N"),
        ]

        for raw_value, expected in cases:
            with self.subTest(raw_value=raw_value):
                with patch("rest_server.hl7.custom_message_properties.get_hl7_field_value") as mock_get_field:
                    mock_get_field.side_effect = lambda msg, path, val=raw_value: {
                        "msh.msh_9.msh_9_2": "A31",
                        "pid.pid_29.ts_1": "",
                        "pid.pid_30": val,
                    }.get(path, "")

                    props = build_mpi_properties(mock_msg)

                self.assertEqual(props["ReasonDeath"], expected)


if __name__ == "__main__":
    unittest.main()
