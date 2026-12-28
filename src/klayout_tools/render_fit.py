"""Viewport selection for ``klt render``: the ``--fit geometry`` extent and
the zoom target of every fit path (issues #8729, #9382).

KLayout's cell bounding box counts every text anchor, so a label placed far
from the drawn geometry stretches ``zoom_fit()`` even with labels hidden.
:func:`geometry_dbox` computes the extent of the non-text shapes instead, and
:func:`set_viewport` turns the chosen path plus ``--margin-um`` into the box
handed to ``LayoutView.zoom_box()``.
Split out of ``render.py`` to keep that module under the per-file size limit.
"""

from __future__ import annotations

from typing import Any

#: ``fit`` modes (issue #8729): ``layout`` is KLayout's own ``zoom_fit()``
#: (today's default, unchanged), whose extent includes every text anchor;
#: ``geometry`` fits the viewport to the bounding box of the non-text
#: shapes only, so a label anchored far from the drawn geometry cannot
#: shrink the layout in the frame.
FIT_LAYOUT = "layout"
FIT_GEOMETRY = "geometry"
FIT_MODES = (FIT_LAYOUT, FIT_GEOMETRY)


def set_viewport(
    view: Any,
    bbox: tuple[float, float, float, float] | None,
    fit: str,
    margin_um: float = 0.0,
) -> None:
    """Zoom ``view`` to an explicit ``bbox``, else to the ``fit`` mode's
    extent (issue #8729), else to KLayout's whole-layout fit.

    A positive ``margin_um`` (issue #9382) is added to the *unpadded* box of
    that path on all four sides before ``zoom_box()`` pads it to the canvas's
    aspect ratio. For ``"layout"`` that box is the rendered cell's own
    bounding box -- the cellview's active cell, the ``--top`` cell when one
    is given -- not the viewport ``zoom_fit()`` produces, which carries a
    border of its own. At ``0`` every path runs exactly as it did before
    the option existed."""
    import klayout.db as kdb

    if bbox is not None:
        bbox_left, bbox_bottom, bbox_right, bbox_top = bbox
        # `zoom_box()` already expands the requested box to the canvas's
        # pixel aspect ratio (padding the shorter axis, centered on the
        # request) rather than stretching the image to fit -- verified
        # against the installed klayout package, 2026-08-11 -- so no
        # manual aspect-ratio math is needed here, matching `zoom_fit()`'s
        # existing whole-layout behaviour.
        view.zoom_box(
            kdb.DBox(bbox_left, bbox_bottom, bbox_right, bbox_top).enlarged(margin_um)
        )
    else:
        geometry = geometry_dbox(view.cellview(0)) if fit == FIT_GEOMETRY else None
        if geometry is not None:
            view.zoom_box(geometry.enlarged(margin_um))
        elif margin_um > 0 and (cell := view.cellview(0).cell) is not None:
            view.zoom_box(cell.dbbox().enlarged(margin_um))
        else:
            view.zoom_fit()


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
