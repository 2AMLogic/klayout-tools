# Where `parasitics_compute` spends its time on routed SG13G2 blocks (issue #12168)

Issue #12168 reports `parasitics_compute` still running after 27 minutes, on a
routed `sg13g2_stdcell` block of about 20k logic cells, on a loaded host. That
run was interrupted and its routed input was not published, so it could not be
replayed. This is a bounded profile of smaller routed blocks built for the
purpose. It says which pass dominates and how that pass grows; it does not
predict the reported block's run time.

## What was measured

- **Revision:** `e2573700e` plus the phase hooks of #12168. The hooks only
  report progress; the measured passes are unchanged.
- **Path:** `extract_routed_spef`, the extraction `request.post_route_spef` runs
  after detailed route, on the merged GDS and routed DEF (standard cells
  abstracted, DEF net names).
- **Blocks:** registered array multipliers, `klt synthesize` then
  `klt place-and-route` to `route` with `sg13g2_stdcell`, `typ_1p20V_25C`,
  40 % utilization, `seed: 1`, no `request.power` (so no fill and no power
  grid). OpenROAD `26Q3-1510-g6cb3f2b704`.
- **Timing method:** wall and extraction-thread CPU seconds taken at every
  phase change, by
  [`scripts/research/profile_parasitics_phases.py`](../../scripts/research/profile_parasitics_phases.py).
  Function-level counts come from a second run under `--cprofile`.
- **Host:** 16 vCPUs, shared, load average 35–115 while measuring. Read the CPU
  seconds and the shares; wall seconds include waiting for a core.
- **Completion:** every extraction reported below ran to completion.

### Replay

`mult.v` is `p <= a_q * b_q` with `a`, `b` registered into `a_q`, `b_q`
(16-bit operands and a 32-bit product for `mult16`, 32 and 64 bits for
`mult32`). The synthesis and P&R requests
are the usual ones with `hdl_toplevel: "mult"`, `clock_period_ns: 20.0`,
`floorplan: {method: "utilization", utilization_pct: 40, aspect_ratio: 1.0,
core_margin_um: 2.0, site: "CoreSite"}` and `io: {layer_h: "Metal3", layer_v:
"Metal2"}`. Then:

```bash
.venv/bin/python scripts/research/profile_parasitics_phases.py \
    .klt/place-and-route/mult.gds .klt/place-and-route/mult.def --top mult \
    --cell-lef $PDK_ROOT/ihp-sg13g2/libs.ref/sg13g2_stdcell/lef/sg13g2_stdcell.lef
```

## Results

| Workload | `mult16` | `mult32` |
| --- | ---: | ---: |
| DEF components / nets | 1,630 / 1,663 | 6,601 / 6,654 |
| Extracted nets | 2,544 | 10,154 |
| `vertical_coupling` items (`net-levels`) | 5,515 | 22,107 |
| Coupling capacitors written | 16,570 | 82,520 |
| Whole extraction, wall / CPU s | 44 / 33 | 810 / 277 |
| `parasitics_compute`, wall s | 35.6 | 715 |

CPU seconds by phase, and each phase's share of the phases' total:

| Phase | `mult16` | share | `mult32` | share | growth |
| --- | ---: | ---: | ---: | ---: | ---: |
| *(before the first phase)* | 0.35 | 1 % | 1.3 | <1 % | 3.6× |
| `ground_rc` | 6.09 | 22 % | 20.6 | 8 % | 3.4× |
| `vertical_coupling` | 18.61 | 68 % | 212.4 | 86 % | 11.4× |
| `coupling_merge` | 0.29 | 1 % | 1.4 | <1 % | 4.9× |
| `unmodelled_overlaps` | 1.94 | 7 % | 10.2 | 4 % | 5.3× |
| all others | 0.04 | <1 % | 0.30 | <1 % | — |
| **total** | **27.3** | | **246** | | **9.0×** |

The net count grew 4.0× between the two blocks.

On `mult32` the `vertical_coupling` count advanced at about 22 to 35 items a
second for its first ten minutes (15,845 of 22,107 after 658 s in the stage),
and the remaining 6,262 took under 30 s: a lower level under a sparsely used
upper level has little to be tested against. A straight-line estimate from the
count therefore ran long on this block. The heartbeat fraction shows progress
through the phase; it is not a time estimate.

## Reading the numbers

**`vertical_coupling` dominates, and it is candidate screening.**
`_accumulate_level_pair` tests every net on a lower metal level against every
net on the level above, in Python: on the 1,630-component block that is
6,362,944 bounding-box tests (with 6.4 million `Region.bbox()` calls to feed
them) for 14,590 overlapping pairs, about 0.2 %. The work grows with the
product of the net counts of two adjacent levels, so roughly with the square of
the block size.

**`ground_rc` is the next cost** and is per net, growing close to linearly.
Within it, the fragment square count (`_region_n_squares`) is about three
quarters under the profiler.

**`unmodelled_overlaps` is third.** The other phases are negligible on these
blocks. No `--critical-net` was given, so `lateral_coupling` and the
cross-layer rows had no work, and `--resistance-graph` was off.

## Limits

- Array multipliers with no power grid, no fill and no macros. A block with
  supply nets spanning the die has much larger `ground_rc` items and larger
  bounding boxes in `vertical_coupling`.
- Well below the reported size. If the vertical pass keeps growing with the
  square of the net count, a block three times `mult32` would spend around half
  an hour of CPU in that pass alone, the same order as the report. That is an
  extrapolation from two points, not a measurement.
- The vertical pass is a candidate for a spatial index. That is tracked in
  #12187 and is not part of #12168.
