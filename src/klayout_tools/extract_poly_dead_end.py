"""How much of a net's poly series R is a dead-end gate branch (issue #9918).

``klt extract --parasitics`` measures a net's poly role per connected
fragment (:func:`~klayout_tools.extract_fragment_resistance.
_region_n_squares`) and the lumped star spreads the total over the net's
terminals. On a mixed gate and resistor net, the net's ``by_layer[]`` poly
term includes both gate-only branches and poly carrying current between
resistor heads. The star needs the resistance of the gate-only branches
to apportion that term.

Pass 1 restores the net's gate channels to find continuous poly components.
Current can flow along a gate stripe between non-gate ports on either side
of the channel. Each component touching a channel is meshed to find paths
between its contact landings, exposed poly pins and device cut faces (such
as a resistor head).
A contact is a landing only when the metal over it leads on, to another
contact, a via or a pin label: a pad that ends there, or a cut with no metal,
takes no current in or out and is no port. A net wired to an abstracted
cell's pin is not classified at all, since that pin's access point is not kept
and could be on any of its poly or metal.
A component with fewer than two ports has no through path. The resulting
path mask is applied to the original, channel-excluded fragments, so only
measured poly squares can contribute to the star.

A route is judged by what it connects, not where it sits: a U-shaped strip
between two heads is all through path however far it goes from the ports'
bounding box, and a gate stub is dead-end however close to the path it grows.

The test is deliberately one-sided. A branch is dead-end only when every route
from it to a port goes through one mesh cell of the path; a branch attached
through a wider neck, and a fragment that cannot be meshed (not Manhattan, or
over the cell cap), stay in the through path, so nothing here removes real
path resistance. The resistance graph (``--resistance-graph``) is the
geometric answer for such a net.

This is a **private implementation module, not part of the public API**.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from ._touching_region_index import index_for
from .extract_fragment_resistance import _region_n_squares
from .extract_graph_ports import pin_label_layers, pin_label_sites
from .extract_poly_current_path import current_carrying_nodes
from .extract_star_gate_poly import gate_terminal_flags
from .resistor_mesh import decompose_manhattan_polygon

if TYPE_CHECKING:
    from collections.abc import Iterable, Sequence

    import klayout.db as kdb

    from .extract_graph_ports import PinSite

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


def _leading_contacts(
    l2n: kdb.LayoutToNetlist,
    net: kdb.Net,
    contacts: kdb.Region | None,
    sites: Iterable[PinSite],
) -> kdb.Region | None:
    """The contacts of ``contacts`` whose metal leads on: the first-level
    metal over it also meets another contact, a via, or a pin label. Current
    enters or leaves the poly only through such a contact. A landing whose
    metal ends locally -- a pad on a gate stub that nothing else touches, or
    a contact with no metal over it -- carries no current in or out, so it is
    not a port, however long the stub it sits on grows.

    A deck without registered first-level metal gives nothing to follow, so
    every contact stays a port, as it does when the metal cannot be read."""
    import klayout.db as kdb

    layers = set(l2n.layer_names())
    if contacts is None or "metal0" not in layers:
        return contacts
    metal = l2n.polygons_of_net(net, l2n.layer_index("metal0")).merged()
    onward = _region_of(
        kdb.Box(site.x - 1, site.y - 1, site.x + 1, site.y + 1)
        for site in sites
        if site.role == "metal0"
    )
    if "via0" in layers:
        onward += l2n.polygons_of_net(net, l2n.layer_index("via0"))
    cuts = contacts.merged()
    leading = kdb.Region()
    for cut in cuts.each():
        pad = index_for(metal).touching(cut.bbox()).interacting(kdb.Region(cut))
        if pad.is_empty():
            continue
        others = index_for(cuts).touching(pad.bbox()).interacting(pad)
        beyond = index_for(onward).touching(pad.bbox()).interacting(pad)
        if others.count() > 1 or not beyond.is_empty():
            leading.insert(cut)
    return leading


def _non_gate_ports(
    component: kdb.Region,
    contacts: kdb.Region | None,
    drawn: kdb.Region | None,
) -> tuple[list[kdb.Box], list[kdb.Box]]:
    """``(landings, faces)``: the bounding boxes of ``component``'s contact
    and device ports. ``landings`` are the contacts on it and ``faces`` are the
    merged device cut faces where the component ends inside the drawn poly.
    Restoring the channels makes their interfaces internal to the component.
    """
    area = component.bbox()
    landings: list[kdb.Box] = []
    faces: list[kdb.Box] = []
    if contacts is not None and not contacts.is_empty():
        touching = (index_for(contacts).touching(area) & component).merged()
        landings = [polygon.bbox() for polygon in touching.each()]
    if drawn is not None and not drawn.is_empty():
        cut = component.edges().inside_part(index_for(drawn).touching(area))
        faces = [edge.bbox() for edge in cut.merged().each()]
    return landings, faces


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
    polygon: kdb.Polygon, ports: Sequence[kdb.Box]
) -> list[kdb.Box] | None:
    """The part of ``polygon`` that lies on a path between two of ``ports``,
    as boxes, or ``None`` when the polygon cannot be meshed or no port lands
    on it. Two mesh cells are neighbours when they share a side -- the mesh
    is a grid, so a shared boundary is always the whole side. A port reaches
    every cell it overlaps. Cut faces and pin anchors have zero extent
    along one or both axes, so widen them by one dbu to reach the mesh."""
    cells, _reason = decompose_manhattan_polygon(polygon, _MAX_CELLS)
    if cells is None:
        return None
    boxes = {(column, row): box for column, row, box in cells}
    adjacency = {
        key: [other for other in _cell_neighbours(key) if other in boxes]
        for key in boxes
    }
    windows = [
        port.enlarged(int(port.width() == 0), int(port.height() == 0)) for port in ports
    ]
    landed = {
        key
        for key, box in boxes.items()
        if any(box.overlaps(window) for window in windows)
    }
    if not landed:
        return None
    through = current_carrying_nodes(adjacency, landed)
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
    measured: kdb.Region,
    channel: kdb.Region,
    contacts: kdb.Region | None,
    drawn: kdb.Region | None,
    pin_points: Sequence[kdb.Point],
) -> kdb.Region:
    """Find through paths in the components that touch a gate channel."""
    import klayout.db as kdb

    through = kdb.Region()
    for polygon in (measured + channel).merged().interacting(channel).each():
        component = kdb.Region(polygon)
        landings, faces = _non_gate_ports(component, contacts, drawn)
        pin_ports = [
            kdb.Box(point, point) for point in pin_points if polygon.inside(point)
        ]
        ports = [*landings, *faces, *pin_ports]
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
    gate branch, in ohms -- or ``None`` when the question does not arise: the
    net's terminals are not a mix of MOS gates and non-gate terminals, it has
    no gate channel in this layout, or ``fragment_squares`` (each fragment's
    own square count, in ``role_region.merged()`` order) does not line up
    with its fragments. ``0.0`` leaves the plain split in place. That includes
    nets whose gate-touching fragments are all through paths and nets whose
    exposed pins cannot be located, among them every net wired to an
    abstracted cell's pin.

    ``channel_indices`` are the layers the poly role subtracts (the gate
    channels); ``contacts`` and ``drawn`` are the net's contact landings and
    the layout-wide drawn poly, as :func:`~klayout_tools.
    extract_fragment_resistance._region_n_squares` takes them.
    """
    import klayout.db as kdb

    flags = gate_terminal_flags(list(net.each_terminal()))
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
        return 0.0  # An unresolved external pin could drive any part of this net.
    ports = _leading_contacts(l2n, net, contacts, sites)
    path = _through_poly(role_region, channel, ports, drawn, pin_points)
    dead_squares = 0.0
    for polygon, squares in zip(fragments, fragment_squares, strict=True):
        fragment = kdb.Region(polygon)
        if fragment.interacting(channel).is_empty():
            continue
        through = _through_squares(fragment, dbu, path, squares, contacts, drawn)
        dead_squares += max(0.0, squares - through)
    return min(role_r_ohm, sheet_res_ohm_sq * dead_squares)
