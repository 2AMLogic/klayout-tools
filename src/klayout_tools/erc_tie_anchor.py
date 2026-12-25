"""``ties[].anchor`` resolution for ``klt erc`` (issue #9067).

Split out of :mod:`klayout_tools.erc_ties` to keep that file under the
repo's size ceiling, following the precedent of
:mod:`klayout_tools.erc_spec_boxes`. An anchor is the caller's assertion
that a ``stackup`` conductor inside a box *is* the tie's ``net``; this
module turns it into the extracted net of the tie connectivity graph, so
:func:`klayout_tools.erc_ties._tie_findings` grades a bias class no stream
label names exactly as it grades a labelled one.
"""

from __future__ import annotations

from typing import Any

from .erc_spec_boxes import grid_box


def _trapezoid_interior(trapezoid: Any, dbu: float) -> Any:
    """A point strictly inside one piece of
    ``Region.decompose_trapezoids_to_region()``, as the micrometre ``DPoint``
    ``LayoutToNetlist.probe_net`` takes.

    A trapezoid has a horizontal bottom and top edge, so the midpoint of its
    chord at mid-height is inside by construction. That chord runs from the
    midpoint of the left slanted edge to the midpoint of the right one, so
    its midpoint is the mean of the four edge-end abscissae: the extremes of
    the bottom edge and of the top edge. A 3-vertex piece (a triangle) has a
    one-point edge, whose abscissa then counts twice. The mean of *all*
    vertex abscissae is not that point: it lies at a third of the height, and
    off the metal once the apex is more than a base width past the base. The
    halving is left to floating point rather than ``Box.center()``, whose
    integer rounding can put the point on the edge of an odd-width piece.
    """
    import klayout.db as kdb

    points = list(trapezoid.each_point_hull())
    bottom = min(p.y for p in points)
    top = max(p.y for p in points)
    bottom_xs = [p.x for p in points if p.y == bottom]
    top_xs = [p.x for p in points if p.y == top]
    mid_x = (min(bottom_xs) + max(bottom_xs) + min(top_xs) + max(top_xs)) / 4.0
    return kdb.DPoint(mid_x * dbu, (bottom + top) * dbu / 2.0)


def _anchor_nets(l2n: Any, tie: dict[str, Any], dbu: float) -> list[Any]:
    """Resolve ``ties[].anchor`` (issue #9067) to the net it names: the
    ``anchor.role`` conductor overlapping ``anchor.box`` *is* this tie's
    ``net``, whatever any label in the stream says.

    A tie's net used to be findable only through label text
    (:func:`klayout_tools.erc_ties.match_net_clusters`), so a well class biased
    at a net no text names reported ``erc.missing_tie`` on every well
    whether or not it was strapped. This replaces that lookup, for the
    anchored tie only, with a geometric one on the tie extraction graph:
    the conductor inside the box is located, and the extracted net it
    belongs to -- labelled or not -- is what each well's taps must reach.

    The probe is taken once per *trapezoid* of the conductor inside the
    box, not at the box centre or at a shape's bounding-box centre: an L- or
    ring-shaped strap has a centre outside its own geometry, and
    ``probe_net`` answers ``None`` for a point on no conductor. KLayout's
    trapezoid decomposition cuts any polygon into convex pieces, each with a
    point strictly inside it (:func:`_trapezoid_interior`), so one probe per
    piece is both necessary and sufficient. Cost stays proportional to the
    geometry in the box, never to the net count of the stream.

    A spec error, never a pass or a silent pick: a box overlapping no
    conductor of the role asserts nothing, and a box whose conductor belongs
    to more than one net leaves "the conductor in the box" undefined --
    choosing one would grade the class against a net the caller never named.
    An error that shows ``role`` as the spec wrote it carries the name, for
    the text error line to escape (issue #10818); the rest show it through
    ``repr()``.
    """
    import klayout.db as kdb

    from .erc import ErcError

    anchor = tie["anchor"]
    role = anchor["role"]
    conductor = l2n.polygons_by_name(role)
    box = anchor["box"]
    anchor_box = grid_box(kdb, box, dbu, f"tie {tie['name']!r} anchor.box")
    inside = (conductor & kdb.Region(anchor_box)).merged()
    if inside.is_empty():
        raise ErcError(
            f"tie {tie['name']!r}: anchor box {list(box)} overlaps no {role!r} "
            f"conductor; place it on the {role} conductor that is net "
            f"{tie['net']!r}",
            role,
        )
    nets: dict[int, Any] = {}
    for piece in inside.decompose_trapezoids_to_region().each():
        net = l2n.probe_net(conductor, _trapezoid_interior(piece, dbu))
        if net is None:
            # Every stackup conductor is connected to itself in the tie graph,
            # so a piece of one has a net. Skipping a miss would let it drop a
            # net from the count below and pass a box that names two.
            raise ErcError(
                f"tie {tie['name']!r}: anchor box {list(box)} overlaps {role!r} "
                "geometry that the extracted connectivity graph resolves to no "
                f"net, so it cannot tell which conductor is net {tie['net']!r}"
            )
        nets.setdefault(net.cluster_id, net)
    if len(nets) > 1:
        found = ", ".join(
            repr(nets[cluster].expanded_name()) for cluster in sorted(nets)
        )
        raise ErcError(
            f"tie {tie['name']!r}: anchor box {list(box)} must land on exactly one "
            f"{role!r} conductor (the one that is net {tie['net']!r}), but "
            f"overlaps conductors of {len(nets)} nets: {found}; narrow it to one"
        )
    return list(nets.values())


def _resolve_anchor_nets(
    l2n: Any, tie_layers: list[dict[str, Any]], dbu: float
) -> None:
    """Attach ``anchor_nets`` to every anchored tie record, once the tie
    graph is extracted (issue #9067) -- read by
    :func:`klayout_tools.erc_ties._tie_nets`."""
    for tie in tie_layers:
        if tie.get("anchor") is not None:
            tie["anchor_nets"] = _anchor_nets(l2n, tie, dbu)
