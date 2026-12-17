# Flattened cross-unit diff benchmark

`klt diff --flattened` answers whether two streams draw the same geometry,
however they partition it into cells. When their database units differ, the
geometry is resampled onto the greatest grid both units land on exactly.
PR #9957 moved that resampling from KLayout's region scaling to a per-shape
placement in Python so that magnified, rotated and path outlines snap on the
comparison grid. On the common case that needs none of it -- an integer ratio
between the units and instances that only translate, turn by a multiple of 90
degrees or mirror -- that was four times slower (issue #9963). Each shape's
placement is an integer transform there, so KLayout's own scan is exact as
well, and `klt diff --flattened` takes it again for every layer without a
path.

## The case

Two GDS files, each a 100 x 100 array of one 10 nm square on a 20 nm pitch:
10,000 flattened shapes a side, one file at 1 nm and the other at 0.5 nm per
unit, so the comparison grid is 0.5 nm and the scale factors 2 and 1.

## Run the comparison

From the repository root. The three passes run on the same host, alternating,
and the script prints the median over `--repeats` runs after a warm-up.
[Published results](results.json)

```sh
uv run python scripts/flattened_diff_bench.py --repeats 7 --json \
    > benchmarks/flattened-diff/results.json
```

| Pass | What runs | Seconds | vs merge base |
|------|-----------|--------:|--------------:|
| `merge_base` | The geometry pipeline before PR #9957: KLayout scans, merges and scales each side | 0.077 | 1.00x |
| `native_scan` | `flattened_report` as shipped | 0.088 | 1.13x |
| `exact_placement` | `flattened_report` with every layer placed shape by shape | 0.403 | 5.22x |

Measured 2026-12-17 on an AWS dispatch worker (16 vCPU, shared), KLayout
0.30.14, Python 3.14.10, median of 7 runs. For the full report at the
revisions named in the issue, on the same kind of worker: merge base
`0f8a60dd7` 0.098 s and 0.102 s; PR #9957 head `910ffef1b` 0.485 s and
0.405 s. The shipped pass is back within about fifteen percent of the merge
base across repeated runs; what remains is KLayout's own merge and XOR of
10,000 boxes.

## What keeps it

`tests/test_layout_diff_flat_fast_path.py` fails if the per-shape placement
runs on this fixture at all, and requires the exact placement to take more
than twice as long as the shipped route -- a ratio, so a slow host still
passes. The same file checks that the two routes give the same report, and
that a magnified or finely rotated instance, a path, and bounds that would
overflow signed 32-bit storage still take the exact route.
