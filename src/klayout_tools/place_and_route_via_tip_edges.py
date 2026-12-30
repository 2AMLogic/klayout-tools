"""Edge geometry for the ASAP7 M1 tip repair
(:mod:`~klayout_tools.place_and_route_via_tip_repair`)."""

from __future__ import annotations

from .place_and_route_via_tip import _nm_to_dbu_ceil


def _wire_end(edge, depth):
    """The minimum-width strip inside a Manhattan polygon's facing edge.

    KLayout orients polygon boundaries with metal to their right.
    """
    dx, dy = edge.p2.x - edge.p1.x, edge.p2.y - edge.p1.y
    across_x = depth if dy > 0 else -depth if dy < 0 else 0
    across_y = -depth if dx > 0 else depth if dx < 0 else 0
    face = edge.bbox()
    return face + face.moved(across_x, across_y)


def _facing_span(kdb, edge, pad):
    """Clip a Manhattan wire edge to the part opposite the pad."""
    x, y = edge.p1.x, edge.p1.y
    if x == edge.p2.x:
        return edge.clipped(kdb.Box(x, pad.bottom, x, pad.top))
    return edge.clipped(kdb.Box(pad.left, y, pad.right, y))


def _on_pad_side(kdb, edge, pad_sides):
    """Whether ``edge`` runs along a placed pad's side. ``pad_sides`` is an
    indexed ``Shapes``, so only the sides near ``edge`` are compared and the
    cost does not grow with the block (issue #11779)."""
    near = kdb.Edges([shape.edge for shape in pad_sides.each_touching(edge.bbox())])
    return not (kdb.Edges(edge) & near).is_empty()


def _cut_edge_strips(kdb, pair, pad_sides, boundary, dbu):
    """For an S.3 pair, the minimum-width strip inside each facing edge that a
    placed pad cut short: at exactly one end the boundary turns out of the metal
    along a pad side. Lengthening the other end past 36 nm makes the edge a side
    again (issue #12102)."""
    for edge in (pair.first, pair.second):
        cut_ends = {
            end
            for step in boundary
            for end, far in ((step.p1, step.p2), (step.p2, step.p1))
            # Metal is on an edge's right, so a positive side is outside it.
            if end in (edge.p1, edge.p2)
            and edge.side_of(far) > 0
            and _on_pad_side(kdb, step, pad_sides)
        }
        if len(cut_ends) == 1:
            yield (_wire_end(edge, _nm_to_dbu_ceil(18, dbu)),), False
