# Live run: `parasitics_compute` of the #9312 shape before and after #9491

Issue #9372 located the ~30 minutes of a `klt place-and-route` with
`post_route_spef` on a hand-mapped sky130 `top`: `parasitics_compute`, 95%
of the pass, 84% of its sampled time in two per-fragment lookups that
intersected every conductor fragment with the net-wide and the layout-wide
regions. PR #9491 windowed those two lookups and shipped on a synthetic
speedup alone. The operator returned the issue to the build queue for a live
Spot run recording the real speedup. This record is that run, as a
`repo-script` job on the Spot batch fleet. Nothing below is asserted from a
synthetic fixture.

On one `m6i.4xlarge`, over one routed design, with two wheels that differ in
the one module #9491 changed:

| | control (the fix reversed) | after (the fix) | |
|---|---|---|---|
| `parasitics_compute` | **1,849.9 s** | **388.6 s** | **4.76x** |
| the whole `run_extract` call | 2,004.0 s | 534.1 s | 3.75x |
| `parasitics_compute`'s share of the call | 92.3% | 72.8% | |

The stage is 0.21 of the control's on the same host and 0.23 of the issue's
~1,690 s baseline. The two legs wrote the same SPEF, net by net, and the same
parasitics report. A second run on another instance gave 1,830.7 s and
391.7 s (4.67x).

## 1. Inputs (cited by content hash)

The netlist the issue measured was hand-mapped and never committed, so the
job regenerates a stand-in with the same cells, the same count and the same
macro: `top.v`, sha256
`7d6014e93393695be79254b6caf72bcaddb790a1475cd9af968705719a175748`
(9,441 bytes), built by `scripts/_sky130_sram_spef_checks.build_top_netlist`.
It instantiates 120 `sky130_fd_sc_hd` cells -- 48 `dfrtp_1`, 51 `buf_1`, 16
`inv_1`, 5 `conb_1` -- around one `sky130_sram_1kbyte_1rw1r_32x256_8`
(`u_sram`), an undeclared leaf. Buffers carry the address and data-in
paths, output registers both data-out ports, `conb_1` cells the write mask
and the read-port select. It is structural and constant-free (the flow's
netlist pre-flight accepts it), and its connectivity is not the issue's.

The place-and-route request is the #9312 shape: an explicit 700 x 560 um die,
a core on the `unithd` site grid, the SRAM at (110, 92.48) um with a 3 um
halo, `sky130_fd_sc_hd` at `tt_025C_1v80`, a 20 ns clock on `clk`, `seed: 1`,
no `power`, `post_route_spef: true`, `post_route_sdf: true`. The SRAM's `lef`
and `gds` are the PDK's, re-hashed by the job before the request was
written:

| View under `sky130A/libs.ref/sky130_sram_macros/` | sha256 | Bytes |
|---|---|---|
| `lef/sky130_sram_1kbyte_1rw1r_32x256_8.lef` | `2dd60da7615f36d95ae528f463accbc75f19d3e7c14faf356d58714953b44499` | 25,701 |
| `gds/sky130_sram_1kbyte_1rw1r_32x256_8.gds` | `1424784045e30874cbef7669518cfa1eece6259407bdc39d8a807476416be439` | 9,568,198 |
| `lib/sky130_sram_1kbyte_1rw1r_32x256_8_TT_1p8V_25C.lib` | `f36f91f35700d936c1c82aeaffed0084b938aceed60551588ae9a02cbd706f56` | 15,919 |

The macro's `lib` is keyed `default`: the SRAM publishes one liberty, and a
map with no entry for a swept corner is refused since #9346, which postdates
the issue's run.

## 2. Tool identity

Two wheels, each in its own throwaway venv with `klayout==0.30.14`, the
engine both commits' `uv.lock` pins. `klt version --format json` inside each
venv agrees with its wheel's `_build_info` on every field.

| Wheel | Version | Built from | sha256 |
|---|---|---|---|
| after | `0.10.10.dev90+gd20773754e8b` | `d20773754e8bb772dcdb71efc6306a3a32813234`, `dirty` false | `4adff1fd2b5c55a485decbd99ae392fd57190d6de688ffb6e9087ae25e07b25b` |
| control | `0.10.10.dev91+gcd516f7e3129` | `cd516f7e31292256101ed0d7338f17d6015e3b7a`, `dirty` false | `4ddf0d792f5a20b5195cc90a62007549b93a6dff516d2fd32ccbaa9cafed77bb` |

- **after** was built from the submitted commit `d20773754`.
  It contains the driver, tests and `scripts/README.md` entry as they
  stood for the second run. Only `scripts/` and `tests/` differ from
  `main` at `ecc149b262ec`. `src/`, `pyproject.toml`, `uv.lock` and
  `hatch_build.py` are byte-identical to that `main`. The driver refuses a
  `klt` that does not report the submitted commit, so the image's own
  baked `klt` (`0.10.0`) was never run.
- **control** is that commit with #9491's change reversed: the diff
  `265f3e0b^1..265f3e0b` to `src/klayout_tools/extract_fragment_resistance.py`
  applied backwards and committed on top (4 insertions, 28 deletions).
  `_touching_region_index.py` stays, because `extract_poly_dead_end.py` and
  `extract_poly_endpoint_geometry.py` import it since #9918.
- **The two installed packages differ in exactly one file.** The job hashed
  every file of `klayout_tools` in both venvs, less `_build_info.py` and the
  bytecode caches: `wheel_diff` is `["extract_fragment_resistance.py"]`.
  This check identifies the changed module. Applying the reverse patch
  above to the submitted source gives the expected control module SHA-256
  `c01b10e5514981c1c7a176f9b7afda3342127954ec81e662fa61174bbb05ad30`.
- OpenROAD `26Q4-1310-g98c6045c72`, `/usr/local/bin/openroad`, the heavy
  image's pin (ORFS `7bf5a814e47c`). The issue's runs were `26Q3-1510-g6cb3f2b704`.
- PDK `sky130A`, open_pdks `f6eeac7dad085ffcc829ccfd721f7b4ce39edcf7`, from
  the image's own `/opt/pdk` (the harness exported `PDK_ROOT` for the
  declared `--needs pdk:sky130A`); `klt pdk find` resolved it there.

## 3. Run configuration

| | |
|---|---|
| Job | `repo-script` group `rs-20261221T070559Z-d2077375`, one shard `rs-20261221T070559Z-d2077375-s00`, `--wait-for-capacity 600`, `--needs tool:openroad --needs pdk:sky130A` |
| Instance | `i-05cb5501fcba1f46c`, `m6i.4xlarge` (16 vCPU, 8 physical cores), `us-east-1f`, Spot, never reclaimed (`retry_count` 0) |
| Image | `ami-0acb2e711dd62cf72`, the heavy batch image built 2026-12-11T21:03:51Z, pin digest `47c3d107a417beff27327346a3d85ae7d7d046ddde2a7e4672d0ab9e36259b18` |
| Window | 2026-12-21T07:11:57Z to 07:59:13Z (2,836 s). Driver 2,816.2 s, `exit_code` 0; the CPU was 6.2% busy over the window (one thread) |
| Source tarball | `sha256:aea0dd625837e350038c88d82f26f85dde8916dbd24b028e89044b3f5ffe1755`, 18,941,783 bytes |
| Python | 3.12.3 |

The tarball carries this repository's `scripts/` as committed at
`d20773754` and `dist/after/<wheel>` and `dist/control/<wheel>`; the
instance cloned nothing.

Two legs ran, in this order, through the real `klt place-and-route` in
process (`scripts/_sky130_sram_spef_leg.py`):

- **after** -- the fixed wheel, a fresh run of the request: floorplan through
  route, the 16-corner sweep, the merge, then the `post_route_spef` pass
  with its OpenSTA session and SDF. 715.8 s.
- **control** -- the control wheel over the same routed design with
  `--resume`. The response reports `resumed_stages` `floorplan`, `place`,
  `cts`, `route`: every stage checkpoint was reused, so only the DEF-to-GDS
  merge and the pass ran again. 2,076.1 s.

The instrument is the pass's own `run_extract` call, not a copy of it. The
leg wraps `klayout_tools.extract.run_extract` for the duration of the run
so that the call the pass makes gets `progress=True` -- the same instrument
the issue's baseline used, which adds the per-stage `timing` object and the
stderr narration -- and keeps that object and the parasitics report when the
pass drops them. The call both legs made, as recorded: `parasitics=True`,
`def_net_names=True`, `declared_pins` 106, `def_net_connections` 349 nets,
`abstract_cell_patterns` 438 (the SRAM and the 437 `MACRO`s of the cell
LEF), `abstract_cell_lef_paths` the SRAM's LEF and the cell LEF,
`pdk_variant` `sky130A`, `pdk_root` `/opt/pdk`.

## 4. The routed design

Read off the after leg's response and the extraction it timed:

| | |
|---|---|
| Flow | `status: ok`, `stage_reached: route`, OpenROAD one thread per stage |
| Instances after CTS and repair | 261 standard cells (the netlist has 120), 109 `diode_2` from antenna repair, 16,649 fillers, one SRAM |
| Area | die 392,000 um2, core 361,967 um2, utilization 53.4% |
| Routing | wirelength 79,322 um, `route_drc_violation_count` 0, `antenna_violation_count` 4 (after repair) |
| Timing, in-flow estimate | worst setup slack 5.69731 ns (`ss_n40C_1v28` of 16 swept corners), worst hold slack 10.3717 ns, 0 setup and 0 hold violations, clock skew 0.153 ns |
| Warnings | two: `request.power` omitted, and the `power.row_rail` fallback (#1442) |
| `top.def` | sha256 `164dec41ec2397e2c190d5133eb3d452a62ac7d858372a5c137d161c8da04df8`, 1,857,212 bytes |
| `top.gds` | sha256 `28edde4f02fabbd6553705366f77e778ac86ddb418353731e3bc055f82b49066`, 11,342,174 bytes, dbu 0.001 um |

The control leg's `top.def` and `top.gds` hash the same: it re-merged the
after leg's routed DEF, and the merge is deterministic. So did both files
in the first run, on another instance: the flow is deterministic at `seed: 1`
with one thread.

## 5. Timings

Per-stage exclusive wall seconds of the pass's `run_extract` call, from the
`timing` object each leg captured (the stderr narration agrees line for line:
`parasitics_compute finished in 1849.9s`, `in 388.6s`).

| Stage | control | after |
|---|---|---|
| `read_layout` | 0.055 | 0.054 |
| `device_extraction` (exclusive: recognition outside the two stages nested in it) | 56.361 | 56.810 |
| `l2n_extract_netlist` | 29.802 | 28.890 |
| **`parasitics_compute`** | **1,849.904** | **388.647** |
| `parasitics_inject` | 0.436 | 0.473 |
| `netlist_write` | 0.197 | 0.204 |
| `netlist_hash`, `netlist_normalized_hash` | 0.009 | 0.009 |
| unattributed (report assembly and the like) | 67.218 | 59.018 |
| whole call | 2,003.983 | 534.107 |

- Same host, same routed DEF, same merged GDS, one module apart:
  `parasitics_compute` 1,849.904 s to 388.647 s, **4.76x**; the ratio is
  0.2101.
- Against the issue's baseline of 1,690.4 s (a loaded shared host, its own
  netlist, the 12-07 code): the after leg is **0.2299 of it**.
- The Spot control took 9–10% longer than the issue's 1,675.8–1,690.4 s.
  The regenerated design had 909 parasitic nets compared with the original
  655. Host load and tool versions also differed, so these runs cannot
  isolate the effect of the host.
- Everything outside `parasitics_compute` is unchanged within noise: the
  whole-call speedup (3.75x) is the stage's, discounted by the roughly 150 s
  the rest of the call costs both legs.

**The first run** (`rs-20261221T060610Z-cb6e49eb-s00`, `i-03c072bbe6ddfba83`,
`m6i.4xlarge`, `us-east-1d`, 06:07:07Z to 06:53:52Z, 2,805 s; after wheel
`0.10.10.dev89+gcb6e49eb879d` from `cb6e49eb879dabdc2ba2a8577c18f3fad65ee984`,
control `0.10.10.dev90+gcbf5ca7462bf`) measured the same shape with the
same route (identical `top.def` and `top.gds`):

| | control | after | |
|---|---|---|---|
| first run | 1,830.741 s | 391.666 s | 4.67x |
| this run | 1,849.904 s | 388.647 s | 4.76x |

Run to run on two instances: +1.0% on the control, -0.8% on the after leg.

## 6. The two legs wrote one extraction

| | control | after |
|---|---|---|
| `status` / `device_count` / `net_count` | `extracted` / 0 / 909 | the same |
| abstracted cells | 22 masters, the SRAM's 123 pins among them (`in_cell_labels`) | the same |
| `top_route.spef` | 349 `*D_NET` blocks, 913 `*CONN` entries, 7,033.346 fF in total | the same |
| SPEF body (`*PORTS` and `*D_NET` blocks) | sha256 `ce72807210a61ff62ba5aa9dc018c85c66d1a903f6f8be1d314eb534ce5b934c` | the same |
| parasitics report, canonical JSON | sha256 `4e46da8f8ac26825db8fee8980012fae508ca5782ca4fb07018ee45793309a73` | the same |
| `top_route_parasitics.spice` | sha256 `ccdecdfb0f4497a41ded553bf3acad2b52efc36d36d35c58573969b38e055bf8` | the same |
| `spef_sta` | worst slack 9.15314 ns, TNS 0, design nets 351 / 351 annotated, `annotation_complete: true` | the same |

The whole-file SPEFs differ in one header line, `*VERSION`, and the SDFs in
their timestamp. Every `*D_NET` block compared equal net by net
(`differing_dnet_blocks` is empty), and the first run's SPEF body and
parasitics report carry the same two hashes as this run's.

What the pass worked on, beside the issue's figures: 909 nets in the
parasitics report, 349 the DEF names and 560 unlabelled `$N` islands of
kept metal (the issue: 655, 262 and 393). The SPEF carries the 349 named
nets; `spef_sta` reports 351 / 735 on the SPEF side for completeness.

## 7. Artifacts

The driver's record, every leg's response, stderr narration, SPEF, SDF and
SPICE, the routed DEF and merged GDS, the inputs, the tarball, and the
job's `run.json`, `status.json`, `group.json`, `harness.log` and submit log
are in the fleet artifact store, bound by
[`sky130-sram-spef-live-run.artifacts.json`](sky130-sram-spef-live-run.artifacts.json)
beside this record (30 objects, `klt artifact verify` reports 0 of 30
failed). The first run's record, logs and tarball are there under
`first-run/`. Evidence bytes are private: the broker admits fleet callers by
network identity. Paths inside the stored record are the instance's; the
record is cited, not reproduced, and this page identifies the environment
without them.

| Artifact under `sky130-sram-spef-live-run/` | sha256 | Bytes |
|---|---|---|
| `source.tar.gz` | `aea0dd625837e350038c88d82f26f85dde8916dbd24b028e89044b3f5ffe1755` | 18,941,783 |
| `record.json` (the driver's whole record) | `4bd7b4910d38ade3b032254827982547d47b251e8d12898fd6c524aa983f6ce4` | 64,389 |
| `evidence/after/top.def` | `164dec41ec2397e2c190d5133eb3d452a62ac7d858372a5c137d161c8da04df8` | 1,857,212 |
| `evidence/after/top.gds` | `28edde4f02fabbd6553705366f77e778ac86ddb418353731e3bc055f82b49066` | 11,342,174 |
| `evidence/after/top_route.spef` | `a3ba8bbd3da5e0506175bdce9d939cda854cd337ed380154d51947fd0ca2b8d0` | 299,536 |
| `evidence/control/top_route.spef` | `76c24e777f991401ab6284492d35149c7ef4fb54eb053048ff0e1045e573d287` | 299,536 |
| `evidence/after/response.json` (the whole P&R report) | `229061b38a199616610b1a3909d0932f91273673ac26f18eb125d11db505f455` | 94,914 |
| `evidence/control/stderr.log` (the pass's stage narration) | `a199217b116b5db2b7962b108e913008b85c1c9bc1551e910f9e3bd02391d30c` | 7,141 |

Retrieve and re-hash them from a host the broker admits:

```sh
M=docs/design/sky130-sram-spef-live-run.artifacts.json
klt artifact verify "$M"
klt artifact get --all "$M" -o .
```

To repeat the run, fetch the tarball from the manifest and submit it with
the same arguments (`infra/aws/repo-script-submit.py` is in `2AMLogic/2am`):

```sh
klt artifact get "$M#sky130-sram-spef-live-run/source.tar.gz" -o source.tar.gz
infra/aws/repo-script-submit.py --tarball "$PWD/source.tar.gz" \
  --commit d20773754e8bb772dcdb71efc6306a3a32813234 \
  --script scripts/sky130_sram_spef_live_bench.py --output out \
  --repo 2AMLogic/klayout-tools --issue 9372 --requirements '' \
  --image-profile heavy --needs tool:openroad --needs pdk:sky130A \
  --timeout 7000 --wait-for-capacity 600 --out ./run
```

`--commit` is not optional: with `--tarball` the submitter resolves nothing
on the submit host, so without it the job sees an empty `RS_COMMIT`, and the
driver refuses to run. A rerun of a later tree needs a `dist/after/<wheel>`
built from a clean checkout of the commit it is submitted with
(`uv build --wheel`), and a `dist/control/<wheel>` built from that commit
with #9491's diff to `src/klayout_tools/extract_fragment_resistance.py`
reversed (`git diff 265f3e0b^1 265f3e0b -- <that file> | patch -p1 -R`) and
committed. The driver, its four companion modules, the wheel venv they share
with the gf180 single-pin check and their offline tests are
`scripts/sky130_sram_spef_live_bench.py`,
`scripts/_sky130_sram_spef_checks.py`, `scripts/_sky130_sram_spef_leg.py`,
`scripts/_sky130_sram_spef_verdict.py`, `scripts/_sky130_sram_spef_job.py`,
`scripts/_klt_wheel_venv.py`,
`tests/test_sky130_sram_spef_live_bench.py`,
`tests/test_sky130_sram_spef_job_verdict.py`,
`tests/test_sky130_sram_spef_job_env.py`,
`tests/test_sky130_sram_spef_leg.py` and `tests/test_klt_wheel_venv.py`.

**What it took to run.** Two submits, both launched at once against the
shared Spot budget. The first (`rs-20261221T060610Z-cb6e49eb`, 2,805 s) passed
every check with the numbers above, but its evidence copies for the after
leg's SPEF, SDF and SPICE were the control leg's bytes: the registry
remembered a kept file by its source path and copied at the end of the run,
after the control leg had rewritten those files in place. The per-leg hashes
in its record were taken as each leg finished and are right; the copies were
not. The registry now copies a file the moment it is kept (`d20773754`), and
the second submit is the run above.

Both Spot runs predate `b8f17091a`, which changed the driver to clear the
SPEF, SDF and SPICE before each leg. The second run's saved SPEFs show that
the control wrote its own file. Its whole-file SHA-256 starts with
`76c24e77` and the after leg's with `a3ba8bbd`. Both files are 299,536
bytes and have identical bodies from `*PORTS` onward. Only their
`*VERSION` headers differ.

The same commit tightened the timing verdict after both runs. It requires
finite, positive durations and compares raw seconds before rounding the
reported ratios. Both recorded results pass. The after leg took 391.666 s
in the first run and 388.647 s in the second, each below half its control
(1,830.741 s and 1,849.904 s respectively) and half the 1,690.4 s baseline.

## 8. What this record does not establish

- **The issue's own design.** The netlist is a regenerated stand-in, and
  OpenROAD differs: this run placed and routed with `26Q4-1310-g98c6045c72`,
  the issue with `26Q3-1510-g6cb3f2b704`. After CTS and repair this top has
  261 standard cells over 16,649 fillers (the issue: 213 over 19,374), and
  its parasitics report has 909 nets (the issue: 655). The speedup is
  measured on the shape, not on the issue's exact layout.
- **The 12-07 code as the baseline.** The control is today's `main` with
  #9491's one module reversed, not `main` as it stood when the issue was
  measured: two weeks of other extraction work lie between. That is what
  attributes the whole difference to the fix, but it means the ratio to
  1,690 s (0.23) compares across hosts and across netlists, and is stated
  as context, not as a controlled measurement.
- **Where the remaining 389 s go.** The stage was timed, not profiled; the
  coupling pass the issue sampled at 16% is untouched, and so are the
  issue's options 2 and 3 (`parasitics_nets=` filtering, a finer progress
  signal). `parasitics_compute` is still 73% of a pass that now takes about
  9 minutes end to end.
- **A signoff of this top.** No `request.power`, so the row-rail fallback
  stands in for a PDN; four antenna violations remain after repair; no
  density evaluation. The run measures a pass, not the design.
- **Other shapes, decks or macros.** One sky130 top, one SRAM, one fix.
- **A tagged release.** Both wheels are dev builds of two commits, one of
  them a local commit that exists only in the first run's and this run's
  tarballs.
