"""Fill an ASAP7 M1 notch between a placed V1 landing and its own conductor
(issue #12600).

A ``VIA_*`` pad that overhangs the arm of a library pin can face another part
of the same pin across a notch: on ``AO21x2`` the pad's 8 nm overhang edge
sits 21 nm from the 31 nm edge of the pin's own foot, which ``M1.S.5`` wants
31 nm apart. Neither edge can move -- trimming the overhang uncovers the V1
cut -- but both bound one conductor, so the gap between them can be metal.

:func:`notch_fill` is the fallback of
:func:`~klayout_tools.place_and_route_via_tip_repair._repair_pair`: it proposes
the fill for a tip pair no extension resolved, and that caller keeps it only
when the local ``M1.W.1`` and ``M1.S.1``-``S.6`` checks stay clear.
"""

from __future__ import annotations

from .place_and_route_via_tip_edges import _on_pad_side


def _facing_gap(kdb, pair):
    """The box between two parallel Manhattan edges over the span both cover:
    the deck's own marker for the pair. ``None`` when they share no span or
    leave no gap."""
    a, b = pair.first.bbox(), pair.second.bbox()
    if a.width() == 0:
        low, high = max(a.bottom, b.bottom), min(a.top, b.top)
        near, far = sorted((a.left, b.left))
        gap = kdb.Box(near, low, far, high)
    else:
        low, high = max(a.left, b.left), min(a.right, b.right)
        near, far = sorted((a.bottom, b.bottom))
        gap = kdb.Box(low, near, high, far)
    return gap if low < high and near < far else None


def landing_gap(kdb, pair, eligible_sides):
    """The facing gap if a single-cut V1 landing bounds part of it."""
    gap = _facing_gap(kdb, pair)
    if gap is None:
        return None
    # The pair holds whole edges. A pad elsewhere on a long wire cannot
    # qualify a notch outside the pad's span.
    spans = (edge.clipped(gap) for edge in (pair.first, pair.second))
    if any(_on_pad_side(kdb, span, eligible_sides) for span in spans if span):
        return gap
    return None


def notch_fill(kdb, pair, eligible_sides, nearby, protected):
    """The M1 that fills the notch between ``pair``'s two edges, or ``None``.

    ``nearby`` holds the complete merged conductors around the pair. The fill
    is the gap between the facing edges and is proposed only when

    * a top-level single-cut V1 landing side overlaps one of the edges
      for a positive length within the facing span;
    * both are complete boundary edges of the one conductor the gap meets, and
      the gap holds no metal: the fill joins nothing to it;
    * the conductor stays one polygon with as many holes as before: the fill
      closes the notch and encloses nothing;
    * ``protected`` accepts it: no passive marker, no M1 pin label and no cut
      other than one already inside that conductor, which it may abut.
    """
    gap = landing_gap(kdb, pair, eligible_sides)
    if gap is None:
        return None
    fill = kdb.Region(gap)
    conductor = nearby.interacting(fill)
    if conductor.count() != 1 or not (conductor & fill).is_empty():
        return None
    if not {pair.first, pair.second} <= set(conductor.edges().each()):
        return None
    if protected(fill, conductor):
        return None
    filled = (conductor + fill).merged()
    if filled.count() != 1 or filled[0].holes() != conductor[0].holes():
        return None
    return fill
