"""Geometry-only viewport extent for ``klt render --fit geometry`` (issue #8729).

KLayout's cell bounding box counts every text anchor, so a label placed far
from the drawn geometry stretches ``zoom_fit()`` even with labels hidden.
:func:`geometry_dbox` computes the extent of the non-text shapes instead.
Split out of ``render.py`` to keep that module under the per-file size limit.
"""

from __future__ import annotations

from typing import Any


def geometry_dbox(cellview: Any) -> Any:
    """The micrometre bounding box of the non-text shapes reachable from
    ``cellview``'s cell, or ``None`` when there are none.

    Walks the hierarchy bottom-up over cell *definitions* (not the flattened
    shapes): each cell's own shape tables are scanned once and its extent is
    reused for every orthogonal placement. Non-orthogonal placements need an
    exact, shape-by-shape measurement of the flattened child; that is taken
    once per distinct (child cell, rotation, magnification, mirror) and
    shifted by each placement's displacement, so a die repeating one rotated
    cell many times re-walks its shapes only once.
    """
    import klayout.db as kdb

    layout = cellview.layout()
    cell = cellview.cell
    if cell is None:
        return None
    reachable = set(cell.called_cells())
    reachable.add(cell.cell_index())
    layer_indexes = list(layout.layer_indexes())
    flags = kdb.Shapes.SAll - kdb.Shapes.STexts
    measured: dict[tuple[int, float, float, bool], Any] = {}

    def exact(cell_index: int, trans: Any) -> Any:
        key = (cell_index, trans.angle, trans.mag, trans.is_mirror())
        base = measured.get(key)
        if base is None:
            origin = kdb.ICplxTrans(trans.mag, trans.angle, trans.is_mirror(), 0, 0)
            base = _shapes_box(layout, cell_index, layer_indexes, flags, origin)
            measured[key] = base
        return base.moved(trans.disp)

    boxes: dict[int, Any] = {}
    for index in layout.each_cell_bottom_up():
        if index not in reachable:
            continue
        current = layout.cell(index)
        box = _own_shapes_box(current, layer_indexes, flags)
        for inst in current.each_inst():
            child = boxes.get(inst.cell_index)
            if child is None or child.empty():
                continue
            box += _instance_box(
                inst.cell_inst,
                child,
                lambda trans, ci=inst.cell_index: exact(ci, trans),
            )
        boxes[index] = box

    extent = boxes.get(cell.cell_index())
    if extent is None or extent.empty():
        return None
    return extent.to_dtype(layout.dbu)


def _own_shapes_box(cell: Any, layer_indexes: list[int], flags: int) -> Any:
    """The bounding box of ``cell``'s own (not its children's) non-text
    shapes, in the cell's coordinates."""
    import klayout.db as kdb

    box = kdb.Box()
    for layer_index in layer_indexes:
        for shape in cell.shapes(layer_index).each(flags):
            box += shape.bbox()
    return box


def _instance_box(array: Any, child: Any, exact: Any) -> Any:
    """The bounding box of every placement of ``child`` in ``array``.

    ``child`` is the child cell's non-text bounding box; ``exact(trans)``
    returns the bounding box of the child's non-text shapes under ``trans``
    measured shape by shape. Rotating ``child`` itself is exact only for
    orthogonal placements (multiples of 90 degrees, any magnification): at
    any other angle the rotated box's empty corners would inflate the extent,
    so those placements are measured with ``exact`` instead.
    """
    import klayout.db as kdb

    def single(trans: Any) -> Any:
        if trans.is_ortho():
            return child.transformed(trans)
        return exact(trans)

    if array.is_regular_array():
        # The extreme placements of a regular array are its four corners;
        # the extent is their union, without iterating na * nb placements.
        placed = single(array.cplx_trans)
        a = array.a * max(array.na - 1, 0)
        b = array.b * max(array.nb - 1, 0)
        box = placed.dup()
        for offset in (a, b, a + b):
            box += placed.moved(offset)
        return box
    box = kdb.Box()
    for trans in array.each_cplx_trans():
        box += single(trans)
    return box


def _shapes_box(
    layout: Any, cell_index: int, layer_indexes: list[int], flags: int, trans: Any
) -> Any:
    """The exact bounding box of ``cell_index``'s non-text shapes (flattened)
    under ``trans``: each shape is transformed as a polygon/edge before its
    box is taken, so a non-orthogonal rotation does not over-estimate."""
    import klayout.db as kdb

    box = kdb.Box()
    it = kdb.RecursiveShapeIterator(layout, layout.cell(cell_index), layer_indexes)
    it.shape_flags = flags
    while not it.at_end():
        shape = it.shape()
        full = trans * it.trans()
        if shape.is_edge():
            box += shape.edge.transformed(full).bbox()
        elif shape.is_edge_pair():
            box += shape.edge_pair.transformed(full).bbox()
        else:
            polygon = shape.polygon
            if polygon is not None:
                box += polygon.transformed(full).bbox()
            else:
                box += shape.bbox().transformed(full)
        it.next()
    return box
