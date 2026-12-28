"""Spatial indexes for the ASAP7 ``VIA_*`` repair loops (issue #11779).

``kdb.Shapes`` and ``kdb.Layout`` re-sort their whole tree on the first region
query after an insert or erase, so a loop that edits and queries in turn costs
edits x block size. The repair passes therefore keep the geometry they edit in
a :class:`ShapeGrid`, and read what they never edit from ``kdb.Shapes`` built
once (:class:`FixedContacts`, and :class:`TipMetal`'s placed-cell metal).
"""

from __future__ import annotations

#: Bin edge of the fine grid, about one ASAP7 standard-cell height.
_BIN_NM = 250.0
#: Fine bins along one side of a coarse bin; also how many fine bins an entry
#: may cover before it is filed in the coarse grid instead.
_COARSE = 64


class ShapeGrid:
    """Boxed items on a hashed grid: insert, remove and query each cost the
    neighbourhood's entries, not the block's."""

    def __init__(self, dbu_um):
        fine = max(1, round(_BIN_NM / (dbu_um * 1000.0)))
        self._sizes = (fine, fine * _COARSE)
        self._bins = ({}, {})
        self._entries = {}
        self._next = 0

    def _span(self, box, level):
        size = self._sizes[level]
        return (
            range(box.left // size, box.right // size + 1),
            range(box.bottom // size, box.top // size + 1),
        )

    def insert(self, box, item):
        """File ``item`` under ``box``; return the key that removes it."""
        columns, rows = self._span(box, 0)
        level = int(len(columns) * len(rows) > _COARSE)
        if level:
            columns, rows = self._span(box, level)
        key, self._next = self._next, self._next + 1
        self._entries[key] = (box, item, level)
        for x in columns:
            for y in rows:
                self._bins[level].setdefault((x, y), set()).add(key)
        return key

    def remove(self, key):
        box, _, level = self._entries.pop(key)
        columns, rows = self._span(box, level)
        for x in columns:
            for y in rows:
                self._bins[level][x, y].discard(key)

    def touching(self, box):
        """``(key, item)`` of every entry whose box touches ``box`` (edge and
        corner contact included), oldest first."""
        found = set()
        for level, bins in enumerate(self._bins):
            columns, rows = self._span(box, level)
            for x in columns:
                for y in rows:
                    found.update(bins.get((x, y), ()))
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


class FixedContacts:
    """The V1 cuts, passive markers and M1 pin labels an M1 repair must not
    meet. No repair edits these layers, so each is flattened and indexed once."""

    def __init__(self, kdb, layout, top, cut_index):
        self._kdb = kdb
        self._cuts, self._markers, self._labels = (kdb.Shapes() for _ in range(3))
        self._cuts.insert(kdb.Region(top.begin_shapes_rec(cut_index)))
        for layer in (18, 112, 113):
            index = layout.find_layer(layer, 0)
            if index is not None:
                self._markers.insert(kdb.Region(top.begin_shapes_rec(index)))
        label_index = layout.find_layer(19, 251)
        if label_index is not None:
            self._labels.insert(kdb.Texts(top.begin_shapes_rec(label_index)))

    def cuts(self, box):
        return self._kdb.Region([s.polygon for s in self._cuts.each_touching(box)])

    def markers(self, box):
        return self._kdb.Region([s.polygon for s in self._markers.each_touching(box)])

    def labelled(self, added):
        """Whether an M1 pin label meets the ``added`` region."""
        found = [s.text for s in self._labels.each_touching(added.bbox())]
        return not self._kdb.Texts(found).interacting(added).is_empty()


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
