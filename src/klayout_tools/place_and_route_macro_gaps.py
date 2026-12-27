"""Macro pin edges against the routing tracks of the gap they face (issue #10486).

A net on a hard macro's pin has to leave through the space in front of that
pin: the gap to the next macro, or to the die boundary. Once the pins that
open into a gap outnumber its routing tracks, global routing sends the rest
through the macro interiors and the route fails with
``route_blocked_gcell_overflow`` (issue #10149), one gap per attempt.

This module reports every such gap from the floorplan alone:

- :func:`macro_pin_gaps` classifies each LEF signal pin by the placed
  footprint edge its shapes touch, and by what lies in front of it: the
  nearest other macro, else the die boundary. Two edges that face each other
  share one gap and their pins are summed.
- :func:`gap_probe_lines` appends a probe to the floorplan script, after the
  checkpoint is written. It asks the engine for the free tracks FastRoute
  has in each gap, and for the pins the netlist actually wires. The track
  count is the engine's, not a pitch estimate, so it includes the tracks
  lost to the power grid and to the top signal layer beside an obstructed
  macro.
- :func:`macro_gap_fields` reads the probe's lines back into the floorplan
  stage entry's ``macro_pin_gaps`` block and announces each undersized gap;
  :func:`macro_gap_warnings` restates them in the response's ``warnings``.

For the route stage, :func:`pin_net_dump_lines` records which net each macro
pin is on, read from OpenDB just before ``global_route``, and
:func:`net_macro_pins` joins that record with the pin edges so the
blocked-GCell diagnostic can name the pin edge behind each net.

Limits: only pins whose shapes touch the footprint boundary are counted, with
LEF pin coordinates read relative to the footprint's lower-left corner
(``ORIGIN 0 0``). A run without ``request.power`` draws its met1 row rails at
the route stage, so the floorplan probe does not see them.
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from . import _warn
from ._tcl import tcl_literal
from .lef_header import parse_lef_header, parse_lef_macro_pin_ports
from .place_and_route_base import format_warning_line
from .place_and_route_layers import RouteLayerSettings, _signal_layer_range
from .place_and_route_macro_halo import _macro_footprint
from .place_and_route_pin_access import _NON_SIGNAL_USES

#: A pin shape this close to the footprint boundary sits on that edge (um).
_TOUCH_UM = 1e-6

_REPORT_MARKER = "KLT_MACRO_PIN_GAPS"
_GAP_MARKER = "KLT_MACRO_GAP"
_WIRED_MARKER = "KLT_MACRO_GAP_WIRED"
_FAILED_MARKER = "KLT_MACRO_GAPS_FAILED"
_WARNING = "macro pin gap (issue #10486): "

#: A macro-local point placed through each orientation, relative to the
#: placed footprint's lower-left corner; ``w``/``h`` are the LEF ``SIZE``.
#: Checked against OpenDB's placed pin boxes on OpenROAD
#: 26Q3-1510-g6cb3f2b704 for all eight orientations.
_PLACE_POINT = {
    "R0": lambda x, y, w, h: (x, y),
    "R90": lambda x, y, w, h: (h - y, x),
    "R180": lambda x, y, w, h: (w - x, h - y),
    "R270": lambda x, y, w, h: (y, w - x),
    "MX": lambda x, y, w, h: (x, h - y),
    "MY": lambda x, y, w, h: (w - x, y),
    "MXR90": lambda x, y, w, h: (y, x),
    "MYR90": lambda x, y, w, h: (h - y, w - x),
}

#: Per side: the box index of the edge coordinate, the outward sign, and the
#: box indices of the range along the edge.
_SIDES = {
    "north": (3, 1, (0, 2)),
    "south": (1, -1, (0, 2)),
    "east": (2, 1, (1, 3)),
    "west": (0, -1, (1, 3)),
}
#: The side that looks back at each side across a gap.
_OPPOSITE = {"north": "south", "south": "north", "east": "west", "west": "east"}


def _sized(macro: dict[str, Any]) -> bool:
    return macro["width_um"] is not None and macro["height_um"] is not None


def _placed_box(box: list[float], macro: dict[str, Any]) -> tuple[float, ...]:
    place = _PLACE_POINT[macro["orientation"]]
    w, h = macro["width_um"], macro["height_um"]
    (xa, ya), (xb, yb) = place(box[0], box[1], w, h), place(box[2], box[3], w, h)
    x0, y0 = macro["x_um"], macro["y_um"]
    return (x0 + min(xa, xb), y0 + min(ya, yb), x0 + max(xa, xb), y0 + max(ya, yb))


def macro_pin_sides(macro: dict[str, Any]) -> dict[str, dict[str, tuple[float, float]]]:
    """``{pin: {side: (low, high)}}`` for each LEF signal pin of a placed
    macro: the footprint sides its shapes touch, and on each the extent of
    those shapes along the edge (um, design coordinates).

    A pin no shape of which reaches the boundary maps to ``{}``. A macro
    without a LEF ``SIZE``, or whose LEF cannot be read, has no pins here.
    """
    if not _sized(macro):
        return {}
    try:
        with open(macro["lef"], encoding="utf-8", errors="replace") as handle:
            text = handle.read()
    except OSError:
        return {}
    master = macro.get("lef_master") or macro["cell_name"]
    signal = {
        pin["name"]
        for record in parse_lef_header(text)["macros"]
        if record["name"] == master
        for pin in record["pins"]
        if (pin["use"] or "").upper() not in _NON_SIGNAL_USES
    }
    footprint = _macro_footprint(macro)
    pins: dict[str, dict[str, tuple[float, float]]] = {}
    for pin, boxes in parse_lef_macro_pin_ports(text).get(master, {}).items():
        if pin not in signal:
            continue
        sides = pins.setdefault(pin, {})
        for box in boxes:
            placed = _placed_box(box["bbox_um"], macro)
            for side, (edge, _, (low, high)) in _SIDES.items():
                if abs(placed[edge] - footprint[edge]) > _TOUCH_UM:
                    continue
                span = sides.get(side, (placed[low], placed[high]))
                sides[side] = (min(span[0], placed[low]), max(span[1], placed[high]))
    return pins


def _faced(
    instance: str,
    side: str,
    span: tuple[float, float],
    footprints: dict[str, tuple[float, float, float, float]],
) -> tuple[str | None, float]:
    """The nearest macro in front of a pin, and its distance (um): the one
    whose footprint lies beyond the pin's edge and overlaps the pin's own
    extent along it. ``(None, 0.0)`` when the pin looks at the die boundary."""
    edge, sign, (low, high) = _SIDES[side]
    far = _SIDES[_OPPOSITE[side]][0]
    origin = footprints[instance][edge]
    nearest: tuple[float, str] | None = None
    for other, box in footprints.items():
        distance = sign * (box[far] - origin)
        if other == instance or distance < -_TOUCH_UM:
            continue
        if box[low] < span[1] and box[high] > span[0]:
            nearest = min(nearest or (distance, other), (distance, other))
    return (nearest[1], max(nearest[0], 0.0)) if nearest else (None, 0.0)


@dataclass(frozen=True)
class MacroGap:
    """One gap macro pins open into, and what the engine probe needs for it."""

    #: The ``macro_pin_gaps.gaps[]`` entry, its measured fields still ``null``.
    record: dict[str, Any]
    #: ``(horizontal, low, high, span_low, span_high)``: the gap's extent
    #: across (um, ``"die"`` for the die boundary) and its pins' extent along.
    extent: tuple[Any, ...]
    #: The pin names behind each ``record["edges"]`` entry, in that order.
    pins: tuple[tuple[str, ...], ...]


def macro_pin_gaps(macros: list[dict[str, Any]]) -> list[MacroGap]:
    """Every gap a macro's signal pins open into.

    Each record names the pin-bearing edges (``instance``, ``side``,
    ``pin_count``): both facing edges for a gap between two macros (the
    lower or left one first), one for a gap to the die boundary.
    ``gap_um`` is known here only between macros; the die boundary is the
    engine's to report, as are the pins the netlist wires and the tracks.
    """
    sized = [macro for macro in macros if _sized(macro)]
    footprints = {macro["instance"]: _macro_footprint(macro) for macro in sized}
    gaps: dict[tuple[Any, ...], dict[str, Any]] = {}
    for macro in sized:
        instance = macro["instance"]
        for pin, sides in macro_pin_sides(macro).items():
            for side, span in sides.items():
                other, distance = _faced(instance, side, span, footprints)
                near = (instance, side)
                far = (other, _OPPOSITE[side]) if other else None
                first = near if _SIDES[side][1] > 0 or far is None else far
                key = (first, far if first == near else near)
                gap = gaps.setdefault(
                    key, {"pins": {}, "span": span, "distance": distance}
                )
                gap["pins"].setdefault(near, []).append(pin)
                gap["span"] = (
                    min(gap["span"][0], span[0]),
                    max(gap["span"][1], span[1]),
                )
    ordered = sorted(gaps.items(), key=lambda item: (item[0][0], item[0][1] or ()))
    return [_gap_record(key, gap, footprints) for key, gap in ordered]


def _gap_record(
    key: tuple[Any, ...],
    gap: dict[str, Any],
    footprints: dict[str, tuple[float, float, float, float]],
) -> MacroGap:
    first, second = key
    edges = [edge for edge in key if edge is not None]
    pins = tuple(tuple(gap["pins"].get(edge, ())) for edge in edges)
    horizontal = first[1] in ("north", "south")
    # The gap's extent across: each named edge's own coordinate, and the die
    # boundary on the side no macro closes.
    extent = {
        _SIDES[side][1]: footprints[instance][_SIDES[side][0]]
        for instance, side in edges
    }
    record = {
        "kind": "macro" if second else "die",
        "direction": "horizontal" if horizontal else "vertical",
        "edges": [
            {
                "instance": instance,
                "side": side,
                "pin_count": len(names),
                "connected_pin_count": None,
            }
            for (instance, side), names in zip(edges, pins, strict=True)
        ],
        "pin_count": sum(len(names) for names in pins),
        "connected_pin_count": None,
        "gap_um": round(gap["distance"], 6) if second else None,
        "gcell_count": None,
        "tracks": None,
        "tracks_by_layer": None,
        "pins_exceed_tracks": None,
    }
    across = (horizontal, extent.get(1, "die"), extent.get(-1, "die"))
    return MacroGap(record, (*across, *gap["span"]), pins)


def _probe_calls(gaps: list[MacroGap]) -> list[str]:
    """The wired-pin counts first: ``klt_macro_gap_grid`` deletes the nets."""
    wired = [
        f"klt_macro_gap_wired {index} {position} {tcl_literal(edge['instance'])} "
        f"[list {' '.join(tcl_literal(name) for name in names)}]"
        for index, gap in enumerate(gaps)
        for position, (edge, names) in enumerate(
            zip(gap.record["edges"], gap.pins, strict=True)
        )
    ]
    tracks = [
        f"klt_macro_gap_tracks {index} {int(gap.extent[0])} "
        + " ".join(str(v if v == "die" else round(v, 6)) for v in gap.extent[1:])
        for index, gap in enumerate(gaps)
    ]
    return [*wired, "klt_macro_gap_grid", *tracks]


def gap_probe_lines(
    macros: list[dict[str, Any]],
    route_layers: RouteLayerSettings | None,
    cell_library: str,
    library: dict[str, Any] | None,
) -> list[str]:
    """Tcl appended to the floorplan script after ``write_db``: print the
    gap records, then the wired pins and the free tracks the engine has in
    each.

    The probe empties the design to build FastRoute's capacity grid under
    the route stage's own layer range and adjustments, so it must stay
    behind the checkpoint. It runs inside ``catch``: a failure costs the
    measured fields, never the stage. ``[]`` when no macro pin sits on an
    edge.
    """
    gaps = macro_pin_gaps(macros)
    if not gaps:
        return []
    records = json.dumps([gap.record for gap in gaps], separators=(",", ":"))
    lines = [f"puts {tcl_literal(f'{_REPORT_MARKER} {records}')}"]
    signal_range = _signal_layer_range(cell_library, library)
    if signal_range is None:
        reason = f"no verified signal routing range for cell_library '{cell_library}'"
        return [*lines, f"puts {tcl_literal(f'{_FAILED_MARKER} {reason}')}"]
    helpers = Path(__file__).with_suffix(".tcl").read_text(encoding="utf-8")
    return [
        *lines,
        *helpers.splitlines(),
        "if {[catch {",
        *(route_layers or RouteLayerSettings()).script_lines(signal_range),
        *_probe_calls(gaps),
        "} klt_macro_gap_error]} {",
        f'  puts "{_FAILED_MARKER} $klt_macro_gap_error"',
        "}",
    ]


def _measured(record: dict[str, Any], fields: list[str], wired: list[int]) -> None:
    low, high, cells, tracks, *by_layer = fields
    if record["gap_um"] is None:
        record["gap_um"] = round(float(high) - float(low), 6)
    for edge, count in zip(record["edges"], wired, strict=True):
        edge["connected_pin_count"] = count
    record["connected_pin_count"] = sum(wired)
    record["gcell_count"] = int(cells)
    record["tracks"] = int(tracks)
    record["tracks_by_layer"] = {
        layer: int(free)
        for layer, _, free in (item.partition("=") for item in by_layer)
    }
    # Abutting edges need no wire between them (issue #10154).
    record["pins_exceed_tracks"] = (
        record["gap_um"] > 0 and record["connected_pin_count"] > record["tracks"]
    )


def _probe_output(stdout: str) -> tuple[Any, dict[Any, Any], str | None]:
    """The gap records, the engine's lines keyed by gap (and edge) index,
    and the probe's failure reason, from a floorplan stage's stdout."""
    records = None
    lines: dict[Any, Any] = {}
    reason = None
    for line in stdout.splitlines():
        marker, _, rest = line.partition(" ")
        try:
            if marker == _REPORT_MARKER:
                records = json.loads(rest)
            elif marker == _GAP_MARKER:
                index, *fields = rest.split()
                lines[int(index)] = fields
            elif marker == _WIRED_MARKER:
                gap, edge, count = (int(field) for field in rest.split())
                lines[gap, edge] = count
            elif marker == _FAILED_MARKER:
                reason = rest.strip() or "the engine reported no cause"
        except ValueError:
            continue
    return records, lines, reason


def parse_gap_report(stdout: str) -> dict[str, Any] | None:
    """The ``macro_pin_gaps`` block from a floorplan stage's stdout, or
    ``None`` when the script carried no probe (no macro pin on an edge).

    ``status`` is ``"measured"`` when the engine reported every gap, else
    ``"unmeasured"`` with a ``reason``; an unmeasured gap keeps its edges
    and LEF pin counts with ``null`` measured fields.
    """
    records, lines, reason = _probe_output(stdout)
    if records is None:
        return None
    for index, record in enumerate(records):
        try:
            wired = [lines[index, edge] for edge in range(len(record["edges"]))]
            _measured(record, lines[index], wired)
        except (KeyError, ValueError):
            reason = reason or "the engine printed no measurement for a gap"
    return {
        "status": "unmeasured" if reason else "measured",
        "reason": reason,
        "undersized_count": sum(1 for r in records if r["pins_exceed_tracks"]),
        "gaps": records,
    }


def _gap_warning(gap: dict[str, Any]) -> str:
    edges = [
        f"{edge['instance']}.{edge['side']} ({edge['connected_pin_count']} of "
        f"{edge['pin_count']} pins wired)"
        for edge in gap["edges"]
    ]
    if gap["kind"] == "macro":
        facing = f"{' and '.join(edges)} face each other"
    else:
        facing = f"{edges[0]} faces the die boundary"
    cell = "row" if gap["direction"] == "horizontal" else "column"
    cells = f"{cell} offers" if gap["gcell_count"] == 1 else f"{cell}s offer"
    layers = ", ".join(f"{k} {v}" for k, v in gap["tracks_by_layer"].items())
    return (
        f"{_WARNING}{facing} across {gap['gap_um']:g} um: "
        f"{gap['gcell_count']} whole GCell {cells} {gap['tracks']} "
        f"{gap['direction']} routing tracks ({layers or 'no signal layer'}) for "
        f"{gap['connected_pin_count']} wired pins. Nets that find no track there "
        "are routed through macro interiors and fail global routing with "
        "route_blocked_gcell_overflow; widen the gap or move pins to an edge "
        "with more room (stages[0].macro_pin_gaps)"
    )


def _block_warnings(block: dict[str, Any] | None) -> list[str]:
    if block is None:
        return []
    warnings = [_gap_warning(gap) for gap in block["gaps"] if gap["pins_exceed_tracks"]]
    if block["status"] == "unmeasured":
        warnings.append(
            f"{_WARNING}the routing tracks in the gaps the macro pins face were "
            f"not measured: {block['reason']}. stages[0].macro_pin_gaps still "
            "lists each edge's pin count"
        )
    return warnings


def macro_gap_fields(stage: str, completed: Any) -> dict[str, Any]:
    """The floorplan stage entry's ``macro_pin_gaps`` field, from that
    stage's stdout; ``{}`` for every other stage.

    Each warning is written to stderr here, before placement starts: a
    route that fails never assembles a response to carry it. ``completed``
    is duck-typed on ``stdout``.
    """
    if stage != "floorplan":
        return {}
    block = parse_gap_report(completed.stdout or "")
    for warning in _block_warnings(block):
        _warn.warn(format_warning_line(warning))
    return {"macro_pin_gaps": block}


def macro_gap_warnings(stages: list[dict[str, Any]]) -> list[str]:
    """The response ``warnings`` slice: one entry per undersized gap in the
    floorplan stage entry, which a resumed run replays from its record."""
    return _block_warnings(stages[0].get("macro_pin_gaps") if stages else None)


def pin_net_path(output_dir: str, hdl_toplevel: str) -> str:
    """Where the route stage records each macro pin's net."""
    return os.path.join(output_dir, f"{hdl_toplevel}_route_macro_pin_nets.tsv")


def pin_net_dump_lines(
    macros: list[dict[str, Any]], output_dir: str, hdl_toplevel: str
) -> list[str]:
    """Route-stage Tcl, before ``global_route``: write ``instance``,
    ``pin`` and ``net`` (tab-separated) for every signal pin of the request's
    macros. The nets are OpenDB's own at that point, so buffers inserted
    since the netlist are already accounted for. ``[]`` without macros."""
    if not macros:
        return []
    names = " ".join(tcl_literal(macro["instance"]) for macro in macros)
    path = tcl_literal(pin_net_path(output_dir, hdl_toplevel))
    return [
        f"set klt_pin_nets [open {path} w]",
        f"foreach klt_name [list {names}] {{",
        "  set klt_inst [[ord::get_db_block] findInst $klt_name]",
        '  if {$klt_inst eq "NULL"} continue',
        "  foreach klt_iterm [$klt_inst getITerms] {",
        "    set klt_net [$klt_iterm getNet]",
        '    if {$klt_net eq "NULL" || [$klt_net isSpecial]} continue',
        "    set klt_pin [[$klt_iterm getMTerm] getName]",
        '    puts $klt_pin_nets "$klt_name\\t$klt_pin\\t[$klt_net getName]"',
        "  }",
        "}",
        "close $klt_pin_nets",
    ]


def net_macro_pins(
    output_dir: str, hdl_toplevel: str, macros: list[dict[str, Any]]
) -> dict[str, list[dict[str, Any]]] | None:
    """``{net: [{instance, pin, side}]}`` from the route stage's record: the
    macro pins on each net and the footprint side each sits on (``null`` for
    a pin that touches no edge; one entry per side for a corner pin).

    ``{}`` for a request without macros; ``None`` when the request has
    macros and the record cannot be read.
    """
    if not macros:
        return {}
    try:
        with open(pin_net_path(output_dir, hdl_toplevel), encoding="utf-8") as handle:
            rows = [line.rstrip("\n").split("\t") for line in handle]
    except OSError:
        return None
    sides = {macro["instance"]: macro_pin_sides(macro) for macro in macros}
    nets: dict[str, list[dict[str, Any]]] = {}
    for row in rows:
        if len(row) != 3:
            continue
        instance, pin, net = row
        on: list[str | None] = [*sorted(sides.get(instance, {}).get(pin, {}))]
        for side in on or [None]:
            nets.setdefault(net, []).append(
                {"instance": instance, "pin": pin, "side": side}
            )
    return nets
