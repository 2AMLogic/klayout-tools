# Scripts

Repository automation scripts. These are operator tools run by hand (or from
CI), not part of the `klt` CLI.

## Layout

```
scripts/
  README.md                    # this file
  deploy-site.sh                # build site/ (Vite + React) and deploy site/dist/ to Cloudflare Pages
  assemble-asap7-pdk-root.py     # generate an audited ASAP7 descriptor root
  fetch-pdks.sh                  # pinned fetch of lambdapdk open PDK data into pdks/
  fetch-ihp-sg13g2.sh            # pinned fetch of IHP-Open-PDK into pdks/ so `klt pdk` resolves a real SG13G2 install (#522)
  fetch-ihp-sg13cmos5l.sh        # pinned, checksum-verified fetch of the IHP-Open-PDK ihp-sg13cmos5l/ subtree into pdks/ so `klt pdk` resolves a real sg13cmos5l install (#1929)
  fetch-sg13g2-sim-toolchain.sh  # provision the ngspice/OSDI half of an SG13G2 sim flow that fetch-ihp-sg13g2.sh does not (#1628)
  fetch-asap7-sim-toolchain.sh   # compile the pinned CMC BSIM-CMG Verilog-A source to an OSDI module + load-verify it in ngspice, for ASAP7 FinFET simulation (#2814)
  fetch-cell-netlists.sh         # pinned, checksum-verified fetch of real gallery-cell SPICE netlists/models
  fetch-sky130-liberty.sh        # pinned, checksum-verified fetch of the real sky130_fd_sc_hd liberty klt synthesize needs
  install-yosys.sh               # build + install a pinned, checksum-verified Yosys from source (CI provisioning)
  install-xschem.sh              # install the fleet-pinned xschem from the 2AMLogic/xschem fork's public release asset, sha256-verified before unpack; self-contained for chip-CI copy (#6219)
  install-sv2v.sh                # install the pinned, checksum-verified sv2v release binary `klt synthesize`'s sv2v front end shells out to (CI provisioning, #5956)
  install-icarus-verilog.sh      # build + install a pinned, checksum-verified Icarus Verilog from source (CI provisioning)
  install-verilator.sh           # build + install a pinned, checksum-verified Verilator from source (CI provisioning)
  install-symbiyosys.sh          # install a pinned SymbiYosys (sby) + Bitwuzla backend for sequential equivalence checking (CI provisioning, #1312)
  install-magic.sh               # build + install a pinned, checksum-verified magic from source for the DRC/extract cross-validation oracle (#2014)
  fetch-magic-tech.sh            # generate the open_pdks magic decks (sky130A, gf180mcuC) that oracle runs against, from pinned open_pdks source (#2014)
  fetch-librelane-corpora.sh     # pinned fetch of the LibreLane public test corpora into the gitignored .cache/librelane-corpora/ the suite skips without; pins in librelane-corpora-pins.env beside it (#8207)
  _install_common.sh             # shared fetch/checksum/build boilerplate sourced by the install-*.sh and fetch-*.sh scripts (#687, #5635)
  ci-apt-install.sh              # mirror-resilient `apt-get update && apt-get install` for CI's package steps
  _ci_apt_mirror.sh              # apt-mirror selection (startup probe-and-rewrite, one mid-run switch) sourced by ci-apt-install.sh (#8869)
  ci-pytest-memory.sh            # run a command, print the runner's peak memory while it ran and end it at CI_PYTEST_DEADLINE with the tests still running, memory, disk and load; wraps ci.yml's pytest step (#10648, #11632)
  bootstrap-auditor-python.sh    # pinned, checksum-verified uv + managed CPython + host-local .venv + `klt` startup smoke for a Python-less Linux audit host (#2829)
  release_prep.py                # compute the two-file version bump for release.yml (#4920, #5005)
  release_notes.py               # build the GitHub Release notes from a CHANGELOG section + fragments for publish.yml (#5861, #5005)
  version-bump-gate.sh           # release cadence decision for release.yml: bump / defer / nothing (#5005)
  check_file_size_baseline.py    # per-file line-size ratchet vs the merge-base, with file-size-baseline.json (#2766)
  check_changelog_fragments.py   # CI gate: every changelog.d/ fragment is a `- ` bullet carrying a `#<issue>` reference (#7619)
  check_docs_fragments.py        # CI gate: every relative `[x](path.md#frag)` link under docs/ resolves to a heading slug or `<a id>`/`<a name>` anchor (#8629)
  native_source_fingerprint.py   # content fingerprint of a native crate's Rust sources; CI gates native-engine legs on it (#1889)
  install-openroad-docker.sh     # install an `openroad` Docker-wrapper onto $PATH (CI provisioning, #1328)
  place-and-route-smoke.sh       # synth -> place-and-route -> GDS -> `klt lvs` -> `klt drc` smoke pipeline (#1328)
  bootstrap-gallery-blocks.py   # regenerate blocks/*/output/layout.json (incl. `signals`) from the #4 corpus
  gallery_signals.py            # `klt sim` PVT-sweep pipeline for the 7 gallery cells (imported by the above)
  ingest-canary.py               # ingest a public canary block repo (issue #62) into blocks/<slug>/output/layout.json
  _gallery_common.py             # render/label helpers shared by the two gallery content-pipeline scripts (#942)
  generate_deck_history.py       # regenerate src/klayout_tools/decks/_history.json for `klt deck resolve` (#623)
  gf180mcu_native_rule_ids.py    # emit, or `--check`, the native gf180mcu DRC rule-id snapshot the deck's unmodeled-rule drift test reads (#10165)
  mom_nec_reference.py           # standalone NEC2++ reference solve for `klt mom` S-parameter cross-validation (#895)
  design_agent_benchmark.py      # design-agent benchmark harness: task set x PDK, S4->S6->S10 slice scored with pass@k (#1719)
  design_agent_benchmark_interactive.py  # multi-turn, tool-using agent provider for the benchmark harness (imported by the above, #1739)
  research/                      # measurement harnesses behind docs/design/ findings (SDF annotate #962, klt erc runtime profile #2229, parasitics_compute phase profile #12168)
  gf180_single_pin_live_verify.py  # Spot repo-script driver for the live gf180mcu single-pin marker compose check (#9202; record in docs/design/gf180-single-pin-markers-live-run.md)
  _gf180_single_pin_checks.py     # its pure half: pinned reproducer inputs, 2x2-dbu marker scan, DEF single-pin reader, refusal parser
  _gf180_single_pin_verdict.py    # its acceptance verdict: the three boxes, the control's grade, the job's exit code
  _gf180_single_pin_job.py        # its job environment: the klt runner, the ciel-provisioned gf180mcuD PDK, the CLI
  sky130_sram_spef_live_bench.py  # Spot repo-script driver that benches the post_route_spef extraction of the #9312 shape before and after #9491 (#9372; record in docs/design/sky130-sram-spef-live-run.md)
  _sky130_sram_spef_checks.py     # its pure half: the regenerated 120-cell + SRAM netlist and its request, the SPEF body comparison, wheel identity
  _sky130_sram_spef_verdict.py    # its acceptance verdict: the before/after comparison and the job's exit code
  _sky130_sram_spef_leg.py        # its in-venv leg: the real `klt place-and-route` in process, the pass's run_extract narrated and timed
  _sky130_sram_spef_job.py        # its job environment: the process runner, the PDK root, the evidence registry, the one-module wheel check
  _klt_wheel_venv.py              # the shipped klt wheel's throwaway venv and the KLayout pin its build recorded, shared by the two live-check drivers above (#12273)
  aws/build-remote-sim-ami.sh    # build/publish the remote-sim AMI (see docs/cli/sim.md)
```

## `deploy-site.sh`

Builds the Vite + React project in [`site/`](../site) (`npm --prefix site ci
&& npm --prefix site run build`, producing `site/dist/`) and deploys `site/dist/` to
Cloudflare Pages (project `klayout-tools`, custom domain klayout-tools.org).
Run it after changing the site content. Auth uses a scoped API token rather
than wrangler OAuth — source `~/.cloudflare/rjwalters/pages-rjwalters.env`
first; see the script's header comment for details.

```
source ~/.cloudflare/rjwalters/pages-rjwalters.env
scripts/deploy-site.sh
```

Pass `--no-deploy` to build only (`site/dist/`) and skip the Cloudflare
deploy — useful for local verification and does not require Cloudflare
credentials:

```
scripts/deploy-site.sh --no-deploy
```

Out of scope: regenerating `blocks/*/output/layout.json` or renders — that's
the content pipeline (`bootstrap-gallery-blocks.py` for the #4 corpus,
`ingest-canary.py` for canary blocks, #62); `deploy-site.sh` only builds and
deploys whatever is already checked into `blocks/` and `site/`.

## `fetch-pdks.sh`

Downloads a pinned release of [lambdapdk](https://github.com/siliconcompiler/lambdapdk)
(Apache-2.0) into `pdks/` — gitignored except for `pdks/README.md`. Run it to
populate local open PDK data; see [`pdks/README.md`](../pdks/README.md) for
what lands where.

```
scripts/fetch-pdks.sh
```

## `assemble-asap7-pdk-root.py`

Builds an ASAP7 root from an initialized upstream checkout. It stages the
physical views, checks and merges the selected Liberty files, and records
source commits and file hashes. Run
`uv run python scripts/assemble-asap7-pdk-root.py --asap7 "$ASAP7" -o "$ROOT"`.
[Selection and output details](../docs/cli/pdk.md#assembling-an-asap7-root)

## `fetch-cell-netlists.sh`

Fetches real, transistor-level SPICE netlists and primitive device models
for the 7 gallery standard cells — pinned to an exact upstream commit SHA
per file and checksum-verified (fails closed on mismatch), into
`pdks/cell-netlists/` (gitignored, same as `pdks/lambdapdk/`). Unlike
`fetch-pdks.sh`'s whole-release-tarball pin, this pins individual files:
the full upstream primitive-model repos are 100+ MB of corners/devices the
7 cells never instantiate. See `scripts/gallery_signals.py`'s module
docstring for what these files are used for and the one documented device
substitution (gf180mcu only).

```
scripts/fetch-cell-netlists.sh
```

## `fetch-sky130-liberty.sh` / `install-yosys.sh`

CI provisioning for `klt synthesize` (issue #417, Phase 2 of
[Epic #391](https://github.com/2AMLogic/klayout-tools/issues/391)):
`.github/workflows/ci.yml`'s `test` job runs both so
`tests/test_synthesize.py`'s real-Yosys GCD integration test — previously
always skipped in CI — actually runs there.

`install-yosys.sh` builds and installs a pinned, checksum-verified Yosys
release from source (`apt-get install yosys` resolves Ubuntu 24.04's
`0.33-5build2`, ~30 releases stale relative to
[`docs/design/yosys-synthesis-spike.md`](../docs/design/yosys-synthesis-spike.md)'s
worked example — see that survey's section 3.4). Installs into
`~/.cache/yosys-<version>` by default (`$YOSYS_INSTALL_PREFIX` to override);
idempotent, same `--force` convention as the other fetch scripts here.

`fetch-sky130-liberty.sh` fetches the one real `sky130_fd_sc_hd` Liberty
timing view (`tt_025C_1v80`) that worked example needs, extracted from a
pinned volare/open_pdks release asset (not the whole ~166 MB tarball) into
`pdks/sky130-liberty/` — see [`pdks/README.md`](../pdks/README.md) and the
script's own header comment for why this can't come from `fetch-pdks.sh`'s
lambdapdk payload.

```
scripts/install-yosys.sh
scripts/fetch-sky130-liberty.sh
PDK_ROOT="$PWD/pdks/sky130-liberty" PDK=sky130A uv run pytest tests/test_synthesize.py -k integration
```

## `install-sv2v.sh`

CI provisioning for `klt synthesize`'s `sv_frontend: "sv2v"` route (issue
#5956): `.github/workflows/ci.yml`'s `test` job runs it so
[`tests/test_synthesize_netlist_normalize.py`](../tests/test_synthesize_netlist_normalize.py)'s
two real-sv2v reproducibility tests (issue #5594's AC2/AC4) — previously
host-only, silently skipping on every CI leg — run there; the job also
asserts that file reports zero skips. Unlike the source-building installers
above, sv2v is a Haskell/Stack application, so this installs the pinned
upstream release's prebuilt, checksum-verified `sv2v-Linux.zip` binary
(Linux/CI only; macOS dev hosts: `brew install sv2v`) — same
`--force`/idempotent/`$SV2V_INSTALL_PREFIX` conventions as
`install-yosys.sh`.

```
scripts/install-sv2v.sh
uv run pytest tests/test_synthesize_netlist_normalize.py -rs
```

## `install-xschem.sh`

Credential-free install of the fleet's pinned xschem (issue #6219, fleet rule
2am#7275): downloads the public release asset of the `2AMLogic/xschem` fork
(`tools.xschem.release_repo` / `release_tag` / `asset` in
`docker/eda-sim/pdk-versions.json`), checks it against `tools.xschem.sha256`
**before** unpacking, and unpacks it as shipped at `/opt/eda/xschem` (via
`sudo -n` when that is not writable): the build is not relocatable, so there is
no other supported prefix. Self-contained so chip CI can copy the single file.
See `docker/eda-sim/README.md` for the full route.

```
scripts/install-xschem.sh [--force]
uv run pytest tests/test_xschem_release_asset.py
```

## `install-icarus-verilog.sh` / `install-verilator.sh`

CI provisioning for the `klt functional-verification` verb (issue
#423, Phase 3 of [Epic #391](https://github.com/2AMLogic/klayout-tools/issues/391)):
`.github/workflows/ci.yml`'s `test` job runs both (alongside `uv sync
--extra functional-verification`, which pulls the pinned `cocotb` from
`pyproject.toml`) so
[`tests/test_functional_verification_toolchain_pins.py`](../tests/test_functional_verification_toolchain_pins.py)
asserts the real, provisioned toolchain versions there instead of skipping.

Each builds and installs a pinned, checksum-verified release from source
(`apt-get install iverilog`/`verilator` resolve Ubuntu 24.04's stale
`12.0-2build2`/`5.020-1` -- see
[`docs/design/cocotb-verification-spike.md`](../docs/design/cocotb-verification-spike.md)
for the exact versions the survey's worked example was captured against),
same `--force`/idempotent/`$*_INSTALL_PREFIX` conventions as
`install-yosys.sh`.

```
scripts/install-icarus-verilog.sh
scripts/install-verilator.sh
uv sync --extra dev --extra functional-verification
uv run pytest tests/test_functional_verification_toolchain_pins.py
```

## `install-magic.sh` / `fetch-magic-tech.sh`

Provisioning for the magic-backed cross-validation oracle (issue #2014,
pairing #1 of tracking issue #2007):
[`tests/test_drc_magic_oracle.py`](../tests/test_drc_magic_oracle.py) and
[`tests/test_extract_magic_oracle.py`](../tests/test_extract_magic_oracle.py)
check `klt drc` / `klt extract` against magic, an independently implemented
geometry engine. Both test modules skip cleanly without these two — they are
run for real by
[`.github/workflows/magic-oracle.yml`](../.github/workflows/magic-oracle.yml)
(`workflow_dispatch`).

`install-magic.sh` builds a pinned, checksum-verified magic from source with
`--without-x` (headless). `apt-get install magic` resolves Ubuntu 24.04's
`8.3.105`, which the open_pdks decks — both declaring `requires
magic-8.3.411` — reject outright; same stale-distro-package reasoning as
`install-yosys.sh`. Same `--force`/idempotent/`$MAGIC_INSTALL_PREFIX`
conventions.

`fetch-magic-tech.sh` generates the `sky130A`/`gf180mcuC` magic technology
files into gitignored `pdks/magic-tech/` by running open_pdks' own
`preproc.py` over its own source `.tech` files — three small files from a
pinned, checksummed open_pdks commit, rather than a multi-GB PDK install
(an installed open_pdks PDK works too; the oracle resolves that path first).

```
scripts/install-magic.sh
export PATH="$HOME/.cache/magic-8.3.683/bin:$PATH"
scripts/fetch-magic-tech.sh
uv run pytest tests/test_drc_magic_oracle.py tests/test_extract_magic_oracle.py
```

See [`docs/design/magic-oracle.md`](../docs/design/magic-oracle.md) for the
methodology, the measured results, and the declared shared surface.

## `install-fastcap.sh`

Provisioning for the FastCap-backed capacitance cross-validation oracle
(issue #2015, pairing #4 of tracking issue #2007):
[`tests/test_mom_capacitance_oracle.py`](../tests/test_mom_capacitance_oracle.py)
checks `klt mom`'s Maxwell capacitance matrix against FastCap 2.0, an
independently implemented Method-of-Moments capacitance solver — and the very
program `native/mom/src/solver.rs` names as the method it implements. The test
module skips cleanly without it; `ci.yml`'s `Native engines (Rust)` (`mom`)
leg runs it for real on every PR.

There is no distro package (FastCap's last upstream release was 1992), so
this builds a pinned, checksum-verified source archive from
`ediloren/FastCap2`'s `master` branch — the M.I.T. distribution under its
permissive 2003 relicensing, *not* the `WRCad` branch, whose sources are
still under the original "internal, noncommercial purposes" license — and
applies
[`patches/fastcap-2.0-modern-toolchain.patch`](patches/fastcap-2.0-modern-toolchain.patch),
two build-only hunks without which 1992 K&R C does not build (or, worse,
builds and segfaults on its first allocation). Nothing is vendored. Same
`--force`/idempotent/`$FASTCAP_INSTALL_PREFIX` conventions; the whole build
takes about 7 seconds, and ends in a smoke test that requires a real
capacitance matrix rather than a zero exit status.

```
scripts/install-fastcap.sh
export PATH="$HOME/.cache/fastcap-2.0-ec3479e/bin:$PATH"
uv sync --extra dev --group mom
uv run pytest tests/test_mom_capacitance_oracle.py
```

See [`docs/design/fastcap-oracle.md`](../docs/design/fastcap-oracle.md) for
the methodology, why FastCap rather than Palace, the measured agreement, and
the declared shared surface.

## `ci-apt-install.sh`

The `apt-get` front end for all three package-install steps in
`.github/workflows/ci.yml`'s `test` job (`Install ngspice`, `Install Yosys
build dependencies`, `Install Icarus Verilog + Verilator build
dependencies`). Not an operator tool — CI calls it, and it exists because a
plain `sudo apt-get update && sudo apt-get install -y ...` is not resilient
to GitHub's runner-local Azure apt mirror stalling (issue #1219: on
2026-08-19 that mirror blackholed connections, and every apt step in the job
started dying at the step's own 5-minute `timeout-minutes` guard, blocking
merges on unrelated PRs).

It rewrites `azure.archive.ubuntu.com` -> `archive.ubuntu.com` in apt's
sources (classic *and* Ubuntu 24.04 deb822 layouts), passes bounded
`Acquire::Retries` / `Acquire::*::Timeout` options so a blackholed
connection errors in seconds rather than hanging, and retries the whole
`update && install` pair — the pair, because the stall was also observed
*after* a successful `update` — under a hard per-command `timeout(1)` cap
and an overall budget sized to fit inside the workflow step's 5-minute
backstop. A genuine packaging error (missing package, unsatisfiable
dependency) is detected and fails immediately, unretried and unmasked.

```
scripts/ci-apt-install.sh ngspice
CI_APT_MAX_ATTEMPTS=2 CI_APT_DEADLINE=120 scripts/ci-apt-install.sh bison flex
```

See the script's header comment for the full knob list and the incident log
evidence; [`tests/test_ci_apt_install.py`](../tests/test_ci_apt_install.py)
exercises every retry/timeout/fatal path against a fake `apt-get` and pins
the workflow wiring.

## `bootstrap-auditor-python.sh`

Gives a Linux audit host that has a POSIX shell, `curl`, `tar` and
`sha256sum`/`shasum` -- but **no Python and no `uv`** -- a working, host-local
`klt` for the current checkout, then runs the startup smoke an Auditor needs
(issue #2829). One command, no `sudo`:

```
scripts/bootstrap-auditor-python.sh
```

What it does, in order:

1. Refuses a foreign `.venv` (see below) before downloading anything.
2. Downloads the pinned `uv` release artifact for this CPU (`x86_64` or
   `aarch64`, glibc Linux) from `github.com/astral-sh/uv/releases` and checks
   it against the SHA-256 pinned in the script; a mismatch installs nothing.
3. Installs a uv-managed CPython (default `3.12`; `--python X.Y` to choose,
   refused if below `pyproject.toml`'s `requires-python` floor) into the
   prefix. uv runs with `UV_PYTHON_PREFERENCE=only-managed`, so no system
   interpreter is ever picked up, and with `--no-bin`, so nothing is written
   to `~/.local/bin`.
4. Runs `uv sync --locked --extra dev` into the checkout's `.venv`. `uv.lock`
   is consumed, never rewritten -- a stale lock fails the run.
5. Runs `klt --help`, `klt version --format json` and
   `klt kb validate --format json` from that `.venv` (`--no-smoke` to skip).
6. Prints a `KEY=value` summary on stdout -- `uv_version`, `uv_sha256`,
   `python_version`, `python_path`, `environment`, `source_revision` (the
   checkout's `HEAD`, `-dirty` if tracked files are modified), `smoke` -- for
   the Auditor to record. Progress and command output go to stderr.

**Ownership.** Everything except the `.venv` lives under one prefix, default
`${XDG_CACHE_HOME:-$HOME/.cache}/klayout-tools-auditor` (`--prefix DIR` or
`$KLT_AUDITOR_PREFIX` to choose; paths with spaces are fine):
`uv-<version>-<target>/` (the verified `uv`), `python/` (managed CPython),
`cache/` (uv's download/wheel cache). Delete the prefix to start over. Any
`uv`/Python already on `PATH` is left alone and never used.

**Idempotent.** Re-running with the same prefix reuses the verified `uv` (no
download), lets `uv python install`/`uv sync --locked` no-op, and prints the
same summary (`uv_action=reused`, `environment_action=synced`).

**Foreign `.venv`.** An existing `.venv` is reused only if its `bin/python`
resolves inside the prefix's `python/` directory. A dangling symlink (e.g. a
`.venv` created on macOS pointing at `/Users/.../cpython-3.12.11-macos-aarch64-none/...`),
an interpreter anywhere else on the host, a Windows-layout or non-venv
directory is refused **without being executed** (exit 16). To recover,
re-run with `--replace-venv`: the old directory is moved aside to
`.venv.foreign-<UTC timestamp>` (gitignored, never deleted) and a fresh
host-local `.venv` is built. Note this also applies to a `.venv` a developer
made with their own `uv`; that is deliberate -- the bootstrap only vouches
for environments it built.

**Failures** exit non-zero with a distinct code and an actionable message:

| Exit | Cause | Recovery |
|------|-------|----------|
| 2  | bad arguments | see `--help` |
| 10 | not Linux, or CPU not `x86_64`/`aarch64` | run on a supported host |
| 11 | `curl`, `tar` or a SHA-256 tool missing | provide the tool |
| 12 | prefix cannot be created or written | pass a user-writable `--prefix` |
| 13 | `uv` download failed / interrupted | check connectivity, re-run (nothing was installed) |
| 14 | checksum mismatch, or unpacked `uv` is not the pinned version | do not override; investigate the mirror/proxy |
| 15 | managed CPython install failed, or below the `requires-python` floor | check connectivity / `--python` |
| 16 | `.venv` provenance mismatch | `--replace-venv` |
| 17 | `uv sync --locked` failed (e.g. stale `uv.lock`) | fix the lock in the repo |
| 18 | a `klt` smoke command failed | the message names the command and source revision |
| 19 | no `pyproject.toml`/`uv.lock`, or uninterpretable `requires-python` | run from a full checkout |

**Scope.** Repository-scoped only: no fleet image changes, no system
packages, no credentials, no Rust toolchain (the default sync builds none of
the `native/` crates), no change to the Python floor. A passing exact-commit
CI run is not a substitute for this local startup check.

**Re-pinning `uv`.** Update `UV_VERSION` and both `UV_SHA256_*` constants
together from the release's own `uv-<target>.tar.gz.sha256` files (the
script's header has the commands), and the matching constants in
[`tests/test_bootstrap_auditor_python.py`](../tests/test_bootstrap_auditor_python.py),
which exercises every path above offline against fake `curl`/`sha256sum`/`uv`.

## `install-openroad-docker.sh` / `place-and-route-smoke.sh`

CI provisioning + pipeline for
[`.github/workflows/place-and-route-smoke.yml`](../.github/workflows/place-and-route-smoke.yml)
(issue #1328, Epic #700 Phase 4) — the end-to-end
synth→place-and-route→GDS→`klt lvs`→`klt drc` smoke job
[`docs/cli/place-and-route.md`'s "CI" section](../docs/cli/place-and-route.md#ci)
documents.

`install-openroad-docker.sh` writes an `openroad` wrapper script onto
`$PATH` that shells out to the `openroad/orfs` Docker image per invocation
(there is no apt/brew/pip package for `openroad` — see
`docs/cli/place-and-route.md`'s "Installing OpenROAD" section), additionally
mounting `$PDK_ROOT` alongside `$PWD` so a real PDK install resolves inside
the container too — falling back to `klt pdk find`'s own resolved root when
`$PDK_ROOT` is unset, so the mount always matches what `klt
place-and-route` will actually reference (issue #1868) — see the script's
own header comment for why that matters. It also mounts `$TMPDIR` and the
klt cache root (`$KLT_CACHE_DIR` itself when set, else
`${XDG_CACHE_HOME:-$HOME/.cache}/klt`, `mkdir -p`'d as the caller and
mounted `:ro`, skipped if it duplicates an already-mounted path) so the
merged `.lib` a list-form `liberty` descriptor produces is readable inside
the container (issue #5626). The container runs as the caller's
uid:gid (`--user "$(id -u):$(id -g)"`, with `HOME` set to `$TMPDIR`) so files it
writes into the mounted `$PWD`/`$TMPDIR` are not root-owned on Linux (issue
#3151); re-run the installer to upgrade an older wrapper. It also forwards
`PLATFORM_DIR` (when set, even if empty) and every `OPENROAD_*` variable from
the caller into the container by name (`-e NAME`, issue #3821) so ORFS-style Tcl
reading `$::env(PLATFORM_DIR)` works; the rest of the environment is not
forwarded. Values pass verbatim, so a host-path `PLATFORM_DIR` only resolves if
it lies under a mounted path (`$PWD`, `$PDK_ROOT`, `$TMPDIR`, plus `/tmp` when
`$TMPDIR` differs from it, or the klt cache root).

The image is **pinned by digest** (`ORFS_IMAGE_DIGEST` near the top of the
script), not by the moving `:latest` tag: both the `docker pull` and the
generated wrapper's `docker run` reference `openroad/orfs@sha256:…`, so every
host and CI run executes the same OpenROAD build. Upstream publishes only a
moving `:latest` tag, and before this pin two identically-provisioned fleet
workers held different images under it (issue #2465). Bump the digest
deliberately — with a [changelog fragment](../changelog.d/README.md), as with
the pinned version + checksum in `install-yosys.sh`/`install-verilator.sh`/
`install-magic.sh`/`install-icarus-verilog.sh`/`install-xyce.sh` — and record
the new `openroad -version` string alongside it; the script's header comment
carries the exact re-pin commands.

`place-and-route-smoke.sh` runs the pipeline for `gcd`/`mult8` (the only
two designs with a committed `regenerate.sh` recipe — no `modexp` fixture
exists) and asserts `klt lvs`'s/`klt drc`'s own JSON `status`/
`error_count`/`violation_count` fields, not just each process's exit code.

```
scripts/install-openroad-docker.sh "$HOME/.cache/openroad-docker/bin"
PATH="$HOME/.cache/openroad-docker/bin:$PATH" PDK=sky130A PDK_ROOT=~/.volare \
  scripts/place-and-route-smoke.sh gcd mult8
```

## `gallery_signals.py` / `bootstrap-gallery-blocks.py`

`bootstrap-gallery-blocks.py` regenerates `blocks/*/output/layout.json`
from the [#4 test corpus](../tests/corpus/README.md); `gallery_signals.py`
(imported by it, not run standalone) runs a `klt sim` PVT sweep per block
against the netlists `fetch-cell-netlists.sh` vendors and attaches the
result as `layout.json`'s `signals` field (15 PVT corners per cell), plus
each block's 3 nominal-corner waveform artifacts under
`blocks/<slug>/output/signals/` for the site's waveform viewer. Requires
`fetch-cell-netlists.sh` to have been run first — otherwise the signals
step is skipped with a warning (base layer/cell metrics still regenerate
normally). See both modules' own docstrings for the full pipeline.

```
scripts/fetch-cell-netlists.sh
python scripts/bootstrap-gallery-blocks.py
```

## `ingest-canary.py`

Ingests a **public** canary block repo (issue #62 — a real 2AM Logic block
designed end-to-end by AI agents, e.g. `2AMLogic/gf180-bandgap`) into
`blocks/<slug>/output/layout.json`, alongside (not instead of) the #4-corpus
blocks the two scripts above bootstrap. Gated fail-closed on the target
repo's GitHub visibility (`gh api repos/<repo> --jq .visibility`) — a
private/inaccessible repo, or `gh` itself being unavailable, refuses and
writes nothing. Pre-layout blocks (no GDS yet) get a `status: "in design —
simulation evidence"` sim-evidence card instead of `"ok"`/`"partial"`/
`"no_artifacts"` — see [`../blocks/README.md`](../blocks/README.md#canary-blocks-issue-62)
for the full field-level documentation.

```
python scripts/ingest-canary.py --repo 2AMLogic/gf180-bandgap
python scripts/ingest-canary.py --repo 2AMLogic/sky130-bandgap
python scripts/ingest-canary.py --repo 2AMLogic/some-block --pdk sg13g2
```

`--pdk` sets `layout.json`'s optional `pdk` field (issue #1285) when the
slug doesn't follow the `<pdk>-<name>` convention the script otherwise
guesses from; an unknown name exits `1`, and an unguessable slug with no
`--pdk` simply omits the field.

## `check_file_size_baseline.py`

CI's `lint` job enforces the per-file line-size ratchet (issue #2766).
The checker reads the **trusted** baseline and measures file sizes at
the **comparison revision**. The trusted
`file-size-baseline.json` (repo root) authorizes existing oversized paths
and vendor pins. The measured comparison size caps each oversized file's
growth, even when the trusted entry records a larger or smaller value.

**Scope.** Tracked first-party Python (`.py`), Rust (`.rs`), and shell
(`.sh`) source — including tests, scripts, and examples. The vendored
agent-tooling trees `.loom/`, `.claude/`, `.agents/` are not governed
(same exclusion rationale as `pyproject.toml`'s `[tool.ruff]` exclude);
neither are docs, binary fixtures, or generated reports (not source
extensions). Counting is physical lines: blank and comment lines count,
a final line without a trailing newline counts, an empty file is 0 lines.
The hard limit is 500 lines. Files at or under it carry no baseline entry.
An existing oversized file records either its exact candidate size
(including when re-seeding a lagging entry, #4748) or any inexact
ceiling that still covers the file and is at or below the trusted
entry. A ceiling carried forward verbatim is the upper bound of that
range, so concurrent shrinks merge without ledger edits, and a PR that
tightens a ceiling still lands when a sibling shrink merges underneath
it (#8287). A permitted rename must be proven by `git diff -M`, stay
within the source's measured comparison size, and record the exact
destination size.

**What fails** (exit 1). Oversized files fail if they lack trusted
permission, exceed their measured comparison size, or lack a proposed
entry. An edited entry must match the current size unless it is a
covering ceiling at or below the trusted entry. Entries for deleted
files and files that are now at or below the hard limit must be removed.
Vendor pins must match the candidate bytes and pass the policy below.
Missing or malformed input, an unresolvable comparison revision, or a
required comparison size that cannot be measured produces exit 2.

**Vendored code is identified by content hash, never by directory name.**
A hash pin in the trusted baseline exempts a file only while its actual
bytes hash to the pinned value: moving first-party code under a directory
named `vendor/` exempts nothing, renaming a pinned file drops the pin,
and changing a pinned file's bytes drops it into ordinary checking (a
routine PR cannot add or replace pins). Reviewed upstream vendor updates
land through the narrow **vendor-refresh exception**: when the candidate's
entire diff against the comparison revision touches only the baseline
file and paths the trusted baseline already pins, replacing a pin's hash
(same path, new upstream bytes) is permitted — a PR that touches any
first-party file alongside the refresh keeps the strict rule. The scoping
is mechanical, so the exception cannot authorize first-party growth or
mint a pin for a file the trusted baseline never pinned.

**Bootstrap.** When the comparison revision predates this checker (true
of this gate's own landing PR), there is no baseline file to trust; the
trusted baseline is then derived from that tree's actual measured content
(every governed file over the limit gets a ceiling equal to its measured
size there) and the vendor inventory starts empty — a bootstrap grants no
hash exemptions. Brand-new oversized files that exist only in the
candidate (the landing PR's own implementation, say) may enter the
baseline at exactly their measured landing size — the landing diff is the
review, and the must-equal rule pins the ceiling to reality. The
proposed initial baseline therefore cannot simply authorize its own
entries: it passes only by exactly recording actual content — no
pre-existing file's ceiling may rise above its comparison-tree size, and
no vendor pin may be minted.

**Local workflow.** Normal check mode is read-only:

```
git fetch origin main
python scripts/check_file_size_baseline.py --comparison-rev "$(git merge-base HEAD origin/main)"
```

To explicitly regenerate the proposed baseline, use `--update-baseline`.
It carries forward vendor pins whose bytes still match, keeps a recorded
entry whose ceiling still covers the measured file (so a shrinking PR
leaves the ledger byte-identical and cannot conflict with main, #7414),
and records exact sizes only for new or grown paths. Do not edit a
ledger entry just because a file shrank. On a ledger conflict in a
long-lived PR, take main's version of the line, then validate:

```
python scripts/check_file_size_baseline.py --update-baseline
python scripts/check_file_size_baseline.py \
  --comparison-rev "$(git merge-base HEAD origin/main)"
```

CI (`.github/workflows/ci.yml`, `lint` job) compares PRs against the
merge-base with their actual target branch (the checkout is GitHub's
merge result, so concurrent main changes are represented; the job's
checkout uses `fetch-depth: 0` for the history) and pushes to main
against the push's before SHA (covering multi-commit pushes). A missing
comparison ref fails with fetch instructions instead of silently
comparing against nothing. Pushes to `main` additionally get a dedicated
per-commit verdict from `.github/workflows/file-size-ratchet-main.yml`
(issue #6285): a merge commit can grow a file past the size either
parent-side run measured, and the shared `ci.yml` main-run can be
superseded while pending, so this sibling workflow keys its concurrency
group on `github.sha` and runs only this checker against the push's
before SHA.

## `check_import_boundaries.py`

Static CI gate (issue #2767) for `docs/ARCHITECTURE.md`'s "verb modules stay
self-contained, except PDK resolution" rule. Pure stdlib AST analysis of
`src/klayout_tools/**/*.py` -- it never imports the package, so it needs no
KLayout or EDA tooling, and runs as a non-`continue-on-error` step of the
`lint` job. Policy lives in [`import-boundaries.json`](../import-boundaries.json).

```
python scripts/check_import_boundaries.py                # check (read-only)
python scripts/check_import_boundaries.py --strict-stale # also fail on unused entries
python scripts/check_import_boundaries.py --inventory    # list internal imports as JSON
```

Exit `0` clean, `1` boundary violations, `2` invalid policy or unparseable
source. Diagnostics are `path:line: [rule] message`, sorted deterministically.

**Policy sections.** `groups` classify every module (a new, unclassified
module fails with instructions); a `verb` group is a verb's core modules plus
its `cli/*_cmd.py` adapter, so same-verb helper imports are free. Name
mismatches are explicit (`sta` -> `post_route_sta`, `yield` ->
`yield_analysis`, `gen` vs `gen_compose`, `sta`/`stats`). `shared` groups
(`shared-core`, `pdk`) may be imported publicly by anyone. Cross-group public
imports need `allowed_group_edges`. Importing a *private* (leading underscore)
symbol across groups needs an exact `(consumer, exporter, symbol)` entry in
`shared_private_permissions`. Privacy follows the original name, never the
alias. Line numbers are not part of a permission's identity.

**Maintenance.** Edit the JSON by hand and review it; CI never regenerates
it. When a permitted import is cleaned up, delete its entry (`--strict-stale`
lists entries that no longer match anything). Adding a new permission or
group edge is a policy change that needs explicit review.

**Limits.** Static and best-effort, not a sandbox or runtime dependency
proof: `importlib`/`__import__`/`getattr`, values copied through variables
(`m = alias; m._x`), re-export chains, and string annotations are not
followed; a name bound more than once in a scope is not resolved for
`alias._x` access; internal `from x import *` is rejected outright.
`import-linter` 2.15 was evaluated and rejected: it models module-to-module
edges only and cannot allow `_a` but forbid `_b` from the same module.

## `check_changelog_fragments.py`

CI gate (issue #7619) for the format `changelog.d/README.md` documents.
`release_notes.py` renders each pending fragment into the GitHub Release
notes verbatim, so a bare paragraph or a bullet with no issue number would be
released untraceable; this checks the shape at PR time instead. Pure stdlib,
reads only `changelog.d/`, and runs as a non-`continue-on-error` step of the
`lint` job ("Changelog fragment shape").

```
python scripts/check_changelog_fragments.py            # check changelog.d/
python scripts/check_changelog_fragments.py --dir DIR  # check another directory
```

A fragment passes when its first non-blank line starts with `- ` **and** its
text contains a `#<digits>` reference (`(#1234)`, `(issue #1234)`,
`org/repo#1234`). A date is not required -- only 6 of the 1465 released
bullets carry one, and the release heading already dates the section. It does
not check that the number equals the filename's, or the shape of later
bullets. Files in scope mirror the fragment set `release_notes.py` renders: `*.md`, minus `README.md`,
non-files and empty / whitespace-only files.

Exit `0` clean, `1` offending fragments (each named on stderr with the
reason), `2` the directory is missing. Fix a failure by editing the named
fragment; the message suggests the `(#N)` taken from its filename.

## `check_docs_fragments.py`

CI gate (issue #8629) for relative cross-reference links under `docs/`. GitHub
renders `[x](cli/sim.md#whole-run-batch-summary)` as a normal link even when no
such fragment exists -- it just does not scroll -- so a reworded heading, an
appended `(issue #N)`, or a deleted `<a id="...">` anchor breaks every link to
it without any CI signal. This resolves each fragment at PR time. Pure stdlib,
offline, ~1 s over all of `docs/`, and runs as a non-`continue-on-error` step
of the `lint` job ("Docs cross-reference fragments").

```
python scripts/check_docs_fragments.py            # check docs/
python scripts/check_docs_fragments.py --dir DIR  # check another directory
```

For every relative inline link carrying a `#fragment` whose target is a `.md`
file (the same file, a sibling, or a file outside `DIR` such as
`../../pdks/README.md#...`), the target must exist and the fragment must be

- a **heading slug**, computed as GitHub does: inline-code text kept literally
  (so `<run_id>` and `_LV` inside backticks survive), tags / links / emphasis
  stripped elsewhere, lowercased, everything but letters, digits, `_`, `-` and
  spaces removed, spaces turned into `-`, and a repeated heading suffixed `-1`,
  `-2`, ...; or
- an explicit `<a id="...">` / `<a name="...">` anchor (single or double
  quoted).

Links, headings and anchors inside fenced code blocks, inline code spans and
HTML comments are ignored, as are external URLs, non-`.md` targets
(`code.py#L10`) and links with no fragment. Reference-style definitions,
setext (underlined) headings and headings inside block quotes are not
recognised; none occur under `docs/`.

Exit `0` clean, `1` broken links (each printed to stderr as
`file:line: target: reason`, sorted by file then line; the reason is
`missing target file` or `unresolved fragment`), `2` the directory is missing.

To fix a failure, update the link to the target's current slug -- or, when the
link should survive heading edits, pin the target with an explicit anchor,
the way `docs/cli/sim.md` does: `- <a id="my-anchor"></a>**Bold lead.** ...`.
