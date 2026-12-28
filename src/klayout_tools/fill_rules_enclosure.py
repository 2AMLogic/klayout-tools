"""The enclosure test behind a ``klt fill --rules`` entry's ``enclosed_by``.

A group is the union of its fill layer's shapes (those of the input and those
placed in this run) and its drawn layers, merged first, so abutting pieces
enclose together. A candidate rectangle satisfies the group when it lies
wholly inside that union, no nearer to its outline than the margin, by
Euclidean distance; exactly at the margin is enough.

Both conditions are decided in exact integer and rational arithmetic on the
union's outline (:mod:`.fill_rules_union`), from the shapes as drawn.
``Region.sized`` and ``Region.inside`` are not used: beside a sloped edge they
can accept a rectangle that is closer than the margin, or that crosses the
outline.
"""

from __future__ import annotations

from collections.abc import Sequence
from fractions import Fraction
from math import ceil, nextafter
from operator import le, lt
from typing import Any

from .fill_rules_file import EnclosureGroup
from .fill_rules_union import ExactUnion, Segment

#: The range of a layout coordinate.
_LOWEST, _HIGHEST = -(2**31), 2**31 - 1


def enclosed_candidates(
    kdb: Any,
    layout: Any,
    top_cell: Any,
    groups: Sequence[EnclosureGroup],
    cands: list[Any],
    placed: dict[tuple[int, int], list[Any]],
    dbu: float,
) -> list[Any]:
    """``cands`` that lie inside every group by its margin, in the order given.

    ``placed`` is the fill placed earlier in this run, by fill layer. An empty
    union keeps nothing.
    """
    for group in groups:
        if not cands:
            break
        polygons = [kdb.Polygon(box) for box in placed[group.fill_layer]]
        for lay in (group.fill_layer, *group.drawn_layers):
            polygons += _drawn_polygons(kdb, layout, top_cell, lay)
        margin = dbu_units(group.margin_um, dbu)
        cands = _within(kdb, ExactUnion(kdb, polygons), margin, cands)
    return cands


def dbu_units(value_um: float, dbu: float) -> Fraction:
    """``value_um`` in database units, exactly as the two are written: it need
    not be a whole number of them."""
    # GDS readback can shift a nominal decimal DBU by one float step.
    nominal_dbu = float(f"{dbu:.15g}")
    if nextafter(dbu, nominal_dbu) == nominal_dbu:
        dbu = nominal_dbu
    return Fraction(str(value_um)) / Fraction(str(dbu))


def _drawn_polygons(
    kdb: Any, layout: Any, top_cell: Any, lay: tuple[int, int], search: Any = None
) -> list[Any]:
    """The shapes on ``lay`` under ``top_cell``, each as drawn: merging them
    would move the points where sloped edges cross. A search box selects
    complete shapes by their bounding boxes."""
    index = layout.find_layer(*lay)
    if index is None:
        return []
    iterator = (
        top_cell.begin_shapes_rec_touching(index, search)
        if search is not None
        else top_cell.begin_shapes_rec(index)
    )
    region = kdb.Region(iterator)
    return [polygon.dup() for polygon in region.each()]


def _within(
    kdb: Any, union: ExactUnion, margin: Fraction, cands: list[Any]
) -> list[Any]:
    """``cands`` inside ``union``, ``margin`` database units or more from its
    outline."""
    # This also keeps an oversized margin out of the coordinates queried below.
    if 2 * margin >= min(union.extent()):
        return []
    outline = union.outline()
    index = kdb.Shapes()
    for frame in outline:
        index.insert(frame)
    reach = ceil(margin)
    squared = margin * margin

    def clear(tile: Any) -> bool:
        near = kdb.Box(
            max(tile.left - reach, _LOWEST),
            max(tile.bottom - reach, _LOWEST),
            min(tile.right + reach, _HIGHEST),
            min(tile.top + reach, _HIGHEST),
        )
        return not any(
            _breaks(piece, tile, squared)
            for shape in index.each_touching(kdb.Shapes.SEdges, near)
            for piece in outline[shape.edge]
        )

    # With no outline through its interior, a rectangle is inside the union
    # exactly when its centre is.
    return union.holding_centres([tile for tile in cands if clear(tile)])


def _breaks(edge: Segment, tile: Any, squared: Fraction) -> bool:
    """Whether an outline ``edge`` denies ``tile`` the margin whose square is
    ``squared``. With no margin an edge may run along the tile's sides, but not
    through its interior."""
    if not squared:
        return _meets(edge, tile, interior=True)
    return _meets(edge, tile, interior=False) or _gap_squared(edge, tile) < squared


def _corners(tile: Any) -> tuple[tuple[int, int], ...]:
    return (
        (tile.left, tile.bottom),
        (tile.right, tile.bottom),
        (tile.right, tile.top),
        (tile.left, tile.top),
    )


def _meets(edge: Segment, tile: Any, *, interior: bool) -> bool:
    """Whether ``edge`` has a point in ``tile``: in its open interior with
    ``interior``, else anywhere on the closed rectangle. They are apart when
    one of the x axis, the y axis or the edge's normal separates them."""
    before = lt if interior else le
    x1, y1, x2, y2 = edge
    sides = [(x2 - x1) * (y - y1) - (y2 - y1) * (x - x1) for x, y in _corners(tile)]
    return (
        before(tile.left, max(x1, x2))
        and before(min(x1, x2), tile.right)
        and before(tile.bottom, max(y1, y2))
        and before(min(y1, y2), tile.top)
        and before(min(sides), 0)
        and before(0, max(sides))
    )


def _gap_squared(edge: Segment, tile: Any) -> int | Fraction:
    """The squared distance between an edge and a rectangle that do not meet.
    The nearest pair of points includes an end of the edge or a corner of the
    rectangle."""
    x1, y1, x2, y2 = edge
    gaps: list[int | Fraction] = [
        max(tile.left - x, 0, x - tile.right) ** 2
        + max(tile.bottom - y, 0, y - tile.top) ** 2
        for x, y in ((x1, y1), (x2, y2))
    ]
    dx, dy = x2 - x1, y2 - y1
    length = dx * dx + dy * dy
    for x, y in _corners(tile):
        # A corner counts against the edge's interior only if it projects there.
        if 0 < (x - x1) * dx + (y - y1) * dy < length:
            gaps.append(Fraction(((x - x1) * dy - (y - y1) * dx) ** 2, length))
    return min(gaps)
