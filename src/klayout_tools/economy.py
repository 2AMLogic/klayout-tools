"""Quantitative layout-density report: utilization, whitespace, bbox
tightness, and area-budget check (issue #1012).

Operator direction (2026-08-16): as blocks approach T1, evidence cleanliness
is no longer the binding question -- **silicon economy** is. Agent-produced
layouts are expected to be correct-but-sprawling by default, and area is
unit cost. This module is the numbers backend for that judgment: given a
GDS/OASIS stream (plus an optional area budget/reference), it reports how
tightly the design's drawn geometry fills its own bounding box, where the
wasted area sits, and whether the design fits a declared area budget.

Pure library: :func:`economy_report` returns plain Python data (a ``dict``
of JSON-serialisable primitives) and never prints. Serialisation and
human-readable formatting live in the CLI command module (``klt economy``,
see ``src/klayout_tools/cli/economy_cmd.py``) so this function stays
reusable (e.g. by a future MCP server), matching every other ``klt`` library
module's split (see ``layers.py``'s docstring on the same convention).

Headless invariant: uses the pip ``klayout`` package's batch database API
(``klayout.db``) only -- no GUI, no Qt. Runnable in CI.

## Relationship to the `economy-review` skill's placeholder script

Issue #1013 (the ``economy-review`` skill, PR #1024) needed *some* numeric
backing before this command existed, so it shipped a minimal, explicitly
non-contractual placeholder,
``.claude/skills/economy-review/scripts/economy_metrics.py`` (bbox
tightness, utilization, an 8x6 whitespace grid, dead margins, all via plain
``klayout.db`` region math). This module is the real, JSON-contracted `klt
economy` command that placeholder's own docstring says to swap in once it
ships. It keeps that script's core utilization/margin math (verified there
against two real canary GDS files) but goes further per the issue's own
acceptance criteria:

- **Exact whitespace regions**, not just a raster grid: the placeholder's
  8x6 grid + 4-connected cell clustering is a *coarse* approximation of
  "where is the empty space" (a resolution that had to be hand-tuned per
  its own docstring). This module instead computes the *exact* empty region
  (bounding box minus merged drawn geometry) via ``kdb.Region`` boolean
  subtraction, then reports each disjoint empty area's own bounding
  rectangle and true (non-rasterized) area -- see
  :func:`largest_empty_regions`. The coarser grid is *also* reported
  (:func:`whitespace_grid`, default 4x4) purely because the issue asks for
  "whitespace fraction by quadrant/grid" as a separate, coarser-granularity
  view a reviewer can scan at a glance.
- **Per-cell utilization** (own local geometry only, not flattened -- see
  :func:`_per_cell_utilization`), so a revision can tell *which library
  cell* is the sparse one, not just that the assembled top is sparse.
- **Row utilization** for digital-looking blocks (:func:`row_utilization`):
  a best-effort clustering of the top cell's direct placed instances into
  std-cell-style rows, purely from GDS instance geometry (no DEF ``ROW``
  records available at this stage -- see that function's docstring for the
  heuristic and its limits).
- **Budget check and reference deltas** (``budget_um2``/``reference_area_um2``
  request parameters) -- absent from the placeholder entirely.

The whitespace grid uses ``klayout.db`` region math directly on GDS/OASIS geometry.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from ._layout import bbox_um_dict, cells_in_hierarchy, load_layout, resolve_top_cell
from ._provenance import build_provenance
from .economy_bands import leaf_bands
from .economy_content import (
    content_selection,
    merged_region,
    reserved_annotation_pairs,
)
from .economy_device_classes import (
    attach_device_classes,
    check_device_class_args,
)
from .economy_footprint_utilization import FootprintRequest, attach_footprint_union
from .economy_gaps import gap_rows, top_level_pieces
from .economy_leases import attach_leases, load_leases
from .economy_leaves import collect_leaf_placements
from .economy_pnr import attach_pnr, check_pnr_args
from .economy_rows import row_utilization
from .economy_whatif import what_if_block_or_none
from .economy_whitespace import (
    area_eff_block,
    dead_margins_um,
    largest_empty_regions,
    whitespace_grid,
)

SCHEMA_VERSION = 1

#: Default whitespace-grid resolution -- coarse enough to read "which
#: quadrant/region is sparse" at a glance (the issue's own "quadrant/grid"
#: language), fine enough to not wash every cell above the empty threshold
#: on a design with real internal structure. Override via ``--grid``.
DEFAULT_GRID_COLS = 4
DEFAULT_GRID_ROWS = 4

#: Default cap on how many entries :func:`largest_empty_regions` reports --
#: a design can have many small disjoint gaps (e.g. inter-row routing
#: channels); reporting all of them buries the handful that are actually
#: worth a revision's attention. Override via ``max_empty_regions``.
DEFAULT_MAX_EMPTY_REGIONS = 10


class EconomyError(Exception):
    """Raised when the input layout cannot be read/scoped to one top cell.

    The CLI turns this into a clean stderr message + exit code 1, never a
    traceback.
    """


def _per_cell_utilization(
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


def _attribution_block(
    kdb: Any,
    layout: Any,
    top_cell: Any,
    bbox: Any,
    dbu: float,
    annotation_pairs: set[tuple[int, int]],
    flatten_wrappers: bool = False,
) -> dict[str, Any]:
    """Partition the top bbox into direct-child instance bboxes and the gap
    components between them (issue #4660).

    All sums are taken in integer dbu^2 so ``sums_to_total`` is exact:
    ``sum(child bbox) - instance_overlap + sum(gap components) +
    unattributed == bbox area``. Overlapping instance bboxes are counted
    once (the double-counted area is reported as ``instance_overlap_um2``).
    Array instances contribute one child per element. With
    ``flatten_wrappers`` a child holding two or more direct instances is
    recursively expanded into leaf placements named by hierarchical path
    (``COMP[0]/OTA[0]``).

    Each gap row also carries its drawn coverage (issue #6941, geometry in
    :mod:`klayout_tools.economy_gaps`): ``drawn_area_um2`` plus the
    ``drawn_components`` the top cell draws inside the gap polygon.
    Component areas describe a gap's *contents* and never enter the bbox
    partition above.
    """
    drawn_cache: dict[int, float] = {}

    def drawn_area(child: Any) -> float:
        if child.cell_index() not in drawn_cache:
            drawn_cache[child.cell_index()] = merged_region(
                kdb, layout, child, annotation_pairs, recursive=True
            ).area()
        return drawn_cache[child.cell_index()]

    leaves = collect_leaf_placements(kdb, top_cell, drawn_area, flatten_wrappers)

    placed: list[tuple[str, Any]] = []
    children: list[dict[str, Any]] = []
    for name, cell_name, ibox, drawn_dbu2 in leaves:
        placed.append((name, ibox))
        ibox_area = ibox.area()
        children.append(
            {
                "name": name,
                "cell": cell_name,
                "bbox_um": bbox_um_dict(ibox, dbu),
                "bbox_area_um2": ibox_area * dbu * dbu,
                "own_whitespace_um2": (ibox_area - drawn_dbu2) * dbu * dbu,
            }
        )
    children.sort(key=lambda c: (-c["bbox_area_um2"], c["name"]))

    union = kdb.Region()
    for _, ibox in placed:
        union.insert(ibox)
    union = union.merged()
    sum_children = sum(ibox.area() for _, ibox in placed)
    overlap = sum_children - union.area()

    top_local = merged_region(kdb, layout, top_cell, annotation_pairs, recursive=False)
    remainder = (kdb.Region(bbox) - union).merged()
    gap_total, gaps = gap_rows(
        kdb,
        remainder,
        bbox,
        placed,
        top_local,
        top_level_pieces(layout, top_cell, annotation_pairs),
        dbu,
    )

    unattributed = bbox.area() - (sum_children - overlap) - gap_total
    block: dict[str, Any] = {
        "children": children,
        "gap_components": gaps,
        "unattributed_um2": unattributed * dbu * dbu,
        "instance_overlap_um2": overlap * dbu * dbu,
        "top_level_drawn_area_um2": top_local.area() * dbu * dbu,
        "sums_to_total": unattributed == 0,
    }
    if top_cell.child_instances() == 0:
        block["bands"] = leaf_bands(kdb, layout, top_cell, bbox, dbu, annotation_pairs)
    return block


def economy_report(
    path: str,
    top: str | None = None,
    grid_cols: int = DEFAULT_GRID_COLS,
    grid_rows: int = DEFAULT_GRID_ROWS,
    max_empty_regions: int = DEFAULT_MAX_EMPTY_REGIONS,
    budget_um2: float | None = None,
    reference_area_um2: float | None = None,
    area_eff_max_dead_margin_um: float | None = None,
    area_eff_min_utilization: float | None = None,
    area_eff_max_empty_region_fraction: float | None = None,
    area_eff_require_bbox_tightness: bool = False,
    what_if: str | None = None,
    leases: str | None = None,
    attribute: bool = False,
    flatten_wrappers: bool = False,
    pnr_report: str | None = None,
    device_classes: bool = False,
    deck: str | None = None,
    device_class_map: str | None = None,
    *,
    content_layers: Sequence[Sequence[int]] | None = None,
    footprint: FootprintRequest | None = None,
) -> dict[str, Any]:
    """Compute the layout-economy report for one top cell of a GDSII/OASIS
    stream.

    Returns a dict matching the documented JSON schema (see
    ``docs/cli/economy.md``); see that doc for the full field reference.
    Every area is in square micrometres unless suffixed ``_mm2``; every
    length in micrometres.

    Raises :class:`EconomyError` if the file is missing/unreadable, ``top``
    names a cell absent from the stream, the stream has more than one top
    cell and ``top`` is not given, the layout has no cells, or the resolved
    top cell has no geometry at all (an empty bounding box -- there is no
    meaningful density/whitespace report for a cell with nothing drawn).
    ``grid_cols``/``grid_rows``/``max_empty_regions`` must be positive.

    ``content_layers`` (issue #9940) restricts the top-level drawn-area,
    utilization, tightness, dead-margin, whitespace-grid and empty-region
    figures -- and the ``area_eff`` checks built on them -- to the union of
    the named ``(layer, datatype)`` pairs, so a full-bbox boundary or a
    blanket well layer no longer saturates them. The measurement frame stays
    the full top-cell bbox. ``None`` selects every non-annotation layer of
    the stream; the ``cells`` block keeps that default either way. The
    normalized selection and its digest are echoed in ``content_layers``
    (see :mod:`klayout_tools.economy_content`).

    ``area_eff_*`` parameters check a block's **AREA-EFF** spec row (issue
    #1086) -- the layout-efficiency counterpart to an absolute area
    (``budget_um2``) bound. Unlike ``budget_um2``/``reference_area_um2``
    (a single scalar each), AREA-EFF is a small composite of independent
    checks -- see :func:`area_eff_block`'s docstring for the hard-vs-
    calibrated rationale behind each one. Each parameter left ``None``/
    ``False`` is simply not checked; the ``area_eff`` block is omitted
    entirely when none of them are given (same optional-block convention as
    ``budget``/``reference``).

    ``what_if`` is the path to a ``moves.json`` (issue #4661; schema in
    :mod:`klayout_tools.economy_whatif`): its instance translations and cell
    reshapes are applied to the in-memory copy of the layout before
    measuring, and the report gains an additive ``what_if`` block. It is an
    area/overlap estimate only -- no file is written, no DRC runs, and the
    block's ``legality`` is always ``"not_checked"``.

    ``leases`` is the path to a ``leases.json`` (issue #8991; schema in
    :mod:`klayout_tools.economy_leases`): each named pair of instance,
    top-bbox or ring inner edges (issue #8992) is measured and judged against
    its ``min_um``/``max_um`` band, and the report gains an additive
    ``leases`` block. A failing lease is a recorded verdict, not an error; a
    lease whose selector resolves to anything but exactly one instance, or to
    top-level geometry that is not one polygon with one hole, is an error.

    ``attribute`` (issue #4660) adds an ``attribution`` block partitioning
    the top bbox into direct-child instance bboxes and gap components; see
    :func:`_attribution_block`. Omitted when false. ``flatten_wrappers``
    (issue #5179, requires ``attribute``) expands wrapper children into
    leaf placements. ``pnr_report`` (issue #5181; needs ``attribute``) adds
    ``attribution.pnr_decomposition``, see :mod:`klayout_tools.economy_pnr`.

    ``device_classes`` (issue #8990) adds a ``device_classes`` block
    partitioning the top bbox into MOS, resistor, capacitor, tap, routing
    and spacing area; it needs exactly one layer source -- ``deck``, a
    registered extraction deck name, or ``device_class_map``, a JSON map --
    and a source named without ``device_classes`` is an error. See
    :mod:`klayout_tools.economy_device_classes`.

    ``footprint`` (issue #10496) adds a ``footprint_utilization`` block: the
    merged bounding boxes of the selected placements, clipped to a declared
    boundary. See :mod:`klayout_tools.economy_footprint_utilization`.
    """
    check_pnr_args(pnr_report, attribute)
    check_device_class_args(deck, device_class_map, device_classes)
    if grid_cols <= 0 or grid_rows <= 0:
        raise EconomyError(f"grid must be positive, got {grid_cols}x{grid_rows}")
    if max_empty_regions <= 0:
        raise EconomyError(
            f"max_empty_regions must be positive, got {max_empty_regions}"
        )

    layout = load_layout(path, EconomyError)

    # Imported lazily, matching load_layout()'s own lazy `klayout.db` import
    # convention (`_layout.py`'s module docstring).
    import klayout.db as kdb

    top_cell = resolve_top_cell(layout, top, EconomyError)
    dbu = layout.dbu

    lease_spec = None if leases is None else load_leases(leases, EconomyError)
    what_if_block = what_if_block_or_none(kdb, layout, top_cell, what_if, EconomyError)

    bbox = top_cell.bbox()
    if bbox.empty():
        raise EconomyError(f"top cell '{top_cell.name}' has no geometry")

    annotation_pairs = reserved_annotation_pairs(layout)
    selection = content_selection(layout, content_layers, EconomyError)
    drawn = merged_region(
        kdb,
        layout,
        top_cell,
        annotation_pairs,
        recursive=True,
        layer_indexes=selection.layer_indexes,
    )

    bbox_area_um2 = bbox.area() * dbu * dbu
    drawn_area_um2 = drawn.area() * dbu * dbu
    utilization = drawn_area_um2 / bbox_area_um2 if bbox_area_um2 else 0.0

    width_um = (bbox.right - bbox.left) * dbu
    height_um = (bbox.top - bbox.bottom) * dbu
    aspect_ratio = width_um / height_um if height_um else None

    if drawn.is_empty():
        tight_bbox_um = None
        tight_bbox_area_um2 = 0.0
        bbox_tightness = 0.0
    else:
        tight_bbox = drawn.bbox()
        tight_bbox_um = bbox_um_dict(tight_bbox, dbu)
        tight_bbox_area_um2 = tight_bbox.area() * dbu * dbu
        bbox_tightness = tight_bbox_area_um2 / bbox_area_um2 if bbox_area_um2 else 0.0

    # Grid-band-walk margins, not `bbox` vs `tight_bbox` -- see
    # `dead_margins_um`'s docstring for why the naive subtraction is the
    # wrong basis for this specific measurement.
    margins = dead_margins_um(kdb, drawn, bbox, dbu)

    grid_cells = whitespace_grid(kdb, drawn, bbox, dbu, grid_cols, grid_rows)
    empty_regions, empty_region_count = largest_empty_regions(
        kdb, drawn, bbox, dbu, max_empty_regions
    )
    cells = _per_cell_utilization(kdb, layout, top_cell, dbu, annotation_pairs)

    report: dict[str, Any] = {
        "schema_version": SCHEMA_VERSION,
        "file": path,
        "top": top_cell.name,
        "dbu_um": dbu,
        "bbox_um": bbox_um_dict(bbox, dbu),
        "bbox_area_um2": bbox_area_um2,
        "bbox_area_mm2": bbox_area_um2 / 1_000_000.0,
        "aspect_ratio": aspect_ratio,
        "drawn_area_um2": drawn_area_um2,
        "utilization": utilization,
        "tight_bbox_um": tight_bbox_um,
        "tight_bbox_area_um2": tight_bbox_area_um2,
        "bbox_tightness": bbox_tightness,
        "dead_margins_um": margins,
        "whitespace_area_um2": bbox_area_um2 - drawn_area_um2,
        "whitespace_fraction": 1.0 - utilization,
        "whitespace_grid": {
            "cols": grid_cols,
            "rows": grid_rows,
            "cells": grid_cells,
        },
        "largest_empty_regions": empty_regions,
        "empty_region_count": empty_region_count,
        "cells": cells,
        "row_utilization": row_utilization(kdb, top_cell, dbu),
        "annotation_layers_excluded": sorted(
            f"{layer}/{datatype}" for layer, datatype in annotation_pairs
        ),
        "content_layers": selection.block,
    }

    if budget_um2 is not None:
        margin_um2 = budget_um2 - bbox_area_um2
        report["budget"] = {
            "budget_um2": budget_um2,
            "actual_um2": bbox_area_um2,
            "margin_um2": margin_um2,
            "margin_fraction": (margin_um2 / budget_um2 if budget_um2 else None),
            "status": "pass" if bbox_area_um2 <= budget_um2 else "fail",
        }

    attach_leases(
        report, kdb, top_cell, bbox, dbu, flatten_wrappers, lease_spec, EconomyError
    )

    if reference_area_um2 is not None:
        report["reference"] = {
            "reference_area_um2": reference_area_um2,
            "actual_area_um2": bbox_area_um2,
            "ratio": (
                bbox_area_um2 / reference_area_um2 if reference_area_um2 else None
            ),
        }

    area_eff = area_eff_block(
        dead_margins_um=margins,
        utilization=utilization,
        bbox_tightness=bbox_tightness,
        largest_empty_regions=empty_regions,
        bbox_area_um2=bbox_area_um2,
        max_dead_margin_um=area_eff_max_dead_margin_um,
        min_utilization=area_eff_min_utilization,
        max_empty_region_fraction=area_eff_max_empty_region_fraction,
        require_bbox_tightness=area_eff_require_bbox_tightness,
    )
    if area_eff is not None:
        report["area_eff"] = area_eff

    if what_if_block is not None:
        report["what_if"] = what_if_block
    if attribute:
        report["attribution"] = _attribution_block(
            kdb, layout, top_cell, bbox, dbu, annotation_pairs, flatten_wrappers
        )
        attach_pnr(report, kdb, top_cell, bbox, dbu, pnr_report)

    attach_device_classes(
        report,
        kdb,
        layout,
        top_cell,
        bbox,
        dbu,
        device_classes,
        deck,
        device_class_map,
    )
    attach_footprint_union(report, kdb, top_cell, dbu, footprint, EconomyError)

    report["provenance"] = build_provenance(input_path=path)

    return report
