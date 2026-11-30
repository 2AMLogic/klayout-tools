# LibreLane corpora as test inputs: inventory, pins and fetch

**Status:** inventory, implemented. Issue
[#8207](https://github.com/2AMLogic/klayout-tools/issues/8207), slice 1 of
[#8206](https://github.com/2AMLogic/klayout-tools/issues/8206) ("use
LibreLane's public corpora as klayout-tools test inputs"); the `ci-designs`
shipped layouts are run through `klt` by
[#8210](https://github.com/2AMLogic/klayout-tools/issues/8210) (slice 4,
section "The shipped `ci-designs` layouts through `klt`"). Every fact below
was read from the pinned trees on 2026-11-30; re-check against the tree before
relying on a count (see "Re-deriving these facts").

## Why a cache, not a vendored copy

The LibreLane project publishes three public test corpora. They are inputs
klayout-tools did not author, so they exercise our checks on designs we did
not write. None of it is committed here:

- together they are ~400 MB on disk (section "Size"), already versioned
  upstream;
- two of the three repositories carry **no licence file** (section
  "Licence"), so nothing from them may be redistributed from this repo;
- git submodules were rejected for the same size reason and because every
  checkout would fetch them.

Instead `scripts/fetch-librelane-corpora.sh` fetches each corpus at a pinned
commit into the gitignored `.cache/librelane-corpora/`, and tests skip with a
specific reason when that cache is absent -- so CI, which does not fetch the
corpora, stays green.

## Pins, fetch, cache and the test helper

| Piece | Role |
| ----- | ---- |
| `scripts/librelane-corpora-pins.env` | The **one** place the pins live. `KEY=VALUE`, parsed (never sourced) by the script and by the helper under the same rules; an unknown key, a duplicate, an empty value, a URL that is not `https://` or `file://`, a malformed commit, or a corpus missing its `_URL` or its `_COMMIT` fails closed in both. A corpus is declared by any of its keys, so a group that lost its `_URL` is rejected rather than silently dropped. |
| `scripts/fetch-librelane-corpora.sh` | `git fetch --depth 1 <url> <commit>` into a scratch directory, verifies `HEAD` equals the pin, writes `.fetched-commit`, then moves the directory into place -- so a failed or interrupted run never leaves a half-fetched cache and never disturbs one already at its pin. Idempotent: a corpus already at its pin is left alone (no network). `--force` refetches; `--check` fetches nothing and exits 1 unless every corpus is at its pin (marker **and** the checkout's real `HEAD`, below). Needs git in every mode. |
| `.cache/librelane-corpora/<corpus>/` | The cache (gitignored). One shallow checkout per corpus; `.fetched-commit` records the `HEAD` verified at fetch time. `$KLT_LIBRELANE_CORPORA_DIR` overrides the root for a shared or read-only checkout. |
| `tests/helpers/librelane_corpus.py` | Finds the cache (`$KLT_LIBRELANE_CORPORA_DIR`, then the active checkout, then the checkout a Loom worktree hangs off), exposes `requires_corpus(name)` (a `pytest.mark.skipif`-style gate), `corpus_root(name)` and `corpus_provenance(...)`. |

GitHub serves any commit that is still reachable by SHA, so each pin is a
single commit and a moved upstream `HEAD` cannot change what a pin means.

To bump a pin: change `_COMMIT` (and `_BRANCH`) in the pin file, run
`scripts/fetch-librelane-corpora.sh --force`, update this document's corpus
section in the same change, and re-run
`uv run --extra dev pytest tests/test_librelane_corpus_helper.py`.

Using a corpus in a test:

```python
import json

from helpers.librelane_corpus import corpus_provenance, corpus_root, requires_corpus


@requires_corpus("step-unit-tests")  # skips, with a reason, when absent
def test_something(record_property):
    root = corpus_root("step-unit-tests")  # refuses a cache at the wrong commit
    record_property(
        "librelane_corpus",
        json.dumps(corpus_provenance("step-unit-tests"), sort_keys=True),
    )
```

**"At the pin" is decided by the checkout, not by the marker alone.** Both
readers (the script and the helper) require the `.fetched-commit` marker
*and* the checkout's real `HEAD` (`git --git-dir=<cache>/<corpus>/.git
rev-parse HEAD`) to equal the pin. The marker is untracked, so it survives a
`git checkout` inside the cache that moves the tree; a reader that trusted it
alone would call that cache `present`, reuse it, and report the pinned
commit's provenance for files from another commit. `--git-dir` names the
repository outright because the cache sits inside this checkout: git run in
the cache directory would otherwise walk up and report *this* repository's
`HEAD`.

A cache that is not at the pin -- a marker for another commit, a `HEAD` that
differs from the marker, or a `HEAD` that cannot be read (no `.git`, no git
on `PATH`) -- is never used and never skipped over silently: `--check`
prints `stale @ <HEAD> (pinned <sha>; marker records <sha>)` and exits 1, a
plain run refetches it, the gate does not skip, and `corpus_root` and
`corpus_provenance` raise with the commits involved and the remedy, so a
stale cache fails loudly instead of testing (or attesting) unpinned data.

**A saved `Corpus` is a snapshot, so attesting from one re-checks the disk.**
`resolve_corpus` returns a frozen object whose `status` describes the cache
when it was read. `corpus_provenance(<Corpus>)` does not believe that field:
it re-reads the marker and the real `HEAD` of that object's own `path` against
its `pin` at the call. Resolving once at module scope and attesting per test
is therefore safe: a cache that moved in between (another sweep refetching a
bumped pin into the shared `.cache/` replaces the directory) raises, and
attests again once the cache is back at the pin. It judges the path the object
names and does not re-resolve, which could silently attest a different root.

**Not detected:** uncommitted edits to the working tree under an at-pin
`HEAD` (a modified or deleted file). Checking would mean stat-ing every file
of a 400 MB cache on each test collection; run
`scripts/fetch-librelane-corpora.sh --force` if a cache may have been edited.
Nor can anything detect a cache that moves *after* a check returns: the
check is at the call, not held for the test that follows.

## Licence

Recorded here because it decides what may be done with each corpus. "No
licence file" means all rights reserved by default: fetch and read locally as
test input, commit and redistribute nothing.

| Corpus | Licence (2026-11-30) | Evidence |
| ------ | -------------------- | -------- |
| `librelane-ci-designs` | **No repository-level licence file.** Per-design: "Each design has its own license. You may check the source headers for the files for said license." | `Readme.md` at the pin; GitHub reports no licence; no `LICENSE*`/`COPYING*` in the tree |
| `librelane-step-unit-tests` | Apache-2.0 | `License` at the repository root; GitHub reports `Apache-2.0` |
| `librelane-metrics` | **No licence file** on the default branch or on the pinned `commit-<sha>` branch | Only `Readme.md` and `*.metrics.json` in both trees; GitHub reports no licence |

## The corpora

### `librelane-ci-designs` — flow-configured designs, five with layout

| | |
| --- | --- |
| URL | `https://github.com/librelane/librelane-ci-designs.git` |
| Pinned commit | `eef8e18b03c4d5fadbaa48a6a72c2b9aee7e5372` (tip of `main` on 2026-11-30) |
| Licence | none at repository level; per design, in source headers |
| Size on disk | 144 MB (97 MB of files + 48 MB shallow `.git`); GitHub's packed size is 48 MB |
| PDKs targeted | Not fixed by the configs: LibreLane's CI matrix picks the PDK. 16 configs carry `pdk::sky130*` overrides and 7 carry `pdk::gf180mcu*`; the same design names appear in the metrics corpus on gf180mcuD, ihp sg13g2 and sky130A |
| Cache directory | `.cache/librelane-corpora/ci-designs/` |

167 files. 42 design directories plus `.common/` (`signoff.sdc`) and
`.ip-root/` (`dependencies.json`). Almost everything is RTL plus a flow
config: 56 `.v` (and 2 `.vhdl`), 36 `config.json`, 1 `config.yaml`, 2
`config.tcl`, 10 `.cfg`, 9 `.sdc`, 3 `.spef`. The README's own warning
applies: the designs exist to exercise LibreLane, "some of them are pretty
bad", and are not references.

**Layouts present (5 designs, 15 files):**

| Design | Layout files |
| ------ | ------------ |
| `aes_user_project_wrapper` | `gds/aes_example.gds.gz`, `lef/aes_example.lef`, `fixed_dont_change/user_project_wrapper.def` |
| `caravel_upw` | `macros/user_proj_example{,2}.{gds,lef}` |
| `io_placer` | `macros/user_proj_example{,2}.{gds,lef}` |
| `manual_macro_placement_test` | `macros/spm/{gds, mag_gds}/spm.magic.gds`, `macros/spm/lef/spm.lef` |
| `double_height` | `dummy_doubleheight.lef` (LEF only) |

The other **37 designs ship RTL and config only** (`spm`, `gcd`, `inverter`,
`fsm`, `aes`, `aes_core`, `salsa20`, `picorv32a`, `regfile_2r1w`, `mem_1r1w`,
`usb`, `xtea`, `zipdiv`, ...): a layout exists for them only after a
LibreLane run. "Designs that need a LibreLane run" below tabulates them with
their PDKs.

**Not fetched:** the tree has one gitlink, `caravel_user_project_example_full/src`
(`efabless/caravel_user_project`, a submodule). The shallow fetch does not
recurse submodules, so that directory is empty in the cache. None of the
layout files above lives in it.

### `librelane-step-unit-tests` — per-step inputs and expectations, all sky130A

| | |
| --- | --- |
| URL | `https://github.com/librelane/librelane-step-unit-tests.git` |
| Pinned commit | `b221000b404735ce46c2ad7665c5561e832f4a1e` (tip of `main` on 2026-11-30) |
| Licence | Apache-2.0 (`License` at the root) |
| Size on disk | 255 MB (212 MB of files + 43 MB shallow `.git`); GitHub's packed size is 43 MB |
| PDKs targeted | sky130A only: every case config names `sky130_fd_sc_hd` cells |
| Cache directory | `.cache/librelane-corpora/step-unit-tests/` |

964 files under `by_id/<step id>/<case>/`, 41 step ids and 178 cases. Each
case holds `config.json` (LibreLane config variables), the step's input
files, `state_in.json` (170 cases) and usually `handler.py` (141 cases), the
expectation as a LibreLane-harness assertion. `common/{openroad,yosys}` holds
scripts shared by cases; `dedup` is a `jdupes` hard-link helper.

File mix: 348 `.json`, 169 `.py`, 122 `.def`, 85 `.ref`, 61 `.gds`, 53 `.v`,
37 `.lef`, 23 `.spef`, 16 `.sdc`, 8 `.spice`, 6 `.tcl`, 5 `.odb`, 5 `.cfg`.
Individual DRC inputs are small: `klayout.drc/001-drc_clean/inverter.gds` is
43,772 bytes.

**Cases by what they ship:** 47 with a GDS, 88 with DEF/ODB only, 43 with
netlist/config only.

| Step id | Cases | Ships | Step id | Cases | Ships |
| ------- | ----- | ----- | ------- | ----- | ----- |
| `checker.holdviolations` | 5 | netlist | `openroad.checkantennas` | 3 | DEF/ODB |
| `checker.linttimingconstructs` | 3 | netlist | `openroad.detailedplacement` | 3 | DEF/ODB |
| `checker.maxcapviolations` | 1 | netlist | `openroad.detailedrouting` | 7 | DEF/ODB |
| `checker.maxslewviolations` | 1 | netlist | `openroad.fillinsertion` | 3 | DEF/ODB |
| `checker.setupviolations` | 5 | netlist | `openroad.floorplan` | 10 | netlist |
| `checker.wirelength` | 4 | netlist | `openroad.generatepdn` | 7 | DEF/ODB |
| `klayout.drc` | 3 | GDS | `openroad.globalplacement` | 8 | DEF/ODB |
| `klayout.render` | 2 | DEF/ODB | `openroad.globalrouting` | 1 | DEF/ODB |
| `klayout.streamout` | 4 | DEF/ODB, GDS | `openroad.ioplacement` | 3 | DEF/ODB |
| `klayout.xor` | 6 | GDS | `openroad.rcx` | 4 | DEF/ODB, GDS |
| `magic.drc` | 7 | GDS | `openroad.repairdesignpostgpl` | 1 | DEF/ODB |
| `magic.spiceextraction` | 3 | GDS | `openroad.stapostpnr` | 5 | DEF/ODB, netlist |
| `magic.streamout` | 6 | GDS, DEF/ODB | `openroad.staprepnr` | 2 | netlist |
| `magic.writelef` | 11 | GDS | `openroad.tapendcapinsertion` | 3 | DEF/ODB |
| `netgen.lvs` | 3 | GDS, netlist | `odb.addpdnobstructions` | 5 | DEF/ODB |
| `verilator.lint` | 2 | netlist | `odb.applydeftemplate` | 6 | DEF/ODB |
| `yosys.synthesis` | 6 | netlist | `odb.checkdesignantennaproperties` | 4 | DEF/ODB |
| | | | `odb.checkmacroantennaproperties` | 3 | GDS |
| | | | `odb.customioplacement` | 5 | DEF/ODB |
| | | | `odb.manualmacroplacement` | 3 | GDS |
| | | | `odb.portdiodeplacement` | 4 | DEF/ODB |
| | | | `odb.removepdnobstructions` | 6 | DEF/ODB |
| | | | `odb.reportdisconnectedpins` | 7 | DEF/ODB |
| | | | `odb.setpowerconnections` | 3 | GDS, DEF/ODB |

The layout-relevant cases: `klayout.drc` (`001-drc_clean`, `002-drc_vios`,
`003-drc_bad_gds`), `klayout.xor` (`inverter.klayout.gds` against
`inverter.magic.gds`; `001-success`, `002-failure`, ...), `magic.drc` (7),
`magic.spiceextraction` (3), `netgen.lvs` (`001-success-top-level-pins`,
`002-success-flatten`, `003-fail-no-flatten`), `magic.writelef` (11).

### `librelane-metrics` — stored CI metrics, one branch per measured commit

| | |
| --- | --- |
| URL | `https://github.com/librelane/librelane-metrics.git` |
| Pinned branch | `commit-00eebe1f84ea88507acb9ff83c8431fb5e89689c` -- the LibreLane commit these metrics measure |
| Pinned commit | `008fcd759bfc2e633c3b9c6ba76b0836b649b268` (that branch's tip on 2026-11-30; the default branch `main` at `9e06dea7aaa3b508bd77fdd3dde833296693cc39` holds only `Readme.md`) |
| Licence | none found |
| Size on disk | 2.1 MB |
| PDKs covered | gf180mcuD, ihp sg13g2, sky130A (table below) |
| Cache directory | `.cache/librelane-corpora/metrics/` |

The README: "This repository stores metrics from the CI runs of OpenLane
2.0.0+'s `main` branch ... Each commit's metric results are stored in a
branch named `commit-$GIT_SHA`." The pinned branch holds 88
`<pdk>-<scc>-<design>.metrics.json` files and nothing else. Each is a flat
`{metric: value}` object keyed by LibreLane's metric names, with per-corner
variants spelled `...__corner:<corner>` and a corner-agnostic aggregate.

| PDK | Standard-cell library | Designs | Files |
| --- | --------------------- | ------- | ----- |
| sky130A | `sky130_fd_sc_hd` | 37 (`APU`, `EF_GPIO`, `EF_PSRAM_CTRL_V2`, `EF_TCC32`, `EF_UART`, `MS_CLK_RST`, ...) | 37 |
| sky130A | `sky130_fd_sc_hdll`, `sky130_fd_sc_ls`, `sky130_fd_sc_ms` | `xtea` each | 3 |
| gf180mcuD | `gf180mcu_fd_sc_mcu7t5v0` | 14 (`APU`, `blink`, `cell_inverter`, `hold_violations_1..3`, ...) | 14 |
| gf180mcuD | `gf180mcu_fd_sc_mcu9t5v0` | 7 | 7 |
| gf180mcuD | `gf180mcu_as_sc_mcu7t3v3` | 7 | 7 |
| ihp | `sg13g2` (files named `ihp-sg13g2-sg13g2_stdcell-<design>`) | 20 | 20 |

Metrics named after our own checks are present per design:
`klayout__drc_error__count`, `magic__drc_error__count`,
`magic__illegal_overlap__count`, `design__xor_difference__count`,
`design__lvs_{device_difference,net_difference,property_fail,error,unmatched_device,unmatched_net,unmatched_pin}__count`,
`route__drc_errors__iter:<n>` and `route__drc_errors`, plus the
`timing__*`, `power__*`, `design__instance__*`, `antenna__*` and
`design__power_grid_violation__count` families.

### `librelane-signoff-regression` — not fetched

`git ls-remote HEAD` returns no refs (2026-11-30): the repository has no
commits. There is nothing to pin, so the pin file has no entry for it.

## The shipped `ci-designs` layouts through `klt`

Issue [#8210](https://github.com/2AMLogic/klayout-tools/issues/8210), slice 4
of #8206. The tests are `tests/test_librelane_ci_design_layouts.py`; the table
they assert is `tests/helpers/librelane_ci_design_layouts.py`.

### Inspection

Seven GDS paths identify **five distinct files**. Two pairs of paths share
bytes, as confirmed by Git blob IDs and SHA-256. Every
file is a non-trivial sky130A layout -- dbu 1 nm, the sky130A layer numbers
(`li1` 67/20 to `met5` 72/20, `mcon` 67/44, `via` 68/44 ...), and **no master
but `sky130_fd_sc_hd__*` / `sky130_ef_sc_hd__*` cells** -- so **nothing is
empty or a placeholder and nothing is dropped**. In particular the issue's
"look like placeholder user-project blocks" is not supported: the
`user_proj_example` macros are 53,229-placement standard-cell layouts. Read
with KLayout 0.30.13 at the pin on 2026-11-30:

| File | Also shipped at (same bytes) | Bytes | Cells | Top | Layer pairs | Top-level placements | Masters |
| ---- | ---------------------------- | ----: | ----: | ---- | ----------: | -------------------: | ------: |
| `manual_macro_placement_test/macros/spm/gds/spm.magic.gds` | `.../spm/mag_gds/spm.magic.gds` | 760,848 | 24 | `spm` | 40 | 1,084 | 23 |
| `caravel_upw/macros/user_proj_example.gds` | `io_placer/macros/user_proj_example.gds` | 8,095,958 | 58 | `user_proj_example` | 35 | 53,229 | 57 |
| `caravel_upw/macros/user_proj_example2.gds` | — | 7,940,144 | 58 | `user_proj_example2` | 35 | 53,229 | 57 |
| `io_placer/macros/user_proj_example2.gds` | — | 7,940,130 | 58 | `user_proj_example2` | 35 | 53,229 | 57 |
| `aes_user_project_wrapper/gds/aes_example.gds.gz` | — | 16,177,234 (81,736,718 expanded) | 203 | `aes_example` | 36 | 104,610 | 202 |

"Top-level placements" counts the instances directly under the top cell;
"masters" the distinct cell types among them. The two `user_proj_example2`
files are different bytes but **one layout**: `LayoutDiff` finds them
identical (cells, instances, shapes, texts), and the 14-byte difference is
GDS header metadata (`BGNLIB`/`BGNSTR` timestamps and `LIBNAME`).
`user_proj_example.gds` is the same layout again under another top cell name:
`LayoutDiff` is `True` once the top cell is renamed, the flattened per-layer
XOR is empty on every layer, and only the timestamps (and top name) differ. So
the seven paths are five files but three distinct layouts (`spm`,
`user_proj_example`, `aes_example`); the `user_proj_example` columns below are
one design measured on its byte variants, not independent results.
`spm.magic.gds` is the one file whose top cell is not its file stem, and
`aes_example.gds.gz` the one gzipped input; `klt` reads both as they ship.
`double_height/dummy_doubleheight.lef` is a LEF-only dummy macro: nothing to
check.

### Verdicts

**No flow verdict ships beside these files, so there is no comparison to make
and no disagreement to file.** LibreLane's `klayout.drc`, `magic.drc`,
`magic.spiceextraction` and `netgen.lvs` steps run on the *final* layout a
design produces with these macros as inputs, and the `metrics` corpus records
those final layouts -- measured from another `ci-designs` commit ("Joining the
corpora"). The stored metrics are therefore not shown next to these rows:
#8210 reads `ci-designs` alone and joins nothing. What follows is klt's
verdict alone, at klt `c31c6d29722b`, KLayout 0.30.13 (the standalone binary
0.30.12), open_pdks sky130A `f6eeac7dad08`. Wall times are single runs on the
shared dispatch worker while other sweeps ran (upper bounds); the
maintainer's uncontended measurements are in the issue.

| Check | `spm` | `user_proj_example` layout (three files, four paths) | `aes_example` |
| ---- | ----- | ---------------------------------- | ------------- |
| `klt drc --deck sky130` (curated) | **clean**, exit 0; 105 rules checked, 48 inapplicable; 7.8 s | **clean**, exit 0; 93 checked, 60 inapplicable; 143 s | not run -- see "Not run" |
| `klt drc --engine klayout` on the PDK's `sky130A_mr.drc` (`feol=true beol=true floating_met=false offgrid=true`, 256 categories, deck SHA-256 `caf4a6b0…`, both asserted by the test) | **clean**, exit 0; 6.4 s | **clean**, exit 0; 94 s, 1.1 GiB | **clean**, exit 0; 282 s, 2.3 GiB |
| `klt extract --deck sky130` | 2,256 NFET + 2,256 PFET; 1,733 nets, 376 pins; 4.3 s | 41,109 NFET + 41,109 PFET + 636 `diode_pw2nd_05v5`; 3,713 nets, 933 pins; 280 s, 1.1 GiB | not run |
| `klt erc --pdk sky130` | **`clean_partial`**, exit 0; 938 gates, 0 findings; both rails one island; 1.8 s | **`clean_partial`**, exit 0; 2,364 gates, 0 findings; both rails one island; 21–25 s | **`violations`**, exit 3; 69,120 gates, `erc_status` `clean`; 112 s, 1.3 GiB |
| `klt lvs` against the shipped gate-level Verilog | **`match`**, exit 0; 36/36 signal pins; `power_connectivity.status` **`match`** over 1,084 instances; 6.8 s | no gate-level netlist (the sibling `.v` is behavioural RTL) | verdict unknown -- see "Not run" |

Three things a reader of the table needs:

- **Which PDK a layout targets is read from its layers and cells, not its
  config.** Only `caravel_upw`, `io_placer` and `manual_macro_placement_test`
  fix `PDK: sky130A`; `aes_user_project_wrapper` does not, and its macro is
  sky130A all the same.
- **The `user_proj_example` macros label their rails where the stock sky130
  ERC stack does not look.** Their 607 signal labels sit on 69/16 and the two
  supply labels (`vccd1`, `vssd1`) on 71/16; with the stock `/5` text layers
  ERC reports two `erc.unconnected_net` findings that are not there. The tests
  declare those text layers (`met2` 69/16, `met4` 71/16) and the two rails.
  `spm` and `aes_example` use the stock layers with `VGND`/`VPWR`.
- **The `aes_example` antenna result is a klt finding with no flow
  counterpart.** Four gates (`gate10696`, `gate13995`, `gate17036`,
  `gate28783`) exceed klt's stock sky130 li1 limit of 75 (`.li.1`, "Max EA/A
  w/o diode"): ratios 102.125, 143.750, 91.974 and 91.974. The corpus holds
  no antenna verdict for this macro -- the flow's `checkantennas` runs on the
  final layout -- so this is recorded, not filed. Connectivity is clean.

**Negative controls (asserted by the tests, all on `spm`).** A met5
(72/20) rectangle from (50.0, 17.5) to (50.5, 20.90) µm extends the lower
rail until it touches the upper one: `klt erc` turns `violations` (exit 3)
with one `erc.supply_short` for `VGND`/`VPWR`, and `klt lvs` keeps signal
`match` (exit 0) while `power_connectivity.status` turns `mismatch` with one
`power.unexpected_pin_net` per rail -- the two verdicts are reported
separately for exactly this reason. Moving instance `_194_`'s `A1` from
`net36` to `clk` in the Verilog only turns the signal compare `mismatch`
(exit 3) and leaves power `match`.

A met5 bridge is also a broken-layout control for both DRC decks (curated:
exactly one `met5.width.1`; native: one `m5.1` added to the unbridged run on
the same engine), so each DRC verdict is shown to read this layout's met5.

**The native-deck verdict is pinned to the `klayout` binary 0.30.12, not only
to the deck.** The deck bytes (SHA-256) and the 256-category count are
asserted, but the engine that runs the deck is a third input, and the test
skips unless `klayout -v` reports 0.30.12 (the Python module the other tests
use is 0.30.13). **Measured counter-example:** on the same pinned deck and
switches, KLayout **0.30.10** (which satisfies `klayout>=0.30` and is not
flagged by `provenance.klayout_version_mismatch`) reports **37 violations** on
`spm.magic.gds`: `li.5` x1 (in `sky130_fd_sc_hd__clkbuf_4`), `m2.4` x11,
`m2.5` x11, `m3.4` x10, `via3.4` x4 (in `spm`). The PDK's own
`sky130_fd_sc_hd__clkbuf_4`, copied alone out of `libs.ref`, fails `li.5`
there too, so at least that hit is an engine effect, not a layout defect. The
36 routing hits are **not separated** into engine versus design. A red native
test on another binary is therefore a version question first; this module does
not decide it.

The LVS request: `layout.top=spm`, `deck=sky130`, `top_cell_pins=true`, the
36 signal `PIN` names of `spm.lef` as `declared_pins`, every
`sky130_fd_sc_hd__*` / `sky130_ef_sc_hd__*` cell abstracted with the two LEFs
in `libs.ref/sky130_fd_sc_hd/lef/`; `reference.form=gate-level-verilog`,
`pdk=sky130A`, `library=sky130_fd_sc_hd`, `pin_order_files` the library CDL
plus `spice/sky130_ef_sc_hd__decap_12.spice` (the EF decap needs its own pin
order); `options.strict_top_level_pin_count`, `anchor_top_level_pins`,
`power_connectivity.expected_nets={"VGND":"VGND","VPWR":"VPWR"}`.

### Tiers

Default tier = reads the corpus, skips with the #8207 reason when the cache
is absent; `slow` = the existing marker in `pyproject.toml`, for every check
on an 8–16 MB layout. No CI workflow runs either: CI does not fetch the
corpora.

| Test | Layouts | Tier | Also needs |
| ---- | ------- | ---- | ---------- |
| `test_every_shipped_gds_path_is_the_inspected_file` (7 cases), `test_the_table_covers_every_gds_in_the_corpus` | all paths | default | — |
| `test_shipped_layout_is_a_non_trivial_sky130_layout` | `spm` | default | — |
| | the four large files | `slow` | — |
| `test_drc_curated_sky130_deck_is_clean` | `spm` | default | — |
| | `user_proj_example`, `user_proj_example2` ×2 | `slow` | — |
| `test_drc_curated_a_rail_bridge_adds_one_met5_width_finding` | `spm` | default | — |
| `test_drc_pdk_native_a_rail_bridge_adds_one_m5_finding` | `spm` | default | same as the native deck test below |
| `test_drc_pdk_native_deck_is_clean` | `spm` | default | `klayout` on `PATH`, a sky130A install whose `sky130A_mr.drc` has the pinned SHA-256, and a `klayout` binary reporting 0.30.12 (else skips, saying which) |
| | the four large files | `slow` | same |
| `test_extract_counts_the_library_devices` | `spm` | default | — |
| | `user_proj_example` | `slow` | — |
| `test_erc_verdict` | `spm` | default | — |
| | the four large files | `slow` | — |
| `test_erc_a_rail_bridge_is_a_supply_short` | `spm` | default | — |
| `test_spm_lvs_*` (3 tests) | `spm` | default | a sky130A install (else skips) |

`pytest tests/test_librelane_ci_design_layouts.py -m "not slow"` runs 17
tests in about 40 s on this worker; `-m slow` runs 16 in about 25 min.

### Not run, and why

- **`aes_example` through the curated deck.** With 1.1 million top-level
  shapes the curated engine had not finished after 51 minutes on one core
  (about 700 MiB) and was stopped; the PDK-native deck, which is hierarchical,
  takes about five. Its DRC verdict is therefore the native deck's.
- **`aes_example` extraction and LVS.** `user_proj_example`, with a twentieth
  of the top-level shapes, took 280 s to extract; the maintainer's full LVS
  attempt on `aes_example` timed out at 300 s inside device extraction (1.21
  GiB). A gate-level Verilog ships beside it (`gl/aes_example.v`), so a
  matching netlist exists -- the compare is just out of reach for a test today.
- **`klt extract` on the two `user_proj_example2` files** (same cells,
  placements and masters as `user_proj_example`; one file of the three was
  extracted) and **`klt diff`** (no pair to compare).
- **The enclosing designs' final layouts** (`spm`, `gcd`, `inverter` from
  LibreLane's archived run) are not shipped files; the maintainer's
  comparison of them is recorded in the issue, and joining them needs the
  "Joining the corpora" check.

### Designs that need a LibreLane run

The 37 designs with neither a GDS nor a LEF. **The PDK is not fixed by these
configs** (LibreLane's CI matrix picks it): the `pdk::*` column is the
config's per-PDK override groups, `scl::*` the standard-cell libraries it
names inside them, and the last column the PDK/library combinations the
`metrics` corpus records for the design at its pin. "gf180mcuD" there means
all three SCLs (`gf180mcu_fd_sc_mcu7t5v0`, `gf180mcu_fd_sc_mcu9t5v0`,
`gf180mcu_as_sc_mcu7t3v3`), "sky130A" `sky130_fd_sc_hd`, "ihp"
`ihp-sg13g2/sg13g2_stdcell`. Whether to run LibreLane to produce these
layouts is not decided here.

| Design | Config | `pdk::*` groups | `scl::*` libraries | In the metrics corpus |
| ------ | ------ | --------------- | ------------------ | --------------------- |
| `APU` | `config.json` | gf180mcu*, sky130* | — | gf180mcuD, ihp, sky130A |
| `BM64` | `config.json` | sky130* | — | — |
| `EF_GPIO` | `config.json` | — | — | ihp, sky130A |
| `EF_PSRAM_CTRL_V2` | `config.json` | — | — | ihp, sky130A |
| `EF_TCC32` | `config.json` | — | — | sky130A |
| `EF_UART` | `config.json` | — | — | sky130A |
| `MS_CLK_RST` | `config.json` | — | — | sky130A |
| `MS_DMAC_AHBL` | `config.json` | — | — | sky130A |
| `MS_SPI_XIP_CACHE` | `config.json` | — | — | sky130A |
| `PPU` | `config.json` | gf180mcu*, sky130* | — | — |
| `aes` | `config.json` | sky130* | hd, hdll, hs, ls, ms | — |
| `aes_core` | `config.json` | sky130* | hd | — |
| `barrel_sft` | `config.json` | — | — | — |
| `blabla` | `config.json` | sky130* | hd | — |
| `blink` | `config.json` | — | — | gf180mcuD, ihp, sky130A |
| `caravel_user_project_example_full` | none in the cache (`harden.py`; the config is in the unfetched `src` submodule) | — | — | — |
| `cell_inverter` | `config.json` | — | — | gf180mcuD (mcu7t5v0), ihp, sky130A |
| `dual_spm` | none (`integrate.py`) | — | — | sky130A |
| `fsm` | `config.json` | — | — | — |
| `gcd` | `config.json` | asap7, sky130* | asap7sc7p5t, hd, hs | sky130A |
| `inverter` | `config.json` | — | — | gf180mcuD (mcu7t5v0), ihp, sky130A |
| `latch` | none (`config_good.json`, `config_bad.json`) | — | — | — |
| `mem_1r1w` | `config.json` | — | — | — |
| `non_const_async_reset` | `config.yaml` | — | — | ihp, sky130A |
| `picorv32a` | `config.json` | sky130* | ms | — |
| `regfile_2r1w` | none (`bb/`, `src/`) | — | — | — |
| `s44` | `config.json` | — | — | ihp, sky130A |
| `salsa20` | `config.json` | sky130* | hd | — |
| `spm` | `config.json` | gf180mcu*, sky130* | hd, hdll, hs, ls, ms | gf180mcuD, ihp, sky130A |
| `test_sram_macro` | `config.json` | — | — | sky130A |
| `usb` | `config.json` | gf180mcu*, sky130* | hd | gf180mcuD, ihp, sky130A |
| `usb_cdc_core` | `config.json` | gf180mcu*, sky130* | hd | gf180mcuD, ihp, sky130A |
| `user_proj_timer` | `config.json` | gf180mcuC, sky130* | hd, hdll, hs, ls, ms | sky130A |
| `wbqspiflash` | `config.json` | sky130* | hd | gf180mcuD, ihp, sky130A |
| `xtea` | `config.tcl` + per-PDK `<PDK>_<SCL>_config.tcl` (gf180mcuC, sky130A hd/hdll/hs/ls/ms) | — | — | ihp, sky130A (hd, hdll, ls, ms) |
| `y_huff` | `config.json` | gf180mcu*, sky130* | — | — |
| `zipdiv` | `config.json` | gf180mcu*, sky130* | hd, hs, ms | gf180mcuD, ihp, sky130A |

23 of the 37 have a stored metrics file; the other 14 (`BM64`, `PPU`, `aes`,
`aes_core`, `barrel_sft`, `blabla`, `caravel_user_project_example_full`,
`fsm`, `latch`, `mem_1r1w`, `picorv32a`, `regfile_2r1w`, `salsa20`, `y_huff`)
were not in LibreLane's measured run, so their PDK is whatever a local run
selects.

## Which `klt` checks apply

"Applies" means the corpus ships the input the check needs. The `ci-designs`
column is now measured: its shipped layouts were run through `klt drc`,
`klt extract`, `klt erc` and (for `spm`) `klt lvs` by #8210 (section "The
shipped `ci-designs` layouts through `klt`"); nothing has been run from the
other two corpora yet (#8208 for the step unit tests, #8209 for the metrics,
#8211 for the wrapper contract tests). A check that compares one corpus's
stored results with another corpus's inputs is subject to "Joining the
corpora" below.

| `klt` check | `ci-designs` | `step-unit-tests` | `metrics` |
| ----------- | ------------ | ----------------- | --------- |
| `klt drc` | Applies to the 6 GDS + 1 GDS.gz macros; no upstream verdict beside them. Measured clean (curated deck on the four non-AES layouts, PDK-native deck on all five layouts; curated on `aes_example` not run) | Applies: `klayout.drc` (3 cases: clean, violations, bad GDS) and `magic.drc` (7 cases) with expectations | Expected values: `klayout__drc_error__count`, `magic__drc_error__count`, `magic__illegal_overlap__count` |
| `klt diff` (XOR) | No pair to compare | Applies: `klayout.xor` (6 cases, KLayout vs magic GDS of the same design) | `design__xor_difference__count` |
| `klt lvs` | Applies to `spm` only (GDS + LEF + gate-level Verilog): measured `match` on signal and power. `aes_example` ships a netlist too but the compare exceeds 300 s; the other macros ship no gate-level netlist | Applies: `netgen.lvs` (3 cases with pass/fail expectations, 8 `.spice` files) | `design__lvs_*__count` (8 metrics) |
| `klt erc` | Measured: `clean_partial` on `spm` and the 4 `user_proj_example` paths, `violations` (4 antenna ratios over the li1 limit) on `aes_example`; no upstream expectation | Input only; no upstream expectation | None |
| `klt extract` / `klt pex` | Measured on `spm` (4,512 devices) and `user_proj_example` (82,854); not run on `aes_example` | Applies: `magic.spiceextraction` (3 cases, GDS to SPICE) | None |
| `klt sta` | Input: 9 `.sdc`, 3 `.spef` | Applies: `openroad.staprepnr` (2), `openroad.stapostpnr` (5), the `checker.*violations` cases (12), 16 `.sdc`, 23 `.spef` | `timing__*` per corner, `clock__skew__*` |
| `klt synthesize` | Applies to the 37 RTL + config designs (needs a PDK install) | Applies: `yosys.synthesis` (6), `verilator.lint` (2) | `design__instance__count`, `design__lint_*`, `synthesis__check_error__count` |
| `klt place-and-route` | Applies to the configured designs (needs a PDK install) | Applies: `openroad.*` placement/routing/PDN cases and the `odb.*` cases as contract tests | `route__*`, `global_route__*`, `design__instance__displacement__*`, `antenna__*` |
| Metrics mapping ([`metric-namespace.md`](metric-namespace.md)) | Design names match the metrics files | Not applicable | Applies: this is the corpus (#8209) |

## Joining the corpora: the three pins are independent snapshots

Each pin is a valid snapshot of its own repository, but together they are
**not** the joint set LibreLane's CI used to produce the stored metrics. The
pinned `metrics` snapshot is the `commit-00eebe1f84ea88507acb9ff83c8431fb5e89689c`
branch, i.e. results measured from LibreLane commit `00eebe1f84ea`. That
commit records its own test inputs as submodules of LibreLane
(`git ls-tree -r 00eebe1f84ea… | grep ^160000`, read 2026-11-30):

| Corpus | Inputs the measured flow used (submodule at LibreLane `00eebe1f84ea`) | Pinned here |
| ------ | ---------------------------------------------------------------------- | ----------- |
| `librelane-ci-designs` | `9d54df64bfd55d052ffb3c8bb3e482155cece3f0` (`test/designs`) | `eef8e18b03c4d5fadbaa48a6a72c2b9aee7e5372` |
| `librelane-step-unit-tests` | `c847d6bc399983e6934f4d15bd054cf458d5992a` (`test/steps/all`) | `b221000b404735ce46c2ad7665c5561e832f4a1e` |

**A flow-to-input comparison across these caches is not valid by default.**
Comparing a stored metric (for example `design__instance__count` from the
`metrics` cache) with what `klt` computes from the design in the `ci-designs`
cache assumes the metric was produced from that very tree, and it was
produced from the other commit in the table. Before such a comparison, either
verify that the specific input blob is identical at both commits
(`git rev-parse <commit>:<path>` for the measured and the pinned commit; fetch
the measured one with `git fetch --depth 1 <url> <full sha>`), or use the
measured flow's own submodule commits for that comparison. No re-pin is
implied: every pin stays a valid independent snapshot, and comparisons that
need only one corpus (a `klt` check on a step case against that case's own
expectation, a `klt` check on a layout) are unaffected. The slices that join
corpora (#8209, #8210) should state which of the two they did.

## Size

Measured with `du -sh` on the fetched cache, 2026-11-30:

| Corpus | Files | Shallow `.git` | Total |
| ------ | ----- | -------------- | ----- |
| `ci-designs` | 97 MB | 48 MB | 144 MB |
| `step-unit-tests` | 212 MB | 43 MB | 255 MB |
| `metrics` | 1.3 MB | 0.8 MB | 2.1 MB |
| **Total** | | | **401 MB** |

The `.git` directory is kept because both readers read the checkout's real
`HEAD` from it (see "Pins, fetch, cache and the test helper") and compare it
with the marker and the pin; `git ls-files` also lists the pinned tree.
Dropping it would save 91 MB but leave no way to verify a cache, so every
cache would read as `stale`; it is not a free cleanup.

## Corrections to the original findings (2026-11-30)

The issue's "verified findings" were re-derived from the pinned trees; these
changed:

- **Licences:** `librelane-ci-designs` and `librelane-metrics` carry no
  licence file (the issue left them unchecked); `librelane-step-unit-tests`
  is Apache-2.0 as reported.
- **Size:** the cache is 401 MB on disk, not ~90 MB. The 90 MB figure is
  GitHub's packed size of the two large repositories; the checked-out files
  are 2–5× that.
- `librelane-metrics` covers **three** PDKs (gf180mcuD, ihp sg13g2,
  sky130A) in 88 files, not gf180mcuD alone.
- `librelane-step-unit-tests`: **every** case is sky130A, not only the
  `netgen.lvs` and `magic.drc` cases. 178 cases under 41 step ids.
- `librelane-ci-designs`: 42 designs (the issue said ~40); one gitlink
  submodule is not fetched (see above).

Unchanged: both commit pins; the ~6-GDS-file count (6 `.gds` plus 1
`.gds.gz`); `inverter.gds` at 43,772 bytes; `librelane-signoff-regression`
has no commits.

For #8210 (read at the pin, 2026-11-30):

- The seven GDS paths are **five** distinct files (`io_placer/macros/
  user_proj_example.gds` is `caravel_upw`'s blob; the two `spm.magic.gds`
  paths are one blob).
- The `caravel_upw` / `io_placer` macros do **not** "look like placeholder
  user-project blocks": each is a 53,229-placement layout of 57 sky130
  standard cells. Nothing shipped is empty or a placeholder.
- Only three of the five layout-bearing designs fix `PDK` in their config;
  `aes_user_project_wrapper` does not, and its macro is sky130A all the same.

## Re-deriving these facts

After `scripts/fetch-librelane-corpora.sh`, with the cache root at
`.cache/librelane-corpora`:

```bash
for c in ci-designs step-unit-tests metrics; do
  git -C ".cache/librelane-corpora/$c" rev-parse HEAD      # must equal the pin (the readers check this)
  git -C ".cache/librelane-corpora/$c" ls-files | wc -l
done
git -C .cache/librelane-corpora/ci-designs ls-files | grep -E '\.(gds|def|lef|mag)(\.gz)?$'
ls .cache/librelane-corpora/step-unit-tests/by_id | wc -l
ls .cache/librelane-corpora/metrics/*.metrics.json | wc -l
```

The shipped-layout facts and verdicts (section "The shipped `ci-designs`
layouts through `klt`") are the test's own assertions:

```bash
uv run --extra dev pytest tests/test_librelane_ci_design_layouts.py -m "not slow" -v
uv run --extra dev pytest tests/test_librelane_ci_design_layouts.py -m slow --durations=0
git -C .cache/librelane-corpora/ci-designs ls-tree -r HEAD | grep -E '\.gds(\.gz)?$'   # blob ids: five distinct
```

Licence and size come from upstream, not the cache: the GitHub repository API
(`license`, `size`) and the tree at the pin.
