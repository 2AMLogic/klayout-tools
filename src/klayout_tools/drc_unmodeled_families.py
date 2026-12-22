"""Skipped-work records for unmodeled rule families that govern geometry a
curated run checked (issue #10032).

:func:`unmodeled_family_skips` turns each family a deck declares in
:mod:`klayout_tools.decks.unmodeled_families` into one common-coverage
``skipped`` record when its marker layer overlaps, inside a checked top
cell, with a context layer that a rule in ``rules_checked`` measured. The
record makes the run :data:`~klayout_tools.coverage.RESULT_PARTIAL` through
the existing rollup, so a zero-finding sky130 run over thick-oxide or MiM
geometry reports ``clean_partial`` (exit 0) rather than an unconditional
``clean``.

Three gates keep the verdict scoped to what the run can vouch for:

- the marker layer is in the checked hierarchy's layer table (``--top``
  removes every other top cell's layers before this runs);
- at least one context layer was *measured* by a checked rule, not merely
  drawn -- a ``--rules`` subset that never looked at the context says
  nothing about the family;
- the marker overlaps such a layer with positive area in a top cell;
  boundary-only contact does not establish a device domain.

Findings are untouched and keep their precedence: the records join the
``skipped`` list only, and :func:`~klayout_tools.coverage.coverage_rollup`
decides a failing run as ``violations`` before coverage is consulted.
"""

from __future__ import annotations

from typing import Any

from .coverage_work import work_id
from .decks.unmodeled_families import (
    UNMODELED_FAMILY_WORK_DOMAIN,
    UnmodeledFamily,
    get_unmodeled_families,
)

#: The curated engine's ``coverage.skipped[].reason`` (issue #10032): a
#: family of foundry rules the deck does not transcribe governs geometry a
#: checked rule measured. Requested work that did not run, so it makes the
#: run ``clean_partial`` like any other skip -- unlike the deck-static
#: ``coverage.unmodeled_rules`` list, which is disclosed on every report and
#: never changes the verdict on its own.
SKIP_REASON_UNMODELED_RULE_FAMILY = "unmodeled_rule_family"


def _marker_interacts_in_cell(
    layout: Any,
    cell: Any,
    marker_index: int,
    unscoped_layers: set[tuple[int, int]],
    *,
    require_overlap: bool = False,
) -> bool:
    """Whether the marker interacts with any context layer in ``cell``.

    The family gate requires positive-area overlap; the voltage-domain
    advisory uses interaction including boundary contact.
    """
    import klayout.db as kdb

    marker_region = kdb.Region(cell.begin_shapes_rec(marker_index))
    if marker_region.is_empty():
        return False
    for checked_layer in sorted(unscoped_layers):
        checked_index = layout.find_layer(*checked_layer)
        if checked_index is None:
            continue
        checked_region = kdb.Region(cell.begin_shapes_rec(checked_index))
        matched = (
            marker_region.overlapping(checked_region)
            if require_overlap
            else marker_region.interacting(checked_region)
        )
        if not matched.is_empty():
            return True
    return False


def unmodeled_family_skips(
    setup: Any, checked_layers: set[tuple[int, int]]
) -> list[dict[str, Any]]:
    """One skipped record per unmodeled family applicable to ``setup``'s run.

    ``checked_layers`` are the ``(layer, datatype)`` pairs the rules in
    ``rules_checked`` measure. A family applies when its marker layer is in
    the stream, at least one of its context layers is among
    ``checked_layers``, and the marker overlaps one of those layers in
    a checked top cell. Records are returned in the deck's declaration order;
    :func:`~klayout_tools.coverage.build_check_coverage` sorts them by id.
    """
    layout = setup.layout
    stream_layers = setup.stream_layer_tuples
    records: list[dict[str, Any]] = []
    for family in get_unmodeled_families(setup.deck_name):
        if family.marker not in stream_layers:
            continue
        context_layers = set(family.over) & checked_layers & stream_layers
        marker_index = layout.find_layer(*family.marker)
        if not context_layers or marker_index is None:
            continue
        if any(
            _marker_interacts_in_cell(
                layout, cell, marker_index, context_layers, require_overlap=True
            )
            for cell in setup.top_cells
        ):
            records.append(_record(family))
    return records


def _record(family: UnmodeledFamily) -> dict[str, Any]:
    """The family's skipped record: one unit per untranscribed rule."""
    return {
        "id": work_id(UNMODELED_FAMILY_WORK_DOMAIN, family.id),
        "reason": SKIP_REASON_UNMODELED_RULE_FAMILY,
        "count": len(family.rules),
        "missing": [
            f"{family.description} Not transcribed: {', '.join(family.rules)}."
        ],
    }


#: The two statuses in which a curated report reached a verdict and found
#: nothing: every rule that ran passed.
_FINDING_FREE_STATUSES = frozenset({"clean", "clean_partial"})


def only_unmodeled_families_skipped(report: dict[str, Any]) -> bool:
    """Whether ``report`` found nothing and skipped nothing but unmodeled
    families (issue #10032).

    True for ``clean``, and for a ``clean_partial`` whose every skipped
    record is an unmodeled family: there the gap belongs to the deck and to
    the device geometry itself, not to the layout a caller is judging, so a
    consumer asking "did any rule fire, and was every rule the deck *can*
    check run?" (the layout planner's route acceptance) may still accept it.
    False for ``violations``, for a run that reached no verdict, and for any
    other skipped work -- an unrepresentable grid, a rule left out of a
    ``--rules`` subset -- exactly the reports that were rejected before.
    """
    if report.get("status") not in _FINDING_FREE_STATUSES:
        return False
    return all(
        record.get("reason") == SKIP_REASON_UNMODELED_RULE_FAMILY
        for record in report["coverage"]["skipped"]
    )
