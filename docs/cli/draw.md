# `klt draw`

Write a GDSII/OASIS stream **verbatim** from a JSON description of polygons and
labels on explicit `(layer, datatype)` pairs. `klt draw` is the deliberately
dumb write-side counterpart to the read-side verbs (`layers`/`stats`/`cells`/
`drc`/…): it has **no** PDK awareness and does **no** rule checking. That is the
point — unlike [`klt gen`](gen.md), which validates generator params against the
resolved PDK's minimums and refuses out-of-range values, `klt draw` will happily
place a rule-violating shape, so a DRC flow's *negative* case — a known-bad
fixture that must come back flagged with specific rule ids — can be produced
with `klt` alone (see [issue #230](https://github.com/2AMLogic/klayout-tools/issues/230)).

Useful well beyond DRC fixtures: minimal reproducers for a suspected deck bug,
layer-map sanity checks, and the negative fixtures a deck's own test suite
wants.

```
klt draw --params <path-or-inline> [--cell-name <name>] [-o/--output <path>]
                                   [--format text|json]
```

- `--params` — the shape/label description, either a path to a JSON file or an
  inline JSON object (e.g. `--params '{"shapes": [{"layer": [66, 20],
  "rect_um": [0, 0, 0.1, 2.0]}]}'`). A value that resolves to an existing file
  path is read as a file; otherwise it is parsed as inline JSON. **Required** —
  unlike `klt gen`, there is no useful default request (an empty layout is never
  what the caller wants).
- `--cell-name` — name for the written top cell (default: `TOP`).
- `-o`/`--output` — output GDS/OASIS path (default: `<cell_name>.gds`, written
  to the current directory). Format (`.gds`/`.oas`) is inferred from the
  extension, matching `klt render`/`klt gen`. The containing directory must
  already exist.
- `--format` — `text` (default, a human-readable summary) or `json`.

The command runs fully headless via `klayout.db` — no GUI, no Qt — so it is safe
in CI.

## `params` schema

```json
{
  "dbu_um": 0.001,
  "shapes": [
    { "layer": [66, 20], "name": "poly.drawing", "rect_um": [0, 0, 0.1, 2.0] },
    { "layer": [65, 20], "polygon_um": [[0, 0], [1.0, 0], [1.0, 1.0], [0, 1.0]] }
  ],
  "labels": [
    { "layer": [66, 20], "text": "IN", "at_um": [0.05, 1.0] }
  ]
}
```

- `dbu_um` (number, optional, default `0.001`) — the database unit in microns.
  Every coordinate below is given in microns and converted to integer database
  units by rounding to the nearest `dbu_um`. For GDS2 output (a `.gds*` name, or
  a name KLayout cannot resolve, which falls back to GDS2) an explicit `dbu_um`
  must be encodable in both fields of the GDS2 `UNITS` record, one in microns
  and one in metres. The request fails before writing if either field would
  underflow to zero or overflow its exponent or mantissa. Mantissa overflow
  can occur at or near powers of 16 even within the exponent range.
  For OASIS output (`.oas` or
  `.oas.gz`), the computed resolution `1 / dbu_um` must be finite and at
  least `1e-6` database units per micron. At that floor, one database unit
  represents one metre. A lower resolution produces an unreadable stream,
  and an infinite resolution reads back as a zero unit. An explicit
  `dbu_um` that produces either result fails validation before writing.
- `shapes` (array, **required, non-empty**) — an empty or missing `shapes` is an
  error; `klt draw` will not write an empty layout. Exception: with `base_gds`
  set, `shapes` may be empty if `erase_um` is non-empty (see
  ["Refining an existing layout"](#refining-an-existing-layout)).
- `labels` (array, optional) — text labels.
- `base_gds`, `base_cell`, `keep_hierarchy`, `erase_um` (optional) — start
  from an existing stream. See
  ["Refining an existing layout"](#refining-an-existing-layout).
- **Coordinate range.** KLayout stores a coordinate as a signed 32-bit
  database unit, so every coordinate (`rect_um`, `polygon_um`,
  `array.pitch_um`, `at_um`, `erase_um[].rect_um`) must round to a value from
  `-2147483648` to `2147483647` at the request's `dbu_um` — the base's, when
  `base_gds` is set. A coordinate outside that range is an application error
  (exit 1) naming the field, raised before any geometry is built. The bound is
  on the rounded value, and a tiny `dbu_um` reaches it as surely as a large
  coordinate: at the default unit the last accepted values are `2147483.647`
  and `-2147483.648` microns, and a `dbu_um` of `1e-30` refuses an ordinary
  `1` micron. Non-finite coordinates are refused the same way. OASIS output
  is also held to the stricter [coordinate span](#oasis-coordinate-span).

Unrecognised keys are **rejected**, with one reserved escape hatch for
annotations — see ["Unrecognised keys"](#unrecognised-keys) below.

### Shape entry

- `layer` (**required**) — a `[layer, datatype]` pair of non-negative integers.
  Not validated against any PDK layer map — an arbitrary pair writes
  successfully (a layer-map sanity check is one of the intended uses).
- `name` (string, optional) — a layer name stamped as the stream's `LayerInfo`
  for that pair. If several shapes share a pair, the last non-null `name` wins.
- **Exactly one** geometry key:
  - `rect_um`: `[x0, y0, x1, y1]` in microns. Corners are **normalised**, so a
    reversed `[1, 1, 0, 0]` produces the same box as `[0, 0, 1, 1]` rather than
    an empty one.
  - `polygon_um`: a list of at least three `[x, y]` points in microns.
- `array` (object, optional) — steps the shape's geometry into a regular grid
  of instances instead of drawing it once, so a via/contact farm on a uniform
  pitch does not need one JSON shape entry per cut:

  ```json
  { "layer": [41, 0],
    "rect_um": [7.0, 1.5, 7.26, 1.76],
    "array": { "pitch_um": [0.86, 0.86], "count": [71, 71] } }
  ```

  - `pitch_um` (**required**) — `[dx, dy]` step between adjacent instances, in
    microns.
  - `count` (**required**) — `[nx, ny]` number of *instances* per axis (not
    gaps), each a positive integer. `[1, 1]` is equivalent to omitting `array`
    entirely — output is unchanged.
  - **Limit:** `nx * ny` may be at most **1,000,000** placements per array.
    The limit is inclusive, so exactly 1,000,000 is accepted. It applies to
    each `array` on its own, to rectangles and polygons alike, at any pitch:
    every placement is written as its own shape, so the cost follows the
    count and not the area covered. A larger array is an application error
    naming `shape[i].array.count` (exit 1). Every array is checked before any
    geometry is drawn, so nothing is written and an existing file at the
    output path is left as it was.
  - A zero `pitch_um` component is allowed. The placements along that axis
    are then coincident, and each one is still written and counted.
  - Instance `(i, j)` is placed at `unit_geometry + (i * pitch_x, j *
    pitch_y)`, computed in **integer database units after the unit shape (and
    the pitch) are snapped to `dbu_um`** — not by accumulating
    `origin_um + i * pitch_um` in floating point before conversion — so every
    instance lands exactly on pitch, by construction, regardless of whether
    `pitch_um` is exactly representable in binary float.
  - Every instance must stay inside the [coordinate range](#params-schema):
    the request is an application error (exit 1) naming `shape[i].array` if an
    instance offset, or the geometry it places, would round outside it on
    either axis. Nothing is written. KLayout would otherwise wrap such an
    instance silently — `rect_um: [2000000, 0, 2100000, 1]` with
    `pitch_um: [100000, 2]` and `count: [3, 1]` used to write its third
    instance at `x = -2094967.296`.
  - The response's `shape_count` and the matching `layers[].shapes` entry
    count every expanded instance (`count: [71, 71]` contributes 5041), not 1
    per `shapes` array entry — see "Response" below.
  - Out of scope for this key: a `bounds_um` ("fill this window") alternative
    to `count`, and cell/instancing (`AREF`) — an array of shapes only, no
    hierarchy.

### Label entry

- `layer` (**required**) — a `[layer, datatype]` pair, as above.
- `text` (string, **required**) — the label string.
- `at_um` (**required**) — an `[x, y]` anchor point in microns.

### OASIS coordinate span

For OASIS output, the x and y spans of a cell must each fit within
**2,147,483,647 database units** after rounding. Measure each span from the
smallest to the largest coordinate, including zero, all shape edges, label
anchors and array copies. For a path kept from `base_gds`, include its
centerline points too, since a negative end extension leaves an end point
outside the path's edges. In a preserved hierarchy the check uses each cell's
local coordinates and includes child placement origins. This conservative
bound keeps dimensions and relative offsets representable by KLayout. If
an entry exceeds it, draw names the entry and exits before writing the file.
GDS2 accepts coordinates from −2,147,483,648 through +2,147,483,647 dbu.

## Refining an existing layout

Use `base_gds` to patch an existing layout. For example, this request trims a
window out of the seed and draws a replacement rectangle.

```json
{
  "base_gds": "seed.gds",
  "base_cell": "TOP",
  "erase_um": [
    { "rect_um": [1.0, -1.0, 3.0, 2.0], "layer": [66, 20] }
  ],
  "shapes": [
    { "layer": [66, 20], "rect_um": [1.0, 0.0, 3.0, 0.15] }
  ]
}
```

- `base_gds` (string) — path to the GDS/OASIS to start from. A missing or
  unreadable file is an application error (exit 1). To rewrite the file in
  place, set `-o` to the same path as `base_gds`. The output contains the
  selected cell tree and the requested edits.
- `base_cell` (string, optional) — the cell of the base to use. Default: the
  base's sole top cell (an error if there are several). It is the *input* cell;
  `--cell-name` still names the *output* top cell.
- `keep_hierarchy` (boolean, optional, default `false`) — by default the
  selected cell tree is flattened into the output top cell. Set this to
  `true` to preserve child cells and their instances. New `shapes` and
  `labels` go directly into the output top cell. With `true`, omit
  `erase_um` or pass `[]`. A non-empty erase list is an application error
  (exit 1, with `error.command` and `error.message` on stderr in JSON mode).
- `erase_um` (array, optional) — windows removed from the base **before**
  `shapes`/`labels` are added. Each entry takes only `rect_um` (`[x0, y0, x1,
  y1]` in microns, corners normalised like a shape's `rect_um`) and an optional
  `layer` (`[layer, datatype]`); without `layer` the window applies to every
  layer. Unknown keys inside an entry are rejected like everywhere else.
- An erase window takes a **tighter range** than an ordinary coordinate,
  because it is subtracted with a region boolean: each rounded edge must lie
  from `-2147483647` to `2147483646` and each axis may span at most
  `2147483647` database units. A window outside those bounds is an application
  error (exit 1) naming `erase_um[i].rect_um` (and the offending `[k]` for an
  edge) before anything is erased. Every window is checked before the first is
  applied. Without this check a window ending on `2147483.647` at the default
  unit never finished.

Semantics:

- Erase windows operate on the flattened base, including geometry copied
  from child instances.
- **Polygons are clipped, not dropped.** A shape only partly inside a window is
  replaced by its boolean difference with the window; a shape that merely
  touches the window edge is left untouched. Shapes outside every window are
  copied unchanged.
- **Labels** whose anchor lies inside (or on the edge of) a window on an erased
  layer are removed.
- **dbu.** The base's database unit is used. `dbu_um`, if also given, must
  equal it, otherwise it is an error.
- **Empty `shapes`.** Erase-only is valid when `base_gds` is set and `erase_um`
  is non-empty; with neither `shapes` nor `erase_um`, or without `base_gds`,
  an empty request is still an error.
- `base_cell`, `erase_um`, and `keep_hierarchy` require `base_gds`.
- A stream stores no layer names, so layers read from the base report
  `"name": null` unless a later `shapes[]` entry names them.

To place a regular fill pattern relative to an existing polygon, compute the
sub-grid that fits inside its boundary and keep-out regions, then emit a
`shapes[].array` entry for each rectangular run of grid positions. See
[Shape entry](#shape-entry) for the pitch and count syntax.

## Unrecognised keys

**A key that is not documented above is an application error (exit 1) naming the
offending key — except a key beginning with an underscore (`_`), which is
reserved for caller annotations and is always accepted and ignored.**

This is a promise in both directions, at *every* level of the request — the
top-level request object, `params`, `options`, each `shapes[]` entry, each
`labels[]` entry, each `erase_um[]` entry, and a shape's `array` object all enforce their own key list:

| Key | Behavior |
| --- | -------- |
| A documented key | Read as documented. |
| `_`-prefixed (`_purpose`, `_rule`, `_expected_rules`, …) | Accepted and **ignored**. Reserved forever — no future version of `klt draw` will give an underscore-prefixed key meaning, so an annotation can never collide with a real key. |
| Anything else | **Rejected**: exit 1 with an error naming the unknown key(s) and listing the allowed set for that object. Nothing is written. |

Rejecting is what makes a typo in a *real* key visible. `{"rect_nm": [...]}`
(or `count` misspelled `counts` inside `array`) is far more likely to be a
mistake than an intentional annotation, and silently dropping it would produce a
successfully-written stream missing the geometry the caller asked for. The same
posture is already applied to [`klt gen-compose`](gen-compose.md)'s
`request.pdk`.

The `_` prefix exists because JSON has no comment syntax, and the fixtures
`klt draw` is built to produce are exactly the ones that most need a comment: a
known-bad DRC negative control whose dimensions are *deliberately* illegal. A
reviewer opening such a file must be able to tell which rule each shape is meant
to trip, and that "cleaning up" a dimension would silently turn the fixture legal
and the negative control into a no-op. Annotate it in place:

```json
{
  "_purpose": "negative control: must come back flagged by sky130 poly.width.1",
  "_expected_rules": ["poly.width.1"],
  "shapes": [
    {
      "layer": [66, 20],
      "name": "poly.drawing",
      "rect_um": [0, 0, 0.1, 2.0],
      "_rule": "poly.width.1 — 0.1 um is below the 0.15 um minimum, on purpose"
    }
  ]
}
```

Errors are reported per object, e.g.:

```
shape[0] has unknown key(s): rect_nm -- allowed: array, layer, name, polygon_um, rect_um (keys beginning with '_' are reserved for caller annotations and ignored)
```

This policy applies to `klt draw` only. Other request-JSON verbs document (or
do not yet document) their own; do not infer this one from them, or theirs from
this one.

## Response

`--format json` emits the documented envelope
([`docs/json-contract.md`](../json-contract.md)):

```json
{
  "schema_version": 1,
  "generator": "draw",
  "gds_path": "bad.gds",
  "cell_name": "TOP",
  "dbu_um": 0.001,
  "shape_count": 1,
  "label_count": 0,
  "layers": [
    { "layer": 66, "datatype": 20, "name": "poly.drawing", "shapes": 1 }
  ],
  "bbox_um": { "x0": 0.0, "y0": 0.0, "x1": 0.1, "y1": 2.0 },
  "warnings": [
    "written verbatim by `klt draw`: no PDK awareness and no rule checking were applied; this cell is not guaranteed to be design-legal"
  ]
}
```

- `generator` — always the literal string `"draw"`. Present so this response
  can be fed unmodified into [`klt gen-compose`](gen-compose.md)'s
  `blocks[].generator_report` — that command hard-requires a `generator`
  field and otherwise reads only `cell_name`/`gds_path`/`bbox_um` (already
  present here) and `ports[]` (absent from `draw`'s output, which
  `gen-compose` already defaults to `[]`).
- `shape_count` counts non-text shapes in the output top cell, including base
  shapes and every expanded `shapes[].array` element. For example,
  `array.count: [71, 71]` contributes 5041. With the default flattening, the
  count includes shapes copied from child instances. With `keep_hierarchy:
  true`, shapes inside child cells are excluded.
- `layers` gives the same top-cell shape counts per `(layer, datatype)` pair,
  in first-seen order, with the resolved `name` (or `null`). A layer used
  only by child cells is omitted when the hierarchy is preserved.
- `bbox_um` is the top cell's bounding box in microns, including its child
  instances, or `null` for an empty bounding box.
- `base_gds`, `base_cell`, `erased_shape_count`, `erased_label_count` — present
  **only** when `params.base_gds` was given: the base path, the base cell
  actually used, and how many shapes were clipped/removed and labels removed
  by `erase_um` windows. Additive; `schema_version` is unchanged.
- `warnings` — always carries the loud not-design-legal marker, so a caller can
  never mistake a `draw` output for a rule-checked, PDK-legal cell.

## Exit codes

| Code | Meaning |
| ---- | ------- |
| `0`  | The stream was written; the success payload is on stdout. |
| `1`  | Application error: invalid/missing `--params`, a malformed shape/label, a coordinate outside the [signed 32-bit database-unit range](#params-schema) (or an erase window outside the range its region boolean supports), an [unrecognised key](#unrecognised-keys), empty `shapes`, an `array.count` above the [per-array placement limit](#shape-entry), an unreadable `base_gds`, a `dbu_um` the GDS2 `UNITS` record cannot encode or OASIS cannot resolve, a cell exceeding the OASIS coordinate span, a nonexistent output directory, or a write failure. Documented error envelope on stderr. |
| `2`  | Usage error (bad `--format` value) — from argparse. |

Per [`docs/json-contract.md`](../json-contract.md#exit-codes)'s additive
contract, a future release may still add a code above `2`; a consumer
should gate on the payload's own fields rather than assume the codes above
are exhaustive forever.

## Example: a DRC negative fixture

Draw a poly bar 0.1 µm wide — narrower than sky130's `poly.width.1` minimum of
0.15 µm — then confirm the deck flags it:

```bash
klt draw --params '{"shapes": [{"layer": [66, 20], "name": "poly.drawing", "rect_um": [0, 0, 0.1, 2.0]}]}' -o bad.gds
klt drc bad.gds --deck sky130 --format json   # -> status "violations", poly.width.1, exit 3
```

This is the missing write-side half of the read/write pair the toolchain
otherwise has: the one thing that proves a DRC flow is honest is now something
`klt` itself can produce.

## Example: an array of via cuts

A 71x71 via farm on a 0.86 um pitch, as one shape entry instead of 5041:

```bash
klt draw --params '{"shapes": [{"layer": [41, 0], "rect_um": [7.0, 1.5, 7.26, 1.76], "array": {"pitch_um": [0.86, 0.86], "count": [71, 71]}}]}' -o vias.gds --format json
# -> "shape_count": 5041, "layers": [{"layer": 41, "datatype": 0, "name": null, "shapes": 5041}]
```

See [issue #553](https://github.com/2AMLogic/klayout-tools/issues/553) for the
motivating real-world fixture (17134 shape entries / 1.4 MB of JSON for a small
cell of via/contact arrays) that `array` was added to compress.

## Example: erase a window, then add a patch

Trim poly out of a window of a generated cell and bridge it with a thin bar:

```bash
klt draw --params '{"base_gds": "seed.gds", "erase_um": [{"rect_um": [1, -1, 3, 2], "layer": [66, 20]}], "shapes": [{"layer": [66, 20], "rect_um": [1, 0, 3, 0.15]}]}' -o refined.gds --format json
# -> "erased_shape_count": <shapes clipped or removed in the window>
```
