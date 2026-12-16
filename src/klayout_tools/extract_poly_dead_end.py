"""Measure the dead-end poly resistance of a mixed gate net (issue #9918).

Restore MOS channels to trace continuous poly, then follow contacts and
metal to find the poly connected to a gate. Mesh those shapes to find paths
between non-gate ports: exposed pins, device faces and plates, and contacts
that reach or bridge those endpoints. Floating landings supply no ports. All
the cuts from one poly island to one metal group are a single port.

Apply the path mask to the original, channel-excluded fragments so only
measured poly squares enter the star. An unresolved endpoint keeps the entire
net's poly on the backbone. Branches attached across multiple mesh cells
and shapes the mesh cannot handle also keep their measured resistance.
Use ``--resistance-graph`` for a geometry-derived network in those cases.
"""

from __future__ import annotations

from collections import defaultdict
from functools import cache
from typing import TYPE_CHECKING, Any

from ._touching_region_index import index_for
from .extract_fragment_resistance import _region_n_squares
from .extract_graph_ports import pin_label_layers, pin_label_sites
from .extract_poly_current_path import current_carrying_nodes
from .extract_poly_endpoint_geometry import (
    MetalContacts,
    endpoint_ports,
    metal_components,
    unmodeled_contact_bridge,
)
from .extract_star_gate_poly import gate_terminal_flags
from .resistor_mesh import decompose_manhattan_polygon

if TYPE_CHECKING:
    from collections.abc import Iterable, Sequence

    import klayout.db as kdb

    from .extract_graph_ports import PinSite

    _Island = tuple[str, kdb.Polygon]
    _Contact = tuple[str, kdb.Polygon, _Island]
    _Conductor = _Island | _Contact

#: The most mesh cells one fragment is cut into, the cap ``klt power`` and
#: ``--resistance-graph`` use for a polygon. A gate comb is a few hundred.
_MAX_CELLS = 4096


def _pin_sites(l2n: kdb.LayoutToNetlist, net: kdb.Net) -> set[PinSite] | None:
    """Locate the label sites of ``net``'s exposed pins, or return ``None``
    when any pin cannot be located.

    Match by pin name so internal net labels do not introduce extra ports. A
    net that an abstracted cell's pin (a subcircuit pin) is wired to is
    unresolved: that pin was probed where the cell's label or LEF port sits,
    the access point was not kept, and it can be on this net's poly or on the
    metal over any of its contacts.
    """
    if net.subcircuit_pin_count():
        return None
    names = {ref.pin().name() for ref in net.each_pin()}
    if not names:
        return set()
    if not net.cluster_id:
        return None
    sites = pin_label_sites(l2n, net, pin_label_layers(l2n), names)
    return None if names - {site.name for site in sites} else sites


def _poly_pin_points(
    sites: Iterable[PinSite], measured: kdb.Region
) -> list[kdb.Point] | None:
    """The exposed poly pins among ``sites`` as points, or ``None`` when one
    does not lie on the measured poly. Pins on other layers reach poly through
    the contact landings."""
    import klayout.db as kdb

    points = [
        kdb.Point(site.x, site.y) for site in sorted(sites) if site.role == "poly"
    ]
    for point in points:
        nearby = index_for(measured).touching(kdb.Box(point, point))
        if not any(polygon.inside(point) for polygon in nearby.each()):
            return None
    return points


def _cuts_touching_poly(cuts: kdb.Region, polygon: kdb.Polygon) -> kdb.Region:
    import klayout.db as kdb

    return index_for(cuts).touching(polygon.bbox()).interacting(kdb.Region(polygon))


def _poly_contacts(
    poly: kdb.Region,
    contacts: MetalContacts,
) -> dict[_Contact, list[kdb.Polygon]]:
    """Group the physical cuts between each pair of poly and metal islands."""
    landings: dict[_Contact, list[kdb.Polygon]] = defaultdict(list)
    for component in poly.each():
        for cut in _cuts_touching_poly(contacts.cuts, component).each():
            for group in contacts.groups_by_cut.get(cut, ()):
                landings["contact", component, group].append(cut)
    return landings


def _conductor_graph(
    landings: Iterable[_Contact],
) -> dict[_Conductor, set[_Conductor]]:
    """Connect continuous pieces of poly and metal through their cuts.

    One node represents all parallel cuts between the same two islands.
    Subdividing the connection with that node lets the path check discard
    dangling branches even when they contain several poly or metal islands.
    """
    adjacency: dict[_Conductor, set[_Conductor]] = defaultdict(set)
    for contact in landings:
        _, polygon, metal = contact
        poly = ("poly", polygon)
        adjacency[contact] = {poly, metal}
        adjacency[poly].add(contact)
        adjacency[metal].add(contact)
    return adjacency


def _connected_nodes(
    first: _Conductor, adjacency: dict[_Conductor, set[_Conductor]]
) -> set[_Conductor]:
    """Walk one component of the modeled conductor graph."""
    reached = {first}
    pending = [first]
    while pending:
        node = pending.pop()
        if node in adjacency:
            unseen = adjacency[node] - reached
            reached.update(unseen)
            pending.extend(unseen)
    return reached


def _contact_paths(
    l2n: kdb.LayoutToNetlist,
    net: kdb.Net,
    contacts: kdb.Region | None,
    continuous_poly: kdb.Region,
    gate_poly: kdb.Region,
    sites: Iterable[PinSite],
    terminals: Iterable[kdb.NetTerminalRef],
    drawn: kdb.Region | None = None,
) -> tuple[dict[kdb.Polygon, list[kdb.Region]], kdb.Region, kdb.Region] | None:
    """Return attachments by poly island, gate-connected poly and capacitor plates.

    An attachment holds the cuts between one poly island and one metal group:
    a single electrical port however many cuts it has. Without a registered
    first metal level, keep every cut as its own possible port and classify
    only the continuous poly that touches a channel. Missing endpoints or
    connections make the through path unresolved.
    """
    import klayout.db as kdb

    layers = set(l2n.layer_names())
    sites = tuple(sites)
    metals, groups = metal_components(l2n, net, layers)
    cuts = contacts.merged() if contacts is not None else kdb.Region()
    first_metal = metals.get("metal0", kdb.Region())
    metal_contacts = MetalContacts(first_metal, cuts, groups)

    @cache
    def diffusion_for(role: str) -> kdb.Region:
        return l2n.polygons_of_net(net, l2n.layer_index(role)).merged()

    endpoints = endpoint_ports(
        l2n,
        net,
        sites,
        terminals,
        metals,
        groups,
        metal_contacts,
        continuous_poly,
        drawn,
        diffusion_for,
    )
    if endpoints is None:
        return None
    metal_ports, poly_plates = endpoints
    if unmodeled_contact_bridge(
        l2n, net, layers, metals, metal_contacts, continuous_poly, diffusion_for
    ):
        return None
    landings = _poly_contacts(continuous_poly, metal_contacts)
    poly_pins = [kdb.Point(site.x, site.y) for site in sites if site.role == "poly"]
    poly_ports = {
        ("poly", poly)
        for poly in continuous_poly.each()
        if any(poly.inside(point) for point in poly_pins)
        or _non_gate_ports(kdb.Region(poly), None, drawn, poly_plates)[1]
    }
    adjacency = _conductor_graph(landings)
    gates = {("poly", poly) for poly in gate_poly.each()}
    required = gates | poly_ports | metal_ports
    reached = _connected_nodes(next(iter(required)), adjacency) if required else set()
    if not required.issubset(reached) or not metal_ports.issubset(adjacency):
        return None  # The extracted net has a connection missing from our graph.
    attachments: dict[kdb.Polygon, list[kdb.Region]] = defaultdict(list)
    if "metal0" not in metals:
        for polygon in gate_poly.each():
            attachments[polygon] = [
                kdb.Region(cut) for cut in _cuts_touching_poly(cuts, polygon).each()
            ]
        return attachments, gate_poly, poly_plates
    conducting = current_carrying_nodes(adjacency, metal_ports | poly_ports)
    for contact, cut_shapes in landings.items():
        _, island, metal_group = contact
        if metal_group in metal_ports or contact in conducting:
            attachments[island].append(kdb.Region(cut_shapes))
    gate_poly = (
        kdb.Region([node[1] for node in reached if node[0] == "poly"])
        if gates
        else gate_poly
    )
    return attachments, gate_poly, poly_plates


def _non_gate_ports(
    component: kdb.Region,
    contacts: kdb.Region | None,
    drawn: kdb.Region | None,
    poly_plates: kdb.Region | None = None,
) -> tuple[list[kdb.Box], list[kdb.Box]]:
    """Bounding boxes of contact landings and device ports on the component.

    Device ports include cut faces inside drawn poly and capacitor plates
    connected directly to it. Restoring the channels makes their interfaces
    internal to the component.
    """
    area = component.bbox()
    landings: list[kdb.Box] = []
    device_ports: list[kdb.Box] = []
    if contacts is not None and not contacts.is_empty():
        touching = (index_for(contacts).touching(area) & component).merged()
        landings = [polygon.bbox() for polygon in touching.each()]
    if drawn is not None and not drawn.is_empty():
        cut = component.edges().inside_part(index_for(drawn).touching(area))
        device_ports += [edge.bbox() for edge in cut.merged().each()]
    if poly_plates is not None and not poly_plates.is_empty():
        plates = index_for(poly_plates).touching(area) & component
        device_ports += [plate.bbox() for plate in plates.merged().each()]
    return landings, device_ports


def _region_of(boxes: Iterable[kdb.Box]) -> kdb.Region:
    """A ``Region`` of ``boxes`` (``Region(list)`` takes polygons by type)."""
    import klayout.db as kdb

    region = kdb.Region()
    for box in boxes:
        region.insert(box)
    return region


def _cell_neighbours(key: tuple[int, int]) -> tuple[tuple[int, int], ...]:
    column, row = key
    return (column - 1, row), (column + 1, row), (column, row - 1), (column, row + 1)


def _trimmed(
    box: kdb.Box, windows: Sequence[kdb.Box], low: bool, high: bool, side: bool
) -> kdb.Box:
    """The part of one through cell that can carry current. ``low`` and
    ``high`` say whether a through cell lies beyond the cell's two ends along
    its long axis, ``side`` whether one lies on a long side. A cell with a
    through neighbour on a side is kept whole. Otherwise it is cut back along
    its long axis to the ports it holds and the ends that lead on: the lead
    that runs from a head's contact back to the comb is in the same cell as
    the contact, and is a gate lead however long it grows."""
    import klayout.db as kdb

    if side:
        return box
    wide = box.width() >= box.height()
    first, last = (box.left, box.right) if wide else (box.bottom, box.top)
    marks = [coord for coord, linked in ((first, low), (last, high)) if linked]
    for window in windows:
        part = box & window
        if not part.empty():
            marks += [part.left, part.right] if wide else [part.bottom, part.top]
    if not marks:
        return box
    a, b = min(marks), max(marks)
    return (
        kdb.Box(a, box.bottom, b, box.top)
        if wide
        else kdb.Box(box.left, a, box.right, b)
    )


def _through_cells(
    polygon: kdb.Polygon, ports: Sequence[Sequence[kdb.Box]]
) -> list[kdb.Box] | None:
    """The part of ``polygon`` that lies on a path between two of ``ports``,
    as boxes, or ``None`` when the polygon cannot be meshed or no port lands
    on it. Two mesh cells are neighbours when they share a side -- the mesh
    is a grid, so a shared boundary is always the whole side. A port is a
    group of boxes: it reaches every cell any of them overlaps, and a node of
    its own joins those cells, so poly that only links two of its landings is
    a loop off one port, not a path. Cut faces and pin anchors have zero
    extent along one or both axes, so widen them by one dbu to reach the
    mesh."""
    cells, _reason = decompose_manhattan_polygon(polygon, _MAX_CELLS)
    if cells is None:
        return None
    boxes = {(column, row): box for column, row, box in cells}
    adjacency: dict[Any, list[Any]] = {
        key: [other for other in _cell_neighbours(key) if other in boxes]
        for key in boxes
    }
    groups = [
        [
            port.enlarged(int(port.width() == 0), int(port.height() == 0))
            for port in group
        ]
        for group in ports
    ]
    nodes = [("port", index) for index in range(len(groups))]
    for node, group in zip(nodes, groups, strict=True):
        adjacency[node] = [
            key
            for key, box in boxes.items()
            if any(box.overlaps(window) for window in group)
        ]
        for key in adjacency[node]:
            adjacency[key].append(node)
    if not any(adjacency[node] for node in nodes):
        return None
    windows = [window for group in groups for window in group]
    through = current_carrying_nodes(adjacency, nodes).intersection(boxes)
    return [
        _trimmed(boxes[key], windows, *_links(key, boxes[key], through))
        for key in through
    ]


def _links(
    key: tuple[int, int], box: kdb.Box, through: set[tuple[int, int]]
) -> tuple[bool, bool, bool]:
    """``(low, high, side)`` of a through cell: whether a through cell lies
    beyond its low end, its high end and either long side, the long axis
    being the wider of the two."""
    column, row = key
    wide = box.width() >= box.height()
    along = (
        ((column - 1, row), (column + 1, row))
        if wide
        else ((column, row - 1), (column, row + 1))
    )
    across = (
        ((column, row - 1), (column, row + 1))
        if wide
        else ((column - 1, row), (column + 1, row))
    )
    return along[0] in through, along[1] in through, any(n in through for n in across)


def _through_poly(
    gate_poly: kdb.Region,
    attachments: dict[kdb.Polygon, list[kdb.Region]],
    drawn: kdb.Region | None,
    pin_points: Sequence[kdb.Point],
    poly_plates: kdb.Region,
) -> kdb.Region:
    """Find through paths in the poly connected to a gate channel. Each
    attachment's landings on a component are one port, so a branch that
    reaches the same metal twice is not a path between two ports."""
    import klayout.db as kdb

    through = kdb.Region()
    for polygon in gate_poly.each():
        component = kdb.Region(polygon)
        ports = [
            landings
            for cuts in attachments.get(polygon, [])
            if (landings := _non_gate_ports(component, cuts, None)[0])
        ]
        device_ports = _non_gate_ports(component, None, drawn, poly_plates)[1]
        ports += [[box] for box in device_ports]
        ports += [[kdb.Box(p, p)] for p in pin_points if polygon.inside(p)]
        if len(ports) < 2:
            continue
        cells = _through_cells(polygon, ports)
        if cells is None:
            through.insert(polygon)  # Unresolved component: retain its measured poly.
        else:
            through += _region_of(cells)
    return through.merged()


def _through_squares(
    fragment: kdb.Region,
    dbu: float,
    path: kdb.Region,
    whole_squares: float,
    contacts: kdb.Region | None,
    drawn: kdb.Region | None,
) -> float:
    """Measure only the retained part of this channel-excluded fragment.
    Preserve original cut faces, including those where current crosses a
    channel. Trimming a dead branch creates a free edge, not another port.
    """
    through = fragment & index_for(path).touching(fragment.bbox())
    if through.is_empty():
        return 0.0
    if through.area() == fragment.area():
        return whole_squares
    drawn_through = None
    if drawn is not None:
        local_drawn = index_for(drawn).touching(fragment.bbox())
        faces = fragment.edges().inside_part(local_drawn)
        zone = _region_of(edge.bbox().enlarged(1, 1) for edge in faces.each())
        drawn_through = (through + (local_drawn & zone)).merged()
    return _region_n_squares(
        through, dbu, port_region=contacts, drawn_region=drawn_through
    )


def poly_dead_end_ohm(
    l2n: kdb.LayoutToNetlist,
    net: kdb.Net,
    dbu: float,
    sheet_res_ohm_sq: float,
    role_region: kdb.Region,
    role_r_ohm: float,
    fragment_squares: Sequence[float],
    channel_indices: Sequence[int],
    contacts: kdb.Region | None,
    drawn: kdb.Region | None,
) -> float | None:
    """The part of ``net``'s poly series R (``role_r_ohm``) that is dead-end
    gate branch, in ohms. ``None`` means the analysis does not apply or could
    not make a measurement. That includes nets without mixed terminals or a
    gate channel, a mismatch between the fragments and ``fragment_squares``,
    and unresolved endpoints or conductor connections. An abstracted cell's
    pin is unresolved because its access geometry is unavailable here.
    A measured ``0.0`` also leaves the plain split in place.

    ``channel_indices`` are the layers the poly role subtracts (the gate
    channels); ``contacts`` and ``drawn`` are the net's contact landings and
    the layout-wide drawn poly, as :func:`~klayout_tools.
    extract_fragment_resistance._region_n_squares` takes them.
    """
    import klayout.db as kdb

    terminals = list(net.each_terminal())
    flags = gate_terminal_flags(terminals)
    if not any(flags) or all(flags):
        return None
    channel = kdb.Region()
    for index in channel_indices:
        channel += l2n.polygons_of_net(net, index)
    fragments = list(role_region.merged().each())
    if channel.is_empty() or len(fragments) != len(fragment_squares):
        return None
    sites = _pin_sites(l2n, net)
    pin_points = None if sites is None else _poly_pin_points(sites, role_region)
    if sites is None or pin_points is None:
        return None  # An unresolved external pin could drive any part of this net.
    continuous_poly = (role_region + channel).merged()
    channel_poly = continuous_poly.interacting(channel)
    non_gate = [ref for ref, gate in zip(terminals, flags, strict=True) if not gate]
    paths = _contact_paths(
        l2n,
        net,
        contacts,
        continuous_poly,
        channel_poly,
        sites,
        non_gate,
        drawn,
    )
    if paths is None:
        return None
    attachments, gate_poly, poly_plates = paths
    path = _through_poly(gate_poly, attachments, drawn, pin_points, poly_plates)
    gate_index = index_for(gate_poly)
    dead_squares = 0.0
    for polygon, squares in zip(fragments, fragment_squares, strict=True):
        fragment = kdb.Region(polygon)
        if gate_index.touching(polygon.bbox()).overlapping(fragment).is_empty():
            continue
        through = _through_squares(fragment, dbu, path, squares, contacts, drawn)
        dead_squares += max(0.0, squares - through)
    return min(role_r_ohm, sheet_res_ohm_sq * dead_squares)
