"""Exact clearances and areas for ``klt fill --rules`` beside sloped edges.

KLayout's booleans snap the point where a sloped edge is cut to a whole
database unit, and ``Polygon.area`` drops half a square unit. A rectangle can
so be taken as clear although it crosses the drawing (which rectangle depends
on the others tested with it), and a window as emptier than it is. Both are
decided here in integer and rational arithmetic, from the shapes as drawn:
merging them first would round the points where they cross. Rectilinear geometry is
exact in KLayout and is left to it. Headless invariant: only ``klayout.db`` is
used.
"""

from __future__ import annotations

from collections.abc import Sequence
from fractions import Fraction
from math import ceil
from typing import Any

from .fill_rules_enclosure import _HIGHEST, _LOWEST, _breaks
from .fill_rules_union import ExactUnion, areas_in


def clear_of(
    kdb: Any,
    polygons: Sequence[Any],
    margin: Fraction,
    tiles: list[Any],
) -> list[Any]:
    """``tiles`` that no edge of ``polygons`` comes closer to than ``margin``
    database units (with no margin: none runs through), in the order given.
    A tile inside one of the polygons is dropped too."""
    if not polygons or not tiles:
        return tiles
    edges = kdb.Shapes()
    for polygon in polygons:
        for edge in polygon.each_edge():
            edges.insert(edge)
    squared = margin * margin
    reach = ceil(margin)

    def apart(tile: Any) -> bool:
        near = kdb.Box(
            max(tile.left - reach, _LOWEST),
            max(tile.bottom - reach, _LOWEST),
            min(tile.right + reach, _HIGHEST),
            min(tile.top + reach, _HIGHEST),
        )
        return not any(
            _breaks(
                (shape.edge.x1, shape.edge.y1, shape.edge.x2, shape.edge.y2),
                tile,
                squared,
            )
            for shape in edges.each_touching(kdb.Shapes.SEdges, near)
        )

    kept = [tile for tile in tiles if apart(tile)]
    # With no edge through it, a tile is inside exactly when its centre is.
    held = set(ExactUnion(kdb, polygons).holding_centres(kept))
    return [tile for tile in kept if tile not in held]


def covered_areas(
    kdb: Any,
    polygons: Sequence[Any],
    outline: Sequence[Any],
    windows: Sequence[Any],
) -> list[float]:
    """The area of ``polygons``' union inside the boundary ``outline`` and each
    of the ``windows`` boxes, in dbu^2. Both are taken as drawn; what they
    share is what the two cover apart, less what they cover together. The
    windows tile the boundary's bounding box."""
    alone = areas_in(kdb, polygons, windows)
    if len(outline) == 1 and outline[0].is_box():
        return [float(area) for area in alone]
    bounds = areas_in(kdb, outline, windows)
    both = areas_in(kdb, [*polygons, *outline], windows)
    return [float(a + b - c) for a, b, c in zip(alone, bounds, both, strict=True)]
