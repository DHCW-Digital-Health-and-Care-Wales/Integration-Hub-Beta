"""
Shared helpers for parsing Flask ``request.form`` data.

Extracted from the near-identical ``_int`` closures previously duplicated in
``alarm_config_page``, ``alarm2_config_page`` and ``alarm3_config_page`` in
``dashboard/app.py``.
"""

from __future__ import annotations

from werkzeug.datastructures import ImmutableMultiDict


def parse_int_form_field(
    form: ImmutableMultiDict,
    field: str,
    default: int,
    minimum: int = 1,
    maximum: int | None = None,
) -> int:
    """Parse an integer field from a submitted form, clamped to ``[minimum, maximum]``.

    If the field is missing, returns ``default`` clamped to the bounds.
    If the value is present but not a valid integer, returns ``default``.
    """
    try:
        value = max(minimum, int(form.get(field, default)))
        if maximum is not None:
            value = min(maximum, value)
        return value
    except (ValueError, TypeError):
        return default
