"""Per-cell local utilization for ``klt economy``'s ``cells`` block (issue #1012).

Split out of ``economy.py`` for the file-size ratchet, like
:mod:`klayout_tools.economy_leaves`.
"""

from __future__ import annotations

from typing import Any

from ._layout import bbox_um_dict, cells_in_hierarchy
from .economy_content import merged_region


def per_cell_utilization(
    kdb: Any,
    layout: Any,
    top_cell: Any,
    dbu: float,
    annotation_pairs: set[tuple[int, int]],
) -> list[dict[str, Any]]:
    """Utilization of each cell definition's own *local* geometry (not
    flattened/recursive) over its own local drawn extent, for every cell in
    ``top_cell``'s hierarchy that draws at least one non-annotation shape.

    This is deliberately local-only (mirroring ``cells_report``'s own
    ``shapes`` field convention), not the recursive/flattened figure the
    top-level report already gives: a pure-assembly cell with no local
    shapes of its own would otherwise report a meaningless 0-over-huge-bbox
    number, and recursive per-cell computation is O(cells x layers x
    hierarchy depth) -- worth avoiding when the top-level number already
    covers "how dense is the whole design". Cells with no local drawn
    geometry at all are omitted (utilization is undefined for a pure
    wrapper cell), sorted by name for deterministic output.
    """
    entries: list[dict[str, Any]] = []
    for cell in cells_in_hierarchy(layout, top_cell):
        local_drawn = merged_region(
            kdb, layout, cell, annotation_pairs, recursive=False
        )
        if local_drawn.is_empty():
            continue
        local_bbox = local_drawn.bbox()
        local_bbox_area_um2 = local_bbox.area() * dbu * dbu
        drawn_area_um2 = local_drawn.area() * dbu * dbu
        entries.append(
            {
                "name": cell.name,
                "bbox_um": bbox_um_dict(local_bbox, dbu),
                "bbox_area_um2": local_bbox_area_um2,
                "drawn_area_um2": drawn_area_um2,
                "utilization": (
                    drawn_area_um2 / local_bbox_area_um2 if local_bbox_area_um2 else 0.0
                ),
            }
        )
    entries.sort(key=lambda e: e["name"])
    return entries
