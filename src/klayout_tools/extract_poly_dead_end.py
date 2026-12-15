"""How much of a net's poly series R is a dead-end gate branch (issue #9918).

``klt extract --parasitics`` measures a net's poly role per connected
fragment (:func:`~klayout_tools.extract_fragment_resistance.
_region_n_squares`) and the lumped star spreads the total over the net's
terminals. On a net that ties MOS gates to terminals carrying DC current the
gate comb, strap and lead are a *dead-end branch*: no DC current runs in them,
yet the star put their resistance in series with the non-gate terminals. The
star can only move that resistance if it knows how much of the poly term is
dead-end -- and the net's ``by_layer[]`` total cannot say, because poly that
*does* carry current (a strip joining two resistor heads) is in the same term.

This module answers it where the geometry is, in Pass 1. For each poly
fragment that touches a gate channel it finds the fragment's **non-gate
ports**: the contact landings on it and the device cut faces that are not a
gate channel (a resistor head's body). Current runs between ports, so the
fragment's **through path** is the poly that lies on some simple path between
two of them, wherever it is routed, and everything else is dead-end -- the
fingers hanging across a strap, the comb beyond the last port, a stub:

- a fragment with fewer than two non-gate ports has no through path at all:
  all of its resistance is dead-end;
- otherwise the fragment is cut into the grid of rectangles
  :func:`~klayout_tools.resistor_mesh.decompose_manhattan_polygon` gives, the
  ports are landed on their cells, and the cells on a path between two ports
  are found on the cell graph (:mod:`klayout_tools.extract_poly_current_path`).
  The through path is those cells, measured by the same square count; the
  rest of the fragment's own term is dead-end;
- a fragment that touches no gate channel is never dead-end here.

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
from .extract_poly_current_path import current_carrying_nodes
from .extract_star_gate_poly import gate_terminal_flags
from .resistor_mesh import decompose_manhattan_polygon

if TYPE_CHECKING:
    from collections.abc import Iterable, Sequence

    import klayout.db as kdb

#: The most mesh cells one fragment is cut into, the cap ``klt power`` and
#: ``--resistance-graph`` use for a polygon. A gate comb is a few hundred.
_MAX_CELLS = 4096


def _non_gate_ports(
    fragment: kdb.Region,
    channel: kdb.Region,
    contacts: kdb.Region | None,
    drawn: kdb.Region | None,
) -> tuple[list[kdb.Box], list[kdb.Box]]:
    """``(landings, faces)``: the bounding boxes of ``fragment``'s non-gate
    ports. ``landings`` are the contacts on it, ``faces`` the merged device
    cut faces -- a fragment edge lying inside the drawn poly -- that are not
    part of a gate channel's boundary (the gate channels were subtracted, so
    their faces are cut faces too)."""
    area = fragment.bbox()
    landings: list[kdb.Box] = []
    faces: list[kdb.Box] = []
    if contacts is not None and not contacts.is_empty():
        touching = (index_for(contacts).touching(area) & fragment).merged()
        landings = [polygon.bbox() for polygon in touching.each()]
    if drawn is not None and not drawn.is_empty():
        cut = fragment.edges().inside_part(index_for(drawn).touching(area))
        faces = [edge.bbox() for edge in (cut - channel.edges()).merged().each()]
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
    every cell it overlaps; a cut face is a zero-width box on the polygon's
    edge, widened by one dbu to overlap the cell behind it."""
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


def _through_squares(
    fragment: kdb.Region,
    dbu: float,
    channel: kdb.Region,
    contacts: kdb.Region | None,
    drawn: kdb.Region | None,
) -> float | None:
    """The square count of ``fragment``'s through path -- the cells on a path
    between two non-gate ports -- ``0.0`` with fewer than two ports, ``None``
    when the fragment cannot be meshed (its poly then stays on the backbone).

    The drawn poly is cut down to the device cut faces and the through path
    itself, so the edges where dead-end branches were taken off are free ends
    in the measurement, not cut faces: only a port is a way in or out."""
    landings, faces = _non_gate_ports(fragment, channel, contacts, drawn)
    if len(landings) + len(faces) < 2:
        return 0.0
    polygon = next(iter(fragment.merged().each()))
    cells = _through_cells(polygon, [*landings, *faces])
    if cells is None:
        return None
    through = _region_of(cells).merged()
    drawn_through = None
    if drawn is not None and not drawn.is_empty() and faces:
        zone = _region_of(face.enlarged(1, 1) for face in faces)
        near_faces = index_for(drawn).touching(fragment.bbox()) & zone
        drawn_through = (through + near_faces).merged()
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
    with its fragments. ``0.0`` is an answer: every gate-touching fragment is
    a through path -- or cannot be meshed, and is left on the backbone -- so
    the star keeps the plain split.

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
    dead_squares = 0.0
    for polygon, squares in zip(fragments, fragment_squares, strict=True):
        fragment = kdb.Region(polygon)
        if fragment.interacting(channel).is_empty():
            continue
        through = _through_squares(fragment, dbu, channel, contacts, drawn)
        if through is not None:
            dead_squares += max(0.0, squares - through)
    return min(role_r_ohm, sheet_res_ohm_sq * dead_squares)
