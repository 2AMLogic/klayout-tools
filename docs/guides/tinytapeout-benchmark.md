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
formal equivalence.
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
| `tests/corpus/tt06_sky130_sample.json` | Phase 2 sample: shuttle, repository and pinned commit of the four `tt06` designs | `29153b9409dfaae30bc83fab2e626c6285bf3f60313c6cb72816d29286a2ee19` |
| `tests/corpus/tt06_sky130_attribution.json` | Title and author of each Phase 2 design, read from the pinned shuttle index | `28b3842360ac95327c515a636fe96831945697c39f14b90ab47c64dda3153483` |
| `tests/corpus/tt_sky130_baseline.json` | Phase 2 baseline: per-design cell area, instance count, source digest and license, and the tool pins | `eb89532a6faac4ee10046715a8b371ef79fd7ff852fcd1f7c4a61dcdf67165b2` |
| `tests/corpus/tt_sky130_optimized.json` | Phase 2 results: baseline and candidate cell areas and counts, signed changes and formal verdict, or the exclusion reason | `183fa30e4830b5e9ca3253473383e0e61508394562d1faf8ae4e1d27f8bcc84e` |
| `tests/corpus/tt_sky130_authors.json` | The authors' submitted synthesis figures beside klt's default result: per design the artifact and its digest, the flow pins, both per-type histograms, the comparability filter and the signed differences, or the exclusion reason | `77087508be350779ddb613794b0cc0e5f311f542e1a2c73d103286f2a41ae18a` |
| `tests/corpus/synth_recipes/manifest.json` | The recorded recipe set: per recipe its name, its ABC script file beside the manifest and that file's SHA-256; the default flow has no script | `79e6abd6bac04af4fc47a8b83020f8b9a8c1caf2610658a97064d9b74e538ae9` |
| `tests/corpus/tt_sky130_recipes.json` | Recipe sweep: per recipe the proven and excluded count, per design every recipe's verdict with its mapped area when proven, and the winning recipe by area | `1e1b2ac60916e983ea0ddc9c145fc67264682a33de0aa6b40e7a7e3939052ef8` |
| `tests/corpus/tt_gf180_slots.tsv` | Phase 1 catalogue: repository, commit, SPDX license and license blob of each of the 108 GF180 slots | `0ce96c2b0c925db05db25203ff95eb5f2722cdc22d5d1412562f7b87179f06e1` |
| `tests/corpus/tt_gf0p2_drc_sample.json` | Phase 1 CI sample: the two pinned GF180 designs with title and author | `f2dbaf4bc66f5797c373d75fd0cacd77806da142e18cbbabde43970a232ec5e2` |

[`docs/reports/tt-gf180mcu-corpus-run.md`](../reports/tt-gf180mcu-corpus-run.md)
is the Phase 1 run record: every slot's `drc` and `extract` outcome, wall
time, markers and device counts, with provenance and cost. It is a written
report, so it carries no hash here.

The tools are `scripts/tt_corpus_fetch.py`, `tt_corpus_run.py`,
`tt_corpus_triage.py`, `tt_corpus_sample.py`, `tt_corpus_batch.py`,
`tt_corpus_baseline.py`, `tt_corpus_authors.py`, `tt_corpus_optimize.py`, `tt_corpus_recipes.py` and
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
archive digest and license, so every row of
`tt_sky130_baseline.json`, `tt_sky130_optimized.json`, `tt_sky130_recipes.json` and
`tt_sky130_authors.json` joins to this table by macro, repository and
commit.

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
equivalent.

| Design | Baseline area (µm²) | Candidate area (µm²) | Area change (µm²) | Baseline cells | Candidate cells | Cell change | Verdict |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | --- |
| `tt_um_8bitALU` | 760.7296 | 683.1552 | -77.5744 | 110 | 118 | +8 | equivalent |
| `tt_um_ALU` | 639.3632 | 606.8320 | -32.5312 | 97 | 127 | +30 | equivalent |
| `tt_um_CKPope_top` | 1493.9328 | 1442.6336 | -51.2992 | 169 | 219 | +50 | equivalent |
| `tt_um_LFSR_shivam` | 352.8384 | 337.8240 | -15.0144 | 38 | 46 | +8 | equivalent |

Mapped area is the sum of Liberty cell areas in `sky130_fd_sc_hd` at
`tt_025C_1v80`. A pair with an unpriced cell is excluded. The signed changes
in the table subtract the baseline from the candidate. The headline gives
each proven design equal weight and expresses savings relative to its baseline.

```text
Mean area reduction 5.74365% (4 included, 0 excluded). Mean instance-count reduction -22.2097% (4 included, 0 excluded)
```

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
mapping at 1435.1264 µm², 58.8064 µm² below the default. A wider sample is tracked in #8183 and proof coverage in
#8185.

## Reproducing a Phase 2 number

For `tt_um_LFSR_shivam`, mapped area falls from 352.8384 to 337.8240 µm²
and instance count rises from 38 to 46. The formal verdict is `equivalent`.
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
| ABC script | `area.abc`, SHA-256 `f7ab4fd5aaa2fca7ecbd4809d8f92a17cfcf543e063b26214e359e5c5bdad191` |

klt at that commit requires Python 3.10 or later. The published files do not
record the Python interpreter or the `klayout` wheel of the measuring host;
the pins above are the identities the runners check. The ABC script pin is
recipe one's script, the one `tt_sky130_optimized.json` records under
`optimization`; every recipe's script and hash is in the recipe table and in
the `recipes` array of `tt_sky130_recipes.json`, which carries these same
pins.

### Toolchain

Yosys must be on `PATH` as the `0.67+post` build at git sha1 `b8e7da6f`, with
its `yosys-abc` beside it, which is how the runners locate ABC. `yosys-abc`
compiles its build time into its version banner, so every rebuild carries a
new `(compiled ...)` stamp and a new binary hash; the runners pin the version
alone, and two independently built binaries have produced the same mapped
netlists on this sample. "Off the pinned build" below says what was measured
and what was not.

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

`tt_corpus_baseline.py` runs in about ten seconds. A silent `cmp` means the
four counts and every pin reproduced. `tt_um_LFSR_shivam` is the fourth
design; its `instance_count` is 38.

The authors' side then reads nine more artifacts through the same cache,
the shuttle `LICENSE` and two files per design, and re-maps each design
once:

```sh
root=$(klt pdk find --pdk sky130A --format json \
    | python -c 'import json, sys; print(json.load(sys.stdin)["root"])')
lib="$root/libs.ref/sky130_fd_sc_hd/lib/sky130_fd_sc_hd__tt_025C_1v80.lib"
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

The sweep maps both sides of every design, the gate proves each pair and the
report admits only proven pairs:

```sh
python scripts/tt_corpus_optimize.py prepare --work-dir run
root=$(klt pdk find --pdk sky130A --format json \
    | python -c 'import json, sys; print(json.load(sys.stdin)["root"])')
lib="$root/libs.ref/sky130_fd_sc_hd/lib/sky130_fd_sc_hd__tt_025C_1v80.lib"
sha256sum "$lib"    # 8e78e14442062dba34d414fca6490b2f6b96038d4510d1438ca44fee31487135
uv run --frozen python scripts/tt_corpus_equiv.py --pairs run/pairs.json \
    --output run/verdicts.json --liberty "$lib"
python scripts/tt_corpus_optimize.py report --pairs run/pairs.json \
    --verdicts run/verdicts.json --output run/results.json
cmp run/results.json tests/corpus/tt_sky130_optimized.json
```

`--work-dir` must be a directory that does not exist yet; it keeps both
requests, both mapped netlists and both reports of every design.
`tt_corpus_equiv.py` prints the headline,
shown under “The reported numbers”. A silent second `cmp` means
the results file reproduced.

To read the number from the regenerated file:

```sh
python - <<'EOF'
import json

with open("run/results.json") as stream:
    results = json.load(stream)
row = {x["macro"]: x for x in results["designs"]}["tt_um_LFSR_shivam"]
print(f"{row['baseline_area_um2']:.4f}", f"{row['optimized_area_um2']:.4f}",
      row["baseline_count"], row["optimized_count"], row["verdict"])
EOF
```

```text
352.8384 337.8240 38 46 equivalent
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

The shipped files, SHA-256
`183fa30e4830b5e9ca3253473383e0e61508394562d1faf8ae4e1d27f8bcc84e` and
`1e1b2ac60916e983ea0ddc9c145fc67264682a33de0aa6b40e7a7e3939052ef8`, differ
from those only in the `tt_um_CKPope_top` verdicts and areas, now proven by
the checker of `f4fef5b5ceba`, and in the summary counts that follow from
them. Every mapped `candidate_sha256` and every `pins` value is unchanged, so
the mapping still reproduces on the pinned klt. They were regenerated on a
tree that carries the checker, and no committed file records which klt build
ran the proofs: `pins` names the mapping build, not the checker.

On 2026-11-30 the commands above were replayed from source against these
shipped files, at the pull request head `6017c7e5274b` (a pull request head,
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

| Rebuilt file | SHA-256, identical to the committed file |
| --- | --- |
| Four-design baseline (`tt_sky130_baseline.json`) | `eb89532a6faac4ee10046715a8b371ef79fd7ff852fcd1f7c4a61dcdf67165b2` |
| Standalone area-map and sweep area-map, generated independently (`tt_sky130_optimized.json`) | `183fa30e4830b5e9ca3253473383e0e61508394562d1faf8ae4e1d27f8bcc84e` |
| Full four-recipe report (`tt_sky130_recipes.json`) | `1e1b2ac60916e983ea0ddc9c145fc67264682a33de0aa6b40e7a7e3939052ef8` |

The evidence is the operator's comment on pull request
[#8266](https://github.com/2AMLogic/klayout-tools/pull/8266#issuecomment-7293395707).
It covers these files at that head; the earlier runs above keep their own
recorded results.

Any other difference is off the pinned build. The runners compare the whole
pin set and exclude any row measured under a different one, so a different
Yosys build, ABC version, klt, PDK or Liberty makes
`tt_corpus_optimize.py prepare` report `baseline synthesis pins differ from
pinned baseline` for every design instead of emitting a results file. On
such a host, run the fetch and `tt_corpus_baseline.py` and compare the four
`instance_count` values with `tests/corpus/tt_sky130_baseline.json`.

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

## Reproducing a Phase 1 number

The Phase 1 number to reproduce is Dog Battle: `klt drc` reports zero
violations on its pinned layout. `scripts/tt_corpus_sample.py` fetches the
two sample layouts at shuttle commit `622aa779a5e7cf4c1007c6f6ad939678d21897b0`
and runs `klt drc` on them, and fails unless every design is clean:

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
- The `abc-area-map` results compare two klt mappings on that library. The
  authors' side of "klt versus the authors" is read from the synthesis
  statistics the shuttle published, at the authors' own tool and PDK pins;
  the harness ran no external tool, measured no other library and
  established no equivalence between the two flows.
- The mapped netlists regenerate identically for the pinned Yosys source
  only, on two independently built `yosys-abc` binaries; no other Yosys or
  ABC version has been measured against it. The verdicts in the shipped
  Phase 2 files depend on the register-transition checker of `f4fef5b5ceba`,
  which the pinned klt lacks. The shipped files were regenerated byte for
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
