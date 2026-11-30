"""Apply one or more IterationSpecs to a message's content for a given send index."""
from __future__ import annotations

import random
import uuid
from datetime import datetime, timezone

from ultra7.models import IterationSpec
from ultra7.nhs_number import generate_nhs_number


def _generate_uuid(rng: random.Random | None = None) -> str:
    if rng is not None:
        return str(uuid.UUID(int=rng.getrandbits(128), version=4))
    return str(uuid.uuid4())


def apply_iteration(
    content: str,
    spec: IterationSpec,
    iteration_index: int,
    rng: random.Random | None = None,
) -> str:
    """Return `content` with the highlighted substring recomputed for this send.

    `iteration_index` is 0-based (0 = first send). Falls back to leaving the
    original substring untouched if the range is out of bounds or unparsable.
    When `spec.sync_identical` is True, every exact occurrence of the marked
    substring in `content` is updated with the same generated value (essential
    for FHIR `urn:uuid:...` references that share a resource ID).
    """
    if not (0 <= spec.start < spec.end <= len(content)):
        return content

    original = content[spec.start : spec.end]
    replacement = _compute_value(original, spec, iteration_index, rng=rng)
    if spec.sync_identical and original and replacement != original:
        return content.replace(original, replacement)
    return content[: spec.start] + replacement + content[spec.end :]


def apply_iterations(
    content: str,
    specs: list[IterationSpec],
    iteration_index: int,
    rng: random.Random | None = None,
) -> str:
    """Apply multiple non-overlapping IterationSpecs safely (from right to left)."""
    if not specs:
        return content

    # First apply non-synced spans right-to-left (preserving offsets), then synced replacements
    # using the original substrings extracted from the unmodified source content.
    synced_pairs: list[tuple[str, str]] = []
    regular_specs: list[IterationSpec] = []
    for spec in specs:
        if not (0 <= spec.start < spec.end <= len(content)):
            continue
        if spec.sync_identical:
            orig = content[spec.start : spec.end]
            repl = _compute_value(orig, spec, iteration_index, rng=rng)
            if orig and repl != orig:
                synced_pairs.append((orig, repl))
        else:
            regular_specs.append(spec)

    result = content
    for spec in sorted(regular_specs, key=lambda s: s.start, reverse=True):
        result = apply_iteration(result, spec, iteration_index, rng=rng)
    for orig, repl in synced_pairs:
        result = result.replace(orig, repl)
    return result


def _compute_value(
    original: str,
    spec: IterationSpec,
    iteration_index: int,
    rng: random.Random | None = None,
) -> str:
    if spec.mode == "increment":
        try:
            base = int(original)
        except ValueError:
            return original
        value = base + spec.step * iteration_index
        width = spec.pad_width or len(original)
        return str(value).zfill(width) if value >= 0 else str(value)

    if spec.mode == "list":
        if not spec.values:
            return original
        return spec.values[iteration_index % len(spec.values)]

    if spec.mode == "timestamp":
        try:
            if spec.timestamp_format.endswith("Z"):
                return datetime.now(timezone.utc).strftime(spec.timestamp_format)
            return datetime.now().strftime(spec.timestamp_format)
        except ValueError:
            return original

    if spec.mode == "nhs_number":
        return generate_nhs_number(rng=rng, spaced=" " in original)

    if spec.mode == "uuid":
        return _generate_uuid(rng=rng)

    return original
