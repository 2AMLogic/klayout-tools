# LibreLane corpora as test inputs: inventory, pins and fetch

**Status:** inventory, implemented. Issue
[#8207](https://github.com/2AMLogic/klayout-tools/issues/8207), slice 1 of
[#8206](https://github.com/2AMLogic/klayout-tools/issues/8206) ("use
LibreLane's public corpora as klayout-tools test inputs"). Every fact below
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
LibreLane run. #8210 records them as RTL-only and decides their tiering.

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

## Which `klt` checks apply

"Applies" means the corpus ships the input the check needs; nothing has been
run through `klt` yet (slices B–E of #8206: #8210 for the ci-designs layouts,
#8208 for the step unit tests, #8209 for the metrics, #8211 for the wrapper
contract tests). A check that compares one corpus's stored results with
another corpus's inputs is subject to "Joining the corpora" below.

| `klt` check | `ci-designs` | `step-unit-tests` | `metrics` |
| ----------- | ------------ | ----------------- | --------- |
| `klt drc` | Applies to the 6 GDS + 1 GDS.gz macros; no upstream verdict beside them | Applies: `klayout.drc` (3 cases: clean, violations, bad GDS) and `magic.drc` (7 cases) with expectations | Expected values: `klayout__drc_error__count`, `magic__drc_error__count`, `magic__illegal_overlap__count` |
| `klt diff` (XOR) | No pair to compare | Applies: `klayout.xor` (6 cases, KLayout vs magic GDS of the same design) | `design__xor_difference__count` |
| `klt lvs` | Partial: macros ship GDS + LEF, mostly without a SPICE reference | Applies: `netgen.lvs` (3 cases with pass/fail expectations, 8 `.spice` files) | `design__lvs_*__count` (8 metrics) |
| `klt erc` | Input only; no upstream expectation | Input only; no upstream expectation | None |
| `klt extract` / `klt pex` | Input only | Applies: `magic.spiceextraction` (3 cases, GDS to SPICE) | None |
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

Licence and size come from upstream, not the cache: the GitHub repository API
(`license`, `size`) and the tree at the pin.
