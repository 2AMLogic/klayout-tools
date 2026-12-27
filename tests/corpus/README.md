# Test corpus

A small, checked-in corpus of open-licensed example layouts from the
sky130 and gf180mcu open PDK ecosystems, plus golden JSON fixtures for the
`klt` CLI. Used by the corpus-backed tests in `tests/test_corpus.py`.

Kept intentionally small (standard-cell-sized GDS files, tens of KB total) —
this is a public repo and the corpus is checked into git.

## Provenance

All files below are individual standard-cell GDSII layouts, downloaded
verbatim (unmodified) from the upstream repositories at the pinned commit.
Both source repositories are licensed **Apache License 2.0**, which permits
redistribution; the `LICENSE` text is unmodified and available at each
source repo linked below (also mirrored in this repo's root `LICENSE`
statement: the corpus files remain Apache-2.0, distinct from this repo's
overall MIT license — see "License note" below).

### sky130 — `tests/corpus/sky130/`

- **Source repo**: [google/skywater-pdk-libs-sky130_fd_sc_hd](https://github.com/google/skywater-pdk-libs-sky130_fd_sc_hd)
  (the `sky130_fd_sc_hd` high-density standard cell library, part of the
  SkyWater 130nm open-source PDK ecosystem)
- **Commit**: `ac7fb61f06e6470b94e8afdf7c25268f62fbd7b1` (2020-11-10)
- **License**: Apache License 2.0 (`LICENSE` at repo root)

| File | Upstream path | Size |
| --- | --- | --- |
| `sky130_fd_sc_hd__inv_1.gds` | `cells/inv/sky130_fd_sc_hd__inv_1.gds` | 3.6 KB |
| `sky130_fd_sc_hd__nand2_2.gds` | `cells/nand2/sky130_fd_sc_hd__nand2_2.gds` | 5.0 KB |
| `sky130_fd_sc_hd__buf_4.gds` | `cells/buf/sky130_fd_sc_hd__buf_4.gds` | 5.4 KB |
| `sky130_fd_sc_hd__dfxtp_2.gds` | `cells/dfxtp/sky130_fd_sc_hd__dfxtp_2.gds` | 12.4 KB |
| `sky130_fd_sc_hd__conb_1.gds` | `cells/conb/sky130_fd_sc_hd__conb_1.gds` | 3.4 KB |

Chosen for variety: a minimal inverter, a 2-input gate, a buffer, and a
D flip-flop (more cells/layers/shapes, exercising sequential-cell geometry).
`conb_1` (added for issue #1986) is the tie/constant cell whose poly
resistor is the real-gate-model positive control behind issue #1979 —
its checked-in `HI`/`LO` nets are the exact nets a real design's false
antenna violations were reported on (`tests/test_erc.py`'s "real corpus
cell" block replays them).

### gf180mcu — `tests/corpus/gf180mcu/`

- **Source repo**: [google/globalfoundries-pdk-libs-gf180mcu_fd_sc_mcu9t5v0](https://github.com/google/globalfoundries-pdk-libs-gf180mcu_fd_sc_mcu9t5v0)
  (the `gf180mcu_fd_sc_mcu9t5v0` standard cell library, part of the
  GlobalFoundries 180nm MCU open-source PDK ecosystem)
- **Commit**: `3781fd2951da6e3dc4600e52d997398a9463caeb` (2022-12-05)
- **License**: Apache License 2.0 (`LICENSE` at repo root)

| File | Upstream path | Size |
| --- | --- | --- |
| `gf180mcu_fd_sc_mcu9t5v0__clkinv_1.gds` | `cells/clkinv/gf180mcu_fd_sc_mcu9t5v0__clkinv_1.gds` | 2.2 KB |
| `gf180mcu_fd_sc_mcu9t5v0__and2_1.gds` | `cells/and2/gf180mcu_fd_sc_mcu9t5v0__and2_1.gds` | 3.1 KB |
| `gf180mcu_fd_sc_mcu9t5v0__dffnq_1.gds` | `cells/dffnq/gf180mcu_fd_sc_mcu9t5v0__dffnq_1.gds` | 7.4 KB |

Chosen for the same variety as the sky130 set: a clock-tree inverter, a
2-input gate, and a D flip-flop.

### License note

The corpus files above are redistributed under their original **Apache
License 2.0** terms (unmodified content, provenance recorded here per
Apache-2.0 §4). This is distinct from — and does not change — the MIT
license that covers the rest of this repository (`klayout-tools`' own
source code); only these specific upstream files carry the Apache-2.0
license.

## Pinned Tiny Tapeout DRC sample

[`tt_gf0p2_drc_sample.json`](tt_gf0p2_drc_sample.json) records the shuttle
and project commits, original authors and repositories for the two designs
selected for issue #5084, and the SHA-256 of each layout at those commits. PAL
is 1×2 in the live index; Dog Battle is 1×1. The layouts and Apache-2.0 source
archives are fetched at those commits, with license provenance recorded in the
cache manifests; they are not vendored here. Fetches use the corpus fetcher's
identifying User-Agent and one-second request pacing.

A layout is read from `raw.githubusercontent.com` first and, when that host
refuses it, from the GitHub contents API at the same commit (issue #11475: the
raw host's `503 Backend.max_conn` outlasted every retry twice). The workflow
passes its read-only `github.token` as `GH_TOKEN` for the authenticated rate
limit; the adapter sends it to `api.github.com` only. Whichever source serves
a layout, its bytes must hash to the sample's `gds_sha256` or the job fails
before DRC starts.

Run the same check as the PR workflow:

```bash
uv run --frozen python scripts/tt_corpus_sample.py
```

Live measurement on 2026-11-17, checkout `d87e226ba`, KLayout 0.30.12:
PAL passed in 118.798 seconds and Dog Battle in 67.967 seconds, both with
`status: clean` and zero violations (about 3.1 minutes DRC total on the
shared worker; CI timing may differ).

The adapter runs only `tt_corpus_run.py --stages drc`, prints per-design
wall time, and requires exactly the sample's records, exit zero, and clean
DRC envelopes with zero violations. A layout no source serves is an
infrastructure error, not a DRC result, and one whose bytes are not the
pinned content is a mismatch; neither starts DRC. Missing inputs, skipped
designs, timeouts, findings and partial coverage fail the check. This tests the
curated gf180mcu deck, not the foundry's full signoff runset. The workflow
allows 15 minutes total and bounds each design to 300 seconds, saving
manifests and JSON reports as artifacts even on failure. Extract/LVS await
the extract-timeout defect (#5893); the full Spot corpus run remains a
separate increment of #5084.

## Golden fixtures — `tests/corpus/golden/`

`tests/corpus/golden/<pdk>/<cell>.layers.json` holds the expected
`klt layers --format json` output (i.e. the `layers_report()` result) for
the corresponding corpus file, with the `file` field recorded as the
repo-relative path for readability.

Regenerate after adding/removing a corpus file, or after a deliberate
change to the `layers_report()` schema:

```bash
python tests/corpus/generate_golden.py
```

The `file` field is repo-relative on purpose: a host-absolute path here would
byte-compare clean only on the machine that generated it. CI's `Golden
artifacts (hash seed + path varied)` job regenerates these fixtures from two
checkouts at different filesystem paths under two different `PYTHONHASHSEED`
values and byte-compares, so both that and any set-iteration ordering fail
visibly -- see
[`docs/guides/golden-artifact-determinism.md`](../../docs/guides/golden-artifact-determinism.md)
(issue #2225).

## Machine-generated macro-scale fixture — `tests/corpus/place_and_route/`

Unlike every corpus file above (a single hand-drawn-scale standard-cell view,
downloaded verbatim from an upstream repo), `gcd.gds.gz` is **generated by
this repo's own tools** — the first real exercise of `klt drc`/`klt
precheck`/`klt layout-metrics`/`klt lvs` against machine-generated, macro-
scale, standard-cell layout rather than hand-drawn analog GDS (issue #436,
Phase 5 of [Epic #391](https://github.com/2AMLogic/klayout-tools/issues/391);
`klt lvs` added in issue #389).

- **Design**: the GCD (greatest common divisor) worked example RTL used
  throughout Epic #391 (`examples/functional-verification/gcd.v`), the same
  netlist `klt place-and-route`'s own docs (`docs/cli/place-and-route.md`)
  and worked example (issue #425 / PR #431) use.
- **Generated by**: `klt synthesize` (real Yosys 0.67+post) →
  `klt place-and-route` (real OpenROAD `26Q3-1278-g4421880472`, native
  `openroad` binary on `$PATH`, no Docker) against `sky130_fd_sc_hd`/
  `tt_025C_1v80`, `seed: 1`, `target_stage: "route"`, reaching
  `stage_reached: "route"` with a real DEF→GDS merge. `gcd.gds` was
  produced at `.klt/place-and-route/gcd.gds` and gzip-compressed here
  (`gcd.gds.gz`, ~107 KiB vs. ~749 KiB uncompressed — `klayout.db`'s
  `Layout.read()` reads gzip-compressed GDS transparently, no test-time
  decompression needed).
- **PDK install**: a real `volare`-fetched `sky130A` (`open_pdks`
  `c6d73a35f524070e85faff4a6a9eef49553ebc2b`), resolved via `$PDK_ROOT`/
  `$PDK` exactly as `klt pdk find` documents.
- **Resulting layout**: top cell `gcd`, 61 cells total (60 standard-cell/via
  library instances + the top), 4303 instances, 31 layers, ~96.7×96.7 µm
  die — a very different shape from every other corpus file here: dense
  (thousands of instances vs. a handful), one level of real hierarchy
  (top + per-cell library references) rather than a single flat cell, and
  routing-layer usage (`met1`-`met5`, vias) alongside device layers.
- **Verified against**: `klt drc`/`klt precheck`/`klt layout-metrics` (PR
  #443) and `klt lvs` (issue #389). The LVS check is a self-consistency
  round-trip (`docs/cli/lvs.md` → "Machine-generated macro-scale fixture"):
  inline-extracting the macro's own netlist (**4857 devices**, 2048 nets,
  541 pins) and comparing the layout against it reports `status: "match"`
  with every device matched on both sides (no silently-dropped devices at
  macro scale); a deliberately-corrupted variant (one standard-cell
  transistor's width changed) is caught as a `device.property` mismatch.
  **DRC-clean again as of issue #1443** — `violation_count: 0`. In between,
  issue #1420 added this deck's first `nwell`-layer rules and this
  fixture's abutting-row `nwell` geometry genuinely violated them (184
  violations, tracked as issue #1430); issue #1442 fixed the underlying
  `klt place-and-route` defect (an unconditional row-rail obstruction
  before routing, un-gating `filler_placement` even without
  `request.power`), and issue #1443 regenerated this fixture with that fix
  applied — filling every row gap is what actually closes the `nwell`
  violations, resolving #1430 as a side effect. `docs/cli/drc.md` →
  "Macro-scale, machine-generated (standard-cell) layout" has the full
  history, including the earlier, unrelated #995 false-positive fix
  (`diff.enclosing.licon.1`) that predates #1420's `nwell` rules entirely.
- **License note**: like the sky130/gf180mcu standard-cell corpus above,
  the merged GDS embeds real `sky130_fd_sc_hd` cell-view geometry from the
  SkyWater open PDK (Apache License 2.0) — the same license as
  `tests/corpus/sky130/` above; this file's provenance is recorded here per
  the same Apache-2.0 §4 obligation. `klt`'s own generated
  synthesis/place-and-route logic that produced it remains MIT-licensed,
  same as the rest of this repo.

Regenerating requires `openroad` on `$PATH` (or the `openroad/orfs` Docker
image), `yosys`, and a real `sky130A` PDK install — none of which are CI
dependencies (matching `klt place-and-route`'s own noted CI gap) — see
[`regenerate.sh`](place_and_route/regenerate.sh) for the exact, documented
steps. This is a **deliberate, reviewed** regeneration, like
`tests/corpus/generate_golden.py` / `tests/golden_metrics/
generate_golden_metrics.py` — never hand-edit the binary fixture.

Note that `gcd.gds.gz` carries **no power distribution network**
(`regenerate.sh`'s `gcd` request has no `request.power` block), which is why
each supply resolves to 17 disconnected per-row islands. That is deliberate,
and it is what `gcd-pdn.gds.gz` below exists to sit beside.

### `gcd-pdn` — the same design *with* a power grid (issue #2079)

`gcd.gds.gz` above is routed without `request.power`. That makes it a good
*negative* control — `docs/cli/power.md`'s worked example is built on its
17-islands-per-supply topology, and `klt lvs`'s `power_connectivity` block
correctly reports every standard-cell supply pin landing on its own
fragment. It makes it a poor fixture for anything that needs power delivery
to actually work. `gcd-pdn.gds.gz` is the *positive* control: the **same**
`examples/functional-verification/gcd.v` design, through the **same**
`klt synthesize` → `klt place-and-route` → DEF→GDS-merge pipeline, with a
real PDN requested.

Both are committed; neither replaces the other. Pick by what is under test —
power delivery (`gcd-pdn.gds.gz`) or anything else (`gcd.gds.gz`, whose
exact contents dozens of tests and docs pin numbers against, and which issue
#2079 deliberately left byte-identical).

- **PDN requested**: `request.power` with `power_net`/`ground_net` =
  `VPWR`/`VGND` (the library's own standard-cell pin names, deliberately
  not the `VDD`/`VSS` defaults, so this fixture's extracted net names match
  `gcd.gds.gz`'s and a consumer moving between them sees a change of
  *topology* only) and three straps, bottom-to-top:

  | layer | width µm | pitch µm | offset µm | followpins |
  | --- | --- | --- | --- | --- |
  | `met1` | 0.48 | 5.44 | 0 | yes |
  | `met4` | 1.6 | 27.14 | 13.57 | no |
  | `met5` | 1.6 | 27.2 | 13.6 | no |

  This is ORFS's own `platforms/sky130hd/pdn.tcl` standard-cell grid, not an
  invented geometry — the same three stripes `tests/test_place_and_route.py`
  pins as `_BASE_STRAPS`, whose `met1` entry `place_and_route.py`'s
  `_ROW_RAIL_STRAP` table already cites line-by-line. The met4/met5 straps
  are what tie the per-row met1 rails together; `pdngen` connects each
  consecutive pair (`met1`↔`met4`, `met4`↔`met5`).
- **Generated by**: real Yosys `0.33` (the native `/usr/bin` build
  `regenerate.sh` deliberately prefers over a WASI-sandboxed one) → real
  OpenROAD `26Q3-1278-g4421880472` (native binary on `$PATH`, no Docker)
  against `sky130_fd_sc_hd`/`tt_025C_1v80`, `seed: 1`, `utilization_pct:
  38`, `target_stage: "route"`, reaching `stage_reached: "route"` with
  `route_drc_violation_count: 0` and `antenna_violation_count: 0`. Response
  highlights: `utilization_pct: 53.2121`, `wirelength_um: 11592`,
  `worst_slack_ns: -1.93325` with 50 setup violations — the same
  doesn't-close-at-1.1 ns timing the gridless `gcd` run reports
  (`-1.94402` ns, 50 setup violations, per `docs/cli/place-and-route.md`'s
  own SPEF-STA ladder), so the PDN costs area and wirelength here, not
  timing. `power.pdn`/`power.global_connect` are both `true` and
  `power.row_rail.emitted` is `false` (a real PDN run does not need issue
  #1442's fallback obstruction).
- **PDK install**: a real `volare`-fetched `sky130A` (`open_pdks`
  `c6d73a35f524070e85faff4a6a9eef49553ebc2b`), same as `gcd` above.
- **Resulting layout**: top cell `gcd` (same top cell name — these are two
  routings of one design, told apart by file, not by cell), 69 cells, 4856
  top-level instances, 37 layers, the same ~96.7×96.7 µm die.
  `gcd-pdn.gds.gz` is ~117 KiB (~827 KiB uncompressed). The extra cells and
  layers over `gcd.gds.gz`'s 61/4303/31 are the PDN's own:
  `sky130_fd_sc_hd__tapvpwrvgnd_1` well/substrate ties, the four
  `sky130_fd_sc_hd__fill_*` masters, and met4/met5 strap + via geometry.
- **Verified against** (all four run by `regenerate.sh` itself, so a future
  regeneration cannot quietly lose them):
  - `klt drc --deck sky130`: `violation_count: 0`.
  - `klt extract --deck sky130`: zero `merged_net_labels[]` entries that
    combine a power-rail label with a signal label across 495 entries —
    i.e. no power/signal short (issue #1442's own defect class).
  - `klt lvs` **gate-level** (`klt extract --abstract-cells
    'sky130_fd_sc_hd__*' --def-net-names` on the layout side, this run's own
    as-built `verilog_path` on the reference side, per `docs/cli/lvs.md`'s
    "Digital gate-level LVS"): `status: "match"` and — the point of this
    fixture — `power_connectivity.status: "match"` across **1349**
    instances, with `expected_nets` declaring `VPWR`→`VPWR`,
    `VGND`→`VGND`, `VPB`→`VPWR` and `unchecked_expected_pins: []`. Each
    supply resolves to exactly **one** net. (`VNB` is deliberately not
    declared: no `sky130_fd_sc_hd` instance carries a probe-able `VNB` pin,
    so declaring it would only ever produce an `unchecked_expected_pins`
    entry.)
  - `klt power` with the full `met1`–`met5` + `via1`–`via4` stackup:
    **1 `VPWR` island and 1 `VGND` island** (500 nodes, 1594 edges, zero
    warnings) versus `gcd.gds.gz`'s 17 + 17. Pinned by
    `tests/test_power.py`'s
    `test_gcd_pdn_fixture_resolves_each_supply_to_one_island`, which also
    pins the discriminator: read through the two-metal `met1`/`met2`
    stackup the gridless fixture's test uses, *this* fixture reports 17
    islands per net too — the straps that connect the rows live on
    met4/met5, and `klt power` only sees the layers a spec declares.
- **License note**: same as `gcd` above — the merged GDS embeds real
  `sky130_fd_sc_hd` cell-view geometry (Apache License 2.0); `klt`'s own
  generated synthesis/place-and-route logic remains MIT-licensed.

Regenerated by the same [`regenerate.sh`](place_and_route/regenerate.sh),
which takes optional design-name arguments so one fixture can be rebuilt
without rewriting the others:

```bash
./tests/corpus/place_and_route/regenerate.sh gcd-pdn
```

### `mult8` — `tests/corpus/place_and_route/mult8/` (issue #938)

The third design of the `gcd`/`modexp`/`mult8` corpus trio Epic #700's own
Phase 2 native-routing survey (`docs/design/native-routing-survey.md` §5)
names as its measurement substrate — `gcd` (above) and `modexp` already
existed (`modexp` only as the legalizer spike's placement-stage DEF
fixtures, since removed in #9258 — see
`docs/design/native-legalizer-spike-results.md`); `mult8` had only ever been
regenerated through the lighter-weight `techmap`/`statime` spike pipelines,
not through `klt place-and-route`'s own full floorplan→place→cts→route flow.

- **Design**: the same purely-combinational 8x8 multiplier RTL used by issue
  #809's native-STA spike (`tests/corpus/statime/mult8.v`) — chosen there,
  and reused here, to complement `gcd` (sequential) with a register-free
  design (input-port-to-output-port paths only).
- **Clock port choice**: `mult8` has no real clock — "No handshake, no
  clock" per its own RTL header comment — but `klt place-and-route` still
  requires `constraints.clock_port` to name a real port once `target_stage`
  reaches `"place"` or later (no virtual/unconnected-clock support exists in
  this command today). `regenerate.sh` names an **output** port (`p[15]`,
  an arbitrary choice among mult8's 16 output bits) rather than an input:
  verified live that naming an input port instead (e.g. `a[0]`, which fans
  out through the entire multiplier tree) makes `clock_tree_synthesis`
  mistake that combinational fanout for a clock network and build a real,
  spurious buffer tree across it (utilization 39.6% → 68.6%, wirelength
  ~4.3k → ~10.1k µm in that trial) — a corrupted, unrepresentative fixture.
  An output port is a sink with no fanout inside the design, so naming one
  is a clean no-op: utilization/wirelength stay exactly at their
  post-placement values through `"cts"`, and `report_checks` correctly
  reports the whole design as unconstrained (`worst_slack_ns: 1e+39`,
  OpenSTA's own sentinel) — consistent with
  `tests/corpus/statime/oracle_results.json`'s own unconstrained OpenSTA
  boundary condition for this same design.
- **Generated by**: the same real Yosys → real OpenROAD (`26Q3-1278-
  g4421880472`, native `openroad` binary on `$PATH`, no Docker) →
  DEF→GDS-merge pipeline as `gcd` above, against `sky130_fd_sc_hd`/
  `tt_025C_1v80`, `seed: 1`, `target_stage: "route"`, reaching
  `stage_reached: "route"`. `route_drc_violation_count: 0` and
  `antenna_violation_count: 0` in the response (issue #938's own field).
- **PDK install**: a real `volare`-fetched `sky130A` (`open_pdks`
  `c6d73a35f524070e85faff4a6a9eef49553ebc2b`), resolved via `$PDK_ROOT`/
  `$PDK` exactly as `klt pdk find` documents.
- **Resulting layout**: top cell `mult8`, 45 cells total (44 standard-cell/
  via library instances + the top), 2499 instances, 29 layers, ~77×77 µm
  die — smaller than `gcd` (no sequential-cell/clock-tree overhead, per the
  clock-port choice above) but the same real macro-scale shape: dense,
  real routing-layer usage (`met1`-`met5`, vias). `mult8.gds.gz` is ~63 KiB
  (~435 KiB uncompressed).
- **Verified against**: `klt drc`/`klt lvs` (issue #938), the same
  self-consistency methodology `gcd` above uses. `klt lvs`: inline-
  extracting the macro's own netlist (**2274 devices**, 1109 nets, 307
  pins) and comparing the layout against it reports `status: "match"`, with
  every device matched on both sides and only the same deck-structural
  warnings (`device.body_unverified` + `topology`) `gcd`'s own self-compare
  carries. `klt drc --deck sky130` reports `violation_count: 0` on this
  issue #1443 regeneration (produced with the same #1442 row-rail fix
  `gcd` above was regenerated with, for consistency — this repo does not
  track `mult8`'s own pre-#1443 `nwell`-rule violation history the way it
  does `gcd`'s, since no test pins a `mult8` DRC count).
- **License note**: same as `gcd` above — the merged GDS embeds real
  `sky130_fd_sc_hd` cell-view geometry (Apache License 2.0); `klt`'s own
  generated synthesis/place-and-route logic remains MIT-licensed.

Regenerated by the same [`regenerate.sh`](place_and_route/regenerate.sh) as
`gcd` — the script now loops over both designs (never a one-off hand edit).

### `modexp_canary.gds.gz` — a real fleet-canary routed digital block (issue #1322)

Unlike `gcd`/`mult8` above (`klt`'s own in-repo worked-example netlists),
`modexp_canary.gds.gz` is **vendored verbatim** from
[`2AMLogic/sky130-modexp`](https://github.com/2AMLogic/sky130-modexp), a
separate, real fleet-canary repo — this closes epic #712's acceptance
criterion 3 ("validated ... on a real routed canary"), which the `gcd`
fixture above (`klt power`'s own worked example, `docs/cli/power.md`) does
not by itself satisfy.

- **Source repo**: [2AMLogic/sky130-modexp](https://github.com/2AMLogic/sky130-modexp)
  (public, Apache License 2.0, `LICENSE` at repo root — same license as
  `gcd`/`mult8`'s own upstream `sky130_fd_sc_hd` cell-view geometry above,
  so redistribution here needs no separate license note beyond "License
  note" below).
- **Upstream path**: `layout/modexp.gds`, commit
  `40d27373d909442f7881006cb165f2c25a06b9c0` (2026-08-22).
- **Provenance** (`sky130-modexp`'s own `layout/README.md`): produced by a
  real `klt synthesize` (Yosys) → `klt place-and-route` (OpenROAD
  `26Q3-1260-g06a5a02279`, via the pinned `openroad/orfs:26Q3-296-
  gda37dce1c` Docker image) run against `flow/par-modexp.json` —
  `sky130_fd_sc_hd`/`tt_025C_1v80` (nominal corner), 100 MHz clock
  constraint, `seed: 42`, `target_stage: "route"`. sky130A PDK: `open_pdks`
  commit `c6d73a35f524070e85faff4a6a9eef49553ebc2b`.
- **Resulting layout**: top cell `modexp`, 718 cells (an order of
  magnitude more than `gcd`'s 61), die area 21969.2 µm² — a real,
  larger-scale digital block, not a toy.
- **What it does *not* contain**: like `gcd`/`mult8`, no tapcell insertion,
  no power-grid (PDN) generation, no metal fill — `klt place-and-route`'s
  documented v1 scope (`request.power` was not given for this run either).
  Unlike `gcd`/`mult8` as regenerated by issue #1443, this vendored fixture
  predates and is unaffected by issue #1442's row-rail-fallback fix, so it
  has no filler-cell insertion at all (`gcd`/`mult8` now get *some* filler
  cells via that unconditional row-rail fallback, closing gaps within each
  row's own rail, but still no full PDN). This is exactly why `klt
  power` (see `docs/cli/power.md`) resolves this design's `VPWR`/`VGND`
  nets into hundreds of small disconnected islands rather than one mesh —
  see `tests/test_power.py`'s "Acceptance: a real fleet canary" section.
- **Verified against**: `klt power` (issue #1322, Phase 2 of epic #712) —
  extraction (216 `VPWR` / 228 `VGND` islands), a full IR-drop solve
  (worst-case droop grounded in `sky130-modexp`'s own measured `estimated
  power 0.876 mW` figure), and an EM current-density verdict against real
  sky130 `DCCURRENTDENSITY` limits — all `pass`/clean. **Not yet** run
  through `klt drc`/`klt lvs` from this repo (that signoff work belongs to
  `sky130-modexp`'s own repo and Epic #700's phase tracking, per
  `docs/design/sky130-modexp-canary-signoff-status.md` — this fixture is
  vendored here only for `klt power`'s own canary validation, not as a
  general-purpose DRC/LVS corpus entry).
- **License note**: same as `gcd`/`mult8` above — the merged GDS embeds
  real `sky130_fd_sc_hd` cell-view geometry (Apache License 2.0), and
  `sky130-modexp`'s own repo (the RTL, flow scripts, and `klt`
  invocations that produced this GDS) is itself Apache-2.0 — no
  separately-licensed content to reconcile.

Not regenerated by `regenerate.sh` (that script only reproduces `klt`'s own
in-repo `gcd`/`mult8` worked examples) — re-vendor by re-downloading
`layout/modexp.gds` from `sky130-modexp`'s `main` branch and re-running
`gzip -9`.

## STA-spike fixtures — `tests/corpus/statime/`

Mapped structural netlists (`gcd`, `mult8`, `modexp`) and an OpenSTA oracle
snapshot backing issue #809's native-Rust gate-level static-timing spike —
see [`statime/README.md`](statime/README.md) for what they are and
`native/statime/README.md` for the go/no-go result they back (**Go**,
documented there).

## Observability-spike fixtures — `tests/corpus/synth_observability/`

A small original RTL state/probe design (`obs_core.v`, MIT, this repo), its
explicit observation-free wrapper (`obs_core_func.v`), and the reproduction
driver (`run_experiments.py`) backing issue #2746's synthesis
observability negative-control design spike — see
[`synth_observability/README.md`](synth_observability/README.md) for how to
rerun it and
[`docs/design/synthesize-observability-spike.md`](../../docs/design/synthesize-observability-spike.md)
for the recorded results and recommendation. No test collects these files;
the driver writes only to a caller-supplied scratch directory.

## Adding a new corpus file

1. Download the file into `tests/corpus/<pdk>/`, verifying the upstream
   license permits redistribution (Apache-2.0 / similarly permissive).
2. Record its provenance in the table above (source repo, pinned commit,
   license, upstream path).
3. Run `python tests/corpus/generate_golden.py` to generate its golden
   fixture.
4. `tests/test_corpus.py` picks up new corpus files automatically (it
   globs `tests/corpus/<pdk>/*.gds` / `*.oas`).

## Related: golden-metrics fixtures

The golden fixtures here pin a `klt` verb's **full** JSON response
byte-for-byte. For a narrower, **tolerance-banded scalar-metric** regression
net (device counts, cell/instance counts, DRC violation counts, ...) — the
right bar for a metric drifting slightly without the underlying geometry
becoming byte-different — see [`tests/golden_metrics/README.md`](../golden_metrics/README.md)
(issue #248).

## Tiny Tapeout corpus fetch cache (Epic #520 Phase 1.A, #5081)

`scripts/tt_corpus_fetch.py` walks a Tiny Tapeout shuttle index, filters by
PDK, and fetches each design's source archive (and GDS, when the index or a
`--gds-url-template` names one) at its pinned commit into a content-addressed
cache with a per-design provenance manifest (repo, commit, shuttle, PDK,
license, fetch time). Designs with no readable license are marked `excluded`.
A second run makes zero network requests (`--refresh-index` re-downloads the
mutable shuttle index). The real index has no `pdk` field, so the PDK is
derived from the shuttle id (`tt06` -> sky130A, `ttgf*` -> gf180mcuD); a
`--pdk` that matches no project exits 3 instead of reporting an empty success.
The seeds in `synth_e2e_validation/` and `place_and_route_tt_validation/`
already draw their designs from the same `tt06.json` index; they are
referenced, not migrated, and this tool does not rewrite their records.
Offline tests: `tests/test_tt_corpus_fetch.py`, against
`tests/fixtures/tt_corpus/tt06_index_captured.json` (a captured slice of the
real index; hand-written cases are marked `"_synthetic": true`).

## Tiny Tapeout corpus regression runner (Epic #520 Phase 1.B, #5082)

`scripts/tt_corpus_run.py --shuttle <id> --cache-dir <dir>` runs `klt drc`,
`klt lvs` and `klt extract` over the designs `tt_corpus_fetch.py` cached and
writes one JSON record per (design, stage) at
`<cache-dir>/runs/<shuttle>/<macro>/<stage>.json`: `outcome`
(`pass`/`findings`/`error`/`timeout`/`crash`/`skipped`), `exit_code`,
`duration_s`, `stderr_tail`, `tool_version`. A crash or timeout in one design
never stops the run, and nothing is dropped: excluded designs, designs with no
GDS, and LVS without a reference netlist (`--reference-dir`, `<macro>.spice`)
get `skipped` records with a `reason`. A rerun skips pairs that already have a
record (`--retry` redoes errors/timeouts/crashes, `--force` redoes all).
Offline tests: `tests/test_tt_corpus_run.py` (injected runner, 6-design fixture).

## Tiny Tapeout corpus defect triage (Epic #520 Phase 1.C, #5083)

`scripts/tt_corpus_triage.py --shuttle <id> --cache-dir <dir> [--markdown]`
clusters the non-passing records from `tt_corpus_run.py` by signature
(`stage|outcome|normalized error`; for `findings`, the sorted DRC rule ids or
LVS mismatch categories, not counts). Each cluster carries a count, up to 3
cheapest-to-reproduce exemplars with attribution (repo, pinned commit, SPDX
license from the 1.A manifest), the exact `klt` reproducer, and a drafted issue
body. It never files issues: drafts are for human/Curator confirmation.
Offline tests: `tests/test_tt_corpus_triage.py`.

### Full GF180 corpus on Spot (#5084)

The 108 rows in `tt_gf180_slots.tsv` correspond to 24, 52 and 32 slots in
the [pinned shuttle indexes](https://github.com/TinyTapeout/tinytapeout-index/tree/dfa8764c60911bd85ec42b9c30572c747cb81444/index).
Each row records the indexed project URL and commit, the SPDX identifier and
Git blob of its recognized root license, and the SHA-256 of its individual
layout where available. Source URLs are preserved as indexed, including
tinyQV's GitHub SSH spelling. The job only downloads public HTTPS assets.

The first shuttle published a combined macro. Its 24 slots have explicit
skips, including the pad test with no indexed project. Two designs on later
shuttles have no recognized root license at the project pin. The other 82
use 80 individual OASIS files at the shuttle commits and two ROMs extracted
from the tapeout release archives. The job checks both archive and member
digests. The p2 release precedes the pinned shuttle by four commits and has
the same 52 project tuples. [p2 comparison](https://github.com/TinyTapeout/tinytapeout-gf-0p2/compare/7416232bbc6b59ebd6b3665de3b2da161c1819d3...622aa779a5e7cf4c1007c6f6ad939678d21897b0)

Use the existing 2am heavy repo-script submitter from an attended submit
host. Run from the klayout-tools checkout containing the committed payload.
Each heavy instance runs one serial DRC process and one serial extract
process concurrently, in separate work directories. The plan reserves 300
seconds per stage on every eligible slot and 900 seconds per job for setup
and collection. Four shards fit the 7200-second job cap. The plan prints runtime bounds in seconds. Price
the actual instance choices, preflight and interruption retries against
the campaign's remaining $20 before each submission.

```sh
python3 scripts/tt_corpus_batch.py plan --count 4 --timeout-s 300 \
    --job-timeout-s 7200 --overhead-s 900
commit=$(git rev-parse HEAD)
short=$(git rev-parse --short=12 HEAD)
index=0  # includes the previously measured Dog Battle DRC control
python3 "$TWO_AM/infra/aws/repo-script-submit.py" --dry-run \
    --source-dir . --commit "$commit" --repo 2AMLogic/klayout-tools \
    --issue 5084 --group "gf180-5084-$short-$index" \
    --image-profile heavy --capacity spot --profile batch-runner-submit \
    --script scripts/tt_corpus_batch.py --shard "run $index/4 --timeout-s 300" \
    --timeout 7200 --output build/tt-gf180-corpus --out "groups/$index"
```

Use the reviewed command without `--dry-run` for the admitted preflight
group. Verify its job, baked klt version, the clean DRC control, and its fleet
ledger charge before admitting additional indices. A successful first shard
counts toward the four. Use unique group IDs for new submissions. The fleet
submitter can collect an existing group again with `--collect GROUP --out DIR`.
Preserve its group, run, status and billing records for each launch attempt.

```sh
python3 scripts/tt_corpus_batch.py collect --commit "$commit" --count 4 \
    --out build/tt-gf180-report groups/{0,1,2,3}
```

The collector checks all 216 expected stage records across the four shard
assignments. The report includes each outcome, duration, envelope, attribution,
per-shuttle triage, and job provenance. Report campaign spend from the fleet
billing records alongside these outputs. Script wall seconds exclude instance
startup. Cross-reference existing tool defects such as #5893 when reviewing
the triage drafts.

#### Campaign record, November 25–26, 2026

The first campaign ran the catalogue as five shards (`--count 5`, shard
arguments `run I/5 --timeout-s 300`) rather than the four in the example
above. With four, two shards plan to the full 7200 seconds; with five, each
plans to at most 6000. Every job allowed one paid launch. Spot reclaimed
two of the five original jobs before they wrote output. Each had used its
one paid launch, so both shards were resubmitted under new group IDs from
the same commit and source archive. Seven paid launches produced all 216
stage records. The outcomes,
per-design durations, provenance, cost estimates and defect links are in
[`docs/reports/tt-gf180mcu-corpus-run.md`](../../docs/reports/tt-gf180mcu-corpus-run.md).

## Tiny Tapeout synthesis benchmark (Epic #520 Phases 2 and 3)

The Phase 2 data and its attribution are checked in here. They are digests
and counts, not vendored design source.

- `tt06_sky130_sample.json` pins the four `tt06` sky130A designs and the
  clock rate the shuttle index records for each.
- `tt06_sky130_attribution.json` records each design's title and author.
- `tt_sky130_baseline.json` records the baseline instance counts, cell
  areas, worst setup slack where the indexed clock gives one, and the tool
  pins.
- `tt_sky130_optimized.json` records the proof-gated result of one ABC
  configuration per design, or the reason the design is excluded, with
  the setup slack beside the area.
- `tt_sky130_wide_sample.json` is the wide sample of issue #8183: the 40
  designs a seeded draw (`klt-tt-wide-v1`) takes from the pinned `tt06` and
  `tt07` indexes, each with its shuttle, repository, pinned commit, title,
  author, tiles and analog pins, plus the draw rule and index hashes.
- `tt_sky130_wide_baseline.json` records the wide baseline: instance count,
  area, source digest and license per measured design, the exclusion reason
  per excluded design, the distribution of count and area, and the tool pins.
- `tt_sky130_authors.json` records each design's authors' submitted
  synthesis figures beside klt's default result, with the signed
  differences, or the reason the design is excluded.
- `synth_recipes/` records the recipe set the sweep compares: a manifest
  with one ABC script file and its SHA-256 per recipe, plus the default
  flow, which carries no script. Recipe one is the configuration of
  `tt_sky130_optimized.json`.
- `tt_sky130_recipes.json` records the proof-gated result of every recorded
  recipe per design and the recipe with the smallest proven mapped area.

[`docs/guides/tinytapeout-benchmark.md`](../../docs/guides/tinytapeout-benchmark.md)
is the harness README: the exact commands, pins and tool versions that
reproduce a reported number, the attribution of every design, and the status
of the upstream offers. `tests/test_tt_benchmark_attribution.py` keeps that
page and these files in agreement.
