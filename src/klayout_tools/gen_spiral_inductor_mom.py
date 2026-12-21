"""Whether ``klt mom`` can solve a generated spiral's L/R (issue #10068).

``klt mom`` with ``compute_inductance: true`` reads a winding drawn as one
polygon as a constant-width trace (``docs/cli/mom.md``, "Windings with
45-degree segments") and refuses it unless every leg is bar-shaped and the
width is constant. This module applies the same two tests to the outline the
generator draws, so the response can say at generation time whether the
winding is inside the solver's range and, when it is not, what to change:

- **bar-shaped legs** -- each centreline leg at least
  :data:`MIN_BAR_ASPECT_RATIO` times the larger of its width and the metal's
  film thickness (``native/mom/src/geometry.rs`` ``MIN_BAR_ASPECT_RATIO``);
- **constant width** -- each leg's two side readings, and each leg against
  the first, within :data:`WIDTH_TOL` of each other
  (``native/mom/src/geometry/polygon_path.rs`` ``WIDTH_TOL``). A 45-degree
  leg's sides are grid-rounded, so a narrow octagonal winding on a coarse
  grid can miss it;
- **one polygon** -- ``recognition_marker`` adds a second shape (the
  ``MINUS`` pad) on the winding metal, which the solver refuses.

The legs and widths are read from the outline exactly as the solver reads
them: corner ``k`` pairs outline vertex ``k`` with vertex ``m - 1 - k``, the
electrical vertex is their midpoint, and a leg's width is the mean distance
of its far side's two ends from its near side. Pure: no ``klayout`` import.
"""

from __future__ import annotations

import math
from typing import Any

from .gen_spiral_inductor import Point, snap_up

#: ``klt mom``'s minimum bar aspect ratio (``MIN_BAR_ASPECT_RATIO``).
MIN_BAR_ASPECT_RATIO = 3.0

#: ``klt mom``'s relative width tolerance for one trace (``WIDTH_TOL``).
WIDTH_TOL = 0.01

#: Margin (um, and relative) by which a leg must clear either test: the
#: solver compares in floating point, so a leg exactly at a limit can fall
#: either side of it and is reported as outside the range.
_MARGIN = 1e-6

_SQRT2 = math.sqrt(2.0)


def _legs(outline: list[Point]) -> list[tuple[float, float, float, bool]] | None:
    """``(length, width, width deviation, diagonal)`` of every leg of a
    constant-width trace outline as the solver decomposes it.

    When an inner octagonal miter collapses on the grid, KLayout and the
    solver remove its coincident vertices. The corresponding outer edge
    survives, so the two sides no longer have matching legs. The generator
    still draws a valid polygon, but there is no paired trace to measure.
    """
    cleaned = [point for i, point in enumerate(outline) if point != outline[i - 1]]
    if len(cleaned) != len(outline):
        return None
    m = len(cleaned)
    n = (m - 2) // 2
    p = cleaned[: n + 1]
    q = cleaned[n + 1 :][::-1]
    legs = []
    for k in range(n):
        a0, a1, b0, b1 = p[k], p[k + 1], q[k + 1], q[k]
        ex, ey = a1[0] - a0[0], a1[1] - a0[1]
        span = math.hypot(ex, ey)
        ux, uy = ex / span, ey / span
        w0 = abs(ux * (b0[1] - a0[1]) - uy * (b0[0] - a0[0]))
        w1 = abs(ux * (b1[1] - a1[1]) - uy * (b1[0] - a1[0]))
        if min(w0, w1) <= 0.0:
            return None
        start = ((a0[0] + b1[0]) / 2.0, (a0[1] + b1[1]) / 2.0)
        end = ((a1[0] + b0[0]) / 2.0, (a1[1] + b0[1]) / 2.0)
        legs.append(
            (
                math.dist(start, end),
                (w0 + w1) / 2.0,
                abs(w0 - w1),
                abs(ex) > 1e-9 and abs(ey) > 1e-9,
            )
        )
    return legs


def diagonal_width_um(width_um: float, grid_um: float) -> float:
    """The drawn width of a 45-degree leg of a ``width_um`` winding: each
    side's ``x +- y`` intercept is rounded up to the grid
    (:func:`~klayout_tools.gen_spiral_inductor.trace_outline`)."""
    return 2.0 * snap_up(width_um / 2.0 * _SQRT2, grid_um) / _SQRT2


def _within_width_tol(width_um: float, grid_um: float) -> bool:
    excess = diagonal_width_um(width_um, grid_um) - width_um
    return excess <= (WIDTH_TOL - _MARGIN) * width_um


def min_octagonal_width_um(width_um: float, grid_um: float) -> float:
    """The narrowest width at or above ``width_um`` (in twice-grid steps)
    whose grid-rounded 45-degree legs stay within :data:`WIDTH_TOL`; every
    width from ``sqrt(2) * grid / WIDTH_TOL`` up is."""
    step = 2.0 * grid_um
    width = snap_up(width_um, step)
    while not _within_width_tol(width, grid_um):
        width += step
    return round(width / step) * step


def film_thickness_um(pdk_info: dict[str, Any], lef_layer: str) -> float:
    """The larger of the curated film used by ``stackup_from_pdk`` and any
    ``THICKNESS`` a resolved install's tech LEFs declare for the layer."""
    from .gen_spiral_inductor_model import tech_lefs
    from .lef_header import parse_lef_header
    from .pdk_stackup import stackup

    resolved = stackup(variant=pdk_info["variant"], root=pdk_info["root"])
    curated = next(
        layer["curated_thickness_um"]
        for layer in resolved["conductors"]
        if layer["lef_layer"] == lef_layer
    )
    readings: list[float] = [curated]
    for path in tech_lefs(pdk_info["assets"].get("libs_ref")):
        try:
            with open(path, encoding="utf-8", errors="replace") as handle:
                text = handle.read()
        except OSError:
            continue
        readings.extend(
            layer["thickness_um"]
            for layer in parse_lef_header(text)["layers"]
            if layer["name"] == lef_layer and layer["thickness_um"] is not None
        )
    return max(readings)


def mom_report(
    params: dict[str, Any],
    layout: dict[str, Any],
    grid_um: float,
    thickness_um: float,
) -> dict[str, Any]:
    """The ``inductor.mom`` block: whether ``klt mom`` can solve this
    winding's L/R, the margins it is judged by, and an actionable ``issues``
    entry for each test it fails. ``thickness_um`` is the larger of the
    curated film and the install's declared film thickness readings."""
    width = float(params["width_um"])
    legs = _legs(layout["winding"])
    if legs is None:
        return {
            "compatible": False,
            "shortest_leg_um": None,
            "max_thickness_um": None,
            "thickness_um": thickness_um,
            "width_deviation": None,
            "issues": [
                "a corner collapses on the manufacturing grid, so the cleaned "
                "outline does not have two facing sides for klt mom; use a "
                "larger outer_diameter_um, fewer turns, a narrower width_um "
                "or shape 'square'"
            ],
        }
    shortest = min(length for length, *_ in legs)
    first = legs[0][1]
    deviation = max(
        max(spread / leg_width, abs(leg_width - first) / first)
        for _, leg_width, spread, _ in legs
    )
    short, length, leg_width, diagonal = max(
        (MIN_BAR_ASPECT_RATIO * max(w, thickness_um) - span, span, w, slanted)
        for span, w, _, slanted in legs
    )
    issues = []
    if short > -_MARGIN:
        kind = "45-degree corner leg" if diagonal else "leg"
        fix = (
            "a larger outer_diameter_um, fewer turns or a narrower width_um "
            "(the corner legs grow with the innermost turn), or shape 'square'"
            if params["shape"] == "octagonal"
            else "a larger outer_diameter_um or fewer turns"
        )
        issues.append(
            f"a {kind} is {length:.4f} um long, under {MIN_BAR_ASPECT_RATIO:g}x "
            f"the larger of its width {leg_width:.4f} um and film thickness "
            f"{thickness_um:g} um, so klt mom refuses "
            f"it as not bar-shaped; use {fix}"
        )
    if deviation > WIDTH_TOL - _MARGIN:
        issues.append(
            f"the grid-rounded 45-degree legs are "
            f"{diagonal_width_um(width, grid_um):.4f} um wide against width_um "
            f"{width:g} um, beyond klt mom's {WIDTH_TOL:.0%} constant-width "
            f"tolerance; use width_um >= {min_octagonal_width_um(width, grid_um):g} "
            "um or shape 'square'"
        )
    if params.get("recognition_marker"):
        issues.append(
            "recognition_marker draws the MINUS pad on the winding metal beside "
            "the winding, and klt mom reads a winding from one polygon per "
            "conductor; solve the same request with recognition_marker false"
        )
    return {
        "compatible": not issues,
        "shortest_leg_um": shortest,
        "max_thickness_um": shortest / MIN_BAR_ASPECT_RATIO,
        "thickness_um": thickness_um,
        "width_deviation": deviation,
        "issues": issues,
    }


def mom_warnings(report: dict[str, Any]) -> list[str]:
    """Top-level response warnings for an ``inductor.mom`` block."""
    return [
        "spiral_inductor: klt mom cannot solve this winding's L/R "
        f"(compute_inductance): {issue}"
        for issue in report["issues"]
    ]
