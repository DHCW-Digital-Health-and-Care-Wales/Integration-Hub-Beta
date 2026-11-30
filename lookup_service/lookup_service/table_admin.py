"""Replacing a table's data from an uploaded CSV, shared by the API and the GUI."""

from __future__ import annotations

import asyncio
import logging
import re
import time
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import PurePath
from typing import Any, Literal

from pydantic import ValidationError

from lookup_service.config import Settings
from lookup_service.csv_import import CsvDocument, build_definition, decode_csv_bytes, import_rows, read_csv
from lookup_service.errors import (
    InvalidSettingsError,
    InvalidUploadError,
    ReadOnlyStoreError,
    UploadTooLargeError,
)
from lookup_service.mapping.engine import MappingResult, RecordError
from lookup_service.mapping.model import RecordMapping
from lookup_service.models import TABLE_NAME_PATTERN, KeyPartRule, TableDefinition, UploadInfo, UploadResult
from lookup_service.resolver import LookupResolver

logger = logging.getLogger(__name__)

MAX_FILE_NAME_LENGTH = 200
EDITABLE_SETTINGS = frozenset({"ttl_seconds", "preload"})
_TABLE_NAME_RE = re.compile(TABLE_NAME_PATTERN)


@dataclass(frozen=True)
class UploadRequest:
    table: str
    data: bytes
    file_name: str | None
    # The authenticated principal's name; recorded as the uploader.
    actor: str
    # None means "keep the existing table's definition".
    definition_settings: Mapping[str, Any] | None = None
    mapping: RecordMapping | None = None
    # Applied to resolved key_columns when definition_settings supplies no per-column key_normalisation.
    default_key_case: Literal["preserve", "upper", "lower"] | None = None
    # Existing per-column rules preserved across a GUI redefine when the user keeps custom normalisation.
    preserve_key_normalisation: Mapping[str, KeyPartRule] | None = None


def ensure_store_writable(resolver: LookupResolver) -> None:
    if not resolver.store.writable:
        raise ReadOnlyStoreError("Tables are served from seed files; configure COSMOS_ENDPOINT to enable uploads")


async def replace_table_from_csv(settings: Settings, resolver: LookupResolver, request: UploadRequest) -> UploadResult:
    """Validate the whole file first, then replace the table. Nothing is written if any row is invalid."""
    ensure_store_writable(resolver)
    table = request.table
    if not _TABLE_NAME_RE.fullmatch(table):
        raise InvalidUploadError(f"Invalid table name; must match {TABLE_NAME_PATTERN}")
    if len(request.data) > settings.max_upload_bytes:
        raise UploadTooLargeError(f"File exceeds the {settings.max_upload_mb} MB upload limit", table)

    document, csv_errors = await asyncio.to_thread(_parse_csv_bytes, request.data)
    if csv_errors:
        raise InvalidUploadError("The CSV file is invalid; nothing was changed", table, [str(e) for e in csv_errors])

    if request.definition_settings is not None:
        try:
            definition = build_definition(
                table,
                document.header,
                request.definition_settings,
                default_key_case=request.default_key_case,
                fallback_key_normalisation=request.preserve_key_normalisation,
            )
        except ValidationError as exc:
            raise InvalidUploadError("The table definition is invalid; nothing was changed", table,
                                     _validation_messages(exc)) from exc
    elif resolver.has_table(table):
        definition = resolver.definition(table)
    else:
        raise InvalidUploadError(f"Table {table!r} does not exist; supply a table definition to create it", table)

    result = await _map_and_validate(document, definition, request.mapping, table)

    started = time.perf_counter()
    async with resolver.upload_lock:
        created = not resolver.has_table(table)
        if request.definition_settings is None:
            if created:
                raise InvalidUploadError(
                    f"Table {table!r} does not exist; supply a table definition to create it", table
                )
            # Re-read inside the lock so concurrent PATCH cache-setting edits aren't overwritten, and any
            # concurrent schema change is re-validated against the latest definition before writing.
            latest = resolver.definition(table)
            if not _same_schema(definition, latest):
                result = await _map_and_validate(document, latest, request.mapping, table)
            definition = latest

        replaced = await resolver.store.replace_table(
            definition, list(result.rows.values()),
            UploadInfo(actor=request.actor, file_name=_safe_file_name(request)),
        )
        await resolver.refresh_table(table)
    duration_ms = round((time.perf_counter() - started) * 1000)
    logger.info("Replaced table %s: %d row(s), %d removed, %d ms (by %s)", table, len(result.rows),
                replaced.removed, duration_ms, request.actor)
    return UploadResult(table=table, row_count=len(result.rows), upserted=replaced.upserted, removed=replaced.removed,
                        duration_ms=duration_ms, created=created)


async def update_table_settings(
    resolver: LookupResolver, table: str, changes: Mapping[str, Any], actor: str
) -> None:
    """Change `ttl_seconds` and/or `preload` without touching rows; `ttl_seconds=None` resets to the default."""
    ensure_store_writable(resolver)
    unknown = set(changes) - EDITABLE_SETTINGS
    if unknown:
        raise InvalidSettingsError(f"Cannot change: {sorted(unknown)}", table)
    if not changes:
        resolver.definition(table)
        return
    async with resolver.upload_lock:
        current = resolver.definition(table)
        try:
            definition = TableDefinition.model_validate({**current.model_dump(), **changes})
        except ValidationError as exc:
            raise InvalidSettingsError("The settings are invalid; nothing was changed", table,
                                       _validation_messages(exc)) from exc
        await resolver.store.update_definition(definition)
        await resolver.refresh_table(table)
    logger.info("Updated settings of table %s: %s (by %s)", table, sorted(changes), actor)


def _parse_csv_bytes(data: bytes) -> tuple[CsvDocument, list[RecordError]]:
    return read_csv(decode_csv_bytes(data))


async def _map_and_validate(
    document: CsvDocument, definition: TableDefinition, mapping: RecordMapping | None, table: str
) -> MappingResult:
    result = await asyncio.to_thread(import_rows, document, definition, mapping)
    if result.errors:
        raise InvalidUploadError(f"{len(result.errors)} problem(s) found; nothing was changed", table,
                                 result.error_messages())
    if not result.rows:
        raise InvalidUploadError("The file has no data rows; nothing was changed", table)
    return result


def _same_schema(left: TableDefinition, right: TableDefinition) -> bool:
    return (
        left.key_columns == right.key_columns
        and left.value_columns == right.value_columns
        and left.default_value_column == right.default_value_column
        and left.key_normalisation == right.key_normalisation
    )


def _safe_file_name(request: UploadRequest) -> str | None:
    if not request.file_name:
        return None
    return PurePath(request.file_name.replace("\\", "/")).name[:MAX_FILE_NAME_LENGTH] or None


def _validation_messages(exc: ValidationError) -> list[str]:
    # pydantic's `msg` doesn't include the rejected input value.
    return [f"{'.'.join(str(part) for part in error['loc']) or 'definition'}: {error['msg']}" for error in exc.errors()]
