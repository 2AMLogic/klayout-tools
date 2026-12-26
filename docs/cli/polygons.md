# `klt polygons`

Report the merged polygons of a GDSII or OASIS layout layer as coordinates:
each polygon as a hull plus its holes, in micrometres.

```
klt polygons <file> [--top <cell>] [--layer <L/D>]... [--region <x0,y0,x1,y1>]
             [--max-polygons <N>] [--max-vertices <N>] [--format text|json]
```

`klt stats` reduces a layer's merged geometry to one number, `merged_area_um2`;
`klt inspect` lists the drawn, unmerged records. This verb returns the
polygons behind the number -- the same flattened, boolean-merged geometry
`klt stats` measures -- so a caller can build targets, obstacles or a mesh
from a layout without importing `klayout.db` and repeating the merge rule
(issue #11108). It is the read side of `klt draw`'s `polygon_um`.

- `<file>` — path to a GDSII (`.gds`) or OASIS (`.oas`) file. KLayout
  auto-detects the stream format on read; the extension is not authoritative.
- `--top <cell>` — the top cell whose hierarchy is reported when the stream
  has more than one; omit it to require exactly one top cell.
- `--layer <L/D>` — report only this layer/datatype, e.g. `68/20` (repeatable).
  Default: every layer that has merged geometry. A layer the stream does not
  carry exits `1`; one it carries without geometry is reported with an empty
  list.
- `--region <x0,y0,x1,y1>` — cut the geometry to this micrometre window, e.g.
  `0,0,10,10`, in the top cell's frame. The inline JSON spelling every
  `--region` flag accepts, `'[0, 0, 10, 10]'`, is taken too. A polygon that
  crosses an edge is cut at the edge.
- `--max-polygons <N>` — cap on the polygons returned per layer, the smallest
  in sort order; the counts stay exact. Default `10000`; `0` keeps every
  polygon.
- `--max-vertices <N>` — leave out any polygon with more than this many
  vertices (hull plus holes); the counts and the area stay exact. Default
  `10000`; `0` keeps every polygon.
- `--format` — `text` (default, a human-readable rendering) or `json`.

The command is read-only and runs fully headless via KLayout's batch database
API (`klayout.db`) — no GUI, no Qt — and is safe to run in CI.

```bash
klt polygons device.gds --layer 68/20 --layer 68/44 --format json
klt polygons chip.gds --top CHIP --layer 67/20 --format json
klt polygons chip.gds --layer 68/20 --region 0,0,50,50 --format json
```

## Which layers, and in what frame

Exactly one cell is the frame: `--top`, else the stream's sole top cell. A
stream with no top cell, or several and no `--top`, exits `1` — the same
wording `klt clip` uses. Every shape of that cell's hierarchy lands in the
cell's frame: each instance transform is composed down the hierarchy and every
array element is expanded, exactly as `klt stats` and `klt layers --flattened`
do.

Each layer is the **union** of that geometry: overlapping shapes count once,
and shapes that touch join. Text labels carry no area and are ignored. With
`--layer` given, exactly those layers are reported, in `(layer, datatype)`
order, each one entry — an explicitly requested layer with no area geometry
under the top cell is reported with `polygon_count: 0` and an empty
`polygons`. Without `--layer`, only layers that have merged geometry are
reported.

## JSON schema (the contract)

**JSON is the API.** Human-readable text output is a courtesy; the JSON schema
below is the stable contract. Per the project's rules, **breaking (renaming,
removing, or retyping) a field is a breaking change**. New fields may be added
without breaking the contract, so consumers should ignore unknown fields. See
[`docs/json-contract.md`](../json-contract.md) for the envelope shared across
all `klt` commands (`schema_version`, error shape, exit codes), and
[`polygons-response.schema.json`](../schemas/polygons-response.schema.json) for
the machine-readable form.

```json
{
  "schema_version": 1,
  "file": "device.gds",
  "dbu_um": 0.001,
  "top_cell": "DEVICE",
  "region_um": null,
  "max_polygons": 10000,
  "max_vertices": 10000,
  "truncated": false,
  "layers": [
    { "layer": 68, "datatype": 20, "merged_area_um2": 1.75, "polygon_count": 1, "vertex_count": 8,
      "polygons": [
        { "hull_um": [[0.0, 0.0], [0.0, 1.0], [0.5, 1.0], [0.5, 1.5], [1.5, 1.5], [1.5, 0.5], [1.0, 0.5], [1.0, 0.0]],
          "holes_um": [] }
      ] },
    { "layer": 68, "datatype": 44, "merged_area_um2": 8.0, "polygon_count": 1, "vertex_count": 8,
      "polygons": [
        { "hull_um": [[0.0, 0.0], [0.0, 3.0], [3.0, 3.0], [3.0, 0.0]],
          "holes_um": [[[1.0, 1.0], [2.0, 1.0], [2.0, 2.0], [1.0, 2.0]]] }
      ] }
  ]
}
```

The first layer is two overlapping 1 x 1 um squares, one at the origin and one
at (0.5, 0.5) um, drawn as two records and reported as one polygon. The second
is a 3 x 3 um square with a 1 x 1 um hole.

### Top-level fields

| Field           | Type                | Description                                                                       |
| --------------- | ------------------- | --------------------------------------------------------------------------------- |
| `schema_version`| integer             | Version of this command's JSON shape (starts at `1`; per-command).                |
| `file`          | string              | The input path exactly as provided on the command line.                           |
| `dbu_um`        | number (float)      | Database unit in micrometres (e.g. `0.001` = 1 nm).                               |
| `top_cell`      | string              | Name of the cell whose hierarchy and frame were reported.                         |
| `region_um`     | array\<number\> \| null | The `--region` `[left, bottom, right, top]` in micrometres, as given; `null` without one. |
| `max_polygons`  | integer             | The `--max-polygons` cap in effect (`0` = none).                                  |
| `max_vertices`  | integer             | The `--max-vertices` cap in effect (`0` = none).                                  |
| `truncated`     | boolean             | `true` when any layer's `polygons` holds fewer polygons than its `polygon_count`. |
| `layers`        | array\<object\>     | One entry per reported layer, sorted — see below.                                 |

### `layers[]` entries

| Field              | Type            | Description                                                                          |
| ------------------ | --------------- | ------------------------------------------------------------------------------------ |
| `layer`            | integer         | Layer number.                                                                       |
| `datatype`         | integer         | Datatype number.                                                                    |
| `merged_area_um2`  | number (float)  | Area of the merged geometry, hulls minus holes, before any cap.                      |
| `polygon_count`    | integer         | Merged polygons on the layer, before any cap.                                        |
| `vertex_count`     | integer         | Vertices across every merged polygon, hulls plus holes, before any cap.              |
| `polygons`         | array\<object\> | At most `max_polygons` entries, the smallest in sort order — see below.              |

### `polygons[]` entries

| Field      | Type                        | Description                                                                     |
| ---------- | --------------------------- | ------------------------------------------------------------------------------- |
| `hull_um`  | array\<array\<number\>\>    | `[[x, y], ...]` of the polygon's outline, in micrometres.                       |
| `holes_um` | array\<array\<array\>\>     | One `[[x, y], ...]` loop per hole, in micrometres; `[]` for a solid polygon.     |

A loop lists each vertex once; the closing vertex is not repeated. A loop has
at least three vertices.

### Semantics and guarantees

- **The merge rule is `klt stats`'.** Each layer is `klayout.db`'s
  `Region(top.begin_shapes_rec(layer)).merged()`, the region `merged_area_um2`
  is measured on, so the two verbs cannot disagree. Boxes, paths and polygons
  merge together; texts are ignored.
- **The area rule is hull minus holes.** The area enclosed by a polygon's
  `hull_um` minus the area of each loop in `holes_um`, summed over
  `polygons[]`, equals `merged_area_um2` whenever nothing was left out.
  Without `--region` that is exactly `klt stats`' per-layer `merged_area_um2`.
- **Corner-touching shapes are one polygon.** Two shapes that share only a
  corner merge into one polygon whose hull passes through that corner twice,
  so a hull is not always a simple ring. The area rule still holds, and a
  consumer that fills hulls and subtracts holes needs no special case. This is
  KLayout's default merge, pinned here deliberately; `klt stats` counts the
  same one polygon.
- **Sort order.** `layers` is sorted by `(layer, datatype)`; within a layer,
  `polygons` by `(left, bottom, right, top)` of the polygon's box, then by
  their vertex lists; within a polygon, `holes_um` by its vertex lists. Two
  runs therefore give byte-identical JSON whatever order the stream stores its
  records in, and a GDSII and an OASIS copy of one layout give the same
  `layers`.
- **Loop form.** Every loop starts at its lexicographically smallest vertex
  (smallest x, then smallest y); a hull that visits that vertex twice starts
  on the rotation whose vertex list is smallest. A hull runs **clockwise** and
  each hole **counter-clockwise**, in a frame where y is up: the signed area
  `1/2 * sum(x[i] * y[i+1] - x[i+1] * y[i])` over a hull (wrapping around) is
  negative, over a hole positive.
- **Coordinates are database units times `dbu_um`.** Every `x` and `y` is an
  integer of the layout's grid scaled by `dbu_um`, so a consumer rounds
  `value / dbu_um` back to the grid without loss.
- **`--region` clips, it does not select.** The merged geometry is intersected
  with the window, so a polygon crossing an edge comes back cut at the edge
  and no returned vertex lies outside the window. A window that opens a hole
  makes it disappear: a ring cut through its hole is one polygon with no hole,
  so `polygon_count` and hole counts can differ between a clipped and an
  unclipped report, and `merged_area_um2` is the area of the clipped geometry.
  A cut through a diagonal edge lands on the database-unit grid. The window is
  rounded to the layout's database unit, as every `klt` `--region` is; a valid
  window that matches nothing gives empty lists, unlike `klt clip`, which
  refuses to write an empty stream.
- **Bounded by default.** Each layer's `polygons` holds at most
  `max_polygons` polygons — the smallest in sort order — and leaves out every
  polygon with more than `max_vertices` vertices, while `polygon_count`,
  `vertex_count` and `merged_area_um2` always report the full figures;
  `truncated` is `true` when a layer's `polygons` is shorter than its
  `polygon_count`. A left-out polygon is whole, not cut: narrow the layer
  with `--region` or raise the cap to get it. The `max_polygons` cap bounds
  the walk's memory as well as the response — not its time.
- **Not reported.** Drawn, unmerged records (`klt inspect`), layer names and
  thicknesses, and net names or connectivity (`klt extract`, `klt
  components`).

## Text format

The default `text` format prints the selectors and one aligned table with a
row per layer. It is intended for human eyes and its exact layout is **not**
part of the contract — parse the JSON instead.

```
$ klt polygons device.gds
file: device.gds
top: DEVICE
dbu_um: 0.001

layer  datatype  merged_area_um2  polygons  vertices  returned
-----  --------  ---------------  --------  --------  --------
   68        20             1.75         1         8         1
   68        44              8.0         1         8         1
```

With `--region` a `region_um: (left,bottom)-(right,top)` line follows
`dbu_um`. A capped report carries the line `(output truncated at
--max-polygons N / --max-vertices M; see JSON counts)` after the table.

## Exit codes and errors

| Exit code | Meaning                                                              |
| --------- | --------------------------------------------------------------------- |
| `0`       | Success — report written to stdout.                                   |
| `1`       | The file is missing, unreadable or not a recognisable layout; the stream has no top cell or more than one and no `--top` was given; `--top` names no cell; a `--layer` is malformed or not carried by the stream; `--region` is malformed, has no area in micrometres, or rounds to zero width or height at the layout's database unit; `--max-polygons` or `--max-vertices` is negative. |
| `2`       | Usage error (missing argument, a non-integer `--max-polygons`, bad `--format` value) — from argparse. |

Per [`docs/json-contract.md`](../json-contract.md#exit-codes)'s additive
contract, a future release may still add a code above `2`; a consumer should
gate on the payload's own fields rather than assume the codes above are
exhaustive forever.

On error, a concise message is written to **stderr** and nothing is written
to stdout. No Python traceback is printed.

KLayout's own reader warnings about an unusual stream are written to file
descriptor 1 as it reads. This verb forwards them to **stderr**, so under
`--format json` stdout is exactly the one JSON document whatever the stream.

- `--format text` (default): a plain-text line prefixed `klt polygons:`.
- `--format json`: the documented JSON error envelope (see
  [`docs/json-contract.md`](../json-contract.md)):

  ```json
  { "schema_version": 1, "error": { "command": "polygons", "message": "layer 68/99 not found in 'device.gds'" } }
  ```

## Related verbs

- [`klt stats`](stats.md) — the totals over the same merged geometry
  (`merged_area_um2`, counts), without the polygons.
- [`klt inspect`](inspect.md) — the drawn, unmerged records with their boxes,
  labels and instance transforms.
- [`klt clip`](clip.md) — writes a window out as its own stream instead of
  listing its polygons.
- [`klt draw`](draw.md) — the write side: a `polygon_um` vertex list becomes a
  shape in a new stream.
