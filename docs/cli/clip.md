# `klt clip`

Write a subset of an existing GDSII/OASIS stream back out as its own
top-cell stream -- either a micrometre bounding-box region, or a named
cell's full subtree.

```
klt clip <file> (--region <json> | --cell <name>) -o <output> [--top <cell>] [--format text|json]
```

- `<file>` -- path to a GDSII (`.gds`) or OASIS (`.oas`) file. KLayout
  auto-detects the stream format on read; the extension is not authoritative.
- `--region` / `--cell` -- **exactly one required** (argparse enforces this
  as a usage error, exit `2`, if both or neither are given). Selects one of
  the two modes below.
- `--top` -- optional, **region-clip mode only**. The top cell to clip
  `--region` against when the stream has more than one; omit to require
  exactly one top cell (a stream with more than one top cell and no `--top`
  exits `1`). Ignored (leave unset) with `--cell` -- cell-extraction mode
  resolves its source cell by name directly, regardless of top-cell status.
- `-o`/`--output` -- **required**. Output GDS/OASIS path for the
  clipped/extracted stream. KLayout picks the write format from the
  extension; GDSII (`.gds`) and OASIS (`.oas`) are the formats to name, and
  [Magic output](#magic-output) is refused. It must differ from `<file>`:
  this verb writes a new stream and never edits the input in place. The name
  is followed to the file it denotes, under every spelling listed in
  [the input is never the output](#the-input-is-never-the-output).
- `--format` -- `text` (default, a human-readable summary) or `json`.

## Region-clip mode (`--region`)

`--region` is an inline JSON array of four micrometre coordinates `[left,
bottom, right, top]` (e.g. `'[0, 0, 100, 100]'`) -- the same shape `klt
ring-check`/`klt components`'s own `--region` already accept. `right > left`
and `top > bottom` are enforced by the shared parser.

Every layer of the resolved top cell (`--top`, or the stream's sole top
cell) is **flattened** (the same `region()`/`texts()` idiom `klt
components` uses -- every instance's shapes are walked recursively via
`Cell.begin_shapes_rec`, so a shape several levels deep in the hierarchy is
included if its flattened position lands in the window) and intersected
with the clip window (`clip_box()`). The result -- shapes plus text labels,
per layer -- is written into a single fresh top cell named `CLIP` in the
output stream. Region-clip mode always produces exactly one flat cell; it
cannot preserve source hierarchy, since flattening is inherent to how it
walks the source.

```bash
klt clip design.gds --region '[0, 0, 50, 50]' -o device.gds
```

### Errors specific to region-clip mode

- **Zero-area bbox in micrometres** (`right <= left` or `top <= bottom`) --
  rejected by the shared `--region` parser before `klt clip` even runs
  (exit `1`, `"--region must have right > left and top > bottom, got [...]"`).
- **Degenerate at the input's own database unit** -- a region with positive
  area in micrometres can still round to zero width or height once converted
  to the layout's integer database units (e.g. a window narrower than one
  `dbu` on a coarse-grid stream). Writing a deliberately empty output would
  be indistinguishable from a caller's mistake, so this is a distinct error
  (exit `1`, `"...rounds to zero width or height at this layout's dbu=..."`).
- **Outside the layout's coordinate range** -- a non-finite edge (`NaN`,
  `Infinity`) is rejected by the shared parser, and a finite edge KLayout's
  32-bit database cannot hold (e.g. `1e7` um at a 0.001 um `dbu`) once the
  window becomes a box (exit `1`,
  `"--region [...] um exceeds the layout grid range (dbu ... um)"`). No
  output is written.
- **Region matches no geometry** -- the window is well-formed and non-
  degenerate at the input's dbu, but no shape on any layer, in the resolved
  top cell's flattened hierarchy, falls inside it (exit `1`,
  `"--region [...] matches no geometry in '<file>' (top cell '<name>')"`).
  Distinctly worded from the degenerate-window case above, so a caller can
  tell "your window itself is broken" apart from "your window is fine but
  nothing is there."
- **Ambiguous top cell** -- the stream has more than one top cell and no
  `--top` was given (exit `1`, same wording as `klt lef-abstract`/`klt
  economy`'s own ambiguous-top-cell error via `resolve_top_cell()`).

## Cell-extraction mode (`--cell`)

`--cell` names a cell **anywhere in the stream** -- a top cell or a nested
one, resolved by name only (`Layout.cell(name)`), independent of where (or
how many times) it happens to be instantiated. Its full subtree -- every
descendant cell definition it calls, at every depth, with its own
instance/array structure intact -- is copied verbatim
(`kdb.Cell.copy_tree()`, the same primitive `klt gen-compose`'s
block-placement step and the abstract-cell "shadow" duplication inside `klt
lef-abstract`'s netlist path already use) into a fresh top cell of the same
name in the output stream. Unlike region-clip, hierarchy is preserved
exactly: a macro with nested standard-cell instances comes out with the same
nesting, not flattened.

```bash
klt clip design.gds --cell SUBCELL_ADC -o subcell_adc.gds
```

### Errors specific to cell-extraction mode

- **Nonexistent cell name** -- `--cell` does not match any cell definition
  in the stream (exit `1`, `"cell '<name>' not found in '<file>'"`).

An existing cell with **no shapes anywhere in its subtree** is not an error
-- there is nothing ambiguous about "this cell is empty," unlike a region
matching no geometry (which could equally be a caller mistake about where
the window is).

## The input is never the output

`-o` is followed to the file it names, and a request whose output is the
input file is refused before the input is read, in either mode. That covers
the input's own path, another spelling of it (`./in.gds`, or its bare name
from its directory), a symbolic link to it, a hard link to it, a name that
differs only in letter case on a file system that ignores case (the macOS
default), a `~/` path, and a `file:` URL such as `file:in.gds`. Each exits
`1` with `--output must differ from the input: klt clip writes a new stream,
it never edits the input in place`, writes nothing, and the input keeps its
bytes.

A hard link is refused as well, although replacing it would have left the
input untouched: both names are the same file, as they are for `klt cut`,
`klt fill` and `klt rescale`. The link itself is left alone, so it still
names the unchanged input.

A separate output works as before under each of these spellings.

An `-o` whose own name selects Magic output is refused first, with the
[Magic output](#magic-output) message, even when it is `<file>`.

## Magic output

An `-o` name that selects KLayout's Magic writer -- `out.mag`, `out.MAG` or
`out.mag.gz` -- exits `1` before the input is read (issue #10753), with one
error envelope on stderr and nothing on stdout. Nothing in the output
directory changes: no file is created at `-o`, and an existing `-o` file and
the cell files beside it keep their bytes. Before, KLayout's writer was
handed the name and exited `1` only after emptying an existing `-o` file:
`klt clip in.gds --cell CHIP -o src/CHIP.mag` left `src/CHIP.mag` at 0
bytes.

A Magic layout cannot hold the stream `klt clip` writes: it is one file per
cell, and KLayout writes each cell file beside `-o` under the cell's own
name, so nothing it writes is the file `-o` names. The refusal is the one
`klt cut` and `klt fill` make ([Magic output](cut.md#magic-output)). Name a
GDSII (`.gds`) or OASIS (`.oas`) output instead:

```bash
klt clip design.gds --cell CHIP -o chip.gds
```

An output name KLayout does not resolve to a format, such as `out.Mag`, is
not refused: the shared writer writes it as GDSII (#9578).

## Determinism

Both modes write through the shared `write_layout()` helper -- the same
timestamp-suppressing `SaveLayoutOptions` every `klt` generator/drawing verb
uses (issue #320) -- so two runs against the same input with the same
`--region`/`--cell` produce byte-identical output.

## Why a separate verb, not a `--write` flag on `klt ring-check`/`klt components`

`klt ring-check --region` and `klt components --region` already accept the
same window shape, but only ever use it to *restrict analysis* -- neither
verb writes the clipped subset back out (issue #1603, item 2). Bolting a
write path onto either would conflate "check/report on this window" with
"extract this window as its own artifact," two genuinely different
operations with different failure modes (a ring-check's `--region` can be
empty and simply report "no ring here"; `klt clip`'s `--region` treats an
empty match as an error, since writing nothing was never the point of
running it). `klt clip` also adds the named-cell-subtree mode, which has no
analogue in either check verb at all.

## Engine

`klt clip` runs fully headless via the pip `klayout` package's native batch
database API (`klayout.db`) -- `Region`/`Texts` flattening and boolean
primitives for region-clip mode, `Cell.copy_tree()` for cell-extraction mode
-- no GUI, no Qt, and no dependency on the standalone `klayout` application
binary.

## A cell OASIS cannot carry

KLayout's OASIS writer does not refuse a cell whose x or y span exceeds
**2,147,483,647 database units**, the cell origin included. It writes the
stream and reports nothing wrong: a rectangle 2,200,000,000 dbu wide at
`0.001` µm comes back with other corners, and an 8-dbu box at the far end of
the coordinate range comes back as a file KLayout cannot read. Both modes of
`klt clip` used to exit `0` and replace `-o` with that stream (issue #10539).
For OASIS output -- `.oas` or `.oas.gz` -- the shared writer now holds every
cell written, the one flat `CLIP` cell or the copied subtree, to the rule
[`klt draw`](draw.md#oasis-coordinate-span) and
[`klt rescale`](rescale.md#a-cell-oasis-cannot-carry) apply, and `klt clip`
exits `1` instead of writing:

```bash
$ klt clip wide.gds --cell TOP -o cell.oas
klt clip: could not write output 'cell.oas': cell 'TOP' layer 66/20 shape[0] makes the OASIS x span 2200000000 database units (maximum 2147483647, including the cell origin)
```

Nothing in the output directory changes: no file is created at `-o`, an
existing `-o` file is left as it was, and the input is untouched. The rule
is deliberately conservative, as it is for `klt draw`: a window that
contains the whole rectangle reads it back correctly as a four-point
polygon, and is refused all the same. GDS2 output is not held to the limit,
since it carries every coordinate KLayout read: the same requests are
clipped exactly to `-o cell.gds`.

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
  "file": "design.gds",
  "output": "device.gds",
  "mode": "region",
  "cell": null,
  "region_um": [0.0, 0.0, 50.0, 50.0],
  "top": "TOP",
  "dbu_um": 0.001,
  "cell_count": 1,
  "shape_count": 12
}
```

```json
{
  "schema_version": 1,
  "file": "design.gds",
  "output": "subcell_adc.gds",
  "mode": "cell",
  "cell": "SUBCELL_ADC",
  "region_um": null,
  "top": null,
  "dbu_um": 0.001,
  "cell_count": 4,
  "shape_count": 37
}
```

### Top-level fields

| Field            | Type                | Description                                                                 |
| ---------------- | ------------------- | ----------------------------------------------------------------------------- |
| `schema_version` | integer             | Version of this command's JSON shape (starts at `1`).                       |
| `file`           | string              | The input layout path exactly as provided on the command line.              |
| `output`         | string              | The output layout path exactly as provided on the command line (`-o`).      |
| `mode`           | `"region"` \| `"cell"` | Which mode produced this output.                                          |
| `cell`           | string \| null      | The `--cell` value, or `null` in region-clip mode.                          |
| `region_um`      | array\<number\> \| null | The `--region` window `[left, bottom, right, top]` in micrometres, or `null` in cell-extraction mode. |
| `top`            | string \| null      | The top cell region-clip actually clipped against, or `null` in cell-extraction mode (where `--top` is not used). |
| `dbu_um`         | number (float)      | The input layout's database unit in micrometres, same semantics as `klt layers`. |
| `cell_count`     | integer             | Cells written to the output stream: always `1` for region-clip (one flat `CLIP` cell); for cell-extraction, `1` plus every distinct descendant cell definition the copied subtree pulls in. |
| `shape_count`    | integer             | Total shapes (regions + text labels) written across every layer of the output stream. |

## Exit codes

| Code | Meaning                                                              |
| ---- | -------------------------------------------------------------------- |
| `0`  | Ran successfully -- the clipped/extracted stream was written.        |
| `1`  | Failed to run -- bad layout file, unknown `--cell`, malformed/degenerate `--region`, a `--region` matching no geometry, an ambiguous top cell with no `--top`, an `-o` whose name selects Magic output or that names the input file, an OASIS `-o` with a cell exceeding the [OASIS coordinate span](#a-cell-oasis-cannot-carry), or an unwritable output path. |
| `2`  | Usage error (missing argument, both or neither of `--region`/`--cell`, missing `-o`, bad `--format` value) -- from argparse. |

Per [`docs/json-contract.md`](../json-contract.md#exit-codes)'s additive
contract, a future release may still add a code above `2`; a consumer
should gate on the payload's own fields rather than assume the codes above
are exhaustive forever.

On error (exit `1`), a concise message is written to **stderr** and nothing
is written to stdout, and no output file is written. No Python traceback is
printed.

- `--format text` (default): a plain-text line prefixed `klt clip:`.
- `--format json`: the documented JSON error envelope (see
  [`docs/json-contract.md`](../json-contract.md)):

  ```json
  { "schema_version": 1, "error": { "command": "clip", "message": "cell 'NOPE' not found in 'design.gds'" } }
  ```
