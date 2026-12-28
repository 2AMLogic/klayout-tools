"""Whitespace grids, dead margins, empty regions, and AREA-EFF checks."""

from __future__ import annotations

from typing import Any

from ._layout import bbox_um_dict

#: Dedicated (non-configurable) grid resolution for :func:`dead_margins_um`
#: -- deliberately decoupled from the caller-configurable ``whitespace_grid``
#: resolution (``--grid``, default 4x4 for an at-a-glance quadrant view):
#: margins need finer granularity to resolve a genuinely dead band near an
#: edge from one washed out by averaging across a coarse cell. 8x6 was
#: verified against a real canary layout (`blocks/sky130-bandgap`) by the
#: `economy-review` skill's placeholder script (issue #1013, PR #1024) to
#: resolve edge-hugging dead margins that a coarser 6x4 grid washed out into
#: every column/row reading above the covered threshold.
_MARGIN_GRID_COLS = 8
_MARGIN_GRID_ROWS = 6

#: A dead-margin band (walked from a bbox edge inward, one grid column/row
#: at a time) stops growing once that column/row's *mean* covered fraction
#: reaches this. Deliberately looser than a "this cell counts as whitespace"
#: threshold would be: a margin band is "wasted" even if it carries a sparse
#: guard-ring tap or a single thin routing track, so long as it stays mostly
#: empty on average.
_MARGIN_BAND_COVERED_THRESHOLD = 0.2


def whitespace_grid(
    kdb: Any,
    drawn: Any,
    bbox: Any,
    dbu: float,
    grid_cols: int,
    grid_rows: int,
) -> list[dict[str, Any]]:
    """Partition ``bbox`` into ``grid_cols`` x ``grid_rows`` cells, each
    reporting its own covered/whitespace fraction -- a coarse "which
    quadrant/region is sparse" view. Row 0 is the bottom row.
    """
    width = bbox.right - bbox.left
    height = bbox.top - bbox.bottom
    col_w = width / grid_cols
    row_h = height / grid_rows

    cells: list[dict[str, Any]] = []
    for row in range(grid_rows):
        for col in range(grid_cols):
            left = bbox.left + round(col * col_w)
            right = bbox.left + round((col + 1) * col_w)
            bottom = bbox.bottom + round(row * row_h)
            top = bbox.bottom + round((row + 1) * row_h)
            cell_box = kdb.Box(left, bottom, right, top)
            cell_area = cell_box.area()
            covered_area = (drawn & kdb.Region(cell_box)).area()
            covered_fraction = covered_area / cell_area if cell_area else 0.0
            cells.append(
                {
                    "row": row,
                    "col": col,
                    "bbox_um": bbox_um_dict(cell_box, dbu),
                    "covered_fraction": covered_fraction,
                    "whitespace_fraction": 1.0 - covered_fraction,
                }
            )
    return cells


def dead_margins_um(kdb: Any, drawn: Any, bbox: Any, dbu: float) -> dict[str, float]:
    """Dead-margin band width (um) from each bbox edge inward, walked over a
    dedicated fine grid (:data:`_MARGIN_GRID_COLS` x :data:`_MARGIN_GRID_ROWS`).

    Deliberately **not** derived from ``bbox`` vs. the merged drawn region's
    own bounding box (``tight_bbox``, reported separately as
    ``bbox_tightness``): a real layout almost always carries *some*
    edge-touching feature (a seal ring, a power rail stripe, a single
    alignment mark) that makes the exact tight bbox equal to ``bbox`` on
    every side, which would report a dead margin of exactly 0 regardless of
    how empty the interior near each edge actually is -- the "wrong basis"
    problem the `economy-review` skill's placeholder script (issue #1013)
    already worked out for this same measurement. Instead, walk grid
    columns/rows in from each edge while their *mean* covered fraction stays
    below :data:`_MARGIN_BAND_COVERED_THRESHOLD`, and report the resulting
    band width -- directly comparable to the ``whitespace_grid``'s own
    per-cell numbers.
    """
    cells = whitespace_grid(kdb, drawn, bbox, dbu, _MARGIN_GRID_COLS, _MARGIN_GRID_ROWS)

    def col_mean(col: int) -> float:
        vals = [c["covered_fraction"] for c in cells if c["col"] == col]
        return sum(vals) / len(vals) if vals else 0.0

    def row_mean(row: int) -> float:
        vals = [c["covered_fraction"] for c in cells if c["row"] == row]
        return sum(vals) / len(vals) if vals else 0.0

    def col_width_um(col: int) -> float:
        entry = next(c for c in cells if c["col"] == col and c["row"] == 0)
        return entry["bbox_um"]["right"] - entry["bbox_um"]["left"]

    def row_height_um(row: int) -> float:
        entry = next(c for c in cells if c["row"] == row and c["col"] == 0)
        return entry["bbox_um"]["top"] - entry["bbox_um"]["bottom"]

    def band(mean_fn: Any, width_fn: Any, order: range) -> float:
        total = 0.0
        for idx in order:
            if mean_fn(idx) >= _MARGIN_BAND_COVERED_THRESHOLD:
                break
            total += width_fn(idx)
        return total

    return {
        "left": band(col_mean, col_width_um, range(_MARGIN_GRID_COLS)),
        "right": band(col_mean, col_width_um, range(_MARGIN_GRID_COLS - 1, -1, -1)),
        "bottom": band(row_mean, row_height_um, range(_MARGIN_GRID_ROWS)),
        "top": band(row_mean, row_height_um, range(_MARGIN_GRID_ROWS - 1, -1, -1)),
    }


def largest_empty_regions(
    kdb: Any,
    drawn: Any,
    bbox: Any,
    dbu: float,
    max_regions: int,
) -> tuple[list[dict[str, Any]], int]:
    """Exact disjoint empty regions (``bbox`` minus merged ``drawn``
    geometry), largest-area first.

    Returns ``(regions, total_count)`` -- ``regions`` is capped at
    ``max_regions`` entries; ``total_count`` is the full count before
    capping, so a caller can tell "these are the 10 largest of 40" from
    "these are all 3".
    """
    empty = (kdb.Region(bbox) - drawn).merged()
    entries: list[dict[str, Any]] = []
    for polygon in empty.each():
        poly_bbox = polygon.bbox()
        poly_bbox_area = poly_bbox.area()
        area_um2 = polygon.area() * dbu * dbu
        entries.append(
            {
                "bbox_um": bbox_um_dict(poly_bbox, dbu),
                "area_um2": area_um2,
                # How much of this region's own bounding rectangle it
                # actually fills -- 1.0 for a perfect rectangle, lower for
                # an L-shaped/irregular gap, so a reviewer can tell how
                # literally to read `bbox_um` as "the empty rectangle".
                "fill_fraction": (
                    (polygon.area() / poly_bbox_area) if poly_bbox_area else 0.0
                ),
            }
        )
    entries.sort(key=lambda e: e["area_um2"], reverse=True)
    return entries[:max_regions], len(entries)


def area_eff_block(
    *,
    dead_margins_um: dict[str, float],
    utilization: float,
    bbox_tightness: float,
    largest_empty_regions: list[dict[str, Any]],
    bbox_area_um2: float,
    max_dead_margin_um: float | None,
    min_utilization: float | None,
    max_empty_region_fraction: float | None,
    require_bbox_tightness: bool,
) -> dict[str, Any] | None:
    """Build the optional ``area_eff`` PASS/FAIL block -- the AREA-EFF spec
    row's bounds check (issue #1086), mirroring ``budget``/``reference``'s
    conditional-block-with-``status``-field shape but as a small composite
    of independent checks rather than one scalar, since AREA-EFF itself is
    a composite metric (see ``docs/design-evidence-tiers.md``'s "AREA-EFF"
    section for the full convention this implements).

    Each check is requested independently and only appears when its own
    request parameter is given (``None``/``False`` skips it, exactly like
    ``budget_um2``/``reference_area_um2`` today) -- returns ``None`` (no
    ``area_eff`` block at all) when none of the four are requested, so a
    block with no ratified AREA-EFF row sees no change to the report shape.

    Two checks are **hard bounds on unambiguous waste** -- no
    analog-legitimacy defense exists for a dead margin past a declared cap,
    or a single empty region past a declared fraction of the bbox:

    - ``dead_margins`` -- ``max_dead_margin_um`` caps every edge of
      ``dead_margins_um`` uniformly; fails on the first (and reports the)
      worst offending edge.
    - ``largest_empty_region_fraction`` -- caps the single largest disjoint
      empty region's own area as a fraction of ``bbox_area_um2``.

    ``bbox_tightness`` is also a hard bound (``require_bbox_tightness``):
    when requested, the value must be exactly ``1.0`` -- the bbox must not
    extend past the drawn content at all.

    ``utilization`` is the **calibrated** bound (``min_utilization``): a
    per-block-kind floor sourced from evidence, not a hard rule -- see the
    `economy-review` skill's rubric table (`.claude/skills/economy-review/
    SKILL.md`) for the per-block-kind ranges this floor is meant to be set
    from, and the design cautions in the doc section above for why this is
    the only calibrated (rather than hard) check here.
    """
    checks: dict[str, Any] = {}

    if max_dead_margin_um is not None:
        actual_max_um = max(dead_margins_um.values())
        checks["dead_margins"] = {
            "max_allowed_um": max_dead_margin_um,
            "actual_max_um": actual_max_um,
            "status": "pass" if actual_max_um <= max_dead_margin_um else "fail",
        }

    if min_utilization is not None:
        checks["utilization"] = {
            "floor": min_utilization,
            "actual": utilization,
            "status": "pass" if utilization >= min_utilization else "fail",
        }

    if max_empty_region_fraction is not None:
        largest_area_um2 = (
            largest_empty_regions[0]["area_um2"] if largest_empty_regions else 0.0
        )
        actual_fraction = largest_area_um2 / bbox_area_um2 if bbox_area_um2 else 0.0
        checks["largest_empty_region_fraction"] = {
            "max_allowed_fraction": max_empty_region_fraction,
            "actual_fraction": actual_fraction,
            "status": (
                "pass" if actual_fraction <= max_empty_region_fraction else "fail"
            ),
        }

    if require_bbox_tightness:
        checks["bbox_tightness"] = {
            "required": 1.0,
            "actual": bbox_tightness,
            "status": "pass" if bbox_tightness == 1.0 else "fail",
        }

    if not checks:
        return None

    overall = "pass" if all(c["status"] == "pass" for c in checks.values()) else "fail"
    return {"checks": checks, "status": overall}
