"""Stamp physically covered markers for unrouted, single-pin DEF nets."""

from __future__ import annotations

import math
from collections.abc import Callable, Iterable, Iterator
from fractions import Fraction
from typing import Any

from ._region_limits import BOOLEAN_COORD_MAX, BOOLEAN_COORD_MIN
from .lef_header import read_lef_macro_pin_ports

#: The user-property key KLayout's own LEF/DEF reader records each DEF
#: ``COMPONENTS`` entry's **instance name** under, on the ``kdb.Instance`` it
#: places for that entry -- ``LEFDEFReaderConfiguration.instance_property_name``,
#: whose KLayout default is ``1`` (verified against klayout 0.30.10).
#: :func:`_merge_def_to_gds` never overrides it, exactly as it never overrides
#: ``net_property_name`` (the *shape* property id, coincidentally also ``1``,
#: that ``klt extract --def-net-names`` reads -- a different object kind, so
#: the two never collide).
#:
#: This is what makes a DEF ``NETS`` connection (``( <instance> <pin> )``)
#: resolvable to **one placement**: a standard cell's own pin geometry lives
#: in the macro cell every instance of that cell type shares, so the pin name
#: alone identifies nothing. See
#: :func:`stamp_single_pin_def_net_names` (issue #1488).
_DEF_INSTANCE_NAME_PROPERTY_ID = 1

#: Bucket side (dbu) of the accepted-marker index; a lookup-cost knob only.
_BUCKET_DBU = 64


class _AcceptedMarkers:
    """Keep every net's stamp in DEF order and index its box for coverage."""

    def __init__(self, coarsen_grid: int | None) -> None:
        self.coarsen_grid = coarsen_grid
        self.stamps: list[tuple[int, Any, str]] = []
        self._buckets: dict[tuple[int, int, int], list[Any]] = {}
        self._widest = 0

    def add(self, layer_index: int, box: Any, net_name: str) -> None:
        self.stamps.append((layer_index, box, net_name))
        key = (layer_index, box.left // _BUCKET_DBU, box.bottom // _BUCKET_DBU)
        self._buckets.setdefault(key, []).append(box)
        self._widest = max(self._widest, box.width())

    def touching(self, layer_index: int, box: Any) -> Iterator[Any]:
        # Markers are squares of a few sizes, so an earlier one can touch
        # this one only if its origin is at most the widest side below or
        # left of it.
        low_x = (box.left - self._widest) // _BUCKET_DBU
        low_y = (box.bottom - self._widest) // _BUCKET_DBU
        for x in range(low_x, box.right // _BUCKET_DBU + 1):
            for y in range(low_y, box.top // _BUCKET_DBU + 1):
                for previous in self._buckets.get((layer_index, x, y), ()):
                    if previous.touches(box):
                        yield previous


def _box_is_inside_drawn_geometry(
    kdb: Any, top_cell: Any, layer_index: int, box: Any, accepted: _AcceptedMarkers
) -> bool:
    """Test coverage by same-layer conductor and earlier accepted markers.

    The recursive query includes placed cells. Region subtraction handles
    paths, polygons and boxes, including a marker spanning abutting shapes.
    """
    covering = kdb.Region(top_cell.begin_shapes_rec_touching(layer_index, box))
    # Integer rounding at a diagonal conductor edge can make even an
    # edge-touching marker change the result of this subtraction.
    for earlier_box in accepted.touching(layer_index, box):
        covering.insert(earlier_box)
    return (kdb.Region(box) - covering).is_empty()


def _grid_step(manufacturing_grid_um: float | None, dbu: float) -> int | None:
    """The fewest ``dbu`` spanning a whole number of manufacturing grid steps:
    a coordinate is on the grid exactly when it is a multiple of this."""
    if manufacturing_grid_um is None or manufacturing_grid_um <= 0:
        return None
    ratio = Fraction(str(manufacturing_grid_um)) / Fraction(f"{dbu:.15g}")
    return ratio.numerator


def _lattice_squares(kdb: Any, point: Any, side: int) -> list[Any]:
    """The squares of the ``side`` lattice that contain or touch ``point``."""
    x0, y0 = side * (point.x // side), side * (point.y // side)
    # On a lattice line, either bordering square can carry the name.
    xs = (x0, x0 - side) if point.x == x0 else (x0,)
    ys = (y0, y0 - side) if point.y == y0 else (y0,)
    return [
        kdb.Box(x, y, x + side, y + side)
        for x in xs
        for y in ys
        if BOOLEAN_COORD_MIN <= x <= BOOLEAN_COORD_MAX - side
        and BOOLEAN_COORD_MIN <= y <= BOOLEAN_COORD_MAX - side
    ]


def _marker_boxes(
    kdb: Any,
    point: Any,
    coarsen_grid: int | None,
    lef_step: int = 1,
    grid_step: int | None = None,
) -> list[Any]:
    """The candidate marker boxes at the pin centre, in order of preference.

    Squares on the manufacturing grid (``grid_step`` dbu) come first. The
    stream-grid boxes follow, so a pin no on-grid square fits keeps its name.
    """
    if coarsen_grid is not None:
        boxes = _lattice_squares(kdb, point, coarsen_grid)
    else:
        # Keep the even-edged preference (#9197) and centred fallback when the
        # merge can write the marker as drawn.
        half = lef_step
        x0 = 2 * half * (point.x // (2 * half))
        y0 = 2 * half * (point.y // (2 * half))
        even_edged = kdb.Box(x0, y0, x0 + 2 * half, y0 + 2 * half)
        centred = kdb.Box(
            point.x - half, point.y - half, point.x + half, point.y + half
        )
        boxes = [even_edged] if even_edged == centred else [even_edged, centred]

    stream_step = coarsen_grid or lef_step
    if grid_step is None or stream_step % grid_step == 0:
        return boxes  # every candidate is already on the grid

    # An even-edged square first (#9197), then the smallest the grid allows,
    # which fits any on-grid rectilinear conductor around the pin centre.
    even_side = math.lcm(coarsen_grid or 2 * lef_step, grid_step)
    sides = sorted({even_side, math.lcm(stream_step, grid_step)}, reverse=True)
    on_grid = [box for side in sides for box in _lattice_squares(kdb, point, side)]
    return on_grid + boxes


def _routed_net_names(layout: Any, top_cell: Any, property_id: int) -> set[str]:
    named_by_routing: set[str] = set()
    for layer_index in layout.layer_indexes():
        for shape in top_cell.shapes(layer_index).each():
            value = shape.property(property_id)
            if isinstance(value, str) and value:
                named_by_routing.add(value)
    return named_by_routing


def _component_placements(top_cell: Any) -> dict[str, tuple[str, Any]]:
    placements: dict[str, tuple[str, Any]] = {}
    for inst in top_cell.each_inst():
        properties = inst.properties()
        component = (
            properties.get(_DEF_INSTANCE_NAME_PROPERTY_ID) if properties else None
        )
        if isinstance(component, str) and component:
            placements.setdefault(component, (inst.cell.name, inst.cplx_trans))
    return placements


def _lef_pin_ports(
    lef_paths: Iterable[str],
) -> dict[str, dict[str, list[dict[str, Any]]]]:
    pin_ports: dict[str, dict[str, list[dict[str, Any]]]] = {}
    for lef_path in lef_paths:
        try:
            pin_ports.update(read_lef_macro_pin_ports(lef_path))
        except OSError:
            continue
    return pin_ports


def _covered_marker(
    kdb: Any,
    layout: Any,
    top_cell: Any,
    trans: Any,
    ports: Iterable[dict[str, Any]],
    lef_to_gds: dict[str, tuple[int, int]],
    *,
    accepted: _AcceptedMarkers,
    lef_step: int = 1,
    grid_step: int | None = None,
) -> tuple[int, Any] | None:
    """Find the first covered marker box and its port layer in LEF order."""
    dbu = layout.dbu * lef_step
    for port in ports:
        gds_layer = lef_to_gds.get(port["layer"])
        if gds_layer is None:
            continue
        layer_index = layout.find_layer(*gds_layer)
        if layer_index is None:
            continue
        x0, y0, x1, y1 = port["bbox_um"]
        point = trans * kdb.Point(
            round((x0 + x1) / 2 / dbu) * lef_step,
            round((y0 + y1) / 2 / dbu) * lef_step,
        )
        for marker in _marker_boxes(
            kdb, point, accepted.coarsen_grid, lef_step, grid_step
        ):
            if _box_is_inside_drawn_geometry(
                kdb, top_cell, layer_index, marker, accepted
            ):
                return layer_index, marker
    return None


def _off_grid_markers(
    layout: Any,
    stamps: Iterable[tuple[int, Any, str]],
    manufacturing_grid_um: float | None,
    grid_step: int | None,
) -> list[dict[str, Any]]:
    """Describe the markers with a vertex off the manufacturing grid."""
    if grid_step is None:
        return []
    found = []
    for layer_index, box, net_name in stamps:
        edges = (box.left, box.bottom, box.right, box.top)
        if all(edge % grid_step == 0 for edge in edges):
            continue
        info = layout.get_info(layer_index)
        found.append(
            {
                "net": net_name,
                "layer": f"{info.layer}/{info.datatype}",
                "bbox_um": [round(edge * layout.dbu, 9) for edge in edges],
                "grid_um": manufacturing_grid_um,
            }
        )
    return sorted(found, key=lambda marker: marker["net"])


def off_grid_marker_warnings(def_net_names: dict[str, Any] | None) -> list[str]:
    """One response warning per off-grid marker the pass had to draw."""
    return [
        f"the single-pin net marker for '{marker['net']}' on layer "
        f"{marker['layer']} at {marker['bbox_um']} um is off the "
        f"{marker['grid_um']} um manufacturing grid (tech LEF "
        "MANUFACTURINGGRID), because conductor covers no on-grid square at the "
        f"pin centre; `klt precheck --grid-um {marker['grid_um']}` will report "
        "it as offgrid"
        for marker in (def_net_names or {}).get("off_grid_markers", [])
    ]


def stamp_single_pin_def_net_names(
    kdb: Any,
    *,
    layout: Any,
    top_cell: Any,
    def_path: str,
    lef_paths: Iterable[str],
    net_layers: Callable[[], dict[str, tuple[int, int]]],
    coarsen_grid: int | None = None,
    lef_step: int = 1,
    manufacturing_grid_um: float | None = None,
) -> dict[str, Any]:
    """Give every **unrouted single-pin** DEF net a shape carrying its own DEF
    net name, so ``klt extract --def-net-names`` can recover it (issue #1488).

    KLayout's LEF/DEF reader stamps ``net_property_name`` (shape property
    ``1``) only onto the routed-metal geometry it draws *in the top cell*
    from a ``NETS``/``SPECIALNETS`` record's ``ROUTED``/``NEW`` wires. A net
    with exactly one instance pin and nothing to route to -- a tie cell's
    output, a synthesis-inserted constant driver -- has no such wire, so
    nothing anywhere carried its name and ``--def-net-names`` fell back to
    extraction's synthesized ``$<id>``. That is not cosmetic: several
    structurally identical unnamed nets are exactly what makes ``klt lvs``
    report an ambiguous-pairing ``topology`` warning per net.

    Skip nets already named by top-cell routing. Resolve the remaining pin
    through its DEF instance, macro-local LEF port, and placement transform.
    Draw the name on a tiny top-cell marker only if existing conductor on
    the port layer covers the entire marker. For a coarser stream, try
    one-output-dbu squares at the pin centre on ``coarsen_grid`` (expressed
    in source dbu). Otherwise prefer the even-edged 2 dbu box (issue #9197)
    and fall back to the centred box. When those could be off
    ``manufacturing_grid_um``, squares on that grid are tried before them
    (issue #12379). Coverage includes previously accepted
    markers on the port layer. Deferring top-cell writes until after the
    last lookup keeps KLayout's shape index valid throughout (issue #11673).

    Returns ``{"single_pin_markers": <int>, "unresolved_single_pin_nets":
    [<net name>, ...]}``. A net lands in ``unresolved_single_pin_nets`` when
    any step above cannot be completed (no layer-map file to resolve the LEF
    ``PORT`` layer through, a macro/pin the LEF never declares, or no
    covered marker box at the pin centre) -- never an error: the merge
    still produces its GDS and that net simply keeps today's synthesized
    ``$<id>`` fallback downstream.

    The result also carries ``off_grid_markers`` (``net``, ``layer``,
    ``bbox_um``, ``grid_um``) when a pin could only be named by a marker off
    the manufacturing grid; the key is absent otherwise.
    """
    # Defer loading the extraction engine until the merge is running.
    from .extract import DEF_NET_NAME_PROPERTY_ID, def_net_instance_pins

    report: dict[str, Any] = {
        "single_pin_markers": 0,
        "unresolved_single_pin_nets": [],
    }

    single_pin_nets = {
        net_name: pins[0]
        for net_name, pins in def_net_instance_pins(def_path).items()
        if len(pins) == 1
    }
    if not single_pin_nets:
        return report

    named_by_routing = _routed_net_names(layout, top_cell, DEF_NET_NAME_PROPERTY_ID)
    pending = {
        net_name: connection
        for net_name, connection in single_pin_nets.items()
        if net_name not in named_by_routing
    }
    if not pending:
        return report

    placements = _component_placements(top_cell)
    pin_ports = _lef_pin_ports(lef_paths)
    lef_to_gds = net_layers()
    unresolved: list[str] = []
    accepted = _AcceptedMarkers(coarsen_grid)
    grid_step = _grid_step(manufacturing_grid_um, layout.dbu)
    for net_name, (component, pin_name) in pending.items():
        placement = placements.get(component)
        if placement is not None:
            macro, trans = placement
            ports = pin_ports.get(macro, {}).get(pin_name, [])
            marker = _covered_marker(
                kdb,
                layout,
                top_cell,
                trans,
                ports,
                lef_to_gds,
                accepted=accepted,
                lef_step=lef_step,
                grid_step=grid_step,
            )
            if marker is not None:
                accepted.add(*marker, net_name)
                continue
        unresolved.append(net_name)

    for layer_index, marker, net_name in accepted.stamps:
        shape = top_cell.shapes(layer_index).insert(marker)
        shape.set_property(DEF_NET_NAME_PROPERTY_ID, net_name)

    report["single_pin_markers"] = len(accepted.stamps)
    report["unresolved_single_pin_nets"] = sorted(unresolved)
    off_grid = _off_grid_markers(
        layout, accepted.stamps, manufacturing_grid_um, grid_step
    )
    if off_grid:
        report["off_grid_markers"] = off_grid
    return report
