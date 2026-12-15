"""Locate non-gate endpoints for the lumped star's poly path analysis."""

from __future__ import annotations

from collections import defaultdict
from typing import TYPE_CHECKING

from ._touching_region_index import index_for
from ._unionfind import UnionFind

if TYPE_CHECKING:
    from collections.abc import Iterable, Sequence

    import klayout.db as kdb

    from .extract_graph_ports import PinSite


def metal_components(
    l2n: kdb.LayoutToNetlist,
    net: kdb.Net,
    layers: set[str],
) -> tuple[dict[str, kdb.Region], UnionFind]:
    """Group same-level metal islands joined by the net's vias."""
    import klayout.db as kdb

    metals = {
        name: l2n.polygons_of_net(net, l2n.layer_index(name)).merged()
        for name in layers
        if name.startswith("metal") and name[5:].isdigit()
    }
    groups = UnionFind()
    for level in range(len(metals) - 1):
        via_role = f"via{level}"
        if via_role not in layers:
            continue
        vias = l2n.polygons_of_net(net, l2n.layer_index(via_role)).merged()
        for via in vias.each():
            window = kdb.Region(via)
            pads = [
                (role, pad)
                for role in (f"metal{level}", f"metal{level + 1}")
                for pad in index_for(metals[role])
                .touching(via.bbox())
                .interacting(window)
                .each()
            ]
            for pad in pads[1:]:
                groups.union(pads[0], pad)
    return metals, groups


def metal_endpoints(
    l2n: kdb.LayoutToNetlist,
    metals: dict[str, kdb.Region],
    sites: Iterable[PinSite],
    terminals: Iterable[kdb.NetTerminalRef],
    other_contacts: kdb.Region,
) -> dict[str, kdb.Region]:
    """Locate metal access through pin labels and device contacts."""
    import klayout.db as kdb

    endpoints: dict[str, kdb.Region] = defaultdict(kdb.Region)
    for site in sites:
        if site.role in metals:
            endpoints[site.role].insert(
                kdb.Box(site.x - 1, site.y - 1, site.x + 1, site.y + 1)
            )
    for terminal in terminals:
        for index, region in l2n.shapes_of_terminal(terminal).items():
            role = l2n.layer_name(index)
            if role in metals:
                endpoints[role] += region
            elif role != "poly" and not other_contacts.is_empty():
                endpoints["metal0"] += other_contacts.interacting(region)
    return endpoints


def well_pin_contacts(
    l2n: kdb.LayoutToNetlist,
    net: kdb.Net,
    sites: Sequence[PinSite],
    layers: set[str],
    cuts: kdb.Region,
    metal: kdb.Region,
) -> kdb.Region | None:
    """Trace each well pin from its labeled well island through taps to metal."""
    import klayout.db as kdb

    landings = kdb.Region()
    if not sites:
        return landings
    if not {"nwell", "tap"} <= layers:
        return None
    wells = l2n.polygons_of_net(net, l2n.layer_index("nwell")).merged()
    taps = l2n.polygons_of_net(net, l2n.layer_index("tap"))
    metal_cuts = cuts.interacting(metal)
    for site in sites:
        point = kdb.Point(site.x, site.y)
        candidates = index_for(wells).touching(kdb.Box(point, point))
        labeled = kdb.Region([well for well in candidates.each() if well.inside(point)])
        access = metal_cuts.interacting(taps.interacting(labeled))
        if access.is_empty():
            return None
        landings += access
    return landings


def mos_capacitor_poly_ports(
    l2n: kdb.LayoutToNetlist,
    terminals: Sequence[kdb.NetTerminalRef],
    continuous_poly: kdb.Region,
) -> kdb.Region | None:
    """Locate the poly footprint of each MOS capacitor's direct plate A."""
    import klayout.db as kdb

    layers = set(l2n.layer_names())
    ports = kdb.Region()
    for terminal in terminals:
        device_class = terminal.device().device_class()
        if terminal.terminal_def().name != "A" or not isinstance(
            device_class, kdb.DeviceClassCapacitor
        ):
            continue
        # _register_mos_capacitors registers the dedicated poly-side layer.
        layer = f"{device_class.name}_gate"
        if layer not in layers:
            continue
        plate = l2n.shapes_of_terminal(terminal).get(l2n.layer_index(layer))
        if plate is None:
            return None
        landing = plate & index_for(continuous_poly).touching(plate.bbox())
        if landing.is_empty():
            return None
        ports += landing
    return ports
