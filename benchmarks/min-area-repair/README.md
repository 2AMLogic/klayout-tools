# Minimum-area repair benchmark

`klt place-and-route`'s post-route DEF→GDS merge did not finish on a block of
about 660,000 DEF components (issue #10927): it ran for about 94 minutes on
one thread before an external `timeout` ended it, and nothing said which
pass it was in. The curation of that issue measured `min_area_repair` on
synthetic layers and found its cost growing as violations × shapes. This
benchmark is the reproducible form of that measurement, and the measurement
behind the change of issue #10927: the pass now judges every candidate before
it inserts a patch.

## The cause

`_repair_one_layer` inserted each accepted patch into the top cell and judged
the next candidate with a touching query on the same cell. The merge hands the
pass a cell built by `copy_tree` of the DEF read. On such a cell the first
layer query after an insert rebuilds the cell's whole shape index (about
13 ms at 320,000 shapes with KLayout 0.30.14), so judging `v` violations
among `n` shapes cost `v × n`.

## The case

One met1 (`68/20`) layer at a 0.001 um database unit: `shapes` compliant
500 × 500 dbu squares on a 1000 dbu grid, and `violations` isolated
290 × 230 dbu rectangles in a free row above them. Each rectangle is
sky130's `L1M1_PR_MR` met1 landing (0.0667 um² against the deck's 0.083 um²
floor), with room to grow to its right, so every one is repaired. The layer
is built in Python, written as GDS and read back, then copied into a fresh
layout with `copy_tree`, the way the merge copies its top cell. The pass
reads the curated sky130 deck; nothing here needs a PDK install.

Two algorithms run over copies of the same layout and must draw the same
patches: `pass` is `repair_min_area` as shipped, `reference` the
insert-as-you-go loop it replaced, rebuilt from the pass's own candidate and
safety primitives.

## Run it

From the repository root. Each shape count is timed at 200 and at 2,000
violations, best of three runs.

```sh
uv run python scripts/min_area_repair_bench.py
uv run python scripts/min_area_repair_bench.py --json \
    > benchmarks/min-area-repair/results.json
```

The script exits `1` if the two algorithms ever draw different patches or
leave a violation behind.

## Results

[results.json](results.json): KLayout 0.30.14, Python 3.13.18, a shared
16-vCPU Intel Xeon Platinum 8488C host (load average 9 to 20 from other
jobs during the run), best of three.

Whole pass, 200 violations:

| shapes on the layer | reference | pass |
|---|---|---|
| 20,000 | 0.146 s | 0.092 s |
| 80,000 | 0.571 s | 0.347 s |
| 320,000 | 2.378 s | 1.480 s |

Those totals do not isolate the per-violation cost: a pass over one layer
always merges the whole layer twice, to find the violations and to
re-measure, and that part is the same for both algorithms. The marginal cost
per violation, the slope of the total between 200 and 2,000 violations, does:

| shapes on the layer | reference | pass |
|---|---|---|
| 20,000 | 0.78 ms | 0.06 ms |
| 80,000 | 2.62 ms | 0.06 ms |
| 320,000 | 9.44 ms | 0.08 ms |

The reference's cost per violation grows with the layer (12× for 16× the
shapes); the pass's does not. At 320,000 shapes and 2,000 violations the
whole pass takes 1.62 s, against 19.4 s for the reference.

For comparison, the curation measured the insert-as-you-go pass at 0.28 s,
1.03 s and 5.57 s for 200 violations at the three sizes, on a layout whose
construction was not recorded.

## What this does not show

The reported block's violation and shape counts are unknown, so this is not
proof that `min_area_repair` is where that run spent its 94 minutes. The
per-pass lines and the record file of issue #10927 name the pass on the real
block; see `docs/cli/place-and-route.md`, "Passes, progress lines and the
record file".
