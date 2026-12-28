# Tiny Tapeout benchmark harness (Epic #520)

This page is the README of the Tiny Tapeout benchmark harness. It records
what the harness measured, where the per-design data and its attribution
live, the exact commands, pins and tool versions that reproduce a reported
number, and the status of the upstream offers. It is Phase 3 of
[#520](https://github.com/2AMLogic/klayout-tools/issues/520) (issue #8119).
Phase 1 built the fetch cache, the `drc`/`lvs`/`extract` runner and the
triage tool, and ran `drc` and `extract` over the GF180 shuttles. Phase 2
measured synthesis baselines, ran one optimization configuration and then a
recorded set of ABC mapping recipes against them, and gated every result on
formal equivalence. It also timed the mapped netlists at the submitted clocks.
It compared each baseline with the synthesis figures the authors' own flow published.

The designs are third-party Tiny Tapeout projects used under their own
licenses. Every outcome below is a measurement of klayout-tools on a pinned
input. None is a claim about a design, and nothing in the corpus is
redistributed as this project's own work.

## Guardrails

These apply to the harness, its data and anything written about them.

- **Attribution is not optional.** Every measured design is linked to its
  repository, pinned commit and license. The Phase 2 attribution file and
  Phase 1 CI sample also record titles and authors. The GF180 catalogue
  includes excluded slots; the report gives the reason each was skipped.
- **This is a benchmark, not a source of designs.** Nothing in the corpus is
  reimplemented, rebranded or shipped as this project's work.
- **No claim outruns the measurement.** A result is reported with its sample
  size and its exclusions together.
- **Respect the community.** These are largely student and hobbyist
  projects. Anything published about them leads with what the harness
  found and credits whose designs made it findable.
- **Rate-limit the ingest.** The fetcher sends an identifying `User-Agent`,
  paces requests and caches every artifact by content hash.

## What is published

| File | Holds | SHA-256 |
| --- | --- | --- |
| `tests/corpus/tt06_sky130_sample.json` | Phase 2 sample: shuttle, repository, pinned commit and indexed `clock_hz` of the four `tt06` designs | `589b55afdb93b092c77fcd9e21159bfa2536cab34047f906314e0957c79d7682` |
| `tests/corpus/tt06_sky130_attribution.json` | Title and author of each Phase 2 design, read from the pinned shuttle index | `28b3842360ac95327c515a636fe96831945697c39f14b90ab47c64dda3153483` |
| `tests/corpus/tt_sky130_baseline.json` | Phase 2 baseline: per-design cell area, instance count, worst setup slack or its timing exclusion, source digest and license, and the tool pins | `b9ffab70ebc3aea73efc8398bc882b42dbd3e58347c56d77ba15ce6e0da8e64d` |
| `tests/corpus/tt_sky130_optimized.json` | Phase 2 results: baseline and candidate cell areas, counts and setup slack, signed changes and formal verdict, or the exclusion reason | `377c2ea73431dd34a2ea16ea914fc21d84242b7e4a2b7c01c8a38718b8f3f195` |
| `tests/corpus/tt_sky130_authors.json` | The authors' submitted synthesis figures beside klt's default result: per design the artifact and its digest, the flow pins, both per-type histograms, the comparability filter and the signed differences, or the exclusion reason | `d9a9f61cb71d72ba16db879f0cf16f70e184e5b8ad6994a3a9b5558b4301784e` |
| `tests/corpus/synth_recipes/manifest.json` | The recorded recipe set: per recipe its name, its ABC script file beside the manifest and that file's SHA-256; the default flow has no script | `79e6abd6bac04af4fc47a8b83020f8b9a8c1caf2610658a97064d9b74e538ae9` |
| `tests/corpus/tt_sky130_recipes.json` | Recipe sweep: per recipe the proven and excluded count, per design every recipe's verdict with its mapped area when proven, and the winning recipe by area | `e2792e7adcead98d1ae2997d73b8a9d747d8fa16d9fbeda02f6779398eb351ab` |
| `tests/corpus/tt_gf180_slots.tsv` | Phase 1 catalogue: repository, commit, SPDX license and license blob of each of the 108 GF180 slots | `0ce96c2b0c925db05db25203ff95eb5f2722cdc22d5d1412562f7b87179f06e1` |
| `tests/corpus/tt_gf0p2_drc_sample.json` | Phase 1 CI sample: the two pinned GF180 designs with title, author and the SHA-256 of each pinned layout, plus the GitHub contents API URL that serves the same bytes when the raw host refuses them | `8c1a53d73ccaaf0b965c00b0a9b42b90eed4091b8c5acdb10bfb530d3b73765c` |
| `tests/corpus/tt_sky130_wide_sample.json` | Wide sample: shuttle, repository, pinned commit, title, author, tiles and analog pins of the 40 designs drawn from the `tt06` and `tt07` indexes, with the draw rule, seed and index hashes | `785acfcd1a33b8da588e73c20c98a3bab0953e7aa5a584eca841709ac8ee7481` |
| `tests/corpus/tt_sky130_wide_baseline.json` | Wide baseline: per-design count, area, license and exclusion reason for the 40 drawn designs, the distribution over the measured designs and the tool pins | `126c183b632fd0022fb405d49ae66393b325b2b0d8ee6dfab183250e6445e3d0` |

[`docs/reports/tt-gf180mcu-corpus-run.md`](../reports/tt-gf180mcu-corpus-run.md)
is the Phase 1 run record: every slot's `drc` and `extract` outcome, wall
time, markers and device counts, with provenance and cost. It is a written
report, so it carries no hash here.

The tools are `scripts/tt_corpus_fetch.py`, `tt_corpus_run.py`,
`tt_corpus_triage.py`, `tt_corpus_sample.py`, `tt_corpus_batch.py`,
`tt_corpus_draw.py`, `tt_corpus_baseline.py`, `tt_corpus_authors.py`,
`tt_corpus_optimize.py`, `tt_corpus_recipes.py` and
`tt_corpus_equiv.py`.
Each one's module docstring is its usage line.
`tests/test_tt_benchmark_attribution.py` fails when this page's tables,
hashes or headline drift from the files above.

## Attribution

### Phase 2: the `tt06` sky130A sample

Titles and authors are read from the shuttle index at
`TinyTapeout/tinytapeout-index` commit
`dfa8764c60911bd85ec42b9c30572c747cb81444` (`index/tt06.json`, SHA-256
`b133c63f2b78d345e7676abd76f71965af29c6efb4a8c8f9d4750286418d3703`) and
stored in `tests/corpus/tt06_sky130_attribution.json`. The license is read
from each design's own repository at the pinned commit.

| Design | Title | Author(s) | Repository | Commit | License |
| --- | --- | --- | --- | --- | --- |
| `tt_um_8bitALU` | 8bit ALU | David Parent, Chih-Kaun Ho, Edric Ong | [EdricOngKhaiJieh/8bitALU_verilog](https://github.com/EdricOngKhaiJieh/8bitALU_verilog) | `f9bcfd7d3cb6da2972d1678d9ec5e9402ae9eecb` | Apache-2.0 |
| `tt_um_ALU` | 3-bit ALU | José Raña Gámez | [JoseKaisen/ALU_3bits](https://github.com/JoseKaisen/ALU_3bits) | `aef5319d47e2f6644e4df935d932ae1136e0cc20` | Apache-2.0 |
| `tt_um_CKPope_top` | X/Y Controller | Charles Pope | [CKPope/tt06-verilog-template](https://github.com/CKPope/tt06-verilog-template) | `c93539faf09c864f1e4ed1ac31a8b16fcb5d7b73` | Apache-2.0 |
| `tt_um_LFSR_shivam` | 10-bit Linear feedback shift register | Shivam Bhardwaj, Sachin Sharma, Pankaj Lodhi and Ambika Prasad Shah | [beaprog/tt06-LFSR](https://github.com/beaprog/tt06-LFSR) | `6bffe5f606707446700dc5dc43db8fa4d6a74394` | Apache-2.0 |

The published Phase 2 files record each design's repository, commit, source
archive digest and license, and the baseline and optimized files also record
the indexed `clock_hz`, so every row of `tt_sky130_baseline.json`,
`tt_sky130_optimized.json`, `tt_sky130_recipes.json` and `tt_sky130_authors.json` joins to this table
by macro, repository and commit.

The authors' own figures come from the shuttle repository
[TinyTapeout/tinytapeout-06](https://github.com/TinyTapeout/tinytapeout-06)
at commit `4f8caad5f922725e81f85e38e301f856363efbde`, whose `LICENSE`
(SHA-256 `c71d239df91726fc519c6eb72d318ec65820627232b2f796219e87dcf35d0ab4`)
is Apache-2.0. For each design it publishes `projects/<macro>/stats/synthesis-stats.txt`,
the Yosys `stat` of the author's own synthesis stage, and
`projects/<macro>/commit_id.json`, the record of the source commit that was
hardened. Each `commit_id.json` names the commit in the table above, and
`tt_sky130_authors.json` records both digests per design.

| Design | Stage | Artifact | SHA-256 | `commit_id.json` SHA-256 |
| --- | --- | --- | --- | --- |
| `tt_um_8bitALU` | synthesis | `projects/tt_um_8bitALU/stats/synthesis-stats.txt` | `7444ca36396c97f29429829934e912d594450065331132ea24bdd91be60db30f` | `eca07e4af3b8f52f32630b7a388487821dfd91547beb7878db13397529ec43a1` |
| `tt_um_ALU` | synthesis | `projects/tt_um_ALU/stats/synthesis-stats.txt` | `cc7c650c83b43164f53cb4c6d2e7d10ac3d3199340706b240b4d65a20098e750` | `388eff32edcd685719a0bbef1d84141accc1e13cdfba3ae05eb4fab3ce6153ec` |
| `tt_um_CKPope_top` | synthesis | `projects/tt_um_CKPope_top/stats/synthesis-stats.txt` | `3ec19009327cf0ef2758c107f9aace4bebe82492ad1c98fdb249a6d82fc6a846` | `565b55f5fe9e7cb8c6216372dbeb052d2bcd6eb8991b82433edbd1a62d575943` |
| `tt_um_LFSR_shivam` | synthesis | `projects/tt_um_LFSR_shivam/stats/synthesis-stats.txt` | `15969dd33890e2927cc144c853ba922bf7ecd089ca5c6d9580b26e9cefddb51f` | `eac87f3117990737d36e5359e73cd0128c49e26358edc103b41f74b9a758d1d1` |

### Phase 1: the GF180 shuttles

`tests/corpus/tt_gf180_slots.tsv` carries attribution for all 108 slots of
`ttgf0p1`, `ttgf0p2` and `ttgf0p3`: the indexed repository URL and commit, the
SPDX identifier of the root license read from the repository at that commit,
and the Git blob of the license file. 103 slots are Apache-2.0 and 2 are
AGPL-3.0. Three slots have no attribution to carry and are explicit skips in
the run record: `tt_um_pad_test` has no indexed source, and `tt_um_essen` on
`ttgf0p2` and `tt_um_rahulbhagwat_gf180_bandgap_reference` on `ttgf0p3` have
no recognized root license at their pinned commit. Every measured slot has a
repository, a commit and a license.

The CI sample names its two designs in
`tests/corpus/tt_gf0p2_drc_sample.json`: Dog Battle Game by Sophus Andreassen
(`jorgenkraghjakobsen/tt_gf_dog_fight`) and easy PAL by Ken Pettit
(`kdp1965/ttgf-um-easy-PAL`).

The harness publishes digests and counts, not design source. Source archives
are fetched at their pinned commits into a local cache and stay there. The
one place this repository vendors Tiny Tapeout RTL is
`tests/corpus/synth_e2e_validation/sources/`, under the Apache-2.0 terms its
README records.

## The reported numbers

Phase 2 applied one optimization configuration, `abc-area-map`, to the four
pinned designs. It replaces the synthesis request's ABC script with
`area.abc` (`strash`, `dch -f`, `map -a`). The gate proved all four pairs
equivalent. Each mapped netlist was then
timed on its own, after mapping: the synthesis requests carry no clock, so
the mapping the slack describes is the one the counts and areas describe.

| Design | Baseline area (µm²) | Candidate area (µm²) | Area change (µm²) | Baseline cells | Candidate cells | Cell change | Baseline setup slack (ns) | Candidate setup slack (ns) | Slack change (ns) | Verdict |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | --- |
| `tt_um_8bitALU` | 760.7296 | 683.1552 | -77.5744 | 110 | 118 | +8 | 999999.0000 | 999999.0000 | +0.0000 | equivalent |
| `tt_um_ALU` | 639.3632 | 606.8320 | -32.5312 | 97 | 127 | +30 | – | – | – | equivalent |
| `tt_um_CKPope_top` | 1493.9328 | 1442.6336 | -51.2992 | 169 | 219 | +50 | 17.9453 | 17.3977 | -0.5476 | equivalent |
| `tt_um_LFSR_shivam` | 352.8384 | 337.8240 | -15.0144 | 38 | 46 | +8 | 19.3867 | 19.3410 | -0.0457 | equivalent |

Mapped area is the sum of Liberty cell areas in `sky130_fd_sc_hd` at
`tt_025C_1v80`. A pair with an unpriced cell is excluded. The signed changes
in the table subtract the baseline from the candidate. The headline gives
each proven design equal weight and expresses savings relative to its baseline.

```text
Mean area reduction 5.74365% (4 included, 0 excluded). Mean instance-count reduction -22.2097% (4 included, 0 excluded)
```

Setup slack is the worst setup slack `klt sta` reports for a mapped netlist
under one ideal clock on `clk`, at the period the pinned shuttle index
records for the design: 20 ns for the two 50 MHz designs and 1,000,000 ns
for `tt_um_8bitALU`, whose submitted clock is 1 kHz, which is why its slack
is numerically its period. The paths that clock constrains are register to
register; the designs' input and output pins carry no I/O constraints and
are unconstrained endpoints in every row (`constraint_completeness` in the
`klt sta` report names them). A negative slack would be a mapping that
misses its clock at this estimate; none did. `tt_um_ALU` has no indexed
clock rate (`clock_hz` is `0`), so it has no slack value and
`timing_exclusion_reason` says so. The candidate slack and the slack
change, candidate minus baseline, are admitted only for a proven pair.
Three rows report candidate slack (`timing_reported` 3, `timing_excluded` 1).
CKPope falls from 17.9453 to 17.3977 ns, and LFSR from 19.3867 to 19.3410 ns.
The slow-clock 8-bit ALU is unchanged at the precision reported.

All four proven candidates use less mapped area and more instances than
the default klt flow. The first published result excluded `tt_um_CKPope_top`: the
sequential proof pairs wires by name, the two mappings number the instances
differently, and the proof blacklisted 400 internal wires it could not match,
which the gate reports as `unestablished`, never as a mismatch. `klt equiv`'s
register-transition check now proves the pair ("How `tt_um_CKPope_top` is
proved", below).

### klt versus the authors

Each design's author ran their own flow before submitting it. The shuttle
repository publishes that flow's synthesis-stage statistics, so the
like-for-like comparison with klt's default synthesis is the authors'
figure beside the baseline column above, never beside the hardened layout,
which also carries the cells the physical flow inserted.
`scripts/tt_corpus_authors.py` reads the authors' figures from those files
at the shuttle commit recorded under "Attribution" and joins each one to its
baseline row by exact repository and commit. No figure is typed in.

**The comparability filter.** The two flows surround the logic with
different numbers of buffers and tie cells, so both totals are also shown
with those classes removed from both sides. The filter drops every
`sky130_fd_sc_hd` class named `buf_\d+`, `conb_\d+`, `tap.*`, `fill.*`,
`decap.*` or `diode.*`; clock buffers (`clkbuf_*`) stay in both counts. The
headline is the raw comparison. The filtered figures are a sensitivity
table, and `tt_sky130_authors.json` lists the excluded classes with their
counts and area so that both figures can be reconstructed.

| Design | Submitted cells | Submitted area (µm²) | klt cells | klt area (µm²) | Area difference (µm²) | Area difference (%) | Cell difference |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| `tt_um_8bitALU` | 115 | 1017.2256 | 110 | 760.7296 | -256.4960 | -25.22% | -5 |
| `tt_um_ALU` | 110 | 837.0528 | 97 | 639.3632 | -197.6896 | -23.62% | -13 |
| `tt_um_CKPope_top` | 146 | 1480.1696 | 169 | 1493.9328 | +13.7632 | +0.93% | +23 |
| `tt_um_LFSR_shivam` | 55 | 446.6784 | 38 | 352.8384 | -93.8400 | -21.01% | -17 |

| Design | Submitted cells after the filter | Submitted area after the filter (µm²) | klt cells after the filter | klt area after the filter (µm²) | Area difference after the filter (µm²) | Area difference after the filter (%) | Cell difference after the filter |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| `tt_um_8bitALU` | 95 | 942.1536 | 92 | 688.1600 | -253.9936 | -26.96% | -3 |
| `tt_um_ALU` | 87 | 750.7200 | 74 | 529.2576 | -221.4624 | -29.50% | -13 |
| `tt_um_CKPope_top` | 119 | 1368.8128 | 152 | 1430.1216 | +61.3088 | +4.48% | +33 |
| `tt_um_LFSR_shivam` | 22 | 312.8000 | 22 | 292.7808 | -20.0192 | -6.40% | 0 |

```text
4 measured of 4. Mean raw area difference klt minus the authors -17.2278% (4 included, 0 excluded). Mean filtered area difference klt minus the authors -14.595% (4 included, 0 excluded)
```

A difference is klt minus the authors, and the percentage is relative to
the authors' area. An authors' area is what its `synthesis-stats.txt`
prints; a filtered area subtracts the excluded classes priced with the
Liberty pinned below, which reproduces every printed area to the printed
micrometre. `tt_sky130_baseline.json` carries no per-type histogram for klt,
so the script reads one from a fresh `klt synthesize` of the pinned source
and admits it only when that run produced the design's published default
netlist: the netlist must hash to the `baseline_sha256` recorded in
`tt_sky130_optimized.json`, with the pinned Yosys banner substituted into its
first line, which is where two builds of one Yosys source differ. A row that
does not pass keeps its raw join and says why the filtered klt figure is
unavailable.

`tt_um_LFSR_shivam` shows why the classes are reported. Raw, klt maps it
onto 17 fewer cells and 93.84 µm² less; after the filter both sides have 22
cells and the gap is 20.0192 µm², because the authors' flow inserted 17
buffers around the logic and klt none. `tt_um_CKPope_top` uses more area in
klt under both comparisons.

The two flows ran under different pins. Each `commit_id.json` records the
authors' flow as `OpenLane eaba5192c45aa333ab45216ce1773d75d539e9b3` on
`open_pdks cd1748bb197f9b7af62a54507de6624e30363943`; klt's pins are under
"Pins" below. These are descriptive synthesis-stage measurements on four
designs. The functional equivalence of the two flows was not established.

### The recipe sweep

Comparing one configuration with the default says nothing about where the
best configuration for a design lies
([#8184](https://github.com/2AMLogic/klayout-tools/issues/8184)), so the
harness sweeps the recipe set recorded in
`tests/corpus/synth_recipes/manifest.json`. A recipe is an ABC script passed
through the request's existing `synthesis.abc_script` field, with one command
per line; the default leaves that field out, so klt runs its own script. The
table lists the commands in file order. The three scripts are the ones the
operator's trial of 2026-11-29 measured, at the same SHA-256. Recipe one is
the configuration of the table above, so `tt_sky130_optimized.json` did not
move.

| Recipe | Script | ABC commands | SHA-256 |
| --- | --- | --- | --- |
| `abc-area-map` | `area.abc` | `strash; dch -f; map -a` | `f7ab4fd5aaa2fca7ecbd4809d8f92a17cfcf543e063b26214e359e5c5bdad191` |
| `default` | – | – | – |
| `rewrite-area` | `rewrite-area.abc` | `strash; balance; rewrite; refactor; balance; rewrite -z; balance; dch -f; map -a` | `c11740c484f80ae5186d8d0a7bbe739e5387bc3a1595d17fcd5f9357915e8735` |
| `delay-recovery` | `delay-recovery.abc` | `strash; dch -f; map` | `3f3be024567dd9290d5ab8a7feae083331338ba99c81219034be4327928cbac5` |

`abc-area-map` is the bare area-only map. `rewrite-area` balances, rewrites
and refactors the AIG before the same map. `delay-recovery` maps for delay
and leaves area recovery on, which this ABC build enables by default.

Every recipe mapped all four designs under the pins below, and all 16 pairs
went through `tt_corpus_equiv.py` with the register-transition checker from
`f4fef5b5ceba`. The mapping pins remain as recorded below; they name the
mapping build, not the checker. The gate used
the `yosys` engine for `tt_um_ALU` and
`yosys-sequential` for the three sequential designs. The default is mapped
against itself as a control, and that control proved all four pairs. A
recipe's area is reported only for a proven pair; an unproven pair reports
its verdict and reason.

| Recipe | Proven | Excluded | Sole winner | Winner incl. ties |
| --- | ---: | ---: | ---: | ---: |
| `abc-area-map` | 4 | 0 | 1 | 2 |
| `default` | 4 | 0 | 0 | 0 |
| `rewrite-area` | 4 | 0 | 2 | 3 |
| `delay-recovery` | 4 | 0 | 0 | 0 |

| Design | Default area (µm²) | `abc-area-map` | `default` | `rewrite-area` | `delay-recovery` | Winning recipe(s) | Winning area (µm²) | Change (µm²) |
| --- | ---: | ---: | ---: | ---: | ---: | --- | ---: | ---: |
| `tt_um_8bitALU` | 760.7296 | 683.1552 | 760.7296 | 691.9136 | 745.7152 | `abc-area-map` | 683.1552 | -77.5744 |
| `tt_um_ALU` | 639.3632 | 606.8320 | 639.3632 | 594.3200 | 650.6240 | `rewrite-area` | 594.3200 | -45.0432 |
| `tt_um_CKPope_top` | 1493.9328 | 1442.6336 | 1493.9328 | 1435.1264 | 1605.2896 | `rewrite-area` | 1435.1264 | -58.8064 |
| `tt_um_LFSR_shivam` | 352.8384 | 337.8240 | 352.8384 | 337.8240 | 352.8384 | `abc-area-map`, `rewrite-area` | 337.8240 | -15.0144 |

A recipe column gives the proven mapped area, or the verdict where the pair
was not proven. The winner is the smallest area among the default and the
proven recipes; every recipe tied at that area is named, and a design with
no proven smaller mapping keeps the default. A design whose baseline was not
measured has no winner.

```text
4 designs decided, 1 tied, 4 with a proven mapping smaller than the default
```

The two ALUs disagree on the recipe: `abc-area-map` is the smaller mapping
for the 8-bit ALU, `rewrite-area` for the 3-bit ALU, and each loses to the
other on the remaining design. The LFSR is an exact tie at 337.8240 µm².
`delay-recovery` wins nothing on this sample and maps the 3-bit ALU larger
than the default. All three CKPope alternatives proved equivalent. Rewrite-area produced the smallest
mapping at 1435.1264 µm², 58.8064 µm² below the default.
[#8183](https://github.com/2AMLogic/klayout-tools/issues/8183) widened the corpus — see
[The wide sample](#the-wide-sample) — and
[#8185](https://github.com/2AMLogic/klayout-tools/issues/8185) raised the CKPope equivalence-proof coverage.

## Reproducing a Phase 2 number

For `tt_um_LFSR_shivam`, mapped area falls from 352.8384 to 337.8240 µm²,
instance count rises from 38 to 46, and worst setup slack at the submitted
50 MHz clock moves from 19.3867 to 19.3410 ns. The formal verdict is
`equivalent`.
Two klt builds take part, and they are not the same one. The mapping runs on
the klt build pinned below. The proof step needs the register-transition
checker, which that build lacks, so it runs on a checkout at or after
`f4fef5b5ceba` ("Toolchain"). "Off the pinned build" records which files the
commands were measured to reproduce and which they were not. The recipe sweep
has its own commands further down.

### Pins

These are the `pins` recorded in `tests/corpus/tt_sky130_baseline.json`. The
runners refuse to mix a row measured under any other identity into a report.

| Pin | Value |
| --- | --- |
| klt | `0.9.3.dev5792+g66333db112d3`, git commit `66333db112d3d24abbf4cbb4db5886f661e80709` |
| Yosys | `Yosys 0.67+post (git sha1 b8e7da6f40ae8f552c116bf6c359b07c6533e159, Release, GNU /usr/bin/c++ 13.3.0)` |
| ABC | `UC Berkeley, ABC 1.01`, the version `yosys-abc -c version` reports for the `yosys-abc` beside Yosys; its compile stamp and binary hash are not pinned |
| PDK | `sky130A`, `open_pdks f6eeac7dad085ffcc829ccfd721f7b4ce39edcf7` |
| Liberty | `sky130_fd_sc_hd__tt_025C_1v80`, SHA-256 `8e78e14442062dba34d414fca6490b2f6b96038d4510d1438ca44fee31487135` |
| OpenROAD | `26Q3-1510-g6cb3f2b704`, what `openroad -version` reports and `klt sta` records as `engine_version`; it times the netlists and does not synthesize them |
| ABC script | `area.abc`, SHA-256 `f7ab4fd5aaa2fca7ecbd4809d8f92a17cfcf543e063b26214e359e5c5bdad191` |

klt at that commit requires Python 3.10 or later. The published files do not
record the Python interpreter or the `klayout` wheel of the measuring host;
the pins above are the identities the runners check. The ABC script pin is
recipe one's script, the one `tt_sky130_optimized.json` records under
`optimization`; every recipe's script and hash is in the recipe table and in
the `recipes` array of `tt_sky130_recipes.json`, which carries these same
pins.
The Yosys banner
carries the compiler that built it, and `write_verilog` writes that banner
into line 1 of every netlist, so a build of the same source with another
compiler changes the eight netlist digests; a different OpenROAD changes
only the slack, which the runners then exclude by name.

**The Phase 2 records were mapped before #9242.** The klt pin above,
`66333db1`, predates
[#9242](https://github.com/2AMLogic/klayout-tools/issues/9242), which adds a
`clean` after `hilomap` to `klt synthesize` so that tie cells driving no
load are dropped ([#9251](https://github.com/2AMLogic/klayout-tools/pull/9251)).
`tt_sky130_baseline.json`, `tt_sky130_optimized.json`,
`tt_sky130_recipes.json` and `tt_sky130_authors.json` were all measured with
that earlier build, and none of the four was re-measured for #9251. The
change reaches this sample: each design maps with `sky130_fd_sc_hd__conb_1`
tie cells, 16 in `tt_um_8bitALU`, 18 in `tt_um_ALU`, 17 in `tt_um_CKPope_top`
and 16 in `tt_um_LFSR_shivam` (`cells_by_type` in `tt_sky130_authors.json`).
#9251's comparison, measured on 2026-12-07 with the pinned Yosys `0.67+post`
(`b8e7da6f`) on its build host, found the four instance counts unchanged, at
the published 110, 97, 169 and 38. It did not replay the published Phase 2
run, so the mapped-netlist digests were not re-measured: `baseline_sha256`
and `candidate_sha256` in `tt_sky130_optimized.json`, `baseline_sha256` and
each recipe's `candidate_sha256` in `tt_sky130_recipes.json`, and
`netlist_sha256` in `tt_sky130_authors.json`.

A klt that carries #9242 can therefore produce the published cell counts
and a different digest. The `clean` also removes the private alias wires a
tie cell drove, so a tie cell that drives an output-port bit is written on
the port bit itself instead of through an alias wire and one concatenated
`assign`: the same cells with the same connectivity, as different text, and
so a different SHA-256. Whether a given design's digest moves depends on
where its tie cells drive, which no run has recorded for this sample.

To reproduce the published digests, follow "Commands" and "Reproducing the
recipe sweep" with the pinned klt `66333db1` first on `PATH`, as
"Toolchain" describes. That build predates the change and maps the sample
the way the published files were mapped; "Off the pinned build" records
which files each dated replay with it covered. A klt that carries #9242 is
a different klt, so for the runners it is off the pinned build like any
other: the counts may agree and the digests still differ. Re-publishing the
four records under such a klt is a separate, deliberate step: re-run the
fetch, the baseline, the authors' join, the single-recipe run and the sweep
together, review each result, and update the `klt_version` and
`klt_git_commit` pins, the digests under "What is published" and every table
derived from them in the same change. The wide sample and wide baseline are
pinned separately and are outside this note.

### Toolchain

Yosys must be on `PATH` as the `0.67+post` build at git sha1 `b8e7da6f`, with
its `yosys-abc` beside it, which is how the runners locate ABC. `yosys-abc`
compiles its build time into its version banner, so every rebuild carries a
new `(compiled ...)` stamp and a new binary hash; the runners pin the version
alone, and two independently built binaries have produced the same mapped
netlists on this sample. "Off the pinned build" below says what was measured
and what was not.

OpenROAD must be on `PATH` for the setup-slack columns. `klt sta` runs it
on a digest-checked copy of each mapped netlist in a directory of its own
(`<work>/sta` for the baseline, `<macro>/<side>_sta` in the sweep), because
the container-wrapped `openroad` that `scripts/install-openroad-docker.sh`
installs mounts only the working directory. A host without OpenROAD still
reproduces the counts, areas and verdicts; every row then carries a
`timing_exclusion_reason` and the two `cmp` calls below are not silent.

Install `sky130A` at the pinned `open_pdks` revision, for example with
[volare](https://github.com/precisioninnovations/volare), and confirm it with
klt, which resolves the install through its documented search order:

```sh
klt pdk find --pdk sky130A --expect-version f6eeac7dad085ffcc829ccfd721f7b4ce39edcf7
```

The scripts live in a current checkout. The pinned klt predates them, so
build it beside the checkout and put it first on `PATH`:

```sh
git clone https://github.com/2AMLogic/klayout-tools.git
cd klayout-tools
uv sync --frozen --extra dev    # the checkout's own environment, for the proof step
git worktree add ../klt-66333db1 66333db112d3d24abbf4cbb4db5886f661e80709
(cd ../klt-66333db1 && uv sync --frozen --extra dev)
export PATH="$PWD/../klt-66333db1/.venv/bin:$PATH"
klt version    # klt 0.9.3.dev5792+g66333db112d3
```

The two builds do different jobs. `tt_corpus_baseline.py` and
`tt_corpus_optimize.py prepare` run `klt synthesize` from `PATH`, so the pinned
build does the mapping. `tt_corpus_equiv.py` instead imports
`klayout_tools.equiv` from the Python environment that runs it, and the pinned
build has no register-transition check: proving with it leaves
`tt_um_CKPope_top` `unestablished`, as in the first published result. Run the
proof step with `uv run --frozen`, which uses the checkout's own environment
rather than the pinned build on `PATH`, and clone a revision at or after
`f4fef5b5ceba`; its checker is the one the published verdicts came from.

### Commands

Run from the repository root. The fetch makes four requests, one per design,
and caches the archives under `.cache/tt-corpus`.

```sh
python scripts/tt_corpus_fetch.py --shuttle tt06 --pdk sky130A \
    --index-file tests/corpus/tt06_sky130_sample.json
python scripts/tt_corpus_baseline.py --output /tmp/tt-baseline.json
cmp /tmp/tt-baseline.json tests/corpus/tt_sky130_baseline.json
```

`tt_corpus_baseline.py` maps each design in a fresh directory and, for the
three with an indexed clock, runs `klt sta` on the mapped netlist; it takes
under a minute. A silent `cmp` means the four counts, three slacks and every
pin reproduced. `tt_um_LFSR_shivam` is the fourth design; its
`instance_count` is 38 and its `worst_slack_ns` is 19.3867.

The authors' side then reads nine more artifacts through the same cache,
the shuttle `LICENSE` and two files per design, and re-maps each design
once:

```sh
libs_ref=$(klt pdk find --pdk sky130A --format json \
    | python -c 'import json, sys; print(json.load(sys.stdin)["assets"]["libs_ref"])')
lib="$libs_ref/sky130_fd_sc_hd/lib/sky130_fd_sc_hd__tt_025C_1v80.lib"
python scripts/tt_corpus_authors.py --shuttle-repo TinyTapeout/tinytapeout-06 \
    --shuttle-commit 4f8caad5f922725e81f85e38e301f856363efbde \
    --liberty "$lib" --output /tmp/tt-authors.json
cmp /tmp/tt-authors.json tests/corpus/tt_sky130_authors.json
```

`tt_corpus_authors.py` takes about a minute and makes no network request on
a warm cache. A silent third `cmp` means the four joins reproduced. The
script exits 2 when the Liberty is not the pinned deck or the shuttle
license cannot be read; a design whose artifact is missing, unparseable or
hardened from another commit is an exclusion row with its reason, never a
silent gap.

The sweep maps both sides of every design, times each mapped netlist, the
gate proves each pair and the report admits only proven pairs:

```sh
python scripts/tt_corpus_optimize.py prepare --work-dir run
libs_ref=$(klt pdk find --pdk sky130A --format json \
    | python -c 'import json, sys; print(json.load(sys.stdin)["assets"]["libs_ref"])')
lib="$libs_ref/sky130_fd_sc_hd/lib/sky130_fd_sc_hd__tt_025C_1v80.lib"
sha256sum "$lib"    # 8e78e14442062dba34d414fca6490b2f6b96038d4510d1438ca44fee31487135
uv run --frozen python scripts/tt_corpus_equiv.py --pairs run/pairs.json \
    --output run/verdicts.json --liberty "$lib"
python scripts/tt_corpus_optimize.py report --pairs run/pairs.json \
    --verdicts run/verdicts.json --output run/results.json
cmp run/results.json tests/corpus/tt_sky130_optimized.json
```

`--work-dir` must be a directory that does not exist yet; it keeps both
requests, both mapped netlists, both reports and, under
`<macro>/<side>_sta`, the digest-checked netlist copy, the `klt sta` request
and its report of every design. `tt_corpus_equiv.py` prints the headline,
shown under “The reported numbers”. A silent second `cmp` means
the results file reproduced. `report` re-reads each stored `klt sta` report
and re-checks it against the netlist digest, the Liberty hash and the
OpenROAD pin before any slack reaches the results file.

To read the number from the regenerated file:

```sh
python - <<'EOF'
import json

with open("run/results.json") as stream:
    results = json.load(stream)
row = {x["macro"]: x for x in results["designs"]}["tt_um_LFSR_shivam"]
print(f"{row['baseline_area_um2']:.4f}", f"{row['optimized_area_um2']:.4f}",
      row["baseline_count"], row["optimized_count"], row["verdict"],
      row["baseline_worst_slack_ns"], row["optimized_worst_slack_ns"])
EOF
```

```text
352.8384 337.8240 38 46 equivalent 19.3867 19.341
```

### Reproducing the recipe sweep

The sweep maps every recorded recipe into its own directory under one root,
then runs the same gate and the same single-recipe report on each, with
`$lib` from the commands above:

```sh
python scripts/tt_corpus_optimize.py prepare --all-recipes --work-dir sweep
for recipe in sweep/*; do
    uv run --frozen python scripts/tt_corpus_equiv.py --pairs "$recipe/pairs.json" \
        --output "$recipe/verdicts.json" --liberty "$lib"
    python scripts/tt_corpus_optimize.py report --pairs "$recipe/pairs.json" \
        --verdicts "$recipe/verdicts.json" --output "$recipe/results.json"
done
cmp sweep/abc-area-map/results.json tests/corpus/tt_sky130_optimized.json
python scripts/tt_corpus_optimize.py report --recipe-results sweep/*/results.json \
    --output sweep/recipes.json
cmp sweep/recipes.json tests/corpus/tt_sky130_recipes.json
```

`--recipe <name>` maps that one recipe into `--work-dir` instead; without
either option `prepare` maps recipe one, which is what the single-recipe
commands rely on. The first `cmp` is silent when the run reproduced, because
recipe one is the single configuration: its `results.json` is the published
single-recipe file. The multi-recipe `report`, backed by
`tt_corpus_recipes.py`, reads one results file per recorded recipe, refuses
files measured under different pins or listing different designs, and writes
`tt_sky130_recipes.json` from the baseline areas and the proven areas only.
The second `cmp` is silent when it reproduced. A dated replay of these
commands against the files this page ships is recorded under "Off the pinned
build"; it also says which files each earlier run covered.

### Off the pinned build

A rebuilt `yosys-abc` is on the pinned build: the runners pin the ABC
version, not the binary, so a rebuild of the pinned Yosys source maps the
sample to the same netlists. On 2026-11-28 a host with the pinned Yosys,
PDK and Liberty, a rebuilt `yosys-abc` (`UC Berkeley, ABC 1.01 (compiled
Nov 22 2026 07:08:28)`, SHA-256
`339f646104bb8238308cdffbb472aec78088851c2bf593e0f6cd8aef12519eae`)
and KLayout 0.30.13 produced the four mapped baseline netlists with the
`baseline_sha256` digests published in `tt_sky130_optimized.json`, and with
klt `0.9.3.dev6021+gbfcb6cee90ee` it reproduced the four counts. On
2026-11-29 the baseline and single-recipe `cmp` calls were silent on a host
with that binary and the pinned klt, against the single-recipe file published
then, in which `tt_um_CKPope_top` was `unestablished`. On 2026-11-30 a host
with a from-source GNU build of the pinned Yosys, so with the pinned banner,
and its `yosys-abc` (`UC Berkeley, ABC 1.01 (compiled Nov 30 2026 12:14:42)`,
SHA-256 `e00c42d2fb7c46f2b5d538029c6e45835e287154f2ee1a0222c90cd54eaf105f`)
made all four `cmp` calls on this page silent with the pinned klt, against an
earlier head of the pull request that added the sweep. Its files were
`tt_sky130_optimized.json` with SHA-256
`9f12cc4b7377b6da5faab55a570c0fdde0d1b95b483a9573dd00e20f7b96bc48` and
`tt_sky130_recipes.json` with
`d6054963d4920ed1c19468d13a49e766a3f2b78707ddac4b83ee37c87af3f9b2`, which
predate the register-transition check. Those are not the files shipped here.

The pre-timing area-only files, SHA-256
`183fa30e4830b5e9ca3253473383e0e61508394562d1faf8ae4e1d27f8bcc84e` and
`1e1b2ac60916e983ea0ddc9c145fc67264682a33de0aa6b40e7a7e3939052ef8`, differ
from those only in the `tt_um_CKPope_top` verdicts and areas, now proven by
the checker of `f4fef5b5ceba`, and in the summary counts that follow from
them. Every mapped `candidate_sha256` and every `pins` value is unchanged, so
the mapping still reproduces on the pinned klt. They were regenerated on a
tree that carries the checker, and no committed file records which klt build
ran the proofs: `pins` names the mapping build, not the checker.

On 2026-11-30 the commands above were replayed from source against those
area-only files, at the pull request head `6017c7e5274b` (a pull request head,
not a commit on `main`, since a merge changes the hash). The mapping build was
klt cleanly built from `66333db112d3` (wheel
`0.9.3.dev5792+g66333db112d3`), the pinned build. The benchmark scripts and
the equivalence checker ran from that head, which descends from
`f4fef5b5ceba`, so the proofs came from the register-transition checker and
not from the pinned build. The inputs were the pinned GNU Yosys `b8e7da6f`,
`yosys-abc` SHA-256
`339f646104bb8238308cdffbb472aec78088851c2bf593e0f6cd8aef12519eae` (the
rebuilt binary above), the pinned Liberty (`8e78e144…`) and a fresh fetch
cache for the four source archives. The run remapped the designs and made
fresh proofs, once for the standalone recipe and once for all four recipes of
the sweep. All four byte comparisons passed, and all 16 sweep pairs were
admitted:

| Rebuilt file | SHA-256, identical to the recorded area-only file |
| --- | --- |
| Four-design baseline (`tt_sky130_baseline.json`) | `eb89532a6faac4ee10046715a8b371ef79fd7ff852fcd1f7c4a61dcdf67165b2` |
| Standalone area-map and sweep area-map, generated independently (`tt_sky130_optimized.json`) | `183fa30e4830b5e9ca3253473383e0e61508394562d1faf8ae4e1d27f8bcc84e` |
| Full four-recipe report (`tt_sky130_recipes.json`) | `1e1b2ac60916e983ea0ddc9c145fc67264682a33de0aa6b40e7a7e3939052ef8` |

The evidence is the operator's comment on pull request
[#8266](https://github.com/2AMLogic/klayout-tools/pull/8266#issuecomment-7293395707).
It covers these files at that head; the earlier runs above keep their own
recorded results.

The timing control used OpenROAD `26Q3-1510-g6cb3f2b704`. The four
recipe reports admit 16 equivalence proofs and 12 design timings, with each
of the four zero-clock cases explicitly excluded. The two sides of the
clocked pairs account for 24 timing reports on 11 distinct netlists.

Any other difference is off the pinned build. The runners compare the whole
pin set and exclude any row measured under a different one, so a different
Yosys build, ABC version, klt, PDK or Liberty makes
`tt_corpus_optimize.py prepare` report `baseline synthesis pins differ from
pinned baseline` for every design instead of emitting a results file. On
such a host, run the fetch and `tt_corpus_baseline.py` and compare the four
`instance_count` values with `tests/corpus/tt_sky130_baseline.json`.

A different OpenROAD, or none on `PATH`, is off the pinned build for the
slack alone. The synthesis rows are untouched, and every row that would
carry slack names the cause instead in `timing_exclusion_reason`:
`klt sta exit 1: ...` when OpenROAD did not run, `klt sta ran under a
different OpenROAD` when another build timed the netlist, and `baseline
pins lack an OpenROAD identity` when the baseline file has no OpenROAD pin.

### How `tt_um_CKPope_top` is proved

`tt_corpus_equiv.py` runs the pair through the public `klt equiv` entry
point with the `yosys-sequential` engine. Stage 1 pairs gold and gate wires
by name (`equiv_make`), proves what it can and blacklists the internal wires
it cannot. The two mappings number the standard-cell instances differently:
the `xycontroller` state registers are `_34_` to `_39_` in the baseline and
`_50_` to `_55_` in the candidate, and both counters move from `_48_` to
`_51_` to `_68_` to `_71_`. Fourteen of the 26 registers therefore have no
same-named counterpart. Stage 1 blacklists 400 names in two passes (206
instance-pin wires such as `xycontroller._34_.IQ`, 87 hierarchical
auto-named wires such as `x_comp._00_`, and 107 RTL-named wires such as
`xycontroller.current_state`), among them the true register pairs, and ends
with 99 of 107 obligations proven and `uo_out[7:0]` open. Its bounded search
then reports a trace that simulation does not reproduce, so the first
published result was `unestablished`.

`klt equiv`'s register-transition check runs next
([`docs/cli/equiv.md`](../cli/equiv.md), "Register-transition check"). It
maps the 26 registers one-to-one through the RTL names that alias their Q
nets (`xycontroller.current_state[1]` to `[5]`, `x_counter.count`,
`buttons.chain0` and so on), confirms each pair is the same flip-flop type
(20 `$_DFF_P_`, 5 `$_DFF_PN0_`, 1 `$_DFF_PN1_`) with no initial value on
either side, removes the flip-flops and proves, in one SAT run, that all 24
primary output bits and all 58 flip-flop input bits are equal for every
state and input. The report records `transition_check.status: "proven"`
beside an `equiv_transition_proven` diagnostic, and the benchmark admits the
row with candidate 219 and delta +50.

To read the proof record on the published netlists, write this request next
to copies of the baseline and candidate netlists and the Liberty file:

```json
{"engine": "yosys-sequential",
 "gold": {"top": "tt_um_CKPope_top", "sources": ["baseline.v"], "liberty": "cells.lib"},
 "gate": {"top": "tt_um_CKPope_top", "sources": ["candidate.v"], "liberty": "cells.lib"}}
```

```sh
klt equiv equiv.json --format json
```

The host that established the verdict (Yosys `0.67+post` `b8e7da6f` built
with Clang, 2026-11-29) ran it in 6.7 seconds. That build prints its own
compiler banner into every netlist, so its eight netlists differ from the
published digests only in that first comment line. Replacing the banner
reproduced all eight published digests, and the proof was run once more on
the banner-replaced files, whose SHA-256 values are the published ones.

## The wide sample

[#8183](https://github.com/2AMLogic/klayout-tools/issues/8183) widened the
corpus from four designs of one shuttle to a seeded draw of 40 designs from
the two `sky130A` shuttles of the pinned index, `tt06` and `tt07`. The Phase
2 files above are unchanged; the wide sample is the two additive files
`tests/corpus/tt_sky130_wide_sample.json` (the draw) and
`tests/corpus/tt_sky130_wide_baseline.json` (the measurement).

**40 designs drawn, 18 measured and 22 excluded.** Nothing drawn was
dropped. Every design that could not be measured stays in both files with
its reason, so the denominator of each number below can be audited.

### The draw

`scripts/tt_corpus_draw.py` reads `index/tt06.json` (238 projects) and
`index/tt07.json` (120 projects) at the same immutable
`TinyTapeout/tinytapeout-index` commit as the Phase 2 attribution,
`dfa8764c60911bd85ec42b9c30572c747cb81444`, and refuses an index whose
SHA-256 is not the one given:
`b133c63f2b78d345e7676abd76f71965af29c6efb4a8c8f9d4750286418d3703` for `tt06`
and `6ed8537abab19ef35cbb221d5500c281f917085e8fd32731d12cc407000802d3` for
`tt07`. Every row of a shuttle is ranked by the SHA-256 of four UTF-8 fields
joined by single NUL bytes: the seed `klt-tt-wide-v1`, the shuttle id, the
macro and the pinned commit. Ties break by shuttle, macro and commit. The
first 20 rows of each shuttle are kept before any eligibility check, in the
order `tt06` then `tt07`. The set therefore depends on the index bytes and
the seed alone: reversing the index records redraws the same rows, and the
SHA-256 of the 40 drawn `shuttle`, `macro`, `commit` identities is
`849231198025933e8e9220ef39e5aac75af2f2ad5e2c00244628d27cfa89f068`. The
sample file records the rule, the seed, both index hashes and that digest,
and `tests/test_tt_benchmark_attribution.py` recomputes the digest from the
file's own rows.

### What was measured

Count and area have the Phase 2 definitions: the `instance_count` and the
sum of `sky130_fd_sc_hd` Liberty areas at `tt_025C_1v80` that
`klt synthesize` reports. The result is the distribution over the 18
measured designs, not a mean, because the largest design has more than 800
times the instances of the smallest. A quartile at probability p is read at
position p × (N − 1) of the sorted values with linear interpolation.

| Metric | Min | Q1 | Median | Q3 | Max |
| --- | ---: | ---: | ---: | ---: | ---: |
| Instances | 23 | 87.25 | 1114.5 | 2516.25 | 18686 |
| Area (µm²) | 90.0864 | 914.94 | 9713.6912 | 18912.5136 | 126712.7776 |

Eight of the 18 measured designs occupy more than one tile, so tile count is
no exclusion. The four designs with analog pins on each shuttle are
excluded, because this flow measures digital logic only.

### The 22 exclusions

| Reason | Designs |
| --- | ---: |
| analog pins declared | 8 |
| no top module in project metadata | 5 |
| synthesis failed | 5 |
| pinned archive unavailable | 2 |
| declared source missing from archive | 1 |
| mapped cell without Liberty area | 1 |

Each is a limit of this flow on the pinned input, not a verdict on the
design, and the baseline file keeps the exact message per design. The eight
analog designs declare `analog_pins` in the index and are excluded before
synthesis. The five projects whose `info.yaml` names no top module cannot be
turned into a synthesis request. Of the five synthesis failures,
`tt_um_toivoh_retro_console` and `tt_um_vga_clock` read a file the request
does not stage (an include file and a `$readmemh` image), `tt_um_eater_8bit`
has a signal driven by two ternary cells, `tt_um_lisa` uses a static cast
that Yosys accepts only in SystemVerilog mode, and `tt_um_template` has a
syntax error in `src/project.v`. The pinned archives of
`tt_um_zhwa_rgb_mixer` and `tt_um_jleightcap` return HTTP 404, so their
license is unknown. `tt_um_agurrier_mastermind` declares `src/project.sv`,
which is absent from its archive. `tt_um_bomba1` maps completely but retains
a `$_DLATCH_N_` cell with no Liberty area, so its area would be incomplete.

### The 40 drawn designs

Author and title are read from the pinned index with surrounding whitespace
removed; the license is read from each design's own repository at the
pinned commit. Instances and area are the baseline measurement, or "–" for
an excluded design, and Outcome is the exclusion category or `measured`.

| Shuttle | Design | Author(s) | Repository | Commit | License | Tiles | Instances | Area (µm²) | Outcome |
| --- | --- | --- | --- | --- | --- | ---: | ---: | ---: | --- |
| tt06 | `tt_um_bit_ctrl` | K Opong-Mensah | [kdotom/bit_ctrl](https://github.com/kdotom/bit_ctrl) | `d58e2a8754b9dd4af211d38ee3eb788c1476c85e` | Apache-2.0 | 1x1 | 33 | 212.704 | measured |
| tt06 | `tt_um_haeuslermarkus_fir_filter` | Markus Häusler | [MrMisterial/tt06-FIR_FILTER_ADAPT](https://github.com/MrMisterial/tt06-FIR_FILTER_ADAPT) | `247885227caf155d3a5144f5f97697fad07d52ed` | Apache-2.0 | 1x1 | 745 | 5935.6928 | measured |
| tt06 | `tt_um_rejunity_fp4_mul_i8` | ReJ aka Renaldas Zioma | [rejunity/tiny-asic-4bit-matrix-mul](https://github.com/rejunity/tiny-asic-4bit-matrix-mul) | `93309d34987ca0c131b35ac5ef3655d6ed03ac7e` | Apache-2.0 | 1x2 | 1284 | 12000.2592 | measured |
| tt06 | `tt_um_dsatizabal_opamp` | Diego Satizabal | [dsatizabal/tt06-fet-opamp](https://github.com/dsatizabal/tt06-fet-opamp) | `137d7bee5b41e795a7d80a588f7d210ccc6bcaeb` | Apache-2.0 | 1x2 | – | – | analog pins declared |
| tt06 | `tt_um_zhwa_rgb_mixer` | Zhe Wang | [zhwa/zeroasic](https://github.com/zhwa/zeroasic) | `cfe3cd5628735c544dd4fcfa4e3b1902c85de30d` | unknown | 1x1 | – | – | pinned archive unavailable |
| tt06 | `tt_um_cejmu_riscv` | Prof. Dr. Matthias Jung, Jonathan Hager, Philipp Wetzstein | [CEJMU/tt06_tinyrv1](https://github.com/CEJMU/tt06_tinyrv1) | `defe915e0b6acd64ab23a3e52857420947b1b0ae` | Apache-2.0 | 3x2 | 7063 | 75247.168 | measured |
| tt06 | `tt_um_CKPope_top` | Charles Pope | [CKPope/tt06-verilog-template](https://github.com/CKPope/tt06-verilog-template) | `c93539faf09c864f1e4ed1ac31a8b16fcb5d7b73` | Apache-2.0 | 1x1 | 169 | 1493.9328 | measured |
| tt06 | `tt_um_wokwi_395134712676183041` | James Meech | [JamesTimothyMeech/TT06-beta](https://github.com/JamesTimothyMeech/TT06-beta) | `52f9da938c72d4fa6970acac83839390bc689288` | Apache-2.0 | 1x1 | 23 | 102.5984 | measured |
| tt06 | `tt_um_JamesTimothyMeech_inverter` | James Meech | [JamesTimothyMeech/tt06-programmable-thing](https://github.com/JamesTimothyMeech/tt06-programmable-thing) | `0f6eaea4cc37f3142418e4cbd9a57fdda0808455` | Apache-2.0 | 1x2 | – | – | analog pins declared |
| tt06 | `tt_um_wokwi_395355133883896833` | FELIPE SD | [felipe-SD/tt06-wokwi-template-BIT_TEST](https://github.com/felipe-SD/tt06-wokwi-template-BIT_TEST) | `99be8383548cbc58a266b0452e8c4537eaaab764` | Apache-2.0 | 1x1 | – | – | no top module in project metadata |
| tt06 | `tt_um_toivoh_retro_console` | Toivo Henningsson | [toivoh/tt06-retro-console](https://github.com/toivoh/tt06-retro-console) | `0ba2cb6a3082c664f4839961a3639472d2e525c6` | Apache-2.0 | 3x2 | – | – | synthesis failed |
| tt06 | `tt_um_hpretl_tt06_tdc` | Harald Pretl | [iic-jku/jku-tt06-tdc-v1](https://github.com/iic-jku/jku-tt06-tdc-v1) | `beeb8db07992302216fbea7e0da7845b8ada2a2c` | Apache-2.0 | 1x1 | 1166 | 8115.2832 | measured |
| tt06 | `tt_um_MNSLab_BLDC` | Assoc. Prof. Dinçer Gökcen, Ethem Buğra Arslan, Batu Cem Özyurt | [BatuCem/tt06-mnslab-bldc-0](https://github.com/BatuCem/tt06-mnslab-bldc-0) | `0d6ce2c0a5b0b1780600dd711800506df73fdf3e` | Apache-2.0 | 4x2 | 7392 | 64351.7184 | measured |
| tt06 | `tt_um_wokwi_395055035944909825` | marsPRE | [marsPRE/tinytapeout_workshop](https://github.com/marsPRE/tinytapeout_workshop) | `50693c5b26485f320d264639f947fc45f10b2a3e` | Apache-2.0 | 1x1 | – | – | no top module in project metadata |
| tt06 | `tt_um_exai_izhikevich_neuron` | ExAI Dmitri Lyalikov | [existential-ai/izhekevich_neuron](https://github.com/existential-ai/izhekevich_neuron) | `3c96176dd22af711373543317ab76e14c3fbb72f` | Apache-2.0 | 2x2 | 2735 | 20065.4944 | measured |
| tt06 | `tt_um_vaf_555_timer` | Vincent Fusco | [vincentfusco/tt06_555](https://github.com/vincentfusco/tt06_555) | `d6d15863d6a5ec6e1ea4f2659cf53d1356629780` | Apache-2.0 | 1x2 | – | – | analog pins declared |
| tt06 | `tt_um_bomba1` | Arizaga Silva | [arizaga1/Latin_bomba](https://github.com/arizaga1/Latin_bomba) | `62d773d6f0c1fd22684e322ba0ab0db1bfea99cb` | Apache-2.0 | 1x1 | – | – | mapped cell without Liberty area |
| tt06 | `tt_um_wokwi_394640918790880257` | Roddy Romero; Gabriel Mota; Luis Davi Paganella; Vinicius Westphal De Paula; | [luisdavikp/tt06-IFSC_Keyboard_Locker](https://github.com/luisdavikp/tt06-IFSC_Keyboard_Locker) | `ff85216fd88ed0878ab6b29ee4f6ee181771502e` | Apache-2.0 | 1x1 | – | – | no top module in project metadata |
| tt06 | `tt_um_mattvenn_inverter` | Matt Venn | [mattvenn/tt06-inverter](https://github.com/mattvenn/tt06-inverter) | `4efe453fc1028e0a57fe4273216b5590e355f0eb` | Apache-2.0 | 1x2 | – | – | analog pins declared |
| tt06 | `tt_um_wokwi_395615790979120129` | Equipo6TESVG | [JuanSebastianMoya7/tt06-32b_fibonacci](https://github.com/JuanSebastianMoya7/tt06-32b_fibonacci) | `1394b391e6f6f270a4edee11542b3d3960bd51b6` | Apache-2.0 | 1x1 | – | – | no top module in project metadata |
| tt07 | `tt_um_eater_8bit` | Jason Kaufmann | [jasonkaufmann/tt07-beneater8bit](https://github.com/jasonkaufmann/tt07-beneater8bit) | `2220e3ec09fef4cbbfbde8cc4b850d104e2dca27` | Apache-2.0 | 1x2 | – | – | synthesis failed |
| tt07 | `tt_um_jleightcap` | Jack Leightcap | [jleightcap/tt07](https://github.com/jleightcap/tt07) | `8ed48304f74f94360a5ea46cd2ba23a3c9e08ae6` | unknown | 1x1 | – | – | pinned archive unavailable |
| tt07 | `tt_um_agurrier_mastermind` | Tom Gurrieri and Anthony Gurrieri | [agurrier/tt07-makerchip-template](https://github.com/agurrier/tt07-makerchip-template) | `591c0b59ece1fd958dd4210c6790343ee867eedc` | Apache-2.0 | 3x2 | – | – | declared source missing from archive |
| tt07 | `tt_um_lisa` | Ken Pettit | [kdp1965/tt07-um-lisa-ttlc](https://github.com/kdp1965/tt07-um-lisa-ttlc) | `c29f97c305a64d5b5d472fc577e3f693cc4ea89e` | Apache-2.0 | 8x2 | – | – | synthesis failed |
| tt07 | `tt_um_twin_tee_opamp_osc` | Matt Venn | [mattvenn/tt07-twin-tee-opamp-osc](https://github.com/mattvenn/tt07-twin-tee-opamp-osc) | `e4c9827ad839dde549cc23cc8d163ac26353b3a9` | Apache-2.0 | 1x2 | – | – | analog pins declared |
| tt07 | `tt_um_adonairc_dda` | Adonai Cruz | [adonairc/tt07-dda-van-der-pol](https://github.com/adonairc/tt07-dda-van-der-pol) | `3432bfa2a219c475e3e8a918b96ca25cba5a656c` | Apache-2.0 | 3x2 | 14438 | 114477.2928 | measured |
| tt07 | `tt_um_template` | Joseph Hsu | [JHsu01/tt07-clock](https://github.com/JHsu01/tt07-clock) | `0b8b9f4e4c177f0cad0b9ddb828c5dc099f49535` | Apache-2.0 | 1x1 | – | – | synthesis failed |
| tt07 | `tt_um_ender_clock` | ender | [ender110/tt07-clock](https://github.com/ender110/tt07-clock) | `06e62234b91c5e0854619810968ef71996dbc96b` | Apache-2.0 | 1x1 | 735 | 7687.3728 | measured |
| tt07 | `tt_um_KolosKoblasz_mixer` | Kolos Koblasz | [KolosKoblasz/tt07-mixer](https://github.com/KolosKoblasz/tt07-mixer) | `79ce878d2f4c3760930e311514db15b78f7d6d6f` | Apache-2.0 | 1x2 | – | – | analog pins declared |
| tt07 | `tt_um_lcasimon_tdc` | Luis Carlos Alvarez Simon | [luis-asimon/tt07_AnalogTdc](https://github.com/luis-asimon/tt07_AnalogTdc) | `adaef01bec3ffdf4cc12a1a05adc1829443c23a0` | Apache-2.0 | 1x2 | – | – | analog pins declared |
| tt07 | `tt_um_router` | Leeja & Saranya | [leeja-j/router_tinytapeout](https://github.com/leeja-j/router_tinytapeout) | `203cfc74c587d9687d7527de39c482ef231acada` | Apache-2.0 | 1x2 | 1063 | 11312.0992 | measured |
| tt07 | `tt_um_adia_psu_seq_test` | Chris Pacejo | [cpacejo/adia_psu_seq_test](https://github.com/cpacejo/adia_psu_seq_test) | `d81cf5b5eb6badef35777dafab87332be83bab1d` | Apache-2.0 | 1x1 | 60 | 721.9424 | measured |
| tt07 | `tt_um_analog_rf_readout_circuit` | Shilpa Pavithran, Vineeta V Nair, Sruthi P, Aravind S, Vyshnav P Dinesh, Aswani A R | [ShilpaPavithranManju/AnalogRF_peripheral_circuit](https://github.com/ShilpaPavithranManju/AnalogRF_peripheral_circuit) | `aa4607bc61bbc7c0052cd93f0c754775dbcbbdf5` | Apache-2.0 | 1x2 | – | – | analog pins declared |
| tt07 | `tt_um_wokwi_397268065185737729` | Dyrick Williams | [Dyrand/Tiny-Tapeout-Mini-Light-Up-Game](https://github.com/Dyrand/Tiny-Tapeout-Mini-Light-Up-Game) | `b74223654d9883bc65514ae0537d44690bbc16a1` | Apache-2.0 | 1x1 | – | – | no top module in project metadata |
| tt07 | `tt_um_vga_clock` | Matt Venn | [mattvenn/tt07-vga-clock](https://github.com/mattvenn/tt07-vga-clock) | `7a30cdd04f9efdb74a65fac3441d585483587cce` | Apache-2.0 | 1x1 | – | – | synthesis failed |
| tt07 | `tt_um_vzayakov_top` | Victor Zayakov | [vzayakov/tt07-pong-vga](https://github.com/vzayakov/tt07-pong-vga) | `991830edb2b3f3a98edc5bfef38a7bb6240bed73` | Apache-2.0 | 1x1 | 18686 | 126712.7776 | measured |
| tt07 | `tt_um_6bitaddr` | Nigel Coburn, Jason Murray | [njcoburn/tt07-verilog-template](https://github.com/njcoburn/tt07-verilog-template) | `4d331efc20d33be2a606883539cc3571cfa95ce5` | Apache-2.0 | 1x1 | 36 | 240.2304 | measured |
| tt07 | `tt_um_neural_network` | Kevin Gajardo, David Tapia | [Kevomlml/tt07_chipusm_neural_network](https://github.com/Kevomlml/tt07_chipusm_neural_network) | `bffdd5672e393de450e66fd86f7f2300ee9ccb31` | Apache-2.0 | 1x2 | 1860 | 15453.5712 | measured |
| tt07 | `tt_um_chip_rom` | Uri Shaked | [TinyTapeout/tt-chip-rom](https://github.com/TinyTapeout/tt-chip-rom) | `7b1d3638536711cabd8fd4d131e10a37cdd208df` | Apache-2.0 | 1x1 | 24 | 90.0864 | measured |
| tt07 | `tt_um_mitssdd` | MITS ECE | [mitsece/tt07-verilog-mitssdd](https://github.com/mitsece/tt07-verilog-mitssdd) | `29a4fa2926c7d9ecdd780c3448515357b9d92569` | Apache-2.0 | 1x2 | 1463 | 12227.9776 | measured |

`tt_um_CKPope_top` is also one of the four Phase 2 designs; both samples
record the same count, area and source archive digest for it.

### Reproducing the wide baseline

The wide run used the pinned Yosys, PDK and Liberty above and klt built
from `a0428f37c`, the `main` the draw was made on:

```sh
git worktree add --detach ../klt-a0428f37 a0428f37c
(cd ../klt-a0428f37 && uv sync --frozen --extra dev)
export PATH="$PWD/../klt-a0428f37/.venv/bin:$PATH"
klt version    # klt 0.9.3.dev6160+ga0428f37cc05
```

| Wide pin | Value |
| --- | --- |
| klt | `0.9.3.dev6160+ga0428f37cc05`, git commit `a0428f37cc0572faa118b5403ed977a85a1d9bfe` |
| Yosys | `Yosys 0.67+post (git sha1 b8e7da6f40ae8f552c116bf6c359b07c6533e159, Release, GNU /usr/bin/c++ 13.3.0)` |
| ABC | `UC Berkeley, ABC 1.01` |
| PDK | `sky130A`, `open_pdks f6eeac7dad085ffcc829ccfd721f7b4ce39edcf7` |
| Liberty | `sky130_fd_sc_hd__tt_025C_1v80`, SHA-256 `8e78e14442062dba34d414fca6490b2f6b96038d4510d1438ca44fee31487135` |

The draw uses the Phase 1 cache, its identifying User-Agent and a pacing
limit of one request per second. In the draw summary, `network_requests`
counts all attempts and `index_requests` counts the subset for indexes.
In each shuttle's ingest summary, `network_requests` counts that shuttle's
archive attempts. The cold run made 42 attempts, two for indexes and 20 for
each shuttle's archives. Replaying the draw reused both indexes and 38
archives and retried the two HTTP 404s, one per shuttle. The baseline reads
only the cache.

```sh
python scripts/tt_corpus_draw.py --shuttle tt06 --shuttle tt07 \
    --index-commit dfa8764c60911bd85ec42b9c30572c747cb81444 \
    --index-sha256 tt06=b133c63f2b78d345e7676abd76f71965af29c6efb4a8c8f9d4750286418d3703 \
    --index-sha256 tt07=6ed8537abab19ef35cbb221d5500c281f917085e8fd32731d12cc407000802d3 \
    --ingest --output /tmp/tt-wide-sample.json
cmp /tmp/tt-wide-sample.json tests/corpus/tt_sky130_wide_sample.json
python scripts/tt_corpus_baseline.py --sample tests/corpus/tt_sky130_wide_sample.json \
    --output /tmp/tt-wide-baseline.json
cmp /tmp/tt-wide-baseline.json tests/corpus/tt_sky130_wide_baseline.json
```

The baseline takes under two minutes. On 2026-11-30 two runs with these pins
were byte-identical, and the 18 counts and areas equal those of the
independent run recorded on #8183.

## Reproducing a Phase 1 number

The Phase 1 number to reproduce is Dog Battle: `klt drc` reports zero
violations on its pinned layout. `scripts/tt_corpus_sample.py` fetches the
two sample layouts at shuttle commit `622aa779a5e7cf4c1007c6f6ad939678d21897b0`
and runs `klt drc` on them, and fails unless every design is clean. Each
layout is pinned by SHA-256 in the sample; a layout `raw.githubusercontent.com`
refuses is read from the GitHub contents API at the same commit, and bytes from
either source must hash to the pin before DRC runs on them (issue #11475):

```sh
uv run --frozen python scripts/tt_corpus_sample.py
```

It needs `klt` with a KLayout engine and takes a few minutes. The same check
runs in CI on every pull request; the archived reports of the run on `main`
at `b6df1b14b5b4` show zero violations for both designs
([run 45648219286](https://github.com/2AMLogic/klayout-tools/actions/runs/45648219286)).
The runner's stage command is
`klt drc <layout> --deck gf180mcu --top <macro>`, against klayout-tools'
curated `gf180mcu` deck, which is not the foundry signoff runset.

The full campaign is in
[`docs/reports/tt-gf180mcu-corpus-run.md`](../reports/tt-gf180mcu-corpus-run.md),
which pins the klt build, KLayout version, deck hash, source commit and
shard layout it ran with and links the campaign ledger. It ran as seven paid
Spot launches with a cost bound of $17.86; it is documented for inspection,
not a command to rerun. Each row of its per-design table joins to
`tt_gf180_slots.tsv` by shuttle and macro for the repository, commit and
license.

## Limits of the published data

- Phase 2 covers four designs of one shuttle on one library and corner, and
  four recorded ABC recipes. All four area-map pairs are proven after the
  register-transition check. All 16 recipe pairs proved equivalent.
- The wide sample measures 18 of 40 drawn designs on one library and corner,
  with no optimization applied. Its 22 exclusions are limits of this flow on
  the pinned inputs, kept in the file so the denominator can be audited; they
  are not verdicts on the designs. Recipe sweeps and equivalence on the wide
  sample are not measured.
- The `abc-area-map` results compare two klt mappings on that library. The
  authors' side of "klt versus the authors" is read from the synthesis
  statistics the shuttle published, at the authors' own tool and PDK pins;
  the harness ran no external tool, measured no other library and
  established no equivalence between the two flows.
- The setup slack is a `netlist_estimate` at one corner: OpenROAD linked the
  mapped netlist to `sky130_fd_sc_hd__tt_025C_1v80` with an ideal clock on
  `clk` at the indexed period, no wire-load model, no parasitics and no
  placement. It describes the register-to-register paths of two mappings of
  the same RTL, not a routed design's timing, and it is not the authors'
  own timing. One of the four designs has no indexed clock rate, so three
  of four carry both baseline and candidate slack.
- The mapped netlists regenerate identically for the pinned Yosys source
  only, on two independently built `yosys-abc` binaries; no other Yosys or
  ABC version has been measured against it. The verdicts in the area-only
  Phase 2 files depend on the register-transition checker of `f4fef5b5ceba`,
  which the pinned klt lacks. The area-only files were regenerated byte for
  byte on 2026-11-30 from source, with the pinned klt mapping and the checker
  proving, in one replay at the pull request head; no other Yosys or ABC
  version was part of it ("Off the pinned build").
- The Phase 1 campaign ran `klt 0.9.0` on KLayout 0.30.13 with a
  300-second limit per stage. 19 DRC and 43 extraction timeouts are limits
  of that run, not verdicts on the designs. All eight designs with DRC
  findings differ from the foundry decks: the run record pins the cause on
  five and establishes a deck discrepancy, with the causes still open, on
  the other three.

## Upstream offers

**Status: nothing has been submitted.** No pull request, issue or public
write-up has been opened on any design's repository, and none will be
without the operator's approval. The 2026-08-10 classification on #520 holds
that a contribution under this project's identity is an outward-facing
action.

The operator ruled that this phase should close without an upstream offer. The three
proven area reductions compare two klt configurations, and "klt versus the
authors" lays each author's published synthesis statistics beside the klt
baseline; neither is an offer.

**What an offer must carry when one exists.** The harness measures
`klt synthesize` configurations and produces no change to a design's own
files, and a Tiny Tapeout project's flow runs its own synthesis. So what it
can offer an author is the measurement itself, as an issue or discussion on
the design's repository. A configuration that beats the baseline on a proven
pair is offered there with what was measured, the author's name with the
repository and commit, the count with its sample size and exclusions, the
verdict bound to the two netlist digests, and the reproduce commands above.
It is offered, not pushed. If a later configuration yields a change the
author's flow can consume, the same content is the pull request body.
Draft:

```text
Title: <design>: <N> -> <M> instances under <configuration> (klayout-tools benchmark)

Hi <author>. <title> is one of four tt06 designs in the Tiny Tapeout
benchmark we published (docs/guides/tinytapeout-benchmark.md), where it is
credited to you under its Apache-2.0 license.

Mapped to sky130_fd_sc_hd at tt_025C_1v80 with klt synthesize, the design at
<commit> uses <N> instances. With <configuration> it uses <M> (<signed
delta>), and Yosys proved the two mapped netlists equivalent. The proof is
bound to baseline <baseline_sha256> and candidate <candidate_sha256>. This is
one configuration on one library and corner, not a signoff result.

Both requests, both netlists and the reproduce commands are at <link>. We
are offering the measurement in case it is useful to you. It is your design;
close this if it is not.
```

The attribution lines for the four sample designs are in "Attribution" above.
