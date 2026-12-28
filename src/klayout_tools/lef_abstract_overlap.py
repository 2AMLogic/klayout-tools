"""``PORT`` geometry for ``klt lef-abstract``'s obstruction pass: one layer's
ports as a region (:func:`pin_region`), and the exact positive-area overlap
test :mod:`klayout_tools.lef_abstract_obs_access` uses for
``obs_covering_layers`` over rectangular and polygon ports (issues #10902,
#10897). Split out of that module to keep it under the file-size limit.

Headless invariant: ``klayout.db`` only, imported inside the functions that
build geometry, matching the sibling modules.
"""

from __future__ import annotations

from fractions import Fraction
from typing import Any


def box_clip(box: tuple[int, int, int, int]) -> tuple[Any, list[Any]]:
    """A ``PORT`` rectangle as :func:`exact_overlap` takes it: its bounds and
    one signed convex piece, the four ``(a, b, c)`` half-planes
    ``a*x + b*y + c >= 0`` of the box itself."""
    left, bottom, right, top = box
    sides = ((1, 0, -left), (-1, 0, right), (0, 1, -bottom), (0, -1, top))
    return box, [(1, sides)]


def polygon_clip(polygon: Any) -> tuple[Any, list[Any]]:
    """A ``PORT`` polygon likewise: its bounds and the signed triangles of a
    fan over its outline, whose signed sum is the polygon whatever its shape.
    Every triangle corner is an outline point, so nothing is rounded."""
    simple = polygon.to_simple_polygon()
    origin, *rest = [(p.x, p.y) for p in simple.each_point()]
    pieces = []
    for p, q in zip(rest, rest[1:], strict=False):
        turn = (p[0] - origin[0]) * (q[1] - origin[1])
        turn -= (p[1] - origin[1]) * (q[0] - origin[0])
        if not turn:
            continue
        sign = 1 if turn > 0 else -1
        corners = (origin, p, q) if turn > 0 else (origin, q, p)
        sides = tuple(
            (y0 - y1, x1 - x0, x0 * y1 - x1 * y0)
            for (x0, y0), (x1, y1) in zip(
                corners, corners[1:] + corners[:1], strict=True
            )
        )
        pieces.append((sign, sides))
    bbox = polygon.bbox()
    return (bbox.left, bbox.bottom, bbox.right, bbox.top), pieces


def exact_overlap(polygons: list[Any], clips: list[tuple[Any, list[Any]]]) -> bool:
    """Whether any polygon shares positive area with any ``PORT`` shape
    (:func:`box_clip` / :func:`polygon_clip`), computed in exact arithmetic.
    A region boolean rounds the crossings onto the grid, where a thin overlap
    collapses to a line and reads as empty, although a reader of the LEF on a
    finer grid sees it."""
    for polygon in polygons:
        bbox = polygon.bbox()
        for (left, bottom, right, top), pieces in clips:
            if not (
                bbox.left < right
                and left < bbox.right
                and bbox.bottom < top
                and bottom < bbox.top
            ):
                continue
            # Hull and holes wind opposite ways, so the signed areas subtract.
            rings = [list(polygon.each_point_hull())]
            rings += [list(polygon.each_point_hole(i)) for i in range(polygon.holes())]
            if sum(
                sign * _clipped_area(ring, sides)
                for sign, sides in pieces
                for ring in rings
            ):
                return True
    return False


def _clipped_area(points: Any, sides: tuple[tuple[int, int, int], ...]) -> Fraction:
    """Twice the signed area of the ring ``points`` cut to a convex shape,
    given as ``(a, b, c)`` half-planes (Sutherland-Hodgman)."""
    ring: list[tuple[Fraction, ...]] = [(Fraction(p.x), Fraction(p.y)) for p in points]
    for a, b, c in sides:
        kept: list[tuple[Fraction, ...]] = []
        for start, end in zip(ring[-1:] + ring[:-1], ring, strict=True):
            d0 = a * start[0] + b * start[1] + c
            d1 = a * end[0] + b * end[1] + c
            if (d0 < 0) != (d1 < 0):
                t = d0 / (d0 - d1)
                kept.append(
                    tuple(u + t * (v - u) for u, v in zip(start, end, strict=True))
                )
            if d1 >= 0:
                kept.append(end)
        ring = kept
    return sum(
        (
            p[0] * q[1] - q[0] * p[1]
            for p, q in zip(ring, ring[1:] + ring[:1], strict=True)
        ),
        Fraction(0),
    )


def pin_region(
    boxes: list[tuple[int, int, int, int]] | None, polygons: list[Any] | None = None
) -> Any:
    """One layer's ``PORT`` geometry as a region: its rectangles, plus the
    polygons of pins with no exact rectangular form (issue #10897)."""
    import klayout.db as kdb

    region = kdb.Region()
    for box in boxes or ():
        region.insert(kdb.Box(*box))
    for polygon in polygons or ():
        region.insert(polygon)
    return region


__all__ = ["box_clip", "exact_overlap", "pin_region", "polygon_clip"]
