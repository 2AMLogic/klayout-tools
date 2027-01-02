"""Candidate search for the net-pair coupling passes of ``klt extract
--parasitics``: which per-net regions come near enough to a given one to be
worth an exact geometry check, and that check with each operand cut down to
the polygons near the other. Shared by the vertical-overlap pass
(:mod:`klayout_tools.extract_parasitics_coupling`, issues #12187 and #12653)
and the cross-layer passes (:mod:`klayout_tools.extract_parasitics_cross`),
so that neither has to compare every net against every other.

A leaf by design: it imports only ``klayout.db``. A **private implementation
module, not part of the public API**.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable

    import klayout.db as kdb

#: An operand with this many times the polygons of its partner's is cut down
#: to the polygons near the partner's before the boolean, not booleaned whole
#: (:class:`PairOverlaps`). One box-tree query per partner polygon costs a few
#: microseconds and a whole-operand boolean well under one per polygon, so the
#: two break even about an order of magnitude either side of this; the
#: smaller operand's boolean is already cheap there, and a supply net's has
#: partners by the ten thousand on a routed block (issue #12653).
_CUT_ABOVE = 64


def neighbour_index(
    regions: list[kdb.Region],
) -> Callable[[kdb.Region, int], list[int]]:
    """A box-tree query over ``regions``: ``near(region, lookback_dbu)`` gives,
    ascending, the positions of those with a polygon whose bounding box comes
    within ``lookback_dbu`` of one of ``region``'s -- a superset of every
    region that can have a facing edge, and at a zero lookback of every region
    that can overlap it. Boxes are indexed per polygon, so a net whose shapes
    lie far apart is not a candidate for everything between them."""
    import klayout.db as kdb

    layout = kdb.Layout()
    shapes = layout.create_cell("near").shapes(layout.layer(1, 0))
    for position, region in enumerate(regions):
        tag = layout.properties_id([[0, position]])
        for polygon in region.each():
            shapes.insert(polygon.bbox(), tag)

    def near(region: kdb.Region, lookback_dbu: int) -> list[int]:
        found: set[int] = set()
        for polygon in region.each():
            window = polygon.bbox().enlarged(lookback_dbu)
            found.update(
                shape.property(0)
                for shape in shapes.each_touching(kdb.Shapes.SAll, window)
            )
        # The closure must hold `layout`, which owns `shapes`. Not an
        # `assert`: `python -O` would compile the reference away.
        _ = layout
        return sorted(found)

    return near


def _boolean(region_a: kdb.Region, region_b: kdb.Region) -> kdb.Region:
    """The per-candidate ``Region & Region``; a seam, so a test can count the
    polygons that reach it."""
    return region_a & region_b


class PolygonIndex:
    """One region's polygons in a box tree: :meth:`touching` returns those
    near a box in logarithmic time, however many the region holds. A
    ``Region`` boolean walks every polygon of both operands, so a supply
    net's whole level costs each of its partners a full pass (issue #12653)."""

    def __init__(self, region: kdb.Region) -> None:
        import klayout.db as kdb

        # The layout owns the shapes, so the index holds it for as long.
        self._layout = kdb.Layout()
        self._shapes = self._layout.create_cell("near").shapes(self._layout.layer(1, 0))
        self._shapes.insert(region)

    def touching(self, boxes: Iterable[kdb.Box]) -> kdb.Region:
        """The indexed polygons touching any of ``boxes``, each once however
        many of them reach it (a boolean handed a polygon twice over returns
        it twice, once as a hole), and whole: never clipped to a box."""
        import klayout.db as kdb

        found: set[kdb.Shape] = set()
        for box in boxes:
            found.update(self._shapes.each_touching(kdb.Shapes.SAll, box))
        return kdb.Region([shape.polygon for shape in found])


class PairOverlaps:
    """``region_a & region_b`` for the candidate pairs of one level pair, an
    operand with far more polygons than its partner's cut down first to its
    polygons touching the partner's (issue #12653). Those are the only ones
    the overlap can lie on, so the boolean returns exactly what the whole
    regions give -- with the same polygons, since the cut keeps them whole.

    Indexes are built on need and kept: an upper net's for the level pair, the
    lower net's until the next lower net's, as the pass visits lower nets one
    at a time, each with every upper net above it."""

    def __init__(self) -> None:
        self._upper: dict[kdb.Net, PolygonIndex] = {}
        self._lower: tuple[kdb.Net, PolygonIndex] | None = None

    def overlap(
        self,
        net_a: kdb.Net,
        region_a: kdb.Region,
        net_b: kdb.Net,
        region_b: kdb.Region,
    ) -> kdb.Region:
        """``region_a & region_b`` of the lower net ``net_a`` and the upper
        ``net_b``, their whole selves unless one is far the larger."""
        if region_a.count() >= _CUT_ABOVE * region_b.count():
            if self._lower is None or self._lower[0] is not net_a:
                self._lower = (net_a, PolygonIndex(region_a))
            near_a = self._lower[1].touching(
                polygon.bbox() for polygon in region_b.each()
            )
            return _boolean(near_a, region_b)
        if region_b.count() >= _CUT_ABOVE * region_a.count():
            if net_b not in self._upper:
                self._upper[net_b] = PolygonIndex(region_b)
            near_b = self._upper[net_b].touching(
                polygon.bbox() for polygon in region_a.each()
            )
            return _boolean(region_a, near_b)
        return _boolean(region_a, region_b)
