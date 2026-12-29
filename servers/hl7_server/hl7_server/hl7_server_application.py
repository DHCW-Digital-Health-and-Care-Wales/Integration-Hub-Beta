import logging
import os
import signal
import threading
import time
from typing import Any

from event_logger_lib.event_logger import EventLogger
from health_check_lib.health_check_server import TCPHealthCheckServer
from hl7_validation import warmup_flow_schemas
from message_bus_lib.connection_config import ConnectionConfig
from message_bus_lib.message_sender_client import MessageSenderClient, warmup_senders
from message_bus_lib.message_store_client import MessageStoreClient
from message_bus_lib.servicebus_client_factory import ServiceBusClientFactory
from metric_sender_lib.metric_sender import MetricSender

from hl7_server.hl7_validator import HL7Validator
from hl7_server.size_limited_mllp_server import SizeLimitedMLLPServer

from .app_config import AppConfig
from .error_handler import ErrorHandler
from .generic_handler import GenericHandler
from .hl7_ack_builder import HL7AckBuilder

# Configure logging
log_level_str = os.environ.get("LOG_LEVEL", "INFO").upper()
log_level = getattr(logging, log_level_str, logging.INFO)
logging.basicConfig(level=log_level, format="%(asctime)s [%(levelname)s] %(message)s")
logger = logging.getLogger(__name__)

# Configure Azure SDK logging
azure_log_level_str = os.environ.get("AZURE_LOG_LEVEL", "WARN").upper()
azure_log_level = getattr(logging, azure_log_level_str, logging.WARN)
logging.getLogger("azure").setLevel(azure_log_level)


class Hl7ServerApplication:
    def __init__(self) -> None:
        self.sender_client: MessageSenderClient = None
        self.message_store_client: MessageStoreClient = None
        self.event_logger: EventLogger = None
        self.metric_sender: MetricSender = None
        self._server_thread: threading.Thread | None = None
        self.health_check_server: TCPHealthCheckServer = None
        self.HOST = os.environ.get("HOST", "127.0.0.1")
        self.PORT = int(os.environ.get("PORT", "2575"))

        signal.signal(signal.SIGINT, self._signal_handler)
        signal.signal(signal.SIGTERM, self._signal_handler)

        self._server: SizeLimitedMLLPServer | None = None
        self._stopping = threading.Event()
        self._listener_failed = threading.Event()
        self._state_lock = threading.Lock()

    def _signal_handler(self, signum: Any, frame: Any) -> None:
        logger.info("Shutdown signal received (signal %s).", signum)
        self.stop_server()

    def _run_mllp_server(self) -> None:
        if self._server is None:
            return
        try:
            self._server.serve_forever()
        except Exception:
            logger.exception("MLLP server loop terminated with an unexpected error.")
        finally:
            if not self._stopping.is_set():
                try:
                    self._server.shutdown_event.set()
                except Exception as err:
                    logger.debug("Error signalling MLLP shutdown_event after unexpected exit: %s", err)
                with self._state_lock:
                    self._listener_failed.set()
                    if self.health_check_server:
                        self.health_check_server.mark_unhealthy("MLLP server listener exited unexpectedly")
                # Close the MLLP listening socket too so MLLP-port TCP probes cannot keep connecting
                # to an open backlog while nothing is accepting.
                try:
                    self._server.server_close()
                except Exception as err:
                    logger.debug("Error closing MLLP socket after unexpected exit: %s", err)

    def start_server(self) -> None:
        app_config = AppConfig.read_env_config()
        client_config = ConnectionConfig(app_config.connection_string, app_config.service_bus_namespace)
        factory = ServiceBusClientFactory(client_config)

        egress_destination = "queue"
        if app_config.egress_topic_name:
            egress_destination = f"topic '{app_config.egress_topic_name}'"
            self.sender_client = factory.create_topic_sender_client(
                app_config.egress_topic_name, app_config.egress_session_id
            )
            logger.info(f"Configured to send messages to topic: {app_config.egress_topic_name}")
        elif app_config.egress_queue_name:
            egress_destination = f"queue '{app_config.egress_queue_name}'"
            self.sender_client = factory.create_queue_sender_client(
                app_config.egress_queue_name, app_config.egress_session_id
            )
            logger.info(f"Configured to send messages to queue: {app_config.egress_queue_name}")

        self.message_store_client = factory.create_message_store_client(
            app_config.message_store_queue_name, app_config.microservice_id, app_config.peer_service
        )

        self.event_logger = EventLogger(app_config.workflow_id, app_config.microservice_id)
        logger.debug(f"EventLogger instantiated for workflow: {app_config.workflow_id}")

        self.metric_sender = MetricSender(
            app_config.workflow_id, app_config.microservice_id, app_config.health_board, app_config.peer_service
        )
        self.validator = HL7Validator(app_config.hl7_version, app_config.sending_app, app_config.hl7_validation_flow)
        self.health_check_server = TCPHealthCheckServer(app_config.health_check_hostname, app_config.health_check_port)

        flow_name = app_config.hl7_validation_flow
        standard_version = app_config.hl7_validation_standard
        self.ack_builder = HL7AckBuilder()

        generic_handler_args = (
            GenericHandler,
            self.sender_client,
            self.event_logger,
            self.metric_sender,
            self.validator,
            app_config.workflow_id,
            app_config.sending_app,
            self.message_store_client,
            app_config.egress_session_id,
            flow_name,
            standard_version,
            egress_destination,
        )

        handlers = {
            "ADT^A31^ADT_A05": generic_handler_args,
            "ADT^A28^ADT_A05": generic_handler_args,
            # Paris A40 message
            "ADT^A40^ADT_A39": generic_handler_args,
            # Chemocare messages and MPI Outbound
            "ADT^A31": generic_handler_args,
            "ADT^A28": generic_handler_args,
            # TODO no examples provided for Chemocare A40, but assuming similar message type structure
            "ADT^A40": generic_handler_args,
            # PIMS messages
            "ADT^A04^ADT_A01": generic_handler_args,
            "ADT^A08^ADT_A01": generic_handler_args,
            "ADT^A40^ADT_A40": generic_handler_args,
            "ERR": (ErrorHandler, self.event_logger, self.ack_builder),
        }

        try:
            self._stopping.clear()
            self._listener_failed.clear()
            self._warmup(flow_name)
            self._server = SizeLimitedMLLPServer(
                self.HOST,
                self.PORT,
                handlers,
                app_config.max_message_size_bytes,
                self.event_logger,
                self.ack_builder,
                timeout=app_config.mllp_timeout_seconds,
                max_concurrent_connections=app_config.max_concurrent_connections,
            )
            self._server_thread = threading.Thread(target=self._run_mllp_server)
            self._server_thread.start()
            logger.info(
                f"MLLP Server listening on {self.HOST}:{self.PORT} "
                f"with message size limit: {app_config.max_message_size_bytes} bytes"
            )
            with self._state_lock:
                if self._listener_failed.is_set():
                    raise RuntimeError("MLLP server listener exited unexpectedly during startup")
                self.health_check_server.start()
        except Exception as e:
            logger.exception("Server encountered an unexpected error: %s", e)
            self.stop_server()
            raise

    def _warmup(self, flow_name: str | None) -> None:
        """Pre-compile XSD schemas and eagerly open Service Bus senders before accepting MLLP traffic."""
        if flow_name:
            started = time.monotonic()
            try:
                warmed = warmup_flow_schemas(flow_name)
                if warmed:
                    logger.info(
                        "Warmed up HL7 XSD schemas for flow '%s' (%s) in %.2fs",
                        flow_name,
                        ", ".join(warmed),
                        time.monotonic() - started,
                    )
            except Exception as exc:
                logger.warning("HL7 XSD schema warm-up failed for flow '%s' (will load lazily): %s", flow_name, exc)

        warmup_senders([self.sender_client, self.message_store_client])

    def stop_server(self) -> None:
        if self._stopping.is_set():
            return
        self._stopping.set()
        logger.info("Shutting down the server...")

        # 1. Stop advertising readiness first so no new traffic is routed to this replica.
        if self.health_check_server:
            self.health_check_server.stop()
            logger.info("Health check server shut down.")

        # 2. Stop accepting new MLLP connections and drain active handlers before closing downstream clients.
        if self._server:
            self._server.shutdown()
            self._server.server_close()
            logger.info("HL7 MLLP server shut down.")

        if self._server_thread and self._server_thread is not threading.current_thread():
            self._server_thread.join()

        # 3. Close Service Bus clients only after all in-flight MLLP handlers have completed.
        if self.sender_client:
            self.sender_client.close()
            logger.info("Service Bus sender client shut down.")

        if self.message_store_client:
            self.message_store_client.close()
            logger.info("Message store client shut down.")

        logger.info("Server shutdown complete.")
