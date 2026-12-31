# `klt abut-check`

Check that **every ordered pair** of a set of cells is DRC clean when abutted:
side by side, mirrored, and stacked across a shared rail. One curated deck run,
with violations keyed by `(cell A, cell B, orientation)`.

`klt drc` judges one layout; [`klt drc --tile`](drc.md#abutment-context---tile-issue-4226)
arrays one cell against itself; [`klt array-check`](array-check.md) checks
placement regularity and runs no deck.

```
klt abut-check <file>... --deck <name> [--cell <name>]... [--orientations <list>]
               [--rules <ids>] [--pdk <variant>] [--pdk-root <dir>] [--format text|json]
```

```bash
klt abut-check inv.gds nand2.gds --deck sky130
klt abut-check library.gds --deck sky130 --cell sky130_fd_sc_hd__inv_1 \
    --cell sky130_fd_sc_hd__nand2_1 --orientations side,mirror-right,mirror-left
```

## Cells under test

- Every top cell of every `<file>` (GDSII or OASIS) is a cell under test.
  With `--cell` (repeatable), only the named cells are, and a named cell need
  not be a top cell.
- Cases are keyed by cell name, so a name found in two streams is refused.
  Sub-cells that merely share a name across streams are kept distinct.
- All streams must have the same database unit ([`klt rescale`](rescale.md)).
- A cell's **abutment box** is the bbox of its `prBoundary` (`235/4`) shapes,
  else its own bbox -- the box `klt drc --tile` uses. A cell with no area is
  refused. Geometry overhanging the box (a well, an implant) is placed where
  the box puts it, so it overlaps the neighbour as in a real row.

## Orientations

`A` is placed as drawn, at its own coordinates; `B` is placed against one side
of `A`'s abutment box. Rows align the bottom edges, stacks the left edges.

| Name | `B` | Edges that meet |
|---|---|---|
| `side` | as drawn, right of `A` | `A` right, `B` left |
| `mirror-right` | mirrored left/right, right of `A` | `A` right, `B` right |
| `mirror-left` | mirrored left/right, left of `A` | `A` left, `B` left |
| `stack-top` | flipped top/bottom, above `A` | `A` top, `B` top |
| `stack-bottom` | flipped top/bottom, below `A` | `A` bottom, `B` bottom |

`--orientations` takes a comma-separated subset; the default is all five.
Every ordered pair is checked in each, `A` with `A` included, so `(B, A, side)`
covers `B` on the left and `A` on the right.

Not covered: offset placements (a stack shifted by some number of sites),
a stacked cell that is also mirrored left/right, and three-cell contexts.

## Case limit

A run has `cells² × orientations` cases, at most **2000** (20 cells in all five
orientations). A larger request is refused with exit `1`, naming the requested
count and the limit, before the deck is loaded or run. Narrow it with `--cell`
or `--orientations`.

## One deck run, isolated cases

The placements are composed once and the deck is resolved and walked once; each
rule measures every case's geometry in turn, as `klt drc` does for each top
cell of a stream.

Each case is measured in a layout holding that placement alone. Cases therefore
cannot interact, for **any** check kind -- spacing, `density` windows, antenna
ratios, `net_space` connectivity, or a rule gated on a layer being present in
the stream. No check kind is excluded or refused for this reason: a case's
markers are those `klt drc` reports for the same placement in a file of its
own, and every marker belongs to exactly one case. A marker filed under any
other cell fails the run (exit `1`); none is dropped.

## Engines

Curated engine only. `--engine klayout` and `--engine both` are refused with
exit `1`: a PDK-native deck checks one top cell per run.

## Reading the results

Every marker of the placement is reported, not only those at the seam. A cell
that is not clean on its own repeats its markers in every case it takes part in,
and a rule that wants a neighbour on a cell's far side can fire in any pair.
Run `klt drc` on the cells first.

## JSON output

The shared envelope of [`json-contract.md`](../json-contract.md). All
coordinates are integers in the input streams' **database units** (`dbu_um`
micrometres each), in **cell A's own coordinate system**.

| Field | Meaning |
|---|---|
| `schema_version` | `1` |
| `files[]` | `path` (`{path, scope}`) and `content_hash` of each input stream |
| `deck`, `engine` | deck name; always `"curated"` |
| `dbu_um` | database unit of the streams, in micrometres |
| `status` | `clean`, `clean_partial`, `violations` or `not_checked` |
| `cells[]` | `name`, `file_index` (into `files`), `box` (`left`/`bottom`/`right`/`top`), `box_source` (`prBoundary` or `bbox`) |
| `orientations` | orientations run |
| `case_count`, `case_limit` | cases run; the limit (`2000`) |
| `violating_case_count`, `violation_count`, `rule_counts` | totals over all cases |
| `cases[]` | one entry per case, clean ones included, ordered by cell A, cell B (both by name), then the table order above |
| `coverage` | the [`klt drc` coverage block](drc.md#coverage) for the whole matrix |
| `rule_selection` | only with `--rules`, as in `klt drc` |
| `provenance` | shared block; `input` is `null` for more than one stream (each is hashed in `files`) |

A `cases[]` entry:

| Field | Meaning |
|---|---|
| `cell_a`, `cell_b`, `orientation` | the case key |
| `b_placement` | how `B` was placed: `mirror` (`null`; `"y"` left/right, about the y axis; `"x"` top/bottom, about the x axis), applied about `B`'s origin, then a move by `x`, `y` |
| `violation_count` | `0` for a clean case |
| `violations[]` | [`klt drc` violation entries](drc.md#violations-entries) without `cell`; `source_path` starts at `A`'s or `B`'s cell name when one of them is attributed |

In `coverage`, a rule counts as checked when some case ran it and no case
skipped it as requested work; a rule no case ran is skipped.

## Exit codes

| Code | Meaning |
|---|---|
| `0` | no violations (`clean` or `clean_partial`) |
| `1` | did not run: bad input, unknown deck/cell/orientation, unsupported engine, over the case limit |
| `2` | usage error |
| `3` | at least one violation |
| `4` | no rule ran (`not_checked`) |
