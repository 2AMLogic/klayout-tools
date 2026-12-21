"""The ``symmetric_ct`` topology of the ``spiral_inductor`` generator (issue
#10069) and the device-recognition shapes both topologies draw.

A symmetric centre-tapped winding is two mirror-image half-windings on the
winding metal, one either side of a vertical channel about the cell's centre
line. Each half is an inward rectangle spiral -- nested rectangles inset by
``width + spacing`` a turn -- whose outer end lands on a multi-cut via to a
short lead on the underpass metal (the ``PLUS`` and ``MINUS`` terminals) and
whose inner end lands on a via to an underpass *bridge* crossing under the
legs between the two inner ends. The bridge's midpoint carries a third
landing up to the ``CT`` lead, which runs on the winding metal down the
channel to the cell's bottom edge. Every terminal therefore ends on ``y = 0``:
``PLUS`` bottom left and ``MINUS`` bottom right on the underpass metal, ``CT``
bottom centre on the winding metal -- the terminal contract of IHP's
``inductor3`` (``LA``/``LB`` on TopMetal1, ``LC`` on TopMetal2), which
:func:`recognition_shapes` draws.

The channel is the tap lead plus ``spacing_um`` on either side, so the bridge
and the tap landing are the only crossovers: nothing on either metal touches
what it should not, and the two halves and the bridge are one series winding
whose terminal-to-tap paths are mirror images, hence the same length. Plain
Python like :mod:`.gen_spiral_inductor`, whose primitives draw each half as
they draw the single-ended winding.
"""

from __future__ import annotations

from typing import Any

from .gen_spiral_inductor import (
    Box,
    Point,
    SpiralRules,
    landing_centre,
    landing_cuts,
    octagonal_centreline,
    polyline_length,
    snap_up,
    square_centreline,
    trace_outline,
    via_array,
    via_array_extent,
)

#: Request spellings: ``single`` (the default) and ``symmetric_ct``.
TOPOLOGIES = ("single", "symmetric_ct")

#: Accepted for ``symmetric_ct``; the report always echoes the canonical name.
TOPOLOGY_ALIASES = {"differential": "symmetric_ct"}


def _rectangle(box: Box) -> list[Point]:
    """A box as a counter-clockwise outline, the form every drawn shape takes."""
    x0, y0, x1, y1 = box
    return [(x0, y0), (x1, y0), (x1, y1), (x0, y1)]


def _bar(box: Box) -> list[Point]:
    """A tall box as a counter-clockwise outline whose first edge runs along
    its long axis, so a trace reader measures the bar end to end."""
    x0, y0, x1, y1 = box
    return [(x0, y0), (x0, y1), (x1, y1), (x1, y0)]


def symmetric_layout(params: dict[str, Any], rules: SpiralRules) -> dict[str, Any]:
    """Draw the symmetric centre-tapped winding in micrometres, bounding box at
    the origin (issue #10069).

    ``turns`` counts quarter turns of **one half-winding**. Returns the three
    winding-metal outlines (``PLUS`` half, ``MINUS`` half, ``CT`` lead) and the
    three underpass-metal outlines (``PLUS`` lead, ``MINUS`` lead, bridge), the
    via cut boxes, the ``PLUS`` half's centreline, the via count a side, the
    corner cut and innermost trim, each half-winding's outer and inner
    nominal rectangle, the five via landings, the three terminals and the path
    lengths. Raises :class:`GenError` when the halves leave no room for the
    inner opening, the centre line falls off the grid, or a landing or an
    octagonal corner cannot fit.
    """
    from .gen_base import GenError

    width = float(params["width_um"])
    grid = rules.grid_um
    diameter = params["outer_diameter_um"]
    steps = round(diameter / grid)
    if steps % 2:
        raise GenError(
            f"generator 'spiral_inductor': params.outer_diameter_um {diameter:g} um "
            f"must be an even multiple of the manufacturing grid, {grid:g} um, for a "
            "symmetric winding so the centre line the halves mirror about lands "
            "on grid; use an even grid multiple or topology 'single'"
        )
    width_steps = round(width / grid)
    spacing_steps = round(params["spacing_um"] / grid)
    pitch = width_steps + spacing_steps
    centre = steps // 2
    # The half-winding's centreline rectangle: from the outer leg's centreline
    # (x = width/2) to the legs beside the channel, which keep spacing_um from
    # the width-wide tap lead on the centre line.
    reach = centre - width_steps - spacing_steps
    span = reach - width_steps // 2
    height = steps - width_steps
    turns = float(params["turns"])
    legs = round(turns * 4)
    lengths = [(height if i % 2 == 0 else span) - pitch * (i // 2) for i in range(legs)]
    # The outer leg starts at y = 1.5 width instead of the bottom centreline,
    # where its landing sits clear of the marker strip below, and still ends
    # at the top centreline.
    lengths[0] -= width_steps
    build = width_steps + (turns - 1) * pitch
    inner = (width_steps + span - 2 * build, steps - 2 * build)
    if inner[0] <= 0 or inner[1] <= 0 or lengths[-1] <= 0 or lengths[-2] < pitch:
        raise GenError(
            f"generator 'spiral_inductor': params.turns {turns:g} per half-winding "
            "leaves no room for the inner opening or final leg (the innermost leg "
            "must keep spacing_um from the turn across the opening); use fewer "
            "turns or a larger outer_diameter_um"
        )
    scale = [length * grid for length in lengths]
    half = width / 2.0
    square = square_centreline(scale, (half, width + half))
    centreline, corner, trim, usable = square, 0.0, 0.0, scale[-1]
    if params["shape"] == "octagonal":
        centreline, corner, trim, usable = octagonal_centreline(
            square, scale, params, rules
        )
    count = landing_cuts(params, rules, usable)

    extent = steps * grid

    def mirror(p: Point) -> Point:
        return (extent - p[0], p[1])

    outline = trace_outline(centreline, half, grid)
    inner_plus = landing_centre(centreline, half)
    inner_minus = mirror(inner_plus)
    outer_plus, outer_minus = (half, 2 * width), (extent - half, 2 * width)
    tap = (extent / 2.0, inner_plus[1])
    lead_top = snap_up(
        2 * width + via_array_extent(count, rules) + rules.via_enclosure_um, grid
    )
    leads: list[Box] = [
        (0.0, 0.0, width, lead_top),
        (extent - width, 0.0, extent, lead_top),
    ]
    bridge: Box = (
        inner_plus[0] - half,
        inner_plus[1] - half,
        inner_minus[0] + half,
        inner_plus[1] + half,
    )
    tap_lead: Box = (tap[0] - half, 0.0, tap[0] + half, tap[1] + half)
    landings = (outer_plus, outer_minus, inner_plus, inner_minus, tap)
    winding_length = polyline_length(centreline)
    segments = {
        "outer_lead_um": 2 * width,
        "half_winding_um": winding_length - width,
        "bridge_um": tap[0] - inner_plus[0],
        "tap_lead_um": tap[1],
    }
    half_length = sum(
        segments[key] for key in ("outer_lead_um", "half_winding_um", "bridge_um")
    )
    return {
        "topology": "symmetric_ct",
        "winding_shapes": [
            outline,
            [mirror(p) for p in outline],
            _bar(tap_lead),
        ],
        "underpass_shapes": [*map(_rectangle, leads), _rectangle(bridge)],
        "via": [box for at in landings for box in via_array(at, count, rules)],
        "via_cuts_per_side": count,
        "centreline": centreline,
        "winding_length_um": winding_length,
        "tap_length_um": tap[1] + half,
        "half_outer_um": (width + span * grid, extent),
        "half_inner_um": (inner[0] * grid, inner[1] * grid),
        "corner_cut_um": corner,
        "innermost_trim_um": trim,
        "landings": dict(
            zip(
                ("plus", "minus", "inner_plus", "inner_minus", "ct"),
                (tuple(at) for at in landings),
                strict=True,
            )
        ),
        "segments": segments,
        "half_length_um": half_length,
        "plus": (half, 0.0),
        "minus": (extent - half, 0.0),
        "ct": (tap[0], 0.0),
    }


def recognition_shapes(
    params: dict[str, Any],
    layout: dict[str, Any],
    rules: SpiralRules,
    labels: tuple[str, ...],
) -> dict[str, Any]:
    """Device-recognition shapes over a drawn spiral, following the PDK rule
    :class:`~klayout_tools.decks.InductorDevice` transcribes: one marker over
    the winding and an edge pin on each terminal's lead, labelled ``labels``
    in port order. The marker starts a width of metal above the cell's bottom
    edge, so every terminal's lead survives the winding cut there. A
    single-ended winding brings ``MINUS`` out on the underpass metal, which the
    ``inductor2`` rule does not connect: a pad on the winding metal below the
    marker, tied to the underpass through a second via array, reaches it."""
    diameter, width = params["outer_diameter_um"], params["width_um"]
    half = width / 2.0
    terminals = ("plus", "minus", "ct") if "ct" in layout else ("plus", "minus")
    pins = [
        {
            "box": (x - half, width, x + half, width + half),
            "label": label,
            "label_point": (x, width + half / 2.0),
        }
        for (x, _), label in zip(
            (layout[key] for key in terminals), labels[: len(terminals)], strict=True
        )
    ]
    shapes: dict[str, Any] = {
        "marker": (0.0, width, diameter, diameter),
        "pins": pins,
        "device_text_point": (diameter / 2.0, diameter / 2.0),
    }
    if "ct" not in layout:
        minus_x = layout["minus"][0]
        shapes["minus_pad"] = (minus_x - half, 0.0, minus_x + half, width)
        shapes["minus_vias"] = via_array(
            (minus_x, half), layout["via_cuts_per_side"], rules
        )
    return shapes
