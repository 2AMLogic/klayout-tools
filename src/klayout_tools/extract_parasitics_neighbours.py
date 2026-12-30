"""Candidate search for the net-pair coupling passes of ``klt extract
--parasitics``: which per-net regions come near enough to a given one to be
worth an exact geometry check. Shared by the vertical-overlap pass
(:mod:`klayout_tools.extract_parasitics_coupling`, issue #12187) and the
cross-layer passes (:mod:`klayout_tools.extract_parasitics_cross`), so that
neither has to compare every net against every other.

A leaf by design: it imports only ``klayout.db``. A **private implementation
module, not part of the public API**.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Callable

    import klayout.db as kdb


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
