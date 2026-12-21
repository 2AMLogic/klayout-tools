# Abstract-cell extraction benchmark

`klt extract --abstract-cells` black-boxes every matched standard cell and
wires its pins back into the netlist, one probe per pin access point. On the
reported block -- one flat top cell of about 470k standard-cell instances,
72 % of them power-only fill and tap cells -- the stage ran past 91 minutes
with no evidence of which sub-step held it (issue #10074). This benchmark is
a reproducible stand-in for that block, built here rather than read from the
reporter's stream, and the measurements behind the pin-wiring change of
issue #10077.

## The case

One flat top cell of `rows x cols` standard-cell instances in a fill, fill,
tap, inverter cycle: three in four are power-only (`VPWR`, `VGND`), the rest
carry `A`, `Y`, `VPB` and `VNB` beside the rails. Each cell draws li1 pads
with their labels, mcon and met1 vias as via-definition cell instances, and
the nwell, active, tap and poly the abstraction erases. Alternate rows are
mirrored so like-named rails abut; met2 straps with vias on same-named rails
only distribute the supplies, so `VPWR` and `VGND` stay two nets; each
inverter drives the next one's `A` on met1. The curated sky130 deck extracts
it; nothing here needs a PDK install.

The default block is 160 x 160: 25,600 abstracted instances, 19,200 of them
power-only, plus 1,600 via-definition instances. The large block is
320 x 320: 102,400 abstracted instances, 76,800 power-only, 5,760 vias.
The original fixture has rectangular supply rails. The `--rail-stubs`
variant adds two local li1 tap stubs to every cell, so the merged supply
polygons have teeth along the rails. In the inverter the lower and upper
stubs use the same coordinates as in the fill and tap cells, so the upper
stub also joins `VNB` to `VGND`. Both passes report the tied-pin warning
on this variant.

## Run it

From the repository root. Two passes run over the same stream: `shipped`
is the extraction as it is, `direct_probes` asks `LayoutToNetlist.probe_net`
for every access point, as the wiring pass did before issue #10077. The
script stops if the two write different netlists.
The original rectangular-rail measurements are in
[results.json](results.json) (160 x 160) and
[results-large.json](results-large.json) (320 x 320).
The review recheck on the bounded cache is in
[results-box-recheck.json](results-box-recheck.json) (160 x 160),
[results-stubs.json](results-stubs.json) (80 x 80) and
[results-stubs-large.json](results-stubs-large.json) (160 x 160).

```sh
uv run python scripts/abstract_cells_bench.py --json \
    > benchmarks/abstract-cells/results.json
uv run python scripts/abstract_cells_bench.py --rows 320 --cols 320 --json \
    > benchmarks/abstract-cells/results-large.json
uv run python scripts/abstract_cells_bench.py --json \
    > benchmarks/abstract-cells/results-box-recheck.json
uv run python scripts/abstract_cells_bench.py --rows 80 --cols 80 --rail-stubs --json \
    > benchmarks/abstract-cells/results-stubs.json
uv run python scripts/abstract_cells_bench.py --rail-stubs --json \
    > benchmarks/abstract-cells/results-stubs-large.json
```

## What was measured

Original rectangular-rail measurements, before the review fix described
below. Seconds per phase, one pass on the written stream, read afresh.
Measured 2026-12-21 on an AWS dispatch worker, KLayout 0.30.14, Python
3.13.17. The rectangular fixture exercised the box-only fast path.

| Abstracted instances | Pass | Wall | `Netlist.dup` | `extract_netlist` | Dead metal | Pin wiring | `probe_net` calls | Probe seconds |
|---------------------:|------|-----:|--------------:|-----------------:|-----------:|-----------:|------------------:|--------------:|
| 6,400 | `direct_probes` | 1.20 | 0.134 | 0.195 | 0.311 | 0.237 | 19,220 | 0.143 |
| 6,400 | `shipped` | 1.02 | 0.110 | 0.190 | 0.243 | 0.180 | 6,436 | 0.049 |
| 25,600 | `direct_probes` | 8.33 | 4.106 | 0.890 | 1.121 | 1.123 | 76,820 | 0.712 |
| 25,600 | `shipped` | 7.11 | 3.315 | 0.847 | 1.060 | 0.797 | 25,636 | 0.251 |
| 102,400 | `direct_probes` | 96.09 | 76.158 | 4.120 | 5.171 | 5.768 | 307,220 | 4.033 |
| 102,400 | `shipped` | 84.57 | 66.756 | 3.904 | 4.992 | 4.036 | 102,436 | 1.495 |

Every phase but `Netlist.dup` grows roughly linearly with the instance
count:

- **`Netlist.dup` dominates and grows faster than the design.** Two calls
  copy the extracted netlist: the one that detaches it from the
  `LayoutToNetlist` at the end of `extract._extract_netlist`, and the spelling
  probe in `extract_netlist_write._record_writer_spellings`. In the
  `shipped` pass four times the instances cost 30x (6,400 to 25,600) then
  20x (25,600 to 102,400) there, against about 4x everywhere else: 11 % of
  the run at 6,400 instances, 47 % at 25,600, 79 % at 102,400. On KLayout
  0.30.14 the copy is superlinear in the subcircuits and nets of one circuit
  on its own -- a netlist of 40,000 subcircuits, four pins each and no nets,
  duplicates in 5.0 s, 20,000 in 1.3 s -- so the copy, not the wiring, is
  what a 470k-instance block waits on. That copy is KLayout's own, outside
  the pin-wiring change.
- **`LayoutToNetlist.extract_netlist`** clusters the routing stack: 4.1 s at
  102,400 instances.
- **Dead metal** asks `polygons_of_net` for every surviving net on each of the
  eleven routing layers: 5.2 s at 102,400 instances, most of it the anonymous
  stub nets of unrouted pins.
- **Pin wiring** is 6 % of the run at 102,400 instances, and 70 % of it is
  `probe_net`: 307,220 calls, one per access point. A probe's cost is set by
  the extracted netlist's size rather than by the point asked: on one layer
  of a million separate shapes, a probe costs 2.3 us against 500 nets and
  131 us against a million.
- The pre-erasure covers (`body_identity_cover`, `well_tie_cover`) and
  `collect_abstract_instances` stay under a second each at 102,400 instances.

The stand-in draws no signal routing beyond the inverter chain, so the
reported block's routing stack is the larger and its `extract_netlist` and
dead-metal phases take a share this fixture understates. `Netlist.dup`'s cost
is a function of the netlist alone, which this fixture reproduces: one
subcircuit per instance and two or more nets per unrouted pin.

## The change

Every fill and tap placement paid a full probe to be told it sits on the
same two rails as its neighbours. `NetPolygons`
(`extract_abstract_pin_join.py`) now answers a net that has already resolved
eight times on one probe layer from that net's own merged polygons, read
back once with `shapes_of_net`. A point a whole database unit inside one
of the indexed pieces has that net's shape under it and no other, so the
answer is the one the probe gives.

The original implementation tested an entire merged non-box polygon for
every cached point. With one tap stub per cell, the cost of that test grew
with the rail length. The review fix bounds the amount of geometry tested
per point. It retains at most 16 vertices per polygon, decomposes more
complex rectilinear polygons into boxes once, and indexes the strips at
least one grid cell (32 µm) long. A small non-box region is constructed
once during indexing. Each grid cell holds at most 32 candidate pieces.
Points outside the indexed pieces, at their edges, and on omitted geometry
still use the original probe. Complex angled polygons use direct probes
to avoid rounding at trapezoid boundaries.

### Recheck with non-box rails

Measured 2026-12-21 on a dispatch worker, KLayout 0.30.14, Python 3.12.3.
Each row is one pass on the same fixture as its paired row.

| Rail geometry | Abstracted instances | Pass | Wall (s) | Pin wiring (s) | `probe_net` calls | Probe seconds |
|---|---:|---|---:|---:|---:|---:|
| Rectangular | 25,600 | `direct_probes` | 16.304 | 2.052 | 76,820 | 1.336 |
| Rectangular | 25,600 | `shipped` | 12.731 | 1.548 | 25,636 | 0.540 |
| With stubs | 6,400 | `direct_probes` | 1.942 | 0.422 | 20,820 | 0.248 |
| With stubs | 6,400 | `shipped` | 2.119 | 0.377 | 6,674 | 0.095 |
| With stubs | 25,600 | `direct_probes` | 18.490 | 2.310 | 83,220 | 1.538 |
| With stubs | 25,600 | `shipped` | 13.956 | 1.735 | 26,114 | 0.476 |

The bounded cache reduces pin wiring by 11% at 6,400 and 25% at 25,600
instances on the stubbed rails, with equal netlist digests and warning
counts in both passes. The smaller block's overall wall time varies
between passes even though pin wiring is faster. The rectangular recheck
preserves the original probe count reduction, with 25% less wiring time.
The original 102,400-instance rectangular data above still records the
scaling of the dominant netlist-copy phase.

### Recheck with enclosing supply rings

An 80 x 80 `--rail-stubs` block was enclosed by two separate 1 um li1
rectangular rings, 4 um and 8 um beyond its bounding box. Eight two-pin
cells (`mylib__fill_0_ringtap`, which sorts ahead of the ordinary fillers)
land one pad inside each ring, so both rings are cached before the core is
wired. Kept whole, each ring was entered in every bucket of its empty
interior, and every core pin then paid a failed containment test against
both. A rectilinear polygon with holes is now split into its strips, and a
polygon kept whole enters only the buckets it touches. Four passes ran in
direct, cached, cached, direct order on one host:

| Code | Direct `wire_abstract_cells` (s) | Cached `wire_abstract_cells` (s) | Probes, direct / cached |
|---|---:|---:|---:|
| Rings kept whole | 0.156, 0.156 | 0.310, 0.327 | 20,840 / 6,694 |
| Rings split into strips | 0.165, 0.160 | 0.139, 0.142 | 20,840 / 6,694 |

All eight passes wrote the same netlist digest with one warning each.

## What keeps it

`tests/test_abstract_power_only_wiring.py` places a power-only cell on a
main supply, on a separate island, on a ground-named rail under both pads,
and with no rail or one rail, beside a signal-bearing cell, and checks each
placement's pin-to-net binding, the tied-pin diagnostic, the routing stubs
of the open pads, and the `klt lvs` power findings read from them. The same
file checks that the recurring rails are answered without a probe while the
pads that never recur keep theirs, that the direct probes write the same
netlist byte for byte, and that a point on a polygon edge is left to the
probe. The non-box regression exercises cached containment and decomposed
rail strips with a distinct net in the notch. It also covers an unfilled
notch, omitted stub geometry, grid boundaries and fallback when a bucket
is full. A complex angled polygon is excluded from the cache. The ring
regression warms two enclosing rings, closed and with a gap, and checks
that pins inside them resolve to their own pads with no containment test
and that no bucket inside the core holds a ring piece.
