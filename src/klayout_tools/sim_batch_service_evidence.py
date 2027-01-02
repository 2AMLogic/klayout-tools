"""Whether the rows a ``batch-service`` job returned support their verdicts.

The rollup counts each row's ``status`` as the worker wrote it. The worker
derives that status from the measured values and the request's limits, and the
client knows both, so it grades every value again with the same function
before the rows count for anything. Rows that fail are
``batch_report_invalid``: the job keeps its id and can be collected again.
"""

from __future__ import annotations

import math
from typing import TYPE_CHECKING, Any

from . import sim_on_absent, sim_supply_relative
from ._jsonnum import is_finite_number
from .sim_batch_contract import BatchError
from .sim_batch_failure import BATCH_REPORT_INVALID_CODE
from .sim_measurement_grading import _grade_measurement_value

if TYPE_CHECKING:
    from .sim_corner_point import CornerPoint

#: The forms whose limit a run without any crossing satisfies without a value.
_MARGIN_FORMS = ("transfer", "tian")
#: The margin is recomputed from a value that went through JSON unchanged, so
#: only the order of the arithmetic can differ.
_MARGIN_TOLERANCE = 1e-6


def _invalid(corner_id: str, what: str) -> BatchError:
    return BatchError(
        f"the batch report's row for unit {corner_id} {what}",
        code=BATCH_REPORT_INVALID_CODE,
    )


def _valueless_is_sound(status: str, spec: dict[str, Any]) -> bool:
    """Whether the request lets this measurement end ``status`` with no value."""
    if status == "absent":
        return spec.get("optional") is True
    if status == "not_reached":
        return spec.get("on_unreached") == "null"
    if status == "pass":
        return bool(spec.get("limits")) and any(spec.get(f) for f in _MARGIN_FORMS)
    return status in ("error", "inconclusive")


def _is_sound(entry: dict[str, Any], spec: dict[str, Any] | None) -> bool:
    """Whether ``entry``'s value and margin are numbers, and what the limits of
    ``spec`` make of them. ``error`` and ``inconclusive`` claim no result."""
    status, value, margin = entry["status"], entry.get("value"), entry.get("margin")
    if not all(
        number is None or is_finite_number(number) for number in (value, margin)
    ):
        return False
    if value is None:
        return margin is None and (spec is None or _valueless_is_sound(status, spec))
    if status in ("error", "inconclusive"):
        return True
    if status not in ("pass", "fail"):
        return False  # Nothing was measured, yet there is a value.
    if spec is None:
        return True
    expected, headroom, _ = _grade_measurement_value(spec, value)
    if status != expected or (margin is None) != (headroom is None):
        return False
    if margin is None or headroom is None:
        return True
    scale = max(abs(value), abs(margin), abs(headroom))
    return math.isclose(
        margin, headroom, rel_tol=0.0, abs_tol=scale * _MARGIN_TOLERANCE
    )


def _row_is_sound(row: dict[str, Any], opted: set[str]) -> bool:
    """Whether the row's own verdict follows from its measurements. An engine
    error or a diagnostic policy can make it worse than they are, never
    better."""
    verdicts = {entry["status"] for entry in row["measurements"]}
    if row["status"] == "pass":
        unevaluated = any(
            entry["status"] == "absent" and entry["name"].lower() in opted
            for entry in row["measurements"]
        )
        return not unevaluated and not verdicts & {"fail", "error", "inconclusive"}
    if row["status"] == "fail":
        return not verdicts or ("fail" in verdicts and "error" not in verdicts)
    return True


def check_rows(
    corners: list[dict[str, Any]],
    points: list[CornerPoint],
    specs: list[dict[str, Any]],
    *,
    capture_only: bool,
) -> None:
    """Refuse a job's rows unless each one answers every measurement the
    request asked for, once, with a value and a verdict that agree."""
    supplies = {point.corner_id: point.supply_v for point in points}
    for row in corners:
        corner_id = row["corner_id"]
        # A limit may be stated relative to the supply of the corner.
        resolved, _ = sim_supply_relative.resolve_limits(specs, supplies[corner_id])
        asked = {spec["name"].lower(): spec for spec in resolved}
        names = [entry["name"].lower() for entry in row["measurements"]]
        if len(set(names)) != len(names):
            raise _invalid(corner_id, "repeats a measurement")
        if row["status"] != "error" and not capture_only and asked.keys() - set(names):
            raise _invalid(corner_id, "lacks a measurement the request asked for")
        for entry in row["measurements"]:
            if not _is_sound(entry, asked.get(entry["name"].lower())):
                raise _invalid(
                    corner_id,
                    "has a measurement whose value does not support its verdict",
                )
        opted = {name for name, spec in asked.items() if sim_on_absent.opted(spec)}
        if not _row_is_sound(row, opted):
            raise _invalid(corner_id, "has a verdict its measurements do not support")
