# `klt cut`

Write a copy of a GDSII or OASIS layout stream with selected shapes removed,
and nothing else changed.

```
klt cut <file> --remove-layer <L/D> [--remove-layer <L/D>]... -o <output>
            [--remove-cell <cell>] [--remove-box <x0,y0,x1,y1>] [--top <cell>] [--format text|json]
```

A negative control is what shows a clean verdict can fail. For a connectivity
check the control that matters most is a cut in the layout, and no other verb
writes one: `klt clip` keeps a window or one cell's subtree, `klt draw` writes
from a JSON description only, so "the committed layout minus one trunk" had to
be a hand-rolled `klayout.db` script — which a driver that calls `klt` as a
subprocess cannot commit beside the evidence it supports (issue #9567).

```bash
klt cut in.gds -o cut.gds --top modulator --remove-cell route \
    --remove-layer 71/20 --remove-box 233.30,348.45,233.80,426.61
klt cut design.gds -o no_m4.gds --remove-layer 71/20      # the top cell's own 71/20 shapes
```

- `<file>` — path to a GDSII (`.gds`) or OASIS (`.oas`) file. KLayout
  auto-detects the stream format on read; the extension is not authoritative.
- `--remove-layer <L/D>` — a rule: remove shapes on this layer/datatype, e.g.
  `71/20`. **Repeatable, at least one required.** The order given is the order
  of the `rules[]` report; a pair given twice is one rule. A layer the stream
  does not carry anywhere exits `1`; one the edited cell does not draw on
  removes nothing and reports `0`.
- `--remove-cell <cell>` — the cell to edit, anywhere in the stream (top-level
  or nested). Omit to edit the top cell (see `--top`). Every placement of the
  edited cell changes, since it is the cell's own shapes that are removed.
- `--remove-box <x0,y0,x1,y1>` — narrow every rule to the shapes whose
  bounding box touches this micrometre box, e.g. `6,-1,9,2`, in the edited
  cell's own frame. The inline JSON spelling every `--region` flag accepts,
  `'[6, -1, 9, 2]'`, is taken too. Omit to remove every shape on the layers.
- `--top <cell>` — the top cell to edit when the stream has more than one and
  `--remove-cell` is omitted; omit it to require exactly one top cell. Beside
  `--remove-cell` it is only checked to exist.
- `-o`/`--output` — **required**. Output path for the copy. It must differ
  from `<file>`: this verb writes a copy and never edits a stream in place.
  KLayout selects the output format from the name. GDSII (`.gds`) and OASIS
  (`.oas`) are recommended. [Magic output](#magic-output) is refused.
  The name is also followed to the file it denotes under every spelling in
  [the input is never the output](#the-input-is-never-the-output).
- `--format` — `text` (default, a human-readable summary) or `json`.

## What is removed

Each rule removes the **geometry shapes drawn directly in the edited cell**
on its `(layer, datatype)`: boxes, polygons and paths.

With `--remove-box`, a shape is removed when its bounding box and the box are
not disjoint — overlapping, or only sharing a boundary edge or corner. **A
touching shape is removed whole; nothing is trimmed.** That is deliberate: a
severed rail wants the trunk gone, and a trimmed stub would leave the
conductor connected around the window. A shape that merely straddles the box
edge therefore disappears entirely; narrow the box, or pick a box that no
other shape's bounding box reaches, when that is not wanted.

The rule is on **bounding boxes**, the same one `klt inspect --window` applies,
so the preview and the cut always agree (see below). A polygon whose bounding
box covers the box without its outline entering it — an L or a U around it —
is removed too. A path's box includes its width.

Box coordinates are rounded to the layout's nearest database unit. A box that
has area in micrometres but rounds to zero width or height at that grid exits
`1` rather than silently selecting nothing.

Without `--remove-box`, the rule removes every geometry shape of that layer in
the cell — the whole `(layer, datatype)` of one cell.

## What is never removed

- **Text labels**, on the rule's own layer or any other. A pin's label
  outliving its metal keeps the control a connectivity failure rather than a
  missing-pin one. `removed` counts shapes, never labels.
- **Instances.** A shape drawn inside an instance is not reached from the
  parent's frame; name the instance's cell with `--remove-cell` and express
  the box in that cell's frame.
- **Anything in a cell no rule named.** Cells, their names, instances, layer
  numbers and the database unit are those of the input.

## The input is never the output

`-o` is followed to the file it names, and a request whose output is the
input file is refused before the input is read. That covers the input's own
path, another spelling of it (`./in.gds`), a symbolic link to it, a hard link
to it, a name that differs only in letter case on a file system that ignores
case (the macOS default), a `~/` path, and a `file:` URL such as
`file:in.gds`. Each exits `1` with `--output must differ from the input: klt
cut writes a copy, it never edits a stream in place`, and the input keeps its
bytes.
An `-o` whose own name selects Magic output is refused first, with the
[Magic output](#magic-output) message, even when it is `<file>`.

A hard link is refused as well, although replacing it would have left the
input untouched: both names are the same file, and `klt rescale` refuses it
too. The link itself is left alone, so it still names the unchanged input.

A separate output works as before under each of these spellings, including a
new file whose directory is spelled in other letter case.

## Which cell is edited, and in what frame

Exactly one cell is edited: `--remove-cell` when given, else the top cell —
`--top`, or the stream's sole top cell. A stream with no top cell, or several
and neither flag, exits `1`, with `klt clip`'s wording.

Only that cell's **own records** are candidates, in its own coordinates. The
cell definition is what changes, so a cell placed twice is cut at both
placements at once, and the hierarchy is never flattened.

## Committing a negative control

The control is the cut copy, committed beside the check it is evidence for.
The check that passes on the committed layout must fail on the copy.

```bash
# One conductor on the top cell's 71/20: a rail drawn as three touching pieces.
klt components rail.gds --conductors '[{"name":"m4","layer":[71,20]}]' --format json | jq .component_count
# 1

# Remove the middle piece: the box 6,-1,9,2 touches only the piece spanning x = 5..10.
klt cut rail.gds -o rail_cut.gds --remove-layer 71/20 --remove-box 6,-1,9,2

klt components rail_cut.gds --conductors '[{"name":"m4","layer":[71,20]}]' --format json | jq .component_count
# 2
```

`klt erc` and `klt lvs` read the copy like any other stream. Run the same
check on the committed layout and on the copy: clean there, a finding here,
is the evidence the control exists to give.

A control that removed nothing proves nothing, so it is refused: when the
rules match no shape, `klt cut` exits `1`, writes **no** output file, and
answers with `error.code` `"nothing_removed"`. An output path that already
holds a file from an earlier run is left untouched by a failed run. Read
`removed_total` and the per-rule `rules[]` counts before committing, and
refuse a copy that removed more than intended.

## Previewing a cut with `klt inspect`

`klt cut --remove-box` and `klt inspect --window` share one selection rule
and one frame, so the records about to be removed can be listed before
anything is written:

```bash
klt inspect route.gds --cell route --layer 71/20 --window 233.30,348.45,233.80,426.61 --shapes
klt cut route.gds -o cut.gds --remove-cell route --remove-layer 71/20 --remove-box 233.30,348.45,233.80,426.61
```

The first command lists exactly the shapes the second removes.

## Determinism

The copy is written through the shared `write_layout()` helper — the same
timestamp-suppressing `SaveLayoutOptions` every `klt` generator and drawing
verb uses (issue #320) — so two runs against the same input with the same
rules produce byte-identical output.

## Magic output

An `-o` name that selects KLayout's Magic writer — `out.mag`, `out.MAG` or
`out.mag.gz` — exits `1` before the input is read (issue #10748). Nothing in
the output directory changes: no file is created at `-o`, and an existing
`-o` file and the cell files beside it are left as they were.

A Magic layout cannot hold the copy `klt cut` promises:

- It is one file per cell. KLayout writes each cell file beside `-o` under
  the cell's own name, so with `-o` beside the input those are the input's
  own files. `klt cut src/TOP.mag --remove-layer 1/0 -o src/CUT.mag` used
  to exit `0` with `src/TOP.mag` cut and `src/SUB.mag` rewritten.
- It is not a faithful copy in another directory either: the `tech` line of
  the input's cell files is dropped.

For a [Magic input](rescale.md#magic-input), export GDSII from Magic first
so the layout has a known scale. Use the exported stream as input and write
the result to GDSII or OASIS.

```bash
klt cut src/TOP.gds --remove-layer 1/0 -o cut.gds
```

## Engine

`klt cut` runs fully headless via the pip `klayout` package's native batch
database API (`klayout.db`) — `Layout.read`, a per-layer shape walk with
`Shapes.erase`, `Layout.write` — no GUI, no Qt, and no dependency on the
standalone `klayout` application binary.

The copy holds what KLayout's reader made of the input, as for every
`klt`-written stream. `-o` is written by that shared helper in the format
KLayout selects from its name: `.oas` writes OASIS, and `.gds` or a name
KLayout does not recognise writes GDSII (#9578). A name that selects
[Magic output](#magic-output) is refused. `.oas` **input** is read like any
other.

## A cell OASIS cannot carry

KLayout's OASIS writer does not refuse a cell whose x or y span exceeds
**2,147,483,647 database units**, the cell origin included. It writes the
copy and reports nothing wrong: a rectangle 2,200,000,000 dbu wide at
`0.001` µm comes back with other corners, and an 8-dbu box at the far end
of the coordinate range comes back as a file KLayout cannot read. `klt cut`
used to exit `0` and replace `-o` with that copy (issue #10539). For OASIS
output — `.oas` or `.oas.gz` — the shared writer now holds every cell of the
copy to the rule [`klt draw`](draw.md#oasis-coordinate-span) and
[`klt rescale`](rescale.md#a-cell-oasis-cannot-carry) apply, and `klt cut`
exits `1` instead of writing:

```bash
$ klt cut wide.gds --remove-layer 9/0 -o cut.oas
klt cut: could not write output 'cut.oas': cell 'TOP' layer 66/20 shape[0] makes the OASIS x span 2200000000 database units (maximum 2147483647, including the cell origin)
```

Nothing in the output directory changes: no file is created at `-o`, an
existing `-o` file is left as it was, and the input is untouched. The rule
covers the whole copy, not only the cell the rules edited, so a wide shape
in a cell no rule named is refused by that cell's name. GDS2 output is not
held to the limit, since it carries every coordinate KLayout read: the same
input is cut exactly to `-o cut.gds`.

## Why a separate verb, not a `--remove` mode of `klt clip`

`klt clip` answers "give me this window, or this cell's subtree, as its own
stream" — it keeps a subset and rebuilds a top cell around it. `klt cut`
answers "give me the same stream without these shapes" — it keeps everything
else exactly where it was. The two have opposite aims and different
guarantees (`klt clip --region` flattens; `klt cut` never does), so they are
separate verbs rather than two modes of one.

## Related verbs

- [`klt inspect`](inspect.md) — `--window` lists the records `--remove-box`
  will remove.
- [`klt clip`](clip.md) — writes a window or a cell's subtree out as its own
  stream: the opposite aim, keeping a subset.
- [`klt rescale`](rescale.md) — writes a copy of the whole stream at a
  coarser database unit, exactly; another whole-stream copy, changing the
  unit instead of the content.
- [`klt diff`](diff.md) — confirms a copy differs from its input in exactly
  the edited cell.
- [`klt components`](components.md) — the deck-free connectivity check the
  worked example uses.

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
  "file": "in.gds",
  "output": "cut.gds",
  "top": "modulator",
  "cell": "route",
  "layers": [[71, 20]],
  "box_um": [233.3, 348.45, 233.8, 426.61],
  "dbu_um": 0.001,
  "cell_count": 2,
  "rules": [{ "layer": [71, 20], "removed": 1 }],
  "removed_total": 1
}
```

```json
{
  "schema_version": 1,
  "file": "design.gds",
  "output": "no_m4.gds",
  "top": "TOP",
  "cell": "TOP",
  "layers": [[71, 20]],
  "box_um": null,
  "dbu_um": 0.001,
  "cell_count": 4,
  "rules": [{ "layer": [71, 20], "removed": 37 }],
  "removed_total": 37
}
```

### Top-level fields

| Field            | Type                | Description                                                                                          |
| ---------------- | ------------------- | ---------------------------------------------------------------------------------------------------- |
| `schema_version` | integer             | Version of this command's JSON shape (starts at `1`).                                                 |
| `file`           | string              | The input layout path exactly as provided on the command line.                                        |
| `output`         | string              | The output layout path exactly as provided on the command line (`-o`).                                |
| `top`            | string \| null      | The top cell the rules fell back to when `--remove-cell` was omitted (the `--top` value, or the stream's sole top cell); with `--remove-cell`, the `--top` value, else `null`. |
| `cell`           | string              | The edited cell: the `--remove-cell` value, else the top cell above.                                  |
| `layers`         | array\<array\>      | `[[layer, datatype], ...]` of the distinct `--remove-layer` rules, in the order given.                |
| `box_um`         | array\<number\> \| null | The `--remove-box` `[left, bottom, right, top]` in micrometres; `null` without one.                |
| `dbu_um`         | number (float)      | The input layout's database unit in micrometres, same semantics as `klt layers`.                      |
| `cell_count`     | integer             | Cells in the output stream — every cell of the input, which the copy preserves.                        |
| `rules`          | array\<object\>     | One entry per `layers` entry, same order: how much that rule removed.                                 |
| `removed_total`  | integer             | Sum of every `rules[].removed`. Always at least `1` on a successful run.                              |

### `rules[]` entries

| Field      | Type            | Description                                                                     |
| ---------- | --------------- | ------------------------------------------------------------------------------- |
| `layer`    | array\<integer\> | `[layer, datatype]` of the rule.                                                |
| `removed`  | integer         | Geometry shapes the rule removed from `cell`. `0` for a layer the cell does not draw on; labels are never counted. |

A shape belongs to one layer, so no shape is counted twice.

## Exit codes

| Code | Meaning                                                                                               |
| ---- | ----------------------------------------------------------------------------------------------------- |
| `0`  | Ran successfully — the cut copy was written and at least one shape was removed.                        |
| `1`  | Failed to run — bad layout file, no `--remove-layer`, an unknown `--remove-cell`/`--top`/layer, a malformed or degenerate `--remove-box`, an ambiguous top cell, an `--output` whose name selects Magic output or that is the input, rules that removed nothing, an OASIS `--output` with a cell exceeding the [OASIS coordinate span](#a-cell-oasis-cannot-carry), or an unwritable output path. |
| `2`  | Usage error (missing `-o`, bad `--format` value) — from argparse.                                      |

Per [`docs/json-contract.md`](../json-contract.md#exit-codes)'s additive
contract, a future release may still add a code above `2`; a consumer
should gate on the payload's own fields rather than assume the codes above
are exhaustive forever.

On error (exit `1`), a concise message is written to **stderr** and nothing
is written to stdout, and no output file is written. No Python traceback is
printed.

- `--format text` (default): a plain-text line prefixed `klt cut:`.
- `--format json`: the documented JSON error envelope (see
  [`docs/json-contract.md`](../json-contract.md)), with `error.code`
  `"nothing_removed"` for the removed-nothing case and no code otherwise:

```json
{
  "schema_version": 1,
  "error": {
    "command": "cut",
    "message": "nothing removed from cell 'TOP': no shape on layer(s) 71/20 inside --remove-box [50.0, 50.0, 60.0, 60.0] -- no output written",
    "code": "nothing_removed"
  }
}
```

## Errors

The text after `klt cut: ` on stderr, by cause:

| Cause | Message |
| ----- | ------- |
| No `--remove-layer` | `nothing to remove: pass at least one --remove-layer` |
| Malformed `--remove-layer` | `--remove-layer must be '<layer>/<datatype>' with integer layer/datatype (got '71')` |
| Malformed `--remove-box` | `--remove-box must be a JSON array of four finite numbers [left, bottom, right, top] in micrometres, got ...` |
| Zero-area `--remove-box` | `--remove-box must have right > left and top > bottom, got [9.0, 1.0, 6.0, 2.0]` |
| Degenerate at the input's dbu | `--remove-box [0.0, 0.0, 1e-07, 5.0] rounds to zero width or height at this layout's dbu=0.001 -- widen the box or use a finer-dbu input` |
| `--remove-box` outside the layout grid | `--remove-box [0.0, 0.0, 10000000.0, 1.0] um exceeds the layout grid range (dbu 0.001 um); shrink it to coordinates the layout can hold` |
| Unknown `--remove-cell` or `--top` | `cell 'NOPE' not found in 'rail.gds'` |
| Several top cells, neither flag | `'multi.gds' has 2 top cells (TOP1, TOP2); pass --top to select one` — `klt clip`'s wording |
| Layer absent from the stream | `layer 99/99 not found in 'rail.gds'` |
| Rules removed nothing | `nothing removed from cell 'TOP': no shape on layer(s) 71/20 inside --remove-box [50.0, 50.0, 60.0, 60.0] -- no output written` — `error.code` `nothing_removed` |
| `--output` names the input file | `--output must differ from the input: klt cut writes a copy, it never edits a stream in place` |
| `--output` name selects Magic output | `Magic output is not supported: 'out.mag' selects KLayout's Magic writer. A Magic layout is one file per cell, written beside the output path under each cell's own name rather than into the file --output names, so beside an input it replaces that input's cell files instead of writing a copy. The request is refused and no output is written -- name a GDSII (.gds) or OASIS (.oas) output instead` |
| A cell exceeds the OASIS coordinate span (OASIS output) | `could not write output 'cut.oas': cell 'TOP' layer 66/20 shape[0] makes the OASIS x span 2200000000 database units (maximum 2147483647, including the cell origin)` — the cell is named first; after it come the layer and the offending shape, or `instance[i]` for a placement origin. See [A cell OASIS cannot carry](#a-cell-oasis-cannot-carry). |
| Unwritable output | `could not write output '<path>': ...` |
