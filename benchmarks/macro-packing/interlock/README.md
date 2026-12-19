# Refining floorplans across flexible group boundaries

Phase 3 of Epic #8890 (#9985). A group declared `flexible` is placed and
judged by the leaves of the rectangle it takes, so two groups may interlock
where a straight cut -- one rectangle per group -- cannot. Adjacent groups
may also trade blocks through their alternatives, while a fixed analog group
keeps its own and is never reshaped.

## The fixtures

The three cases share [one layout](interlock.gds), written by
[make_interlock.py](make_interlock.py); each manifest records the stream's
SHA-256.

| Case | Core (nm) | Clearance (nm) | Target | Groups |
|---|---:|---:|---:|---|
| [interlock](interlock-case.json) | 62 x 62 | 2 | 40% open | two L-shaped flexible groups and a fixed analog pair |
| [snug](snug-case.json) | 42 x 42 | 2 | 40% open | the same groups, in the core their interlock fills |
| [exchange](exchange-case.json) | 98 x 64 | 4 | 20% open | two banks of unit blocks beside a fixed analog column |

**Interlock.** `ctl` is an L opening to the upper right: a 30 x 10 nm bar
under a 10 x 20 nm bar, 500 nm² in a 30 x 32 nm box. Its `open_tl`
alternative moves the notch to the other side of the same box. `dll` is the
complement, a 30 x 10 nm bar over a 10 x 20 nm bar in a 30 x 30 nm box. It
is drawn mirrored in its cell and placed with `mirror_x`, which puts its
upright bar on the right; `open_br` is its mirrored alternative.
`ana`, the analog pair, is one fixed 16 x 8 nm rectangle.

A straight cut cannot attain the target. The three boxes hold 960 + 900 +
128 = 1,988 nm² where the leaves hold 1,128 nm², and boxes that keep the
clearance never overlap, so every legal arrangement of them encloses at
least 1,988 nm² and leaves at least 860 nm² open: 43.3%, above the 40% cap.
Interlocked, the two L-shaped groups close around the analog pair in a
42 x 32 nm box with 216 nm² open, 16.07%. In the snug core, 1,764 nm², the
boxes do not fit at all and the search returns its proof.

**Exchange.** The core is three columns of 30 nm slots, two rows high. The
analog column `ana` is fixed in the right one. `west` holds `da` over `db`,
a column; `east` holds `dc` beside `dd`, a row. A column and a row overlap
in the two columns that remain, so the default split has no legal placement.
`west_row` takes `dd` and gives up `db`; `east_row` takes `db` in exchange.
Two rows fit exactly. A third alternative, `west_with_pa`, would also take
`pa` from the analog column. No assignment containing it holds every leaf
exactly once, so the search never visits it.

## Recorded runs

Three searches run on each fixture under one budget: seed 9278 and 256
attempts. [Measured rows](results.json)

| Case | Search | Enclosure (nm) | Open area | Target | First trial | Time (ms) |
|---|---|---:|---:|:---:|---:|---:|
| Interlock | Flat | 42 x 32 | 16.07% | Hit | 75 | 69 |
| Interlock | Fixed hierarchy | 62 x 40 | 54.52% | Miss | 2 | 50 |
| Interlock | Flexible hierarchy | 42 x 32 | 16.07% | Hit | 3 | 74 |
| Snug | Flat | 42 x 32 | 16.07% | Hit | 205 | 55 |
| Snug | Fixed hierarchy | — | — | Proven infeasible | — | 0.1 |
| Snug | Flexible hierarchy | 42 x 32 | 16.07% | Hit | 24 | 92 |
| Exchange | Flat | 98 x 64 | 13.90% | Hit | 1 | 78 |
| Exchange | Fixed hierarchy | 98 x 64 | 13.90% | Hit | 1 | 31 |
| Exchange | Flexible hierarchy | 98 x 64 | 13.90% | Hit | 1 | 44 |

Time is wall time for the search on the shared build host, an observation
the budget never cuts off and the slowest part of a loaded machine. `First trial` is the attempt that reached the
reported area; the flat search was still improving at 205 where the
flexible one had the same box at 3.

Target hits: flat 3 of 3, fixed hierarchy 1 of 3, flexible hierarchy 3 of
3. No search exhausted its budget; the fixed hierarchy is proved out of the
snug core. Every result passed the independent verifier.

- **Flat** opens each flexible group into the leaves of its default
  rectangle, which become footprints of their own. It keeps the fixed analog
  group whole.
- **Fixed hierarchy** is the same manifest with every `flexible` flag
  removed: each group is one rectangle, its alternatives included, so a
  boundary between two groups is always a straight cut.
- **Flexible hierarchy** is the fixture as declared.

The comparison scores every result the same way, **leaf to outer box**: each
group is read at its leaves whether or not it is flexible, and the open area
is what the tight box of those leaves leaves uncovered. A sealed L-shaped
group therefore pays for its notch, which no neighbour can use. Each row
also carries `oracle_target_met`, the verdict of the verifier on the
search's own rectangles: on the interlock case it is `true` for the fixed
hierarchy, whose boxes pack within 40% of their own area while leaving
54.5% of the leaf-to-outer-box area open.

The hierarchy reaches the interlocked box in 3 and 24 attempts where the
flat search needs 75 and 205: two rigid patterns are fewer things to move
than five loose leaves, and both end as dense. The exchange is the same
three ways, as it should be -- trading blocks changes which group holds what,
not where a rectangle goes, and the leaves fill their boxes there.

## Run and replay

From the repository root, regenerate the nine measured rows with the
defaults, or one search with its witness and replay request.

```sh
d=benchmarks/macro-packing/interlock
uv run --frozen python scripts/benchmark_macro_packing.py --hierarchy > "$d/results.json"
uv run --frozen python scripts/search_macro_packing.py "$d/interlock-case.json" \
    --work-limit 64 --csv interlock.csv --compose-request request.json > search.json
python3 scripts/verify_macro_packing.py "$d/interlock-case.json" interlock.csv
klt gen-compose request.json --format json > compose.json
```

At 64 attempts the search selects the mirrored alternatives, `open_tl` and
`open_br`. The witness names them in its `variant` column, since each shares
its rectangle with the default; `--compose-request` writes the request with
the cell that realizes each. The replay places a cell by its bounding box, so
two interlocked cells have overlapping boxes and disjoint leaves. The tests
read the stream back and check every leaf against the manifest, the
clearance and the core, never against the search's report.

## How the search refines

The declared rectangles are the alternatives a child offers its parent. The
search visits every assignment of one alternative per child, as in Phase 2,
and skips any whose rectangles do not together hold every leaf exactly as
often as the default rectangles do: a block traded across a boundary is
neither lost nor doubled, and a block a fixed group never releases is never
taken. Each admissible assignment gets an equal share of the budget and its
own seed.

Within an assignment the free-space placer treats a flexible group as one
rigid pattern. It sets a leaf into a corner of a free rectangle and accepts
the site only when every leaf lies inside the frame and clear of everything
already held, so a pattern may settle into the notch a neighbour leaves
open. Repacking a neighbourhood and sliding toward the blocking edges move
the pattern as a whole. The area proof counts a flexible group's leaves, not
the box around them, which is why the snug core is infeasible for the boxes
and not for the leaves.

The verifier reads a flexible group as the leaves of the rectangle its row
names, under that rectangle's first orientation, and compares them with
every other group's rectangles and leaves. A group's own leaves are its
author's arrangement and are never compared with one another.

## Manifest and witness additions

| Field | Meaning |
|---|---|
| `footprints[].flexible` | `true` on a group that is placed and judged by its leaves. Every rectangle it may take then needs `leaves`, and may only name `none`, `mirror_x`, `mirror_y` or `rotate_180`. |
| `variant` | An optional last column of a placement CSV, naming the rectangle its row places. Two rectangles of one group may share a size; a row without the column takes the first declared one. |

An invalid declaration gives no verdict: the verifier exits `2` with
`invalid_flexible` or `invalid_orientations`. A row naming no declared
rectangle is `unknown_variant`, and a selection that holds a leaf twice or
loses one is `duplicate_leaf` or `missing_leaf`; a violation that concerns a
leaf names it under `leaf` or `leaves`. See the
[case manifest](../README.md#case-manifest) and
[placement CSV](../README.md#placement-csv).
