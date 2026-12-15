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


def _ordinary_diffusion(
    l2n: kdb.LayoutToNetlist,
    net: kdb.Net,
    layers: set[str],
    metals: dict[str, kdb.Region],
) -> kdb.Region | None:
    """Collect S/D islands when the net has no other untraced conductors."""
    import klayout.db as kdb

    diffusion = kdb.Region()
    modeled = {"contact", "poly", *metals, *(f"via{i}" for i in range(len(metals) - 1))}
    for role in layers - modeled:
        if role.endswith("_label") or role.startswith(("nfet_gate", "pfet_gate")):
            continue
        region = l2n.polygons_of_net(net, l2n.layer_index(role))
        if role in {"nfet_sd", "pfet_sd"} or role.startswith(("nfet_sd_", "pfet_sd_")):
            diffusion += region
        elif not region.is_empty():
            # A well, tap, derived terminal or drain marker can connect cuts
            # beyond these islands. Leave its path in the shared budget.
            return None
    return diffusion.merged()


def unmodeled_contact_bridge(
    l2n: kdb.LayoutToNetlist,
    net: kdb.Net,
    layers: set[str],
    metals: dict[str, kdb.Region],
    groups: UnionFind,
    cuts: kdb.Region,
    poly: kdb.Region,
) -> bool:
    """Could pads in different metal groups connect below the modeled stack?"""
    import klayout.db as kdb

    first_metal = metals.get("metal0")
    if first_metal is None:
        return False

    def metal_groups(contacts: kdb.Region) -> set[tuple[str, kdb.Polygon]]:
        return {
            groups.find(("metal0", pad))
            for pad in first_metal.interacting(contacts).each()
        }

    other_cuts = cuts.interacting(first_metal).not_interacting(poly)
    if len(metal_groups(other_cuts)) < 2:
        return False
    diffusion = _ordinary_diffusion(l2n, net, layers, metals)
    if diffusion is None or not other_cuts.not_interacting(diffusion).is_empty():
        return True
    # An island may reach a cut that also touches poly. Count that cut as
    # well when checking for a connection to a second metal group.
    contact_index = index_for(cuts)
    for island in diffusion.interacting(other_cuts).each():
        nearby = contact_index.touching(island.bbox())
        if len(metal_groups(nearby.interacting(kdb.Region(island)))) > 1:
            return True
    return False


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


def _poly_resistor_face(
    footprint: kdb.Region, poly: kdb.Region, drawn: kdb.Region | None
) -> bool:
    """Does this terminal share a cut face that the poly mesh will use?"""
    if drawn is None:
        return False
    # Query whole nearby polygons so the box edges cannot create cut faces.
    area = footprint.bbox()
    component = index_for(poly).touching(area)
    faces = component.edges().inside_part(index_for(drawn).touching(area))
    return not (faces & footprint.edges()).is_empty()


def _terminal_pads(
    l2n: kdb.LayoutToNetlist,
    terminal: kdb.NetTerminalRef,
    role: str,
    region: kdb.Region,
    metals: dict[str, kdb.Region],
    cuts: kdb.Region,
) -> tuple[str, kdb.Region] | None:
    """Follow a metal terminal or a contacted source/drain diffusion island."""
    if role in metals:
        return role, index_for(metals[role]).touching(region.bbox()).interacting(region)
    if (
        role in {"nfet_sd", "pfet_sd"} or role.startswith(("nfet_sd_", "pfet_sd_"))
    ) and "metal0" in metals:
        diffusion = l2n.polygons_of_net(terminal.net(), l2n.layer_index(role)).merged()
        islands = diffusion.interacting(region)
        return "metal0", metals["metal0"].interacting(cuts.interacting(islands))
    return None


def _locate_terminal(
    l2n: kdb.LayoutToNetlist,
    terminal: kdb.NetTerminalRef,
    metals: dict[str, kdb.Region],
    poly: kdb.Region,
    drawn: kdb.Region | None,
    cuts: kdb.Region,
    endpoints: dict[str, kdb.Region],
    plates: kdb.Region,
) -> bool:
    """Only accept footprints with a known connection to a modeled conductor."""
    import klayout.db as kdb

    shapes = l2n.shapes_of_terminal(terminal)
    for index, region in shapes.items():
        role = l2n.layer_name(index)
        access = _terminal_pads(l2n, terminal, role, region, metals, cuts)
        if access is not None:
            metal, pads = access
            if pads.is_empty():
                return False
            endpoints[metal] += pads
        elif role == "poly" and isinstance(
            terminal.device_class(), kdb.DeviceClassResistor
        ):
            if not _poly_resistor_face(region, poly, drawn):
                return False
        elif (
            isinstance(terminal.device_class(), kdb.DeviceClassCapacitor)
            and terminal.terminal_def().name == "A"
            and role == f"{terminal.device_class().name}_gate"
        ):
            plate = region & index_for(poly).touching(region.bbox())
            if plate.is_empty():
                return False
            plates.insert(plate)
        else:
            # Derived device layers can connect to any level, including an
            # upper metal on a MiM plate. XY overlap with a cut proves nothing.
            return False
    return bool(shapes)


def endpoint_ports(
    l2n: kdb.LayoutToNetlist,
    net: kdb.Net,
    sites: Sequence[PinSite],
    terminals: Iterable[kdb.NetTerminalRef],
    metals: dict[str, kdb.Region],
    groups: UnionFind,
    cuts: kdb.Region,
    poly: kdb.Region,
    drawn: kdb.Region | None,
) -> tuple[set[tuple[str, kdb.Polygon]], kdb.Region] | None:
    """Map every non-gate endpoint, or leave the net's poly in the shared budget."""
    import klayout.db as kdb

    endpoints: dict[str, kdb.Region] = defaultdict(kdb.Region)
    for site in sites:
        if site.role in ("poly", "well"):
            continue
        point = kdb.Point(site.x, site.y)
        if site.role not in metals:
            return None
        nearby = index_for(metals[site.role]).touching(kdb.Box(point, point))
        pads = [pad for pad in nearby.each() if pad.inside(point)]
        if not pads:
            return None
        endpoints[site.role] += kdb.Region(pads)

    well_sites = [site for site in sites if site.role == "well"]
    first_metal = metals.get("metal0", kdb.Region())
    well_cuts = well_pin_contacts(
        l2n, net, well_sites, set(l2n.layer_names()), cuts, first_metal
    )
    if well_cuts is None:
        return None
    if not well_cuts.is_empty():
        endpoints["metal0"] += first_metal.interacting(well_cuts)

    plates = kdb.Region()
    for terminal in terminals:
        if not _locate_terminal(
            l2n, terminal, metals, poly, drawn, cuts, endpoints, plates
        ):
            return None
    ports = {
        groups.find((role, pad))
        for role, region in endpoints.items()
        for pad in region.each()
    }
    return ports, plates
