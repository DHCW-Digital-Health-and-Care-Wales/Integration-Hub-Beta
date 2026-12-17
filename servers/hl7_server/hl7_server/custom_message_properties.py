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


def _build_mpi_like_properties(msg: Message) -> dict[str, str]:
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


def build_mpi_properties(msg: Message) -> dict[str, str]:
    return _build_mpi_like_properties(msg)


def build_wds_properties(msg: Message) -> dict[str, str]:
    return _build_mpi_like_properties(msg)


def build_mosaiq_properties(msg: Message) -> dict[str, str]:
    """Mosaiq only needs SendingApplication (MSH.3) and TriggerEvent (MSH.9.2);
    generic_handler skips build_routing_properties for this flow so these aren't merged with it."""
    return {
        "SendingApplication": get_hl7_field_value(msg, "msh.msh_3"),
        "TriggerEvent": get_hl7_field_value(msg, "msh.msh_9.msh_9_2"),
    }


def build_pims_properties(msg: Message) -> dict[str, str]:
    # The PIMS topic subscriptions filter on SourceSystem (set for all flows) and MessageType only.
    return {"MessageType": get_hl7_field_value(msg, "msh.msh_9.msh_9_2")}


def build_routing_properties(msg: Message) -> dict[str, str]:
    """Routing properties applied to every flow so Service Bus subscription filters can use them
    without each flow needing its own builder. Flow-specific builders may add or override values."""
    return {
        "SendingApplication": get_hl7_field_value(msg, "msh.msh_3"),
        "TriggerEvent": get_hl7_field_value(msg, "msh.msh_9.msh_9_2"),
        "MessageType": get_hl7_field_value(msg, "msh.msh_9.msh_9_2"),
        "UpdateSources": _pipe_wrap(get_cx_4_hd_1_segment_codes_from_pid_field(msg, "pid_2")),
        "AssigningAuthorities": _pipe_wrap(get_cx_4_hd_1_segment_codes_from_pid_field(msg, "pid_3")),
    }


FLOW_PROPERTY_BUILDERS: dict[str, FlowPropertyBuilder] = {
    "mpi": build_mpi_properties,
    "wds": build_wds_properties,
    "mosaiq": build_mosaiq_properties,
    "pims": build_pims_properties,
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


