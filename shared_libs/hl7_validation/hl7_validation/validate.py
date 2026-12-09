import logging
from dataclasses import dataclass
from functools import lru_cache
from typing import Iterable, Optional, Tuple

import xmlschema
from hl7apy.core import Message

from .constants import PARSE_ERROR_MSG
from .convert import (
    HL7_XML_NAMESPACE,
    _compute_structure_requirements,
    _load_schema_maps,
    er7_to_hl7v2xml,
)
from .schemas import (
    get_schema_xsd_path_for,
    get_schema_xsd_path_for_structure,
    list_structure_schemas_for_group,
)
from .utils.message_utils import (
    extract_message_structure,
    extract_message_trigger,
    extract_message_type,
    get_message_field_value,
    parse_er7_message,
)
from .validation_result import ValidationResult

logger = logging.getLogger(__name__)

_DEFAULT_TRIGGER_MAPPING: dict[tuple[str, str], str] = {
    ("ADT", "A28"): "ADT_A05",
    ("ADT", "A31"): "ADT_A05",
    ("ADT", "A40"): "ADT_A39",
}


@dataclass
class XmlValidationError(Exception):
    message: str

    def __str__(self) -> str:
        return self.message


@lru_cache(maxsize=16)
def _get_compiled_schema(xsd_path: str) -> xmlschema.XMLSchema:
    return xmlschema.XMLSchema(xsd_path)


def warmup_xsd_schema(xsd_path: str, structure_id: Optional[str] = None) -> None:
    """Eagerly compile and prime a single XSD schema (and optional HL7 ER7->XML caches).

    ``xmlschema.XMLSchema`` performs two lazy initialization steps: compiling the schema itself,
    and priming per-schema validation state on the first ``iter_errors()`` call. Running a
    throwaway ``iter_errors()`` pass against a minimal root element ensures the first real
    message does not pay either cold-start penalty.
    """
    if structure_id:
        _load_schema_maps(xsd_path)
        _compute_structure_requirements(xsd_path, structure_id)

    schema = _get_compiled_schema(xsd_path)

    probe_xml: Optional[str] = None
    if structure_id:
        probe_xml = f'<{structure_id} xmlns="{HL7_XML_NAMESPACE}"/>'
    elif schema.elements:
        root_name = next(iter(schema.elements))
        target_ns = getattr(schema, "target_namespace", "") or ""
        probe_xml = f'<{root_name} xmlns="{target_ns}"/>' if target_ns else f"<{root_name}/>"

    if probe_xml is not None:
        try:
            list(schema.iter_errors(probe_xml))
        except Exception as exc:
            logger.debug("Schema warm-up probe raised while priming '%s': %s", xsd_path, exc)


def warmup_flow_schemas(flow_name: str, structures: Optional[Iterable[str]] = None) -> list[str]:
    """Eagerly compile and prime bundled message-structure XSD schemas for ``flow_name``.

    Args:
        flow_name: Flow identifier (e.g. ``"wds"``, ``"phw"``, ``"mpi"``). Flows with no
            bundled schema directory are a safe no-op returning ``[]``.
        structures: Optional subset of structure IDs (e.g. ``["ADT_A05"]``) to warm up.
            When omitted, every message-structure schema in the flow directory is warmed up.

    Returns:
        Sorted list of structure IDs that were warmed up.
    """
    available = list_structure_schemas_for_group(flow_name)
    if not available:
        logger.debug("No bundled structure schemas found for flow '%s' — skipping schema warm-up.", flow_name)
        return []

    if structures is not None:
        requested = sorted({s.strip() for s in structures if s and s.strip()})
        target_structures: list[str] = []
        for structure_id in requested:
            if structure_id in available:
                target_structures.append(structure_id)
            else:
                logger.warning(
                    "Requested structure '%s' not found in schema group '%s' during warm-up (available: %s).",
                    structure_id,
                    flow_name,
                    ", ".join(sorted(available.keys())),
                )
    else:
        target_structures = sorted(available.keys())

    warmed: list[str] = []
    for structure_id in target_structures:
        try:
            xsd_path = get_schema_xsd_path_for(flow_name, structure_id)
            warmup_xsd_schema(xsd_path, structure_id=structure_id)
            warmed.append(structure_id)
        except Exception as exc:
            logger.warning(
                "Failed to warm up XSD schema '%s' for flow '%s' (will load lazily): %s",
                structure_id,
                flow_name,
                exc,
            )

    return warmed


def _format_schema_validation_error(
    error: "xmlschema.validators.exceptions.XMLSchemaValidationError",  # type: ignore[name-defined]
) -> str:
    """Build a PII-safe message from an xmlschema validation error.

    ``str(error)`` embeds an ``Instance:`` block containing the full XML document
    being validated, which for HL7 messages includes patient identifiable
    information (PII). That string is propagated into application logs, so it must
    never be used. We surface only the schema-level ``reason`` and the structural
    XPath (``path``) of the offending node — neither contains field values.
    """
    reason = getattr(error, "reason", None)
    path = getattr(error, "path", None)
    parts: list[str] = []
    if reason:
        parts.append(str(reason))
    if path:
        parts.append(f"(path: {path})")
    return " ".join(parts) if parts else "XML schema validation failed"


def validate_xml(xml_string: str, xsd_path: str) -> None:
    schema = _get_compiled_schema(xsd_path)
    errors = list(schema.iter_errors(xml_string))
    if errors:
        raise XmlValidationError("\n".join(_format_schema_validation_error(e) for e in errors))


def validate_er7_with_flow_schema(
    er7_string: str,
    flow_name: str,
    trigger_mapping: Optional[dict[tuple[str, str], str]] = None,
) -> None:
    try:
        msg = parse_er7_message(er7_string, find_groups=False)
    except Exception:
        raise XmlValidationError(PARSE_ERROR_MSG)

    _validate_flow_schema_logic(msg, er7_string, flow_name, trigger_mapping)


def validate_parsed_message_with_flow_schema(
    msg: Message,
    er7_string: str,
    flow_name: str,
    trigger_mapping: Optional[dict[tuple[str, str], str]] = None,
) -> None:
    """
    Validate already-parsed HL7 message against flow-specific XSD schema.

    Optimized version that accepts pre-parsed message to avoid redundant parsing.

    Args:
        msg: Already parsed HL7 message object
        er7_string: Original ER7 string (needed for XML conversion)
        flow_name: Flow identifier for schema selection
        trigger_mapping: Optional mapping of (message_type, trigger) to structure_id.
            If None, uses default mapping.

    Raises:
        XmlValidationError: If validation fails
    """
    _validate_flow_schema_logic(msg, er7_string, flow_name, trigger_mapping)


def _validate_flow_schema_logic(
    msg: Message,
    er7_string: str,
    flow_name: str,
    trigger_mapping: Optional[dict[tuple[str, str], str]] = None,
) -> None:
    structure_id, override_structure, _, _ = _resolve_structure_info(msg, trigger_mapping)

    xsd_path = get_schema_xsd_path_for(flow_name, structure_id)
    xml_string = er7_to_hl7v2xml(
        er7_string, structure_xsd_path=xsd_path, override_structure_id=override_structure, parsed_message=msg
    )
    validate_xml(xml_string, xsd_path)


def _resolve_structure_info(
    msg: Message,
    trigger_mapping: Optional[dict[tuple[str, str], str]] = None,
) -> Tuple[str, Optional[str], str, str]:
    """
    Extract and resolve structure information from parsed message.

    Args:
        msg: Parsed HL7 message object
        trigger_mapping: Optional mapping of (message_type, trigger) to structure_id.
            If None, uses default mapping.

    Returns:
        Tuple of (structure_id, override_structure, message_type, trigger_event)
    """
    if trigger_mapping is None:
        trigger_mapping = _DEFAULT_TRIGGER_MAPPING

    structure = extract_message_structure(msg)
    trigger = extract_message_trigger(msg)
    msg_type = extract_message_type(msg)

    if structure:
        structure_id = structure
        override_structure = None
    elif trigger:
        if msg_type:
            structure_id = trigger_mapping.get((msg_type, trigger), f"{msg_type}_{trigger}")
        else:
            structure_id = trigger
        override_structure = structure_id
    else:
        raise XmlValidationError("Unable to determine structure or trigger from ER7 message")

    return structure_id, override_structure, msg_type, trigger


def _extract_message_control_id(msg: Message) -> Optional[str]:
    """Extract MSH-10 message control ID from parsed message."""
    return get_message_field_value(msg, "msh.msh_10")


def validate_and_convert_er7_with_flow_schema(
    er7_string: str,
    flow_name: str,
    trigger_mapping: Optional[dict[tuple[str, str], str]] = None,
) -> ValidationResult:
    """
    Validate ER7 message against flow-specific XSD schema and return the XML.

    This function validates the message and returns both the validation status
    and the generated XML, allowing the XML to be stored in a database without
    requiring a separate conversion step.

    Args:
        er7_string: The HL7 message in ER7 format
        flow_name: Flow identifier for schema selection
        trigger_mapping: Optional mapping of (message_type, trigger) to structure_id.
            If None, uses default mapping.

    Returns:
        ValidationResult containing the generated XML and validation status

    Raises:
        XmlValidationError: If parsing fails (not schema validation - that's captured in result)
    """
    try:
        msg = parse_er7_message(er7_string, find_groups=False)
    except Exception:
        raise XmlValidationError(PARSE_ERROR_MSG)

    return validate_and_convert_parsed_message_with_flow_schema(msg, er7_string, flow_name, trigger_mapping)


def validate_and_convert_parsed_message_with_flow_schema(
    msg: Message,
    er7_string: str,
    flow_name: str,
    trigger_mapping: Optional[dict[tuple[str, str], str]] = None,
) -> ValidationResult:
    """
    Validate pre-parsed HL7 message against flow-specific XSD schema and return XML.

    Optimized version that accepts pre-parsed message to avoid redundant parsing.
    Returns both the validation status and the generated XML for database storage.

    Args:
        msg: Already parsed HL7 message object
        er7_string: Original ER7 string (needed for XML conversion)
        flow_name: Flow identifier for schema selection
        trigger_mapping: Optional mapping of (message_type, trigger) to structure_id.
            If None, uses default mapping.

    Returns:
        ValidationResult containing the generated XML and validation status
    """
    structure_id, override_structure, msg_type, trigger = _resolve_structure_info(msg, trigger_mapping)
    message_control_id = _extract_message_control_id(msg)

    xsd_path = get_schema_xsd_path_for(flow_name, structure_id)
    xml_string = er7_to_hl7v2xml(
        er7_string, structure_xsd_path=xsd_path, override_structure_id=override_structure, parsed_message=msg
    )

    try:
        validate_xml(xml_string, xsd_path)
        return ValidationResult(
            xml_string=xml_string,
            structure_id=structure_id,
            message_type=msg_type,
            trigger_event=trigger,
            message_control_id=message_control_id,
            is_valid=True,
            error_message=None,
        )
    except XmlValidationError as e:
        return ValidationResult(
            xml_string=xml_string,
            structure_id=structure_id,
            message_type=msg_type,
            trigger_event=trigger,
            message_control_id=message_control_id,
            is_valid=False,
            error_message=str(e),
        )


def convert_er7_to_xml_with_flow_schema(
    er7_string: str,
    flow_name: str,
    trigger_mapping: Optional[dict[tuple[str, str], str]] = None,
) -> str:
    """
    Convert ER7 message to XML using flow-specific schema without validation.

    Use this when you only need the XML conversion without schema validation,
    for example when validation was already performed separately.

    Args:
        er7_string: The HL7 message in ER7 format
        flow_name: Flow identifier for schema selection
        trigger_mapping: Optional mapping of (message_type, trigger) to structure_id.
            If None, uses default mapping.

    Returns:
        The HL7v2 XML string representation of the message

    Raises:
        XmlValidationError: If parsing or structure resolution fails
    """
    try:
        msg = parse_er7_message(er7_string, find_groups=False)
    except Exception:
        raise XmlValidationError(PARSE_ERROR_MSG)

    structure_id, override_structure, _, _ = _resolve_structure_info(msg, trigger_mapping)
    xsd_path = get_schema_xsd_path_for(flow_name, structure_id)

    return er7_to_hl7v2xml(
        er7_string, structure_xsd_path=xsd_path, override_structure_id=override_structure, parsed_message=msg
    )


def validate_and_convert_parsed_message_with_structure_schema(
    msg: Message,
    er7_string: str,
    schema_dir_name: str,
    schema_file_name: str,
) -> ValidationResult:
    """
    Validate a pre-parsed HL7 message against a schema selected by message structure and HL7
    version alone, instead of by "flow".

    Some message structures (e.g. RISP's ``ORU_R01``/``OMG_O19``) are shared across multiple
    source systems/flows at a single HL7 version. Rather than duplicating the same XSD under a
    separate directory per flow (see ``validate_and_convert_parsed_message_with_flow_schema``),
    callers that only need to validate/convert by structure + version look the schema up directly
    under ``hl7_validation/resources/{schema_dir_name}/{schema_file_name}.xsd`` — e.g.
    ``schema_dir_name="ORU_R01"``, ``schema_file_name="ORU_R01_2_5_1"``.

    Args:
        msg: Already parsed HL7 message object
        er7_string: Original ER7 string (needed for XML conversion)
        schema_dir_name: Directory under ``hl7_validation/resources`` containing the schema
            (typically the bare message structure, e.g. ``"ORU_R01"``)
        schema_file_name: XSD file stem (without ``.xsd``) to validate against, e.g.
            ``"ORU_R01_2_5_1"``

    Returns:
        ValidationResult containing the generated XML and validation status
    """
    structure_id, override_structure, msg_type, trigger = _resolve_structure_info(msg)
    message_control_id = _extract_message_control_id(msg)

    xsd_path = get_schema_xsd_path_for_structure(schema_dir_name, schema_file_name)
    xml_string = er7_to_hl7v2xml(
        er7_string, structure_xsd_path=xsd_path, override_structure_id=override_structure, parsed_message=msg
    )

    try:
        validate_xml(xml_string, xsd_path)
        return ValidationResult(
            xml_string=xml_string,
            structure_id=structure_id,
            message_type=msg_type,
            trigger_event=trigger,
            message_control_id=message_control_id,
            is_valid=True,
            error_message=None,
        )
    except XmlValidationError as e:
        return ValidationResult(
            xml_string=xml_string,
            structure_id=structure_id,
            message_type=msg_type,
            trigger_event=trigger,
            message_control_id=message_control_id,
            is_valid=False,
            error_message=str(e),
        )
