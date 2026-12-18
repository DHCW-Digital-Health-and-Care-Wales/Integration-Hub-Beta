"""Code-translation backends for CoreReferenceTransformer (WRDS SOAP and lookup_service HTTP)."""
from __future__ import annotations

import logging
from typing import Protocol

from lookup_client_lib import LookupClient, LookupNotFoundError
from wrds_service import WRDSService

logger = logging.getLogger(__name__)


class CodeTranslator(Protocol):
    """Translates populated coded PID fields into target system codes."""

    def translate_fields(
        self,
        fields: dict[str, tuple[str, str]],
        *,
        from_system: str,
        to_system: str,
    ) -> dict[str, str]:
        """Translate each ``field_path -> (reference_type, raw_value)`` entry.

        Returns a mapping of ``field_path -> to_code`` (where ``""`` clears the PID field).
        """
        ...


class WRDSCodeTranslator:
    """Translates coded PID fields via a single bulk WRDS SOAP GetResultSet call per message."""

    def __init__(self, wrds_service: WRDSService, lookup_table_name: str) -> None:
        self._wrds_service = wrds_service
        self._lookup_table_name = lookup_table_name

    def translate_fields(
        self,
        fields: dict[str, tuple[str, str]],
        *,
        from_system: str,
        to_system: str,
    ) -> dict[str, str]:
        logger.info(
            "Requesting WRDS mappings: from_system='%s' to_system='%s' lookup_table='%s'",
            from_system,
            to_system,
            self._lookup_table_name,
        )
        rows = self._wrds_service.get_result_set(
            lookup_table_name=self._lookup_table_name,
            attributes=[("FromSystem", from_system), ("ToSystem", to_system)],
            attributes_to_retrieve=["FromCode", "type", "ToCode"],
            exact_match=True,
        )
        return {
            field_path: self._wrds_service.get_to_code(
                rows,
                from_code=raw_value,
                reference_type=reference_type,
            )
            for field_path, (reference_type, raw_value) in fields.items()
        }


class LookupServiceCodeTranslator:
    """Translates coded PID fields via ``lookup_service`` using positional keys ``(code_type, code)``.

    Behavioural parity with WRDS:
    - HTTP 200 returns the table's default value column (which may be ``""`` for explicit blank rows).
    - HTTP 404 with ``key_not_found`` returns ``""`` (clears the PID field without failing the message).
    - HTTP 404 with ``table_not_found`` is re-raised so a missing/misconfigured table blocks FIFO and alerts.
    - ``LookupBackendError`` (network, timeout, auth, 5xx) propagates to trigger Service Bus retry/DLQ.
    """

    def __init__(self, lookup_client: LookupClient, table_name: str) -> None:
        self._lookup_client = lookup_client
        self._table_name = table_name

    def translate_fields(
        self,
        fields: dict[str, tuple[str, str]],
        *,
        from_system: str,
        to_system: str,
    ) -> dict[str, str]:
        translated: dict[str, str] = {}
        for field_path, (reference_type, raw_value) in fields.items():
            try:
                translated[field_path] = self._lookup_client.get(
                    self._table_name,
                    (reference_type, raw_value),
                )
            except LookupNotFoundError as exc:
                if exc.error_code != "key_not_found":
                    logger.error(
                        "Lookup failed for table '%s', reference type '%s' (error_code=%r)",
                        self._table_name,
                        reference_type,
                        exc.error_code,
                    )
                    raise
                # key_not_found: match WRDS parity by clearing the PID field to empty string.
                translated[field_path] = ""
        return translated
