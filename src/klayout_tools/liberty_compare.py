"""Arc-by-arc comparison of two Liberty (``.lib``) files -- the accuracy
harness behind ``klt characterize --compare-to`` (issue #2503).

``klt characterize`` emits NLDM tables it measured itself; without an answer
key those numbers are trusted blind. IHP's ``sg13g2_stdcell`` ships a vendor
``.lib`` per corner, characterized by IHP from the same SPICE netlists and
model cards this repo already fetches (``scripts/fetch-ihp-sg13g2.sh``), so
characterizing a handful of those cells and diffing the result against the
vendor file is a self-checking accuracy test with no new library required
(#2498's stated first milestone).

This module is that diff. It is **pure** -- two paths in, a
JSON-serialisable ``dict`` out -- and works from the two ``.lib`` files
alone, so it can compare any characterizer's output against any reference,
not only ``klt characterize``'s.

What is compared, per cell present in *ours*:

- every ``timing()`` group, matched by ``(output pin, related_pin)``:
  ``cell_rise``, ``cell_fall``, ``rise_transition``, ``fall_transition``;
- every ``internal_power()`` group, matched the same way: ``rise_power``,
  ``fall_power``;
- every ``leakage_power()`` group, matched by *input state* -- each of our
  ``when`` conditions is expanded to the input assignments it covers and the
  reference group whose own ``when`` holds under that assignment is found
  (a vendor ``when`` may also name output pins, e.g. IHP's ``"A&!Y"``, so
  output values are computed from the reference cell's own ``function``);
- ``cell_leakage_power``.

Table values are compared point by point on **our** grid. A point that lies
on a reference grid node (our axes equal to, or a subset of, the vendor's --
the intended use) reads the reference value directly; any other point is
bilinearly interpolated from the reference table, and the table's
``interpolated: true`` says so.

**Nothing is silently omitted.** A group or table present on one side and
not the other lands in that cell's ``missing`` list and in
``summary.missing``, and ``summary.fields.<field>.compared`` counts the
points actually compared -- so "``leakage_power`` within tolerance" can be
told apart from "``leakage_power`` never compared".

Tolerances are ``|ours - reference| <= max(rel * |reference|, abs)`` per
field -- a relative bound with an absolute floor, because NLDM entries near
zero (a 50%-threshold delay at a slow input edge into a light load, an
internal energy at the grid's noise floor) make a purely relative bound
meaningless. :data:`DEFAULT_TOLERANCES` holds the bounds this repo enforces
against ``sg13g2_stdcell``; see ``docs/cli/characterize.md`` for how each was
chosen.
"""

from __future__ import annotations

import os
from typing import Any

# The Liberty reader and the cell model were split out of this module (issue
# #8444): `liberty_parse` is the parser every verb that reads Liberty shares,
# `liberty_cells` the unit-normalised `Table`/`CellData` loader. The names
# with no call site here stay as plain re-exports because the characterize
# CLI and the tests import them from this module; ruff's isort would split
# each `X as X` alias into a statement of its own, hence the noqa form.
from .liberty_cells import (  # noqa: F401 -- re-exports, see above
    POWER_FIELDS,
    TIMING_FIELDS,
    CellData,
    Table,
    _load,
    load_cells,
)
from .liberty_leakage import match_leakage_states
from .liberty_parse import (  # noqa: F401 -- re-exports, see above
    Group,
    LibertyParseError,
    parse_liberty,
    parse_liberty_text,
)

#: Version of the ``comparison`` block's shape.
SCHEMA_VERSION = 1

#: Every field the summary reports, in report order.
FIELDS = TIMING_FIELDS + POWER_FIELDS + ("leakage_power", "cell_leakage_power")

#: The error every reader below raises, under the name this module has
#: always used for it: the same class as
#: :class:`klayout_tools.liberty_parse.LibertyParseError`, so ``except
#: liberty_compare.LibertyCompareError`` catches a file that cannot be read
#: or parsed, a unit or table that cannot be interpreted, and a requested
#: cell absent from *our* library alike (a cell absent from the *reference*
#: is reported in ``missing``, not raised).
LibertyCompareError = LibertyParseError

#: Per-field ``{"rel", "abs"}`` tolerance: a point passes when
#: ``|delta| <= max(rel * |reference|, abs)``. Units of ``abs`` are the
#: field's own (ns, pJ, pW). Not picked from thin air: each bound is the
#: worst delta observed characterizing ``sg13g2_inv_1``/``buf_1``/
#: ``nand2_1``/``nor2_1`` against IHP's own ``sg13g2_stdcell``
#: typ_1p20V_25C on the vendor's full 7x7 grid, rounded up with headroom
#: (observed worst in the trailing comment). ``docs/cli/characterize.md``'s
#: "Accuracy against a vendor library" gives the full spread and the cause
#: of each residual.
DEFAULT_TOLERANCES: dict[str, dict[str, float]] = {
    "cell_rise": {"rel": 0.15, "abs": 0.005},  # 9.9%
    "cell_fall": {"rel": 0.15, "abs": 0.005},  # 12.3%
    "rise_transition": {"rel": 0.25, "abs": 0.005},  # 13.5%
    "fall_transition": {"rel": 0.25, "abs": 0.005},  # 20.7%
    "rise_power": {"rel": 0.50, "abs": 0.003},  # 2.37 fJ
    "fall_power": {"rel": 0.50, "abs": 0.003},  # 2.44 fJ
    "leakage_power": {"rel": 0.15, "abs": 5.0},  # 11.6%
    "cell_leakage_power": {"rel": 0.10, "abs": 5.0},  # 5.2%
}


# --------------------------------------------------------------------------- #
# Comparison
# --------------------------------------------------------------------------- #


def compare_libraries(
    ours_path: str,
    reference_path: str,
    *,
    cells: list[str] | tuple[str, ...] | None = None,
    tolerances: dict[str, dict[str, float]] | None = None,
) -> dict[str, Any]:
    """Compare ``ours_path`` against ``reference_path`` for ``cells`` (every
    cell in ours when ``None``). See the module docstring for what is
    compared and how; the returned ``dict`` is the documented
    ``comparison`` block."""
    tolerances = {**DEFAULT_TOLERANCES, **(tolerances or {})}
    ours, ours_units = _load(ours_path, cells)
    names = list(cells) if cells is not None else sorted(ours)
    reference, reference_units = _load(reference_path, names)
    absent = [name for name in names if name not in ours]
    if absent:
        raise LibertyCompareError(
            f"'{ours_path}' does not define cell(s) {', '.join(absent)}"
        )

    accumulators = {name: _FieldAccumulator() for name in FIELDS}
    cell_reports = []
    summary_missing: list[str] = []
    for name in names:
        if name not in reference:
            summary_missing.append(f"{name}: not in the reference library")
            cell_reports.append(
                {
                    "name": name,
                    "arcs": [],
                    "leakage": None,
                    "missing": ["cell not in the reference library"],
                    "notes": [],
                }
            )
            continue
        report = _compare_cell(ours[name], reference[name], tolerances, accumulators)
        summary_missing.extend(f"{name}: {entry}" for entry in report["missing"])
        cell_reports.append(report)

    fields = {name: accumulators[name].summary(tolerances[name]) for name in FIELDS}
    compared_fields = [name for name, entry in fields.items() if entry["compared"]]
    return {
        "schema_version": SCHEMA_VERSION,
        "ours": os.path.abspath(ours_path),
        "reference": os.path.abspath(reference_path),
        # Declared units of each file; every compared value is normalised to
        # ns / pF / pJ / pW first.
        "units": {
            "ours": dict(ours_units.declared),
            "reference": dict(reference_units.declared),
        },
        "tolerances": {name: dict(tolerances[name]) for name in FIELDS},
        "cells": cell_reports,
        "summary": {
            "cell_count": len(names),
            "fields": fields,
            "missing": summary_missing,
            # True only when every field was compared at least once, every
            # compared point is within its tolerance, and nothing was missing.
            "within_tolerance": (
                not summary_missing
                and len(compared_fields) == len(FIELDS)
                and all(entry["within_tolerance"] for entry in fields.values())
            ),
        },
    }


class _FieldAccumulator:
    def __init__(self) -> None:
        self.compared = 0
        self.violations = 0
        self.max_abs: float | None = None
        self.max_rel: float | None = None
        self.worst: dict[str, Any] | None = None

    def add(self, entry: dict[str, Any], where: str) -> None:
        self.compared += 1
        if not entry["within_tolerance"]:
            self.violations += 1
        magnitude = abs(entry["delta"])
        if self.max_abs is None or magnitude > self.max_abs:
            self.max_abs = magnitude
        rel = entry["rel_delta"]
        if rel is not None and (self.max_rel is None or abs(rel) > self.max_rel):
            self.max_rel = abs(rel)
        # "Worst" = the point closest to (or furthest past) its own bound.
        score = entry["tolerance_used"]
        if self.worst is None or score > self.worst["tolerance_used"]:
            self.worst = {"where": where, **entry}

    def summary(self, tolerance: dict[str, float]) -> dict[str, Any]:
        return {
            "compared": self.compared,
            "violations": self.violations,
            "max_abs_delta": self.max_abs,
            "max_rel_delta": self.max_rel,
            "worst": self.worst,
            "tolerance": dict(tolerance),
            "within_tolerance": self.compared > 0 and self.violations == 0,
        }


def _point(ours: float, reference: float, tolerance: dict[str, float]) -> dict:
    delta = ours - reference
    bound = max(tolerance["rel"] * abs(reference), tolerance["abs"])
    return {
        "ours": ours,
        "reference": reference,
        "delta": delta,
        "rel_delta": delta / abs(reference) if reference != 0 else None,
        "bound": bound,
        # |delta| as a fraction of its bound: <= 1 passes.
        "tolerance_used": abs(delta) / bound if bound > 0 else float("inf"),
        "within_tolerance": abs(delta) <= bound,
    }


def _compare_cell(
    ours: CellData,
    reference: CellData,
    tolerances: dict[str, dict[str, float]],
    accumulators: dict[str, _FieldAccumulator],
) -> dict[str, Any]:
    missing: list[str] = []
    arcs = []
    keys = sorted(set(ours.timing) | set(ours.power))
    for key in keys:
        output_pin, related_pin = key
        tables_report: dict[str, Any] = {}
        for kind, ours_groups, ref_groups, fields in (
            ("timing", ours.timing, reference.timing, TIMING_FIELDS),
            ("internal_power", ours.power, reference.power, POWER_FIELDS),
        ):
            if key not in ours_groups:
                continue
            if key not in ref_groups:
                missing.append(
                    f"{kind} {related_pin}->{output_pin}: not in the reference"
                )
                continue
            for field_name in fields:
                ours_table = ours_groups[key].get(field_name)
                ref_table = ref_groups[key].get(field_name)
                if ours_table is None:
                    if ref_table is not None:
                        missing.append(
                            f"{field_name} {related_pin}->{output_pin}: in the "
                            "reference but not in ours"
                        )
                    continue
                if ref_table is None:
                    missing.append(
                        f"{field_name} {related_pin}->{output_pin}: not in the "
                        "reference"
                    )
                    continue
                tables_report[field_name] = _compare_table(
                    ours_table,
                    ref_table,
                    tolerances[field_name],
                    accumulators[field_name],
                    where=f"{ours.name} {related_pin}->{output_pin} {field_name}",
                )
        arcs.append(
            {
                "output_pin": output_pin,
                "related_pin": related_pin,
                "tables": tables_report,
            }
        )
    for key in sorted(set(reference.timing) - set(ours.timing)):
        missing.append(
            f"timing {key[1]}->{key[0]}: in the reference but not characterized"
        )

    leakage = _compare_leakage(ours, reference, tolerances, accumulators, missing)
    return {
        "name": ours.name,
        "arcs": arcs,
        "leakage": leakage,
        "missing": missing,
        "notes": ours.notes + reference.notes,
    }


def _compare_table(
    ours: Table,
    reference: Table,
    tolerance: dict[str, float],
    accumulator: _FieldAccumulator,
    *,
    where: str,
) -> dict[str, Any]:
    points = []
    interpolated = False
    for row_index, slew in enumerate(ours.index_1):
        ref_row = _axis_position(reference.index_1, slew)
        for col_index, load in enumerate(ours.index_2):
            ref_col = _axis_position(reference.index_2, load)
            if ref_row is not None and ref_col is not None:
                # On a reference grid node (our axis equal to, or a subset
                # of, the reference's): read the vendor value directly.
                ref_value = reference.values[ref_row][ref_col]
            else:
                ref_value = _bilinear(reference, slew, load)
                interpolated = True
            entry = _point(ours.values[row_index][col_index], ref_value, tolerance)
            accumulator.add(
                {"index_1": slew, "index_2": load, **entry},
                where,
            )
            points.append({"index_1": slew, "index_2": load, **entry})
    worst = max(points, key=lambda point: point["tolerance_used"])
    rels = [
        abs(point["rel_delta"]) for point in points if point["rel_delta"] is not None
    ]
    return {
        "interpolated": interpolated,
        "points": len(points),
        "violations": sum(1 for point in points if not point["within_tolerance"]),
        "max_abs_delta": max(abs(point["delta"]) for point in points),
        "max_rel_delta": max(rels) if rels else None,
        "mean_rel_delta": sum(rels) / len(rels) if rels else None,
        "worst": worst,
        "within_tolerance": all(point["within_tolerance"] for point in points),
    }


def _axis_position(axis: tuple[float, ...], value: float) -> int | None:
    """Index of ``value`` on ``axis`` (to a relative 1e-6, well inside the
    6 significant digits a Liberty writer renders), else ``None``."""
    for index, entry in enumerate(axis):
        if abs(entry - value) <= 1e-6 * max(abs(entry), abs(value), 1e-12):
            return index
    return None


def _bilinear(table: Table, x: float, y: float) -> float:
    """Bilinear inter-/extrapolation over ``table`` -- the same lookup
    ``native/statime``'s ``nldm.rs`` performs."""

    def bracket(axis: tuple[float, ...], value: float) -> tuple[int, int, float]:
        if len(axis) == 1:
            return 0, 0, 0.0
        upper = 1
        while upper < len(axis) - 1 and axis[upper] < value:
            upper += 1
        lower = upper - 1
        span = axis[upper] - axis[lower]
        return lower, upper, (value - axis[lower]) / span if span else 0.0

    i0, i1, tx = bracket(table.index_1, x)
    j0, j1, ty = bracket(table.index_2, y)
    v = table.values
    low = v[i0][j0] + (v[i0][j1] - v[i0][j0]) * ty
    high = v[i1][j0] + (v[i1][j1] - v[i1][j0]) * ty
    return low + (high - low) * tx


def _compare_leakage(
    ours: CellData,
    reference: CellData,
    tolerances: dict[str, dict[str, float]],
    accumulators: dict[str, _FieldAccumulator],
    missing: list[str],
) -> dict[str, Any]:
    states = []
    for when, value, ref_when, ref_value in match_leakage_states(
        ours, reference, missing
    ):
        entry = _point(value, ref_value, tolerances["leakage_power"])
        accumulators["leakage_power"].add(
            {"when": when, **entry}, f"{ours.name} leakage_power {when}"
        )
        states.append({"when": when, "reference_when": ref_when, **entry})

    total = None
    if ours.cell_leakage_power is not None:
        if reference.cell_leakage_power is None:
            missing.append("cell_leakage_power: not in the reference")
        else:
            total = _point(
                ours.cell_leakage_power,
                reference.cell_leakage_power,
                tolerances["cell_leakage_power"],
            )
            accumulators["cell_leakage_power"].add(
                dict(total), f"{ours.name} cell_leakage_power"
            )
    elif reference.cell_leakage_power is not None:
        missing.append("cell_leakage_power: in the reference but not in ours")
    if not ours.leakage and reference.leakage:
        missing.append("leakage_power: in the reference but not in ours")
    return {"states": states, "cell_leakage_power": total}
