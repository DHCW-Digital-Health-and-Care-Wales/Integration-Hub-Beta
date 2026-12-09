"""XSD schema validation and hl7apy-native ER7 validation, both PII-safe by default.

``str(xmlschema error)`` embeds an ``Instance:`` block containing the full XML document being
validated - for HL7 messages that includes patient-identifiable information (PII). This module only
ever surfaces the schema-level ``reason`` and structural ``path`` of each violation (design report
section 5.4) - never the raw instance.

``validate_hl7_message`` applies the same PII-safety rule to hl7apy's own reference-driven
validation: only its error-level messages (element/child names, cardinality, datatype) are raised,
never its warning-level messages (e.g. table-value checks), which embed the raw field value. Warnings
are always logged via the standard logger and can also be surfaced to a caller-supplied ``on_warning``
callback (e.g. to emit a structured "Integration Hub Event" via that caller's own ``EventLogger`` -
this module deliberately has no ``event_logger_lib`` dependency of its own) - note the callback DOES
receive the raw warning text, PII included, by explicit design decision (accepted risk; the caller
owns any further redaction).

A message that hl7apy cannot even parse (e.g. a value that isn't valid for its declared datatype)
is a special case: hl7apy's own exception text for this embeds the raw offending value, so it is
logged only, never raised or returned - the caller doesn't need it echoed back, since any NACK sent
to the sender is already built independently of this function. See
notes/hl7apy-native-validation-design-report.md for the full design rationale.
"""

from __future__ import annotations

import logging
from functools import lru_cache
from typing import Any, Callable, Optional

import xmlschema
from hl7apy import load_reference
from hl7apy.consts import VALIDATION_LEVEL
from hl7apy.core import is_base_datatype
from hl7apy.exceptions import ChildNotFound, HL7apyException
from hl7apy.parser import parse_message

from .exceptions import Hl7MessageValidationError, XmlValidationError

logger = logging.getLogger(__name__)


@lru_cache(maxsize=32)
def _get_compiled_schema(xsd_path: str) -> xmlschema.XMLSchema:
    return xmlschema.XMLSchema(xsd_path)


def _format_schema_validation_error(error: "xmlschema.validators.exceptions.XMLSchemaValidationError") -> str:
    reason = getattr(error, "reason", None)
    path = getattr(error, "path", None)
    parts = []
    if reason:
        parts.append(str(reason))
    if path:
        parts.append(f"(path: {path})")
    return " ".join(parts) if parts else "XML schema validation failed"


def validate_xml(xml_string: str, xsd_path: str) -> None:
    """Validate ``xml_string`` against ``xsd_path``, raising ``XmlValidationError`` on any violation."""
    schema = _get_compiled_schema(xsd_path)
    errors = list(schema.iter_errors(xml_string))
    if errors:
        raise XmlValidationError("\n".join(_format_schema_validation_error(error) for error in errors))


def _collect_hl7apy_validation_results(message: Any) -> tuple[list[str], list[str]]:
    """Run hl7apy's reference-driven validation walk in memory, returning ``(errors, warnings)``.

    Mirrors ``hl7apy.validation.Validator.validate`` (pinned ``hl7apy==1.3.5``) directly into
    in-memory lists so all errors and warnings are collected without creating per-message
    temporary report files on disk (eliminating filesystem I/O and preventing raw field values /
    PHI from ever being written to ``/tmp``).
    """
    errors: list[str] = []
    warnings: list[str] = []

    def _check_repetitions(el: Any, children: Any, cardinality: tuple[int, int], child_name: str) -> None:
        children_num = len(children)
        min_repetitions, max_repetitions = cardinality
        if children_num < min_repetitions:
            errors.append(f"Missing required child {el.name}.{child_name}")
        elif max_repetitions != -1 and children_num > max_repetitions:
            errors.append(f"Child limit exceeded {el.name}.{child_name}")

    def _check_z_element(el: Any) -> None:
        if el.classname == "Field":
            if is_base_datatype(el.datatype, el.version) or el.datatype == "varies":
                return
            if el.datatype is not None:
                dt_struct = load_reference(el.datatype, "Datatypes_Structs", el.version)
                ref = ("sequence", dt_struct, el.datatype, None, None, -1)
                _check_known_element(el, ref)
        for child in el.children:
            _walk(child, None)

    def _check_known_element(el: Any, ref: Any) -> None:
        if ref is None:
            try:
                ref = load_reference(el.name, el.classname, el.version)
            except ChildNotFound:
                errors.append(f"Invalid element found: {el}")
                return

        if ref[0] in ("sequence", "choice"):
            element_children = {c.name for c in el.children if not c.is_z_element()}
            children_refs = ref[1]
            valid_children = {c[0] for c in children_refs}

            if not element_children <= valid_children:
                errors.append(f"Invalid children detected for {el}: {list(element_children - valid_children)}")

            for child_ref in children_refs:
                child_name, cardinality = child_ref[0], child_ref[2]
                try:
                    children = el.children.get(child_name)
                except Exception as exc:
                    # Mirrors hl7apy.validation.Validator: skip missing official reference lookups
                    logger.debug("Skipping hl7apy child lookup for %s.%s: %s", el.name, child_name, exc)
                    continue
                _check_repetitions(el, children, cardinality, child_name)
                for child in children:
                    _walk(child, child_ref[1])

            for child in el.children:
                if child.is_z_element():
                    _walk(child, None)
            return

        # Leaf/field/component/subcomponent checks: table compliance, max length, datatype
        er7_value: Optional[str] = None
        table = ref[4]
        if table is not None:
            try:
                table_ref = load_reference(table, "Table", el.version)
            except ChildNotFound:
                table_ref = None
            if table_ref is not None:
                er7_value = el.to_er7()
                if er7_value not in table_ref[1]:
                    warnings.append(f"Value {er7_value} not in table {table} in element {el.parent.name}.{el.name}")

        max_length = ref[5]
        if max_length > -1:
            if er7_value is None:
                er7_value = el.to_er7()
            if len(er7_value) > max_length:
                warnings.append(f"Exceeded max length ({max_length}) of {el.parent.name}.{el.name}")

        if el.datatype == "varies":
            return

        if el.datatype != ref[2]:
            errors.append(f"Datatype {el.datatype} is not correct for {el.parent.name}.{el.name} (it must be {ref[1]})")

        if not is_base_datatype(el.datatype, el.version) and el.datatype is not None:
            dt_ref = load_reference(el.datatype, "Datatypes_Structs", el.version)
            _walk(el, dt_ref)

    def _walk(el: Any, ref: Any) -> None:
        if el.is_unknown():
            errors.append(f"Unknown element found: {el.parent}.{el}")
            return
        if el.is_z_element():
            _check_z_element(el)
            return
        _check_known_element(el, ref)

    _walk(message, message.reference)
    return errors, warnings


def validate_hl7_message(
    er7_message: str,
    validation_level: int = VALIDATION_LEVEL.TOLERANT,
    on_warning: Optional[Callable[[str], None]] = None,
) -> None:
    """Validate ``er7_message`` using hl7apy's reference-driven structural/value validation.

    Unlike ``validate_xml``, this checks the ER7 message directly against hl7apy's own HL7 v2
    reference structures (children names/cardinality, datatypes, value length) rather than an XSD.

    STRICT mode enforces most rules at parse time and fails on the FIRST hard violation (hl7apy
    limitation - the message tree is never fully built, so no further errors can be collected for
    malformed input). TOLERANT mode always parses successfully; either way, a follow-up
    ``Element.validate()`` pass is run to also catch cardinality violations (e.g. a missing required
    segment), which aren't detected at parse time under either level.

    hl7apy's warning-level findings (e.g. a value absent from its HL7 table) are always logged via
    the standard logger. This module deliberately has no dependency on ``event_logger_lib`` (kept
    pure/PII-agnostic) - callers that want each warning surfaced as a structured "Integration Hub
    Event" (e.g. via ``EventLogger.log_validation_warning``) should pass ``on_warning``, invoked once
    per warning with hl7apy's raw warning text (this DOES include the raw field value - it is the
    caller's responsibility to redact it first if that's a requirement for its logging destination).

    If ``er7_message`` can't be parsed at all, hl7apy's own exception text may embed the raw
    offending value, so a static PII-safe ``Hl7MessageValidationError`` is raised (and only the
    exception class name is logged) rather than silently passing validation or exposing raw values.

    Raises:
        Hl7MessageValidationError: on parse failure or any error-level violation reported by
            hl7apy's ``validate()`` pass; the message is PII-safe and never includes raw field
            values.
    """
    try:
        message = parse_message(er7_message, validation_level=validation_level, find_groups=True)
    except (HL7apyException, ValueError) as error:
        logger.error("HL7 message failed validation during parsing (%s)", type(error).__name__)
        raise Hl7MessageValidationError("HL7 message could not be parsed for validation") from None

    errors, warnings = _collect_hl7apy_validation_results(message)

    for warning_text in warnings:
        logger.warning("HL7 message validation warning: %s", warning_text)
        if on_warning is not None:
            on_warning(warning_text)

    if errors:
        for error_text in errors:
            logger.error("HL7 message failed validation: %s", error_text)
        raise Hl7MessageValidationError("\n".join(errors))

    logger.info("HL7 message passed hl7apy validation (validation_level=%s)", validation_level)
