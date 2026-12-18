import uuid
from collections.abc import Callable
from datetime import datetime, timezone

from field_utils_lib import get_cx_4_hd_1_segment_codes_from_pid_field, get_hl7_field_value
from hl7apy.core import Message
from message_bus_lib.metadata_utils import (
    CORRELATION_ID_KEY,
    MESSAGE_RECEIVED_AT_KEY,
    SOURCE_SYSTEM_KEY,
    WORKFLOW_ID_KEY,
)

from rest_server.hl7.custom_validation.risp_validation import resolve_structure

FlowPropertyBuilder = Callable[[Message], dict[str, str]]

_HL7_NULL = '""'
_RESURRECTED_SENTINEL = "RESURREC"


def build_common_properties(workflow_id: str, msg_sending_app: str | None) -> dict[str, str]:
    return {
        MESSAGE_RECEIVED_AT_KEY: datetime.now(timezone.utc).isoformat(),
        CORRELATION_ID_KEY: str(uuid.uuid4()),
        WORKFLOW_ID_KEY: workflow_id,
        SOURCE_SYSTEM_KEY: msg_sending_app if msg_sending_app else "",
    }


def _normalise_date_death(value: str) -> str:
    """Strip whitespace and treat HL7 null ('""') or 'RESURREC' (any case) as empty."""
    cleaned = value.strip()
    if not cleaned or cleaned == _HL7_NULL or cleaned.upper() == _RESURRECTED_SENTINEL:
        return ""
    return cleaned


def _normalise_reason_death(value: str) -> str:
    """Strip whitespace and treat HL7 null ('""') as empty."""
    cleaned = value.strip()
    if not cleaned or cleaned == _HL7_NULL:
        return ""
    return cleaned


def build_mpi_properties(msg: Message) -> dict[str, str]:
    pid2_codes = get_cx_4_hd_1_segment_codes_from_pid_field(msg, "pid_2")
    update_sources = _pipe_wrap(pid2_codes)

    pid3_codes = get_cx_4_hd_1_segment_codes_from_pid_field(msg, "pid_3")
    assigning_authorities = _pipe_wrap(pid3_codes)

    return {
        "MessageType": get_hl7_field_value(msg, "msh.msh_9.msh_9_2"),
        "UpdateSources": update_sources,
        "AssigningAuthorities": assigning_authorities,
        "DateDeath": _normalise_date_death(get_hl7_field_value(msg, "pid.pid_29.ts_1")),
        "ReasonDeath": _normalise_reason_death(get_hl7_field_value(msg, "pid.pid_30")),
    }


def build_risp_properties(msg: Message) -> dict[str, str]:
    """RISP flow properties: exposes the HL7 trigger event and structure.

    Every RISP-sourced message always carries a value in MSH.9.2 (validated up-front by
    ``risp_validation.validate_risp_message``/``resolve_trigger`` before routing), so this is a
    reliable, low-risk mechanical copy of an already-present field - not a new data dependency.
    Combined with ``SourceSystem`` (MSH.3, already set by ``build_common_properties``), this lets
    Service Bus subscriptions filter RISP's topic(s) by trigger event and source application.
    """
    return {
        "MessageType": get_hl7_field_value(msg, "msh.msh_9.msh_9_2"),
        "MessageStructure": resolve_structure(msg),
    }


FLOW_PROPERTY_BUILDERS: dict[str, FlowPropertyBuilder] = {
    "mpi": build_mpi_properties,
    "risp": build_risp_properties,
}


def _pipe_wrap(values: list[str]) -> str:
    """
    Wrap a list of string values with pipe delimiters.
    Returns an empty string if the input list is empty.
    The leading and trailing pipes ensure SQL LIKE queries of the
    form "column LIKE '%|108|%'" match
    exact tokens and never partially match a code that is a
    substring of another (e.g. "|10|" cannot match inside "|108|").
    Examples:
        >>> _pipe_wrap(["252", "109"])
        "|252|109|"
        >>> _pipe_wrap([])
        ""
    """
    return f"|{'|'.join(values)}|" if values else ""
