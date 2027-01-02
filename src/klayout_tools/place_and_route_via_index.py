"""Spatial indexes for the ASAP7 ``VIA_*`` repair loops (issue #11779).

``kdb.Shapes`` and ``kdb.Layout`` re-sort their whole tree on the first region
query after an insert or erase, so a loop that edits and queries in turn costs
edits x block size. The repair passes therefore keep the geometry they edit in
a :class:`ShapeGrid`, and read what they never edit from ``kdb.Shapes`` built
once (:func:`wire_index`, :class:`FixedContacts`, and :class:`TipMetal`'s
placed-cell metal).
"""

from __future__ import annotations

from itertools import product
from typing import Any

#: Bin edge of the finest grid level, about one ASAP7 standard-cell height.
_BIN_NM = 250.0
#: Ratio of the bin edges of successive grid levels.
_STEP = 8
#: The most bins an entry may cover along one axis. Each axis takes the finest
#: level that keeps to it.
_SPAN = 8


def via_cell_indices(layout: Any, top: Any, routed: set[int] | None) -> set[int]:
    """The DEF reader supplies the exact set during a merge. Standalone
    geometry callers without a DEF use KLayout's via naming convention."""
    if routed is not None:
        return routed
    return {
        cell.cell_index()
        for cell in layout.each_cell()
        if cell.cell_index() != top.cell_index() and cell.name.startswith("VIA_")
    }


class ShapeGrid:
    """Boxed items on a hashed grid: insert, remove and query each cost the
    neighbourhood's entries, not the block's.

    The two axes pick their bin size separately, so an entry is filed in at
    most ``_SPAN`` squared bins however large its box is (a sparse conductor
    can span the block), while a long thin rail keeps narrow bins across it."""

    def __init__(self, dbu_um):
        self._fine = max(1, round(_BIN_NM / (dbu_um * 1000.0)))
        self._bins = {}  # (bin width, bin height) -> {(column, row): keys}
        self._entries = {}
        self._next = 0

    def _edge(self, low, high):
        """The bin edge along one axis for an entry from ``low`` to ``high``."""
        edge = self._fine
        while high // edge - low // edge >= _SPAN:
            edge *= _STEP
        return edge

    @staticmethod
    def _span(box, sizes):
        width, height = sizes
        return (
            range(box.left // width, box.right // width + 1),
            range(box.bottom // height, box.top // height + 1),
        )

    def insert(self, box, item):
        """File ``item`` under ``box``; return the key that removes it."""
        sizes = self._edge(box.left, box.right), self._edge(box.bottom, box.top)
        key, self._next = self._next, self._next + 1
        self._entries[key] = (box, item, sizes)
        bins = self._bins.setdefault(sizes, {})
        for cell in product(*self._span(box, sizes)):
            bins.setdefault(cell, set()).add(key)
        return key

    def remove(self, key):
        box, _, sizes = self._entries.pop(key)
        for cell in product(*self._span(box, sizes)):
            self._bins[sizes][cell].discard(key)

    def touching(self, box):
        """``(key, item)`` of every entry whose box touches ``box`` (edge and
        corner contact included), oldest first."""
        found = set()
        for sizes, bins in self._bins.items():
            columns, rows = self._span(box, sizes)
            # Never walk more bins than are in use: a query box can be large.
            if len(columns) * len(rows) > len(bins):
                cells = (c for c in bins if c[0] in columns and c[1] in rows)
            else:
                cells = product(columns, rows)
            for cell in cells:
                found.update(bins.get(cell, ()))
        entries = self._entries
        return [(k, entries[k][1]) for k in sorted(found) if entries[k][0].touches(box)]

    def items(self, box):
        return [item for _, item in self.touching(box)]


def merged_grid(region, dbu_um):
    """``region``'s merged polygons, indexed for editing."""
    grid = ShapeGrid(dbu_um)
    for polygon in region.each_merged():
        grid.insert(polygon.bbox(), polygon)
    return grid


def wire_index(kdb, wire):
    """The merged ``wire`` region as ``Shapes`` the pad trim only queries.

    It is cut into trapezoids, so a pad on a row-long rail does not fetch the
    whole rail. Only rectilinear outlines cut exactly: an oblique one (a macro
    pin) would move on the integer grid, so it is stored whole.
    """
    shapes = kdb.Shapes()
    shapes.insert(wire.rectilinear().decompose_trapezoids_to_region())
    shapes.insert(wire.non_rectilinear())
    return shapes


class PadSides:
    """Spatial indexes for the different uses of M1 pad edges in tip repair.

    All placed pads exclude via metal from wire repairs. Only top-level pads
    enclosing one V1 cut qualify for notch fills. Growing the opposite wire
    lip further requires a recessed side on a pad with a cut-flush side.
    """

    def __init__(self, kdb, pads, landings):
        self.placed = kdb.Shapes()
        self.placed.insert(pads.edges())
        self.eligible = kdb.Shapes()
        self.recessed = kdb.Shapes()
        cut_flush_pads = {pad for pad, flush in landings.values() if flush}
        for side, (pad, flush) in landings.items():
            edge = kdb.Edge(side.p1, side.p2)
            self.eligible.insert(edge)
            if not flush and pad in cut_flush_pads:
                self.recessed.insert(edge)


class FixedContacts:
    """The V0 and V1 cuts, passive markers and M1 pin labels an M1 repair must
    not meet. No repair edits these layers, so each is flattened and indexed
    once."""

    def __init__(self, kdb, layout, top, cut_index):
        self._kdb = kdb
        self._cuts, self._v0, self._passive, self._labels = (
            kdb.Shapes() for _ in range(4)
        )
        self._cuts.insert(kdb.Region(top.begin_shapes_rec(cut_index)))
        layers = ((18, self._v0), (112, self._passive), (113, self._passive))
        for layer, shapes in layers:
            index = layout.find_layer(layer, 0)
            if index is not None:
                shapes.insert(kdb.Region(top.begin_shapes_rec(index)))
        label_index = layout.find_layer(19, 251)
        if label_index is not None:
            self._labels.insert(kdb.Texts(top.begin_shapes_rec(label_index)))

    def _near(self, shapes, box):
        return self._kdb.Region([s.polygon for s in shapes.each_touching(box)])

    def cuts(self, box):
        return self._near(self._cuts, box)

    def markers(self, box):
        """The V0 cuts and passive markers touching ``box``."""
        return self._near(self._v0, box) + self._near(self._passive, box)

    def labelled(self, added):
        """Whether an M1 pin label meets the ``added`` region."""
        found = [s.text for s in self._labels.each_touching(added.bbox())]
        return not self._kdb.Texts(found).interacting(added).is_empty()

    def blocks(self, added, own=None):
        """Whether ``added`` metal meets a cut, passive marker or M1 pin label.

        A V0 or V1 cut wholly inside the conductor ``own`` is already that
        conductor's, so metal added to ``own`` may abut it (issue #12600)."""
        box = added.bbox()
        reached = (self.cuts(box) + self._near(self._v0, box)).interacting(added)
        if own is not None:
            reached -= own
        passive = self._near(self._passive, box)
        return (
            not reached.is_empty()
            or not added.interacting(passive).is_empty()
            or self.labelled(added)
        )


class TipMetal:
    """M1 as the wire-tip retraction sees it: the top cell's own shapes, which
    it cuts, over the placed cells' shapes, which it never does."""

    def __init__(self, kdb, layout, top, metal_index):
        self._kdb = kdb
        self._shapes = top.shapes(metal_index)
        self._own = ShapeGrid(layout.dbu)
        for shape in self._shapes.each(kdb.Shapes.SRegions):
            self._own.insert(shape.bbox(), shape)
        self._placed = kdb.Shapes()
        iterator = top.begin_shapes_rec(metal_index)
        iterator.min_depth = 1
        for item in iterator.each():
            self._placed.insert(item.shape(), item.trans())

    def nearby(self, box):
        """The merged M1 of every shape touching ``box``."""
        placed = self._placed.each_touching(self._kdb.Shapes.SRegions, box)
        shapes = [*self._own.items(box), *placed]
        return self._kdb.Region([shape.polygon for shape in shapes]).merged()

    def placed_touching(self, box):
        """Whether any placed cell's shape on M1 touches ``box``."""
        return any(True for _ in self._placed.each_touching(box))

    def retract(self, strip):
        """Cut ``strip`` out of the top cell's own M1 shapes, keeping each
        one's properties (the reader stamps net names there)."""
        for key, shape in self._own.touching(strip):
            if not shape.bbox().overlaps(strip):
                continue
            rest = self._kdb.Region(shape.polygon) - self._kdb.Region(strip)
            prop_id = shape.prop_id
            self._own.remove(key)
            shape.delete()
            for polygon in rest.each():
                piece = self._shapes.insert(
                    polygon.bbox() if polygon.is_box() else polygon
                )
                piece.prop_id = prop_id
                self._own.insert(piece.bbox(), piece)
