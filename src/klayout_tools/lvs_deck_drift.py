"""Curated-deck drift alone in a ``klt lvs --check`` result (issue #11456).

The key describes the hash checks that ran. To verify the verdict with
the installed extraction deck, rerun LVS for an inline ``layout.file``.
For a pre-extracted ``layout.netlist``, run ``klt extract`` on the source
layout and compare the new netlist against the same reference.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from .deck_hash_assertion import EXPECTED_FORM
from .lvs_runset import RUNSET_ENGINE


def _is_deck_hash(value: Any) -> bool:
    return isinstance(value, str) and EXPECTED_FORM.fullmatch(value) is not None


def mark_deck_only_drift(
    result: dict[str, Any], committed: Mapping[str, Any]
) -> dict[str, Any]:
    """Add the flag when every failing check compared two valid deck hashes.

    A failing hash comparison already establishes that the two values differ.
    Waived inputs appear under ``skipped`` and are outside this classification.
    """
    if committed.get("engine") == RUNSET_ENGINE:
        return result
    curated_fields = {"provenance.extraction_deck.content_hash"}
    # A deck_file report uses the layout deck row for the user's file digest.
    if committed.get("deck_file") is None:
        curated_fields.add("provenance.deck.content_hash")

    deck_drifted = False
    for check in result["checks"]:
        if check["match"]:
            continue
        if (
            check["field"] not in curated_fields
            or not _is_deck_hash(check["expected"])
            or not _is_deck_hash(check["actual"])
        ):
            return result
        deck_drifted = True
    if deck_drifted:
        result["deck_only_drift"] = True
    return result
