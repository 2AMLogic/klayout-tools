"""Whether a layout's stored values sit on a coarser database-unit grid, for
DBU pairs that need not be related by a whole number (issue #12174)."""

from __future__ import annotations

from fractions import Fraction
from typing import Any

from .gen_compose_dbu import (
    MAX_DBU_FACTOR,
    _instance_vector_offender,
    _path_off_grid,
    _shape_vertex_offender,
    dbu_matches,
)


def common_dbu_ratio(source_dbu: float, target_dbu: float) -> Fraction | None:
    """The ratio of two DBUs as multiples of a common, representable grid.

    Prefer small factors to absorb noise from the stream's encoded units.
    Every candidate must reproduce the input ratio at stream precision.
    """
    ratio = target_dbu / source_dbu
    limit = int(MAX_DBU_FACTOR / max(1.0, ratio))
    if not limit or not 0 < ratio:
        return None
    measured = Fraction(ratio)
    candidates = (
        measured.limit_denominator(min(10**6, limit)),
        Fraction(str(target_dbu)) / Fraction(str(source_dbu)),
        measured.limit_denominator(limit),
    )
    return next(
        (
            candidate
            for candidate in candidates
            if max(candidate.numerator, candidate.denominator) <= MAX_DBU_FACTOR
            and dbu_matches(float(candidate), ratio)
        ),
        None,
    )


def off_grid_cells(layout: Any, spacing: int) -> list[Any]:
    """Cells with stored geometry or label anchors off the integer grid."""
    if spacing == 1:
        return []
    return [
        cell for cell in layout.each_cell() if _draws_off_grid(layout, cell, spacing)
    ]


def _draws_off_grid(layout: Any, cell: Any, spacing: int) -> bool:
    import klayout.db as kdb

    if _shape_vertex_offender(layout, [cell], spacing) is not None:
        return True
    if _instance_vector_offender(layout, [cell], spacing) is not None:
        return True
    flags = kdb.Shapes.SPaths | kdb.Shapes.STexts
    for layer_index in layout.layer_indexes():
        for shape in cell.shapes(layer_index).each(flags):
            if shape.is_path():
                if _path_off_grid(shape.path, spacing) is not None:
                    return True
            elif shape.text.x % spacing or shape.text.y % spacing:
                return True
    return False
