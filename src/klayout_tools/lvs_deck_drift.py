"""Curated-deck drift alone in a ``klt lvs --check`` result (issue #11456).

The key describes the hash checks that ran. To verify the verdict with
the installed extraction deck, rerun LVS for an inline ``layout.file``.
For a pre-extracted ``layout.netlist``, run ``klt extract`` on the source
layout and compare the new netlist against the same reference.
"""

from __future__ import annotations

from typing import Any

from .deck_hash_assertion import EXPECTED_FORM

#: The ``checks[]`` fields compared against an installed curated deck rather
#: than a file the report names. The runset hash is an input check.
CURATED_DECK_CHECK_FIELDS = frozenset(
    {"provenance.deck.content_hash", "provenance.extraction_deck.content_hash"}
)


def _is_deck_hash(value: Any) -> bool:
    return isinstance(value, str) and EXPECTED_FORM.fullmatch(value) is not None


def mark_deck_only_drift(result: dict[str, Any]) -> dict[str, Any]:
    """Add the flag when every failing check compared two valid deck hashes.

    A failing hash comparison already establishes that the two values differ.
    Waived inputs appear under ``skipped`` and are outside this classification.
    """
    deck_drifted = False
    for check in result["checks"]:
        if check["match"]:
            continue
        if (
            check["field"] not in CURATED_DECK_CHECK_FIELDS
            or not _is_deck_hash(check["expected"])
            or not _is_deck_hash(check["actual"])
        ):
            return result
        deck_drifted = True
    if deck_drifted:
        result["deck_only_drift"] = True
    return result
