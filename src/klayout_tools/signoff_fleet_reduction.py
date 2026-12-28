"""Per-block blocker reduction for the ``klt signoff`` fleet roll-up.

Split out of ``signoff.py`` (issue #5636) with the rest of the fleet
roll-up (issue #827, Phase 1c of epic #706); this module owns the pure
reduction half that folds one block's graded tier report into the
roll-up's per-block view: its DRC/ERC coverage disclosure
(:func:`_drc_coverage_rows`), the blocking item it reports
(:func:`_blocking_t1_item`, trimmed by :func:`_blocking_item_view`) and
the ungraded items behind it (:func:`_ungraded_t1_items`).

``signoff_fleet.py`` imports these back at its own top level; the names
this reduction needs from ``signoff.py`` (the ungradeable-item
classifiers and the T1 satisfied statuses) are imported into the
functions that need them, deferred into each function body --
``signoff.py`` imports this subsystem at its own top level, so a
module-level back-reference would be a circular import.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any


def _drc_coverage_rows(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The coverage disclosure carried by every ``"met"`` ``drc``-kind
    citation in one block's rendered items (issue #2002), one row per
    citation: ``{"item", "partition", "layers_in_stream_without_rules",
    "rules_skipped", "deck_scope"}`` -- plus ``unmodeled_rules`` and
    ``approximated_rules`` for a block ratcheted by
    ``require_full_coverage_disclosure`` (issue #10182), whose citations
    carry them; every ``citation.coverage`` key is copied as it stands.

    A list rather than a single object because a mixed-signal block renders
    item 3 once per partition, and because a row is identified by the item it
    backs, not assumed to be item 3 -- nothing here hard-codes which item a
    DRC citation may appear under.

    Empty when no item resolved to a coverage-reporting `klt drc` envelope:
    an unmet item 3, a cited envelope committed before ``coverage`` existed,
    or a fleet whose blocks predate it entirely. **Empty therefore means "no
    coverage was reported", never "the deck covered everything"** -- the same
    distinction :func:`_drc_coverage_disclosure` draws by returning ``None``.

    Reduces the per-block tier report this roll-up already computed; it reads
    no evidence of its own, so a block's roll-up row and its full tier report
    can never disagree about what the deck covered -- the same discipline
    :func:`_blocking_t1_item` follows.
    """
    rows: list[dict[str, Any]] = []
    for item in items:
        citation = item.get("citation") or {}
        coverage = citation.get("coverage")
        if not isinstance(coverage, dict):
            continue
        rows.append(
            {
                "item": item["id"],
                "partition": item["partition"],
                **coverage,
            }
        )
    return rows


def drc_coverage_row_has_gap(row: Mapping[str, Any]) -> bool:
    """Whether one :func:`_drc_coverage_rows` row reports a rule-free layer
    or a skipped rule -- the two gaps the text roll-up prints a line for.
    A redacting manifest's row (issue #11001) carries each field as
    ``{"count", "sha256"}`` rather than a list, so its count is read; a
    plain row's list is counted as before."""
    for field in ("layers_in_stream_without_rules", "rules_skipped"):
        value = row.get(field)
        size = value.get("count") if isinstance(value, Mapping) else len(value or [])
        if size:
            return True
    return False


def _blocking_t1_item(items: list[dict[str, Any]]) -> dict[str, Any] | None:
    """Return a trimmed view of the T1 item in ``items`` this roll-up reports
    as the block's blocker, or ``None`` if every T1 item is satisfied.

    Candidates are the T1 items whose ``status`` is not in
    ``_T1_SATISFIED_STATUSES`` -- neither ``"met"`` nor item 6's
    ``"not_applicable"``. The rules below are tried in order, and under each
    the winner is the first candidate in :func:`build_tier_report`'s own
    render order (item id, then partition):

    1. an item this build has no grading rules for at all
       (:func:`_is_ungradeable_by_build`);
    2. otherwise an item that has a check behind it;
    3. otherwise a **structurally ungradeable** item
       (:func:`_is_structurally_ungradeable_item` -- items 1, 2, 9 and 10
       today).

    The result is :func:`_blocking_item_view` of the winner. A rule-1 or
    rule-3 winner is also one of the rows :func:`_ungraded_t1_items` reports
    beside it. T2-T4 ladder rows are never candidates.

    Why rule 1 outranks everything and rule 3 is only the fallback is argued
    in ``docs/cli/signoff.md``, "Which unmet item the blocker names" (issues
    #2178, #2203).
    """
    from .signoff import (
        _T1_SATISFIED_STATUSES,
        _is_structurally_ungradeable_item,
        _is_ungradeable_by_build,
    )

    # One pass, three "first match" slots rather than an early return: rule 1
    # dominates rules 2 and 3, and an ungradeable-by-build item can sit
    # anywhere in render order, so no candidate is final until every T1 row
    # has been seen.
    by_build: dict[str, Any] | None = None
    gradeable: dict[str, Any] | None = None
    structural: dict[str, Any] | None = None

    for item in items:
        if item["tier"] != "T1" or item["status"] in _T1_SATISFIED_STATUSES:
            continue
        # Order matters: today every ungradeable-by-build id is *also*
        # structurally ungradeable, so this branch has to be asked first for
        # the two classes to stay distinguishable at all.
        if _is_ungradeable_by_build(item):
            if by_build is None:
                by_build = _blocking_item_view(item)
        elif _is_structurally_ungradeable_item(item["id"]):
            if structural is None:
                structural = _blocking_item_view(item)
        elif gradeable is None:
            gradeable = _blocking_item_view(item)

    for candidate in (by_build, gradeable, structural):
        if candidate is not None:
            return candidate
    return None


def _ungraded_t1_items(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Every unsatisfied T1 item in ``items`` with **no runnable check behind
    it in this roll-up**, in render order, trimmed to the same ``{"id",
    "title", "partition", "reason"}`` shape ``blocking_item`` uses (issues
    #2178, #2203).

    That is the union of the two classes :func:`_blocking_t1_item` ranks
    separately -- both predicates are tested, although the first happens to
    cover both populations today (issue #2203):

    - **structurally ungradeable** (:func:`_is_structurally_ungradeable_item`
      -- items 1, 2, 9 and 10 today): no `klt` verb exists for the id at all;
    - **ungradeable by this build** (:func:`_is_ungradeable_by_build`): an id
      only a ``--tiers-doc``/``$KLT_TIERS_DOC`` copy of the doc lists, which
      this build has no rules for.

    "Unsatisfied" is :func:`_blocking_t1_item`'s sense (``status`` not in
    ``_T1_SATISFIED_STATUSES``): the result is ``[]`` for a block at
    ``tier: "T1"`` and for any block whose unsatisfied items all have a check
    behind them, and it is always the whole set -- a rule-1 or rule-3
    ``blocking_item`` is one of these rows too.

    Why these rows are reported beside ``blocking_item`` instead of ranked
    into it: ``docs/cli/signoff.md``, "Which unmet item the blocker names".
    """
    from .signoff import (
        _T1_SATISFIED_STATUSES,
        _is_structurally_ungradeable_item,
        _is_ungradeable_by_build,
    )

    return [
        _blocking_item_view(item)
        for item in items
        if item["tier"] == "T1"
        and item["status"] not in _T1_SATISFIED_STATUSES
        and (
            _is_structurally_ungradeable_item(item["id"])
            or _is_ungradeable_by_build(item)
        )
    ]


def _blocking_item_view(item: dict[str, Any]) -> dict[str, Any]:
    """The trimmed, roll-up-sized view of one rendered tier-report item --
    shared by ``blocking_item`` and every ``ungraded_items`` row so the two
    fields can never drift into different shapes."""
    return {
        "id": item["id"],
        "title": item["title"],
        "partition": item["partition"],
        "reason": item["reason"],
    }
