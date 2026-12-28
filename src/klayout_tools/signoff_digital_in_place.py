"""The manifest side of ``require_digital_in_place`` (issues #10244, #10301):
how ``klt signoff`` reads the opt-in off an evidence entry, where it refuses
to read it at all, and what it says beside a refusal.

The opt-in makes a cited ``klt pex`` report's ``digital_in_place`` block
load-bearing for T1 item 7 (:mod:`.signoff_pex_disclosure` checks the block
itself). Issue #10301 closed three ways an entry could grade ``met`` without
the coupled claim being the one the manifest meant:

- **The cell.** ``klt pex --digital-in-place`` accepts any cell placed under
  the extracted top, the analog cell included, and the grader had nothing to
  hold it to. An entry may now name the digital cell it expects --
  ``digital_in_place_cell`` -- and a report declaring another one is
  ``digital_not_in_place`` (:func:`digital_in_place_options`,
  :func:`digital_in_place_detail`). ``partition_boundary`` is free text and
  is not parsed for it.
- **The block kind.** The claim is the analog partition re-verified with the
  digital *partition* in place. On an ``analog`` or ``digital`` block there
  is no such partition, so an item-7 entry that sets the opt-in there is
  ``invalid_evidence`` (:func:`misplaced_digital_in_place_problem`).
- **The cards.** A quoted switching card that provably never switches is
  refused in :mod:`.signoff_pex_disclosure`, beside the other block checks.

Split from :mod:`.signoff_pex_disclosure` for its size-ratchet ceiling; that
module imports nothing from this one.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from .signoff_pex_disclosure import (
    DIGITAL_IN_PLACE_CELL_OPTION,
    DIGITAL_IN_PLACE_OPTION,
    HINT_DIGITAL_IN_PLACE,
    digital_in_place_block,
)

#: The one T1 item the opt-in is graded on.
DIGITAL_IN_PLACE_ITEM_ID = 7


def digital_in_place_options(raw: Mapping[str, Any]) -> dict[str, Any] | None:
    """The opt-in's two evidence-entry keys, normalized --
    ``{require_digital_in_place, digital_in_place_cell}`` -- or ``None``
    when either is malformed, which makes the entry ``invalid_evidence``.

    ``require_digital_in_place`` is a real ``bool`` (``False`` when absent).
    ``digital_in_place_cell`` (issue #10301) is ``None`` when absent, else a
    non-blank string, stripped as ``klt pex`` strips its own declaration.
    Naming the cell is optional: ``true`` alone accepts any declared cell,
    as it did before the key existed. The name qualifies the opt-in, so one
    without ``require_digital_in_place: true`` beside it is malformed too: a
    requirement must never fail open, and a cell name on an entry that
    requires nothing would.
    """
    required = raw.get(DIGITAL_IN_PLACE_OPTION, False)
    if not isinstance(required, bool):
        return None
    cell = None
    if DIGITAL_IN_PLACE_CELL_OPTION in raw:
        cell = raw[DIGITAL_IN_PLACE_CELL_OPTION]
        if not (required and isinstance(cell, str) and cell.strip()):
            return None
        cell = cell.strip()
    return {DIGITAL_IN_PLACE_OPTION: required, DIGITAL_IN_PLACE_CELL_OPTION: cell}


def misplaced_digital_in_place_problem(
    item_id: int, raw: Any, partition: str | None
) -> str | None:
    """The ``invalid_evidence`` problem of an item-7 entry that sets
    ``require_digital_in_place`` on a block that is not ``mixed-signal``
    (issue #10301), or ``None``.

    ``partition`` is the row's rendered partition, ``None`` outside a
    ``mixed-signal`` manifest. An ``analog`` or ``digital`` block declares
    no digital partition, so the entry asks for a claim its own manifest
    says does not exist; before #10301 it was graded as if it did. Decided
    for every entry shape -- a lone citation or a per-cell list -- before
    any member is resolved, so a command-backed entry is never run for it.
    Any other item still ignores the key, and a non-boolean value keeps its
    own ``invalid_evidence``.
    """
    if item_id != DIGITAL_IN_PLACE_ITEM_ID or partition is not None:
        return None
    if not _opts_in(raw):
        return None
    return (
        f"'{DIGITAL_IN_PLACE_OPTION}' needs a 'mixed-signal' block: this "
        "manifest's kind declares no digital partition to be in place"
    )


def _opts_in(raw: Any) -> bool:
    """Whether an entry, or any citation nested in its lists, opts in."""
    if isinstance(raw, list):
        return any(_opts_in(part) for part in raw)
    return isinstance(raw, Mapping) and raw.get(DIGITAL_IN_PLACE_OPTION) is True


def digital_in_place_detail(
    spec: Mapping[str, Any], envelope: Mapping[str, Any]
) -> dict[str, Any]:
    """``detail`` beside a ``digital_not_in_place`` refusal: the remedy as
    ``hint``, and -- when the report is a well-formed coupled run of another
    cell than the entry names (issue #10301) -- ``expected_cell`` and
    ``reported_cell``, with the hint naming the cell to declare.

    Every other cause keeps the one generic hint: no block, or a block that
    fails a field check, is not a report this function can say more about.
    """
    expected = spec.get(DIGITAL_IN_PLACE_CELL_OPTION)
    block = digital_in_place_block(envelope)
    if expected is None or block is None or block["cell"] == expected:
        return {"hint": HINT_DIGITAL_IN_PLACE}
    return {
        "hint": (
            f"cite a `klt pex` run that declared --digital-in-place {expected} "
            f"(this report declared {block['cell']}), or correct "
            f"{DIGITAL_IN_PLACE_CELL_OPTION} on this entry"
        ),
        "expected_cell": expected,
        "reported_cell": block["cell"],
    }
