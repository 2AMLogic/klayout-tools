"""Whether ``klt mom`` can solve a generated spiral's L/R (issues #10068,
#10069).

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

A symmetric centre-tapped winding is three polygons on the winding metal
(two half-windings and the ``CT`` lead) joined through the underpass bridge,
so the solver refuses the device as drawn; :func:`mom_report` then reports
each winding-metal segment on its own, and the response names the segment
each result would describe.

The legs and widths are read from the outline exactly as the solver reads
them: corner ``k`` pairs outline vertex ``k`` with vertex ``m - 1 - k``, the
electrical vertex is their midpoint, and a leg's width is the mean distance
of its far side's two ends from its near side. Pure: no ``klayout`` import.
"""

from __future__ import annotations

import math
from typing import Any

from .gen_spiral_inductor import Point, polygon_area, snap_up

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


def trace_report(
    outline: list[Point],
    shape: str,
    width_um: float,
    grid_um: float,
    thickness_um: float,
) -> dict[str, Any]:
    """The solver's tests on one constant-width trace outline: the margins it
    is judged by and an actionable ``issues`` entry for each test it fails.
    ``thickness_um`` is the larger of the curated film and the install's
    declared film thickness readings."""
    legs = _legs(outline)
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
            if shape == "octagonal"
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
            f"{diagonal_width_um(width_um, grid_um):.4f} um wide against width_um "
            f"{width_um:g} um, beyond klt mom's {WIDTH_TOL:.0%} constant-width "
            f"tolerance; use width_um >= {min_octagonal_width_um(width_um, grid_um):g} "
            "um or shape 'square'"
        )
    return {
        "compatible": not issues,
        "shortest_leg_um": shortest,
        "max_thickness_um": shortest / MIN_BAR_ASPECT_RATIO,
        "thickness_um": thickness_um,
        "width_deviation": deviation,
        "issues": issues,
    }


def mom_report(
    params: dict[str, Any],
    layout: dict[str, Any],
    grid_um: float,
    thickness_um: float,
) -> dict[str, Any]:
    """The ``inductor.mom`` block: whether ``klt mom`` can solve this
    winding's L/R, the margins it is judged by, and an actionable ``issues``
    entry for each test it fails. A single-ended winding is one trace; a
    symmetric one is reported per winding-metal segment under ``segments``,
    since the solver takes one polygon per conductor."""
    if layout.get("topology") == "symmetric_ct":
        return _tapped_report(params, layout, grid_um, thickness_um)
    report = trace_report(
        layout["winding"],
        params["shape"],
        float(params["width_um"]),
        grid_um,
        thickness_um,
    )
    if params.get("recognition_marker"):
        report["issues"].append(
            "recognition_marker draws the MINUS pad on the winding metal beside "
            "the winding, and klt mom reads a winding from one polygon per "
            "conductor; solve the same request with recognition_marker false"
        )
    report["compatible"] = not report["issues"]
    return report


def _tapped_report(
    params: dict[str, Any],
    layout: dict[str, Any],
    grid_um: float,
    thickness_um: float,
) -> dict[str, Any]:
    """The symmetric winding's ``mom`` block: the device is outside the
    solver's one-polygon-per-conductor model, and each winding-metal segment
    is reported alone with the length the solver would integrate."""
    length = layout["winding_length_um"]
    segments = []
    for name, describes, outline, length_um in (
        (
            "plus_half",
            "the isolated PLUS half-winding polygon, end cap to end cap",
            layout["winding_shapes"][0],
            length,
        ),
        (
            "minus_half",
            "the isolated MINUS half-winding polygon, end cap to end cap",
            layout["winding_shapes"][1],
            length,
        ),
        (
            "ct_lead",
            "the isolated CT lead polygon, end cap to end cap",
            layout["winding_shapes"][2],
            layout["tap_length_um"],
        ),
    ):
        segments.append(
            {
                "name": name,
                "describes": describes,
                "length_um": length_um,
                "area_um2": polygon_area(outline),
                "bbox_um": dict(
                    zip(
                        ("x0", "y0", "x1", "y1"),
                        (
                            min(p[0] for p in outline),
                            min(p[1] for p in outline),
                            max(p[0] for p in outline),
                            max(p[1] for p in outline),
                        ),
                        strict=True,
                    )
                ),
                **trace_report(
                    outline,
                    params["shape"],
                    float(params["width_um"]),
                    grid_um,
                    thickness_um,
                ),
            }
        )
    judged = [segment for segment in segments if segment["shortest_leg_um"] is not None]
    shortest = min((s["shortest_leg_um"] for s in judged), default=None)
    return {
        "compatible": False,
        "shortest_leg_um": shortest,
        "max_thickness_um": (
            None if shortest is None else shortest / MIN_BAR_ASPECT_RATIO
        ),
        "thickness_um": thickness_um,
        "width_deviation": (
            None if not judged else max(s["width_deviation"] for s in judged)
        ),
        "issues": [
            "the symmetric_ct winding is three polygons on the winding metal "
            "(the two half-windings and the CT lead) joined through the "
            "underpass bridge, and klt mom reads one series trace from one "
            "polygon per conductor; solve a segment alone -- klt clip its "
            "bbox_um out of the winding, or name only the winding metal after "
            "removing the other two -- each segments[] entry reports that "
            "segment's own range"
        ],
        "segments": segments,
    }


def mom_warnings(report: dict[str, Any]) -> list[str]:
    """Top-level response warnings for an ``inductor.mom`` block."""
    warnings = [
        "spiral_inductor: klt mom cannot solve this winding's L/R "
        f"(compute_inductance): {issue}"
        for issue in report["issues"]
    ]
    for segment in report.get("segments", []):
        warnings.extend(
            f"spiral_inductor: klt mom cannot solve the {segment['name']} "
            f"segment's L/R (compute_inductance): {issue}"
            for issue in segment["issues"]
        )
    return warnings
