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
offline with a bare interpreter. Every length and area is an integer in the
case's units (nanometres for the GF180 case): no floating-point value takes
part in a verdict. The one float in the result, ``open_fraction``, renders
two integers.

The case manifest (``schema_version`` 1), the placement CSV (header
``id,x_nm,y_nm,width_nm,height_nm``: one absolute lower-left corner per row,
placement by translation alone) and every violation kind are documented in
``benchmarks/macro-packing/README.md``.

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
``required_nm`` for a gap failure. ``occupied_area_nm2`` is the union of the
placed rectangles -- a complete hard macro is one rectangle whatever its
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
import csv
import json
import operator
import re
import sys
from collections import Counter
from dataclasses import dataclass, field
from fractions import Fraction
from itertools import combinations, pairwise
from pathlib import Path
from typing import Any

SCHEMA_VERSION = 1
COMMAND = "verify_macro_packing"
CSV_COLUMNS = ("id", "x_nm", "y_nm", "width_nm", "height_nm")
LEGAL_EXIT, REJECTED_EXIT, INPUT_ERROR_EXIT = 0, 1, 2
_INTEGER = re.compile(r"-?\d+")


class InputError(Exception):
    """An input that cannot be evaluated at all, so no verdict exists."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


def _fail(code: str, message: str) -> None:
    """Raise :class:`InputError`; a call, so a check fits on one line."""
    raise InputError(code, message)


@dataclass(frozen=True)
class Rect:
    x0: int
    y0: int
    x1: int
    y1: int

    @property
    def area(self) -> int:
        return (self.x1 - self.x0) * (self.y1 - self.y0)


@dataclass(frozen=True)
class Footprint:
    id: str
    kind: str
    width: int
    height: int
    orientations: tuple[str, ...] = ("none",)

    def at(self, x: int, y: int) -> Rect:
        """The footprint's rectangle when its lower-left corner is ``(x, y)``."""
        return Rect(x, y, x + self.width, y + self.height)


@dataclass(frozen=True)
class Placement:
    id: str
    x: int
    y: int
    width: int
    height: int


@dataclass(frozen=True)
class Case:
    case_id: str
    core: Rect | None
    regions: dict[str, Rect]
    clearance: int
    target: tuple[int, int]
    footprints: dict[str, Footprint]
    fixed: dict[str, tuple[int, int]] = field(default_factory=dict)
    aspect: tuple[Fraction, Fraction] | None = None
    inclusive: bool = False


# --- inputs -------------------------------------------------------------------


def _need(doc: dict, key: str, where: str) -> Any:
    if key not in doc:
        _fail("missing_field", f"{where} is missing '{key}'")
    return doc[key]


def _integer(value: Any, where: str) -> int:
    # ``bool`` is an ``int`` subclass; a JSON ``true`` is not a length.
    if isinstance(value, bool) or not isinstance(value, int):
        _fail("invalid_integer", f"{where} must be an integer, got {value!r}")
    return value


def _name(value: Any, where: str) -> str:
    if not isinstance(value, str) or not value:
        _fail("invalid_name", f"{where} must be a non-empty string")
    return value


def _rectangle(value: Any, where: str) -> Rect:
    if not isinstance(value, list) or len(value) != 4:
        _fail("invalid_rectangle", f"{where} must be [x0, y0, x1, y1]")
    x0, y0, x1, y1 = (_integer(v, where) for v in value)
    if x0 >= x1 or y0 >= y1:
        _fail("invalid_rectangle", f"{where} needs x0 < x1 and y0 < y1")
    return Rect(x0, y0, x1, y1)


def _target(doc: dict) -> tuple[int, int]:
    """``target`` as an exact ``(numerator, denominator)`` open-fraction cap."""
    target = _need(doc, "target", "case")
    if not isinstance(target, dict):
        _fail("invalid_target", "target must be an object")
    if target.get("comparison", "strict") not in ("strict", "inclusive"):
        _fail("invalid_target", "target.comparison must be 'strict' or 'inclusive'")
    ratio = target.get("open_fraction_max")
    if not isinstance(ratio, list) or len(ratio) != 2:
        _fail("invalid_target", "target.open_fraction_max must be [num, den]")
    numerator, denominator = (_integer(v, "target.open_fraction_max") for v in ratio)
    if numerator < 0 or denominator <= 0:
        _fail("invalid_target", "target needs numerator >= 0 and denominator > 0")
    return numerator, denominator


def _footprints(doc: dict) -> dict[str, Footprint]:
    declared = _need(doc, "footprints", "case")
    if not isinstance(declared, dict) or not declared:
        _fail("invalid_footprints", "footprints must be a non-empty object")
    out: dict[str, Footprint] = {}
    for footprint_id, entry in declared.items():
        where = f"footprints['{footprint_id}']"
        if not isinstance(entry, dict):
            _fail("invalid_footprints", f"{where} must be an object")
        width = _integer(_need(entry, "width_nm", where), f"{where}.width_nm")
        height = _integer(_need(entry, "height_nm", where), f"{where}.height_nm")
        if width <= 0 or height <= 0:
            _fail("invalid_footprints", f"{where} needs positive width and height")
        kind = _name(entry.get("kind"), f"{where}.kind")
        orientations = entry.get("orientations", ["none"])
        if not isinstance(orientations, list) or not orientations:
            _fail(
                "invalid_orientations", f"{where}.orientations needs a non-empty list"
            )
        out[footprint_id] = Footprint(
            footprint_id,
            kind,
            width,
            height,
            tuple(_name(o, where) for o in orientations),
        )
    return out


def _fixed(doc: dict, footprints: dict[str, Footprint]) -> dict[str, tuple[int, int]]:
    fixed = doc.get("fixed_nm", {})
    if not isinstance(fixed, dict):
        _fail("invalid_fixed", "fixed_nm must map footprint IDs to [x, y]")
    result = {}
    for name, xy in fixed.items():
        if name not in footprints or not isinstance(xy, list) or len(xy) != 2:
            _fail(
                "invalid_fixed", f"expected a known ID and [x, y] for fixed_nm.{name}"
            )
        result[name] = (_integer(xy[0], name), _integer(xy[1], name))
    return result


def _aspect(doc: dict) -> tuple[Fraction, Fraction] | None:
    if "aspect_ratio_range" not in doc:
        return None
    values = doc["aspect_ratio_range"]
    if not isinstance(values, list) or len(values) != 2:
        _fail("invalid_aspect", "aspect_ratio_range must be [min, max]")
    try:
        low, high = (Fraction(str(value)) for value in values)
    except (ValueError, ZeroDivisionError) as exc:
        raise InputError(
            "invalid_aspect", "aspect bounds must be finite ratios"
        ) from exc
    if not 0 < low <= high:
        _fail("invalid_aspect", "aspect bounds must satisfy 0 < min <= max")
    return low, high


def load_case(path: Path) -> Case:
    """Parse and validate a case manifest."""
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except OSError as exc:
        _fail("unreadable_input", f"cannot read {path}: {exc.strerror}")
    except ValueError as exc:  # JSONDecodeError and UnicodeDecodeError
        _fail("invalid_json", f"{path} is not valid JSON: {exc}")
    if not isinstance(doc, dict):
        _fail("invalid_case", f"{path} must be a JSON object")
    version = doc.get("schema_version")
    if type(version) is not int or version != SCHEMA_VERSION:
        _fail("unsupported_schema_version", f"{path}: schema_version {version!r}")
    clearance = _integer(_need(doc, "clearance_nm", "case"), "clearance_nm")
    if clearance < 0:
        _fail("invalid_clearance", "clearance_nm must be >= 0")
    regions = doc.get("regions_nm", {})
    if not isinstance(regions, dict):
        _fail("invalid_regions", "regions_nm must be an object")
    footprints = _footprints(doc)
    aspect = _aspect(doc)
    core = (
        None
        if aspect and "core_nm" not in doc
        else _rectangle(_need(doc, "core_nm", "case"), "core_nm")
    )
    return Case(
        case_id=_name(doc.get("case_id"), "case_id"),
        core=core,
        regions={
            _name(n, "regions_nm key"): _rectangle(r, f"regions_nm['{n}']")
            for n, r in regions.items()
        },
        clearance=clearance,
        target=_target(doc),
        footprints=footprints,
        fixed=_fixed(doc, footprints),
        aspect=aspect,
        inclusive=doc["target"].get("comparison") == "inclusive",
    )


def _csv_integer(text: str, where: str) -> int:
    if not _INTEGER.fullmatch(text):
        _fail("invalid_integer", f"{where} must be an integer, got {text!r}")
    try:
        return int(text)
    except ValueError as exc:
        raise InputError("invalid_integer", f"{where}: {exc}") from exc


def _row(fields: dict[str | None], where: str) -> Placement:
    if None in fields or any(fields.get(c) is None for c in CSV_COLUMNS):
        _fail("invalid_csv", f"{where}: expected the columns {','.join(CSV_COLUMNS)}")
    text = {c: fields[c].strip() for c in CSV_COLUMNS}
    x, y, width, height = (
        _csv_integer(text[c], f"{where} {c}") for c in CSV_COLUMNS[1:]
    )
    return Placement(_name(text["id"], f"{where} id"), x, y, width, height)


def load_placement(path: Path) -> list[Placement]:
    """Parse a placement CSV: one translation per row, IDs kept as strings."""
    try:
        with path.open(newline="", encoding="utf-8") as handle:
            reader = csv.DictReader(handle, strict=True)
            header = reader.fieldnames or []
            if header != list(CSV_COLUMNS):
                _fail(
                    "invalid_csv",
                    f"{path}: header must be {','.join(CSV_COLUMNS)}, "
                    f"got {','.join(header)}",
                )
            return [_row(row, f"{path} row {n}") for n, row in enumerate(reader, 2)]
    except OSError as exc:
        _fail("unreadable_input", f"cannot read {path}: {exc.strerror}")
    except (csv.Error, UnicodeDecodeError) as exc:
        _fail("invalid_csv", f"{path}: {exc}")


# --- geometry -----------------------------------------------------------------


def gap(a: Rect, b: Rect) -> int:
    """Axis-aligned separation of two rectangles.

    The largest of the four edge offsets: a legal pair has ``gap >=
    clearance`` on at least one axis, and a pair overlapping on both axes
    gets a negative value.
    """
    return max(a.x0 - b.x1, b.x0 - a.x1, a.y0 - b.y1, b.y0 - a.y1)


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
    """Dimension and orientation agreement of one row with its declaration."""
    expected, placed = (declared.width, declared.height), (row.width, row.height)
    if placed == expected:
        return None
    # Sides swapped is a quarter turn; anything else is a resized footprint.
    turned = placed == expected[::-1] and declared.width != declared.height
    return _violation(
        "orientation_changed" if turned else "dimension_mismatch",
        [row.id],
        declared_nm=list(expected),
        placed_nm=list(placed),
    )


def _check_pairs(rects: list[tuple[str, Rect]], clearance: int) -> list[dict[str, Any]]:
    """Every unordered pair closer than ``clearance`` on both axes."""
    out = []
    for (id_a, a), (id_b, b) in combinations(rects, 2):
        measured = gap(a, b)
        if measured < clearance:
            out.append(_gap_failure("clearance", [id_a, id_b], measured, clearance))
    return out


def _check_core(core: Rect, rects: list[tuple[str, Rect]]) -> list[dict[str, Any]]:
    """Footprints escaping the core; ``measured_nm`` is the smallest margin."""
    out = []
    for footprint_id, rect in rects:
        measured = min(
            rect.x0 - core.x0, rect.y0 - core.y0, core.x1 - rect.x1, core.y1 - rect.y1
        )
        if measured < 0:
            out.append(_gap_failure("core_containment", [footprint_id], measured, 0))
    return out


def _check_regions(case: Case, rects: list[tuple[str, Rect]]) -> list[dict[str, Any]]:
    """Footprints closer than the clearance to a reserved region."""
    out = []
    for name, region in sorted(case.regions.items()):
        for footprint_id, rect in rects:
            measured = gap(rect, region)
            if measured < case.clearance:
                out.append(
                    _gap_failure(
                        "reserved_region",
                        [footprint_id],
                        measured,
                        case.clearance,
                        region=name,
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
    rectangle: a row only supplies the translation.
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
    rects = sorted(
        ((i, case.footprints[i].at(row.x, row.y)) for i, row in placed.items()),
        key=lambda item: item[0],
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
    metrics = score([r for _, r in rects], case.target, not violations, case.inclusive)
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
