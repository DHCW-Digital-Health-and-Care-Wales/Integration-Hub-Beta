"""CoreReferenceTransformer — translates coded PID reference-data fields via WRDS or lookup_service."""
from __future__ import annotations

import logging
import os

from field_utils_lib import get_hl7_field_value
from hl7apy.core import Message
from lookup_client_lib import LookupClient
from transformer_base_lib import BaseTransformer
from wrds_service import WRDSService

from hl7_core_reference_transformer.app_config import (
    CODE_TRANSLATION_SOURCE_LOOKUP,
    CODE_TRANSLATION_SOURCE_WRDS,
    FlowConfig,
    LookupServiceConfig,
    WRDSConfig,
    read_code_translation_source,
)
from hl7_core_reference_transformer.mappers.pid_reference_mapper import apply_core_reference_mapping
from hl7_core_reference_transformer.translators import (
    CodeTranslator,
    LookupServiceCodeTranslator,
    WRDSCodeTranslator,
)

logger = logging.getLogger(__name__)


class CoreReferenceTransformer(BaseTransformer):

    def __init__(
        self,
        wrds_config: WRDSConfig | None = None,
        flow_config: FlowConfig | None = None,
        *,
        code_translation_source: str | None = None,
        lookup_config: LookupServiceConfig | None = None,
        lookup_client: LookupClient | None = None,
    ) -> None:
        config_path = os.path.join(os.path.dirname(__file__), "config.ini")
        super().__init__("CoreReference", config_path)

        self._flow_config = flow_config or FlowConfig.read_env_config()
        if code_translation_source is not None:
            source = code_translation_source.strip().lower()
        elif lookup_config is not None or lookup_client is not None:
            source = CODE_TRANSLATION_SOURCE_LOOKUP
        elif wrds_config is not None:
            source = CODE_TRANSLATION_SOURCE_WRDS
        else:
            source = read_code_translation_source()

        self._code_translation_source = source
        self._wrds_config: WRDSConfig | None = None
        self._wrds_service: WRDSService | None = None
        self._lookup_config: LookupServiceConfig | None = None
        self._lookup_client: LookupClient | None = None
        self._translator: CodeTranslator

        if source == CODE_TRANSLATION_SOURCE_LOOKUP:
            self._lookup_config = lookup_config or LookupServiceConfig.read_env_config()
            self._lookup_client = lookup_client or LookupClient.from_env()
            self._translator = LookupServiceCodeTranslator(
                lookup_client=self._lookup_client,
                table_name=self._lookup_config.table_name,
            )
            logger.info(
                "CoreReferenceTransformer using lookup_service backend (table='%s')",
                self._lookup_config.table_name,
            )
        elif source == CODE_TRANSLATION_SOURCE_WRDS:
            self._wrds_config = wrds_config or WRDSConfig.read_env_config()
            self._wrds_service = WRDSService(
                endpoint_url=self._wrds_config.endpoint_url,
                timeout_seconds=self._wrds_config.timeout_seconds,
                client_cert_path=self._wrds_config.client_cert_path,
            )
            self._translator = WRDSCodeTranslator(
                wrds_service=self._wrds_service,
                lookup_table_name=self._wrds_config.lookup_table_name,
            )
            logger.info(
                "CoreReferenceTransformer using WRDS backend (table='%s')",
                self._wrds_config.lookup_table_name,
            )
        else:
            raise ValueError(
                f"Unsupported code_translation_source '{source}'. "
                f"Valid values: {CODE_TRANSLATION_SOURCE_LOOKUP}, {CODE_TRANSLATION_SOURCE_WRDS}"
            )

    def transform_message(self, hl7_msg: Message) -> Message:
        trigger_event = get_hl7_field_value(hl7_msg.msh, "msh_9.msg_2")
        logger.info("Processing message with trigger event: %s", trigger_event)
        if trigger_event not in self._flow_config.supported_trigger_events:
            return hl7_msg  # not a message type this transformer acts on — pass through unchanged

        return apply_core_reference_mapping(
            hl7_msg,
            self._translator,
            target_receiving_app=self._flow_config.target_receiving_app,
            target_receiving_facility=self._flow_config.target_receiving_facility,
            override_from_system=self._flow_config.wrds_from_system,
            override_to_system=self._flow_config.wrds_to_system,
            supported_reference_types=self._flow_config.supported_reference_types,
        )
