# `klt inspect`

List the individual records of a GDSII or OASIS layout stream: every shape
with its bounding box, every text label with its position and every instance
with its transform.

```
klt inspect <file> [--top <cell> | --cell <cell>] [--layer <L/D>]... [--window <x0,y0,x1,y1>]
            [--shapes] [--labels] [--instances] [--flattened] [--max-items <N>] [--format text|json]
```

`klt cells`, `klt layers` and `klt stats` report totals over a stream; `klt
diff` compares two. This verb describes one stream record by record, so a
caller can treat a macro's upper-metal geometry as routing obstacles, map its
pin labels to its ports, or read back where a composition placed each cell and
with which reflection -- without hand-rolling a GDSII reader (issue #9529).

- `<file>` — path to a GDSII (`.gds`) or OASIS (`.oas`) file. KLayout
  auto-detects the stream format on read; the extension is not authoritative.
- `--top <cell>` — the top cell to describe when the stream has more than one;
  omit it to require exactly one top cell. Mutually exclusive with `--cell`
  (both given is a usage error, exit `2`).
- `--cell <cell>` — describe this cell, anywhere in the stream (top-level or
  nested), in its own frame instead of the top cell.
- `--layer <L/D>` — keep only shapes and labels on this layer/datatype, e.g.
  `68/20` (repeatable). Instances have no layer and are never filtered by it.
  A layer the stream does not carry anywhere exits `1`.
- `--window <x0,y0,x1,y1>` — keep only records whose bounding box touches
  this micrometre window, e.g. `0,0,10,10`, in the described cell's frame.
  The inline JSON spelling every `--region` flag accepts, `'[0, 0, 10, 10]'`,
  is taken too. Nothing is clipped geometrically.
- `--shapes`, `--labels`, `--instances` — which arrays to report. With none
  given, **all three** are reported. An array that was not selected is
  absent from the report, not empty.
- `--flattened` — report the described cell's whole subtree in the described
  cell's frame, every instance transform composed down the hierarchy and
  every array expanded to one entry per element, instead of the cell's own
  records only.
- `--max-items <N>` — cap on the entries returned per array, the smallest in
  sort order; the `*_count` fields stay exact. Default `10000`; `0` keeps
  every entry.
- `--format` — `text` (default, a human-readable rendering) or `json`.

The command is read-only and runs fully headless via KLayout's batch database
API (`klayout.db`) — no GUI, no Qt — and is safe to run in CI.

## Which cell is described, and in what frame

Exactly one cell is described: `--cell` when given, else `--top`, else the
stream's sole top cell. A stream with no top cell, or several and no
`--top`, exits `1` — the same wording `klt clip` uses.

Without `--flattened` the report holds that cell's **own records** — the
shapes and labels drawn in it, and the instances it places — in the cell's
own coordinates. With `--flattened` it holds every record of the cell's
**subtree**, each carried into the described cell's frame: a shape three
levels down is reported once per placement, where that placement puts it.

```bash
klt inspect macro.gds --shapes --layer 68/20 --layer 69/20 --format json
klt inspect macro.gds --labels --flattened --format json
klt inspect chip.gds --top CHIP --instances --format json
klt inspect macro.gds --cell MACRO --flattened --window 0,0,50,50 --format json
```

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
  "file": "macro.gds",
  "cell": "MACRO",
  "flattened": false,
  "dbu_um": 0.001,
  "layers": null,
  "window_um": null,
  "max_items": 10000,
  "truncated": false,
  "shape_count": 2,
  "shapes": [
    { "layer": 68, "datatype": 20, "bbox_um": { "left": 0.0, "bottom": 0.0, "right": 15.0, "top": 0.14 } },
    { "layer": 68, "datatype": 20, "bbox_um": { "left": 1.0, "bottom": 5.0, "right": 2.0, "top": 6.0 } }
  ],
  "label_count": 1,
  "labels": [
    { "layer": 67, "datatype": 20, "text": "VDD", "x_um": 7.5, "y_um": 0.07 }
  ],
  "instance_count": 2,
  "instances": [
    { "cell": "INV", "origin_um": [20.0, 10.0], "magnification": 1.0, "angle": 90.0,
      "reflect_x": true, "mirror_y": false },
    { "cell": "TAP", "origin_um": [0.0, 30.0], "magnification": 1.0, "angle": 0.0,
      "reflect_x": false, "mirror_y": false,
      "columns": 20, "column_pitch_um": [2.72, 0.0], "rows": 1, "row_pitch_um": [0.0, 0.0] }
  ]
}
```

### Top-level fields

| Field            | Type                | Description                                                                        |
| ---------------- | ------------------- | ---------------------------------------------------------------------------------- |
| `schema_version` | integer             | Version of this command's JSON shape (starts at `1`; per-command).                 |
| `file`           | string              | The input path exactly as provided on the command line.                            |
| `cell`           | string              | Name of the described cell.                                                        |
| `flattened`      | boolean             | Whether the arrays hold the cell's subtree (`true`) or its own records (`false`).   |
| `dbu_um`         | number (float)      | Database unit in micrometres (e.g. `0.001` = 1 nm).                                |
| `layers`         | array\<array\> \| null | `[[layer, datatype], ...]` of the `--layer` filter, sorted; `null` without one.   |
| `window_um`      | array\<number\> \| null | The `--window` `[left, bottom, right, top]` in micrometres; `null` without one.  |
| `max_items`      | integer             | The `--max-items` cap in effect (`0` = none).                                      |
| `truncated`      | boolean             | `true` when any returned array holds fewer entries than its `*_count`.             |
| `shape_count`    | integer             | *(`--shapes` or default)* Matching shape records, before the cap.                  |
| `shapes`         | array\<object\>     | *(`--shapes` or default)* At most `max_items` entries, sorted — see below.         |
| `label_count`    | integer             | *(`--labels` or default)* Matching label records, before the cap.                  |
| `labels`         | array\<object\>     | *(`--labels` or default)* At most `max_items` entries, sorted — see below.         |
| `instance_count` | integer             | *(`--instances` or default)* Matching instance records, before the cap.            |
| `instances`      | array\<object\>     | *(`--instances` or default)* At most `max_items` entries, sorted — see below.      |

### `shapes[]` entries

| Field      | Type   | Description                                                                     |
| ---------- | ------ | ------------------------------------------------------------------------------- |
| `layer`    | integer | Layer number.                                                                  |
| `datatype` | integer | Datatype number.                                                               |
| `bbox_um`  | object | `{ "left", "bottom", "right", "top" }` of the shape in the reported frame, in micrometres. |

A box, a path and a polygon are each one entry. A path's box includes its
width. Vertices are not reported — this verb describes where records are, not
how they are drawn.

### `labels[]` entries

| Field      | Type   | Description                                                              |
| ---------- | ------ | ------------------------------------------------------------------------ |
| `layer`    | integer | Layer number.                                                            |
| `datatype` | integer | Text type (the datatype of a text's layer).                              |
| `text`     | string  | The label's string.                                                      |
| `x_um`     | number  | Anchor position x in the reported frame, in micrometres.                 |
| `y_um`     | number  | Anchor position y in the reported frame, in micrometres.                 |

### `instances[]` entries

| Field             | Type             | Description                                                                                     |
| ----------------- | ---------------- | ----------------------------------------------------------------------------------------------- |
| `cell`            | string           | Name of the placed cell.                                                                       |
| `origin_um`       | array\<number\>  | `[x, y]` of the placed cell's origin in the reported frame, in micrometres.                     |
| `magnification`   | number           | Magnification about the origin; `1.0` when the record carries none.                             |
| `angle`           | number           | Counter-clockwise rotation in degrees, in `[0, 360)`; `0.0` when the record carries none.        |
| `reflect_x`       | boolean          | `true` when the cell is reflected about the x-axis **before** it is rotated (GDSII's STRANS bit). |
| `mirror_y`        | boolean          | Derived: `reflect_x` with `angle` `180.0` — a reflection about the y-axis.                       |
| `columns`         | integer          | *(own records, array only)* Elements along `column_pitch_um`.                                    |
| `column_pitch_um` | array\<number\>  | *(own records, array only)* `[dx, dy]` from one column to the next, in micrometres.              |
| `rows`            | integer          | *(own records, array only)* Elements along `row_pitch_um`.                                       |
| `row_pitch_um`    | array\<number\>  | *(own records, array only)* `[dx, dy]` from one row to the next, in micrometres.                 |

Without `--flattened`, an SREF is one entry and an AREF is one entry carrying
its grid: element `(c, r)` — `c < columns`, `r < rows` — sits at `origin_um +
c * column_pitch_um + r * row_pitch_um`, with the entry's own reflection,
rotation and magnification. With `--flattened` every element of every array is
its own entry and the four grid fields never appear. The two axes are listed
with a one-element axis last, otherwise by pitch vector, so one array reads
the same whether the stream is GDSII or OASIS.

### Semantics and guarantees

- **Transforms are GDSII's.** To carry a point of the placed cell into the
  reported frame: reflect it about the x-axis if `reflect_x`, rotate it by
  `angle` counter-clockwise, multiply by `magnification`, then add
  `origin_um`. `mirror_y` is a convenience, not a second reflection: the
  transforms that mirror about the y-axis are exactly those with `reflect_x:
  true` and `angle: 180.0`, so a consumer that only needs "is this placement
  mirrored at all" reads `reflect_x`; one that needs the axis reads both.
  Under `--flattened` each entry's fields are the *composed* transform from
  that cell to the described cell, so a consumer applying them to the cell's
  own records reproduces the flattened report, to the database-unit rounding
  described below.
- **Sort order.** `shapes` is sorted by `(layer, datatype, left, bottom,
  right, top)`, `labels` by `(layer, datatype, text, x_um, y_um)` and
  `instances` by `(cell, origin_um, magnification, angle, reflect_x,
  mirror_y, grid)`, so output is deterministic whatever order the stream
  stores its records in, and identical for a GDSII and an OASIS copy of one
  layout. Ties are identical records.
- **Coordinates are database units times `dbu_um`.** Under `--flattened` the
  instance transforms are composed in the layout's integer database units,
  exactly as KLayout's own hierarchy iterator composes them, so a record
  under a *magnified* instance is rounded to the database unit — and agrees
  with what `klt layers --flattened` and KLayout's DRC see.
- **A rotation that is not a multiple of 90 degrees reports the rotated
  shape's true box**, not the box of the rotated bounding box, which can be
  larger.
- **`--layer` filters shapes and labels, never instances.** An unknown layer
  is one the stream does not carry anywhere; a layer the stream carries but
  the described cell does not draw on is simply an empty array.
- **`--window` selects by box, it does not clip.** A shape is kept when its
  `bbox_um` is not disjoint from the window — sharing an edge or a corner
  counts — and a shape straddling the window edge is reported whole. A
  label's box is its anchor point. An instance's box is its placed cell's
  bounding box *including the cell's children*, so an instance of a cell with
  no geometry anywhere is never inside a window. The window is rounded to
  the layout's database unit, as every `klt` `--region` is.
- **Bounded by default.** Each array holds at most `max_items` entries — the
  smallest in sort order — while its `*_count` always reports the full number
  of matching records; `truncated` is `true` when any array was cut. The cap
  bounds the walk's memory as well as the response — not its time: every
  record is still visited to count it. Reading a large array into an LLM's
  context is the caller's call: narrow it with `--layer`/`--window`, or lower
  `--max-items`, first.
- **Not reported.** Polygon vertices, shape properties, a label's size and
  orientation, and which cell a flattened record was drawn in. The merged
  polygons of a layer, as vertex lists, are [`klt polygons`](polygons.md).
  Connectivity is out of scope: `klt extract` and `klt components` own that.

## Text format

The default `text` format prints the selectors and counts followed by one
aligned table per reported array. It is intended for human eyes and its exact
layout is **not** part of the contract — parse the JSON instead.

```
$ klt inspect macro.gds --instances
file: macro.gds
cell: MACRO
flattened: no
dbu_um: 0.001
instances: 2

cell  origin_um  magnification  angle  reflect_x  mirror_y  columns  column_pitch_um  rows  row_pitch_um
----  ---------  -------------  -----  ---------  --------  -------  ---------------  ----  ------------
INV   (20, 10)               1     90        yes        no        -  -                   -  -
TAP   (0, 30)                1      0         no        no       20  (2.72, 0)           1  (0, 0)
```

A plain SREF shows `-` in the four grid columns. A capped report carries the
line `(output truncated at --max-items N; see JSON counts)` after its counts.

## Exit codes and errors

| Exit code | Meaning                                                              |
| --------- | --------------------------------------------------------------------- |
| `0`       | Success — report written to stdout.                                   |
| `1`       | The file is missing, unreadable or not a recognisable layout; the stream has no top cell or more than one and no `--top` was given; `--top`/`--cell` names no cell; a `--layer` is malformed or not carried by the stream; `--window` is malformed, has no area in micrometres, rounds to zero width or height at the layout's database unit, or lies outside the layout's coordinate range; `--max-items` is negative. |
| `2`       | Usage error (missing argument, both of `--top`/`--cell`, a non-integer `--max-items`, bad `--format` value) — from argparse. |

Per [`docs/json-contract.md`](../json-contract.md#exit-codes)'s additive
contract, a future release may still add a code above `2`; a consumer should
gate on the payload's own fields rather than assume the codes above are
exhaustive forever.

On error, a concise message is written to **stderr** and nothing is written
to stdout. No Python traceback is printed.

KLayout's own reader warnings about an unusual stream — a `Warning:` line
for, say, an off-grid AREF it splits into subarrays — are written to file
descriptor 1 as it reads. This verb forwards them to **stderr**, so under
`--format json` stdout is exactly the one JSON document whatever the stream.

- `--format text` (default): a plain-text line prefixed `klt inspect:`.
- `--format json`: the documented JSON error envelope (see
  [`docs/json-contract.md`](../json-contract.md)):

  ```json
  { "schema_version": 1, "error": { "command": "inspect", "message": "layer 68/99 not found in 'macro.gds'" } }
  ```

## Related verbs

- [`klt cells`](cells.md) — the hierarchy: per-cell counts, children, parents
  and bounding boxes, without per-record geometry.
- [`klt layers --flattened`](layers.md) — per-layer totals of the instantiated
  content, without per-record geometry.
- [`klt polygons`](polygons.md) — the merged geometry of a layer as
  hull-plus-hole vertex lists, where this verb lists the drawn records' boxes.
- [`klt clip`](clip.md) — writes a window or a cell's subtree out as its own
  stream.
- [`klt cut`](cut.md) — writes a copy of a stream with selected shapes
  removed; `--window` here lists what its `--remove-box` removes.
- [`klt diff`](diff.md) — compares two streams record by record.
