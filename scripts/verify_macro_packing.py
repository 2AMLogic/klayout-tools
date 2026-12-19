#!/usr/bin/env python3
"""Verify a saved macro placement and score its open fraction (issue #8889).

Replays a candidate placement of declared hard-macro footprints against a
source-pinned case manifest and answers two questions for a designer: is the
placement legal, and does its open area meet the target? The first
case is the GF180 cryogenic characterization chip -- 29 transmission-gate
banks and four MIM macros saved by a MaxRects trial -- but nothing here is
GF180-specific: the manifest carries the core, the reserved regions, the
clearance and the target.

Usage::

    python3 scripts/verify_macro_packing.py <case.json> <placement.csv>

Standard library only, so a clean checkout runs the checked-in fixture
offline with a bare interpreter. The case and placement loaders live in the
sibling ``macro_packing_case.py`` (also standard library only) and are
re-exported here. Every length and area is an integer in the
case's units (nanometres for the GF180 case): no floating-point value takes
part in a verdict. The one float in the result, ``open_fraction``, renders
two integers.

The case manifest (``schema_version`` 1), the placement CSV (header
``id,x_nm,y_nm,width_nm,height_nm``: one absolute lower-left corner per row,
placement by translation alone) and every violation kind are documented in
``benchmarks/macro-packing/README.md``. A footprint may declare further
rectangles as variants (#9395): a row's ``width_nm``/``height_nm`` then
select one of its declared shapes, and anything else is rejected. A group
declared ``flexible`` contributes the leaves of the shape it takes instead
of one rectangle (#9985): its open area runs from leaf to outer box, a
neighbour may interlock with it, and the selected shapes must together hold
every leaf exactly as often as the default rectangles do.

Result: one flat JSON object on stdout, indented, with a trailing newline
(the success shape ``docs/json-contract.md`` prescribes; this script owns
it)::

    {
      "schema_version": 1,
      "case_id": "gf180-cryo-char-4um",
      "geometry_legal": true,
      "violations": [],
      "bbox_nm": [490000, 3438000, 3362800, 4660000],
      "occupied_area_nm2": 3406814400000,
      "enclosing_area_nm2": 3510561600000,
      "open_area_nm2": 103747200000,
      "open_fraction": 0.029552878377066508,
      "target_met": true
    }

``violations`` entries carry ``kind`` and ``ids`` (the affected footprint
IDs, strings with leading zeroes preserved), plus ``measured_nm`` and
``required_nm`` for a gap failure, and ``leaf`` or ``leaves`` when a flexible
group's leaf is the rectangle at fault. ``occupied_area_nm2`` is the union of
the placed rectangles -- a complete hard macro is one rectangle whatever its
internal hierarchy, never the wrapper expansion of ``economy_leaves.py`` --
and ``enclosing_area_nm2`` is their tight box. ``target_met`` is decided as
an integer comparison of ``denominator * open`` and ``numerator * enclosing``.
Strict targets require the first to be smaller. Inclusive targets allow equality.

Exit codes: ``0`` legal; ``1`` rejected placement (the result, with
``geometry_legal`` false, is still on stdout); ``2`` no verdict -- an input
could not be read or is malformed, stdout stays empty and a
``docs/json-contract.md``-shaped error object goes to stderr (a wrong
command line also exits ``2``, with argparse's own usage message).
"""

from __future__ import annotations

import argparse
import json
import operator
import sys
from collections import Counter
from fractions import Fraction
from itertools import combinations, pairwise
from pathlib import Path
from typing import Any

from macro_packing_case import (  # noqa: F401  (re-exported for the other scripts)
    CSV_COLUMNS,
    DEFAULT_VARIANT,
    SCHEMA_VERSION,
    Case,
    Footprint,
    InputError,
    Leaf,
    Placement,
    Port,
    Rect,
    Variant,
    load_case,
    load_placement,
)

COMMAND = "verify_macro_packing"
LEGAL_EXIT, REJECTED_EXIT, INPUT_ERROR_EXIT = 0, 1, 2


# --- geometry -----------------------------------------------------------------


def gap(a: Rect, b: Rect) -> int:
    """Axis-aligned separation of two rectangles.

    The largest of the four edge offsets: a legal pair has ``gap >=
    clearance`` on at least one axis, and a pair overlapping on both axes
    gets a negative value.
    """
    return max(a.x0 - b.x1, b.x0 - a.x1, a.y0 - b.y1, b.y0 - a.y1)


#: One placed rectangle: the footprint it belongs to, the leaf it is (``None``
#: for a whole footprint) and the rectangle itself.
Occupied = tuple[str, str | None, Rect]


def _violation(kind: str, ids: list[str], **fields: Any) -> dict[str, Any]:
    return {"kind": kind, "ids": ids, **fields}


def _gap_failure(
    kind: str, ids: list[str], measured: int, required: int, **fields: Any
) -> dict[str, Any]:
    return _violation(kind, ids, measured_nm=measured, required_nm=required, **fields)


def _check_ids(case: Case, rows: list[Placement]) -> list[dict[str, Any]]:
    """ID bookkeeping: unknown, then repeated, then missing declarations."""
    counts = Counter(row.id for row in rows)
    unknown = [i for i in sorted(counts) if i not in case.footprints]
    repeated = [i for i, n in sorted(counts.items()) if n > 1 and i in case.footprints]
    missing = [i for i in case.footprints if i not in counts]
    return (
        [_violation("unknown_footprint", [i]) for i in unknown]
        + [_violation("duplicate_footprint", [i], count=counts[i]) for i in repeated]
        + [_violation("missing_footprint", [i]) for i in missing]
    )


def _check_shape(declared: Footprint, row: Placement) -> dict[str, Any] | None:
    """Dimension agreement of one row with the rectangle it places.

    A row may carry the ``(width, height)`` of any variant the footprint
    declares (#9395), or name one (#9985), which then decides its size. Sides
    swapped is a quarter turn only when no variant has that shape; anything
    else is a resized footprint.
    """
    shape = declared.shape(row)
    if row.variant and shape.name != row.variant:
        return _violation("unknown_variant", [row.id], variant=row.variant)
    expected, placed = (shape.width, shape.height), (row.width, row.height)
    if placed == expected or (not row.variant and placed in declared.sizes):
        return None
    turned = placed == expected[::-1] and declared.width != declared.height
    return _violation(
        "orientation_changed" if turned else "dimension_mismatch",
        [row.id],
        declared_nm=list(expected),
        placed_nm=list(placed),
    )


def _leaf(leaf: str | None) -> dict[str, Any]:
    """The extra field naming a leaf, when the rectangle at fault is one."""
    return {"leaf": leaf} if leaf else {}


def _check_leaves(case: Case, placed: dict[str, Placement]) -> list[dict[str, Any]]:
    """Leaf bookkeeping across an exchange: the default rectangles are the reference.

    Adjacent groups may trade blocks through their variants (#9985), but
    together they must hold every leaf exactly as often as the default
    rectangles do: one held more often is duplicated, one held less often is
    missing.
    """
    if not any(fp.flexible for fp in case.footprints.values()):
        return []
    reference: Counter[str] = Counter()
    home: dict[str, list[str]] = {}
    for footprint_id, fp in sorted(case.footprints.items()):
        reference.update(leaf.id for leaf in fp.leaves)
        for leaf in fp.leaves:
            home.setdefault(leaf.id, []).append(footprint_id)
    held: dict[str, list[str]] = {}
    for footprint_id, row in sorted(placed.items()):
        fp = case.footprints[footprint_id]
        # Fixed groups reserve their inventory across all declared alternatives.
        for leaf in fp.shape(row).leaves if fp.flexible else fp.leaves:
            held.setdefault(leaf.id, []).append(footprint_id)
    return [
        _violation("duplicate_leaf", ids, leaf=leaf)
        for leaf, ids in sorted(held.items())
        if len(ids) > reference[leaf]
    ] + [
        _violation("missing_leaf", home[leaf], leaf=leaf)
        for leaf in sorted(reference)
        if len(held.get(leaf, ())) < reference[leaf]
    ]


def _check_pairs(rects: list[Occupied], clearance: int) -> list[dict[str, Any]]:
    """Every unordered pair closer than ``clearance`` on both axes.

    A flexible group's own leaves are its author's arrangement and are never
    compared with one another.
    """
    out = []
    for (id_a, leaf_a, a), (id_b, leaf_b, b) in combinations(rects, 2):
        measured = gap(a, b)
        if id_a != id_b and measured < clearance:
            out.append(
                _gap_failure(
                    "clearance",
                    [id_a, id_b],
                    measured,
                    clearance,
                    **({"leaves": [leaf_a, leaf_b]} if leaf_a or leaf_b else {}),
                )
            )
    return out


def _check_core(core: Rect, rects: list[Occupied]) -> list[dict[str, Any]]:
    """Rectangles escaping the core; ``measured_nm`` is the smallest margin."""
    out = []
    for footprint_id, leaf, rect in rects:
        measured = min(
            rect.x0 - core.x0, rect.y0 - core.y0, core.x1 - rect.x1, core.y1 - rect.y1
        )
        if measured < 0:
            out.append(
                _gap_failure(
                    "core_containment", [footprint_id], measured, 0, **_leaf(leaf)
                )
            )
    return out


def _check_regions(case: Case, rects: list[Occupied]) -> list[dict[str, Any]]:
    """Rectangles closer than the clearance to a reserved region."""
    out = []
    for name, region in sorted(case.regions.items()):
        for footprint_id, leaf, rect in rects:
            measured = gap(rect, region)
            if measured < case.clearance:
                out.append(
                    _gap_failure(
                        "reserved_region",
                        [footprint_id],
                        measured,
                        case.clearance,
                        region=name,
                        **_leaf(leaf),
                    )
                )
    return out


# --- scoring ------------------------------------------------------------------


def _covered(rects: list[Rect], low: int, high: int) -> int:
    """Length of the x axis covered by the rectangles spanning ``low..high``."""
    length = 0
    start = end = None
    for x0, x1 in sorted((r.x0, r.x1) for r in rects if r.y0 <= low and r.y1 >= high):
        if end is not None and x0 <= end:
            end = max(end, x1)
            continue
        if end is not None:
            length += end - start
        start, end = x0, x1
    return length if end is None else length + end - start


def union_area(rects: list[Rect]) -> int:
    """Exact area covered by at least one rectangle, in integer square units.

    The integer rectangle-union ``klt economy --attribute`` performs with
    ``kdb.Region`` -- insert every box, merge, read the area -- done with
    plain integers so the script stays standalone: sweep the distinct
    horizontal edges and merge the covered x-intervals inside each band.
    """
    edges = sorted({r.y0 for r in rects} | {r.y1 for r in rects})
    return sum(
        _covered(rects, low, high) * (high - low) for low, high in pairwise(edges)
    )


def score(
    rects: list[Rect], target: tuple[int, int], legal: bool, inclusive: bool = False
) -> dict[str, Any]:
    """Area block of the result; ``target_met`` is false for an illegal placement."""
    box = None
    if rects:
        box = Rect(
            min(r.x0 for r in rects),
            min(r.y0 for r in rects),
            max(r.x1 for r in rects),
            max(r.y1 for r in rects),
        )
    occupied = union_area(rects) if rects else 0
    open_area = box.area - occupied if box else 0
    numerator, denominator = target
    compare = operator.le if inclusive else operator.lt
    return {
        "bbox_nm": [box.x0, box.y0, box.x1, box.y1] if box else None,
        "occupied_area_nm2": occupied,
        "enclosing_area_nm2": box.area if box else 0,
        "open_area_nm2": open_area,
        "open_fraction": open_area / box.area if box else None,
        "target_met": legal
        and box is not None
        and compare(denominator * open_area, numerator * box.area),
    }


def verify(case: Case, rows: list[Placement]) -> dict[str, Any]:
    """Verify one placement against one case and build the result object.

    Violations come out grouped by check in the order the README lists the
    kinds, each group ordered by footprint ID. The declaration decides every
    rectangle: a row only supplies the translation and, for a footprint with
    variants, which declared rectangle it places. A flexible group is then
    read as that rectangle's leaves.
    """
    violations = _check_ids(case, rows)
    placed = {}
    for row in rows:
        if row.id in case.footprints and row.id not in placed:
            placed[row.id] = row
    violations += [
        problem
        for footprint_id, row in sorted(placed.items())
        if (problem := _check_shape(case.footprints[footprint_id], row)) is not None
    ]
    violations += _check_leaves(case, placed)
    rects = sorted(
        (
            (footprint_id, leaf, rect)
            for footprint_id, row in placed.items()
            for leaf, rect in case.footprints[footprint_id].occupied(row)
        ),
        key=lambda item: (item[0], item[1] or ""),
    )
    violations += _check_pairs(rects, case.clearance)
    if case.core is not None:
        violations += _check_core(case.core, rects)
    violations += _check_regions(case, rects)
    violations += [
        _violation("fixed_position", [name])
        for name, xy in sorted(case.fixed.items())
        if name in placed and (placed[name].x, placed[name].y) != xy
    ]
    metrics = score(
        [rect for _, _, rect in rects], case.target, not violations, case.inclusive
    )
    if case.aspect and metrics["bbox_nm"]:
        x0, y0, x1, y1 = metrics["bbox_nm"]
        if not case.aspect[0] <= Fraction(x1 - x0, y1 - y0) <= case.aspect[1]:
            violations.append(_violation("aspect_ratio", []))
            metrics["target_met"] = False
    legal = not violations
    result: dict[str, Any] = {
        "schema_version": SCHEMA_VERSION,
        "case_id": case.case_id,
        "geometry_legal": legal,
        "violations": violations,
    }
    result.update(metrics)
    return result


# --- entry point --------------------------------------------------------------


def _emit(payload: dict[str, Any], stream: Any) -> None:
    # A computed edge or area can exceed Python's digit limit even if its inputs fit.
    try:
        text = json.dumps(payload, indent=2)
    except ValueError as exc:
        raise InputError("invalid_integer", f"cannot encode result: {exc}") from exc
    stream.write(text + "\n")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog=COMMAND,
        description="Verify a saved macro placement against a case manifest "
        "and report its open fraction as JSON.",
    )
    parser.add_argument("case", type=Path, help="case manifest (JSON)")
    parser.add_argument("placement", type=Path, help="candidate placement (CSV)")
    args = parser.parse_args(argv)
    try:
        result = verify(load_case(args.case), load_placement(args.placement))
        _emit(result, sys.stdout)
    except InputError as exc:
        _emit(
            {
                "schema_version": SCHEMA_VERSION,
                "error": {
                    "command": COMMAND,
                    "message": str(exc),
                    "code": exc.code,
                },
            },
            sys.stderr,
        )
        return INPUT_ERROR_EXIT
    return LEGAL_EXIT if result["geometry_legal"] else REJECTED_EXIT


if __name__ == "__main__":
    sys.exit(main())
