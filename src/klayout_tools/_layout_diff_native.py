"""KLayout's own scan of a flattened layer (issue #9963).

PR #9957 replaced KLayout's region scaling with a per-shape placement so that
magnified, rotated and path outlines snap on the comparison grid. That was
several times slower on the common case that needs none of it: an integer
ratio between the units and instances that only translate, turn by a multiple
of 90 degrees or mirror. There the placement of every shape is an integer
transform, which KLayout's scan reproduces exactly once its result is scaled
by the whole-number factor. :func:`native_layer` is that scan, and
:func:`exact_placement_layers` names the layers that cannot take it.
"""

from __future__ import annotations

from collections import Counter
from typing import Any

from ._layout_diff_placement import Bounds, LabelKey, fits_coordinates


def native_region(roots: list[Any], index: int) -> Any:
    """The layer's polygon-bearing shapes under ``roots``, placed, not merged."""
    import klayout.db as kdb

    region = kdb.Region()
    for root in roots:
        region += kdb.Region(root.begin_shapes_rec(index))
    return region


def region_bounds(region: Any) -> Bounds | None:
    box = region.bbox()
    return None if box.empty() else (box.left, box.bottom, box.right, box.top)


def native_layer(
    roots: list[Any], index: int, factor: int = 1
) -> tuple[Any, int, Bounds | None, Counter[LabelKey], Bounds | None] | None:
    """One layer as KLayout places it, scaled onto the grid by a whole ``factor``.

    The region, its polygon count, the scaled bounds, the labels with scaled
    positions, and the bounds as drawn. ``None`` when the scaled bounds would
    leave the signed 32-bit range: only the per-shape placement keeps such
    bounds in Python integers.
    """
    import klayout.db as kdb

    region = native_region(roots, index)
    labels: Counter[LabelKey] = Counter()
    for root in roots:
        for text in kdb.Texts(root.begin_shapes_rec(index)).each():
            labels[text.string, text.x * factor, text.y * factor] += 1
    drawn = region_bounds(region)
    if factor == 1 or drawn is None:
        return region, region.count(), drawn, labels, drawn
    bounds = (
        drawn[0] * factor,
        drawn[1] * factor,
        drawn[2] * factor,
        drawn[3] * factor,
    )
    if not fits_coordinates(bounds):
        return None
    region = region.transformed_icplx(kdb.ICplxTrans(factor, 0, False, 0, 0))
    return region, region.count(), bounds, labels, drawn


def exact_placement_layers(layout: Any, roots: list[Any]) -> set[int] | None:
    """The layer indexes under ``roots`` that need the per-shape placement.

    ``None`` when every layer does: an instance below the roots carries a
    magnification, or a rotation that is not a multiple of 90 degrees, so the
    composed placement of its shapes is not an integer transform. Otherwise
    KLayout's own scan places the shapes of every other layer exactly as the
    per-shape placement does. The layers returned carry a path: KLayout rounds
    a path's outline in the unit of the cell that drew it, while the per-shape
    placement forms the outline with fractions and snaps it once on the
    comparison grid.
    """
    import klayout.db as kdb

    layers = layout.layer_indexes()
    exact: set[int] = set()
    visited: set[int] = set()
    pending = list(roots)
    while pending:
        cell = pending.pop()
        if cell.cell_index() in visited:
            continue
        visited.add(cell.cell_index())
        for instance in cell.each_inst():
            if instance.is_complex():
                return None
            pending.append(instance.cell)
        # Depth 0: the paths this cell draws itself, on every layer at once.
        paths = kdb.RecursiveShapeIterator(layout, cell, layers)
        paths.max_depth = 0
        paths.shape_flags = kdb.Shapes.SPaths
        for _ in paths.each():
            exact.add(paths.layer())
    return exact
