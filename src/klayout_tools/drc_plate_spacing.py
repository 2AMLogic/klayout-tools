"""Supplementary spacing checks for derived plates on their own metal layer.

A plate-bearing polygon is measured against its own virtual plate, which
includes a lead that runs back beside the plate. Two tolerances keep a
corner of that continuous metal from reading as a gap once a layout is
rotated and snapped to the database grid:

- ``_RIGHT_ANGLE_TOLERANCE_DEG``: a right angle lands up to a fraction of a
  degree off 90 after snapping, and a lead that leaves its plate at a right
  angle faces no plate edge back.
- ``_SNAP_TOLERANCE_DBU``: snapping moves a corner by about this much, so a
  corner this close to an edge is on it, and a gap that never opens this
  wide is the sliver of the corner itself.
"""

from __future__ import annotations

import math
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    import klayout.db as kdb

_RIGHT_ANGLE_TOLERANCE_DEG = 1
_SNAP_TOLERANCE_DBU = 2


def separate_peer_plates(
    region: kdb.Region,
    other_region: kdb.Region,
    base_region: kdb.Region,
    distance: int,
) -> tuple[kdb.Region, kdb.EdgePairs]:
    """Return unrelated metal and the spacing findings involving plate-bearing metal.

    For gf180mcu's `mim.space.1`, the derived region is the virtual bottom
    plate cut from Metal4. Remove whole polygons that touch the unsized
    FuseTop region, using the same selection that feeds the derivation.
    Subtracting only the derived fragments would create a zero-gap clipping seam.
    """
    import klayout.db as kdb

    other_merged = other_region.merged()
    peer_region = other_merged.interacting(base_region)
    unrelated_metal = other_merged - peer_region

    # Compare distinct, whole polygons. Using the clipped outlines could
    # introduce a false gap between two devices that share one bottom plate.
    edge_pairs = peer_region.isolated_check(distance)

    # Use the PDK's unshielded separation check on each whole polygon and
    # its own virtual plates, so returning leads are measured and adjacent
    # MiM pairs are counted only by the peer check. Edges meeting at a right
    # angle or steeper are never paired.
    for polygon in peer_region.each():
        plate_metal = kdb.Region(polygon)
        own_plates = region.interacting(plate_metal)
        for edge_pair in plate_metal.separation_check(
            own_plates,
            distance,
            shielded=False,
            ignore_angle=90 - _RIGHT_ANGLE_TOLERANCE_DEG,
        ).each():
            if _spans_gap(edge_pair):
                edge_pairs.insert(edge_pair)
    return unrelated_metal, edge_pairs


def _spans_gap(edge_pair: kdb.EdgePair) -> bool:
    """Whether ``edge_pair`` spans a gap between a plate-bearing polygon and
    its own virtual plate.

    A pair that does not touch spans a gap by construction. A touching pair
    does when its two edges leave their shared corner at less than a right
    angle and the gap opens to ``_SNAP_TOLERANCE_DBU`` within the pair: a
    lead leaving its plate at an angle opens such a wedge beside the plate,
    and KLayout reports the whole facing edge as one pair whose distance is
    the minimum, zero at the join.

    The touching pairs of a corner of continuous metal are not gaps. A
    rotated layout snapped to the database grid gives the corner a sliver
    whose edges are nearly collinear, or a zero-length edge where a lead
    continues a plate edge straight on, and neither opens.
    """
    if edge_pair.distance() != 0:
        return True
    sides = _wedge_sides(edge_pair.first, edge_pair.second)
    if sides is None:
        return False
    into_first, into_second = sides
    twice_area = abs(into_first.vprod(into_second))
    longer = max(into_first.length(), into_second.length())
    wedge_angle = math.degrees(math.atan2(twice_area, into_first.sprod(into_second)))
    if wedge_angle >= 90 - _RIGHT_ANGLE_TOLERANCE_DEG:
        return False
    return longer > 0 and twice_area / longer >= _SNAP_TOLERANCE_DBU


def _wedge_sides(
    first: kdb.Edge, second: kdb.Edge
) -> tuple[kdb.Vector, kdb.Vector] | None:
    """The directions from the corner where ``first`` and ``second`` touch
    into each of them, or ``None`` when no endpoint of either lies on the
    other. A corner inside an edge continues into the half of it that turns
    toward the other edge."""
    corner, edge, other = min(
        (
            (first.p1, first, second),
            (first.p2, first, second),
            (second.p1, second, first),
            (second.p2, second, first),
        ),
        key=lambda candidate: _distance_to_edge(candidate[0], candidate[2]),
    )
    if _distance_to_edge(corner, other) > _SNAP_TOLERANCE_DBU:
        return None
    into_edge = edge.p2 - corner if corner == edge.p1 else edge.p1 - corner
    into_other = _away_from_corner(other, corner)
    if into_other is None:
        into_other = _half_toward(other, corner, into_edge)
    return (into_edge, into_other) if edge is first else (into_other, into_edge)


def _distance_to_edge(point: kdb.Point, edge: kdb.Edge) -> float:
    """The distance from ``point`` to the segment ``edge``. ``Edge.distance``
    is the signed distance to the edge's infinite line, and a zero-length
    edge has none."""
    if edge.p1 == edge.p2:
        return point.distance(edge.p1)
    return edge.euclidian_distance(point)


def _away_from_corner(edge: kdb.Edge, corner: kdb.Point) -> kdb.Vector | None:
    """The direction from ``corner`` into ``edge``, or ``None`` when the
    corner is not one of its endpoints."""
    if edge.p1.distance(corner) <= _SNAP_TOLERANCE_DBU:
        return edge.p2 - corner
    if edge.p2.distance(corner) <= _SNAP_TOLERANCE_DBU:
        return edge.p1 - corner
    return None


def _half_toward(
    edge: kdb.Edge, corner: kdb.Point, direction: kdb.Vector
) -> kdb.Vector:
    """The direction from ``corner``, which lies inside ``edge``, into the
    half of it that turns toward ``direction``."""
    to_p1 = edge.p1 - corner
    to_p2 = edge.p2 - corner
    return to_p1 if to_p1.sprod(direction) > to_p2.sprod(direction) else to_p2
