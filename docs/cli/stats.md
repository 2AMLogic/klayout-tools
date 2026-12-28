# `klt stats`

Report bounding box, drawn area, density, and polygon/vertex counts of a
GDSII or OASIS layout stream, in total and optionally per layer.

```
klt stats <file> [--per-layer] [--geometry-digest] [--top <cell>] [--density-window <um>]
          [--window-layer L/D ...] [--format text|json]
```

- `<file>` — path to a GDSII (`.gds`) or OASIS (`.oas`) file. KLayout
  auto-detects the stream format on read; the extension is not authoritative.
- `--per-layer` — also report the same statistics broken down per layer.
  Without this flag, only the `total` figures are computed (`layers` is
  `null`).
- `--geometry-digest` — also compute `geometry_digest` (a sha256 of the
  stream's decoded geometry). Off by default: it re-reads and walks the whole
  layout (~2.5x the runtime of the rest of the report on large flat layouts),
  so the field is `null` unless this flag is given.
- `--top` — top cell to report on when the stream has more than one
  (required in that case; optional otherwise), matching `klt extract --top`.
  When given, **both** `bbox_um` and every area/polygon/vertex count
  (`total` and, with `--per-layer`, each `layers[]` entry) are scoped to that
  cell's own hierarchy — itself plus every cell it calls, directly or
  indirectly — not the whole stream. A named cell absent from the stream
  exits `1` with a clean error.
- `--density-window <um>` — also report per-layer drawn-area fraction over
  square windows of this size tiled over the top-cell bbox (see
  "Windowed density" below). Adds the `density_windows` block (`null`
  otherwise). A size `<= 0` (or below one database unit) exits `1`, as does a
  grid of more than 10,000 windows per layer.
- `--window-layer L/D` — repeatable; restrict `--density-window` to these
  layer/datatype pairs. Default: every non-annotation layer with geometry.
- `--format` — `text` (default, a human-readable summary) or `json`.

The command runs fully headless via KLayout's batch database API
(`klayout.db`) — no GUI, no Qt — and is safe to run in CI.

## Determinism

For a given input and set of flags, the layout measurements are deterministic.

- Area and vertex counts are accumulated in database units as exact Python
  `int` arithmetic, then converted to micrometres with a single final
  multiplication — results never depend on shape iteration order or
  floating-point summation order.
- `layers[]` (when `--per-layer` is given) is sorted by `(layer, datatype)`
  ascending, matching `klt layers`.

## JSON schema (the contract)

**JSON is the API.** Human-readable text output is a courtesy; the JSON schema
below is the stable contract. Per the project's rules, **breaking (renaming,
removing, or retyping) a field is a breaking change**. New fields may be added
without breaking the contract, so consumers should ignore unknown fields. See
[`docs/json-contract.md`](../json-contract.md) for the envelope shared across
all `klt` commands (`schema_version`, error shape, exit codes).

```json
{
  "schema_version": 1,
  "file": "design.gds",
  "provenance": {
    "klt_version": "0.10.1.dev23+g624babdba2ec.dirty",
    "klt_git_commit": "624babdba2ec7b9a5291cdcc529a584738e256c0",
    "klt_reinstall_spec": null,
    "klayout_version": "0.30.13",
    "pdk": null,
    "deck": null,
    "input": {
      "role": "layout",
      "content_hash": "sha256:e1de3947668da26cc3c58742e548b76b72591f116ed94e5bf8a0a8a3ff743259"
    }
  },
  "dbu_um": 0.001,
  "top_cell": "TOP",
  "geometry_digest": "sha256:d3d5d5e8d70eec7829f978842083218f06e2e00aa0f2dc93045cab78a56a55f7",
  "bbox_um": {
    "left": 0.0,
    "bottom": 0.0,
    "right": 3.0,
    "top": 3.0,
    "width": 3.0,
    "height": 3.0
  },
  "total": {
    "area_um2": 2.125,
    "density": 0.2361111111111111,
    "merged_area_um2": 2.125,
    "merged_density": 0.2361111111111111,
    "polygon_count": 3,
    "vertex_count": 11,
    "flattened_polygon_count": 3,
    "flattened_vertex_count": 11
  },
  "layers": null,
  "density_windows": null
}
```

With `--per-layer`, `layers` is a list instead of `null`:

```json
"layers": [
  {
    "layer": 1,
    "datatype": 0,
    "name": "metal1",
    "area_um2": 2.0,
    "density": 0.2222222222222222,
    "merged_area_um2": 2.0,
    "merged_density": 0.2222222222222222,
    "polygon_count": 2,
    "vertex_count": 8,
    "flattened_polygon_count": 2,
    "flattened_vertex_count": 8,
    "annotation": false
  },
  {
    "layer": 2,
    "datatype": 0,
    "name": null,
    "area_um2": 0.125,
    "density": 0.013888888888888888,
    "merged_area_um2": 0.125,
    "merged_density": 0.013888888888888888,
    "polygon_count": 1,
    "vertex_count": 3,
    "flattened_polygon_count": 1,
    "flattened_vertex_count": 3,
    "annotation": false
  }
]
```

### Top-level fields

| Field            | Type                    | Description                                                                  |
| ---------------- | ----------------------- | ----------------------------------------------------------------------------- |
| `schema_version` | integer                 | Version of this command's JSON shape (starts at `1`; per-command).          |
| `file`           | string                  | The input path exactly as provided on the command line.                     |
| `provenance`     | object                  | Identifies the input bytes, the `klt` build, and the KLayout Python module version. Earlier version-1 reports may omit this block. See the [shared provenance contract](../json-contract.md#shared-provenance-block). |
| `dbu_um`         | number (float)          | Database unit in micrometres (e.g. `0.001` = 1 nm).                         |
| `top_cell`       | string \| null          | Name of the layout's single top cell, or `null` if the layout has no cells. |
| `geometry_digest`| string \| null          | `"sha256:<64 hex>"` digest of the stream's **decoded geometry** when `--geometry-digest` is given; `null` otherwise, or if it cannot be computed. See "Geometry digest" below. |
| `bbox_um`        | object                  | The top cell's bounding box (hierarchy-inclusive), in micrometres. See below. |
| `total`          | object                  | Aggregate area/density/polygon/vertex figures across all layers. See below. |
| `layers`         | array\<object\> \| null | Per-layer breakdown; `null` unless `--per-layer` was given.                 |
| `density_windows`| object \| null          | Windowed per-layer density; `null` unless `--density-window` was given. See below. |

### `bbox_um`

| Field    | Type           | Description                                  |
| -------- | -------------- | --------------------------------------------- |
| `left`   | number (float) | Left edge, in micrometres.                    |
| `bottom` | number (float) | Bottom edge, in micrometres.                  |
| `right`  | number (float) | Right edge, in micrometres.                   |
| `top`    | number (float) | Top edge, in micrometres.                     |
| `width`  | number (float) | `right - left`, in micrometres.               |
| `height` | number (float) | `top - bottom`, in micrometres.               |

All zero if the layout has no cells.

### `total` and `layers[]` entries

| Field           | Type             | Description                                                          |
| --------------- | ---------------- | ---------------------------------------------------------------------- |
| `layer`         | integer          | *(`layers[]` only)* Layer number.                                    |
| `datatype`      | integer          | *(`layers[]` only)* Datatype number.                                 |
| `name`          | string \| null   | *(`layers[]` only)* Layer name, or `null` for unnamed layers.        |
| `area_um2`      | number (float)   | Drawn area in square micrometres (see semantics below).              |
| `density`       | number (float)   | `area_um2 / bbox_um area`; `0.0` if the bounding box has zero area.  |
| `merged_area_um2` | number (float) | Area of the flattened, boolean-merged (unioned) geometry — overlaps counted once. Never exceeds `area_um2`. |
| `merged_density`  | number (float) | `merged_area_um2 / bbox_um area`; `0.0` if the bounding box has zero area. |
| `polygon_count` | integer          | Number of area-bearing shapes (boxes, polygons, paths), per cell definition. |
| `vertex_count`  | integer          | Total vertex count across those shapes, per cell definition.         |
| `flattened_polygon_count` | integer | Instance-resolved polygon count — like `polygon_count`, but weighted by instance multiplicity (see below). |
| `flattened_vertex_count`  | integer | Instance-resolved vertex count — like `vertex_count`, but weighted by instance multiplicity (see below). |
| `annotation`    | boolean          | *(`layers[]` only)* `true` when `(layer, datatype)` falls in the reserved annotation range (see below). |

### Semantics and guarantees

- **Single top cell required.** `klt stats` reports a single bounding-box
  reference frame shared by `total` and every `layers[]` entry, taken from
  the layout's one top cell. A layout with more than one top cell is
  ambiguous and raises an error (exit code `1`) unless `--top` names which
  one to report on. A layout with zero cells reports `top_cell: null` and an
  all-zero `bbox_um`.
- **Bounding box is hierarchy-inclusive.** `bbox_um` covers the top cell and
  everything instantiated beneath it, not just shapes drawn directly in the
  top cell.
- **`area_um2` is weighted by instance multiplicity (issue #1105).** A leaf
  cell's shapes are counted once for every time it is reached by walking
  instances from the reporting scope's own root — once for a plain
  placement, N times for an N-copy `CellInstArray` (`na * nb`), and
  compounding through nested arrays — so `density` reflects the layout's
  actual drawn occupancy rather than undercounting an array-instanced
  macro's contribution. Without `--top`, this is summed over every cell in
  the stream (today's default, unchanged). With `--top <cell>`, it is
  summed only over `<cell>`'s own hierarchy — itself plus every cell it
  calls, directly or indirectly — so the total stays consistent with
  `bbox_um`'s own scope rather than a bbox scoped to one cell sitting next
  to totals still summed across the whole library.
- **`polygon_count`/`vertex_count` stay per-cell-definition**, exactly like
  `klt layers`' shape counts: each shape is counted once where it is
  *defined* — **not** multiplied by how many times its cell is instantiated.
  This is deliberately different from `area_um2` above: instance-weighting
  shape *counts* is out of scope for #1105, which targets the
  area/density numerator specifically.
- **`flattened_polygon_count`/`flattened_vertex_count` are instance-resolved
  (issue #2366).** They report the same underlying shapes as
  `polygon_count`/`vertex_count`, but weighted by instance multiplicity
  exactly like `area_um2` above — once for a plain placement, N times for an
  N-copy `CellInstArray`, compounding through nested arrays. Use these
  fields when you need a tool-measured shape/vertex count that reflects the
  layout's actual drawn geometry on hierarchical designs (e.g. asserting a
  multi-finger device array draws exactly `m` gate polygons across repeated
  child-cell instances) without pre-flattening the layout yourself. This is
  the same convention `klt layers --flattened`'s `flattened_shapes` field
  uses for shape counts — see [`docs/cli/layers.md`](layers.md) — extended
  here to also cover vertex counts. These are additive fields; the existing
  `polygon_count`/`vertex_count` fields and their per-cell-definition
  convention above are unchanged.
- **Raw vs. merged area (issue #3107).** `area_um2` is the instance-weighted
  *sum* of individual shape areas; overlapping geometry is double-counted
  (two met1 boxes `(0,0)-(3,2)` and `(1,0)-(3,1)` give `area_um2: 8.0`).
  `merged_area_um2` is the area of the flattened union of the layer's
  geometry under the reporting scope (`6.0` for the same pair). Use the
  merged fields for density semantics. Merged area is computed in database
  units and converted with one final multiplication, so it is deterministic.
  `total.merged_area_um2` sums the per-layer merged areas (no cross-layer
  union), so `total` equals the sum of `layers[]`. For non-overlapping
  geometry — including N-copy `CellInstArray` placements — raw and merged
  agree. Only boxes, polygons and paths contribute; texts are ignored. The
  polygons behind `merged_area_um2`, as vertex lists, are
  [`klt polygons`](polygons.md).
- **`polygon_count` counts area-bearing shapes only** — boxes, polygons, and
  paths. Text labels (and other non-area shape kinds) are excluded, since
  they carry no drawn area or meaningful vertex count.
- **Names.** OASIS supports named layers; plain GDSII typically does not, so
  `name` is usually `null` for GDSII inputs, matching `klt layers`.
- **Reserved annotation layers.** `annotation` is `true` when the layer
  number falls in **990-999 (any datatype)**, the range reserved for
  floorplan reservations, out-of-scope regions, and black-box sub-cell
  placeholders — see [`docs/cli/drc.md`](drc.md) → "Reserved annotation
  layer" for the full rationale and cross-check (`(994, 0)` is the documented
  single canonical pair when one value is wanted; the same reservation
  applies to `klt drc`, `klt extract`, `klt layers`, and this command),
  matching `klt layers`.

## Geometry digest

`geometry_digest` is a `"sha256:<64 lowercase hex>"` digest of the stream's
**decoded geometry**: the database unit, every cell sorted by name, and within
each cell every shape (keyed by layer/datatype) and every child-cell instance,
each rendered canonically and then sorted. Container metadata that says nothing
about the geometry is **never** read — the GDS/OASIS write timestamp, record
order within a cell, cell-table indices, and the stream format itself.

Every successful JSON report records the SHA-256 of the entire GDSII or
OASIS file in `provenance.input.content_hash`, with or without
`--geometry-digest`. Compare it with `sha256sum <file>` after adding the
`sha256:` prefix. Changing only a GDS write timestamp changes this byte hash.
The requested `geometry_digest` stays the same for that pair and changes when
the decoded geometry changes. See the [stream-stability contract](../json-contract.md#stream-stability-contract-layout-stream-bytes-are-not-stable-across-klt-versions).

Default text output reads the layout once, directly from the supplied path.
JSON output and `--geometry-digest` use a private copy so the measurements
and requested hashes describe the same bytes. These modes accept regular
files and FIFOs and require temporary space for one copy of the input stream.
If a publisher switches a symlink to another layout and then rolls it back,
all three values still describe the captured bytes. The report's `file` field
keeps the path you supplied. If the path is missing or refers to a different
file at the end of the read, the command exits `1` with a
`layout changed while it was being read` error. For regular files, the same
check covers size, modification time and change time. With a pipe, as in
`cat box.gds | klt stats /dev/stdin --format json`, stats reads through EOF
once and computes the report from the captured bytes.

The digest covers the **whole stream** and is never scoped by `--top`, unlike
the area/density/count figures. Two runs over the same file with different
`--top` values report the same `geometry_digest`. It is `null` unless
`--geometry-digest` is given (or the digest cannot be computed). This is also
the value [`klt gen-compose`](gen-compose.md) records per composed block as
`blocks[].source_digest` for the same stream — run this command on a composed
input to recompute and re-verify it (a raw-byte `sha256sum` never matches).

### Producing a signoff regeneration hash (issue #5551)

This is the value
[`klt signoff --attest 2 --hash-kind geometry`](signoff.md) is graded against,
and `klt stats` is its supported producer. Run it on the **regenerated**
stream:

```bash
# CI regenerates the layout into a scratch dir, then attests the committed one.
python gen.py -o /tmp/scratch/top.gds
klt signoff --attest 2 --input layout/top.gds -o evidence/item2.json \
    --generator "python gen.py -o layout/top.gds" \
    --hash-kind geometry \
    --regenerated-hash "$(klt stats --geometry-digest --format json /tmp/scratch/top.gds \
                          | jq -r .geometry_digest)"
```

> **`klt diff`'s `canonical_hash` is a different digest.** It is also
> geometry-level and also normalizes away timestamps, but it is a separate
> implementation with a separate value (and no `sha256:` prefix). Substituting
> it into `--regenerated-hash --hash-kind geometry` grades `stale_artifact` —
> see [`docs/cli/diff.md`](diff.md).

## Windowed density

With `--density-window <um>`, `density_windows` is:

```json
{
  "window_um": 5.0,
  "window_count": 4,
  "layers": [
    {
      "layer": 1, "datatype": 0,
      "windows": [
        {"ix": 0, "iy": 0,
         "bbox_um": {"left": 0.0, "bottom": 0.0, "right": 5.0, "top": 5.0,
                     "width": 5.0, "height": 5.0},
         "area_um2": 25.0, "fraction": 1.0}
      ],
      "summary": {"min": 0.0, "max": 1.0, "mean": 0.5,
                  "min_window": {"ix": 1, "iy": 0},
                  "max_window": {"ix": 0, "iy": 0}}
    }
  ]
}
```

- Windows are squares starting at the top-cell bbox left/bottom. Windows on
  the right/top edge are **clipped** to the bbox and their `fraction` is
  judged against the clipped area. `window_count` is windows per layer.
- `fraction` is the drawn area of the **merged** geometry inside the window
  divided by the (clipped) window area, so overlaps count once. Texts are
  excluded. Annotation layers (990-999) are skipped unless named explicitly
  via `--window-layer`.
- `layers[]` is sorted by `(layer, datatype)`; `windows` by `(iy, ix)`;
  `summary` ties resolve to the first window in that order.
- A layout with an empty/zero-area bbox yields `window_count: 0` and no layers.

## Text format

The default `text` format prints a summary followed by an aligned per-layer
table when `--per-layer` is given. It is intended for human eyes and its
exact layout is **not** part of the contract — parse the JSON instead.

```
$ klt stats design.gds --per-layer --geometry-digest
file: design.gds
dbu_um: 0.001
top_cell: TOP
geometry_digest: sha256:d3d5d5e8d70eec7829f978842083218f06e2e00aa0f2dc93045cab78a56a55f7
bbox_um: (0.0, 0.0) - (3.0, 3.0)  3.0 x 3.0
area_um2: 2.125
density: 0.2361111111111111
polygons: 3
vertices: 11

layer  datatype  name  area_um2  density              polygons  vertices  annotation
-----  --------  ----  --------  -------------------  --------  --------  ----------
    1         0  -          2.0  0.2222222222222222          2         8  -
    2         0  -        0.125  0.013888888888888888        1         3  -
```

A layer whose `annotation` field is `true` renders as `yes` in the table.

## Exit codes and errors

| Exit code | Meaning                                                              |
| --------- | ------------------------------------------------------------------- |
| `0`       | Success — report written to stdout.                                 |
| `1`       | The input is missing, unreadable, or has an unrecognised layout format. JSON and geometry-digest reports also fail if the input is an unsupported file type, cannot be copied to temporary storage, or changes during the read. Other errors include an absent `--top` cell and a multi-top layout that needs `--top`. |
| `2`       | Usage error (missing argument, bad `--format` value) — from argparse.|

Per [`docs/json-contract.md`](../json-contract.md#exit-codes)'s additive
contract, a future release may still add a code above `2`; a consumer
should gate on the payload's own fields rather than assume the codes above
are exhaustive forever.

On error, a concise message is written to **stderr** and nothing is written to
stdout. No Python traceback is printed.

- `--format text` (default): a plain-text line prefixed `klt stats:`.
- `--format json`: the documented JSON error envelope (see
  [`docs/json-contract.md`](../json-contract.md)):

  ```json
  { "schema_version": 1, "error": { "command": "stats", "message": "file not found: missing.gds" } }
  ```
