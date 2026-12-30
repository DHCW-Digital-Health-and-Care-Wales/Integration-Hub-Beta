"""Guard test preventing new duplicate XSD files under hl7_validation/resources/.

Normalises CRLF to LF before hashing so line-ending-only copies cannot slip past.
Existing known duplicates are explicitly allow-listed and may only shrink as flows
converge onto shared_libs/hl7_message_processor.
"""

from __future__ import annotations

import hashlib
import unittest
from pathlib import Path

RESOURCES_ROOT = Path(__file__).resolve().parent.parent / "hl7_validation" / "resources"

# Known legacy duplicates (LF-normalised) that remain until Phase 3 schema convergence.
# Do NOT add new entries here — alias the flow or converge onto hl7_message_processor instead.
ALLOWED_DUPLICATE_SETS: frozenset[frozenset[str]] = frozenset(
    {
        frozenset({"phw/2_5_fields.xsd", "wds/2_5_fields.xsd"}),
        frozenset({"phw/2_5_segments.xsd", "wds/2_5_segments.xsd"}),
        frozenset({"phw/2_5_types.xsd", "wds/2_5_types.xsd"}),
        frozenset({"phw/ADT_A39.xsd", "wds/ADT_A39.xsd"}),
    }
)


class TestNoDuplicateXsds(unittest.TestCase):
    def test_no_unexpected_duplicate_xsd_files(self) -> None:
        by_hash: dict[str, set[str]] = {}
        for xsd_path in sorted(RESOURCES_ROOT.rglob("*.xsd")):
            normalised = xsd_path.read_bytes().replace(b"\r\n", b"\n")
            digest = hashlib.sha256(normalised).hexdigest()
            rel = xsd_path.relative_to(RESOURCES_ROOT).as_posix()
            by_hash.setdefault(digest, set()).add(rel)

        actual_duplicates = {frozenset(paths) for paths in by_hash.values() if len(paths) > 1}
        unexpected = actual_duplicates - ALLOWED_DUPLICATE_SETS
        stale = ALLOWED_DUPLICATE_SETS - actual_duplicates

        self.assertEqual(
            unexpected,
            set(),
            f"Unexpected duplicate XSD files found under {RESOURCES_ROOT}: {sorted(map(sorted, unexpected))}. "
            "Reuse an existing schema via _FLOW_ALIASES or hl7_message_processor instead of copying XSDs.",
        )
        self.assertEqual(
            stale,
            set(),
            f"Stale entries in ALLOWED_DUPLICATE_SETS (please remove them): {sorted(map(sorted, stale))}",
        )


if __name__ == "__main__":
    unittest.main()
