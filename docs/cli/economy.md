# `klt economy`

Quantitative layout-density report (issue #1012): utilization (per cell and
for the top), a whitespace map (a coarse grid plus the largest exact empty
regions), bounding-box tightness/aspect-ratio/dead-margins, and an optional
area-budget/reference-area check — the numbers backend for judging **silicon
economy** (agent-produced layouts are correct-but-sprawling by default, and
area is unit cost) before it gates anything.

```
klt economy <file> [--top <cell>] [--grid-cols N] [--grid-rows N]
                    [--max-empty-regions N] [--content-layers L/D[,L/D...]]
                    [--budget-um2 <area>]
                    [--reference-area-um2 <area>]
                    [--area-eff-max-dead-margin-um <um>]
                    [--area-eff-min-utilization <fraction>]
                    [--area-eff-max-empty-region-fraction <fraction>]
                    [--area-eff-require-bbox-tightness]
                    [--what-if <moves.json>]
                    [--device-classes (--deck <name> | --device-class-map <classes.json>)]
                    [--footprint-boundary X0,Y0,X1,Y1 --footprint-select <selector>]
                    [--leases <leases.json>]
                    [--critical-paths]
                    [--format text|json]
```

- `<file>` — path to a GDSII (`.gds`) or OASIS (`.oas`) file. KLayout
  auto-detects the stream format on read; the extension is not authoritative.
- `--top` — top cell to report on when the stream has more than one
  (required in that case; optional otherwise), matching `klt stats --top`.
- `--grid-cols`/`--grid-rows` — whitespace-grid resolution (default `4x4`, a
  quadrant-scale overview). Independent of the fixed, finer grid the
  `dead_margins_um` computation uses internally (see below).
- `--max-empty-regions` — cap on how many of the largest exact empty regions
  to report (default `10`). `empty_region_count` always reports the full
  count before capping.
- `--content-layers` — the layer set the top-level drawn-area, utilization,
  tightness, dead-margin, whitespace-grid and empty-region figures are
  computed on, as comma-separated `layer/datatype` pairs (e.g.
  `68/20,69/20,70/20`; issue #9940). Omitted, every non-annotation layer of
  the stream counts, as before. The full top-cell bbox stays the measurement
  frame either way, and the report echoes the normalized set and its digest
  in `content_layers`. See "Content layers" below.
- `--budget-um2` — an area budget in square micrometres. When given, adds a
  `budget` block reporting PASS/FAIL against the top cell's bbox area with
  the margin. Absent a budget, the top-level `bbox_area_um2`/`bbox_area_mm2`
  fields already report the absolute area, so a budget can be set later.
- `--reference-area-um2` — a comparable hand-designed reference's area in
  square micrometres (e.g. a PDK example cell, a published block). When
  given, adds a `reference` block reporting the ratio (`N.NNx the reference
  area`).
- `--area-eff-max-dead-margin-um`/`--area-eff-min-utilization`/
  `--area-eff-max-empty-region-fraction`/`--area-eff-require-bbox-tightness`
  — an **AREA-EFF** spec row's bounds check (issue #1086 — see
  [`docs/design-evidence-tiers.md`](../design-evidence-tiers.md)'s
  "Area-efficiency spec convention (AREA-EFF)" section for the convention
  these flags check). Each is independently optional; any one given adds an
  `area_eff` block with a `checks` sub-object holding only the checks that
  were requested. See "AREA-EFF bounds-check block" below.
- `--device-classes` — add a `device_classes` block partitioning the top
  cell's bbox into MOS, resistor, capacitor, tap, routing and spacing area
  (issue #8990). Needs exactly one layer source: `--deck NAME`, a
  registered extraction deck, or `--device-class-map FILE`, a JSON map for a
  PDK without a curated deck. See "Device-class block" below.
- `--footprint-boundary`/`--footprint-select` — declare a placement boundary
  (`x0,y0,x1,y1` in micrometres, top-cell coordinates) and name the
  placements to measure inside it (repeatable; `LEAF[1]`,
  `WRAP[0]/LEAF[2]` or a glob). When both are given, adds a
  `footprint_utilization` block: the merged bounding boxes of the selected
  placements, inside and outside the boundary (issue #10496). See
  "Footprint utilization block" below.
- `--leases` — path to a `leases.json` of **named-clearance leases** (issue
  #8991): each names two instance, top-bbox or ring inner edges (issue
  #8992) and the band the clearance between them must fall in. When given,
  adds a `leases` block with one measured, judged row per lease. See
  "Named-clearance leases" below.
- `--critical-paths` — add a `critical_paths` block accounting for
  `tight_bbox_um`'s width and height: ordered chains of the direct child
  placements' selected footprints, the top cell's own drawn pieces and the
  gaps between them, plus each contributor's X/Y slack (issue #11305). Read
  on the content layers, like `tight_bbox_um`. See "Critical paths block"
  below.
- `--format` — `text` (default, a human-readable summary + per-cell table) or
  `json`.

The command runs fully headless via KLayout's batch database API
(`klayout.db`) — no GUI, no Qt — and is safe to run in CI.

## JSON schema (the contract)

**JSON is the API.** Human-readable text output is a courtesy; the JSON
schema below is the stable contract. Per the project's rules, **breaking
(renaming, removing, or retyping) a field is a breaking change**. New fields
may be added without breaking the contract, so consumers should ignore
unknown fields. See [`docs/json-contract.md`](../json-contract.md) for the
envelope shared across all `klt` commands (`schema_version`, error shape,
exit codes).

```json
{
  "schema_version": 1,
  "file": "bandgap_core_routed.gds",
  "top": "bandgap_core_routed",
  "dbu_um": 0.001,
  "bbox_um": {"left": -10.0, "bottom": -10.0, "right": 318.2, "top": 215.44,
              "width": 328.2, "height": 225.44},
  "bbox_area_um2": 73989.408,
  "bbox_area_mm2": 0.073989408,
  "aspect_ratio": 1.4558197303051813,
  "drawn_area_um2": 28153.02002,
  "utilization": 0.38050067950266614,
  "tight_bbox_um": {"left": -10.0, "bottom": -10.0, "right": 318.2, "top": 215.44,
                     "width": 328.2, "height": 225.44},
  "tight_bbox_area_um2": 73989.408,
  "bbox_tightness": 1.0,
  "dead_margins_um": {"left": 41.025, "right": 41.025, "bottom": 37.573, "top": 0.0},
  "whitespace_area_um2": 45836.38798,
  "whitespace_fraction": 0.6194993204973338,
  "whitespace_grid": {
    "cols": 4,
    "rows": 4,
    "cells": [
      {"row": 0, "col": 0,
       "bbox_um": {"left": -10.0, "bottom": -10.0, "right": 72.05, "top": 46.36,
                   "width": 82.05, "height": 56.36},
       "covered_fraction": 0.21993651415618842,
       "whitespace_fraction": 0.7800634858438116}
    ]
  },
  "largest_empty_regions": [
    {"bbox_um": {"left": -8.0, "bottom": -8.0, "right": 316.2, "top": 213.44,
                 "width": 324.2, "height": 221.44},
     "area_um2": 26087.11535,
     "fill_fraction": 0.36337661521981185}
  ],
  "empty_region_count": 298,
  "cells": [
    {"name": "bjt_array",
     "bbox_um": {"left": -2.87, "bottom": -0.97, "right": 10.07, "top": 2.73,
                 "width": 12.94, "height": 3.7},
     "bbox_area_um2": 47.878,
     "drawn_area_um2": 35.71,
     "utilization": 0.7458540456994862}
  ],
  "row_utilization": null,
  "annotation_layers_excluded": [],
  "content_layers": {
    "source": "default",
    "layers": ["64/20", "65/20", "66/20", "67/20", "68/20", "69/20", "70/20"],
    "missing": [],
    "digest": "sha256:9d3f1c..."
  },
  "provenance": {
    "klt_version": "0.2.0",
    "klayout_version": "0.30.10",
    "pdk": null,
    "deck": null,
    "input": {"content_hash": "sha256:f2ff80...", "role": "layout"}
  }
}
```

With `--budget-um2`/`--reference-area-um2`, `budget`/`reference` blocks are
additionally present (see "Budget and reference blocks" below); with
`--leases`, a `leases` block (see "Named-clearance leases" below); with
`--footprint-boundary`/`--footprint-select`, a `footprint_utilization` block
(see "Footprint utilization block" below); with `--critical-paths`, a
`critical_paths` block (see "Critical paths block" below).

### Top-level fields

| Field                        | Type                    | Description |
| ----------------------------- | ----------------------- | ----------- |
| `schema_version`              | integer                 | Version of this command's JSON shape (starts at `1`). |
| `file`                        | string                  | The input path exactly as provided on the command line. |
| `top`                         | string                  | Name of the top cell the report is scoped to. |
| `dbu_um`                      | number (float)          | Database unit in micrometres. |
| `bbox_um`                     | object                  | The top cell's bounding box (hierarchy-inclusive), in micrometres — `{left, bottom, right, top, width, height}`. |
| `bbox_area_um2`                | number (float)          | `bbox_um`'s area, in square micrometres. |
| `bbox_area_mm2`                | number (float)          | Same, in square millimetres — a budget-setting reference for larger blocks. |
| `aspect_ratio`                 | number (float) \| null  | `bbox_um.width / bbox_um.height`; `null` if height is `0`. |
| `drawn_area_um2`               | number (float)          | Merged (non-overlap-double-counted) drawn area, hierarchy-flattened under `top`, over the content layers (`--content-layers`, default every non-annotation layer). |
| `utilization`                  | number (float)          | `drawn_area_um2 / bbox_area_um2`; `0.0` if `bbox_area_um2` is `0`. |
| `tight_bbox_um`                 | object \| null           | The minimal enclosing rectangle of the drawn content geometry — `null` only when the content layers draw nothing at all under `top`. |
| `tight_bbox_area_um2`           | number (float)          | `tight_bbox_um`'s area. |
| `bbox_tightness`                | number (float)          | `tight_bbox_area_um2 / bbox_area_um2` — `1.0` means drawn geometry already touches every `bbox` edge somewhere (see "Bounding-box tightness vs. dead margins" below). |
| `dead_margins_um`               | object                   | `{left, right, bottom, top}` — grid-band-walked dead-margin width per edge (see below). |
| `whitespace_area_um2`           | number (float)          | `bbox_area_um2 - drawn_area_um2`. |
| `whitespace_fraction`           | number (float)          | `1.0 - utilization`. |
| `whitespace_grid`               | object                   | `{cols, rows, cells}` — see below. |
| `largest_empty_regions`         | array\<object\>          | The largest disjoint empty regions, capped at `--max-empty-regions`, largest-area first. See below. |
| `empty_region_count`            | integer                  | Total disjoint empty-region count before capping. |
| `cells`                         | array\<object\>          | Per-cell local (non-flattened) utilization — see below. |
| `row_utilization`               | object \| null           | Best-effort std-cell-row utilization, or `null` when the top cell's placement doesn't look row-based. See below. |
| `annotation_layers_excluded`    | array\<string\>          | `"layer/datatype"` strings excluded from every drawn-area computation (reserved 990-999 annotation range; see `klt layers`). |
| `content_layers`               | object                   | The layer set the top-level drawn-area and whitespace figures were computed on, and its digest — `{source, layers, missing, digest}`. Always present; see "Content layers" below. |
| `provenance`                    | object                   | The shared provenance block (`klt_version`, `klayout_version`, `pdk`, `deck`, `input`) — see [`docs/json-contract.md`](../json-contract.md). `pdk`/`deck` are always `null` (this command resolves neither); `input.content_hash` is the input file's own SHA-256. |
| `budget`                        | object (optional)        | Present only with `--budget-um2`. See below. |
| `leases`                        | object (optional)        | Present only with `--leases`. Per-gap named-clearance verdicts; see "Named-clearance leases" below. |
| `footprint_utilization`       | object (optional)        | Present only with `--footprint-boundary` and `--footprint-select`. Merged bounding boxes of the selected placements clipped to the declared boundary; see "Footprint utilization block" below. |
| `reference`                     | object (optional)        | Present only with `--reference-area-um2`. See below. |
| `area_eff`                      | object (optional)        | Present only when at least one `--area-eff-*` flag is given. See "AREA-EFF bounds-check block" below. |
| `device_classes`                | object (optional)        | Present only with `--device-classes`: the top bbox split disjointly into MOS, resistor, capacitor, tap, routing and spacing area. See "Device-class block" below. |
| `critical_paths`                | object \| null (optional) | Present only with `--critical-paths`: X and Y chains of contributors — child placements' selected footprints and the top cell's drawn pieces — whose spans and gaps account for `tight_bbox_um`, with per-contributor `slack_x_um`/`slack_y_um`; `null` when `tight_bbox_um` is. See "Critical paths block" below. |

### `whitespace_grid`

`{cols, rows, cells}` — `bbox_um` partitioned into `cols` x `rows` equal
cells (row `0` is the bottom row), each reporting its own covered/whitespace
fraction: `{row, col, bbox_um, covered_fraction, whitespace_fraction}`.
`covered_fraction` is that cell's drawn-area fraction (`0.0`-`1.0`,
`0.0` for a cell with zero cell area); `whitespace_fraction` is `1.0 -
covered_fraction`. This is the "where is the wasted area, by quadrant/grid"
view the issue asks for — coarse and configurable (`--grid-cols`/
`--grid-rows`), meant to be scanned at a glance rather than read
sub-cell-precisely (use `largest_empty_regions` for exact geometry).

### `largest_empty_regions`

Each entry is one disjoint connected component of `bbox_um` minus the merged
drawn geometry (an exact `kdb.Region` boolean subtraction, not a
rasterization): `{bbox_um, area_um2, fill_fraction}`.

- `bbox_um` — the region's own bounding rectangle (its "position + size").
- `area_um2` — the region's **true** area (not its bbox's area) — may be
  smaller than `bbox_um`'s own area for an irregular (non-rectangular) gap.
- `fill_fraction` — `area_um2 / bbox_um's own area` — `1.0` for a perfect
  rectangle, lower for an L-shaped/irregular gap. A low `fill_fraction`
  means `bbox_um` should be read as "where this gap roughly is", not
  "this exact rectangle is empty".

Sorted largest-`area_um2`-first; capped at `--max-empty-regions` (default
`10`). A sparse design's single largest empty region is often the
background swath connecting several smaller gaps around islands of drawn
content — in that case its `bbox_um` spans nearly the whole design and
`fill_fraction` is well below `1.0`, correctly signalling "this isn't one
clean rectangle to fill".

### `cells`

Per-library-cell utilization using **only each cell's own local geometry**
(not flattened/recursive — the same convention `klt cells`' `shapes` field
uses), over that cell's own local drawn extent (not its hierarchy-inclusive
`bbox()`). This answers "which specific library cell is sparse", distinct
from the top-level `utilization` (the whole assembled design's density).
Cells with no local drawn geometry at all (pure assembly/wrapper cells) are
omitted — utilization is undefined for a cell that draws nothing itself.
Sorted by name.

Each entry: `{name, bbox_um, bbox_area_um2, drawn_area_um2, utilization}` —
`bbox_um`/`bbox_area_um2` here are the cell's own local drawn region's
bounding box (not the full-hierarchy `cell.bbox()`), so `utilization` is
always in `(0.0, 1.0]`, never diluted by unrelated sub-instance geometry.

### `row_utilization`

Best-effort std-cell-row utilization inferred purely from the top cell's
direct instance placement geometry — there is no DEF `ROW` record available
at the bare-GDS stage this command operates at. `null` when the top cell's
placement doesn't look row-based (too few direct instances, or no detected
row passes the consistency/legality checks below) — omission, not a
fabricated zero.

When present: `{row_count, mean_utilization, rows}`, where each `rows[]`
entry is `{bbox_um, instance_count, row_area_um2, placed_area_um2,
utilization}` (`utilization = placed_area_um2 / row_area_um2`, area-weighted
into `mean_utilization` across all detected rows).

Detection heuristic (see `economy_rows.py`'s `row_utilization` docstring for the
full algorithm): direct instances are clustered by placed bottom-y
coordinate within half the layout-wide modal instance height of each other;
a cluster is only reported as a row when at least 2 instances share it, at
least 60% of them match the modal height, and — the key legality check — the
cluster's placed footprint area does not exceed its row's own bounding area
(a real std-cell row never overlaps itself by construction; a cluster that
would need `utilization > 1.0` to describe it is not a genuine row and is
silently discarded rather than reported as an impossible density).

### Attribution block (`--attribute`)

Opt-in (issue #4660). With `--attribute`, the report gains a top-level
`attribution` object that partitions the top bbox into direct-child
instance bboxes and the gaps between them; absent without the flag.
Array instances contribute one child per element.

| Field | Meaning |
| ----- | ------- |
| `children[]` | One entry per direct instance: `name` (`<cell>[<n>]`, ordinal by position), `cell`, `bbox_um`, `bbox_area_um2`, `own_whitespace_um2` (instance bbox area minus the child's flattened drawn area). Sorted by `bbox_area_um2` descending, then name. |
| `gap_components[]` | Connected pieces of the top bbox not covered by any instance bbox: `position`, `bbox_um`, `area_um2`, `drawn_area_um2`, `drawn_components[]`. Zero-area gaps are dropped. Sorted by area descending. |
| `gap_components[].drawn_area_um2` | Coverage of the actual gap polygon (holes respected) by geometry drawn directly in the top cell, merged across eligible layers so overlaps count once. `0.0` when the gap carries no direct top-cell drawing. |
| `gap_components[].drawn_components[]` | Connected components of that coverage: `bbox_um`, `drawn_area_um2`, `piece_count`. Sorted by drawn area descending, then bbox position (deterministic for equal-area components). |
| `unattributed_um2` | `bbox_area - (sum(children) - overlap) - sum(gaps)`; expected `0`. |
| `instance_overlap_um2` | Area double-covered by overlapping instance bboxes (counted once in the partition). |
| `top_level_drawn_area_um2` | Drawn area of shapes placed directly in the top cell (not an extra partition term). |
| `sums_to_total` | `true` when `unattributed_um2` is exactly zero (integer dbu² arithmetic). |
| `bands[]` | Leaf cells only (no child instances; absent otherwise, issue #5189): a Y-axis partition of the bbox into full-width bands, bottom to top. Each has `bbox_um`, `area_um2`, `layers` (sorted `"L/D"` list of drawn, non-annotation layers overlapping the band; `[]` = bare whitespace) and `drawn_area_um2` (merged drawn area inside the band). Adjacent strips with the same `layers` set are merged; band areas sum exactly to the bbox area. |

`position` is `margin:<edges>` (edges joined by `+`, order bottom, left,
right, top) when the gap touches the top bbox boundary; otherwise
`between:<a>,<b>` (names sorted) when it abuts two or more instances, or
`left_of|right_of|above|below:<inst>` for one; `interior` if it abuts none.

#### Gap drawn coverage and components (issue #6941)

A hand-placed analog top cell draws real structure *inside* its gaps --
guard rings, reserved-but-empty regions, top-level strap corridors -- and a
single `area_um2` cannot tell a ring from dead whitespace. Each gap row
therefore also reports its drawn contents, sourced from exactly the
non-recursive, annotation-filtered top-cell geometry that
`top_level_drawn_area_um2` totals (with `--flatten-wrappers`, still the top
cell only: a wrapper's own drawing between its leaves is not top-level
drawing). The coverage is intersected with the gap polygon *before*
connectivity, so a structure a child footprint crosses (a strap running
over a placed block) splits into one component per side, and each original
shape with positive-area overlap counts once as a `piece` per component it
lands in -- a split shape contributes to both.

`piece_count` references the original top-cell shapes because the merged
coverage alone loses that information: two overlapping rectangles on
different layers are one physical footprint (overlaps count once) with two
contributing pieces, and a reserved annotation-layer shape contributes
neither area nor pieces.

The two drawn-area totals relate as: `top_level_drawn_area_um2` counts all
direct drawing including the part over child bboxes, while
`sum(gap_components[].drawn_area_um2)` counts only the part inside gaps.
Component areas describe a gap's *contents* and never enter the bbox
partition -- `sums_to_total` stays child bboxes plus gap areas only.

#### P&R decomposition (`--pnr-report`)

Issue #5181. `--pnr-report <place-and-route report.json>` (requires
`--attribute`; otherwise the standard error envelope is emitted, as for an
unreadable or malformed report) adds `attribution.pnr_decomposition`.
Without the flag the output is unchanged. Tap/endcap/filler masters are read
from the report's `power` block (`tapcell_master`, `endcap_master`,
`filler_masters`, incl. `row_rail`), die/core areas from its top-level or
last-stage `die_area_um2`/`core_area_um2`.

| Field | Meaning |
| ----- | ------- |
| `logical_cells` | `{area_um2, source}`: union of direct-instance bboxes whose master is not physical-only. |
| `physical_only_cells` | Same, for tap/endcap/filler masters (overlap with logical not double-counted). |
| `core_whitespace` | Report core area minus the two cell terms (floored at 0). |
| `die_margin` | Report die area minus core area. |
| `guard_ring` | Top bbox minus the bbox of non-guard-ring instances (masters whose name contains `guard`); `0` when none. |
| `sum_um2`, `bbox_area_um2` | Term sum and the top bbox area. |
| `residual_um2` | `bbox_area_um2 - sum_um2`; nonzero when the report does not describe the layout. |
| `tolerance_um2` | Absolute tolerance (`0.001`) for `sums_to_total`. |
| `sums_to_total` | `abs(residual_um2) <= tolerance_um2`. |
| `logical_cell_area_um2`, `overrun_ratio` | `overrun_ratio` = bbox area / logical cell area (`null` if no logical cells). |

A report whose die or core area exceeds the layout bbox is rejected.

### Cell footprint block (`--cell-footprint`)

Opt-in (issue #5180). `--cell-footprint` adds an additive `cell_footprint`
object (existing fields unchanged); `--group-by-instance-prefix SEP` implies it
and fills `grouping`. `--lef PATH` (repeatable; file or directory; first path
wins) supplies `MACRO ... SIZE w BY h`. The GDS bbox of a std cell includes
well/implant overhang, so the footprint uses the abutment box instead.

| Field | Meaning |
| ----- | ------- |
| `masters[]` | Per placed master: `category`, `footprint_um2`, `source`, `instance_count`, `total_um2`. Arrayed instances count one per member. |
| `masters[].source` | Fallback chain, observable: `prboundary` (cell draws layer 235/4) -> `lef` (`SIZE` from `--lef`) -> `bbox` (cell bbox, overstates). |
| `total_footprint_um2` / `share_of_bbox` | Sum over all direct instances of the top cell, and its share of the top bbox area. |
| `category_um2`, `physical_only_um2` | Footprint per category; `fill`/`tap`/`endcap` (physical-only) are also summed separately. |
| `grouping` | `null` without `--group-by-instance-prefix`. Otherwise `{status, separator, groups[]}`; each group has `instance_count`, `footprint_um2`, `share_of_bbox`, `category_um2`. |

Categories (sky130_fd_sc_hd masters, by base name; first match wins):
`tap` (`tap*`), `endcap` (`endcap*`), `fill` (`fill*`, `decap*`, `diode*`),
`clock-tree` (`clkbuf*`, `clkinv*`, `clkdlybuf*`, `dlclkp`/`sdlclkp`),
`sequential` (`df*`, `sdf*`, `edf*`, `dl*`, `sdl*`), `buffer` (`buf*`,
`bufbuf*`, `bufinv*`, `dlygate*`, `dlymetal*`, `probe*`), otherwise `logic`.
Masters outside `sky130_fd_sc_hd__` are `other`.

Grouping is by the first `SEP`-delimited component of the instance name
(`u_foo/u1/x` with `/` -> `u_foo`); a name with no `SEP`, or no name, goes to
`(top)`. Group footprints (physical-only cells included) sum to
`total_footprint_um2`. Instance names are read from instance user properties
(key `1`, the GDS `PROPATTR` convention, or `name`/`instance`). Most P&R GDS
output has none; then `grouping.status` is `unavailable` (with a `reason`)
and no groups are invented. Only direct instances of the top cell are
considered; multi-level hierarchy is not walked.

#### `--flatten-wrappers`

Opt-in (issue #5179; requires `--attribute`, otherwise a usage error with the
standard envelope). A direct child that is a *wrapper* — a cell with two or
more direct instances — is recursively expanded into its instances (composing
transforms, array elements included); a cell with fewer than two is a *leaf*.
`children[]` then lists leaves only, named by hierarchical path such as
`COMP[0]/OTA[0]` (ordinals per cell name by position, at each level), and gap
`position` labels name leaves. A wrapper's own whitespace and any shapes it
draws between inner blocks become ordinary gap components, and the sum
identity / `sums_to_total` still hold. Without the flag the output is
unchanged.

### Footprint utilization block (`--footprint-boundary`, `--footprint-select`)

Opt-in (issue #10496). `utilization` is drawn area over the top-cell bbox,
and `cell_footprint` sums per-master abutment boxes by instance count.
Neither answers *"what fraction of the region I reserved for these devices
do their footprints occupy?"* — the first is diluted by wiring and
whitespace inside every block, the second double-counts overlapping
instances and has no denominator but the bbox. Two flags declare that region
and name the devices; when both are given, the report gains an additive
top-level `footprint_utilization` object (no `schema_version` bump; without
the flags the output is unchanged). It needs neither `--attribute` nor
`--flatten-wrappers`.

```
klt economy nested.gds --top TOP --footprint-boundary 0,0,20,20 \
    --footprint-select 'WRAP[0]/LEAF[1]' --footprint-select 'WRAP[0]/LEAF[2]' \
    --format json
```

- `--footprint-boundary X0,Y0,X1,Y1` — the placement boundary as
  `x0,y0,x1,y1` or the inline JSON array `[left, bottom, right, top]`, in
  micrometres of top-cell coordinates, with `x1 > x0` and `y1 > y0`. It is
  declared independently of `bbox_um` — smaller, larger, or disjoint from the
  top cell — which is how geometry outside the intended placement region
  becomes visible. Each edge is rounded to the database grid and the report
  echoes the rounded rectangle. If the first coordinate is negative, attach
  the value with `=`, for example `--footprint-boundary=-1,0,1,1`.
- `--footprint-select SELECTOR` (repeatable) — the placements to measure.
  The boundary needs at least one selector and a selector needs the
  boundary.

**Placements.** Every instance under the top cell is a placement, at every
level of the hierarchy, each array member on its own: `LEAF[1]`,
`WRAP[0]/LEAF[2]`. Names follow the rule `--attribute` applies to
`attribution.children[].name` at each level — `<cell>[<n>]`, the ordinal by
position among same-cell instances, joined by `/`. Footprint paths encode
a literal `~` as `~0` and a literal `/` as `~1` within each cell name.
For example, the direct cell named `WRAP[0]/LEAF` has the selector
`WRAP[0]~1LEAF[0]`, while `WRAP[0]/LEAF[0]` selects the nested leaf.
The `cell` field retains the original cell name. Unlike `--attribute`,
the walk always descends: a cell holding a single array instance is one
child (`WRAP[0]`, its whole bbox) to `--attribute --flatten-wrappers`, while
its members are still selectable here as `WRAP[0]/LEAF[0]` … `[2]`. A
placement's box is its cell's hierarchy-inclusive bounding box, transformed
into top-cell coordinates; an instance of a cell with no geometry has no
box and no name.

**Selectors.** An exact name wins; otherwise the text is an `fnmatch` glob
and **every** match is selected — `WRAP[[]0]/LEAF*` selects the three
members under `WRAP[0]` (`[[]` escapes the `[` of a name, because `fnmatch`
reads `[0]` as a character class; the same fragility lease selectors have).
A placement named twice is counted once. Selecting a wrapper and one of its
members is allowed: the union counts the overlap once. A selector matching
nothing is an error.

| Field | Meaning |
| ----- | ------- |
| `boundary_um` | The boundary as measured: `{left, bottom, right, top, width, height}`, each edge rounded to the database grid. |
| `boundary_area_um2` | Its area — the denominator. |
| `selectors` | The selectors as written, in flag order. |
| `placement_count` | The number of distinct placements selected. |
| `union_area_um2` | Area of the merged bounding boxes of the selected placements, inside and outside the boundary together. |
| `inside_area_um2` | Area of that union inside the boundary — the numerator. |
| `outside_area_um2` | `union_area_um2 - inside_area_um2`: selected footprint outside the intended region, reported even when only part of a placement is clipped. `0.0` when everything fits. |
| `utilization` | `inside_area_um2 / boundary_area_um2`; never above `1.0`. |
| `placements[]` | One row per selected placement, in hierarchical order (not selector order): `name`, `cell`, `bbox_um`, `bbox_area_um2`, `inside_um2`, `outside_um2`, each describing that placement's own box — so the row with `outside_um2 > 0` names the placement that sticks out. Rows may overlap each other; the three `*_area_um2` figures above always describe the merged union. |

The inside and outside areas sum exactly to the union in integer dbu².
Each area is converted independently to floating-point µm². Allow for
rounding when comparing the sum in JSON.

```json
"footprint_utilization": {
  "boundary_um": {"left": 0.0, "bottom": 0.0, "right": 20.0, "top": 20.0,
                  "width": 20.0, "height": 20.0},
  "boundary_area_um2": 400.0,
  "selectors": ["WRAP[0]/LEAF[1]", "WRAP[0]/LEAF[2]"],
  "placement_count": 2,
  "union_area_um2": 150.0,
  "inside_area_um2": 120.0,
  "outside_area_um2": 30.0,
  "utilization": 0.3,
  "placements": [
    {"name": "WRAP[0]/LEAF[1]", "cell": "LEAF",
     "bbox_um": {"left": 8.0, "bottom": 5.0, "right": 18.0, "top": 15.0,
                 "width": 10.0, "height": 10.0},
     "bbox_area_um2": 100.0, "inside_um2": 100.0, "outside_um2": 0.0},
    {"name": "WRAP[0]/LEAF[2]", "cell": "LEAF",
     "bbox_um": {"left": 13.0, "bottom": 5.0, "right": 23.0, "top": 15.0,
                 "width": 10.0, "height": 10.0},
     "bbox_area_um2": 100.0, "inside_um2": 70.0, "outside_um2": 30.0}
  ]
}
```

**The issue's two examples.** A 20 × 20 µm rectangle drawn directly in
`TOP` on 100/0, and a 10 × 10 µm `LEAF` (two 1 × 1 µm squares on 1/0 at
opposite corners) placed at (4, 5) µm:
`klt economy probe.gds --top TOP --content-layers 1/0 --footprint-boundary
0,0,20,20 --footprint-select 'LEAF[0]' --format json` reports drawn
`utilization` `0.005` beside `footprint_utilization.utilization` `0.25`
(100 of 400 µm²). Then `WRAP` holding a three-member `LEAF` array (10 × 10
µm cells, 5 µm pitch) placed in `TOP` rotated 90° at (13, 0) µm, so the
members span x = [3,13], [8,18] and [13,23] µm at y = [5,15] µm: the
invocation above (the last two members, boundary [0,20] × [0,20] µm)
reports `union_area_um2` `150.0`, `inside_area_um2` `120.0`,
`outside_area_um2` `30.0` and `utilization` `0.3`, although the top cell
extends to x = 23 µm (`bbox_um.right`).

**Composition.** `--what-if` edits are applied before placements are
collected, so the block measures the hypothetical placement. The block reads
no layers: neither `--content-layers` nor the annotation-layer exclusion
changes it.

**Errors.** A usage error (exit `2`, the standard envelope) when one flag is
given without the other, a `--footprint-select` is blank, or the boundary is
not four numbers or, with all four edges finite, has no positive area. An
error (exit `1`, nothing on stdout) when a selector matches no placement —
the message lists the first 10 placement names — or a boundary edge is not
finite (in any of the four positions), lies beyond the 32-bit database
coordinate range, or rounds to a rectangle narrower than one database
unit.

In `text` format a `footprint_utilization:` line and one line per placement
follow the `cell_footprint` table:

```
footprint_utilization: 2 placement(s)  utilization=0.3000  inside=120.000 um2  outside=30.000 um2  union=150.000 um2  boundary=400.000 um2
  WRAP[0]/LEAF[1]: (8, 5) - (18, 15)  inside=100.000 um2  outside=0.000 um2
  WRAP[0]/LEAF[2]: (13, 5) - (23, 15)  inside=70.000 um2  outside=30.000 um2
```

### Critical paths block (`--critical-paths`)

Opt-in (issue #11305). `tight_bbox_um` says how wide and tall the selected
content is, and `dead_margins_um` and `largest_empty_regions` say where it is
empty; neither says **which placements hold each extent open** — the chain of
footprints and clearances a compaction step would have to close. With
`--critical-paths` the report gains an additive top-level `critical_paths`
object that accounts for `tight_bbox_um.width` on X and `tight_bbox_um.height`
on Y, read-only, on the same top cell and content layers as `tight_bbox_um`
(no `schema_version` bump; without the flag the output is unchanged). It
needs neither `--attribute` nor `--flatten-wrappers`.

```
klt economy block.gds --top TOP --critical-paths --format json
```

**Contributors.** Two kinds of geometry take part, and nothing else does:

- every direct child placement of the top cell, **one per array member**,
  named as `attribution.children[].name` names it (`A[0]`, `LEAF[2]`; the
  ordinal is by position among same-cell instances, so repeated placements
  get distinct, stable IDs). Its footprint is the bounding box of the
  child's **selected** geometry — the merged recursive region
  `tight_bbox_um` is taken from — after transforming that geometry into
  top-cell coordinates, never the child's full bbox: a shape on an unselected
  layer, a zero-area shape, or a child that draws nothing selected
  contributes nothing. The geometry is transformed first and boxed second, so
  a magnified placement, or one rotated off the 90° grid, gets the box of its
  rotated shapes rather than the larger box of a rotated box;
- each merged piece of the geometry the top cell draws **itself** on the
  selected layers, named `<top>.drawn[<n>]` by position. A perimeter ring
  drawn in the top cell is one piece whose projection covers a whole axis.

Their union is exactly the selected content, so each chain runs from one
tight bound to the other. The block is `null` when `tight_bbox_um` is
`null` (a `--content-layers` selection that draws nothing).

**Rules, per axis.** Every contributor projects to one interval, in integer
database units.

- *Overlap.* Projections that share more than a point form one **span**.
  Its length is the union of its members' projections, so coverage shared
  by footprints on different rows or columns is counted once — the first
  span below is A and B's 15 µm union, not 20 µm — and it lists every
  member. Two footprints that merely touch are separate spans.
- *Visibility.* Consecutive spans are joined by an **edge** whose `gap_um`
  is the distance from the left span's end to the right span's start: the
  empty interval between them, `0` for abutting footprints, never negative.
  `from` is the member ending the left span and `to` the member starting the
  right one — the two footprints that face each other across the gap.
- *Ties.* When several members end (or start) a span — the same extent on
  different rows — the first in list order is the representative.
  Contributors are ordered by footprint position (left, bottom, right, top,
  then name), and every list in the block keeps that order. The other tied
  members have the same geometry and the same slack, so a zero-slack
  contributor can sit on a tied chain the printed edge does not name.

**Reconstructing the extent.** `spans[]` is ordered along the axis and
`edges[i]` joins `spans[i]` to `spans[i+1]`. `spans[0].low_um` is the lower
bound, `spans[i].high_um` is `spans[i+1].low_um - edges[i].gap_um`, and the
last `high_um` is the upper bound; each `span_um` is `high_um - low_um`, the
union of its `contributors[]` projected footprints (`contributors[]` at the
block level gives each one's `bbox_um`). In integer dbu,
`covered_um + gap_um == span_um` exactly; in JSON, allow for rounding within
`dbu_um`.

**Slack.** `contributors[]` carries one row per contributor with
`slack_x_um` and `slack_y_um`. On an axis a contributor can move toward the
lower bound by some room and toward the upper bound by another; its slack is
the **smaller** of the two — the largest distance it can travel in *either*
direction, so it is `0` as soon as one side is blocked. Between a 5 µm gap
and a 3 µm gap a footprint has slack `3`, although it can move `-5` or `+3`:
the signed movement in both directions is summarized by that one minimum.
Each room ends at the first of two things it meets:

1. the **fixed bound** — `tight_bbox_um`'s edge on that axis;
2. **abutment** with the nearest contributor it does not overlap — touching
   it is zero room.

A contributor that overlaps it in projection (the same span, typically
another row or column) does not limit it. Abutment is the only clearance
this model knows: no process spacing rule, `--leases` band or `what_if`
overlap is applied. A footprint at either bound therefore has zero slack on
that axis — it *is* the bound.

```json
"critical_paths": {
  "critical_path_x": {
    "span_um": 30.0, "covered_um": 25.0, "gap_um": 5.0,
    "spans": [
      {"low_um": 0.0, "high_um": 15.0, "span_um": 15.0,
       "contributors": ["A[0]", "B[0]"]},
      {"low_um": 20.0, "high_um": 30.0, "span_um": 10.0, "contributors": ["C[0]"]}
    ],
    "edges": [{"from": "B[0]", "to": "C[0]", "gap_um": 5.0}]
  },
  "critical_path_y": {
    "span_um": 15.0, "covered_um": 10.0, "gap_um": 5.0,
    "spans": [
      {"low_um": 0.0, "high_um": 5.0, "span_um": 5.0,
       "contributors": ["A[0]", "C[0]"]},
      {"low_um": 10.0, "high_um": 15.0, "span_um": 5.0, "contributors": ["B[0]"]}
    ],
    "edges": [{"from": "A[0]", "to": "B[0]", "gap_um": 5.0}]
  },
  "contributors": [
    {"name": "A[0]", "kind": "instance", "cell": "A",
     "bbox_um": {"left": 0.0, "bottom": 0.0, "right": 10.0, "top": 5.0,
                 "width": 10.0, "height": 5.0},
     "slack_x_um": 0.0, "slack_y_um": 0.0},
    {"name": "B[0]", "kind": "instance", "cell": "B",
     "bbox_um": {"left": 5.0, "bottom": 10.0, "right": 15.0, "top": 15.0,
                 "width": 10.0, "height": 5.0},
     "slack_x_um": 5.0, "slack_y_um": 0.0},
    {"name": "C[0]", "kind": "instance", "cell": "C",
     "bbox_um": {"left": 20.0, "bottom": 0.0, "right": 30.0, "top": 5.0,
                 "width": 10.0, "height": 5.0},
     "slack_x_um": 0.0, "slack_y_um": 0.0}
  ]
}
```

Three 10 × 5 µm cells: `A` at x 0–10 and `C` at x 20–30 on one row, `B` at
x 5–15 on the row above. On X, `A` and `B` overlap on [5, 10] although no
row holds both, so they share the 15 µm span and `B` — its member ending at
15 — faces `C` across the 5 µm gap. `B` overlaps `A`, so `A` does not limit
it: it has 5 µm of room each way on X, while `A` and `C` hold the bounds.
On Y, `A` is the first-listed member ending the lower span, so it is the
edge's `from` although `C` ends there too; every contributor touches a bound.

| Field | Meaning |
| ----- | ------- |
| `critical_path_x`, `critical_path_y` | The chain on that axis: `span_um` (the tight extent, `tight_bbox_um.width` / `.height`), `covered_um` (the sum of `spans[].span_um`), `gap_um` (the sum of `edges[].gap_um`), `spans[]` and `edges[]`. |
| `spans[]` | `{low_um, high_um, span_um, contributors[]}` — one per covered interval, ordered along the axis; `contributors[]` names its members in list order. |
| `edges[]` | `{from, to, gap_um}` — `edges[i]` joins `spans[i]` to `spans[i+1]`: the two facing members and the empty gap between them. `[]` when the axis is one span (for example under a perimeter ring). |
| `contributors[]` | `{name, kind, cell, bbox_um, slack_x_um, slack_y_um}` — every contributor in list order. `kind` is `instance` or `drawn`; `cell` is the child cell, or the top cell for a drawn piece; `bbox_um` is the footprint in top-cell coordinates. |

**Composition.** The block follows `--content-layers` and the reserved
annotation-layer exclusion exactly as `tight_bbox_um` does, and `--what-if`
edits are applied before contributors are collected, so the chain measures
the hypothetical placement. The names are the ones `--attribute` gives the
same placements; combine the flags to cross-reference.

In `text` format a `critical_path_x:` / `critical_path_y:` line each, one
line per span and edge, and a `slack_um:` list follow the other optional
sections; with no selected content the single line `critical_paths: null`
is printed instead:

```
critical_path_x: span=30.000 um  covered=25.000 um  gap=5.000 um
  [0, 15]  A[0], B[0]
  B[0] -> C[0]  gap=5.000 um
  [20, 30]  C[0]
critical_path_y: span=15.000 um  covered=10.000 um  gap=5.000 um
  [0, 5]  A[0], C[0]
  A[0] -> B[0]  gap=5.000 um
  [10, 15]  B[0]
slack_um:
  A[0]: x=0.000  y=0.000
  B[0]: x=5.000  y=0.000
  C[0]: x=0.000  y=0.000
```

### Device-class block (`--device-classes`)

Opt-in (issue #8990). `--attribute` partitions a top bbox into child
instance bboxes, which says nothing about a leaf cell — it has no children.
`--device-classes` answers what the box is *made of*: a top-level
`device_classes` object that partitions the flattened bbox of the selected
top cell — a leaf or any other — disjointly into `mos`, `resistor`,
`capacitor`, `tap`, `routing` and `spacing`. It does not need `--attribute`,
and without the flag the output is unchanged.

Which layers make a device is the deck's knowledge, never a hardcoded
table, so the block needs exactly one layer source:

- `--deck NAME` — a registered extraction deck (the names `klt extract
  --deck` takes, e.g. `sky130`, `gf180mcu`).
- `--device-class-map FILE` — a JSON map for a PDK without a curated deck,
  in the deck's own field names (format below).

| Field | Meaning |
| ----- | ------- |
| `source` | The deck name or the map path, as given on the command line. |
| `classes` | `{mos, resistor, capacitor, tap, routing, spacing}` → area in µm². Every class is present, `0.0` when the deck or map declares no such family or nothing is drawn. |
| `sum_um2` | Sum of the six class areas. |
| `bbox_area_um2` | The top bbox area (the top-level `bbox_area_um2`). |
| `residual_um2` | `bbox_area_um2 - sum_um2`; expected `0`. |
| `tolerance_um2` | Absolute tolerance (`0.001`) for `sums_to_total`. |
| `sums_to_total` | `abs(residual_um2) <= tolerance_um2`. |

Each class area is measured from its own region in integer dbu², so the sum
check compares six independent measurements against the bbox.

**Class definitions and priority.** Each class is carved out of what the
classes before it already took, so the six are disjoint by construction and
an area that would qualify twice belongs to the earlier class:

1. `capacitor` — every `capacitors[]` entry's `top_plate`, plus the
   `bottom_plate` polygons that interact with it. Recognition is per
   polygon: a bottom-plate polygon merged with routing drawn on the same
   layer counts whole. The deck's plate `requires`/`excludes` narrowing is
   not applied.
2. `resistor` — every `resistors[]` entry's `body ∩ marker`, inside its
   `requires` layers and outside its `excludes` layers. For an
   `abutting_heads` entry the `marker` layer itself is the resistive body
   and is taken alone. The marker-covered body is the answer: a salicide
   block or implant outline around it is not part of the class.
3. `mos` — the merged `active` polygons that interact with `active ∩ poly`:
   the whole diffusion island, source/drain included.
4. `tap` — the deck's `tap` layer (where it declares a distinct one) plus
   `active`, minus the three classes above: diffusion with no gate over it
   and outside any recognised device.
5. `routing` — `poly` plus the deck's conductors (`metals`, `vias`,
   `contact`, `poly_interconnect`), minus the four classes above. A
   conductor drawn over a device is therefore the device, not routing.
6. `spacing` — the bbox minus everything above.

Wells and implants are neither conductors nor device classes, so their area
is reported as `spacing`. Bipolar, diode, inductor and MOS-capacitor
families are not classes either: their area falls into
`tap`/`routing`/`spacing`.

**`--device-class-map` format.** A JSON object in the extraction deck's
field names, every layer a `"layer/datatype"` string -- here sky130's
layers for a poly resistor and a MiM capacitor:

```json
{
  "active": "65/20",
  "poly": "66/20",
  "tap": "65/44",
  "conductors": ["67/20", "68/20", "66/44"],
  "resistors": [
    {"body": "66/20", "marker": "66/13", "excludes": ["65/20"]}
  ],
  "capacitors": [{"top_plate": "89/44", "bottom_plate": "70/20"}]
}
```

`active`, `poly` and `conductors` are required; `tap`, `resistors[]` and
`capacitors[]` are optional (absent or `null` reads as none). Within
`resistors[]`, `body` and `marker` are required and `requires`, `excludes`
(arrays) and `topology` (`"overlap"`, the default, or `"abutting_heads"`)
are optional; within `capacitors[]`, `top_plate` and `bottom_plate` are
required. Any other key is rejected rather than ignored. A deck and a map
naming the same layers give the same areas.

The issue's own reproduction — a 100 × 32 µm leaf with one MOS, one bare
diffusion, one marked poly resistor, one MiM and two wires, through a map:

```json
"device_classes": {
  "source": "classes.json",
  "classes": {
    "mos": 20.0,
    "resistor": 40.0,
    "capacitor": 100.0,
    "tap": 20.0,
    "routing": 104.0,
    "spacing": 2916.0
  },
  "sum_um2": 3200.0,
  "bbox_area_um2": 3200.0,
  "residual_um2": 0.0,
  "tolerance_um2": 0.001,
  "sums_to_total": true
}
```

`routing` is the 100 µm² field wire plus the gate's 4 µm² field overhang;
the metal over the MOS is `mos`, not routing.

### Budget and reference blocks

With `--budget-um2 <area>`, `budget` is added:

```json
"budget": {
  "budget_um2": 50000.0,
  "actual_um2": 73989.408,
  "margin_um2": -23989.408,
  "margin_fraction": -0.4797881600,
  "status": "fail"
}
```

`actual_um2` is the top cell's `bbox_area_um2`; `status` is `"pass"` when
`actual_um2 <= budget_um2`, else `"fail"`; `margin_um2` is
`budget_um2 - actual_um2` (negative when over budget).

With `--reference-area-um2 <area>`, `reference` is added:

```json
"reference": {
  "reference_area_um2": 40000.0,
  "actual_area_um2": 73989.408,
  "ratio": 1.8497352
}
```

`ratio` is `actual_area_um2 / reference_area_um2` — "this design is `ratio`x
the reference area". A crude comparison hook (issue #1012's item 5): the
caller is responsible for sourcing a comparable reference area (a PDK
example cell, a published block) — this command does not look one up.

### Named-clearance leases (`--leases`)

Issue #8991. `budget`, `reference` and `area_eff` are **whole-bbox** checks:
a dead-margin cap cannot see an interior gap, a largest-empty-region cap has
to sit above every ordinary gap elsewhere, and utilization averages a 90 um
gap with a 6 um one. A *lease* is a caller-named bound on **one** gap — the
per-gap counterpart of `--budget-um2`, a caller-supplied bound the tool
judges and records — so a neighbour that grows and pushes a gap out is
caught by name instead of by a creeping bbox.

`--leases leases.json` adds an additive top-level `leases` block (no
`schema_version` bump; without the flag the output is unchanged). It does
not require `--attribute`.

```json
{
  "leases": [
    {"name": "A|B", "between": ["A[0].right", "B[0].left"], "min_um": 8, "max_um": 18}
  ]
}
```

| Field | Meaning |
| ----- | ------- |
| `name` | Required, non-empty and unique within the file. Identifies the lease in the report and in every error about it. |
| `between` | Required: exactly two selectors naming the two edges whose clearance is measured (grammar below). |
| `min_um`, `max_um` | Optional band in micrometres; at least one is required and `min_um <= max_um`. An omitted bound is not checked and is reported as `null`. |

#### Selector grammar

`<instance>.<edge>`, `bbox.<edge>` or `ring:<layer>/<datatype>.inner.<edge>`,
where `<edge>` is one of `left`, `right`, `bottom`, `top`.

- `<instance>` is a child instance name exactly as `--attribute` reports it
  in `attribution.children[].name`: `<cell>[<n>]` (the ordinal is assigned by
  position among same-cell instances), or `COMP[0]/OTA[0]` under
  `--flatten-wrappers` (which still requires `--attribute`). An **exact**
  name match wins; otherwise the text is treated as an `fnmatch` glob and
  must match exactly one instance. The selector is split at its **last**
  dot, so a cell name may itself contain dots.
- `bbox` is the top cell's own bbox, in the state the rest of the report
  measures (after any `--what-if` edit).
- `ring:<layer>/<datatype>.inner.<edge>` (issue #8992) is the **inner** edge
  of a perimeter ring drawn in the top cell: the `<edge>` of the bounding
  box of the hole in the top cell's own geometry on that layer. That
  geometry — the top cell's shapes on the layer, merged — must be exactly
  **one polygon with exactly one hole**, so a ring drawn as four abutting
  boxes and a ring drawn as one polygon with a hole read the same. The
  selector is read from the layout directly: it needs neither `--attribute`
  nor `--flatten-wrappers` and is not derived from `drawn_components[]`.
  A named layer is honoured even when it is one of the reserved annotation
  layers the report's own geometry excludes.
  Like `bbox`, it is measured in the state the rest of the report measures,
  and `--what-if` edits never touch the top cell's own shapes — a moved child
  is measured by its instance selector while the ring stays where it was
  drawn.

A ring selector is recognised by its whole form, before the split at the last
dot. Any other text — a mistyped ring selector such as `ring:1/0.left`
included — is an instance selector and fails there as an unknown instance or
edge; it never reads as a pass. When such a text begins with `ring:` and
matches no instance, the error also points at the ring-selector form.

Both selectors of a lease must be on the same axis: `left`/`right` together,
or `bottom`/`top` together.

A lease holding the clearance between child `A[0]` and the inside of a ring
drawn on `1/0`:

```json
{"name": "ring|A", "between": ["ring:1/0.inner.left", "A[0].left"], "min_um": 0}
```

#### Sign convention and verdict

`measured_um` is `coordinate(second) - coordinate(first)`, signed and
computed in integer dbu. List the left/bottom instance's far edge **first**
and the right/top instance's near edge **second** for a positive clearance
(`A[0].right` then `B[0].left`); the reverse order measures the same gap
negatively. Overlapping instances therefore read negative, which only
`min_um` fails: a lease with just `max_um` passes an overlap, so give a
`min_um` (`0` for "no overlap") when a positive clearance is required.

| Status | Condition |
| ------ | --------- |
| `below_min` | `measured_um < min_um` |
| `above_max` | `measured_um > max_um` |
| `pass` | Otherwise. Bounds are inclusive; each is converted to dbu by rounding, so a gap of exactly 8 um never fails a `min_um: 8` lease on float noise. |

#### `leases` block

```json
"leases": {
  "leases": [
    {"name": "A|B", "between": ["A[0].right", "B[0].left"],
     "measured_um": 90.0, "min_um": 8.0, "max_um": 18.0, "status": "above_max"},
    {"name": "B|C", "between": ["B[0].right", "C[0].left"],
     "measured_um": 6.0, "min_um": 8.0, "max_um": null, "status": "below_min"}
  ],
  "status": "fail"
}
```

| Field | Meaning |
| ----- | ------- |
| `leases[]` | One row per lease, in file order: `name`, `between` (the two selectors as written), `measured_um`, `min_um`, `max_um` (the request echoed, so a committed report is self-describing) and `status`. |
| `status` | `"pass"` only when every lease passes — the `area_eff.status` convention. An empty lease list is `"pass"`. |

A failing lease is a **recorded verdict** with exit `0`, the same contract as
`budget` and `area_eff`: the report is the evidence, not a failed run. The
block sits directly after `budget` in the JSON, under the report's one shared
`provenance` block; in `text` format a `leases:` section prints directly
after the `budget:` line, one line per lease (text layout is not part of the
contract):

```
leases: fail (2 lease(s))
  A|B: A[0].right -> B[0].left  measured=90.000 um  [min=8, max=18]  above_max
  B|C: B[0].right -> C[0].left  measured=6.000 um  [min=8]  below_min
```

#### Errors

A malformed file or an unresolvable lease is an `EconomyError` (exit `1`, the
standard error envelope, nothing on stdout) that **names the lease** — a
lease never silently reads as a pass:

- the file is missing, unreadable, not a JSON object, has an unknown key, or
  has no `leases` list;
- a lease is not an object, has an unknown key, an empty or repeated `name`,
  a `between` that is not two selectors, a selector with an unknown edge, a
  mixed-axis pair, no bound, a non-numeric or non-finite bound, a bound too
  large to express in the layout's dbu, or `min_um > max_um`;
- a selector matches no instance, or more than one (an ambiguous glob is an
  error, as `--what-if`'s selector is). The message lists the instance names
  the top cell does have (the first 10).
- a `ring:` selector names a layer the layout does not have, a layer with no
  shapes drawn in the top cell, or top-level geometry on that layer that is
  not exactly one polygon with exactly one hole — two separate rings, a
  solid box, a polygon with two holes, or a ring with a notch that opens its
  hole to the outside. The message says which of these was found.

#### Composition and a known fragility

`--what-if` edits are applied to the in-memory layout before placements are
collected, so leases are judged on the **hypothetical** placement: a move
that closes a 90 um gap to 12 um flips `above_max` to `pass`.

Child names are `<cell>[<n>]` with the ordinal assigned by position, so an
instance moved past a same-cell sibling is **renumbered** and an exact-name
lease then measures a different instance. When that can happen, select by
glob (`"OTA*.left"`). `fnmatch` reads `[0]` as a character class, which is
why an exact name is always tried first: `OTA[0]` is reliable only as an
exact name, and a glob that needs a literal `[` writes it `[[]`.

### AREA-EFF bounds-check block

With any `--area-eff-*` flag given, `area_eff` is added — a small composite
of independent PASS/FAIL checks (issue #1086), the layout-**efficiency**
counterpart to `budget`'s absolute-area check. Each check is requested
independently and appears in `checks` only when its own flag was given; a
block with no ratified AREA-EFF row sees no `area_eff` key at all (same
optional-block convention as `budget`/`reference`).

```json
"area_eff": {
  "checks": {
    "dead_margins": {
      "max_allowed_um": 15.0,
      "actual_max_um": 41.025,
      "status": "fail"
    },
    "utilization": {
      "floor": 0.3,
      "actual": 0.3805,
      "status": "pass"
    },
    "largest_empty_region_fraction": {
      "max_allowed_fraction": 0.3,
      "actual_fraction": 0.3634,
      "status": "fail"
    },
    "bbox_tightness": {
      "required": 1.0,
      "actual": 1.0,
      "status": "pass"
    }
  },
  "status": "fail"
}
```

| Flag | Check key | Fields | Pass condition |
| --- | --- | --- | --- |
| `--area-eff-max-dead-margin-um` | `dead_margins` | `max_allowed_um`, `actual_max_um` | `actual_max_um` (the largest of `dead_margins_um`'s four edges) `<= max_allowed_um`. |
| `--area-eff-min-utilization` | `utilization` | `floor`, `actual` | `actual` (= the top-level `utilization` field) `>= floor`. |
| `--area-eff-max-empty-region-fraction` | `largest_empty_region_fraction` | `max_allowed_fraction`, `actual_fraction` | `actual_fraction` (= the largest `largest_empty_regions[]` entry's `area_um2` divided by `bbox_area_um2`, `0.0` if there are no empty regions) `<= max_allowed_fraction`. |
| `--area-eff-require-bbox-tightness` | `bbox_tightness` | `required` (always `1.0`), `actual` | `actual` (= the top-level `bbox_tightness` field) `== 1.0` exactly. |

`area_eff.status` is `"pass"` only when every *requested* check passes —
absent checks (their flag not given) do not count against it. Every check
reads the top-level figures as measured, so with `--content-layers` (see
"Content layers" below) it judges the filtered union — the way to keep the
bounds meaningful on a block that must carry a full-bbox boundary.

**Hard bounds vs. a calibrated bound.** `dead_margins`,
`largest_empty_region_fraction`, and `bbox_tightness` are **hard bounds on
unambiguous waste** — no analog-legitimacy defense (guard ring, matching
symmetry, isolation spacing) applies to a dead margin, an oversized single
empty region, or a bbox that overshoots its own drawn content. `utilization`
is a **calibrated bound** — a per-block-kind floor that must come from
evidence (the `economy-review` skill's rubric table,
`.claude/skills/economy-review/SKILL.md`), not one fixed value for every
block kind; a floor pressuring cramming trades against matching/DRC margin,
the opposite failure. See
[`docs/design-evidence-tiers.md`](../design-evidence-tiers.md)'s
"Area-efficiency spec convention (AREA-EFF)" section for the full
convention this block implements, including how it composes with a block's
ratified spec (T1 checklist item 5).

## What-if floorplan estimate (`--what-if`)

`--what-if moves.json` (issue #4661) answers "what would the top bbox and
utilization become if this instance moved, or this sub-cell were re-shaped?"
without regenerating the layout. The edits are applied to an **in-memory
copy**: the input is never modified, nothing is written, and no DRC runs. It
is an **area and overlap estimate only** — never a legality claim.

```json
{
  "moves":   [{"instance": "<cell name | index>", "dx_um": 1.5, "dy_um": 0}],
  "reshape": [{"cell": "<name>", "width_um": 20, "height_um": 10}]
}
```

Both keys are optional (`{}` yields the baseline report plus an empty
`what_if` block). `instance` selects a direct, non-array child of the top
cell, by child cell name (must match exactly one instance) or by its integer
index in the top cell's instance order. Array instances, nested instances,
unknown or ambiguous selectors, unknown cells, unknown keys and malformed
files fail through the normal error envelope. `reshape` replaces the named
cell's content with an empty W x H footprint anchored at its current
lower-left corner.

The report is the normal one for the edited arrangement plus an additive
`what_if` block (no `schema_version` bump; without `--what-if` the output is
unchanged):

- `moves_applied[]` — `instance` (`{index, cell}`), `dx_um`, `dy_um`
  (snapped to the database grid).
- `reshaped_cells[]` — `cell`, `original_bbox_um`, `width_um`, `height_um`,
  `anchor_um`.
- `overlaps[]` — pairs of direct-child instances (`a`, `b`) whose bboxes
  overlap after the edit, with `overlap_area_um2` and `overlap_bbox_um`.
- `broken_contacts[]` — for each moved instance, top-cell-level shapes or
  label/pin texts on the same layer/datatype that touched its geometry before
  the move and no longer do. Entries: `layer`, `datatype`, `kind`
  (`shape`/`text`), `text`, `instance`, `bbox_um`. Not a connectivity check.
- `utilization_basis` — `"measured"`, or `"excludes_reshaped_footprints"`
  when a reshape was applied: the reshaped footprint adds to the bbox but its
  area is not invented as drawn geometry, so `utilization` is not a measured
  figure for that cell.
- `legality` — always `"not_checked"`.

All lists are sorted, so output is deterministic.

## Bounding-box tightness vs. dead margins

`bbox_tightness` (`tight_bbox_area_um2 / bbox_area_um2`) and
`dead_margins_um` both describe "how much of `bbox_um` is unused", but
answer different questions and can legitimately disagree:

- `bbox_tightness` is **exact and literal**: it compares `bbox_um` to the
  minimal enclosing rectangle of the merged drawn geometry. Almost every
  real layout carries *some* edge-touching feature (a seal ring, a power
  rail stripe, a single alignment mark, a guard ring) — so `bbox_tightness`
  is very often exactly `1.0` (geometry touches every edge somewhere), even
  when most of the interior near an edge is empty. That is not a bug — it
  is the literal answer to "does anything touch the edge".
- `dead_margins_um` answers the more actionable question "how far can I
  push each edge in before hitting *substantial* content" — walked over a
  fixed, finer internal grid (8x6, independent of `--grid-cols`/
  `--grid-rows`), growing a margin band from each edge inward while that
  band's *mean* covered fraction stays below 20%. A single thin
  edge-hugging feature does not zero out the margin the way the naive
  `bbox` vs. `tight_bbox` subtraction would.

Both are reported because they're both useful: `bbox_tightness` is a cheap
one-number tightness signal; `dead_margins_um` names which edge(s) actually
have room to pull geometry inward, and by how much.

Both, like every top-level drawn-area and whitespace figure, are measured
on the content layers — see "Content layers" below.

## Content layers (`--content-layers`)

The top-level figures — `drawn_area_um2`, `utilization`, `tight_bbox_um`,
`bbox_tightness`, `dead_margins_um`, `whitespace_area_um2`,
`whitespace_fraction`, `whitespace_grid`, `largest_empty_regions` and
`empty_region_count` — the `area_eff` checks built on them and the opt-in
`critical_paths` block all describe one merged region: the union of the
**content layers** under `top`. By default that is every layer of the stream
outside the reserved 990-999 annotation range.

That default saturates for a macro that carries a boundary or `areaid`
rectangle over its whole bounding box, or a blanket well/implant layer
(issue #9940): the union equals the bbox, so `utilization` reads `1.0`, no
empty region exists, and every AREA-EFF bound passes trivially — a sprawled
block and a tight one report the same numbers. `--content-layers` names the
layers that union is taken over instead, per process:

```
klt economy macro.gds \
    --content-layers 65/20,65/44,66/20,67/20,68/20,69/20,70/20,71/20 \
    --area-eff-min-utilization 0.4 --format json
```

**The measurement frame does not change.** `bbox_um`/`bbox_area_um2` stay
the full top-cell bounding box over every layer, so a boundary on a layer
that is left out of the content still defines the footprint, and
`whitespace_area_um2` remains `bbox_area_um2 - drawn_area_um2` over that
frame. A 10 x 10 µm boundary on 81/2 around an inset 6 x 6 µm rectangle on
68/20 reads `utilization` `1.0` by default and `0.36` with `--content-layers
68/20` (one 64 µm² empty region, failing a 0.5 utilization floor).

Rules:

- Entries are `layer/datatype` pairs of non-negative integers joined by
  commas; surrounding whitespace, repeated entries and order are tolerated
  (the selection is normalized: sorted and de-duplicated).
- A malformed entry, a reserved annotation layer (990-999, which never
  enters a drawn-area figure) or an empty list is a usage error (exit `2`).
- A named layer the stream does not define is **not** an error: it
  contributes no geometry and is listed under `content_layers.missing`, so
  one selection can be reused across blocks that do not all draw every
  layer.

`content_layers` echoes what was counted:

| Field | Type | Description |
| --- | --- | --- |
| `source` | string | `"default"` (flag omitted) or `"explicit"`. |
| `layers` | array\<string\> | The normalized selection as sorted `"layer/datatype"` strings; with `source` `"default"`, every non-annotation layer the stream defines. |
| `missing` | array\<string\> | Selected layers the stream does not define (always `[]` when `source` is `"default"`). |
| `digest` | string | `sha256:`-prefixed SHA-256 of the version tag `klt-economy-content-layers/1` followed by one `layer/datatype` line per `layers` entry. It depends on the normalized set alone: equivalent spellings (any order, repeats, or the default spelling of the same set) give the same digest and a different selection gives a different one, so a digest recorded next to an AREA-EFF verdict pins the layers it was measured on. |

`provenance.input.content_hash` is untouched: it stays the SHA-256 of the
source stream, never of the selection.

What `--content-layers` does **not** change: `cells[]` keeps its own
annotation-excluded, all-layer selection (each entry measures a library
cell's local geometry, not the top-level union), and `row_utilization`,
`budget`, `reference`, `attribution` (with its gap drawn coverage),
`device_classes`, `leases`, `cell_footprint` and `footprint_utilization`
are instance-, deck- or bbox-based and read no content layers.

## Determinism

Areas are computed via `klayout.db` `Region` boolean/merge operations over
the input's own geometry; the same input always produces the same output
(deterministic engine, no RNG). `cells` is sorted by name;
`largest_empty_regions` by descending `area_um2`; `rows[]` within
`row_utilization` by ascending `bbox_um.bottom`; `content_layers.layers` by
`(layer, datatype)`; `footprint_utilization.placements[]` by hierarchy
(each level by cell name, then position), whatever the selector order;
`critical_paths` spans and edges along each axis, and its contributors by
footprint position (left, bottom, right, top, then name).

## Text format

The default `text` format prints a summary, the largest empty regions,
`row_utilization`/`budget`/`leases`/`reference`/`area_eff` (when present),
`footprint_utilization` and `critical_paths` (when present), and a per-cell
utilization table.
It is intended for human eyes and its exact layout is **not** part of the
contract — parse the JSON instead.

```
$ klt economy blocks/sky130-bandgap/output/bandgap_core_routed.gds
file: blocks/sky130-bandgap/output/bandgap_core_routed.gds
top: bandgap_core_routed
dbu_um: 0.001
bbox_um: (-10, -10) - (318.2, 215.44)  328.2 x 225.44  (73989.408 um2 / 0.073989 mm2)
aspect_ratio: 1.455819730305181
content_layers: default 1/0, 3/0, ...
utilization: 0.3805
bbox_tightness: 1.0000
dead_margins_um: left=41.025 right=41.025 bottom=37.573 top=0.000
whitespace: 45836.388 um2 (0.6195 fraction)
empty_regions: showing 10 of 298
  (-8, -8) - (316.2, 213.44)  area=26087.115 um2  fill=0.363
  ...

cell                                drawn_area_um2  bbox_area_um2  utilization
----------------------------------  --------------  -------------  -----------
bjt_array                                   35.710         47.878       0.7459
...
```

With `--device-classes`, a `device_classes:` line and the partition as a
table (`class`, `area_um2`, `pct_of_bbox`) with a `total` row follow the
summary, after any attribution section:

```
device_classes: source=classes.json sums_to_total=True residual=0.000 um2

class      area_um2  pct_of_bbox
---------  --------  -----------
mos          20.000         0.62
resistor     40.000         1.25
capacitor   100.000         3.12
tap          20.000         0.62
routing     104.000         3.25
spacing    2916.000        91.12
total      3200.000       100.00
```

## Exit codes and errors

| Exit code | Meaning |
| --------- | ------- |
| `0`       | Success — report written to stdout. |
| `1`       | The file is missing, unreadable, not a recognisable layout, `--top` names a cell absent from the stream, the layout has more than one top cell and `--top` was not given, the layout has no cells, the resolved top cell has no geometry at all, `--grid-cols`/`--grid-rows`/`--max-empty-regions` is not positive, or the `--leases` file is missing, malformed or holds a lease that cannot be resolved (see "Named-clearance leases"). A *failing* lease is not an error: it is a recorded verdict with exit `0`. With `--footprint-boundary`/`--footprint-select`: a selector matches no placement, or a boundary edge is not finite, lies beyond the 32-bit database coordinate range, or rounds to a rectangle narrower than one database unit (see "Footprint utilization block"). With `--device-classes`: `--deck` names no registered extraction deck, or the `--device-class-map` file is unreadable, not a JSON object, or misses or malforms a field. |
| `2`       | Usage error — from argparse (missing argument, bad `--format` value), or detected by the command itself: `--flatten-wrappers` without `--attribute`, `--footprint-boundary` without `--footprint-select` or the reverse, a blank `--footprint-select`, a `--footprint-boundary` that is not four numbers or has no positive area, `--device-classes` with neither or both of `--deck`/`--device-class-map`, `--deck`/`--device-class-map` without `--device-classes`, or a malformed `--content-layers` entry (not a `layer/datatype` pair of non-negative integers), a reserved annotation layer (990-999) or an empty list named there. |

Per [`docs/json-contract.md`](../json-contract.md#exit-codes)'s additive
contract, a future release may still add a code above `2`; a consumer
should gate on the payload's own fields rather than assume the codes above
are exhaustive forever.

On error, a concise message is written to **stderr** and nothing is written
to stdout. No Python traceback is printed.

- `--format text` (default): a plain-text line prefixed `klt economy:`.
- `--format json`: the documented JSON error envelope (see
  [`docs/json-contract.md`](../json-contract.md)):

  ```json
  { "schema_version": 1, "error": { "command": "economy", "message": "file not found: missing.gds" } }
  ```
