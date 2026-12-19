"""Stamp physically covered markers for unrouted, single-pin DEF nets."""

from __future__ import annotations

from collections.abc import Callable, Iterable
from typing import Any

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

#: Half-width, in database units, of the marker box
#: :func:`stamp_single_pin_def_net_names` draws to carry an unrouted
#: single-pin net's DEF name. Deliberately tiny (a 2 dbu square, i.e. 2 nm on
#: a 0.001 um-dbu PDK) *and* only ever drawn where the merged layout already
#: has drawn conductor covering it, so the marker is a geometric no-op: every
#: consumer of the merged GDS -- DRC, LVS, extraction's own region merge --
#: sees exactly the same merged polygons it saw before, and the marker
#: contributes only its shape property. Its edges are even in source dbu
#: (issue #9197): a stream at twice the source dbu (a 0.0005 um DEF
#: composed at 0.001 um) halves every coordinate, and an odd edge is the
#: one thing that coarsening cannot do exactly -- `klt gen-compose` refuses
#: the whole block over it.
_SINGLE_PIN_NET_MARKER_HALF_DBU = 1


def _box_is_inside_drawn_geometry(
    kdb: Any, top_cell: Any, layer_index: int, box: Any
) -> bool:
    """Whether ``box`` lies entirely within geometry already drawn on
    ``layer_index`` somewhere under ``top_cell`` (recursively, i.e. including
    a placed standard cell's own shapes).

    Region-based rather than a per-shape point test so paths, polygons and
    boxes are all handled identically, and so a box straddling two abutting
    shapes still counts as covered. Bounded to the shapes actually touching
    ``box`` (a tiny marker square), so this is a cheap region query, not a
    full-layer flatten.
    """
    covering = kdb.Region(top_cell.begin_shapes_rec_touching(layer_index, box))
    return (kdb.Region(box) - covering).is_empty()


def _marker_boxes(kdb: Any, point: Any, half: int) -> list[Any]:
    """The ``2 * half``-dbu marker boxes to try for a pin centre ``point``,
    best first.

    The even-edged one comes first: the box centred on ``point``, moved so
    each lower edge sits on the even source-dbu coordinate at or below the
    centre (issue #9197). That *is* the centred box for an odd centre and
    the same box shifted +1 dbu on each even axis otherwise. The centred box
    follows only when the two differ, as the fallback for an even-edged box
    the drawn conductor does not cover.
    """
    centred = kdb.Box(point.x - half, point.y - half, point.x + half, point.y + half)
    x0, y0 = 2 * (point.x // 2), 2 * (point.y // 2)
    even_edged = kdb.Box(x0, y0, x0 + 2 * half, y0 + 2 * half)
    return [even_edged] if even_edged == centred else [even_edged, centred]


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


def _stamp_pin(
    kdb: Any,
    layout: Any,
    top_cell: Any,
    net_name: str,
    property_id: int,
    trans: Any,
    ports: Iterable[dict[str, Any]],
    lef_to_gds: dict[str, tuple[int, int]],
) -> bool:
    """Stamp the first port with drawn conductor covering a marker box at
    its centre (even-edged first, the centred box as the fallback)."""
    half = _SINGLE_PIN_NET_MARKER_HALF_DBU
    dbu = layout.dbu
    for port in ports:
        gds_layer = lef_to_gds.get(port["layer"])
        if gds_layer is None:
            continue
        layer_index = layout.find_layer(*gds_layer)
        if layer_index is None:
            continue
        x0, y0, x1, y1 = port["bbox_um"]
        point = trans * kdb.Point(
            round((x0 + x1) / 2 / dbu), round((y0 + y1) / 2 / dbu)
        )
        for marker in _marker_boxes(kdb, point, half):
            if not _box_is_inside_drawn_geometry(kdb, top_cell, layer_index, marker):
                continue
            shape = top_cell.shapes(layer_index).insert(marker)
            shape.set_property(property_id, net_name)
            return True
    return False


def stamp_single_pin_def_net_names(
    kdb: Any,
    *,
    layout: Any,
    top_cell: Any,
    def_path: str,
    lef_paths: Iterable[str],
    net_layers: Callable[[], dict[str, tuple[int, int]]],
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
    the port layer covers the entire marker. The marker is the even-edged
    2 dbu box nearest the pin centre, so a stream at twice the source dbu
    takes it exactly (issue #9197); the box centred on the pin is used only
    where the conductor covers no even-edged one. The original polygons and
    connectivity are preserved.

    Returns ``{"single_pin_markers": <int>, "unresolved_single_pin_nets":
    [<net name>, ...]}``. A net lands in ``unresolved_single_pin_nets`` when
    any step above cannot be completed (no layer-map file to resolve the LEF
    ``PORT`` layer through, a macro/pin the LEF never declares, a pin whose
    centre is not covered by drawn geometry) -- never an error: the merge
    still produces its GDS and that net simply keeps today's synthesized
    ``$<id>`` fallback downstream.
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
    for net_name, (component, pin_name) in pending.items():
        placement = placements.get(component)
        if placement is not None:
            macro, trans = placement
            ports = pin_ports.get(macro, {}).get(pin_name, [])
            if _stamp_pin(
                kdb,
                layout,
                top_cell,
                net_name,
                DEF_NET_NAME_PROPERTY_ID,
                trans,
                ports,
                lef_to_gds,
            ):
                report["single_pin_markers"] += 1
                continue
        unresolved.append(net_name)

    report["unresolved_single_pin_nets"] = sorted(unresolved)
    return report
