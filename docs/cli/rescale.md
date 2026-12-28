# `klt rescale`

Write a copy of a GDSII or OASIS layout stream with its database unit
rewritten to a coarser whole multiple while preserving its hierarchy.

```
klt rescale <file> --dbu <um> -o <output> [--format text|json]
```

A deck can require one database unit: gf180mcu's native DRC runset emits a
whole-design `DBU` marker unless the layout is at `0.001` µm. No other verb
moves an *existing* stream onto it. `klt gen-compose` picks the composed
unit itself, `klt clip`, `klt cut` and `klt gen` keep the input's or the
PDK's unit and take none, and `klt draw` takes one only for shapes described
in JSON. A stream drawn at `0.0005` could only be brought to `0.001` by
regenerating it (whose generators may have changed geometry) or by editing
GDS records by hand (issue #10340).

```bash
klt rescale composed_0p0005.gds --dbu 0.001 -o composed.gds
klt cells composed.gds                        # dbu_um: 0.001
```

- `<file>` — path to a GDSII (`.gds`) or OASIS (`.oas`) file. KLayout
  auto-detects the stream format on read; the extension is not authoritative.
  A [Magic layout](#magic-input) is refused.
- `--dbu <um>` — **required.** The target database unit in micrometres, e.g.
  `0.001`. It must be a whole-number multiple of the stream's own unit —
  coarser than it, or equal to it — and a unit the output's format
  [can carry](#a-target-the-output-format-cannot-carry).
- `-o`/`--output` — **required.** Output path for the copy. It must differ
  from `<file>`. The command also refuses a hard link, a symbolic link, or
  a differently capitalized name that resolves to the input file. Its name
  selects the output format, GDSII or OASIS; a name that selects
  [Magic output](#magic-output) is refused, and for OASIS every cell must
  fit the [coordinate span OASIS carries](#a-cell-oasis-cannot-carry).
- `--format` — `text` (default, a human-readable summary) or `json`.

## What is divided

Every value the stream stores in database units is divided by one whole
`factor`, the target unit over the stream's own, and the unit itself is
rewritten. A vertex at `100` units of
`0.0005` µm is the same `0.05` µm as `50` units of `0.001` µm.

The stored values are, in **every cell of the stream** — under the first
top cell, under a second one, or in a cell no other cell calls:

- every box corner and polygon vertex, a hole's included;
- every path point, and a path's width and begin/end extensions (GDSII
  `PATHTYPE 4`);
- every text anchor and explicit text size;
- every instance's displacement, and an array's `a`- and `b`-vector.

Nothing else is a database-unit value, so nothing else changes: cell names
and hierarchy, layer numbers, texts' strings, rotations and mirrors,
an instance's magnification and angle, an array's counts and properties all
stay as the input has them.

## What is refused

A rescale that would round a checked value exits `1` with a message naming
the cell, the layer (or the text or instance) and the offending value.

```bash
$ klt rescale odd.gds --dbu 0.001 -o odd_1nm.gds
klt rescale: 'odd.gds' cannot be rescaled onto dbu=0.001: a path on layer 68/20 in cell 'TOP' carries path width 11 dbu, which is not a multiple of the factor 2 -- rescaling would round it, so the request is refused and no output is written
```

The command checks every cell before writing. It stages the stream in the
destination directory and replaces the output only after the writer
succeeds. A failed request leaves any existing output intact.

A target that is not a whole multiple of the stream's own unit is refused
the same way. That includes a **finer** target (`--dbu 0.00025` on a
`0.0005` stream): moving onto a finer unit could never round, but nothing
asks for one here, so it is reported as the mistake it is rather than
quietly writing a finer stream. A target **equal** to the stream's own unit
is `factor` `1`: the stream is copied and its unit written back as given.

The command checks each path's stored points, width and extensions, plus
its outline using the same grid check as [`klt gen-compose`](gen-compose.md).
A straight wire's edges sit half the width from its centreline. If the path
would have an odd width in target units, the edges fall between grid lines
and KLayout would round them when forming polygons for DRC or LVS.

### A target the output format cannot carry

Each stream format stores the database unit in a fixed encoding, and
KLayout's writers do not refuse a unit that does not fit it. `klt rescale`
checks `--dbu` against the format the output name selects, before it reads
the input (issue #10381). The limits are the ones
[`klt draw`](draw.md) applies to `dbu_um`:

- **GDS2** (a `.gds*` name, or a name KLayout cannot resolve, which falls
  back to GDS2) — the unit must be encodable in both fields of the `UNITS`
  record, one in microns and one in metres. Either field can underflow to
  zero or overflow its exponent or mantissa, and mantissa overflow can occur
  at or near powers of 16 even within the exponent range. A unit past the
  lower limit would read back as zero.
- **OASIS** (`.oas` or `.oas.gz`) — the resolution `1 / dbu` must be finite
  and at least `1e-6` database units per micron. At that floor one database
  unit represents one metre. KLayout cannot read back a stream written with
  a lower resolution.

The same check guards the shared writer behind every `klt` verb that writes
a stream, for the unit of the layout it is about to write. A verb that takes
no unit of its own, such as [`klt clip`](clip.md) writing a GDS2 input out as
OASIS, exits `1` with `could not write output '<path>': the database unit
(<unit> um) cannot be ...` and leaves the output path untouched.

### A cell OASIS cannot carry

KLayout's OASIS writer does not refuse a cell whose x or y span exceeds
**2,147,483,647 database units**. It writes the copy and reports nothing
wrong: a rectangle 2,200,000,000 dbu wide at `0.001` µm comes back with
other corners, and an 8-dbu box at the far end of the coordinate range
comes back as a file KLayout cannot read (issue #10534). For OASIS output —
`.oas` or `.oas.gz` — `klt rescale` therefore checks every cell of the
rescaled stream with the rule [`klt draw`](draw.md#oasis-coordinate-span)
applies, and exits `1` naming the cell instead of writing:

```bash
$ klt rescale wide.gds --dbu 0.001 -o copy.oas
klt rescale: cell 'TOP' layer 66/20 shape[0] makes the OASIS x span 2200000000 database units (maximum 2147483647, including the cell origin), so the request is refused and no output is written
```

Each span runs from the smallest to the largest coordinate, the cell origin
included, over every shape's bounding box, every path's points (a negative
end extension puts one outside the path's outline), every text anchor and
every placement origin with its array's copies. It is measured in each
cell's own coordinates, in every cell of the stream. A span of exactly the
limit is written and reads back exactly. The rule is deliberately
conservative, as it is for `klt draw`: two small boxes at either end of
that span would read back exactly and are refused all the same.

The rule sees the rescaled values, so a larger `factor` can bring a stream
within the limit: a cell spanning 4,000,000,000 units of a `0.0005` µm
stream is written at `--dbu 0.001`. GDS2 output is not held to the limit,
since it carries every coordinate KLayout read, so the same stream is
copied exactly to `-o copy.gds`.

The shared writer behind every other `klt` verb that writes a stream applies
the same rule to every cell, with the verb's own error: [`klt cut`](cut.md#a-cell-oasis-cannot-carry)
and [`klt clip`](clip.md#a-cell-oasis-cannot-carry) exit `1` with
`could not write output '<path>': cell '<name>' ...` and leave the output
path untouched, where they used to write the broken copy (issue #10539).

### Magic output

An `-o` name that selects KLayout's Magic writer — `out.mag`, `out.MAG` or
`out.mag.gz` — exits `1` before the input is read (issue #10742). Nothing in
the output directory changes: no file is created at `-o`, and an existing
`-o` file and existing cell files beside it are left as they were.

A Magic layout cannot hold the copy `klt rescale` promises:

- It is one file per cell. The command stages one file and moves it into
  place, so only the file `-o` names would arrive, still referring to
  sub-cells that were not written.
- A Magic file does not store the database unit. The same layout written at
  `0.001` µm and at `0.002` µm reads back at `0.001` µm both times, so the
  output could not carry `--dbu`.

Write GDSII or OASIS instead. Magic input is refused as well; see
[Magic input](#magic-input).

### Magic input

A Magic input exits `1` before anything is written (issue #10749):
`klt rescale src/TOP.mag --dbu 0.002 -o top.gds` answers with the `Magic input
is not supported` message in [Errors](#errors) and leaves the output path
untouched.

A Magic file does not state its unit; its technology does. KLayout's reader
takes a `lambda` option for it and defaults to 1 µm, and `klt` sets none, so a
file written at another unit used to read at a size wrong by that factor with
exit `0` and no message: a 6 × 1 µm box written at `lambda` 0.01 came out as
600 × 100 µm. The layout readers now refuse Magic input, including input
from a pipe. Verbs such as `klt cells`, `klt stats`, `klt drc`, `klt render`
and `klt clip` exit `1` with the refusal message. `klt extract` wraps it in
`could not read layout '<path>': ...`.

Export GDSII from Magic, which applies the unit and maps the layer names to
GDS numbers, then rescale that:

```bash
klt rescale top.gds --dbu 0.002 -o top_2nm.gds
klt cells top_2nm.gds                         # dbu_um: 0.002
```

The refusal follows the file's content, not its name: the same bytes named
`TOP.gds`, or gzipped as `TOP.mag.gz`, are refused, and a GDSII or OASIS
stream named `TOP.mag` is read.

## Geometry after flattening

The checks apply to each cell's own shapes. Fractional instance magnification
and angles other than multiples of 90° can place vertices between grid lines
after placement, so flattening those instances can round differently at the
two units. KLayout's polygon approximations for round-ended and angled paths
can also depend on the unit.

## Determinism

The copy is written through the shared `write_layout()` helper — the same
timestamp-suppressing `SaveLayoutOptions` every `klt` generator and drawing
verb uses (issue #320) — so two runs against the same input with the same
`--dbu` produce byte-identical output.

## Engine

`klt rescale` runs fully headless via the pip `klayout` package's native
batch database API (`klayout.db`) — `Layout.read`, a per-cell walk of the
stored values, `Layout.transform`, `Layout.write` — no GUI, no Qt, and no
dependency on the standalone `klayout` application binary.

The copy holds what KLayout's reader made of the input, as for every
`klt`-written stream. `-o` is written in the format KLayout selects from its
name: `.oas` writes OASIS, and `.gds` or a name KLayout does not recognise
writes GDSII. A name that selects [Magic output](#magic-output) is refused.
A `.oas` input read into a `.gds` output is rescaled all the same.

## Why a separate verb, not a `--dbu` on another one

The unit of a stream and what the stream contains are independent
decisions. `klt clip` answers "give me this window, or this cell's
subtree" and `klt gen-compose` answers "place these blocks"; a `--dbu` on
either would tie the unit to one of those and leave every other stream
without a way to change it. `klt rescale` answers "give me this same stream
at that unit" for any stream, so it is its own verb.

## Related verbs

- [`klt gen-compose`](gen-compose.md) — applies the same measurement to
  each block it composes, rescaling a finer block onto the composed unit.
- [`klt clip`](clip.md) — writes a window or a cell's subtree out as its
  own stream, at the input's unit.
- [`klt cut`](cut.md) — writes a copy with selected shapes removed, at the
  input's unit.
- [`klt cells`](cells.md) — reports the `dbu_um` of the input and of the
  copy.
- [`klt draw`](draw.md) — `dbu_um` there is the unit a JSON description is
  drawn at, not one an existing stream is moved to.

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
  "file": "composed_0p0005.gds",
  "output": "composed.gds",
  "source_dbu_um": 0.0005,
  "target_dbu_um": 0.001,
  "factor": 2,
  "cell_count": 4
}
```

### Top-level fields

| Field             | Type            | Description                                                                                          |
| ----------------- | --------------- | ---------------------------------------------------------------------------------------------------- |
| `schema_version`  | integer         | Version of this command's JSON shape (starts at `1`).                                                 |
| `file`            | string          | The input layout path exactly as provided on the command line.                                        |
| `output`          | string          | The output layout path exactly as provided on the command line (`-o`).                                |
| `source_dbu_um`   | number (float)  | The input stream's database unit in micrometres, as KLayout read it — same semantics as `klt cells`' `dbu_um`. |
| `target_dbu_um`   | number (float)  | The database unit of the copy: the `--dbu` value as given.                                            |
| `factor`          | integer         | `target_dbu_um / source_dbu_um`, the whole number every stored value was divided by; `1` when the target equals the source unit. |
| `cell_count`      | integer         | Cells in the output stream — every cell of the input, which the copy preserves.                        |

## Exit codes

| Code | Meaning                                                                                               |
| ---- | ----------------------------------------------------------------------------------------------------- |
| `0`  | Ran successfully — the rescaled copy was written.                                                      |
| `1`  | Invalid layout, invalid target unit, Magic output, off-grid geometry or stored value, a cell exceeding the [OASIS coordinate span](#a-cell-oasis-cannot-carry), output path that aliases the input, or write failure. |
| `2`  | Usage error (missing `--dbu` or `-o`, bad `--format` value) — from argparse.                          |

Per [`docs/json-contract.md`](../json-contract.md#exit-codes)'s additive
contract, a future release may still add a code above `2`; a consumer
should gate on the payload's own fields rather than assume the codes above
are exhaustive forever.

On error (exit `1`), a concise message is written to **stderr** and nothing
is written to stdout, and no output file is written. No Python traceback is
printed. No error of this verb carries an `error.code`.

- `--format text` (default): a plain-text line prefixed `klt rescale:`.
- `--format json`: the documented JSON error envelope (see
  [`docs/json-contract.md`](../json-contract.md)):

```json
{
  "schema_version": 1,
  "error": {
    "command": "rescale",
    "message": "'odd.gds' cannot be rescaled onto dbu=0.001: a path on layer 68/20 in cell 'TOP' carries path width 11 dbu, which is not a multiple of the factor 2 -- rescaling would round it, so the request is refused and no output is written"
  }
}
```

## Errors

The text after `klt rescale: ` on stderr, by cause:

| Cause | Message |
| ----- | ------- |
| `--dbu` not a positive number | `--dbu must be a positive number of micrometres, e.g. 0.001 (got 'abc')` |
| Target the GDS2 output cannot encode | `the target dbu=1e+80 cannot be encoded in the GDS2 UNITS record, so the request is refused and no output is written` |
| Target the OASIS output cannot resolve | `the target dbu=10000000.0 cannot be resolved by an OASIS stream: its resolution, 1 / dbu_um (1e-07), must be finite and at least 1e-06 database units per micron, so the request is refused and no output is written` |
| `--output` name selects Magic output | `Magic output is not supported: 'out.mag' selects KLayout's Magic writer, and a Magic file does not store the database unit, so the request is refused and no output is written -- name a GDSII (.gds) or OASIS (.oas) output instead` |
| Target not a whole multiple of the source unit | `'in.gds' has dbu=0.0005, which the target dbu=0.00075 is not an exact integer multiple of -- a stream can only be rescaled onto a whole multiple of its own dbu, so the request is refused and no output is written` |
| Target finer than the source unit | `'in.gds' has dbu=0.0005, and the target dbu=0.00025 is finer still -- a stream is only rescaled onto a coarser unit, a whole multiple of its own dbu, so the request is refused and no output is written` |
| An off-grid value or shape vertex | `'in.gds' cannot be rescaled onto dbu=0.001: a shape vertex on layer 68/20 in cell 'TOP' carries coordinate (2001, 300) dbu, which is not a multiple of the factor 2 -- rescaling would round it, so the request is refused and no output is written`. A shape vertex can be a box corner, a polygon vertex or a point on a path outline. Other errors name the path parameter, text position or size, instance displacement, or array vector. |
| A cell exceeding the OASIS coordinate span (OASIS output) | `cell 'TOP' layer 66/20 shape[0] makes the OASIS x span 2200000000 database units (maximum 2147483647, including the cell origin), so the request is refused and no output is written`. The cell is named first; after it come the layer and the offending shape, or `instance[i]` for a placement origin. |
| `--output` is the input | `--output must differ from the input: klt rescale writes a copy, it never edits a stream in place` |
| Magic input | `Magic input is not supported: 'src/TOP.mag' is a Magic layout, and a Magic file does not state its unit, so it would be read at an unknown scale -- export GDSII from Magic instead` |
| Missing input | `file not found: in.gds` |
| Unreadable input | `could not read layout 'in.gds': ...` |
| Unwritable output | `could not write output '<path>': ...` |
