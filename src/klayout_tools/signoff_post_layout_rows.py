"""T1 item 7's declared row set: a gap recorded beside its ``pex`` citations.

Issue #9559. For a mixed-signal block the checklist's item 7 is "post-layout
re-verified with the digital block in place", and no ``klt`` verb produces
that evidence: ``klt pex`` compares one cell's schematic against its own
extracted netlist, with no aggressor stimulus and nothing crossing the
boundary to a neighbour. A ``klt pex`` of the analog cell alone is an honest
result for the block *without its neighbour*, so what a manifest lacked was
a way to say so that the report can grade.

A manifest now declares it the way item 5 declares a gap it owes -- under a
``spec_rows`` key of item 7's own (``"7"``, or ``"7.analog"`` /
``"7.digital"`` to scope it to one partition)::

    "spec_rows": {"7": [{
        "id": "digital_neighbour_switching",
        "gap": "analog cell extracted alone; the digital block is not placed"}]}

The free-text and justified object forms, the row shapes and every outcome
are item 5's: ``klt signoff`` reads the declaration with the one
``spec_rows`` reader and grades it through the one multi-citation
aggregation (:func:`.signoff._grade_multi_citation`), so nothing here
re-implements a gap. A declared gap is pending work, never permanent
(operator ruling on #5858, 2026-11-17): it **records** the missing claim and
never satisfies it -- item 7 stays ``unmet`` / ``partial_coverage``, with the
cited ``pex`` evidence still graded and named under ``citations_graded``.

What this module owns is the routing, and the one place item 7's existing
per-piece machinery meets a row set:

- :func:`_evidence_route` -- a plain per-cell report list (issues #4354,
  #4562, #5044) and item 7's ``corner_box`` both ignore ``spec_rows``; a row
  set item 7 declares itself leaves that route.
- :func:`_declared_rows_unmet` -- the rule that keeps a declared row set off
  ``met``, in the one place the plain aggregation and the corner box share.
- :func:`_grade_corner_box_rows` -- a ``corner_box`` graded beside a declared
  row set, so the box can no longer carry item 7 to ``met`` over a gap.

The report-list item ids live here rather than in :mod:`.signoff` because the
route needs them and :mod:`.signoff` imports this module (it cannot import
:mod:`.signoff` back); :data:`_REPORT_LIST_ITEMS` is re-imported there -- the
one of them it reads -- so ``signoff._REPORT_LIST_ITEMS`` keeps resolving.
"""

from __future__ import annotations

from typing import Any

from .signoff_corner_box import CornerBox
from .signoff_unmet_reasons import _REASON_PARTIAL_COVERAGE

#: T1 item 4 (LVS): accepts a list of ``klt lvs`` reports -- one per cell of
#: an analog partition (issue #4354) -- but never ``spec_rows``, so it is
#: kept out of :data:`_ITEMS_ACCEPTING_MULTI_CITATION`.
_LVS_ITEM_ID = 4

#: T1 item 3 (DRC): likewise accepts a list of ``klt drc`` reports -- one per
#: cell of a multi-cell library (issue #5031).
_DRC_ITEM_ID = 3

#: T1 item 7 (post-layout verification): likewise accepts a list of
#: ``klt pex`` reports -- one per cell of a hierarchical design (issue
#: #4562) -- and may declare a row set of its own (issue #9559).
_POST_LAYOUT_ITEM_ID = 7

#: Per-cell report-list items (no ``spec_rows``, item 7's own row set
#: excepted); 2 = layout (#5044).
_REPORT_LIST_ITEMS: frozenset[int] = frozenset(
    {2, _DRC_ITEM_ID, _LVS_ITEM_ID, _POST_LAYOUT_ITEM_ID}
)


def _evidence_route(
    item_id: int,
    raw_entry: Any,
    corner_box: CornerBox | None,
    spec_rows: list[dict[str, Any]] | None,
    spec_rows_invalid: bool,
) -> tuple[bool, bool]:
    """``(declares_rows, report_list)`` for one evidence entry (issue #9559).

    ``declares_rows``: item 7 names a row set under ``spec_rows``, valid or
    malformed. Only a ``"7"`` / ``"7.<partition>"`` key sets it, so a
    manifest that declares none for item 7 grades exactly as before.

    ``report_list``: the entry grades as a plain report list, which ignores
    ``spec_rows`` -- a list on a report-list item (issues #4354, #4562,
    #5044), or item 7 under a ``corner_box``. A row set item 7 declares
    itself leaves that route, so its rows reach the aggregation whether the
    entry is one citation, a per-cell list, or graded under a box."""
    declared = item_id == _POST_LAYOUT_ITEM_ID and (
        spec_rows is not None or spec_rows_invalid
    )
    plain_list = item_id in _REPORT_LIST_ITEMS and isinstance(raw_entry, list)
    return declared, (corner_box is not None or plain_list) and not declared


def _declared_rows_unmet(row_info: dict[str, Any], asserted: list[str]) -> bool:
    """Whether a declared row set keeps an otherwise passing citation set
    ``unmet`` / ``partial_coverage`` (issue #2908): a row no citation
    covers, a declared gap (either form), a ``structural`` disposition
    (#6985), an unratified row, or -- under item 5's ``require_derived_rows``
    ratchet (#5462) -- one covered only on the manifest's word (``asserted``).
    ``False`` when no row set was declared."""
    return bool(
        row_info
        and (
            row_info["uncovered_rows"]
            or row_info["declared_gaps"]
            # Issues #5599 + #6985: a justified gap and a structural row are
            # dispositions, not coverage -- each forces `partial_coverage`.
            or row_info.get("justified_gaps")
            or row_info.get("structural_rows")
            or row_info["unratified_rows"]
            or asserted
        )
    )


def _grade_corner_box_rows(
    corner_box: CornerBox,
    met_envelopes: dict[int, dict[str, Any]],
    graded: list[tuple[dict[str, Any], list[str] | None, Any]],
    extra: dict[str, Any],
    row_info: dict[str, Any],
) -> tuple[str, str | None, dict[str, Any] | None, dict[str, Any], dict[str, Any]]:
    """Grade item 7's ``corner_box``: alone when the item declares no row set
    -- exactly the grade the box gave before issue #9559 -- or beside a
    declared one.

    The box keeps its own verdicts, ``no_evidence`` for nothing cited and
    ``partial_coverage`` for a missing corner, and the declared rows are
    named under ``detail`` beside its summary. A box the citations satisfy
    leaves the verdict to the rows, decided exactly as without a box
    (:func:`_declared_rows_unmet`): a declared gap keeps item 7 ``unmet`` /
    ``partial_coverage`` with the box's summary beside it, never a ``met``
    the declaration contradicts."""
    box_grade = corner_box.grade(met_envelopes, graded, extra)
    if not row_info:
        return box_grade
    status, reason, citation, summary, box_extra = box_grade
    if status != "met":
        return status, reason, citation, {**row_info, **summary}, box_extra
    if _declared_rows_unmet(row_info, []):
        return (
            "unmet",
            _REASON_PARTIAL_COVERAGE,
            None,
            {**row_info, **summary},
            extra,
        )
    return (
        status,
        reason,
        citation,
        summary,
        {
            **extra,
            "row_coverage": {**row_info, **extra.get("row_coverage", {})},
            "citations": box_extra["citations"],
        },
    )
