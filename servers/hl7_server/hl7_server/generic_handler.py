import logging

from event_logger_lib.event_logger import EventLogger
from field_utils_lib import get_hl7_field_value
from hl7_validation import (
    XmlValidationError,
    convert_er7_to_xml,
    validate_and_convert_parsed_message_with_flow_schema,
    validate_parsed_message_with_standard,
)
from hl7apy.core import Message
from hl7apy.exceptions import HL7apyException
from hl7apy.mllp import AbstractHandler
from hl7apy.parser import parse_message
from message_bus_lib.message_sender_client import MessageSenderClient
from message_bus_lib.message_store_client import MessageStoreClient
from message_bus_lib.metadata_utils import (
    CORRELATION_ID_KEY,
    MESSAGE_RECEIVED_AT_KEY,
    SOURCE_SYSTEM_KEY,
    get_metadata_log_values,
)
from metric_sender_lib.metric_sender import MetricSender

from hl7_server.custom_message_properties import (
    FLOW_PROPERTY_BUILDERS,
    build_common_properties,
    build_routing_properties,
)

from .hl7_ack_builder import HL7AckBuilder
from .hl7_validator import HL7Validator, ValidationException

logger = logging.getLogger(__name__)


class GenericHandler(AbstractHandler):
    def __init__(
        self,
        msg: str,
        sender_client: MessageSenderClient,
        event_logger: EventLogger,
        metric_sender: MetricSender,
        validator: HL7Validator,
        workflow_id: str,
        sending_app: str | None,
        message_store_client: MessageStoreClient,
        egress_session_id: str,
        flow_name: str | None = None,
        standard_version: str | None = None,
        egress_destination: str = "queue",
    ):
        super(GenericHandler, self).__init__(msg)
        self.egress_destination = egress_destination
        self.sender_client = sender_client
        self.event_logger = event_logger
        self.metric_sender = metric_sender
        self.validator = validator
        self.workflow_id = workflow_id
        self.sending_app = sending_app
        self.message_store_client = message_store_client
        self.egress_session_id = egress_session_id
        self.flow_name: str | None = flow_name
        self.standard_version: str | None = standard_version

    def reply(self) -> str:
        try:
            self.event_logger.log_message_received(self.incoming_message)
            self.metric_sender.send_message_received_metric()

            msg = parse_message(self.incoming_message, find_groups=False)
            message_control_id = msg.msh.msh_10.value
            message_type = msg.msh.msh_9.to_er7()
            logger.info("Received message type: %s, Control ID: %s", message_type, message_control_id)

            self.validator.validate(msg)
            self.event_logger.log_validation_result(
                self.incoming_message, f"Valid HL7 message - Type: {message_type}", is_success=True
            )

            message_sending_app = (
                get_hl7_field_value(msg.msh, "msh_3.msh_3_1")
                or get_hl7_field_value(msg.msh, "msh_3.hd_1")
                or get_hl7_field_value(msg.msh, "msh_3")
                or None
            )
            tracking_metadata_properties = build_common_properties(self.workflow_id, message_sending_app)
            correlation_id = tracking_metadata_properties.get(CORRELATION_ID_KEY, "")

            xml_payload: str | None = None

            # Flow validation also generates XML, used for the message store.
            # MPI now uses the same schema-backed conversion path as other HL7 flows.
            if self.flow_name:
                try:
                    validation_result = validate_and_convert_parsed_message_with_flow_schema(
                        msg, self.incoming_message, self.flow_name
                    )
                    if not validation_result.is_valid:
                        raise XmlValidationError(validation_result.error_message or "Unknown XML validation error")

                    self.event_logger.log_validation_result(
                        self.incoming_message,
                        f"XML validation passed for flow '{self.flow_name}'",
                        is_success=True,
                    )

                    xml_payload = validation_result.xml_string
                except XmlValidationError as e:
                    error_msg = (
                        f"XML validation failed for flow '{self.flow_name}': {e} (CorrelationId: {correlation_id})"
                    )
                    logger.error(error_msg)
                    self.event_logger.log_validation_result(
                        self.incoming_message, error_msg, is_success=False, correlation_id=correlation_id
                    )
                    self._send_to_message_store(tracking_metadata_properties, xml_payload=None)
                    # Attach correlation_id so ErrorHandler logs log_message_failed() exactly once with it.
                    setattr(e, "correlation_id", correlation_id)
                    raise

            # For flows without schema-aware XML (e.g. no flow), only build basic XML when the store is enabled.
            if xml_payload is None and self._is_message_store_enabled():
                try:
                    xml_payload = convert_er7_to_xml(self.incoming_message)
                except Exception as e:
                    error_msg = (
                        f"Failed to generate XML payload for message store: {e} (CorrelationId: {correlation_id})"
                    )
                    logger.error(error_msg)
                    self.event_logger.log_validation_result(
                        self.incoming_message,
                        error_msg,
                        is_success=False,
                        correlation_id=correlation_id,
                    )

            if self.standard_version:
                try:
                    validate_parsed_message_with_standard(msg, self.standard_version)
                    self.event_logger.log_validation_result(
                        self.incoming_message,
                        f"Standard HL7 v{self.standard_version} validation passed",
                        is_success=True,
                    )
                except XmlValidationError as e:
                    error_msg = f"Standard validation error: {e} (CorrelationId: {correlation_id})"
                    logger.error(error_msg)
                    self.event_logger.log_validation_result(
                        self.incoming_message, error_msg, is_success=False, correlation_id=correlation_id
                    )
                    # Attach correlation_id so ErrorHandler logs log_message_failed() exactly once with it.
                    setattr(e, "correlation_id", correlation_id)
                    raise

            # Mosaiq uses its own flow-specific builder for SendingApplication/TriggerEvent only;
            # skip the generic routing properties so the extra fields aren't added for it.
            if self.flow_name != "mosaiq":
                try:
                    tracking_metadata_properties.update(build_routing_properties(msg))
                except Exception as e:
                    logger.warning("Failed to build routing properties: %s", e)

            flow_property_builder = FLOW_PROPERTY_BUILDERS.get(self.flow_name or "")
            if flow_property_builder:
                try:
                    flow_specific_properties = flow_property_builder(msg)
                    tracking_metadata_properties.update(flow_specific_properties)
                except Exception as e:
                    logger.warning("Failed to build flow-specific routing properties: %s", e)

            # Non-blocking: attempt to store first so there is a persisted copy before forwarding.
            self._send_to_message_store(tracking_metadata_properties, xml_payload)

            self._send_to_service_bus(message_control_id, tracking_metadata_properties)

            ack_message = self.create_ack(message_control_id, msg)

            self.event_logger.log_message_processed(self.incoming_message, "ACK generated successfully")

            logger.info("ACK generated successfully")
            return ack_message
        except HL7apyException as e:
            error_msg = f"HL7 parsing error: {e}"
            logger.error(error_msg)

            self.event_logger.log_validation_result(self.incoming_message, error_msg, is_success=False)
            # No log_message_failed() call here: the "ERR" handler (error_handler.ErrorHandler) always
            # fires for this re-raised exception and logs the failure exactly once as part of NACK
            # generation - logging it here too would create duplicate telemetry entries.
            raise
        except ValidationException as e:
            error_msg = f"HL7 validation error: {e}"
            logger.error(error_msg)

            self.event_logger.log_validation_result(self.incoming_message, error_msg, is_success=False)
            raise e
        except XmlValidationError:
            # Already logged with correlation_id in the flow/standard validation blocks above;
            # ErrorHandler logs log_message_failed() exactly once and returns an AR NACK.
            raise
        except Exception as e:
            error_msg = f"Unexpected error while processing message: {e}"
            logger.exception(error_msg)
            raise

    def create_ack(self, message_control_id: str, msg: Message) -> str:
        ack_builder = HL7AckBuilder()
        ack_msg = ack_builder.build_ack(message_control_id, msg)
        return ack_msg.to_mllp()

    def _is_message_store_enabled(self) -> bool:
        return getattr(self.message_store_client, "sender_client", True) is not None

    def _send_to_message_store(self, tracking_metadata_properties: dict[str, str], xml_payload: str | None) -> None:
        """
        Send a message to the message store queue with XML payload.
        NOTE: This is designed to be non-blocking and any exceptions are caught and logged only
        to avoid impacting the ACK response to the sender.
        """
        try:
            self.message_store_client.send_to_store(
                message_received_at=tracking_metadata_properties.get(MESSAGE_RECEIVED_AT_KEY, ""),
                correlation_id=tracking_metadata_properties.get(CORRELATION_ID_KEY, ""),
                source_system=tracking_metadata_properties.get(SOURCE_SYSTEM_KEY, ""),
                raw_payload=self.incoming_message,
                session_id=self.egress_session_id,
                xml_payload=xml_payload,
            )
        except Exception as e:
            logger.error("Failed to send to message store: %s", e)

    def _send_to_service_bus(self, message_control_id: str, tracking_metadata_properties: dict[str, str]) -> None:
        try:
            self.sender_client.send_text_message(
                self.incoming_message, tracking_metadata_properties, message_id=message_control_id
            )
            logger.info(
                "Message %s sent to Service Bus %s successfully", message_control_id, self.egress_destination
            )
            meta = get_metadata_log_values(tracking_metadata_properties)
            logger.info(
                "Message metadata attached - CorrelationId: %s, WorkflowID: %s, "
                "SourceSystem: %s, MessageReceivedAt: %s",
                meta["correlation_id"],
                meta["workflow_id"],
                meta["source_system"],
                meta["message_received_at"],
            )
        except Exception as e:
            logger.error("Failed to send message %s to Service Bus: %s", message_control_id, str(e))
            raise
