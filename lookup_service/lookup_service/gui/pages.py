from __future__ import annotations

import math
from pathlib import Path
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from fastapi.templating import Jinja2Templates
from starlette.datastructures import FormData, UploadFile

from lookup_service import __version__
from lookup_service.api.dependencies import get_resolver, get_settings
from lookup_service.api.tables import read_upload
from lookup_service.config import Settings
from lookup_service.errors import InvalidSettingsError, InvalidUploadError, LookupServiceError
from lookup_service.models import KeyPartRule, LookupResult, TableDefinition
from lookup_service.resolver import NAMED_KEY_PREFIX, LookupResolver, named_key_params
from lookup_service.security import (
    CSRF_FIELD_NAME,
    EDITOR_ROLES,
    ROLE_EDITOR,
    Principal,
    current_csrf_token,
    require_editor,
    require_reader,
    set_csrf_cookie,
    verify_csrf,
)
from lookup_service.table_admin import (
    UploadRequest,
    ensure_store_writable,
    replace_table_from_csv,
    update_table_settings,
)
from lookup_service.ttl import TTL_UNITS, format_ttl, split_ttl, ttl_to_seconds

router = APIRouter(include_in_schema=False)
templates = Jinja2Templates(directory=Path(__file__).resolve().parent / "templates")
templates.env.globals["asset_version"] = __version__
templates.env.globals["split_ttl"] = split_ttl
templates.env.filters["ttl"] = format_ttl

PAGE_SIZE = 50
KeyCase = Literal["preserve", "upper", "lower"]
KEY_CASES: tuple[KeyCase, ...] = ("preserve", "upper", "lower")
KEEP_KEY_NORMALISATION = "keep"
SECURITY_HEADERS = {
    "Content-Security-Policy": "default-src 'self'; frame-ancestors 'none'; form-action 'self'",
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
}


def _render(request: Request, template: str, context: dict[str, Any], status_code: int = 200) -> HTMLResponse:
    # Every page can embed a form, so every page carries the CSRF token (issued once per browser session).
    token, is_new = current_csrf_token(request)
    settings: Settings = request.app.state.settings
    page_context = {
        **context,
        "csrf_token": token,
        "unauthenticated_environment": settings.environment if settings.unauthenticated_deployment else None,
    }
    response = templates.TemplateResponse(
        request, template, page_context, status_code=status_code, headers=SECURITY_HEADERS
    )
    if is_new:
        set_csrf_cookie(response, request, token)
    return response


def _uploads_blocked_reason(principal: Principal, resolver: LookupResolver) -> str | None:
    if principal.roles.isdisjoint(EDITOR_ROLES):
        return f"Changing tables needs the {ROLE_EDITOR} role"
    try:
        ensure_store_writable(resolver)
    except LookupServiceError as exc:
        return exc.detail
    return None


@router.get("/", response_class=HTMLResponse, name="overview")
async def overview(
    request: Request,
    principal: Annotated[Principal, Depends(require_reader)],
    resolver: Annotated[LookupResolver, Depends(get_resolver)],
) -> HTMLResponse:
    tables = resolver.summaries()
    return _render(request, "overview.html", {
        "tables": tables,
        "total_rows": sum(t.row_count for t in tables),
        "composite_count": sum(1 for t in tables if len(t.key_columns) > 1),
        "cached_entries": sum(t.cache.entries for t in tables if t.cache.mode == "ttl"),
        "source": resolver.store.source,
        "uploads_blocked": _uploads_blocked_reason(principal, resolver),
    })


@router.get("/tables/{table}", response_class=HTMLResponse, name="table_page")
async def table_page(
    request: Request,
    table: str,
    principal: Annotated[Principal, Depends(require_reader)],
    resolver: Annotated[LookupResolver, Depends(get_resolver)],
    settings: Annotated[Settings, Depends(get_settings)],
    search: Annotated[str | None, Query(max_length=200)] = None,
    page: Annotated[int, Query(ge=1)] = 1,
    uploaded: int | None = None,
    saved: int | None = None,
) -> HTMLResponse:
    """Table detail: definition, stats, a lookup tester (plain GET form) and paged, searchable rows."""
    if not resolver.has_table(table):
        return _render(request, "not_found.html", {"table": table}, status_code=404)

    result: LookupResult | None = None
    error: LookupServiceError | None = None
    submitted: dict[str, str] = {}
    if any(name.startswith(NAMED_KEY_PREFIX) for name in request.query_params):
        try:
            submitted = named_key_params(table, request.query_params.multi_items())
            result = await resolver.lookup(table, named=submitted)
        except LookupServiceError as exc:
            error = exc

    return await _render_table(request, table, resolver, principal, settings, search or "", page, {
        "result": result, "error": error, "submitted": submitted, "uploaded": uploaded, "saved": saved,
    })


@router.post("/tables/{table}/settings", response_class=HTMLResponse, name="table_settings_submit")
async def table_settings_submit(
    request: Request,
    table: str,
    principal: Annotated[Principal, Depends(require_editor)],
    resolver: Annotated[LookupResolver, Depends(get_resolver)],
    settings: Annotated[Settings, Depends(get_settings)],
) -> Response:
    if not resolver.has_table(table):
        return _render(request, "not_found.html", {"table": table}, status_code=404)
    form = await request.form(max_fields=10)
    fields = {name: value for name, value in form.items() if isinstance(value, str)}
    try:
        verify_csrf(request, fields.get(CSRF_FIELD_NAME))
        await update_table_settings(resolver, table, _settings_from_form(fields, table), principal.name)
    except LookupServiceError as exc:
        return await _render_table(request, table, resolver, principal, settings, "", 1, {
            "result": None, "error": None, "submitted": {}, "uploaded": None, "saved": None,
            "settings_error": exc, "settings_fields": fields,
        }, status_code=exc.status_code)
    target = request.url_for("table_page", table=table).include_query_params(saved=1)
    return RedirectResponse(str(target), status_code=303)


async def _render_table(
    request: Request,
    table: str,
    resolver: LookupResolver,
    principal: Principal,
    settings: Settings,
    search: str,
    page: int,
    extra: dict[str, Any],
    status_code: int = 200,
) -> HTMLResponse:
    rows, total = await resolver.store.query_rows(table, search or None, (page - 1) * PAGE_SIZE, PAGE_SIZE)
    context: dict[str, Any] = {
        "table": resolver.detail(table),
        "configured_ttl": resolver.definition(table).ttl_seconds,
        "rows": rows,
        "total": total,
        "page": page,
        "pages": max(1, math.ceil(total / PAGE_SIZE)),
        "search": search,
        "uploads_blocked": _uploads_blocked_reason(principal, resolver),
        "settings_error": None,
        "settings_fields": None,
        "ttl_units": tuple(reversed(TTL_UNITS)),
        "default_ttl_seconds": settings.default_ttl_seconds,
    }
    context.update(extra)
    return _render(request, "table.html", context, status_code=status_code)


@router.get("/upload", response_class=HTMLResponse, name="upload_page")
async def upload_page(
    request: Request,
    principal: Annotated[Principal, Depends(require_reader)],
    resolver: Annotated[LookupResolver, Depends(get_resolver)],
    settings: Annotated[Settings, Depends(get_settings)],
    table: str | None = None,
) -> HTMLResponse:
    fields = _initial_upload_fields(resolver, table or "")
    return _render(request, "upload.html", _upload_context(principal, resolver, settings, fields))


@router.post("/upload", response_class=HTMLResponse, name="upload_submit")
async def upload_submit(
    request: Request,
    principal: Annotated[Principal, Depends(require_editor)],
    resolver: Annotated[LookupResolver, Depends(get_resolver)],
    settings: Annotated[Settings, Depends(get_settings)],
) -> Response:
    form = await request.form(max_files=1, max_fields=20)
    fields = {name: value for name, value in form.items() if isinstance(value, str)}
    table = fields.get("table", "").strip()
    try:
        verify_csrf(request, fields.get(CSRF_FIELD_NAME))
        ensure_store_writable(resolver)
        upload = form.get("file")
        if not isinstance(upload, UploadFile) or not upload.filename:
            raise _form_error("Choose a CSV file to upload", table)
        wants_definition = _wants_definition(fields, resolver, table)
        definition_settings: dict[str, Any] | None = None
        default_key_case: KeyCase | None = None
        preserve_normalisation: dict[str, KeyPartRule] | None = None
        if wants_definition:
            definition_settings, default_key_case, preserve_normalisation = _definition_from_form(
                fields, resolver, table
            )
        result = await replace_table_from_csv(settings, resolver, UploadRequest(
            table=table,
            data=await read_upload(upload, settings),
            file_name=upload.filename,
            actor=principal.name,
            definition_settings=definition_settings,
            default_key_case=default_key_case,
            preserve_key_normalisation=preserve_normalisation,
        ))
    except LookupServiceError as exc:
        context = _upload_context(principal, resolver, settings, fields)
        context["error"] = exc
        return _render(request, "upload.html", context, status_code=exc.status_code)
    finally:
        await _close_files(form)

    target = request.url_for("table_page", table=result.table).include_query_params(uploaded=result.row_count)
    return RedirectResponse(str(target), status_code=303)


def _has_custom_normalisation(definition: TableDefinition) -> bool:
    """True when the table's key normalisation cannot be represented by one uniform trimmed case rule."""
    rules = [definition.rule_for(column) for column in definition.key_columns]
    return any(not rule.trim for rule in rules) or len({rule.case for rule in rules}) > 1


def _initial_upload_fields(resolver: LookupResolver, table: str) -> dict[str, Any]:
    fields: dict[str, Any] = {"table": table}
    if not table or not resolver.has_table(table):
        return fields
    definition = resolver.definition(table)
    key_case = (
        KEEP_KEY_NORMALISATION
        if _has_custom_normalisation(definition)
        else definition.rule_for(definition.key_columns[0]).case
    )
    fields.update({
        "key_columns": ", ".join(definition.key_columns),
        "value_columns": ", ".join(definition.value_columns),
        "default_value_column": definition.default_value_column,
        "key_case": key_case,
        "description": definition.description,
    })
    if definition.preload:
        fields["preload"] = "on"
    if definition.ttl_seconds is not None:
        ttl_value, ttl_unit = split_ttl(definition.ttl_seconds)
        fields["ttl_value"] = str(ttl_value)
        fields["ttl_unit"] = ttl_unit
    return fields


def _upload_context(
    principal: Principal, resolver: LookupResolver, settings: Settings, fields: dict[str, Any]
) -> dict[str, Any]:
    table_name = str(fields.get("table", "")).strip()
    can_keep = fields.get("key_case") == KEEP_KEY_NORMALISATION or (
        bool(table_name)
        and resolver.has_table(table_name)
        and _has_custom_normalisation(resolver.definition(table_name))
    )
    return {
        "tables": resolver.summaries(),
        "fields": fields,
        "key_cases": KEY_CASES,
        "can_keep_normalisation": can_keep,
        "ttl_units": tuple(reversed(TTL_UNITS)),
        "max_upload_mb": settings.max_upload_mb,
        "default_ttl_seconds": settings.default_ttl_seconds,
        "uploads_blocked": _uploads_blocked_reason(principal, resolver),
        "error": None,
    }


def _wants_definition(fields: dict[str, str], resolver: LookupResolver, table: str) -> bool:
    return not resolver.has_table(table) or fields.get("redefine") == "on"


def _key_case_from_form(fields: dict[str, str]) -> KeyCase:
    raw = fields.get("key_case", "preserve")
    for case in KEY_CASES:
        if raw == case:
            return case
    raise _form_error("Key case must be one of " + ", ".join(KEY_CASES), fields.get("table"))


def _definition_from_form(
    fields: dict[str, str], resolver: LookupResolver, table: str
) -> tuple[dict[str, Any], KeyCase | None, dict[str, KeyPartRule] | None]:
    key_columns = _split_columns(fields.get("key_columns", ""))
    ttl_seconds = _ttl_from_form(fields, table)
    raw_case = fields.get("key_case", "preserve")
    key_normalisation: dict[str, Any] = {}
    default_key_case: KeyCase | None = None
    preserve_normalisation: dict[str, KeyPartRule] | None = None

    if raw_case == KEEP_KEY_NORMALISATION:
        if not resolver.has_table(table):
            raise _form_error("Choose a key case normalisation when creating a new table", table)
        preserve_normalisation = dict(resolver.definition(table).key_normalisation)
    else:
        case = _key_case_from_form(fields)
        default_key_case = case
        if case != "preserve":
            key_normalisation = {column: {"case": case} for column in key_columns}

    return (
        {
            "description": fields.get("description", "").strip(),
            "key_columns": key_columns,
            "value_columns": _split_columns(fields.get("value_columns", "")),
            "default_value_column": fields.get("default_value_column", "").strip() or None,
            "key_normalisation": key_normalisation,
            "ttl_seconds": ttl_seconds,
            "preload": fields.get("preload") == "on",
        },
        default_key_case,
        preserve_normalisation,
    )


def _ttl_from_form(fields: dict[str, str], table: str | None) -> int | None:
    """TTL in seconds from `ttl_value` + `ttl_unit`; a blank value means the service default (None)."""
    raw = fields.get("ttl_value", "").strip()
    if not raw:
        return None
    try:
        value = int(raw)
    except ValueError as exc:
        raise InvalidSettingsError("TTL must be a whole number", table or None) from exc
    return ttl_to_seconds(value, fields.get("ttl_unit", "seconds"), table or None)


def _settings_from_form(fields: dict[str, str], table: str) -> dict[str, Any]:
    return {"ttl_seconds": _ttl_from_form(fields, table), "preload": fields.get("preload") == "on"}


def _split_columns(raw: str) -> list[str]:
    return [column.strip() for column in raw.split(",") if column.strip()]


def _form_error(message: str, table: str | None) -> LookupServiceError:
    return InvalidUploadError(message, table or None)


async def _close_files(form: FormData) -> None:
    for value in form.values():
        if isinstance(value, UploadFile):
            await value.close()
