"""Locate non-gate endpoints for the lumped star's poly path analysis."""

from __future__ import annotations

from collections import defaultdict
from typing import TYPE_CHECKING

from ._touching_region_index import index_for
from ._unionfind import UnionFind

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Iterator, Sequence

    import klayout.db as kdb

    from .extract_graph_ports import PinSite

    MetalGroup = tuple[str, kdb.Polygon]


#: ``Region.interacting`` tests every nearby cut against each vertex of the
#: pad it is handed. Beyond this many cut-vertex pairs the pad is tiled first.
_TILE_ABOVE = 4096


def _query_operand(pad: kdb.Polygon, nearby_count: int) -> kdb.Region:
    """The ``other`` operand for the cuts near ``pad``.

    A merged strap can grow with its cuts -- a diode-connected array's li1
    strap takes a stub per finger -- so one exact test per cut against the
    whole polygon costs cuts x vertices (issue #9943). Above a few thousand
    pairs the pad goes in as trapezoids: four vertices each, however many
    cuts land on it. A cut touches a tile iff it touches the pad, so the
    grouping is the same. The tiling is exact only for horizontal, vertical
    and 45-degree edges; any other pad keeps the whole-polygon query.
    """
    import klayout.db as kdb

    region = kdb.Region(pad)
    if nearby_count * pad.num_points() > _TILE_ABOVE and pad.is_halfmanhattan():
        region = region.decompose_trapezoids_to_region()
    return region


def _cuts_by_pad(
    metal: kdb.Region, cuts: kdb.Region
) -> Iterator[tuple[kdb.Polygon, kdb.Region]]:
    """Find all whole cuts touching each pad in one exact geometry query."""
    if cuts.is_empty():
        return
    cut_index = index_for(cuts)
    for pad in metal.each():
        nearby = cut_index.touching(pad.bbox())
        if not nearby.is_empty():
            yield pad, nearby.interacting(_query_operand(pad, nearby.count()))


def _join_via_pads(
    metals: dict[str, kdb.Region], level: int, vias: kdb.Region, groups: UnionFind
) -> None:
    """Join all pads touching each via, coalescing parallel connections."""
    pads: list[MetalGroup] = []
    first_pad_by_via: dict[kdb.Polygon, int] = {}
    for role in (f"metal{level}", f"metal{level + 1}"):
        for pad, touching_vias in _cuts_by_pad(metals[role], vias):
            # A bus polygon can have thousands of vertices. Deduplicate by
            # integer pad ID so each via only needs to hash its own geometry.
            pad_id = len(pads)
            pads.append((role, pad))
            neighbors = {
                first_pad_by_via.setdefault(via, pad_id) for via in touching_vias.each()
            }
            neighbors.discard(pad_id)
            for other in neighbors:
                groups.union(pads[other], pads[pad_id])


def metal_components(
    l2n: kdb.LayoutToNetlist,
    net: kdb.Net,
    layers: set[str],
) -> tuple[dict[str, kdb.Region], UnionFind]:
    """Group same-level metal islands joined by the net's vias."""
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
        if not vias.is_empty():
            _join_via_pads(metals, level, vias, groups)
    return metals, groups


class MetalContacts:
    """The net's merged cuts and the first-layer metal groups they touch."""

    def __init__(self, metal: kdb.Region, cuts: kdb.Region, groups: UnionFind) -> None:
        self.cuts = cuts
        self.groups_by_cut: dict[kdb.Polygon, set[MetalGroup]] = defaultdict(set)
        for pad, touching_cuts in _cuts_by_pad(metal, cuts):
            group = groups.find(("metal0", pad))
            for cut in touching_cuts.each():
                self.groups_by_cut[cut].add(group)

    def metal_groups(self, landings: kdb.Region) -> set[MetalGroup]:
        """Find the metal groups reached by these whole cuts."""
        return {
            group
            for cut in landings.each()
            for group in self.groups_by_cut.get(cut, ())
        }

    def groups_on_island(self, island: kdb.Polygon) -> set[MetalGroup]:
        """Follow only the cuts that touch this diffusion island."""
        import klayout.db as kdb

        nearby = index_for(self.cuts).touching(island.bbox())
        return self.metal_groups(nearby.interacting(kdb.Region(island)))


def _source_drain_role(role: str) -> bool:
    return role in {"nfet_sd", "pfet_sd"} or role.startswith(("nfet_sd_", "pfet_sd_"))


def _ordinary_diffusion(
    l2n: kdb.LayoutToNetlist,
    net: kdb.Net,
    layers: set[str],
    metals: dict[str, kdb.Region],
    diffusion_for: Callable[[str], kdb.Region],
) -> kdb.Region | None:
    """Collect S/D islands when the net has no other untraced conductors."""
    import klayout.db as kdb

    diffusion = kdb.Region()
    modeled = {"contact", "poly", *metals, *(f"via{i}" for i in range(len(metals) - 1))}
    for role in layers - modeled:
        if role.endswith("_label") or role.startswith(("nfet_gate", "pfet_gate")):
            continue
        if _source_drain_role(role):
            diffusion += diffusion_for(role)
        elif not l2n.polygons_of_net(net, l2n.layer_index(role)).is_empty():
            # A well, tap, derived terminal or drain marker can connect cuts
            # beyond these islands. Leave its path in the shared budget.
            return None
    return diffusion.merged()


def unmodeled_contact_bridge(
    l2n: kdb.LayoutToNetlist,
    net: kdb.Net,
    layers: set[str],
    metals: dict[str, kdb.Region],
    contacts: MetalContacts,
    poly: kdb.Region,
    diffusion_for: Callable[[str], kdb.Region],
) -> bool:
    """Could pads in different metal groups connect below the modeled stack?"""
    import klayout.db as kdb

    if not contacts.groups_by_cut:
        return False

    other_cuts = kdb.Region(
        [
            cut
            for cut in contacts.cuts.not_interacting(poly).each()
            if cut in contacts.groups_by_cut
        ]
    )
    if len(contacts.metal_groups(other_cuts)) < 2:
        return False
    diffusion = _ordinary_diffusion(l2n, net, layers, metals, diffusion_for)
    if diffusion is None or not other_cuts.not_interacting(diffusion).is_empty():
        return True
    # An island may reach a cut that also touches poly. Count that cut as
    # well when checking for a connection to a second metal group.
    return any(
        len(contacts.groups_on_island(island)) > 1
        for island in diffusion.interacting(other_cuts).each()
    )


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


def _terminal_metal_groups(
    role: str,
    region: kdb.Region,
    metals: dict[str, kdb.Region],
    groups: UnionFind,
    contacts: MetalContacts,
    diffusion_for: Callable[[str], kdb.Region],
) -> set[MetalGroup] | None:
    """Follow a metal terminal or a contacted source/drain diffusion island."""
    if role in metals:
        pads = index_for(metals[role]).touching(region.bbox()).interacting(region)
        return {groups.find((role, pad)) for pad in pads.each()}
    if _source_drain_role(role) and "metal0" in metals:
        diffusion = index_for(diffusion_for(role)).touching(region.bbox())
        return {
            group
            for island in diffusion.interacting(region).each()
            for group in contacts.groups_on_island(island)
        }
    return None


def _locate_terminal(
    l2n: kdb.LayoutToNetlist,
    terminal: kdb.NetTerminalRef,
    metals: dict[str, kdb.Region],
    groups: UnionFind,
    poly: kdb.Region,
    drawn: kdb.Region | None,
    contacts: MetalContacts,
    diffusion_for: Callable[[str], kdb.Region],
    endpoints: set[MetalGroup],
    plates: kdb.Region,
) -> bool:
    """Only accept footprints with a known connection to a modeled conductor."""
    import klayout.db as kdb

    shapes = l2n.shapes_of_terminal(terminal)
    for index, region in shapes.items():
        role = l2n.layer_name(index)
        access = _terminal_metal_groups(
            role, region, metals, groups, contacts, diffusion_for
        )
        if access is not None:
            if not access:
                return False
            endpoints.update(access)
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
    contacts: MetalContacts,
    poly: kdb.Region,
    drawn: kdb.Region | None,
    diffusion_for: Callable[[str], kdb.Region],
) -> tuple[set[MetalGroup], kdb.Region] | None:
    """Map every non-gate endpoint, or leave the net's poly in the shared budget."""
    import klayout.db as kdb

    endpoints: set[MetalGroup] = set()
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
        endpoints.update(groups.find((site.role, pad)) for pad in pads)

    well_sites = [site for site in sites if site.role == "well"]
    first_metal = metals.get("metal0", kdb.Region())
    well_cuts = well_pin_contacts(
        l2n, net, well_sites, set(l2n.layer_names()), contacts.cuts, first_metal
    )
    if well_cuts is None:
        return None
    endpoints.update(contacts.metal_groups(well_cuts))

    plates = kdb.Region()
    for terminal in terminals:
        if not _locate_terminal(
            l2n,
            terminal,
            metals,
            groups,
            poly,
            drawn,
            contacts,
            diffusion_for,
            endpoints,
            plates,
        ):
            return None
    return endpoints, plates
