import unittest
from unittest.mock import MagicMock, Mock, patch

from azure.servicebus import NEXT_AVAILABLE_SESSION, ServiceBusMessage

from soap_sender.application import _normalise_session_id, _process_message, main

SAMPLE_HL7 = (
    "MSH|^~\\&|PHW|PHW|WIS|WIS|20250101120000||ADT^A28|MSGID1234|P|2.5\r"
    "PID|1||1234567890^^^NHS^NH||DOE^JOHN"
)


class TestMainIngressSetup(unittest.TestCase):
    def _make_app_config(self, **overrides: object) -> MagicMock:
        defaults: dict[str, object] = {
            "connection_string": "conn-string",
            "service_bus_namespace": None,
            "workflow_id": "test-workflow",
            "microservice_id": "soap-sender",
            "health_board": "SHARED",
            "peer_service": "WIS",
            "max_messages_per_minute": None,
            "message_store_queue_name": None,
            "message_store_session_id": None,
            "health_check_hostname": "localhost",
            "health_check_port": 8080,
            "ingress_queue_name": None,
            "ingress_topic_name": None,
            "ingress_subscription_name": None,
            "ingress_session_id": None,
            "ingress_accept_any_session": False,
            "soap_endpoint_url": "http://localhost:8080/soap",
            "soap_timeout_seconds": 30,
            "soap_envelope_format": "default",
            "soap_api_key": None,
            "soap_client_cert_path": None,
            "ws_security_enabled": False,
        }
        defaults.update(overrides)
        return MagicMock(**defaults)

    @patch("soap_sender.application.SOAPSenderClient")
    @patch("soap_sender.application.TCPHealthCheckServer")
    @patch("soap_sender.application.MessageThrottler")
    @patch("soap_sender.application.MetricSender")
    @patch("soap_sender.application.EventLogger")
    @patch("soap_sender.application.ServiceBusClientFactory")
    @patch("soap_sender.application.ConnectionConfig")
    @patch("soap_sender.application.AppConfig")
    @patch("soap_sender.application.ProcessorManager")
    @patch("soap_sender.application.configure_otel")
    def test_main_topic_ingress_with_accept_any_session_uses_next_available_session(
        self,
        _mock_configure_otel: Mock,
        mock_processor_manager_cls: Mock,
        mock_app_config_cls: Mock,
        _mock_connection_config_cls: Mock,
        mock_factory_cls: Mock,
        _mock_event_logger_cls: Mock,
        _mock_metric_sender_cls: Mock,
        mock_throttler_cls: Mock,
        _mock_health_check_cls: Mock,
        _mock_soap_sender_client_cls: Mock,
    ) -> None:
        mock_processor_manager_cls.return_value.is_running = False
        mock_throttler_cls.return_value.interval_seconds = None

        app_config = self._make_app_config(
            ingress_topic_name="soap-sender-ingress",
            ingress_subscription_name="wis-sub",
            ingress_accept_any_session=True,
            ingress_session_id=None,
        )
        mock_app_config_cls.read_env_config.return_value = app_config
        mock_factory = mock_factory_cls.return_value

        main()

        mock_factory.create_subscription_receiver_client.assert_called_once_with(
            "soap-sender-ingress",
            "wis-sub",
            NEXT_AVAILABLE_SESSION,
        )
        mock_factory.create_message_receiver_client.assert_not_called()
        mock_processor_manager_cls.return_value.wrap_handler.assert_called_once()
        self.assertEqual(
            mock_processor_manager_cls.return_value.wrap_handler.call_args.args[2],
            "soap-sender-ingress/wis-sub",
        )

    @patch("soap_sender.application.SOAPSenderClient")
    @patch("soap_sender.application.TCPHealthCheckServer")
    @patch("soap_sender.application.MessageThrottler")
    @patch("soap_sender.application.MetricSender")
    @patch("soap_sender.application.EventLogger")
    @patch("soap_sender.application.ServiceBusClientFactory")
    @patch("soap_sender.application.ConnectionConfig")
    @patch("soap_sender.application.AppConfig")
    @patch("soap_sender.application.ProcessorManager")
    @patch("soap_sender.application.configure_otel")
    def test_main_topic_ingress_without_session(
        self,
        _mock_configure_otel: Mock,
        mock_processor_manager_cls: Mock,
        mock_app_config_cls: Mock,
        _mock_connection_config_cls: Mock,
        mock_factory_cls: Mock,
        _mock_event_logger_cls: Mock,
        _mock_metric_sender_cls: Mock,
        mock_throttler_cls: Mock,
        _mock_health_check_cls: Mock,
        _mock_soap_sender_client_cls: Mock,
    ) -> None:
        mock_processor_manager_cls.return_value.is_running = False
        mock_throttler_cls.return_value.interval_seconds = None

        app_config = self._make_app_config(
            ingress_topic_name="soap-sender-ingress",
            ingress_subscription_name="wis-sub",
            ingress_accept_any_session=False,
            ingress_session_id=None,
        )
        mock_app_config_cls.read_env_config.return_value = app_config
        mock_factory = mock_factory_cls.return_value

        main()

        mock_factory.create_subscription_receiver_client.assert_called_once_with(
            "soap-sender-ingress",
            "wis-sub",
            None,
        )
        mock_factory.create_message_receiver_client.assert_not_called()

    @patch("soap_sender.application.SOAPSenderClient")
    @patch("soap_sender.application.TCPHealthCheckServer")
    @patch("soap_sender.application.MessageThrottler")
    @patch("soap_sender.application.MetricSender")
    @patch("soap_sender.application.EventLogger")
    @patch("soap_sender.application.ServiceBusClientFactory")
    @patch("soap_sender.application.ConnectionConfig")
    @patch("soap_sender.application.AppConfig")
    @patch("soap_sender.application.ProcessorManager")
    @patch("soap_sender.application.configure_otel")
    def test_main_queue_ingress_with_fixed_session_id(
        self,
        _mock_configure_otel: Mock,
        mock_processor_manager_cls: Mock,
        mock_app_config_cls: Mock,
        _mock_connection_config_cls: Mock,
        mock_factory_cls: Mock,
        _mock_event_logger_cls: Mock,
        _mock_metric_sender_cls: Mock,
        mock_throttler_cls: Mock,
        _mock_health_check_cls: Mock,
        _mock_soap_sender_client_cls: Mock,
    ) -> None:
        mock_processor_manager_cls.return_value.is_running = False
        mock_throttler_cls.return_value.interval_seconds = None

        app_config = self._make_app_config(
            ingress_queue_name="wis-soap-ingress",
            ingress_session_id="wis-session",
            ingress_accept_any_session=False,
        )
        mock_app_config_cls.read_env_config.return_value = app_config
        mock_factory = mock_factory_cls.return_value

        main()

        mock_factory.create_message_receiver_client.assert_called_once_with(
            "wis-soap-ingress",
            "wis-session",
        )
        mock_factory.create_subscription_receiver_client.assert_not_called()


class TestMessageStoreSessionResolution(unittest.TestCase):
    @patch("soap_sender.application.convert_er7_to_xml", return_value="<xml/>")
    @patch("soap_sender.application.get_ack_result", return_value=True)
    def test_message_store_prefers_actual_message_session_id_over_fallback(
        self,
        _mock_get_ack_result: Mock,
        _mock_convert_xml: Mock,
    ) -> None:
        msg = ServiceBusMessage(SAMPLE_HL7)
        msg.session_id = "flow-session-1"
        mock_soap_client = MagicMock()
        mock_soap_client.send_message.return_value = (200, "<ok/>")
        mock_event_logger = MagicMock()
        mock_metric_sender = MagicMock()
        mock_throttler = MagicMock()
        mock_message_store = MagicMock()

        result = _process_message(
            msg,
            mock_soap_client,
            mock_event_logger,
            mock_metric_sender,
            mock_throttler,
            mock_message_store,
            "fallback-session",
        )

        self.assertTrue(result)
        mock_message_store.send_to_store.assert_called_once()
        self.assertEqual(
            mock_message_store.send_to_store.call_args.kwargs["session_id"],
            "flow-session-1",
        )

    @patch("soap_sender.application.convert_er7_to_xml", return_value="<xml/>")
    @patch("soap_sender.application.get_ack_result", return_value=True)
    def test_message_store_falls_back_when_message_has_no_session_id(
        self,
        _mock_get_ack_result: Mock,
        _mock_convert_xml: Mock,
    ) -> None:
        msg = ServiceBusMessage(SAMPLE_HL7)
        mock_soap_client = MagicMock()
        mock_soap_client.send_message.return_value = (200, "<ok/>")
        mock_event_logger = MagicMock()
        mock_metric_sender = MagicMock()
        mock_throttler = MagicMock()
        mock_message_store = MagicMock()

        result = _process_message(
            msg,
            mock_soap_client,
            mock_event_logger,
            mock_metric_sender,
            mock_throttler,
            mock_message_store,
            "replay-fallback-session",
        )

        self.assertTrue(result)
        mock_message_store.send_to_store.assert_called_once()
        self.assertEqual(
            mock_message_store.send_to_store.call_args.kwargs["session_id"],
            "replay-fallback-session",
        )

    def test_normalise_session_id_rejects_empty_values(self) -> None:
        with self.assertRaises(ValueError):
            _normalise_session_id(None)
        with self.assertRaises(ValueError):
            _normalise_session_id("   ")
        self.assertEqual(_normalise_session_id("valid-session"), "valid-session")


if __name__ == "__main__":
    unittest.main()
