"""``klt abut-check``: a bounded pairwise abutment DRC matrix (issue #12141).

Every ordered pair ``(A, B)`` of the given cells -- ``A`` with ``A`` included --
is placed abutted in every selected orientation and checked with a curated DRC
deck. ``A`` stays as drawn, at its own coordinates; ``B`` is placed against one
side of ``A``'s abutment box (``prBoundary`` 235/4 when drawn, else the cell
bbox -- the same box ``klt drc --tile`` uses), so a marker is reported in
``A``'s own coordinate frame.

One deck run, whatever the case count: the placements are composed once, the
deck is resolved and walked once, and each rule measures every case's geometry
in turn -- as the engine already does for each top cell of a stream. Each case
is measured in a private layout holding that placement alone, so cases cannot
interact (no spacing, window, connectivity or layer-presence gate can see a
neighbouring case), its markers are those of the same placement checked alone,
and a marker always belongs to exactly one case.
"""

from __future__ import annotations

import os
import tempfile
import time
from dataclasses import dataclass, replace
from typing import Any

from . import env_provenance, env_provenance_repo
from ._layout import load_layout, write_layout
from ._provenance import build_provenance, content_hash
from .coverage import coverage_rollup, rollup_status
from .decks import deck_source_path
from .drc import (
    DrcError,
    _build_coverage,
    _classify_skipped_rules,
    _dispatched_rules,
    _DrcSetup,
    _DrcState,
    _evaluate_rule,
    _prepare_drc,
    _tile_pitch_box,
)
from .drc_rule_progress import SLOW_RULE_SECONDS, _report_slow_rule

SCHEMA_VERSION = 1

#: Most cases (``cells ** 2 * orientations``) one run accepts.
MAX_CASES = 2000

#: Orientation name -> ``(mirror applied to B, side of A that B is put on)``.
#: ``"y"`` mirrors B about the y axis (left/right flip), ``"x"`` about the x
#: axis (the flipped row that shares a supply rail).
ORIENTATIONS: dict[str, tuple[str | None, str]] = {
    "side": (None, "right"),
    "mirror-right": ("y", "right"),
    "mirror-left": ("y", "left"),
    "stack-top": ("x", "above"),
    "stack-bottom": ("x", "below"),
}

_PR_BOUNDARY_LAYER = (235, 4)
_CASE_CELL_PREFIX = "__klt_abut_"


@dataclass
class _Cell:
    name: str
    file_index: int
    cell: Any
    box: Any
    box_source: str
    # The owning stream: kept referenced so ``cell`` stays valid.
    layout: Any


@dataclass
class _Case:
    a: _Cell
    b: _Cell
    orientation: str
    trans: Any  # placement of B; A sits at the identity
    top_name: str = ""


def parse_orientations(raw: str | None) -> list[str]:
    """``--orientations``: comma-separated names, in :data:`ORIENTATIONS` order
    and de-duplicated. ``None`` selects all of them."""
    if raw is None:
        return list(ORIENTATIONS)
    wanted = [token.strip() for token in raw.split(",")]
    unknown = [token for token in wanted if token not in ORIENTATIONS]
    if unknown:
        raise DrcError(
            f"unknown orientation(s) {', '.join(repr(t) for t in unknown)} "
            f"(choose from {', '.join(ORIENTATIONS)})"
        )
    return [name for name in ORIENTATIONS if name in wanted]


def _box_source(layout: Any, cell: Any) -> str:
    index = layout.find_layer(*_PR_BOUNDARY_LAYER)
    if index is not None and not cell.bbox_per_layer(index).empty():
        return "prBoundary"
    return "bbox"


def _load_cells(files: list[str], names: list[str] | None) -> tuple[list[_Cell], float]:
    """The cells under test, sorted by name, and the streams' shared dbu.

    Without ``names`` every top cell of every stream is a cell; with ``names``
    exactly those cells (top or not). A name found in two streams is refused:
    it could not key a case."""
    found: dict[str, _Cell] = {}
    dbu: float | None = None
    for file_index, path in enumerate(files):
        layout = load_layout(path, DrcError)
        if dbu is None:
            dbu = layout.dbu
        elif layout.dbu != dbu:
            raise DrcError(
                f"input streams have different database units: '{files[0]}' is "
                f"{dbu} um and '{path}' is {layout.dbu} um (see `klt rescale`)"
            )
        if names is None:
            cells = layout.top_cells()
        else:
            cells = [layout.cell(n) for n in dict.fromkeys(names) if layout.cell(n)]
        for cell in cells:
            previous = found.get(cell.name)
            if previous is not None:
                raise DrcError(
                    f"cell '{cell.name}' is in both '{files[previous.file_index]}' "
                    f"and '{path}'; cases are keyed by cell name, so names must "
                    "be unique across streams"
                )
            box = _tile_pitch_box(layout, cell)
            if box.empty() or box.width() == 0 or box.height() == 0:
                raise DrcError(
                    f"cell '{cell.name}' in '{path}' has no area to abut against"
                )
            found[cell.name] = _Cell(
                cell.name,
                file_index,
                cell,
                box,
                _box_source(layout, cell),
                layout,
            )
    missing = [n for n in dict.fromkeys(names or []) if n not in found]
    if missing:
        raise DrcError(
            "cell(s) not found in any input stream: "
            + ", ".join(repr(n) for n in missing)
        )
    if not found or dbu is None:
        raise DrcError("no cells to check in the input stream(s)")
    return [found[name] for name in sorted(found)], dbu


def _placement(orientation: str, a_box: Any, b_box: Any) -> Any:
    """The transformation that puts B against A for ``orientation``. Rows share
    the bottom edge, stacks the left edge."""
    import klayout.db as kdb

    mirror, side = ORIENTATIONS[orientation]
    turn = {None: kdb.Trans.R0, "y": kdb.Trans.M90, "x": kdb.Trans.M0}[mirror]
    box = b_box.transformed(turn)
    dx, dy = {
        "right": (a_box.right - box.left, a_box.bottom - box.bottom),
        "left": (a_box.left - box.right, a_box.bottom - box.bottom),
        "above": (a_box.left - box.left, a_box.top - box.bottom),
        "below": (a_box.left - box.left, a_box.bottom - box.top),
    }[side]
    return kdb.Trans(kdb.Vector(dx, dy)) * turn


def _compose(cells: list[_Cell], cases: list[_Case], dbu: float) -> Any:
    """One layout holding each input cell once and one top cell per case."""
    import klayout.db as kdb

    layout = kdb.Layout()
    layout.dbu = dbu
    # Claim every input name before copying, so a like-named sub-cell of
    # another stream is the one KLayout renames.
    targets = {cell.name: layout.create_cell(cell.name) for cell in cells}
    for cell in cells:
        targets[cell.name].copy_tree(cell.cell)
    for index, case in enumerate(cases):
        top = layout.create_cell(f"{_CASE_CELL_PREFIX}{index}")
        case.top_name = top.name
        a, b = targets[case.a.name], targets[case.b.name]
        top.insert(kdb.CellInstArray(a.cell_index(), kdb.Trans()))
        top.insert(kdb.CellInstArray(b.cell_index(), case.trans))
    return layout


def _isolate(setup: _DrcSetup, top_name: str) -> _DrcSetup:
    """``setup`` rebound to a private layout holding one case alone. Layers the
    case never draws are removed, so the engine's absent-layer gates answer as
    they would for that placement in a file of its own (as ``--top`` does)."""
    import klayout.db as kdb

    layout = kdb.Layout()
    layout.dbu = setup.layout.dbu
    top = layout.create_cell(top_name)
    top.copy_tree(setup.layout.cell(top_name))
    cells = list(layout.each_cell())
    for index in list(layout.layer_indexes()):
        if all(cell.shapes(index).is_empty() for cell in cells):
            layout.delete_layer(index)
    return replace(
        setup,
        layout=layout,
        top_cells=[top],
        stream_layer_tuples={(i.layer, i.datatype) for i in layout.layer_infos()},
    )


def _evaluate_cases(
    setup: _DrcSetup, cases: list[_Case]
) -> list[tuple[_DrcSetup, _DrcState]]:
    """The one deck run: walk the deck once, measuring every case per rule."""
    runs = [(_isolate(setup, case.top_name), _DrcState()) for case in cases]
    for rule in _dispatched_rules(setup.deck, setup.omitted_ids):
        started = time.monotonic()
        for case_setup, state in runs:
            _evaluate_rule(rule, case_setup, state)
        elapsed_s = time.monotonic() - started
        if elapsed_s >= SLOW_RULE_SECONDS:
            _report_slow_rule(rule.id, elapsed_s)
    return runs


def _coverage(
    setup: _DrcSetup, runs: list[tuple[_DrcSetup, _DrcState]]
) -> dict[str, Any]:
    """The ``klt drc`` coverage block for the whole matrix.

    A rule is checked when some case ran it and no case skipped it as requested
    work (:func:`~klayout_tools.drc._classify_skipped_rules`); one that no case
    ran is skipped."""
    checked: set[str] = set()
    requested: set[str] = set()
    for case_setup, state in runs:
        checked.update(state.rules_checked)
        skipped, _inapplicable = _classify_skipped_rules(
            setup.deck,
            state.rules_skipped,
            case_setup.layout,
            frozenset(state.empty_checked_region_ids),
        )
        requested.update(record["id"] for record in skipped)
    dispatched = {r.id for r in _dispatched_rules(setup.deck, setup.omitted_ids)}
    never = dispatched - checked - requested
    # A never-run rule whose inputs are drawn somewhere in the matrix, just
    # never together in one case, constrained nothing: inapplicable.
    _skipped, absent = _classify_skipped_rules(setup.deck, sorted(never), setup.layout)
    state = _DrcState(
        rules_checked=sorted(checked - requested),
        rules_skipped=sorted(requested | never),
        empty_checked_region_ids=never - {record["id"] for record in absent},
    )
    return _build_coverage(setup, state)


def _case_violations(case: _Case, state: _DrcState) -> list[dict[str, Any]]:
    """``case``'s markers, without the internal case-cell name. A marker filed
    under any other cell fails the run: it is never dropped or reassigned."""
    violations = []
    for violation in state.violations:
        entry = dict(violation)
        cell = entry.pop("cell")
        if cell != case.top_name:
            raise DrcError(
                f"rule '{entry['rule']}' reported a marker in cell '{cell}', which "
                f"is not the case ({case.a.name}, {case.b.name}, "
                f"{case.orientation}) being checked; no verdict"
            )
        violations.append(entry)
    violations.sort(
        key=lambda v: (
            v["rule"],
            v["bbox"]["left"],
            v["bbox"]["bottom"],
            v["bbox"]["right"],
            v["bbox"]["top"],
        )
    )
    return violations


def _case_report(case: _Case, violations: list[dict[str, Any]]) -> dict[str, Any]:
    mirror, _side = ORIENTATIONS[case.orientation]
    return {
        "cell_a": case.a.name,
        "cell_b": case.b.name,
        "orientation": case.orientation,
        "b_placement": {
            "mirror": mirror,
            "x": case.trans.disp.x,
            "y": case.trans.disp.y,
        },
        "violation_count": len(violations),
        "violations": violations,
    }


def _file_entry(path: str) -> dict[str, Any]:
    return {
        "path": env_provenance.repo_relative_path(
            path, repo_root=env_provenance_repo.checkout_root_for(path)
        ),
        "content_hash": content_hash(path),
    }


def run_abut_check(
    files: list[str],
    deck_name: str,
    *,
    cells: list[str] | None = None,
    orientations: str | None = None,
    pdk_variant: str | None = None,
    pdk_root: str | None = None,
    rules: list[str] | None = None,
) -> dict[str, Any]:
    """Check every ordered pair of the cells in ``files``, abutted in every
    selected orientation, with the curated deck ``deck_name``.

    Returns the report documented in ``docs/cli/abut-check.md``. Raises
    :class:`~klayout_tools.drc.DrcError` for a bad input, or -- before any deck
    work -- for more than :data:`MAX_CASES` cases.
    """
    selected = parse_orientations(orientations)
    under_test, dbu = _load_cells(files, cells)
    case_count = len(under_test) ** 2 * len(selected)
    if case_count > MAX_CASES:
        raise DrcError(
            f"abut-check: {case_count} cases requested ({len(under_test)} cells^2 "
            f"x {len(selected)} orientations), limit is {MAX_CASES}; narrow with "
            "--cell or --orientations"
        )
    cases = [
        _Case(a, b, name, _placement(name, a.box, b.box))
        for a in under_test
        for b in under_test
        for name in selected
    ]

    with tempfile.TemporaryDirectory(prefix="klt-abut-") as workdir:
        composed = os.path.join(workdir, "matrix.oas")
        write_layout(_compose(under_test, cases, dbu), composed, DrcError)
        setup = _prepare_drc(
            composed, deck_name, None, pdk_variant, pdk_root, rules, None
        )

    runs = _evaluate_cases(setup, cases)
    case_reports = [
        _case_report(case, _case_violations(case, state))
        for case, (_setup, state) in zip(cases, runs, strict=True)
    ]
    rule_counts: dict[str, int] = {}
    for report in case_reports:
        for violation in report["violations"]:
            rule_counts[violation["rule"]] = rule_counts.get(violation["rule"], 0) + 1
    violation_count = sum(rule_counts.values())
    coverage = _coverage(setup, runs)
    rollup = coverage_rollup({"coverage": coverage}, failed=bool(violation_count))

    return {
        "schema_version": SCHEMA_VERSION,
        "files": [_file_entry(path) for path in files],
        "deck": deck_name,
        "engine": "curated",
        "dbu_um": dbu,
        "status": rollup_status(rollup, success="clean", failure="violations"),
        "cells": [
            {
                "name": cell.name,
                "file_index": cell.file_index,
                "box": {
                    "left": cell.box.left,
                    "bottom": cell.box.bottom,
                    "right": cell.box.right,
                    "top": cell.box.top,
                },
                "box_source": cell.box_source,
            }
            for cell in under_test
        ],
        "orientations": selected,
        "case_count": case_count,
        "case_limit": MAX_CASES,
        "violating_case_count": sum(1 for r in case_reports if r["violations"]),
        "violation_count": violation_count,
        "rule_counts": dict(sorted(rule_counts.items())),
        "cases": case_reports,
        "coverage": coverage,
        **(
            {}
            if setup.rule_selection is None
            else {"rule_selection": setup.rule_selection}
        ),
        "provenance": build_provenance(
            deck_name=deck_name,
            deck_path=deck_source_path(deck_name),
            pdk=setup.pdk_info,
            # Several streams have no single input; each is hashed in `files`.
            input_path=files[0] if len(files) == 1 else None,
            include_klayout_version_mismatch=True,
        ),
    }
