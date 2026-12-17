"""Core-reference code translation and flow configuration, read from environment variables.

Kept separate from transformer_base_lib's AppConfig/TransformerConfig (Service Bus/health-check
settings) since these are specific to the WRDS / lookup_service code translation used here.
"""
from __future__ import annotations

import os
from dataclasses import dataclass

from hl7_core_reference_transformer.mappers.pid_reference_mapper import FIELD_TYPE_MAP

CODE_TRANSLATION_SOURCE_WRDS = "wrds"
CODE_TRANSLATION_SOURCE_LOOKUP = "lookup"
_VALID_CODE_TRANSLATION_SOURCES = frozenset({CODE_TRANSLATION_SOURCE_WRDS, CODE_TRANSLATION_SOURCE_LOOKUP})

_DEFAULT_TIMEOUT_SECONDS = 30
_DEFAULT_LOOKUP_TABLE_NAME = "FioranoCodeTranslation"
_DEFAULT_SUPPORTED_TRIGGER_EVENTS = frozenset({"A28", "A31", "A40"})
_CANONICAL_REFERENCE_TYPES: dict[str, str] = {
    ref_type.lower(): ref_type for ref_type in FIELD_TYPE_MAP.values()
}


def read_code_translation_source() -> str:
    """Read CODE_TRANSLATION_SOURCE ('wrds' or 'lookup', defaulting to 'wrds')."""
    raw = os.getenv("CODE_TRANSLATION_SOURCE")
    if not raw or not raw.strip():
        return CODE_TRANSLATION_SOURCE_WRDS
    source = raw.strip().lower()
    if source not in _VALID_CODE_TRANSLATION_SOURCES:
        valid = ", ".join(sorted(_VALID_CODE_TRANSLATION_SOURCES))
        raise ValueError(f"Unsupported CODE_TRANSLATION_SOURCE '{raw}'. Valid values: {valid}")
    return source


@dataclass
class LookupServiceConfig:
    """Configuration for lookup_service code translation (used when CODE_TRANSLATION_SOURCE=lookup)."""

    table_name: str

    @staticmethod
    def read_env_config() -> "LookupServiceConfig":
        service_url = (os.getenv("LOOKUP_SERVICE_URL") or "").strip()
        if not service_url:
            raise ValueError(
                "LOOKUP_SERVICE_URL environment variable is required when CODE_TRANSLATION_SOURCE=lookup"
            )

        table_name = (os.getenv("LOOKUP_TABLE_NAME") or "").strip()
        if not table_name:
            raise ValueError(
                "LOOKUP_TABLE_NAME environment variable is required when CODE_TRANSLATION_SOURCE=lookup"
            )

        return LookupServiceConfig(table_name=table_name)


@dataclass
class WRDSConfig:
    endpoint_url: str
    timeout_seconds: int
    client_cert_path: str | None
    lookup_table_name: str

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
