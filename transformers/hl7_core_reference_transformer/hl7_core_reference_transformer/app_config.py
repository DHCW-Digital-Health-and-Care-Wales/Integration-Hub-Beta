"""WRDS-specific configuration, read directly from environment variables.

Kept separate from transformer_base_lib's AppConfig/TransformerConfig (Service Bus/health-check
settings) since these are specific to the WRDS SOAP integration used by this transformer only.
"""
from __future__ import annotations

import os
from dataclasses import dataclass

from hl7_core_reference_transformer.mappers.pid_reference_mapper import FIELD_TYPE_MAP

_DEFAULT_TIMEOUT_SECONDS = 30
_DEFAULT_LOOKUP_TABLE_NAME = "FioranoCodeTranslation"
_DEFAULT_SUPPORTED_TRIGGER_EVENTS = frozenset({"A28", "A31", "A40"})
_CANONICAL_REFERENCE_TYPES: dict[str, str] = {
    ref_type.lower(): ref_type for ref_type in FIELD_TYPE_MAP.values()
}


@dataclass
class WRDSConfig:
    endpoint_url: str
    timeout_seconds: int
    client_cert_path: str | None
    lookup_table_name: str
    local_fixture_path: str | None = None

    @staticmethod
    def read_env_config() -> "WRDSConfig":
        endpoint_url = os.getenv("WRDS_ENDPOINT_URL")
        if not endpoint_url:
            raise ValueError("WRDS_ENDPOINT_URL environment variable is required")

        timeout_seconds_str = os.getenv("WRDS_TIMEOUT_SECONDS")
        timeout_seconds = int(timeout_seconds_str) if timeout_seconds_str else _DEFAULT_TIMEOUT_SECONDS

        return WRDSConfig(
            endpoint_url=endpoint_url,
            timeout_seconds=timeout_seconds,
            client_cert_path=os.getenv("WRDS_CLIENT_CERT_PATH") or None,
            lookup_table_name=os.getenv("WRDS_LOOKUP_TABLE_NAME") or _DEFAULT_LOOKUP_TABLE_NAME,
            local_fixture_path=os.getenv("WRDS_LOCAL_FIXTURE_PATH") or None,
        )


@dataclass
class FlowConfig:
    """Flow-specific overrides allowing the shared Core Reference Transformer to serve multiple flows."""

    target_receiving_app: str | None = None
    target_receiving_facility: str | None = None
    supported_trigger_events: frozenset[str] = _DEFAULT_SUPPORTED_TRIGGER_EVENTS
    wrds_from_system: str | None = None
    wrds_to_system: str | None = None
    supported_reference_types: frozenset[str] | None = None

    @staticmethod
    def read_env_config() -> "FlowConfig":
        events_str = os.getenv("SUPPORTED_TRIGGER_EVENTS")
        if events_str:
            events = frozenset(event.strip() for event in events_str.split(",") if event.strip())
            if not events:
                events = _DEFAULT_SUPPORTED_TRIGGER_EVENTS
        else:
            events = _DEFAULT_SUPPORTED_TRIGGER_EVENTS

        supported_reference_types: frozenset[str] | None = None
        ref_types_str = os.getenv("SUPPORTED_REFERENCE_TYPES")
        if ref_types_str:
            raw_types = [ref_type.strip() for ref_type in ref_types_str.split(",") if ref_type.strip()]
            if raw_types:
                invalid_types = [
                    ref_type for ref_type in raw_types if ref_type.lower() not in _CANONICAL_REFERENCE_TYPES
                ]
                if invalid_types:
                    valid_list = ", ".join(sorted(_CANONICAL_REFERENCE_TYPES.values()))
                    raise ValueError(
                        f"Unsupported reference type(s) in SUPPORTED_REFERENCE_TYPES: "
                        f"{', '.join(invalid_types)}. Valid types: {valid_list}"
                    )
                supported_reference_types = frozenset(
                    _CANONICAL_REFERENCE_TYPES[ref_type.lower()] for ref_type in raw_types
                )

        return FlowConfig(
            target_receiving_app=os.getenv("TARGET_RECEIVING_APP") or None,
            target_receiving_facility=os.getenv("TARGET_RECEIVING_FACILITY") or None,
            supported_trigger_events=events,
            wrds_from_system=os.getenv("WRDS_FROM_SYSTEM") or None,
            wrds_to_system=os.getenv("WRDS_TO_SYSTEM") or None,
            supported_reference_types=supported_reference_types,
        )
