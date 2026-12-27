"""The enclosure test behind a ``klt fill --rules`` entry's ``enclosed_by``.

A group is the union of its fill layer's shapes (those of the input and those
placed in this run) and its drawn layers, merged first, so abutting pieces
enclose together. A candidate rectangle satisfies the group when it lies
wholly inside that union, no nearer to its outline than the margin, by
Euclidean distance; exactly at the margin is enough.

Both conditions are decided in exact integer and rational arithmetic on the
merged outline's edges. ``Region.sized`` and ``Region.inside`` are not used:
beside a sloped edge they can accept a rectangle that is closer than the
margin, or that crosses the outline.
"""

from __future__ import annotations

from collections.abc import Sequence
from fractions import Fraction
from math import ceil, nextafter
from operator import le, lt
from typing import Any

from .fill import _layer_region
from .fill_rules_file import EnclosureGroup


def enclosed_candidates(
    kdb: Any,
    layout: Any,
    top_cell: Any,
    groups: Sequence[EnclosureGroup],
    cands: list[Any],
    placed: dict[tuple[int, int], Any],
    dbu: float,
) -> list[Any]:
    """``cands`` that lie inside every group by its margin, in the order given.

    ``placed`` is the fill placed earlier in this run, by fill layer. An empty
    union keeps nothing.
    """
    # GDS readback can shift a nominal decimal DBU by one float step.
    nominal_dbu = float(f"{dbu:.15g}")
    if nextafter(dbu, nominal_dbu) == nominal_dbu:
        dbu = nominal_dbu
    unit = Fraction(str(dbu))

    for group in groups:
        if not cands:
            break
        union = (
            _layer_region(kdb, layout, top_cell, group.fill_layer)
            + placed[group.fill_layer]
        )
        for lay in group.drawn_layers:
            union += _layer_region(kdb, layout, top_cell, lay)
        union.merge()
        margin = Fraction(str(group.margin_um)) / unit
        cands = _within(kdb, union, margin, cands)
    return cands


def _within(kdb: Any, union: Any, margin: Fraction, cands: list[Any]) -> list[Any]:
    """``cands`` inside the merged ``union``, ``margin`` database units or more
    from its outline."""
    box = union.bbox()
    # This also keeps an oversized margin out of the coordinates queried below.
    if 2 * margin >= min(box.right - box.left, box.top - box.bottom):
        return []
    outline = kdb.Shapes()
    outline.insert(union.edges())
    reach = ceil(margin)
    squared = margin * margin

    def clear(tile: Any) -> bool:
        near = kdb.Box(
            tile.left - reach,
            tile.bottom - reach,
            tile.right + reach,
            tile.top + reach,
        )
        return not any(
            _breaks(shape.edge, tile, squared)
            for shape in outline.each_touching(kdb.Shapes.SEdges, near)
        )

    return [tile for tile in _centred_inside(kdb, union, cands) if clear(tile)]


def _centred_inside(kdb: Any, union: Any, cands: list[Any]) -> list[Any]:
    """``cands`` whose centre lies in ``union``, tested on a doubled grid where
    every centre is a whole coordinate. With no outline through its interior,
    a rectangle is inside the union exactly when its centre is."""
    centres = kdb.Texts()
    for index, tile in enumerate(cands):
        x, y = tile.left + tile.right, tile.bottom + tile.top
        centres.insert(kdb.Text(str(index), x, y))
    found = centres.interacting(union.transformed(kdb.ICplxTrans(2.0)))
    return [cands[i] for i in sorted({int(text.string) for text in found.each()})]


def _breaks(edge: Any, tile: Any, squared: Fraction) -> bool:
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


def _meets(edge: Any, tile: Any, *, interior: bool) -> bool:
    """Whether ``edge`` has a point in ``tile``: in its open interior with
    ``interior``, else anywhere on the closed rectangle. They are apart when
    one of the x axis, the y axis or the edge's normal separates them."""
    before = lt if interior else le
    x1, y1, x2, y2 = edge.x1, edge.y1, edge.x2, edge.y2
    sides = [(x2 - x1) * (y - y1) - (y2 - y1) * (x - x1) for x, y in _corners(tile)]
    return (
        before(tile.left, max(x1, x2))
        and before(min(x1, x2), tile.right)
        and before(tile.bottom, max(y1, y2))
        and before(min(y1, y2), tile.top)
        and before(min(sides), 0)
        and before(0, max(sides))
    )


def _gap_squared(edge: Any, tile: Any) -> int | Fraction:
    """The squared distance between an edge and a rectangle that do not meet.
    The nearest pair of points includes an end of the edge or a corner of the
    rectangle."""
    x1, y1, x2, y2 = edge.x1, edge.y1, edge.x2, edge.y2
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
