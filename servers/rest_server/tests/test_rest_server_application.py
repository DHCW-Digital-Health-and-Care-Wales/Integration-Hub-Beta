import unittest
from typing import cast
from unittest.mock import MagicMock, patch

from fastapi.testclient import TestClient

from rest_server.app_config import AppConfig
from rest_server.content_adapters.soap_adapter import SoapContentAdapter
from rest_server.content_adapters.xml_raw_adapter import XmlRawContentAdapter
from rest_server.infra import SharedResources
from rest_server.rest_server_application import (
    RestServerApplication,
    build_content_adapter,
    build_validator,
)
from rest_server.validators.hl7_xsd_validator import Hl7XsdValidator
from rest_server.validators.hl7apy_validator import Hl7ApyValidator
from rest_server.validators.no_op_validator import NoOpValidator
from rest_server.validators.xsd_validator import XsdValidator


def _config(**overrides: object) -> AppConfig:
    defaults: dict[str, object] = dict(
        connection_string="Endpoint=sb://localhost",
        egress_queue_name="egress-queue",
        egress_topic_name=None,
        egress_session_id="rest-session",
        service_bus_namespace=None,
        message_store_queue_name="message-store",
        workflow_id="workflow-rest",
        microservice_id="rest-server",
        health_board="test-board",
        peer_service="hl7-sender",
        health_check_hostname=None,
        health_check_port=None,
        host="127.0.0.1",
        port=8080,
        endpoint_path="/ingest",
        content_adapter="xml-raw",
        validator_type="none",
        validation_schema=None,
        allowed_hl7_structures=["ADT_A05"],
        allowed_source_identifiers=[],
        source_identifier_locator=None,
        message_control_id_locator=None,
        output_format="raw",
        pipeline="generic",
        environment="DEV",
        hl7_version=None,
        sending_app=None,
        hl7_validation_flow=None,
        hl7_validation_standard=None,
        wrrs_queue_name=None,
        wrrs_topic_name=None,
        wrrs_egress_session_id=None,
        wrrs_workflow_id=None,
    )
    defaults.update(overrides)
    return AppConfig(**defaults)  # type: ignore[arg-type]


class TestBuildContentAdapter(unittest.TestCase):
    def test_soap_adapter(self) -> None:
        adapter = build_content_adapter(_config(content_adapter="soap"))
        self.assertIsInstance(adapter, SoapContentAdapter)

    def test_xml_raw_adapter(self) -> None:
        adapter = build_content_adapter(
            _config(
                content_adapter="xml-raw",
                source_identifier_locator=["Header", "SourceSystem"],
            )
        )
        self.assertIsInstance(adapter, XmlRawContentAdapter)
        self.assertEqual(cast(XmlRawContentAdapter, adapter).source_identifier_path, ["Header", "SourceSystem"])

    def test_unsupported_adapter_raises(self) -> None:
        config = _config(content_adapter="xml-raw")
        object.__setattr__(config, "content_adapter", "carrier-pigeon")
        with self.assertRaises(RuntimeError):
            build_content_adapter(config)


class TestBuildValidator(unittest.TestCase):
    def test_hl7_xsd_validator(self) -> None:
        validator = build_validator(_config(validator_type="hl7-xsd", validation_schema="phw"))
        self.assertIsInstance(validator, Hl7XsdValidator)
        self.assertEqual(cast(Hl7XsdValidator, validator).schema_group, "phw")

    def test_hl7apy_validator(self) -> None:
        validator = build_validator(_config(validator_type="hl7apy", allowed_hl7_structures=["ADT_A05"]))
        self.assertIsInstance(validator, Hl7ApyValidator)
        self.assertEqual(cast(Hl7ApyValidator, validator).allowed_structures, {"ADT_A05"})

    def test_xsd_validator(self) -> None:
        validator = build_validator(_config(validator_type="xsd", validation_schema="/schemas/partner.xsd"))
        self.assertIsInstance(validator, XsdValidator)
        self.assertEqual(cast(XsdValidator, validator).schema_path, "/schemas/partner.xsd")

    def test_none_validator(self) -> None:
        validator = build_validator(_config(validator_type="none"))
        self.assertIsInstance(validator, NoOpValidator)

    def test_unsupported_validator_raises(self) -> None:
        config = _config(validator_type="none")
        object.__setattr__(config, "validator_type", "vibes")
        with self.assertRaises(RuntimeError):
            build_validator(config)


class TestRestServerApplicationGeneric(unittest.TestCase):
    @patch("rest_server.rest_server_application.build_extra_sender_client")
    @patch("rest_server.rest_server_application.build_shared_resources")
    def test_build_generic_app_wires_wrrs_sender_when_configured(
        self,
        mock_build_shared: MagicMock,
        mock_build_extra: MagicMock,
    ) -> None:
        mock_shared = MagicMock()
        mock_build_shared.return_value = mock_shared
        mock_extra = MagicMock()
        mock_build_extra.return_value = mock_extra

        app_config = _config(
            wrrs_topic_name="local-inthub-wrrs-outbound",
            wrrs_egress_session_id="risp-to-wrrs",
            wrrs_workflow_id="risp-to-wrrs",
        )

        app_instance = RestServerApplication()
        app_instance._build_generic_app(app_config)

        mock_build_extra.assert_called_once_with(
            mock_shared.factory,
            queue_name=None,
            topic_name="local-inthub-wrrs-outbound",
            session_id="risp-to-wrrs",
        )
        self.assertEqual(app_instance.extra_sender_client, mock_extra)


class TestRestServerApplicationWarmup(unittest.TestCase):
    def test_shared_resources_warmup_warms_sender_and_message_store(self) -> None:
        mock_sender = MagicMock()
        mock_store = MagicMock()
        resources = SharedResources(
            factory=MagicMock(),
            sender_client=mock_sender,
            message_store_client=mock_store,
            event_logger=MagicMock(),
            metric_sender=MagicMock(),
            health_check_server=None,
        )

        resources.warmup()

        mock_sender.warmup.assert_called_once_with()
        mock_store.warmup.assert_called_once_with()

    @patch("rest_server.rest_server_application.warmup_flow_schemas", return_value=["ADT_A05"])
    @patch("rest_server.rest_server_application.build_extra_sender_client")
    @patch("rest_server.rest_server_application.build_shared_resources")
    def test_generic_hl7_xsd_lifespan_warms_schemas_and_senders_before_start(
        self,
        mock_build_shared: MagicMock,
        mock_build_extra: MagicMock,
        mock_warmup_flow: MagicMock,
    ) -> None:
        call_order: list[str] = []

        def record_schemas(group: str, structures: object = None) -> list[str]:
            call_order.append("schemas")
            return ["ADT_A05"]

        mock_warmup_flow.side_effect = record_schemas
        mock_shared = MagicMock()
        mock_shared.warmup.side_effect = lambda: call_order.append("shared_warmup")
        mock_shared.start.side_effect = lambda: call_order.append("start")
        mock_build_shared.return_value = mock_shared
        mock_extra = MagicMock()
        mock_extra.warmup.side_effect = lambda: call_order.append("extra_warmup")
        mock_build_extra.return_value = mock_extra

        app_config = _config(
            validator_type="hl7-xsd",
            validation_schema="phw",
            allowed_hl7_structures=["ADT_A05"],
            wrrs_topic_name="local-inthub-wrrs-outbound",
            wrrs_egress_session_id="wrrs-session",
            wrrs_workflow_id="wrrs-workflow",
        )

        app = RestServerApplication()._build_generic_app(app_config)
        with TestClient(app):
            pass

        mock_warmup_flow.assert_called_once_with("phw", structures=["ADT_A05"])
        mock_shared.warmup.assert_called_once_with()
        mock_extra.warmup.assert_called_once_with()
        mock_shared.start.assert_called_once_with()
        self.assertEqual(call_order[0], "schemas")
        self.assertEqual(set(call_order[1:3]), {"shared_warmup", "extra_warmup"})
        self.assertEqual(call_order[3], "start")

    @patch("rest_server.rest_server_application.warmup_xsd_schema")
    @patch("rest_server.rest_server_application.build_shared_resources")
    def test_generic_xsd_lifespan_warms_single_xsd_schema(
        self,
        mock_build_shared: MagicMock,
        mock_warmup_xsd: MagicMock,
    ) -> None:
        mock_shared = MagicMock()
        mock_build_shared.return_value = mock_shared

        app_config = _config(validator_type="xsd", validation_schema="/schemas/partner.xsd")

        app = RestServerApplication()._build_generic_app(app_config)
        with TestClient(app):
            pass

        mock_warmup_xsd.assert_called_once_with("/schemas/partner.xsd")
        mock_shared.warmup.assert_called_once_with()
        mock_shared.start.assert_called_once_with()

    @patch("rest_server.rest_server_application.warmup_flow_schemas", return_value=["ADT_A05", "ADT_A39"])
    @patch("rest_server.rest_server_application.build_shared_resources")
    def test_hl7_pipeline_lifespan_warms_flow_schemas_and_senders(
        self,
        mock_build_shared: MagicMock,
        mock_warmup_flow: MagicMock,
    ) -> None:
        mock_shared = MagicMock()
        mock_build_shared.return_value = mock_shared

        app_config = _config(
            pipeline="hl7",
            content_adapter=None,
            validator_type=None,
            output_format=None,
            hl7_validation_flow="wds",
        )

        app = RestServerApplication()._build_hl7_app(app_config)
        with TestClient(app):
            pass

        mock_warmup_flow.assert_called_once_with("wds")
        mock_shared.warmup.assert_called_once_with()
        mock_shared.start.assert_called_once_with()

    @patch("rest_server.rest_server_application.warmup_flow_schemas")
    @patch("rest_server.rest_server_application.build_shared_resources")
    def test_hl7_pipeline_risp_skips_hl7_validation_warmup_and_warms_wrrs_sender(
        self,
        mock_build_shared: MagicMock,
        mock_warmup_flow: MagicMock,
    ) -> None:
        mock_shared = MagicMock()
        mock_build_shared.return_value = mock_shared
        mock_extra = MagicMock()

        app_config = _config(
            pipeline="hl7",
            content_adapter=None,
            validator_type=None,
            output_format=None,
            hl7_validation_flow="risp",
            wrrs_queue_name="wrrs-queue",
            wrrs_egress_session_id="risp-wrrs",
            wrrs_workflow_id="risp-to-wrrs",
        )

        with patch("rest_server.hl7.runtime.build_extra_sender_client", return_value=mock_extra):
            app = RestServerApplication()._build_hl7_app(app_config)
            with TestClient(app):
                pass

        mock_warmup_flow.assert_not_called()
        mock_shared.warmup.assert_called_once_with()
        mock_extra.warmup.assert_called_once_with()
        mock_shared.start.assert_called_once_with()

    @patch("rest_server.rest_server_application.warmup_flow_schemas", side_effect=RuntimeError("boom"))
    @patch("rest_server.rest_server_application.build_shared_resources")
    def test_schema_warmup_failure_does_not_abort_startup(
        self,
        mock_build_shared: MagicMock,
        mock_warmup_flow: MagicMock,
    ) -> None:
        mock_shared = MagicMock()
        mock_build_shared.return_value = mock_shared

        app_config = _config(
            pipeline="hl7",
            content_adapter=None,
            validator_type=None,
            output_format=None,
            hl7_validation_flow="wds",
        )

        app = RestServerApplication()._build_hl7_app(app_config)
        with TestClient(app):
            pass

        mock_shared.warmup.assert_called_once_with()
        mock_shared.start.assert_called_once_with()


if __name__ == "__main__":
    unittest.main()
