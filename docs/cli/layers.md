# `klt layers`

Enumerate the layers of a GDSII or OASIS layout stream.

```
klt layers <file> [--top <cell>] [--flattened] [--include-text] [--deck <name>] [--lyp <table.lyp>] [--format text|json]
```

- `<file>` — path to a GDSII (`.gds`) or OASIS (`.oas`) file. KLayout
  auto-detects the stream format on read; the extension is not authoritative.
- `--top` — top cell to report on when the stream has more than one; omit to
  report shape counts summed across every top cell (today's default,
  unchanged). When given, `shapes` is restricted to that cell's own
  hierarchy — itself plus every cell it calls, directly or indirectly — not
  the whole stream. A named cell absent from the stream exits `1` with a
  clean error. Also selects the flattening root for `--flattened` (see
  below).
- `--flattened` — opt-in (default off; omitting it leaves the report
  byte-identical to before this flag existed). Additionally reports, per
  layer, the *instantiated* layout content: `flattened_shapes` (every
  physical placement of a shape on this layer, hierarchy- and
  transform-flattened), `bbox_um` (the union of every placement's
  transformed physical extents), and `contributors` (every cell definition
  that owns at least one reached shape, with an instance-weighted count).
  See "Semantics and guarantees" below.
- `--include-text` — opt-in, requires `--flattened`. Additionally reports,
  per layer, `text_count` (flattened text-label occurrence count) and
  `texts` (the distinct text strings that occur, each with its own
  flattened occurrence count).
- `--deck` — opt-in. A built-in deck name (`sky130`, `gf180mcu`, `sg13g2`,
  `sg13cmos5l`) whose layer-name table fills each entry's `name` where the
  stream carries none (a name the stream does carry is never overridden), and
  adds a top-level `deck` object `{"name", "content_hash"}` — the same
  `sha256:` hash `klt deck rules` reports — pinning the table used. An unknown
  deck exits `1` through the standard error envelope. Omitting `--deck` leaves
  the report byte-identical. Layers absent from the deck's table keep
  `name: null`. Purely additive — `schema_version` stays `1`. The `sky130`
  table names the latch-up / ESD area markers (`areaid.sf` 81/6, `areaid.sl`
  81/7, `areaid.sr` 81/8, `areaid.ld` 81/14, `areaid.ed` 81/19; issue #10385),
  so the report shows which layers are present. An OASIS file can declare
  a layer with `shapes: 0`. Check the shape count and geometry to locate a
  drawn marker. No curated sky130 DRC rule reads these five layers. Cannot
  be combined with `--lyp`.
- `--lyp` — opt-in. A path to a KLayout layer-properties file (`.lyp`, the
  kind of palette `klt render --lyp` draws with). Its entries fill each
  entry's `name` where the stream carries none (a name the stream does carry
  is never overridden), and a top-level `lyp` object `{"file", "content_hash"}`
  pins the table used: the path as given, and `sha256:` of the file's bytes.
  KLayout's own reader parses the file, so what names a layer here is exactly
  what `klt render --lyp` loads; see "Semantics and guarantees" for which
  entries supply a name. A missing, unreadable or malformed file exits `1`
  through the standard error envelope. Omitting `--lyp` leaves the report
  unchanged. Cannot be combined with `--deck` (exit `1`). Purely additive —
  `schema_version` stays `1`.
- `--format` — `text` (default, a human-readable aligned table) or `json`.

The command runs fully headless via KLayout's batch database API
(`klayout.db`) — no GUI, no Qt — and is safe to run in CI. `--lyp` reads the
palette through KLayout's headless `LayoutView` (`klayout.lay`), as
`klt render` does.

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
  "dbu_um": 0.001,
  "layer_count": 3,
  "layers": [
    { "layer": 1,  "datatype": 0,  "name": "metal1", "shapes": 2, "annotation": false },
    { "layer": 5,  "datatype": 0,  "name": "empty",  "shapes": 0, "annotation": false },
    { "layer": 66, "datatype": 20, "name": null,     "shapes": 3, "annotation": false },
    { "layer": 994, "datatype": 0, "name": null,     "shapes": 1, "annotation": true }
  ]
}
```

With `--flattened --include-text`, each `layers[]` entry gains five more
fields (purely additive — `schema_version` stays `1`):

```json
{
  "layer": 1, "datatype": 0, "name": "metal1", "shapes": 2, "annotation": false,
  "flattened_shapes": 16,
  "bbox_um": { "left": 0.0, "bottom": 0.0, "right": 0.36, "top": 0.11, "width": 0.36, "height": 0.11 },
  "contributors": [ { "cell": "CHILD", "shapes": 16 } ],
  "text_count": 8,
  "texts": [ { "text": "PIN", "count": 8 } ]
}
```

With `--lyp`, each entry the palette names gains that name and the report
gains a top-level `lyp` object (purely additive — `schema_version` stays
`1`); here for the two-entry table shown under "Semantics and guarantees":

```json
{
  "schema_version": 1,
  "file": "made-up.gds",
  "dbu_um": 0.001,
  "layer_count": 2,
  "layers": [
    { "layer": 10, "datatype": 0, "name": "gate.drawing", "shapes": 1, "annotation": false },
    { "layer": 30, "datatype": 0, "name": "wire1.drawing", "shapes": 1, "annotation": false }
  ],
  "lyp": { "file": "made-up.lyp", "content_hash": "sha256:4cc8ca9c7a9358f5389e4c05d5ca3b9633fc5ac21124fe7b9d64dfc3381e22b7" }
}
```

### Top-level fields

| Field            | Type            | Description                                                        |
| ---------------- | --------------- | ------------------------------------------------------------------ |
| `schema_version` | integer         | Version of this command's JSON shape (starts at `1`; per-command). |
| `file`           | string          | The input path exactly as provided on the command line.            |
| `dbu_um`         | number (float)  | Database unit in micrometres (e.g. `0.001` = 1 nm).                |
| `layer_count`    | integer         | Number of entries in `layers` (i.e. `len(layers)`).                |
| `layers`         | array\<object\> | One entry per layer in the stream's layer table (see below).       |
| `deck`           | object          | *(`--deck` only)* `{"name": str, "content_hash": str \| null}` of the deck whose table filled `name`. |
| `lyp`            | object          | *(`--lyp` only)* `{"file": str, "content_hash": str}` of the layer-properties file whose entries filled `name`; `file` is the path as given, `content_hash` is `sha256:<hex>` of its bytes. |

### `layers[]` entries

| Field      | Type             | Description                                                                 |
| ---------- | ---------------- | --------------------------------------------------------------------------- |
| `layer`    | integer          | Layer number.                                                               |
| `datatype` | integer          | Datatype number.                                                            |
| `name`     | string \| null   | Layer name carried in the stream, or `null` for unnamed layers.             |
| `shapes`   | integer          | Shape count summed across all cell **definitions** (see semantics below).   |
| `annotation` | boolean        | `true` when `(layer, datatype)` falls in the reserved annotation range (see below). |
| `flattened_shapes` | integer   | *(`--flattened` only)* Every physical placement of a shape on this layer, hierarchy- and transform-flattened. |
| `bbox_um`  | object           | *(`--flattened` only)* Physical bounding box of every flattened shape on this layer, in micrometres — see "Semantics and guarantees". |
| `contributors` | array\<object\> | *(`--flattened` only)* `[{"cell": str, "shapes": int}, ...]`, every cell definition that owns at least one reached shape, instance-weighted, sorted by `cell`. |
| `text_count` | integer        | *(`--include-text` only)* Total flattened text-label occurrences on this layer. |
| `texts`    | array\<object\>  | *(`--include-text` only)* `[{"text": str, "count": int}, ...]`, distinct strings with their flattened occurrence counts, sorted by `text`. |

### Semantics and guarantees

- **Sort order.** `layers` is sorted by `(layer, datatype)` ascending, so
  output is deterministic across runs and platforms.
- **Shape counts are per-cell-definition.** Each shape is counted once where it
  is *defined*. Shapes are **not** multiplied by how many times their cell is
  instantiated. Instance-flattened shape/text census data is a separate,
  opt-in concern — see `--flattened`/`--include-text` below. Area-based
  statistics remain a separate command (`klt stats`).
- **`--top` scopes the summation, not just which cells are "checked."**
  Without `--top`, counts are summed over every cell in the stream (today's
  default, unchanged). With `--top <cell>`, counts are summed only over
  `<cell>`'s own hierarchy — itself plus every cell it calls, directly or
  indirectly — so a library stream with several unrelated top cells reports
  one cell's own shape usage, not the whole library's. This also selects the
  flattening root when `--flattened` is given (see below).
- **`--flattened` reports instantiated layout content, not library
  complexity.** `flattened_shapes`, `bbox_um`, and `contributors` are
  computed by walking every physical placement of a shape on each layer via
  KLayout's hierarchy- and transform-aware recursive shape iterator
  (`Cell.begin_shapes_rec`) — a cell drawn once but instantiated `N` times
  with a shape on a layer contributes `N` to that layer's `flattened_shapes`
  and to that cell's own entry in `contributors`. `bbox_um` is the union of
  every placement's transformed extents (rotation, mirroring, displacement,
  and array placement all applied); it uses the same all-zero-box convention
  as `klt stats`' `bbox_um` when a layer has no flattened shapes.
  `contributors` is sorted by `cell` name for deterministic output. Without
  `--top`, the flattening root is every top cell in the stream (so the
  reported counts sum the whole library's actual instantiated content); with
  `--top <cell>`, it is just that cell's own sub-hierarchy. Omitting
  `--flattened` leaves the report byte-identical to before this flag
  existed — every new field is additive and opt-in.
- **`--include-text` reports flattened text occurrences, gated behind its own
  flag.** `text_count` and `texts` require `--flattened` (an error otherwise)
  and are only computed when `--include-text` is also given, since collecting
  per-string census data is extra work callers who only want geometry counts
  should not pay for. `texts` is sorted by `text` for deterministic output.
- **Empty layers.** A layer present in the stream's layer table but carrying no
  shapes is still listed, with `shapes: 0`. (Note: plain GDSII does not persist
  empty layers on write, so they typically appear only in OASIS inputs.)
- **Names.** OASIS supports named layers; plain GDSII typically does not, so
  `name` is usually `null` for GDSII inputs. An empty layer name is normalised
  to `null` (never an empty string).
- **`--deck` and `--lyp` name unnamed layers from one table.** Either option
  fills `name` only where the stream carries none: a name the stream itself
  carries always wins, and a layer the table does not name keeps `name: null`.
  The two are mutually exclusive, since a report pins exactly one table.
- **`--lyp` names a layer from every palette entry whose source is that exact
  `layer/datatype`.** KLayout's own reader parses the file (the same
  `LayoutView.load_layer_props()` call `klt render --lyp` makes), so the
  nesting KLayout itself writes and a hand-edited file behave identically. In
  particular:

  - An entry inside a group, and an entry with `<visible>false</visible>`,
    still names its layer: the palette names the layer whether or not it is
    drawn. A group's own `*/*@*` header names nothing.
  - A **wildcard** source (`*/*@1`, `10/*@1`, `*/0@1`) and a **layer-name**
    source (`li1.drawing@1`) name nothing: only an exact `layer/datatype`
    does. The source's cellview index is ignored (`10/0@1` and `10/0@2` both
    name `(10, 0)`), and the name is used verbatim.
  - An entry with an **empty** name supplies nothing.
  - When **several entries** name the same `layer/datatype`, the first
    non-empty name in file order wins (top to bottom, a group's members
    standing where the group does).

  For example, this two-entry table names `(10, 0)` `gate.drawing` and —
  though hidden — `(30, 0)` `wire1.drawing`:

  ```xml
  <?xml version="1.0" encoding="utf-8"?>
  <layer-properties>
   <properties>
    <fill-color>#ff0000</fill-color>
    <visible>true</visible>
    <name>gate.drawing</name>
    <source>10/0@1</source>
   </properties>
   <properties>
    <fill-color>#0000ff</fill-color>
    <visible>false</visible>
    <name>wire1.drawing</name>
    <source>30/0@1</source>
   </properties>
  </layer-properties>
  ```

  The `lyp` block's `content_hash` lets a consumer check that the table a
  report was named from is the table it holds, the way `deck.content_hash`
  does for `--deck`.
- **Reserved annotation layers.** `annotation` is `true` when the layer
  number falls in **990-999 (any datatype)**, the range reserved for
  floorplan reservations, out-of-scope regions, and black-box sub-cell
  placeholders — see [`docs/cli/drc.md`](drc.md) → "Reserved annotation
  layer" for the full rationale and cross-check (`(994, 0)` is the documented
  single canonical pair when one value is wanted; the same reservation
  applies to `klt drc`, `klt extract`, `klt stats`, and this command). This
  lets a reader distinguish "this is a floorplan reservation" from "this is
  unrecognised real geometry" without opening the source that generated the
  GDS. `annotation` reflects only the `(layer, datatype)` pair — it says
  nothing about whether the layer actually carries shapes (`shapes` may be
  `0` for a declared-but-empty annotation layer, same as any other layer).

## Text format

The default `text` format prints the file metadata followed by an aligned
table. It is intended for human eyes and its exact layout is **not** part of
the contract — parse the JSON instead.

```
$ klt layers design.oas
file: design.oas
dbu_um: 0.001
layers: 3

layer  datatype  name    shapes  annotation
-----  --------  ------  ------  ----------
    1         0  metal1       2  -
    5         0  empty        0  -
   66        20  -            3  -
```

Unnamed layers render as `-` in the table (and as `null` in JSON). A layer
whose `annotation` field is `true` renders as `yes` in the table.

With `--deck` or `--lyp`, a `deck:` or `lyp:` line naming the table and its
content hash follows the `layers:` count, and the table's names fill the
`name` column:

```
$ klt layers made-up.gds --lyp made-up.lyp
file: made-up.gds
dbu_um: 0.001
layers: 2
lyp: made-up.lyp (sha256:4cc8ca9c7a9358f5389e4c05d5ca3b9633fc5ac21124fe7b9d64dfc3381e22b7)

layer  datatype  name           shapes  annotation
-----  --------  -------------  ------  ----------
   10         0  gate.drawing        1           -
   30         0  wire1.drawing       1           -
```

With `--flattened` (and `--include-text`), the table gains extra columns for
the new fields; `contributors`/`texts` render as comma-separated
`name:count` pairs, and `bbox_um` as `(left, bottom) - (right, top)`:

```
$ klt layers hier.gds --flattened --include-text
file: hier.gds
dbu_um: 0.001
layers: 1

layer  datatype  name  shapes  annotation  flattened_shapes  bbox_um                contributors  text_count  texts
-----  --------  ----  ------  ----------  ----------------  ---------------------  ------------  ----------  -----
    1         0  -          2           -                16  (0, 0) - (0.36, 0.11)  CHILD:16               8  PIN:8
```

## Exit codes and errors

| Exit code | Meaning                                                              |
| --------- | ------------------------------------------------------------------- |
| `0`       | Success — report written to stdout.                                 |
| `1`       | The file is missing, unreadable, not a recognisable layout, `--top` names a cell absent from the stream, `--include-text` is given without `--flattened`, or `--lyp` names a file that is missing, unreadable or not a layer-properties file KLayout can parse, or is given together with `--deck`. |
| `2`       | Usage error (missing argument, bad `--format` value) — from argparse.|

Per [`docs/json-contract.md`](../json-contract.md#exit-codes)'s additive
contract, a future release may still add a code above `2`; a consumer
should gate on the payload's own fields rather than assume the codes above
are exhaustive forever.

On error, a concise message is written to **stderr** and nothing is written to
stdout. No Python traceback is printed.

- `--format text` (default): a plain-text line prefixed `klt layers:`.
- `--format json`: the documented JSON error envelope (see
  [`docs/json-contract.md`](../json-contract.md)):

  ```json
  { "schema_version": 1, "error": { "command": "layers", "message": "file not found: missing.gds" } }
  ```
