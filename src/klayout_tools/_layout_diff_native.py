"""KLayout's own scan of a flattened layer (issue #9963).

PR #9957 replaced KLayout's region scaling with a per-shape placement so that
magnified, rotated and path outlines snap on the comparison grid. That was
several times slower on the common case that needs none of it: an integer
ratio between the units and instances that only translate, turn by a multiple
of 90 degrees or mirror. There the placement of every shape is an integer
transform. KLayout can place it natively when its source coordinates fit,
then scale by the whole-number factor. :func:`native_layer` is that scan, and
:func:`exact_placement_layers` names the layers that cannot take it.
"""

from __future__ import annotations

from collections import Counter
from typing import Any, NamedTuple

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
        # A lazy region can count placements of a selected root in its parents.
        if any(not root.is_top() for root in roots):
            region.flatten()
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


def _displacement_bound(instance: Any) -> int:
    """Upper bound on either displacement component, over every array member."""

    def magnitude(vector: Any) -> int:
        return max(abs(vector.x), abs(vector.y))

    return (
        magnitude(instance.trans.disp)
        + max(0, instance.na - 1) * magnitude(instance.a)
        + max(0, instance.nb - 1) * magnitude(instance.b)
    )


class ExactLayers(NamedTuple):
    paths: set[int]
    wide_coordinates: set[int]


def _check_local_shapes(
    layout: Any, cell: Any, layers: list[int], displacement: int, exact: ExactLayers
) -> None:
    """Check each shape in its defining cell, before any instance placement."""
    import klayout.db as kdb

    # Orthogonal transforms only swap or negate components. Even after every
    # ancestor translation, coordinates this far from zero fit signed storage.
    limit = 2**31 - 1 - displacement

    def fits(box: Any) -> bool:
        return all(abs(v) <= limit for v in (box.left, box.bottom, box.right, box.top))

    shapes = kdb.RecursiveShapeIterator(layout, cell, layers)
    shapes.max_depth = 0
    # A top cell's own coordinates are already stored at their final positions.
    # A leaf's box includes its labels and is wholly in local coordinates.
    if cell.is_top() or (cell.is_leaf() and fits(cell.bbox())):
        shapes.shape_flags = kdb.Shapes.SPaths
    for item in shapes.each():
        shape = item.shape()
        if shape.is_path():
            exact.paths.add(item.layer())
        elif not fits(shape.bbox()):
            exact.wide_coordinates.add(item.layer())


def exact_placement_layers(layout: Any, roots: list[Any]) -> ExactLayers | None:
    """Layers needing exact path outlines or wider source placement coordinates.

    A complex instance sends every layer to exact placement (``None``).
    For integer transforms, bound the total displacement from the roots to
    each defining cell without expanding arrays or revisiting shared cells.
    """
    layers = layout.layer_indexes()
    exact = ExactLayers(set(), set())
    displacements = {root.cell_index(): 0 for root in roots}
    for index in layout.each_cell_top_down():
        if index not in displacements:
            continue
        cell = layout.cell(index)
        displacement = displacements[index]
        _check_local_shapes(layout, cell, layers, displacement, exact)
        for instance in cell.each_inst():
            if instance.is_complex():
                return None
            child = instance.cell_index
            displacements[child] = max(
                displacements.get(child, 0),
                displacement + _displacement_bound(instance),
            )
    return exact
