# Tiny Tapeout benchmark harness (Epic #520)

This page is the README of the Tiny Tapeout benchmark harness. It records
what the harness measured, where the per-design data and its attribution
live, the exact commands, pins and tool versions that reproduce a reported
number, and the status of the upstream offers. It is Phase 3 of
[#520](https://github.com/2AMLogic/klayout-tools/issues/520) (issue #8119).
Phase 1 built the fetch cache, the `drc`/`lvs`/`extract` runner and the
triage tool, and ran `drc` and `extract` over the GF180 shuttles. Phase 2
measured synthesis baselines, ran one optimization configuration against
them, gated every result on formal equivalence, timed each mapped netlist
under the clock its design was submitted for (#8182), and joined each
baseline to the figures the authors' own flow published.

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
| `tests/corpus/tt_gf180_slots.tsv` | Phase 1 catalogue: repository, commit, SPDX license and license blob of each of the 108 GF180 slots | `0ce96c2b0c925db05db25203ff95eb5f2722cdc22d5d1412562f7b87179f06e1` |
| `tests/corpus/tt_gf0p2_drc_sample.json` | Phase 1 CI sample: the two pinned GF180 designs with title and author | `f2dbaf4bc66f5797c373d75fd0cacd77806da142e18cbbabde43970a232ec5e2` |

[`docs/reports/tt-gf180mcu-corpus-run.md`](../reports/tt-gf180mcu-corpus-run.md)
is the Phase 1 run record: every slot's `drc` and `extract` outcome, wall
time, markers and device counts, with provenance and cost. It is a written
report, so it carries no hash here.

The tools are `scripts/tt_corpus_fetch.py`, `tt_corpus_run.py`,
`tt_corpus_triage.py`, `tt_corpus_sample.py`, `tt_corpus_batch.py`,
`tt_corpus_baseline.py`, `tt_corpus_authors.py`, `tt_corpus_optimize.py` and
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
`tt_sky130_optimized.json` and `tt_sky130_authors.json` joins to this table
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

## Reproducing a Phase 2 number

For `tt_um_LFSR_shivam`, mapped area falls from 352.8384 to 337.8240 µm²,
instance count rises from 38 to 46, and worst setup slack at the submitted
50 MHz clock moves from 19.3867 to 19.3410 ns. The formal verdict is
`equivalent`. The same commands
regenerate both published Phase 2 files byte for byte when every pin below
matches.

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
the pins above are the identities the runners check. The Yosys banner
carries the compiler that built it, and `write_verilog` writes that banner
into line 1 of every netlist, so a build of the same source with another
compiler changes the eight netlist digests; a different OpenROAD changes
only the slack, which the runners then exclude by name.

### Toolchain

Yosys must be on `PATH` as the `0.67+post` build at git sha1 `b8e7da6f`, with
its `yosys-abc` beside it, which is how the runners locate ABC. A build of
that source with the compiler named in the banner reproduces both files
byte for byte. `yosys-abc` compiles its
build time into its version banner, so every rebuild carries a new
`(compiled ...)` stamp and a new binary hash; the runners pin the version
alone, and two independently built binaries have produced the same mapped
netlists and byte-identical files on this sample. "Off the pinned build"
below says what does not reproduce.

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
git worktree add ../klt-66333db1 66333db112d3d24abbf4cbb4db5886f661e80709
(cd ../klt-66333db1 && uv sync --frozen --extra dev)
export PATH="$PWD/../klt-66333db1/.venv/bin:$PATH"
klt version    # klt 0.9.3.dev5792+g66333db112d3
```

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

The sweep maps both sides of every design, times each mapped netlist, the
gate proves each pair and the report admits only proven pairs:

```sh
python scripts/tt_corpus_optimize.py prepare --work-dir run
root=$(klt pdk find --pdk sky130A --format json \
    | python -c 'import json, sys; print(json.load(sys.stdin)["root"])')
lib="$root/libs.ref/sky130_fd_sc_hd/lib/sky130_fd_sc_hd__tt_025C_1v80.lib"
sha256sum "$lib"    # 8e78e14442062dba34d414fca6490b2f6b96038d4510d1438ca44fee31487135
python scripts/tt_corpus_equiv.py --pairs run/pairs.json --output run/verdicts.json \
    --liberty "$lib"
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

### Off the pinned build

A rebuilt `yosys-abc` is on the pinned build: the runners pin the ABC
version, not the binary, so the commands above reproduce both files on any
build of the pinned Yosys source and compiler. On 2026-11-28 a host with the
pinned Yosys,
PDK and Liberty, a rebuilt `yosys-abc` (`UC Berkeley, ABC 1.01 (compiled
Nov 22 2026 07:08:28)`, SHA-256
`339f646104bb8238308cdffbb472aec78088851c2bf593e0f6cd8aef12519eae`)
and KLayout 0.30.13 produced the four mapped baseline netlists with the
`baseline_sha256` digests published in `tt_sky130_optimized.json`, and with
klt `0.9.3.dev6021+gbfcb6cee90ee` it reproduced the four counts. On
2026-11-29 both `cmp` calls above were silent on a host with that binary and
the pinned klt. On 2026-11-30 both were silent again on a host with the
pinned klt, a Yosys built from the `v0.67` release source with
`GNU /usr/bin/c++ 13.3.0` by `scripts/install-yosys.sh`, OpenROAD
`26Q3-1510-g6cb3f2b704` through the Docker wrapper, and the pinned PDK: the
eight netlist digests, counts, areas and verdicts were unchanged, and the
timing rows above were measured on that host.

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
  one optimization configuration. All four carry a proven result; the
  `tt_um_CKPope_top` proof is a register-transition proof, which depends on
  every register being identifiable by an RTL name on both sides.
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
- Byte-exact regeneration of the Phase 2 files is confirmed for the pinned
  Yosys source and compiler, on two independently built `yosys-abc`
  binaries, and for OpenROAD `26Q3-1510-g6cb3f2b704`; no other Yosys, ABC
  or OpenROAD version has been measured against it.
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
