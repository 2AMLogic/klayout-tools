"""Bbox-indexed candidates for the per-fragment port and cut-face lookups.

:func:`~klayout_tools.extract_fragment_resistance._region_n_squares` measures
every connected fragment of a net's conductor against the net's **whole**
landing geometry (its contacts and the vias either side) and the
**layout-wide** drawn layer of the role: ``(port_region & fragment).merged()``
once per fragment per landing layer, and
``fragment.edges().inside_part(drawn_region)`` once per fragment. Each of
those is one edge sweep over every polygon of the whole region, so the stage
costs ``fragments x (ports + drawn shapes)`` inside a net -- quadratic in the
two counts that grow together on a filled top, where an abstracted macro's
kept interior metal and a rail net's local-interconnect dots give the same
nets both the most fragments and the most landings. On issue #9372's fixture
(one 1 kB SRAM plus 19k fillers) those two lines took 84% of
``parasitics_compute``, itself 95% of a ~30 min ``post_route_spef``
extraction.

:class:`TouchingRegionIndex` loads a region into a scratch cell once and, per
fragment, hands back only the polygons whose bbox touches the fragment's bbox
(``Shapes#each_touching``) -- the same neighbourhood trick as
:class:`~klayout_tools._drawn_shape_index.DrawnShapeIndex`, which made
``_detect_dead_metal``'s per-cluster count sub-quadratic (issue #8419). The
caller then runs the *unchanged* boolean over that neighbourhood. The result
equals the whole-region one by construction: a polygon whose bbox does not
touch the fragment's bbox shares no point with the fragment, so it adds
nothing to the intersection and no part of a fragment edge lies inside it.
``Shapes#each_touching`` is inclusive of a shared edge, corner, zero-height
or zero-width bbox, so such a polygon is still handed back rather than left
to a shorter definition of "near". The *order* of the landings and cut edges
is KLayout's, not ours: ``tests/test_extract_fragment_window.py`` pins it,
against the whole-region calls the index replaced, on a fixed fixture and on
seeded random ones.

:func:`index_for` keeps one index per live ``Region`` object. The layout-wide
drawn layers are the same objects for every net and role of an extraction,
so each is loaded once per extraction instead of once per net and role
(loading is linear too: ~0.5 us per polygon), while a net's own contact and
via regions are loaded once per net and shared by every fragment and role
that reads them.
"""

from __future__ import annotations

import weakref
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    import klayout.db as kdb

#: How many indexed regions to keep. An extraction holds at most a dozen
#: layout-wide drawn layers plus the current net's handful of contact/via
#: regions live at once; entries whose region has been garbage-collected are
#: dropped first, and the oldest go only if live ones still exceed this.
_INDEXED_MAX = 32

#: ``(weakref to the region, its index, the stamp it was indexed under)``,
#: keyed by ``id(region)``. The weakref, not the key, decides a hit: a dead
#: one means the object at that address is a different region.
_indexed: dict[int, tuple[weakref.ref[kdb.Region], TouchingRegionIndex, tuple]] = {}


class TouchingRegionIndex:
    """One scratch copy of ``region``'s raw polygons; call :meth:`touching`
    per fragment with the fragment's bbox.

    ``Shapes#insert(Region)`` stores the region's raw polygons whatever its
    merged semantics -- the population the whole-region boolean swept.
    """

    def __init__(self, region: kdb.Region) -> None:
        import klayout.db as kdb

        self._merged_semantics = region.merged_semantics
        self._layout = kdb.Layout()
        cell = self._layout.create_cell("INDEXED")
        self._layer = self._layout.layer(0, 0)
        self._shapes = cell.shapes(self._layer)
        self._shapes.insert(region)

    def is_empty(self) -> bool:
        """Whether the indexed region holds no polygon at all."""
        return self._shapes.is_empty()

    def touching(self, box: kdb.Box) -> kdb.Region:
        """The polygons whose bbox touches ``box``, under the merged
        semantics the indexed region had."""
        import klayout.db as kdb

        candidates = kdb.Region(
            [shape.polygon for shape in self._shapes.each_touching(box)]
        )
        candidates.merged_semantics = self._merged_semantics
        return candidates


def _stamp(region: kdb.Region) -> tuple:
    """What an in-place mutation of ``region`` is expected to change: its
    polygon count, its bbox (both cached by KLayout, so both cheap) and its
    merged semantics."""
    return (region.count(), region.bbox(), region.merged_semantics)


def index_for(region: kdb.Region) -> TouchingRegionIndex:
    """The :class:`TouchingRegionIndex` for ``region``, built on first use
    and reused while ``region`` is alive and still reports the polygon
    count, bbox and merged semantics it was indexed under.

    Keyed by object identity on purpose: a geometric key would cost the
    whole-region scan this module exists to avoid. The price is the stamp
    check, which is what keeps a region mutated in place (``+=``, ``insert``,
    ``merge``) from being served the polygons it had before.
    """
    key = id(region)
    stamp = _stamp(region)
    entry = _indexed.get(key)
    if entry is not None and entry[0]() is region and entry[2] == stamp:
        return entry[1]
    if len(_indexed) >= _INDEXED_MAX:
        for stale in [k for k, held in _indexed.items() if held[0]() is None]:
            del _indexed[stale]
        while len(_indexed) >= _INDEXED_MAX:
            del _indexed[next(iter(_indexed))]
    index = TouchingRegionIndex(region)
    _indexed[key] = (weakref.ref(region), index, stamp)
    return index
