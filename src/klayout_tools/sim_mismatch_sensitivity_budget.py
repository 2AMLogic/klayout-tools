"""Budget reduction for ``klt sim``'s ``mismatch_sensitivity`` (issue #10179).

:mod:`klayout_tools.sim_mismatch_sensitivity` fans every PVT point out into a
nominal unit plus one ``+step``/``-step`` pair per probe; this module reduces
the finished corner reports back to one first-order budget per point:

- ``slope`` -- the signed central difference ``(plus - minus) / (2 * step)``
  with respect to the stated primitive input;
- ``contribution`` -- ``|slope| * sigma``, the probe's one-sigma share of the
  measurement (a magnitude; an explicitly zero model sigma gives exactly
  ``0.0`` whatever the slope); and
- ``sigma_total`` -- the quadrature sum of the contributions, treating the
  probed inputs as independent.

A term is *missing* when a reading failed or the model offers no sigma for
it. A point with a missing term is ``complete: false`` and reports
``sigma_total: null`` -- the sum over the terms that are available is kept
apart, as ``sigma_of_available_terms``, so a partial figure is never read as
the budget.
"""

from __future__ import annotations

import math
from typing import Any

from ._jsonnum import is_finite_number
from .sim_corner_report import requested_corner_id


def _reading(
    by_id: dict[Any, dict[str, Any]], corner_id: str, name: str
) -> dict[str, Any]:
    """``{corner_id, value}`` of one unit; ``value`` is ``None`` with a
    ``reason`` when the unit produced no usable reading."""
    corner = by_id.get(corner_id)
    entry = next(
        (m for m in (corner or {}).get("measurements") or [] if m.get("name") == name),
        None,
    )
    value = entry.get("value") if entry else None
    if corner is None:
        reason = "the unit did not run"
    elif corner.get("status") == "error":
        reason = "the unit's corner status is 'error'"
    elif not is_finite_number(value):
        reason = "the unit reported no finite value for the measurement"
    else:
        return {"corner_id": corner_id, "value": float(value)}
    return {"corner_id": corner_id, "value": None, "reason": reason}


def _term(
    plan: Any, index: int, base: dict[str, Any], by_id: dict[Any, dict[str, Any]]
) -> dict[str, Any]:
    """One probe's slope and contribution at one point."""
    probe = plan.probes[index]
    plus = _reading(by_id, base["units"][(index, 1)], plan.measurement)
    minus = _reading(by_id, base["units"][(index, -1)], plan.measurement)
    term: dict[str, Any] = {
        "instance": probe["instance"],
        "parameter": probe["parameter"],
        "step": probe["step"],
        "plus": plus,
        "minus": minus,
        "slope": None,
        "sigma": probe["sigma"],
        "contribution": None,
    }
    if plus["value"] is None or minus["value"] is None:
        failed = plus if plus["value"] is None else minus
        term["status"] = "failed_reading"
        term["reason"] = f"{failed['reason']} ({failed['corner_id']})"
        return term
    term["slope"] = (plus["value"] - minus["value"]) / (2 * probe["step"])
    if probe["sigma"] is None:
        term["status"] = "sigma_unavailable"
        term["reason"] = probe["sigma_reason"]
        return term
    # A magnitude: the sign lives in `slope`. A modelled-zero sigma gives an
    # exact 0.0 here whatever the slope.
    term["contribution"] = abs(term["slope"]) * probe["sigma"]
    term["status"] = "ok"
    return term


def _point_budget(
    plan: Any, base: dict[str, Any], by_id: dict[Any, dict[str, Any]]
) -> dict[str, Any]:
    nominal = _reading(by_id, base["units"][(None, 0)], plan.measurement)
    terms = [_term(plan, index, base, by_id) for index in range(len(plan.probes))]
    missing = [
        {"instance": t["instance"], "parameter": t["parameter"], "reason": t["reason"]}
        for t in terms
        if t["status"] != "ok"
    ]
    if nominal["value"] is None:
        missing.insert(0, {"term": "nominal", "reason": nominal["reason"]})
    available = math.sqrt(
        sum(t["contribution"] ** 2 for t in terms if t["contribution"] is not None)
    )
    return {
        **{key: value for key, value in base.items() if key != "units"},
        "nominal": nominal,
        "terms": terms,
        # Only a budget with every requested term is a total.
        "sigma_total": None if missing else available,
        "sigma_of_available_terms": available,
        "complete": not missing,
        "missing": missing,
    }


def reduce(plan: Any, corners: list[dict[str, Any]]) -> dict[str, Any]:
    """``{"points": [...], "complete": bool}`` for ``plan`` over ``corners``."""
    by_id = {requested_corner_id(corner): corner for corner in corners}
    points = [_point_budget(plan, base, by_id) for base in plan.bases]
    return {"points": points, "complete": all(point["complete"] for point in points)}
