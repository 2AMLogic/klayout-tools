"""Exact-outline reading for ``klt mom`` (issue #9434).

Split out of ``mom.py`` so that module stays under the per-file size limit
(``scripts/check_file_size_baseline.py``). ``mom.py``'s stackup reader keeps
each shape's axis-aligned bounding box as the capacitance geometry; the
helpers here read the same shape's *exact* outline, which the PEEC/full-wave
path uses to read a polygon with 45-degree segments as drawn. See
``docs/cli/mom.md``'s "Windings with 45-degree segments" section.

Pure functions over ``klayout.db`` shapes: no I/O, no printing.
"""

from __future__ import annotations

from typing import Any


def _ring_um(points: Any, dbu: float) -> list[list[float]]:
    """One polygon ring (KLayout points in database units) as ``[[x, y],
    ...]`` in micrometres."""
    return [[p.x * dbu, p.y * dbu] for p in points]


def _outline_polygons_um(
    shape: Any, trans: Any, dbu: float, z0_um: float, z1_um: float
) -> list[dict[str, Any]]:
    """The exact outline of a polygon or path shape as a zero- or
    one-element list of the native request's ``polygons`` rows (issue #9434).

    A path's outline is the polygon of its centreline with its end
    extensions, in the top cell's frame (``trans`` is the iterator's
    transformation). A box needs none -- its bbox is exact -- and text and
    other shapes send none either, so those return an empty list; the
    caller extends its row list with the result and so adds no branch of
    its own.
    """
    if not (shape.is_polygon() or shape.is_path()):
        return []
    outline = shape.polygon.transformed(trans)
    return [
        {
            "points_um": _ring_um(outline.each_point_hull(), dbu),
            "holes_um": [
                _ring_um(outline.each_point_hole(i), dbu)
                for i in range(outline.holes())
            ],
            "z0_um": z0_um,
            "z1_um": z1_um,
        }
    ]
