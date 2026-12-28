"""Infer standard-cell row utilization from placed instance geometry."""

from __future__ import annotations

from typing import Any

from ._layout import bbox_um_dict

#: :func:`row_utilization` groups direct top-cell instances into a row when
#: their placed bottom-y coordinates fall within this fraction of the
#: detected row height of one another -- loose enough to tolerate sub-grid
#: rounding in a real router's placement, tight enough that two genuinely
#: different rows never merge (real std-cell row pitches are never within
#: half a row height of each other).
_ROW_CLUSTER_TOLERANCE_FRACTION = 0.5

#: A detected "row height" must be shared by at least this fraction of a
#: candidate row-cluster's members for the cluster to be reported as a row.
#: This guards against coincidentally aligned large instances (e.g. analog
#: sub-cells) being mistaken for a std-cell row.
_ROW_HEIGHT_CONSISTENCY_THRESHOLD = 0.6

#: :func:`row_utilization` requires at least this many direct instances
#: sharing a row before reporting anything -- a "row" of one instance is not
#: informative, and requiring 2 avoids reporting a spurious single-member
#: row for a design with only a couple of unrelated large sub-blocks.
_MIN_ROW_MEMBERS = 2


def _collect_direct_placements(top_cell: Any) -> list[dict[str, float]]:
    placements: list[dict[str, float]] = []
    for inst in top_cell.each_inst():
        child_bbox = inst.cell.bbox()
        if child_bbox.empty():
            continue
        # `Instance.each_cplx_trans()` doesn't exist -- array-member
        # transforms live on the underlying `CellInstArray`
        # (`Instance.cell_inst`); this yields exactly one transform for a
        # plain (non-array) instance and one per member for an arrayed one.
        for trans in inst.cell_inst.each_cplx_trans():
            placed = child_bbox.transformed(trans)
            placements.append(
                {
                    "left": placed.left,
                    "right": placed.right,
                    "bottom": placed.bottom,
                    "height": placed.top - placed.bottom,
                    "width": placed.right - placed.left,
                }
            )
    return placements


def _modal_height(placements: list[dict[str, float]]) -> int:
    """Return the most common height in dbu, breaking ties by placement order."""
    height_counts: dict[int, int] = {}
    for p in placements:
        h = round(p["height"])
        height_counts[h] = height_counts.get(h, 0) + 1
    return max(height_counts.items(), key=lambda kv: kv[1])[0]


def _cluster_by_bottom(
    placements: list[dict[str, float]], tolerance: float
) -> list[list[dict[str, float]]]:
    ordered = sorted(placements, key=lambda p: p["bottom"])
    clusters: list[list[dict[str, float]]] = []
    for p in ordered:
        if clusters and abs(p["bottom"] - clusters[-1][0]["bottom"]) <= tolerance:
            clusters[-1].append(p)
        else:
            clusters.append([p])
    return clusters


def _summarize_row_cluster(
    kdb: Any,
    cluster: list[dict[str, float]],
    modal_height: int,
    tolerance: float,
    dbu: float,
) -> dict[str, Any] | None:
    if len(cluster) < _MIN_ROW_MEMBERS:
        return None
    consistent = [p for p in cluster if abs(p["height"] - modal_height) <= tolerance]
    if len(consistent) / len(cluster) < _ROW_HEIGHT_CONSISTENCY_THRESHOLD:
        return None

    row_bottom = min(p["bottom"] for p in cluster)
    row_top = row_bottom + modal_height
    row_left = min(p["left"] for p in cluster)
    row_right = max(p["right"] for p in cluster)
    row_area_dbu2 = (row_right - row_left) * modal_height
    placed_area_dbu2 = sum(p["width"] * p["height"] for p in cluster)

    # A legal std-cell row never overlaps its own members (placement
    # tiles them edge-to-edge), so placed area can never legitimately
    # exceed row area -- utilization > 1 (beyond float-rounding slack)
    # means this cluster is not a real row (e.g. two unrelated,
    # partially-overlapping analog sub-block instances that happened to
    # land within the bottom-y tolerance of each other), not a design
    # with negative whitespace. Discard rather than report a nonsensical
    # >100% utilization.
    if row_area_dbu2 and placed_area_dbu2 / row_area_dbu2 > 1.001:
        return None

    return {
        "bbox_um": bbox_um_dict(
            kdb.Box(int(row_left), int(row_bottom), int(row_right), int(row_top)),
            dbu,
        ),
        "instance_count": len(cluster),
        "row_area_um2": row_area_dbu2 * dbu * dbu,
        "placed_area_um2": placed_area_dbu2 * dbu * dbu,
        "utilization": (placed_area_dbu2 / row_area_dbu2 if row_area_dbu2 else 0.0),
    }


def row_utilization(kdb: Any, top_cell: Any, dbu: float) -> dict[str, Any] | None:
    """Best-effort std-cell-row utilization from the top cell's own direct
    placed instances -- no DEF ``ROW`` records are available at the bare-GDS
    stage this command operates at, so rows are inferred purely from
    instance placement geometry:

    1. Every direct instance (array members expanded via
       ``each_cplx_trans``) contributes its placed child-cell bounding box.
    2. Instances are clustered into rows by their placed bottom-y
       coordinate, within :data:`_ROW_CLUSTER_TOLERANCE_FRACTION` of the
       layout-wide modal instance height of one another.
    3. A cluster is reported as a row only if at least
       :data:`_MIN_ROW_MEMBERS` instances share it and their placed heights
       are consistent (:data:`_ROW_HEIGHT_CONSISTENCY_THRESHOLD`) -- guards
       against a handful of coincidentally height-aligned analog sub-blocks
       being mistaken for a digital row.

    Returns ``None`` when the top cell's placement doesn't look row-based
    (too few direct instances, or no cluster passes the above gates) --
    absence, not a fabricated zero, matching the envelope's "unresolvable
    fields are omitted/null" convention. Row area is each row's own placed
    (left, right) extent times its modal height; placed area is the summed
    footprint of its member instances (std-cell rows do not overlap, so a
    plain sum is exact, unlike a general merged-region computation).
    """
    placements = _collect_direct_placements(top_cell)
    if len(placements) < _MIN_ROW_MEMBERS:
        return None

    modal_height = _modal_height(placements)
    if modal_height <= 0:
        return None

    tolerance = modal_height * _ROW_CLUSTER_TOLERANCE_FRACTION
    rows = []
    for cluster in _cluster_by_bottom(placements, tolerance):
        row = _summarize_row_cluster(kdb, cluster, modal_height, tolerance, dbu)
        if row is not None:
            rows.append(row)

    if not rows:
        return None

    rows.sort(key=lambda r: r["bbox_um"]["bottom"])
    total_row_area = sum(r["row_area_um2"] for r in rows)
    total_placed_area = sum(r["placed_area_um2"] for r in rows)

    return {
        "row_count": len(rows),
        "mean_utilization": (
            total_placed_area / total_row_area if total_row_area else 0.0
        ),
        "rows": rows,
    }
