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

#### Mapping to the `klt` metric namespace (#8209)

[`metric-namespace.md`](metric-namespace.md)'s claim to follow LibreLane's
METRICS2.1 naming is checked against these reports by
`tests/test_librelane_metrics_crosscheck.py` (skip-gated on this cache,
provenance recorded per test): the registry's names are partitioned into the
one that is a real upstream key, the ones upstream never emits (each with its
reason) and everything upstream emits that `klt` has no name for. The block
below is rendered from the pinned cache by that module and asserted to equal
its render, so it cannot drift from the data; after a pin bump, run
`python tests/test_librelane_metrics_crosscheck.py` and paste its output over
the block. Only names, units and value types are compared: these reports are
run output, not layouts ("Joining the corpora" below), so no number here is
compared with `klt` output.

<!-- librelane-metrics-mapping:begin -->
Generated from the pinned `metrics` cache (`008fcd759bfc`; 88 reports, 882 distinct keys) by `python tests/test_librelane_metrics_crosscheck.py`, whose test module asserts this block equals that render. Regenerate it after a pin bump; do not edit it.

**Mapped: a `klt` registry name that is also a real LibreLane key**

| `klt` registry name | Reports with the key | Value type |
| --- | --- | --- |
| `design__instance__count` | 88 / 88 | non-negative `int` |

Adopted by name, unit and `sum` aggregator; the scope differs. LibreLane counts the design's top-level placed instances, `klt` sums the placement records of every cell definition in the layout stream (see `metric-namespace.md`, "Cross-checked against real LibreLane output").

**Mapped, but absent from the real reports by design**

| `klt` registry name | Reason |
| --- | --- |
| `design__cell__count` | `klt`'s own name: no key in the pinned reports counts cell definitions. |
| `design__layer__count` | `klt`'s own name: no key in the pinned reports counts layers. |
| `drc__error__count` | Follows the `magic__drc_error__count` / `klayout__drc_error__count` family shape rather than being adopted: upstream reports DRC per engine and routing violations as `route__drc_errors`, never as one total. |
| `extract__capacitance__ff` | `klt extract`'s own name: no key in the pinned reports starts with `extract__`. |
| `extract__capacitor__count` | `klt extract`'s own name: no key in the pinned reports starts with `extract__`. |
| `extract__coupling__capacitance__ff` | `klt extract`'s own name: no key in the pinned reports starts with `extract__`. |
| `extract__coupling__capacitor__count` | `klt extract`'s own name: no key in the pinned reports starts with `extract__`. |
| `extract__device__count` | `klt extract`'s own name: no key in the pinned reports starts with `extract__`. |
| `extract__inductance__nh` | `klt extract`'s own name: no key in the pinned reports starts with `extract__`. |
| `extract__inductor__count` | `klt extract`'s own name: no key in the pinned reports starts with `extract__`. |
| `extract__net__count` | `klt extract`'s own name: no key in the pinned reports starts with `extract__`. |
| `extract__pin__count` | `klt extract`'s own name: no key in the pinned reports starts with `extract__`. |
| `extract__resistance__ohm` | `klt extract`'s own name: no key in the pinned reports starts with `extract__`. |
| `extract__resistor__count` | `klt extract`'s own name: no key in the pinned reports starts with `extract__`. |
| `sim__corner__count` | `klt sim`'s own name: no key in the pinned reports starts with `sim__`. |
| `sim__corner__errored_count` | `klt sim`'s own name: no key in the pinned reports starts with `sim__`. |
| `sim__corner__failed_count` | `klt sim`'s own name: no key in the pinned reports starts with `sim__`. |
| `sim__corner__inconclusive_count` | `klt sim`'s own name: no key in the pinned reports starts with `sim__`. |
| `sim__corner__passed_count` | `klt sim`'s own name: no key in the pinned reports starts with `sim__`. |

**Unmapped: the 881 LibreLane keys with no `klt` registry name, by prefix**

| Prefix | Keys |
| --- | --- |
| `timing` | 436 |
| `design` | 202 |
| `design_powergrid` | 106 |
| `clock` | 62 |
| `flow` | 30 |
| `route` | 26 |
| `power` | 4 |
| `ir` | 3 |
| `klayout` | 3 |
| `antenna` | 2 |
| `global_route` | 2 |
| `magic` | 2 |
| `antenna_diodes_count` | 1 |
| `floorplan` | 1 |
| `synthesis` | 1 |

**Checked upstream keys: presence out of 88 reports, and the value type asserted wherever present**

| LibreLane key | Reports with the key | Value type |
| --- | --- | --- |
| `design__core__area` | 77 / 88 | number |
| `design__core__bbox` | 77 / 88 | `str` |
| `design__die__area` | 77 / 88 | number |
| `design__die__bbox` | 77 / 88 | `str` |
| `design__lint_error__count` | 72 / 88 | non-negative `int` |
| `design__lvs_error__count` | 77 / 88 | non-negative `int` |
| `klayout__antenna_error__count` | 1 / 88 | non-negative `int` |
| `klayout__density_error__count` | 1 / 88 | non-negative `int` |
| `klayout__drc_error__count` | 71 / 88 | non-negative `int` |
| `magic__drc_error__count` | 75 / 88 | non-negative `int` |
| `route__drc_errors` | 77 / 88 | non-negative `int` |
| `synthesis__check_error__count` | 88 / 88 | non-negative `int` |
| `timing__setup__ws` | 74 / 88 | number |
<!-- librelane-metrics-mapping:end -->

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
| `test_the_table_covers_every_gds_in_the_corpus` | directory listing for all seven paths | default | — |
| `test_every_shipped_gds_path_is_the_inspected_file` | both `spm` paths (761 KB each) | default | — |
| | four `user_proj_example*` paths and one `aes_example` path (8–16 MB each) | `slow` | — |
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

`pytest tests/test_librelane_ci_design_layouts.py -m "not slow"` selects
14 tests. The other 21 are selected by `-m slow`. With an empty corpus cache,
all 14 default tests skip.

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

"Applies" means the corpus ships the input the check needs. The
[shipped-layout verdicts](#the-shipped-ci-designs-layouts-through-klt) (#8210)
cover five `ci-designs` files. The step corpus supplies inputs for the
[step-layout verdicts](librelane-step-layouts.md)
(#8208) and the [wrapper contract tests](#step-unit-tests-as-wrapper-contract-tests)
(#8211). The [metrics mapping](#mapping-to-the-klt-metric-namespace-8209)
(#8209) checks the names and units against stored reports. To compare a stored
result with another corpus's input, see "Joining the corpora" below.

| `klt` check | `ci-designs` | `step-unit-tests` | `metrics` |
| ----------- | ------------ | ----------------- | --------- |
| `klt drc` | Curated deck clean on four files (two layouts). PDK-native deck clean on all five files (three layouts). Only the native run completed on `aes_example`. No upstream DRC verdict ships with these files. | Run: `klayout.drc` (3 cases, `001-drc_clean` expects violations and `002-drc_vios` clean) and `magic.drc` (7 cases, including the #8296 fix for `005-bad-def`). The two native clean-GDS assertions require standalone KLayout ≥ 0.30.12 due to the `m3.4` difference on 0.30.10. See [layout verdicts](librelane-step-layouts.md). | Expected values: `klayout__drc_error__count`, `magic__drc_error__count`, `magic__illegal_overlap__count` |
| `klt diff` (XOR) | No pair to compare | Run: `klayout.xor` (6 cases, KLayout vs magic GDS of the same design) -- the polygon count outside each case's ignore list matches the handler; labels are compared as a separate fact, see [`librelane-step-layouts.md`](librelane-step-layouts.md) | `design__xor_difference__count` |
| `klt lvs` | `spm` is the only completed LVS comparison. Signal and power both match its gate-level Verilog. The `aes_example` comparison against its shipped `gl/aes_example.v` timed out during extraction at 300 s. The other macros ship no gate-level netlist. | Attempted: `netgen.lvs` (3 cases with pass/fail expectations, 8 `.spice` files) -- klt refuses the AES input before any compare (#8306); the two SPM inputs reach the comparison on both engines since #8298 and report a mismatch, see [`librelane-step-layouts.md`](librelane-step-layouts.md) | `design__lvs_*__count` (8 metrics) |
| `klt erc` | Measured: `clean_partial` on `spm` and the 4 `user_proj_example` paths, `violations` (4 antenna ratios over the li1 limit) on `aes_example`; no upstream expectation | Input only; no upstream expectation | None |
| `klt extract` / `klt pex` | Measured on `spm` (4,512 devices) and `user_proj_example` (82,854); not run on `aes_example` | Applies: `magic.spiceextraction` (3 cases, GDS to SPICE) | None |
| `klt sta` | Input: 9 `.sdc`, 3 `.spef` | Applies: `openroad.staprepnr` (2), `openroad.stapostpnr` (5), the `checker.*violations` cases (12), 16 `.sdc`, 23 `.spef` | `timing__*` per corner, `clock__skew__*` |
| `klt synthesize` | Applies to the 37 RTL + config designs (needs a PDK install) | Applies: `yosys.synthesis` (6), `verilator.lint` (2) | `design__instance__count`, `design__lint_*`, `synthesis__check_error__count` |
| `klt place-and-route` | Applies to the configured designs (needs a PDK install) | Applies: `openroad.*` placement/routing/PDN cases and the `odb.*` cases as contract tests | `route__*`, `global_route__*`, `design__instance__displacement__*`, `antenna__*` |
| Metrics mapping ([`metric-namespace.md`](metric-namespace.md)) | Design names match the metrics files | Not applicable | Applies: this is the corpus (#8209) |

## Step unit tests as wrapper contract tests

Implemented by #8211 (slice 5 of #8206):
`tests/test_librelane_step_wrappers.py` (the default lane) and
`tests/test_librelane_step_wrappers_live.py` (the real-tool tiers).

`klt synthesize` and `klt place-and-route` never call LibreLane: the first
runs `yosys -s <generated .ys>`, the second drives OpenROAD with its own
stage Tcl. So a case cannot be "run through LibreLane's step"; what the two
sides share is the **tool invocation**. Each case is therefore replayed at
the request-translation boundary: its `config.json` keys are mapped by hand
onto the `klt` request schema, the request runs with a stubbed engine, and
the generated Yosys/OpenROAD script is compared with the invocation
LibreLane's own step Tcl emits for the same keys. Where the real tool and a
sky130A install are present the case also runs for real and its outcome is
compared with what the case's `handler.py` asserts.

**Upstream side, read not guessed.** The "LibreLane Tcl" column below was
read from LibreLane's own step sources at the tags the cases' `meta`
cite, fetched 2026-11-30 from `https://github.com/librelane/librelane`
(`openlane/scripts/yosys/synthesize.tcl` and `openlane/scripts/openroad/*.tcl`
at tags `2.0.0b14`, `2.0.0b15` and `2.0.0`; the corpus ships inputs and
handlers only, no step scripts). The `klt` side was read from `src/` at
`c31c6d29722b` and measured live on Yosys `0.67+post` (`b8e7da6f40ae`),
OpenROAD `26Q3-1510-g6cb3f2b704` and sky130A. Re-check both against the pin
and the tree before relying on a row.

### Mapping table

One row per step id under `by_id/` that a `klt` verb wraps or drives the
same tool for. "Counterpart" lists the config keys a `klt` request can
express; "no equivalent" lists the keys it cannot (and whether that is a
finding). `odb.*` and `checker.*` are not wrapped and not traced (#8211's
out-of-scope list).

| Step id (cases) | `klt` verdict | LibreLane step Tcl | Counterpart in the `klt` request | No request-schema equivalent |
| --- | --- | --- | --- | --- |
| `yosys.synthesis` (5 source cases; `synlig/` is 5 symlinks back to them) | wrapped by `klt synthesize` (`yosys -s`, own pass sequence `read_verilog` -> `hierarchy` -> `synth` -> `dfflibmap` -> `abc -liberty`) | `read_verilog -sv`, `chparam -set`, `verilog_defines -D`, `tribuf`+`SYNTH_TRISTATE_MAP` when set, split `<synth>` with a `check` report, `abc -liberty <filtered lib> -D <ps> -constr <sdc>` (`synthesize.tcl`, b14 for 001/004, b15 for 002/003/005) | `VERILOG_FILES` -> `sources`; `DESIGN_NAME` -> `hdl_toplevel`; `SYNTH_PARAMETERS ["k=v"]` -> `parameters {"k": v}` (same `chparam -set k v <top>` line, same position); `VERILOG_DEFINES` (`SYNTH_DEFINES` before b15) -> `defines {"k": null}`; `EXTRA_EXCLUDED_CELLS` -> `constraints.dont_use` (see findings); `SYNTH_TIEHI_CELL`/`SYNTH_TIELO_CELL` -> `hilomap` from the built-in table (same `conb_1` cells); `CLOCK_PERIOD` -> `constraints.clock_period_ns` (`abc -D`, ps on both sides); `SYNTH_DRIVING_CELL`/`OUTPUT_CAP_LOAD` -> `abc -constr` via `constraints.abc_constr` (defaults differ, see findings) | `read_verilog -sv` for every file: `klt` picks the frontend by extension and offers `sv_frontend: "sv2v"` (finding); `SYNTH_STRATEGY` (10 named ABC scripts; `klt` has one default script, `synthesis.abc_script` takes a raw one); `MAX_FANOUT_CONSTRAINT`/`MAX_TRANSITION_CONSTRAINT` (upstream's `buffer,-N,<fanout>[,-S,<ps>]`); `SYNTH_ABC_BUFFERING`, `SYNTH_SIZING`, `SYNTH_SHARE_RESOURCES`, `SYNTH_SPLITNETS`, `SYNTH_DIRECT_WIRE_BUFFERING`, `SYNTH_AUTONAME`, `SYNTH_NO_FLAT`, `SYNTH_ELABORATE_*`, `SYNTH_READ_BLACKBOX_LIB`; `SYNTH_CHECKS_ALLOW_TRISTATE`, `TRISTATE_CELLS` (finding); `SYNTH_{MUX,MUX4,LATCH,TRISTATE,RCA,CSA,FA}_MAP` (`latch_map` covers latches, `arithmetic` covers adders with its own candidate set); `USE_SYNLIG`, `SYNLIG_DEFER`, `USE_LIGHTER`, `LIGHTER_DFF_MAP`, `VERILOG_POWER_DEFINE` |
| `openroad.floorplan` (9 cases + `double-height/` 4) | wrapped: `floorplan` stage | `initialize_floorplan -site PLACE_SITE -die_area DIE_AREA -core_area CORE_AREA` (absolute; `CORE_AREA` = die inset by `{LEFT,RIGHT}_MARGIN_MULT` x site width and `{TOP,BOTTOM}_MARGIN_MULT` x site height) or `-utilization FP_CORE_UTIL -aspect_ratio FP_ASPECT_RATIO -core_space {bottom top left right}` (relative); `insert_tiecells`; tracks from `FP_TRACKS_INFO` (`floorplan.tcl`, b14) | `FP_SIZING=absolute` -> `floorplan.method: "explicit"`; `DIE_AREA` -> `floorplan.die_area_um` (upstream an `"x0 y0 x1 y1"` string, `klt` four numbers; µm on both sides); `CORE_AREA` -> `floorplan.core_area_um`; `FP_SIZING=relative` -> `method: "utilization"`: `FP_CORE_UTIL` -> `utilization_pct`, `FP_ASPECT_RATIO` -> `aspect_ratio`; `PLACE_SITE` -> `site`; `FP_TRACKS_INFO` -> `floorplan.tracks` (else the bare `make_tracks`) | the four `*_MARGIN_MULT` keys (`klt` has the caller compute `core_area_um`); asymmetric core space under `utilization` (`klt` takes one `core_margin_um` for all four sides); `FP_OBSTRUCTIONS` (2.0.0), `FP_CONTEXT_DEF`/`FP_CONTEXT_LEF`; `insert_tiecells` (`klt` maps constants at synthesis with `hilomap`). `klt`'s `floorplan.method: "def"` (`read_def -floorplan_initialize`) has no step counterpart: LibreLane feeds a netlist here, never a DEF |
| `openroad.ioplacement` (3) | wrapped: `place` stage | `set_pin_length`/`set_pin_length_extension`/`set_pin_thick_multiplier`, `place_pins [-random] [-min_distance D] -random_seed 42 -hor_layers FP_IO_HLAYER -ver_layers FP_IO_VLAYER` (`ioplacer.tcl`, b15) | `FP_IO_HLAYER` -> `io.layer_h`, `FP_IO_VLAYER` -> `io.layer_v` (`place_pins -hor_layers ... -ver_layers ...`); `place_pins` is skipped when a `floorplan.method: "def"` DEF already places every top-level port (finding 1, #8293) | `FP_IO_MODE` (`-random`), `FP_IO_MIN_DISTANCE`, `FP_IO_{H,V}LENGTH`, `FP_IO_{H,V}EXTEND`, `FP_IO_{H,V}THICKNESS_MULT`; `klt` passes no `-random_seed` |
| `openroad.globalplacement` (8) | wrapped: `place` stage | `global_placement -density PL_TARGET_DENSITY_PCT/100 [-timing_driven] [-routability_driven] [-skip_initial_place] -pad_right GPL_CELL_PADDING/2 -pad_left GPL_CELL_PADDING/2` (`gpl.tcl`, b15) | `PL_TARGET_DENSITY_PCT` -> `placement_density` (**unit**: percent upstream, fraction in `klt`; see findings); `PL_TIME_DRIVEN` -> `-timing_driven` when `constraints.clock_port`/`clock_period_ns` declare a clock; `PL_ROUTABILITY_DRIVEN` -> `-routability_driven`, always on | `GPL_CELL_PADDING` (`-pad_left`/`-pad_right`), `PL_SKIP_INITIAL_PLACEMENT`, `PL_MAX_DISPLACEMENT_{X,Y}`, `PL_OPTIMIZE_MIRRORING`, `CELL_PAD_EXCLUDE`; `klt`-only `-random_seed` (`seed`) |
| `openroad.detailedplacement` (3) | wrapped: `place` and `cts` stages | `set_placement_padding -global`, `remove_fillers`, `detailed_placement -max_displacement {X Y}`, `check_placement -verbose` (`dpl.tcl`, `common/dpl.tcl`, b15) | bare `detailed_placement` | `DPL_CELL_PADDING`, `CELL_PAD_EXCLUDE`, `PL_MAX_DISPLACEMENT_{X,Y}`, `PL_OPTIMIZE_MIRRORING`; `klt` emits no `check_placement` |
| `openroad.globalrouting` (1) | wrapped: `route` stage | `set_routing_layers -signal RT_MIN_LAYER-RT_MAX_LAYER -clock ...`, `set_global_routing_layer_adjustment ...`, `global_route -congestion_iterations GRT_OVERFLOW_ITERS -verbose [-allow_congestion]`, `write_guide` (`grt.tcl`, `common/grt.tcl`, 2.0.0) | `RT_MIN_LAYER`/`RT_MAX_LAYER` -> `library.route_layers {"low","high"}` (`set_routing_layers -signal low-high`; OpenROAD defaults the clock range to the signal range `klt` omits `-clock`); `GRT_OVERFLOW_ITERS` -> `route_congestion_iterations` (upstream always passes it, default 64; `klt` omits it unless requested, i.e. the engine's 64); `GRT_ALLOW_CONGESTION` -> `route_allow_congestion` | `GRT_LAYER_ADJUSTMENTS`, `GRT_ADJUSTMENT`, `GRT_MACRO_EXTENSION`, `GRT_OBS`, `RT_CLOCK_{MIN,MAX}_LAYER`, `GRT_REPAIR_ANTENNAS` (b15 repairs antennae here; `klt` repairs after the detailed route); the case's own input is DEF/ODB with no netlist, which `klt` cannot take (it links a netlist before `read_def`) |
| `openroad.detailedrouting` (7) | wrapped: `route` stage | `set_thread_count DRT_THREADS`; `detailed_route -bottom_routing_layer RT_MIN_LAYER -top_routing_layer RT_MAX_LAYER -output_drc ... -droute_end_iter DRT_OPT_ITERS -or_seed 42 -verbose 1` (`drt.tcl`, b15) | `RT_MIN_LAYER`/`RT_MAX_LAYER` -> `library.route_layers` (`klt` relies on `set_routing_layers -signal`, passing no `-bottom/-top_routing_layer`); `DRT_THREADS` -> `threads`; `-or_seed` -> `seed`; `-droute_end_iter` -> `route_detailed_iterations` (#11677; omitted is the engine default) | `DRT_{MIN,MAX}_LAYER` |
| `openroad.generatepdn` (7) | wrapped: `floorplan` stage, `request.power` | `define_pdn_grid`/`add_pdn_stripe`/`add_pdn_connect` from `FP_PDN_CFG` or the default `pdn_cfg.tcl` (built from `FP_PDN_{VERTICAL,HORIZONTAL}_LAYER`, `*_WIDTH`, `*_PITCH`, `*_OFFSET`, `*_SPACING`), `pdngen [-skip_trim]`, `check_power_grid -net ...` (`pdn.tcl`, `common/pdn_cfg.tcl`, b15) | `power.straps[]` (layer, width, pitch, offset, spacing, followpins) and `power.connects[]` express the same `add_pdn_stripe`/`add_pdn_connect` calls; `power.preset: "sky130hd"` is ORFS's `pdn.tcl`, not LibreLane's defaults; `VDD_PIN`/`GND_PIN` -> `power.power_net`/`power.ground_net` | `FP_PDN_CFG` (raw pdngen Tcl), `FP_PDN_SKIPTRIM`, `FP_PDN_CHECK_NODES` (`check_power_grid`), `FP_PDN_CORE_RING`, `FP_PDN_ENABLE_RAIL`; `klt`'s own `-pins` is the topmost strap's layer where upstream names both strap layers |
| `openroad.tapendcapinsertion` (3) | wrapped: `floorplan` stage, `request.power` | `tapcell -distance FP_TAPCELL_DIST -tapcell_master FP_WELLTAP_CELL -endcap_master FP_ENDCAP_CELL -halo_width_x ... -halo_width_y ...` (`tapcell.tcl`, b15) | `FP_TAPCELL_DIST` -> `power.tapcell_distance_um` (table default 14 µm vs upstream 13); `FP_WELLTAP_CELL`/`FP_ENDCAP_CELL` -> `library.tapcell [tap, endcap, distance]` (table: `sky130_fd_sc_hd__tapvpwrvgnd_1`, no endcap) | `FP_TAP_{HORIZONTAL,VERTICAL}_HALO`; `klt` emits `tapcell` only together with `request.power` |
| `openroad.fillinsertion` (3) | wrapped: `route` stage | `filler_placement {DECAP_CELL... FILL_CELL...}` (`fill.tcl`, b15) | `FILL_CELL` -> `library.filler` (table default `sky130_fd_sc_hd__fill_{1,2,4,8}`) | `DECAP_CELL` as fill (`klt` inserts no decap fillers); upstream runs this as its own step after routing, `klt` inside `route` after antenna repair, and only with `request.power` or the row-rail fallback |
| `openroad.checkantennas` (3) | wrapped: `route` stage | `check_antennas -verbose` (`check_antennas.tcl`, b15) | `check_antennas` -> `antenna_violation_count`; `DIODE_CELL` -> `library.antenna_diode` (table `sky130_fd_sc_hd__diode_2/DIODE`, the upstream cell) | upstream runs it as its own step on a DEF/ODB; `klt` only inside `route`, after `repair_antennas` |
| `openroad.repairdesignpostgpl` (1) | wrapped: `place` stage | `buffer_ports -inputs/-outputs`, `repair_design -max_wire_length ... -slew_margin ... -cap_margin ...`, `repair_tie_fanout`, then `detailed_placement` (`repair_design.tcl`, b15) | bare `repair_design` | `DESIGN_REPAIR_BUFFER_{INPUT,OUTPUT}_PORTS`, `DESIGN_REPAIR_MAX_WIRE_LENGTH`, `DESIGN_REPAIR_MAX_{SLEW,CAP}_PCT`, `DESIGN_REPAIR_TIE_FANOUT`/`_SEPARATION`, `RSZ_DONT_USE_CELLS` |
| `openroad.staprepnr` (2) | wrapped by `klt sta`, not by `place-and-route` | `read_liberty -corner`, `read_verilog` + `link_design`, `read_sdc`, `report_checks` family (`sta/corner.tcl`, `sta` binary) | `klt sta`'s own contract (`docs/cli/sta.md`) | not traced here: the cases assert OpenSTA report text, not a `place-and-route` key |
| `openroad.stapostpnr` (5) | wrapped: `route`-stage corner sweep, `klt sta` with SPEF | `read_spef`, `report_checks` family, `write_sdf` (`sta/corner.tcl`, `common/io.tcl` `read_spefs`) | `pdk.sweep_corners` (multi-corner STA), `post_route_spef` (`read_spef`), `post_route_sdf` (`write_sdf`) | `STA_MAX_VIOLATOR_COUNT`, `STA_THREADS`, `SIGNAL_WIRE_RC_LAYERS`; not traced further |
| `openroad.rcx` (4) | wrapped: `klt extract` with a request document's `engine: "openrcx"` (issue #12076) | `read_def`, `define_process_corner -ext_model_index`, `extract_parasitics -ext_model_file RCX_RULESET -lef_res [-no_merge_via_res]` (`rcx.tcl`, b15) | `corners.<min\|nom\|max>.rules`, `merge_via_res` (`post_route_spef: true` still produces its SPEF with `klt extract --deck <family>`) | `RCX_RULESET`, `RCX_MERGE_VIA_WIRE_RES`, `PDN_MACRO_CONNECTIONS` |

### What was replayed, and what it showed

Every measurement below was made on the pin (`b221000b4047`) against
`c31c6d29722b`, 2026-11-30; the tests re-make the request-translation ones on
every run and the live ones wherever the tools are installed.

| Case | Upstream expectation (`handler.py`) | `klt` result | Agreement |
| --- | --- | --- | --- |
| `yosys.synthesis/001-success` | step succeeds | default reader: `nr_ff.v:6: ERROR: syntax error` (SystemVerilog `always_ff` under a `.v` name); `sv_frontend: "sv2v"`: success, one `sky130_fd_sc_hd__dfxtp_1` | outcome matches only with the SV frontend (finding 2) |
| `yosys.synthesis/002-chparam` | port `A` is 16 bits after `chparam` | `chparam -set width 16 parameterized_mux` emitted; netlist `input [15:0] A`, 18 instances (control without the parameter: `[31:0]`, 35) | agrees |
| `yosys.synthesis/003-defines` | the step raises (the define removes the only module) | `read_verilog -D REMOVER`, klt exits 1 (``Module `parameterized_mux' not found``); control without the define maps (35 instances) | agrees |
| `yosys.synthesis/004-tristate` | step completes with `synthesis__check_error__count == 1` | klt exits 1: ``Cell $ternary$…mux.v:32$2 … already driven by $ternary$…mux.v:33$4`` (inside `synth`) | disagrees (finding 5) |
| `yosys.synthesis/005-extra_excluded_cells` | no `sky130_fd_sc_hd__mux2_*` cell in the netlist | `abc … -dont_use sky130_fd_sc_hd__mux2_*`; 103 instances, none mux2 (control: 35 instances, 32 mux2) | agrees |
| `openroad.floorplan/001-success` | `design__die__bbox == DIE_AREA` | `initialize_floorplan -die_area {0 0 34.5 57.12} -core_area {5.52 10.88 28.98 46.24} -site unithd`; die 1970.64 µm², core 829.546 µm², 13 rows, 663 `unithd` sites — the same rows the placement case's published `inverter.def` carries | agrees |
| `openroad.globalplacement/001-success` | step succeeds (no handler) | `global_placement -density 0.75 -routability_driven -random_seed 1` is emitted, but the stage stopped first at `place_pins`: `PPL-0106`/`PPL-0107`; the same Tcl without that one line places at `Placement target density: 0.7500` | disagreed (finding 1, since fixed) |
| `openroad.globalrouting/001-success` | step succeeds (no handler) | `set_routing_layers -signal met1-met4`, `global_route … -congestion_iterations 50 -allow_congestion`; on the inverter the `route` stage is reached with 0 detailed-route violations (the case's TinyQV DEF has no netlist to feed `klt`) | agrees |

The margin arithmetic in the floorplan row is this test's transcription of
LibreLane's `floorplan.tcl` (site size read from the tech LEF), not a `klt`
feature: `klt` takes the core from the caller.

### Findings

| # | Finding | Whose | Disposition |
| --- | --- | --- | --- |
| 1 | `place_pins` was unconditional in the `place` stage, so a floorplan DEF whose signal pins are already placed (any DEF from after IO placement, e.g. LibreLane's `openroad.globalplacement/001-success/inverter.def`) failed with `PPL-0106`/`PPL-0107` before global placement | ours | filed as #8293, fixed by #8309: the `place` stage omits `place_pins` when the DEF already places every top-level port, and the live replay is a plain passing test (no longer `xfail(strict=True)`) |
| 2 | Reader default: LibreLane reads every source with `read_verilog -sv`; `klt` chooses the frontend by extension (`.sv`/`.svh` -> `-sv`, everything else Verilog-2005) and offers `sv_frontend: "sv2v"`. `001-success` is SystemVerilog under a `.v` name | ours, by design | recorded, not filed (curation of #8211: the existing request key expresses it; the test passes `sv_frontend: "sv2v"`) |
| 3 | `PL_TARGET_DENSITY_PCT` is a percentage that `gpl.tcl` divides by 100; `placement_density` is the fraction and rejects `75`. Defaults: upstream `min(FP_CORE_UTIL + 5·GPL_CELL_PADDING + 10, 100)` %, `klt` a constant `0.6` (equal for this case only) | unit and default difference | recorded, not a defect |
| 4 | ABC constraints: upstream's sky130A platform sets `SYNTH_DRIVING_CELL = sky130_fd_sc_hd__inv_2/Y`, `OUTPUT_CAP_LOAD = 33.442`; `klt`'s built-in `_ABC_CONSTR_INPUTS` (from ORFS) is `sky130_fd_sc_hd__buf_1`, 5 fF. Upstream's `buffer` also takes the fanout/transition constraints (`MAX_FANOUT_CONSTRAINT`, `MAX_TRANSITION_CONSTRAINT`); `klt`'s does not | default difference | recorded; `constraints.abc_constr` overrides the pair |
| 5 | `004-tristate`: LibreLane reports its pre-synthesis `check` warnings as a metric (`synthesis__check_error__count`, tristate ones filtered by `SYNTH_CHECKS_ALLOW_TRISTATE`) and infers tri-state buffers with `tribuf` + `SYNTH_TRISTATE_MAP`. `klt` has neither and the two `1'bz` ternary drivers of `k` fail inside `synth`. LibreLane's own b14 pass sequence, replayed on this Yosys build with `read_liberty -lib` first, fails at the same cell (`opt_muxtree`, "already driven") and its `check` reports 3 problems, not 1: the case's expectation is bound to an older Yosys | theirs (stale case) and no `klt` equivalent | recorded; not filed upstream (an external repository; an operator can file it). The test pins `klt`'s diagnostic |
| 6 | `EXTRA_EXCLUDED_CELLS`: LibreLane ≥ 2.0.0 removes matching cells from the liberty before `abc -liberty`; `klt` passes `abc -dont_use <glob>`. The mapped netlist is the same | mechanism difference | recorded |
| 7 | `FP_TAPCELL_DIST`: upstream 13 µm, `klt`'s table default 14 µm | default difference | recorded; `power.tapcell_distance_um` overrides |
| 8 | A relative `floorplan.def_path` is written into the floorplan Tcl verbatim (`read_def -floorplan_initialize <def_path>`), so OpenROAD resolves it against the process cwd, not the request file's directory as `docs/cli/place-and-route.md` promises (and as `netlist` does); a same-named DEF in the cwd is read silently | ours | filed as #8295, fixed by #8301: a relative `def_path` now resolves against the request file's directory, and the translation-level replay is a plain passing test (no longer `xfail(strict=True)`); the live replay still passes an absolute `def_path` |

The `synlig/` group: its five symlinks point at the numbered cases above and
add one handler assertion -- the Yosys log mentions `UHDM`, i.e. the step
ran with Synlig's SystemVerilog frontend (`USE_SYNLIG`). `klt` has no Synlig
frontend, so those rows are "no request-schema equivalent" and are not
replayed.

`read_def -floorplan_initialize` (the `def` floorplan method) reads rows,
tracks and pins and skips the DEF's components with `ODB-0248` warnings
("skipping undefined comp ... encountered in FLOORPLAN DEF"): a LibreLane DEF
is a floorplan source for `klt`, not a design state. That is the reader's
documented behaviour, not a finding.

### Re-deriving these facts

```bash
scripts/fetch-librelane-corpora.sh
uv run --extra dev pytest tests/test_librelane_step_wrappers.py -rs          # translation tier
uv run --extra dev pytest tests/test_librelane_step_wrappers_live.py -rs     # live tiers (yosys, openroad)
# the upstream Tcl a row cites, at the tag the case's `meta` names:
#   https://github.com/librelane/librelane/blob/<tag>/openlane/scripts/yosys/synthesize.tcl
#   https://github.com/librelane/librelane/blob/<tag>/openlane/scripts/openroad/<step>.tcl
```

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
