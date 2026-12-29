"""Neighbourhood lookups over one merged metal layer that patches are added to,
for :mod:`~klayout_tools.place_and_route_power_stack` (issue #11180).

Every check that pass makes concerns the few nanometres around one via stack,
but asking the whole-layer ``Region`` (``m4.interacting(via)``, ``m4 -
landing``, ``m3 - stub``) sweeps every polygon of the layer once per target,
which is quadratic in the number of stacks. :class:`PatchedLayer` answers the
same questions from the geometry near the query box.

It keeps two stores, because they change differently:

* the layer as first read, cut into trapezoids (so that one huge mesh polygon
  does not make every lookup cost its whole outline), in a scratch KLayout
  ``Shapes`` that is never written to again. A query after a ``Shapes`` insert
  re-sorts the whole container, so patches must not go there;
* the patches added so far, in a uniform tile grid.

Every piece and patch knows which conductor (connected polygon) it belongs to.
A patch joins all the conductors it touches, corners included, as
``Region.merged`` would, so "the same conductor" stays the whole connected
polygon however far it reaches.
"""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

#: Tile pitch of the patch grid, a few times a patch's longest side.
_TILE_NM = 1000.0


class PatchedLayer:
    """One merged layer (``region``) plus the patch boxes :meth:`add`-ed."""

    def __init__(self, kdb: Any, region: Any, dbu_um: float) -> None:
        self._kdb = kdb
        self._region = region
        self._layout = kdb.Layout()
        cell = self._layout.create_cell("LAYER")
        self._pieces = cell.shapes(self._layout.layer(0, 0))
        # Union-find over conductors, and each root's whole polygons.
        self._parent: list[int] = []
        self._members: dict[int, list[Any]] = {}
        for polygon in region.each_merged():
            tag = {0: self._new_conductor(polygon)}
            # Trapezoids are exact only for rectilinear outlines.
            if polygon.is_rectilinear():
                for piece in polygon.decompose_trapezoids():
                    self._pieces.insert(kdb.SimplePolygonWithProperties(piece, tag))
            else:
                self._pieces.insert(kdb.PolygonWithProperties(polygon, tag))
        self._tile = max(1, int(round(_TILE_NM / 1000.0 / dbu_um)))
        self._patches: list[tuple[Any, int]] = []
        self._tiles: dict[tuple[int, int], list[int]] = {}

    def _new_conductor(self, polygon: Any) -> int:
        conductor = len(self._parent)
        self._parent.append(conductor)
        self._members[conductor] = [polygon]
        return conductor

    def _root(self, conductor: int) -> int:
        parent = self._parent
        while parent[conductor] != conductor:
            parent[conductor] = parent[parent[conductor]]
            conductor = parent[conductor]
        return conductor

    def _join(self, first: int, second: int) -> None:
        keep, drop = self._root(first), self._root(second)
        if keep == drop:
            return
        if len(self._members[keep]) < len(self._members[drop]):
            keep, drop = drop, keep
        self._parent[drop] = keep
        self._members[keep] += self._members.pop(drop)

    def _tiles_of(self, box: Any) -> Iterator[tuple[int, int]]:
        for i in range(box.left // self._tile, box.right // self._tile + 1):
            for j in range(box.bottom // self._tile, box.top // self._tile + 1):
                yield i, j

    def _near(self, box: Any) -> list[tuple[Any, int]]:
        """``(polygon, conductor)`` of every piece and patch whose bbox
        touches ``box``."""
        found = [
            (shape.polygon, self._root(shape.property(0)))
            for shape in self._pieces.each_touching(box)
        ]
        seen = {i for tile in self._tiles_of(box) for i in self._tiles.get(tile, ())}
        for i in sorted(seen):
            patch, conductor = self._patches[i]
            if patch.touches(box):
                found.append((self._kdb.Polygon(patch), self._root(conductor)))
        return found

    def _conductors_at(self, at: Any) -> set[int]:
        """The conductors ``Region.interacting`` reports for ``at``, a box
        or a patch polygon."""
        probe = self._kdb.Region(at)
        return {
            conductor
            for polygon, conductor in self._near(at.bbox())
            if not self._kdb.Region(polygon).interacting(probe).is_empty()
        }

    def near(self, box: Any) -> Any:
        """The metal around ``box``: equal to the whole layer under any boolean
        confined to ``box``."""
        return self._kdb.Region([polygon for polygon, _ in self._near(box)])

    def conductor(self, at: Any, within: Any) -> Any:
        """The part around ``within`` of every polygon touching ``at``."""
        own = self._conductors_at(at)
        return self._kdb.Region(
            [polygon for polygon, conductor in self._near(within) if conductor in own]
        )

    def polygons(self, box: Any) -> Any:
        """The whole merged polygons touching ``box``."""
        found = self._conductors_at(box)
        return self._kdb.Region(
            [member for conductor in found for member in self._members[conductor]]
        ).merged()

    def add(self, patch: Any) -> None:
        """Add the patch (a box or a polygon), joining it to every conductor
        it touches."""
        touched = self._conductors_at(patch)
        conductor = self._new_conductor(self._kdb.Polygon(patch))
        for other in touched:
            self._join(conductor, other)
        for tile in self._tiles_of(patch.bbox()):
            self._tiles.setdefault(tile, []).append(len(self._patches))
        self._patches.append((patch, conductor))

    def region(self) -> Any:
        """The whole layer with every patch added (one pass, not per target)."""
        out = self._region.dup()
        for patch, _ in self._patches:
            out.insert(patch)
        return out
