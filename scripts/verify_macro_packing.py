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
every leaf exactly as often as the default rectangles do. A case may
declare the routing space a router needs (#10004), reported as ``channel``,
``reserved_corridor`` and ``pin_access`` violations.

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
    window_open,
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
    turned = placed == expected[::-1]
    return _violation(
        "orientation_changed" if turned else "dimension_mismatch",
        [row.id],
        declared_nm=list(expected),
        placed_nm=list(placed),
    )


def _leaf(leaf: str | None) -> dict[str, Any]:
    """The extra field naming a leaf, when the rectangle at fault is one."""
    return {"leaf": leaf} if leaf else {}


def _excess_leaves(
    kind: str,
    actual: dict[str, set[str]],
    expected: dict[str, set[str]],
    sealed: set[str],
) -> list[dict[str, Any]]:
    violations = []
    for leaf, owners in sorted(actual.items()):
        allowed = expected.get(leaf, set())
        # A trade can balance the total while moving a leaf across a sealed boundary.
        if len(owners) > len(allowed) or (owners - allowed) & sealed:
            violations.append(_violation(kind, sorted(owners), leaf=leaf))
    return violations


def _check_leaves(case: Case, placed: dict[str, Placement]) -> list[dict[str, Any]]:
    """Check leaf counts across the placement and ownership within each sealed group."""
    if not any(fp.flexible for fp in case.footprints.values()):
        return []
    sealed = {i for i, fp in case.footprints.items() if not fp.flexible}
    home: dict[str, set[str]] = {}
    held: dict[str, set[str]] = {}
    for i, fp in case.footprints.items():
        for leaf in fp.leaves:
            home.setdefault(leaf.id, set()).add(i)
        if i in placed:
            for leaf_id in fp.leaf_ids(fp.shape(placed[i])):
                held.setdefault(leaf_id, set()).add(i)
    return _excess_leaves("duplicate_leaf", held, home, sealed) + _excess_leaves(
        "missing_leaf", home, held, sealed
    )


def _leaves(leaf_a: str | None, leaf_b: str | None) -> dict[str, Any]:
    """The extra field naming two rectangles when either is a leaf."""
    return {"leaves": [leaf_a, leaf_b]} if leaf_a or leaf_b else {}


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
                    **_leaves(leaf_a, leaf_b),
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


def _check_keepouts(
    case: Case,
    rects: list[Occupied],
    named: dict[str, Rect],
    kind: str,
    need: int,
    field: str,
) -> list[dict[str, Any]]:
    """Rectangles closer than ``need`` to a named rectangle they keep off: a
    reserved region at the clearance, a corridor at zero, which forbids only
    covering it (#10004)."""
    return [
        _gap_failure(
            kind, [footprint_id], measured, need, **{field: name}, **_leaf(leaf)
        )
        for name, kept in sorted(named.items())
        for footprint_id, leaf, rect in rects
        if (measured := gap(rect, kept)) < need
    ]


def _check_channels(case: Case, rects: list[Occupied]) -> list[dict[str, Any]]:
    """A declared channel's two footprints closer than the channel's clearance."""
    out = []
    for channel in case.routing.channels:
        first, second = sorted(channel.between)
        one = [entry for entry in rects if entry[0] == first]
        other = [entry for entry in rects if entry[0] == second]
        out += [
            _gap_failure(
                "channel",
                [first, second],
                measured,
                channel.clearance,
                channel=channel.name,
                **_leaves(leaf_a, leaf_b),
            )
            for _, leaf_a, a in one
            for _, leaf_b, b in other
            if (measured := gap(a, b)) < channel.clearance
        ]
    return out


def _check_access(
    case: Case, placed: dict[str, Placement], rects: list[Occupied]
) -> list[dict[str, Any]]:
    """Pins none of whose permitted sides is open, each under its placed side."""
    out = []
    for footprint_id, row in sorted(placed.items()):
        pins = case.footprints[footprint_id].pin_access(row, case.routing.access)
        out += [
            _violation("pin_access", [footprint_id], port=port, sides=list(sides))
            for port, sides, windows in pins
            if not any(
                window_open(
                    window, footprint_id, rects, case.core, case.regions.values()
                )
                for window in windows
            )
        ]
    return out


def _check_routing(
    case: Case, placed: dict[str, Placement], rects: list[Occupied]
) -> list[dict[str, Any]]:
    """Every declared routing rule in the README's order; none when nothing
    is declared."""
    if not case.routing:
        return []
    corridors = _check_keepouts(
        case, rects, case.routing.corridors, "reserved_corridor", 0, "corridor"
    )
    out = _check_channels(case, rects) + corridors
    if case.routing.access is not None:
        out += _check_access(case, placed, rects)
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
    read as that rectangle's leaves, and the declared routing space is
    checked against the placed rectangles and the pins as their rectangles
    orient them.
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
    violations += _check_keepouts(
        case, rects, case.regions, "reserved_region", case.clearance, "region"
    )
    violations += _check_routing(case, placed, rects)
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
