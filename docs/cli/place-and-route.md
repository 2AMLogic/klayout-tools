# `klt place-and-route`

Place and route a gate-level netlist (`klt synthesize`'s own `netlist_path`
output) against a resolved standard-cell LEF/liberty deck via OpenROAD's
native Tcl API, stage by stage — Phase 4 of
[Epic #391](https://github.com/2AMLogic/klayout-tools/issues/391) ("adopt the
digital engine class — Yosys + OpenROAD — RTL→GDS as a first-class `klt`
flow").

```
klt place-and-route <request> [--pdk VARIANT] [--pdk-root ROOT] [--backend local|batch] [--wait-for-capacity SECONDS] [--from-def DEF [--gds GDS] | --eco ECO] [--format text|json]
```

This is the build phase carried by two accepted Phase 1 documents — read
them first; where this document and the code disagree with either, this
document (and the code) win:

- [`docs/design/openroad-invocation-survey.md`](../design/openroad-invocation-survey.md)
  (#397) — the invocation shape (`openroad -no_init -exit script.tcl`,
  wrapping OpenROAD's native Tcl API stage-by-stage rather than
  OpenROAD-flow-scripts' (ORFS) Makefile), the three supported floorplan
  methods, and the DEF→GDS merge approach (`def2stream.py`'s plain-`pya`
  -function structure, ported in-process onto `klayout.db`).
- [`docs/design/digital-flow-contracts-spike.md`](../design/digital-flow-contracts-spike.md)
  section 5 (#399) — the request/response JSON contract, the `target_stage`
  partial-completion design, and the exit-code table this command
  implements.

Like `klt synthesize`/`klt lvs`/`klt sim`, `klt place-and-route` takes a
**request document**, not positional file args.

- `<request>` — a path to a request JSON file. Relative paths inside the
  request (`netlist`, `floorplan.def_path`) resolve against the **request
  file's own directory**.
- `--pdk` — PDK variant to resolve (e.g. `sky130A`); overrides `$PDK`.
  Optional — omit to use `find_pdk()`'s own default search order.
- `--pdk-root` — explicit PDK install root; overrides `$PDK_ROOT` and the
  search order.
- `--backend` — where a `pdk.rebuild_corners` request's units run:
  `local` or `batch` (the Spot batch fleet). See "Backend selection".
- `--wait-for-capacity SECONDS` — with a `batch` backend, wait up to SECONDS
  (≥ 0) for fleet capacity when a launch is refused (`batch_no_capacity` /
  `batch_concurrency_cap`) instead of failing at once. Overrides the request's
  `batch.capacity_wait_s`. See "Capacity wait".
- `--from-def <DEF>` — run *only* the DEF→GDS merge on an existing routed
  DEF (no OpenROAD stage). See
  [Merging a committed routed DEF (`--from-def`)](#merging-a-committed-routed-def---from-def-issue-7721).
- `--gds <GDS>` — with `--from-def`: the committed GDS the routed DEF is
  asserted to describe, compared instance-by-instance so the response can
  serve as T1 item 11's PDN evidence for that GDS. See
  [T1 item-11 evidence from a committed routed DEF](#t1-item-11-evidence-from-a-committed-routed-def---gds-issue-11569).
- `--erc-spec <SPEC>` — with `--from-def --gds`: the `klt erc` supply spec of
  that GDS, used to record which supply each power strap is on. Item 11
  requires it.
- `--eco <ECO>` — apply a caller-listed edit set to an already-routed ODB or
  DEF incrementally and measure the repaired design (issue #11364). See
  [Incremental post-route repair (`--eco`)](#incremental-post-route-repair---eco-issue-11364).
- `--format` — `text` (default, a human-readable summary) or `json`.

## Engine

`request.engine` is a data field, not a code path (contract spike section
2) — `"openroad"` is the only value implemented today; an unsupported value
is an application error (exit 1). OpenROAD is invoked as a **subprocess**
(`openroad -no_init -exit -metrics <file>.json <script>.tcl`), once per
stage — there is no Python binding for OpenROAD. Requires an `openroad`
binary on `$PATH`; a missing binary is a clear, actionable error (exit 1),
never a traceback.

## Installing OpenROAD

There is no `apt`/`brew`/`pip` package for `openroad` — the only broadly
available, reproducible distribution today is the official `openroad/orfs`
Docker image (it bundles the full OpenROAD-flow-scripts (ORFS) tree, not a
documented standalone CLI install target). This section names one concrete,
copy-pasteable path to get a plain `openroad` binary onto `$PATH`.

### Docker: extract the binary onto `$PATH`

```
docker pull --platform linux/amd64 openroad/orfs:latest
```

This is the same image
[`docs/design/openroad-invocation-survey.md`](../design/openroad-invocation-survey.md)'s
own "Environment limitation" section already pulls for exactly this reason,
and the container every "verified live against a real `openroad/orfs`
container" provenance note elsewhere in this file cites. The binary is not
on the image's own `$PATH` under the short name `openroad` — as of this
image's `latest` tag digest
`sha256:0586b21f8cd1ef743f94ed85b48e4985cde7a4c90087cb5c9a7b78c8dde19903`
(OpenROAD `26Q3-1278-g4421880472`, checked live 2026-08-17), it lives at
`/OpenROAD-flow-scripts/tools/install/OpenROAD/bin/openroad`. Both the
digest and that path are a snapshot, not a stable API — they can drift when
upstream restructures the image, so re-locate the binary yourself if the
recipe below stops working:

```
docker run --rm --platform linux/amd64 openroad/orfs:latest \
  bash -lc "find / -iname openroad -type f"
```

The simplest way to get a plain `openroad` on the **host's** `$PATH` is a
one-line wrapper script that runs the container per invocation. Keep the
three container-lifetime pieces below intact (`--cidfile`, the `trap`
handlers, and the backgrounded client instead of `exec`): `klt
place-and-route` stages can run for hours, and if the `klt` process is
killed while one runs, a wrapper without them leaks the container — the
docker client dies with `klt` but OpenROAD keeps routing to completion and
writes `*.def`/`*.odb`/`*_route_drc.rpt` into your repository hours later,
with no `klt` process and no `invocation.json` to attribute them to
(issue #5726). `exec docker run` cannot host the trap — `exec` replaces the
shell with the docker client, so no handler survives to run — which is why
the client is backgrounded and `wait`ed instead:

```bash
cat > /usr/local/bin/openroad <<'WRAPPER'
#!/usr/bin/env bash
set -euo pipefail
CID_DIR=
if [[ -n "${KLT_OPENROAD_CIDFILE:-}" && -n "${KLT_OPENROAD_INVOCATION_ID:-}" ]]; then
    CID_FILE="$KLT_OPENROAD_CIDFILE"
    OWNER="$KLT_OPENROAD_INVOCATION_ID"
else
    CID_DIR="$(mktemp -d "${TMPDIR:-/tmp}/klt-openroad-cid.XXXXXXXXXXXX")"
    CID_FILE="$CID_DIR/container.cid"
    OWNER="${CID_DIR##*/}"
fi
CLIENT_PID=
FINISHED=0
cleanup() {
    if [[ "$FINISHED" == 0 ]]; then
        CID="$(head -c 65 "$CID_FILE" 2>/dev/null || true)"
        if [[ "$CID" =~ ^[0-9a-f]{64}$ ]]; then
            # Verify the immutable label before stopping this invocation's container.
            (
                recorded=$(docker container inspect --format '{{ index .Config.Labels "org.klayout-tools.openroad-invocation" }}' "$CID" 2>/dev/null) &&
                    [[ "$recorded" == "$OWNER" ]] && docker kill "$CID"
            ) >/dev/null 2>&1 &
        fi
        if [[ -n "$CLIENT_PID" ]]; then
            kill "$CLIENT_PID" >/dev/null 2>&1 || true
        fi
    fi
    if [[ -n "$CID_DIR" ]]; then
        rm -f "$CID_FILE"
        rmdir "$CID_DIR" 2>/dev/null || true
    fi
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM
trap 'exit 129' HUP
docker run --rm -i \
  --platform linux/amd64 \
  --label "org.klayout-tools.openroad-invocation=$OWNER" \
  --cidfile "$CID_FILE" \
  -v "$PWD":"$PWD" -w "$PWD" \
  openroad/orfs:latest \
  /OpenROAD-flow-scripts/tools/install/OpenROAD/bin/openroad "$@" 0<&0 &
CLIENT_PID=$!
STATUS=0
wait "$CLIENT_PID" || STATUS=$?
FINISHED=1
exit "$STATUS"
WRAPPER
chmod +x /usr/local/bin/openroad
```

Docker writes the container ID to the invocation’s dedicated cidfile. On interruption, the wrapper checks the container’s invocation label with Docker before stopping it. The driver signals only the engine’s process group and performs the same ownership check during fallback cleanup. SIGKILL bypasses signal handlers. The running snapshot and its adjacent `container.cid` identify a surviving writer. Regenerate older installed wrappers to enable the ownership record.

`-v "$PWD":"$PWD" -w "$PWD"` mounts and enters the caller's current
directory inside the container **at the identical path** — `klt
place-and-route` generates a Tcl script and writes every stage's `-metrics
<file>.json`/ODB checkpoint/DEF/GDS artifact to an absolute host path, so
the container must resolve that same absolute path, not a relocated mount
point.

Verified live (2026-08-17): with this wrapper first on `$PATH`, `openroad
-version` reports `26Q3-1278-g4421880472` — the exact version cited above,
confirming the wrapper actually reaches the in-container binary rather than
silently no-oping.

Depending on your Docker setup you may need to adjust the `docker run`
invocation itself — e.g. `sudo docker run ...` if your user isn't in the
`docker` group. Docker Desktop's `linux/amd64` emulation on a non-x86_64
host (e.g. Apple Silicon) works but is slower, per the survey's own
"Environment limitation" section, which hit the identical constraint.

**Gotcha: this bare wrapper mounts only `$PWD` — not the PDK, and not the
klt cache root.** `klt
place-and-route` resolves the PDK's LEF/tech-LEF/liberty files on the
**host** and bakes those absolute paths straight into the generated Tcl
(`read_liberty <path>`, `read_lef <path>`) — a container `openroad` can only
open a path its wrapper explicitly bind-mounted. Export `PDK_ROOT`
explicitly before using a container wrapper (`klt pdk find --format json |
jq -r .root` reports the exact path if you are not sure which root `klt`
resolved) — a PDK discovered through a search root (`~/.volare`, ciel,
open_pdks) instead of an explicitly-set `$PDK_ROOT` will not be visible
inside the container, and every stage fails on its first `read_liberty`
with an opaque `cannot read file <path>` that names the file but says
nothing about the real cause (issue #1868). `klt place-and-route` itself
now recognizes this exact failure shape — a path `openroad` reports it
cannot read that this process can itself still read — and appends a hint
about mount coverage rather than passing the raw Tcl error through
unexplained. **Rule (issue #4191, extended by #5626):** a working container
wrapper mounts `$PWD`, `$PDK_ROOT`, `$TMPDIR` (plus `/tmp` itself whenever
`$TMPDIR` is set to something else — issue #5878) **and the klt cache root**,
so every input the request references (netlist, macro LEF,
`--abstract-cell-lef`, and the merged `.lib` a list-form `liberty` descriptor
produces) must live under one of those — or, for the wrapper the installer
writes since issue #10205, be among the input files `klt` hands it (next paragraph).
When the unreadable path is outside the invocation directory, the hint names
that path and says to run `klt place-and-route` from a common ancestor of the
request and its inputs —
except when the path is under the klt cache root, where that advice is
unachievable; the hint then names the cache root and the fixes below.
[`scripts/install-openroad-docker.sh`](../../scripts/install-openroad-docker.sh)'s
wrapper (below) already automates this fallback; only the bare snippet
above needs it spelled out manually.

**Request-supplied inputs outside `$PWD` are mounted by the installer's
wrapper (issue #10205).** The rule above also covers a file the request
itself names. `klt place-and-route` resolves `macros[].lef` and
`macros[].lib` relative to the request file and writes their absolute paths
into the Tcl, so with `cd work/route && klt place-and-route request.json` a
macro LEF in `../views/` was readable by `klt` and absent from the
container, and the first stage failed with `[ERROR ORD-0001] <path> does not
exist.` — true inside the container, false on the host. The wrapper
[`scripts/install-openroad-docker.sh`](../../scripts/install-openroad-docker.sh)
writes now mounts each uncovered input **file** read-only at its absolute
path. For example, `../views/blk.lef` adds a bind for `blk.lef` when run
from `work/route`. From `work`, the file is already under the read-write
`$PWD` mount. An input directly in `$HOME` or a system directory adds only
that file. If a file or one of its ancestor directories is a symlink, the
wrapper can bind the file at each uncovered path along the link chain.

`klt` lists the files named by the generated Tcl's `read_lef`, `read_liberty`,
`read_verilog`, `read_def` and `read_spef` commands. This includes the
selected corner's macro Liberty and the scalar or per-corner `klt sta` SPEF.
It also lists the `include_file` fragments of each `read_liberty` file,
resolved from the directory `klt` runs in, as the engine resolves them.
The wrapper reads these paths from `KLT_OPENROAD_INPUT_FILES`, one absolute
path per line, with literal `%` encoded as `%25` and newlines as `%0A`.
Direct wrapper callers can use the same format. Rename an uncovered file
whose path contains a CRLF pair before using it with Docker. Files under a fixed mount
retain its access mode. The wrapper skips missing files and directories.
Native OpenROAD reads the same Tcl paths directly. The DEF→GDS merge reads
`macros[].gds` on the host, and `read_db` uses the writable output directory.
Outputs — the stage
scripts, checkpoints, metrics, DEF and GDS under `.klt/place-and-route/`
or `outputs.dir` — are still written by the container and must stay under
`$PWD` or `$TMPDIR`.

**Workaround for a launcher generated before that change.** It ignores
`KLT_OPENROAD_INPUT_FILES`, so run `klt place-and-route` from a common
ancestor of the request and its inputs — `cd work && klt place-and-route
route/request.json` brings the sibling files under `$PWD` — or regenerate
the wrapper with `scripts/install-openroad-docker.sh`. Files under another
mounted root (`$PDK_ROOT`, `$TMPDIR`, `/tmp`, the klt cache root) were
already visible from any directory. The bare wrapper snippet above does not
read the variable either.

**A symlinked `$TMPDIR` is mounted at its resolved path too (issue #12430).**
When `$TMPDIR` is a symlink, or reaches its directory through one, the
installer's wrapper mounts that writable directory twice: at the path
`$TMPDIR` gives and at its physical path. A file in it then opens by either
name — `$TMPDIR/probe.tcl` or `$(realpath "$TMPDIR")/probe.tcl` — without
being listed in `KLT_OPENROAD_INPUT_FILES`, and a listed file under the
physical path keeps the directory's write access instead of getting a
read-only bind of its own. Only the directory itself is added, never its
parent, and `HOME` in the container stays the `$TMPDIR` the caller set. A
`$TMPDIR` with no symlink in it, or an unset one, gets the same mounts as
before. A physical path that contains a `:` is not mounted, because
`docker run -v` cannot express it: the link name still works, and a file named
by its physical path must be listed in `KLT_OPENROAD_INPUT_FILES`. A launcher generated before this change mounts the link name only:
pass paths under `$TMPDIR` as given rather than resolved, or regenerate it.

**The klt cache root must be mounted (issue #5626).** When a descriptor's
`liberty` entry is a *list* of `.lib` files (see [`pdk.md`](pdk.md) § "4.
Descriptor-declared tree"), `klt` merges them into one content-addressed
file under the klt cache root — `$KLT_CACHE_DIR` itself when set, else
`${XDG_CACHE_HOME:-$HOME/.cache}/klt` — and embeds that absolute path in
the generated Tcl. A containerized `openroad` can only read it if the
wrapper bind-mounts that path at the identical location (`:ro` is enough;
`klt` writes the merged file host-side before ever invoking `openroad`).
[`scripts/install-openroad-docker.sh`](../../scripts/install-openroad-docker.sh)'s
wrapper does this: it resolves the cache root exactly as `klt` does,
`mkdir -p`s it as the caller before `docker run` (so Docker never plants a
root-owned directory there, issue #3151), mounts it read-only, and skips
the mount when it would duplicate `$PWD`, `$PDK_ROOT` or `$TMPDIR` (a
duplicate mount point is a hard `docker run` error). **A wrapper generated
before this change must be re-generated** — re-run
`scripts/install-openroad-docker.sh` to upgrade it in place — or point
`KLT_CACHE_DIR` at a directory the wrapper already mounts, e.g.
`KLT_CACHE_DIR=$TMPDIR/klt-cache`.

### From source

No from-source build recipe is documented here yet. This is a real parity
gap against [`klt synthesize`'s CI story](synthesize.md), which installs a
pinned, checksum-verified Yosys via `scripts/install-yosys.sh` rather than
depending on Docker at all — OpenROAD's own build (CMake plus a large
C++ dependency tree: OpenSTA, OpenDB, TritonRoute, and more) has not been
pinned and verified for this repo, so there is no equivalent
`scripts/install-openroad.sh` today.

### CI

[`.github/workflows/place-and-route-smoke.yml`](../../.github/workflows/place-and-route-smoke.yml)
(issue #1328, Epic #700 Phase 4) provisions `openroad` and runs the full
synth→place-and-route→GDS→`klt lvs`→`klt drc` pipeline on the `gcd`/`mult8`
corpus designs. It installs `openroad` via
[`scripts/install-openroad-docker.sh`](../../scripts/install-openroad-docker.sh)
— the Docker recipe above, scripted: pulls the pinned `openroad/orfs` image
digest (`ORFS_IMAGE_DIGEST` in that script, deliberately **not** the moving
`:latest` tag the bare snippet above uses — issue #2465) and writes a wrapper
onto `$PATH` that shells out to that same digest per invocation, additionally
mounting `$PDK_ROOT` (read-only, at the identical host path) alongside
`$PWD` — see that script's own header comment for why the bare `-v
"$PWD":"$PWD"`-only recipe above is not sufficient once a real PDK is
involved. When `$PDK_ROOT` is unset at invocation time, the generated
wrapper falls back to `klt pdk find --format json | jq -r .root` so the
mount always matches whatever root `klt place-and-route` itself resolves,
rather than mounting nothing (issue #1868 — see the "Gotcha" note above).
It fetches a full open_pdks-layout sky130A PDK via the pinned
`ciel enable --pdk-family sky130 -l sky130_fd_pr -l sky130_fd_sc_hd f6eeac7dad085ffcc829ccfd721f7b4ce39edcf7`
(matching `scripts/aws/build-remote-sim-ami.sh`'s own pin) — the full
LEF/tech-LEF/liberty tree this command's PDK resolution needs, not the
liberty-only subset `.github/workflows/ci.yml`'s `test` job already caches
for `klt synthesize`'s worked example. The pipeline itself runs through
[`scripts/place-and-route-smoke.sh`](../../scripts/place-and-route-smoke.sh),
which parses `klt lvs`'s `status`/`error_count` and `klt drc`'s
`status`/`violation_count` JSON fields directly (not merely each process's
exit code) — see that script's header comment for the LVS self-compare
methodology it uses and why it does not (yet) compare against this
command's own `verilog_path` as-built netlist (see "As-built netlist" above
for that gap).

This is a `workflow_dispatch`-only job, not part of `ci.yml`'s PR-gating
`test` job: the Docker pull plus full PDK fetch are multiple GB of one-time
cost on a cache miss, judged too heavy to run on every PR. Trigger it
manually (Actions tab, or `gh workflow run place-and-route-smoke.yml`)
whenever `klt place-and-route`/`klt lvs`/`klt drc`/`klt extract`/`klt
synthesize` change, or before a release. Scoped to `gcd`/`mult8` only — the
only two designs with a committed, reviewed fixture-regeneration recipe
(`tests/corpus/place_and_route/regenerate.sh`); there is no committed
`modexp` fixture, and real `modexp`/fleet-canary validation is tracked
separately (issue #1329).

## Live verification

All three supported standard-cell libraries have now been driven through
this command end to end against a real `openroad` binary and a real PDK
install. None of the runs is PR-gating, and only one of the three has a CI
equivalent at all: the sky130 pipeline is reproducible on demand via the
`workflow_dispatch`-only `place-and-route-smoke.yml` job (see "CI" above),
which provisions `openroad` and fetches a real sky130A install; the
gf180mcu and IHP sg13g2 runs are not reproducible in CI, since that
workflow fetches sky130A only. Each is recorded here so a reader can tell
which claims rest on a live tool run and which rest on stubbed tests.

### `sky130_fd_sc_hd` (issue #425)

`openroad/orfs` Docker image against a real volare-fetched `sky130A`
install: the GCD worked example, floorplan through a full detailed route
with 0 routing DRC violations, followed by a real DEF→GDS merge producing a
valid GDS. Automated as
`tests/test_place_and_route.py::test_integration_real_openroad_gcd_worked_example`,
which is skipped unless both halves of the toolchain are present.

<!-- loom:live-11291 begin -->
### Density-frontier search (`utilization_search`, issue #11291)

Run 2026-12-26 with `openroad 26Q3-1510-g6cb3f2b704` on the host `PATH` against
a real `sky130A` install under `$PDK_ROOT`. The fixture is the Sky130 GCD
worked example above, synthesized once with `klt synthesize`
(`sky130_fd_sc_hd`, 347 mapped cells) and held fixed across every run.
**Clock and corners:** `constraints.clock_period_ns: 10.0` on `clk`,
`pdk.corner: "tt_025C_1v80"`, `pdk.sweep_corners: ["tt_025C_1v80",
"ss_100C_1v60", "ff_n40C_1v95"]`, `seed: 1`, `floorplan.aspect_ratio: 1.0`.
The worked example's own 1.1 ns target is far from closing at the slowest
shipped corner (`ss_n40C_1v28` reads −22 ns there), so a 10 ns period and
the three-corner sweep above were chosen as a setting GCD genuinely closes;
the gates were left at their defaults (zero violations and overflow, 0 ns
setup and hold). Each trial is one full floorplan→route flow plus the corner
sweep, 60–170 s each, run serially.

**Baseline.** The same request at `utilization_pct: 38` with no
`utilization_search` measures core **8257.92 µm²**, die
9275.62 µm², realized utilization 39.24%,
worst setup slack 2.78 ns, worst hold slack
0.32 ns, 0 route DRC, 0 global-route overflow —
and **1 max-capacitance violation**. Under the
default gates the baseline itself does not pass.

**Search `[35, 85]`, `step_pct: 2`** (26 grid points, `tolerance_pct` default,
no budget). Requested and realized utilization are kept apart; the last two
count columns are the corner-swept design-rule verdicts.

| Requested % | Core µm² | Die µm² | Realized % | Setup ns | Hold ns | Route DRC | GRT overflow | Max trans. | Max cap. | Verdict |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| 35 | 9108.74 | 10037.00 | 35.34 | 2.84 | 0.31 | 0 | 0 | 0 | 0 | **pass** |
| 37 | 8593.24 | 9516.00 | 37.74 | 2.71 | 0.30 | 0 | 0 | 0 | 1 | fail (`max_capacitance`) |
| 39 | 8134.05 | 9047.81 | 40.21 | 2.82 | 0.30 | 0 | 0 | 16 | 2 | fail (`max_transition`, `max_capacitance`) |
| 41 | 7687.37 | 8624.84 | 42.04 | 2.72 | 0.31 | 0 | 0 | 16 | 2 | fail (`max_transition`, `max_capacitance`) |
| 43 | 7291.99 | 8241.01 | 44.44 | 2.75 | 0.32 | 0 | 0 | 0 | 1 | fail (`max_capacitance`) |
| 45 | 6869.09 | 7890.77 | 46.89 | 2.84 | 0.31 | 0 | 0 | 0 | 0 | **pass** |
| 47 | 6718.94 | 7569.87 | 47.95 | 2.93 | 0.31 | 0 | 0 | 0 | 0 | **pass** |
| 49 | 6386.12 | 7274.38 | 50.37 | 2.88 | 0.31 | 0 | 0 | 16 | 1 | fail (`max_transition`, `max_capacitance`) |
| 51 | 6240.99 | 7002.34 | 51.64 | 2.88 | 0.31 | 0 | 0 | 0 | 1 | fail (`max_capacitance`) |
| 53 | 5920.68 | 6751.09 | 54.42 | 2.82 | 0.31 | 0 | 0 | 0 | 0 | **pass** |
| 55 | 5607.88 | 6517.33 | 57.94 | 2.83 | 0.31 | 0 | 0 | 0 | 0 | **pass** |
| 57 | 5506.53 | 6299.60 | 58.53 | 2.81 | 0.30 | 0 | 0 | 0 | 1 | fail (`max_capacitance`) |
| 59 | 5204.99 | 6097.27 | 61.97 | 2.78 | 0.32 | 0 | 0 | 0 | 1 | fail (`max_capacitance`) |
| 61 | 5107.40 | 5907.46 | 63.01 | 2.58 | 0.31 | 0 | 0 | 0 | 0 | **pass** |
| 63 | 5042.34 | 5728.98 | 64.44 | 2.70 | 0.32 | 0 | 0 | 0 | 0 | **pass** |
| 65 | 4754.56 | 5562.18 | 68.39 | 2.74 | 0.30 | 0 | 0 | 1 | 1 | fail (`max_transition`, `max_capacitance`) |
| 67 | 4692.00 | 5405.19 | 68.75 | 2.75 | 0.31 | 0 | 0 | 0 | 0 | **pass** |
| 69 | 4444.26 | 5256.98 | 72.33 | 2.88 | 0.31 | 0 | 0 | 18 | 1 | fail (`max_transition`, `max_capacitance`) |
| 71 | 4384.20 | 5117.26 | 73.49 | 2.83 | 0.32 | 0 | 0 | 0 | 0 | **pass** |
| 73 | 4324.15 | 4984.36 | 75.17 | 2.76 | 0.32 | 0 | 0 | 0 | 0 | **pass** |
| 75 | 4086.42 | 4858.79 | 78.81 | 2.88 | 0.31 | 0 | 0 | 18 | 1 | fail (`max_transition`, `max_capacitance`) |
| 77 | 4028.86 | 4740.32 | 80.56 | 2.80 | 0.32 | 0 | 0 | 0 | 0 | **pass** |
| 79 | 3971.31 | 4626.72 | 81.10 | 2.84 | 0.32 | 0 | 0 | 0 | 0 | **pass** |
| 81 | 3743.59 | 4519.20 | 86.80 | 2.79 | 0.32 | 0 | 0 | 0 | 0 | **pass** |
| 83 | 3716.06 | 4416.93 | 86.57 | 2.72 | 0.32 | 0 | 0 | 16 | 1 | fail (`max_transition`, `max_capacitance`) |
| 85 | 3661.01 | 4319.12 | 88.52 | 2.69 | 0.32 | 0 | 0 | 0 | 0 | **pass** |

The search report records `26` trials evaluated, `0` skipped, `outcome: "winner"`, and the winning aspect ratio's frontier at **85%** (`at_bound: true`), stopped `grid_exhausted`. The overall winner is `ar0_u85`: requested 85%, realized 88.52%, core **3661.01 µm²**, die 4319.12 µm² — a core **55.7% smaller** than the 38% baseline's 8257.92 µm², at a requested density 47 points above it. Its next denser grid point reads `out_of_bounds`. `def_path`, `gds_path` and `verilog_path` resolve under `search_out/` beside `density_search.json`, and the trials remain under `search_out/trials/`.
<!-- loom:live-11291 end -->

### `gf180mcu_fd_sc_mcu9t5v0` (issues #637, #1331)

Run 2026-08-22 with `openroad 26Q3-1080-gab6fd26351` (from
`openroad/orfs:latest` via the wrapper recipe above) against a real volare
`gf180mcuC` install (`open_pdks
c6d73a35f524070e85faff4a6a9eef49553ebc2b`), on the same GCD worked example —
`klt synthesize` → `klt place-and-route`, floorplan through a full detailed
route. Automated as
`tests/test_place_and_route.py::test_integration_real_openroad_gcd_worked_example_gf180mcu`;
that test **passed**, not skipped, in this environment.

**Routing result** (from the run's own `-metrics` dump): `route__drc_errors:
0`, `flow__errors__count: 0`, `antenna__violating__nets: 0`,
`antenna__violating__pins: 0`, 350 standard-cell instances over 382 nets on a
186.045 um square die, and a valid merged GDS. This closes issue #637's "one
real synthesized gf180mcu netlist reaches a routed GDS end-to-end" claim with
an actual tool run rather than corrected configuration data alone.

> **Superseded revision (historical, `c6d73a3`).** Re-qualified 2026-10-29 under open_pdks `f6eeac7dad085ffcc829ccfd721f7b4ce39edcf7` (ciel 2.6.1), issue #3420:
> `test_integration_real_openroad_gcd_worked_example_gf180mcu` re-run against
> the `~/.ciel` `gf180mcuD` tree with the local `openroad` and **passed**
> (not skipped). The routing metrics above were not re-recorded. The
> sky130 met1 minimum-area margin cited further below (issue #2139
> reproducer, `c6d73a35`) was **not** re-run: it needs that specific
> OpenROAD build and the 48-stage reproducer, and remains a c6d73a3
> measurement.

Two things that run surfaced, both of which a stubbed test could not have
caught:

**1. gf180mcu needs a 5LM variant — asset presence is not enough.** A stock
volare/open_pdks gf180mcu install ships four sibling variants that differ
**only** in metal-stack depth — `gf180mcuA` is 3LM (`Metal1`..`Metal3`),
`gf180mcuB` 4LM, `gf180mcuC`/`gf180mcuD` 5LM — and all four ship a complete
`gf180mcu_fd_sc_mcu9t5v0` liberty/LEF/GDS set. This command's gf180mcu
signal-routing range is `Metal2-Metal5` (`_ROUTING_LAYER_RANGE`, tabulated
under "Stage granularity and invocation shape" below) and the worked
example's IO layers are `Metal3`/`Metal4`, so a 3LM variant dies in
the `place` stage with `[ERROR PPL-0051] Layer Metal4 not found.` — verified
directly against `gf180mcuA`. Pin `--pdk gf180mcuC` (or `gf180mcuD`) rather
than letting variant discovery pick the alphabetically-first install.

**2. A DRC-clean gf180mcu result requires `request.power` — which the
DEF→GDS merge guard rejected at the time of this run (since fixed by
#1342).** The routed GDS produced *without* `request.power` is not
DRC-clean: `klt drc --deck gf180mcu` reports **19 `nwell.space.1`
violations**, every one an identical 0.260 um horizontal nwell
gap — i.e. unfilled standard-cell row gaps, exactly the consequence the
"Power delivery" section below already documents for omitting power
delivery. Re-running the same design **with** `request.power` (gf180's own
ORFS `pdn_grid_strategy_9t_6M.cfg` strap geometry, so `tapcell` +
`pdngen` + `filler_placement` all run) routes just as cleanly
(`route__drc_errors: 0`, 0 antenna violations, 697 filler and 88
endcap/filltie instances placed) and **is `klt drc --deck gf180mcu` clean, 0
violations** — but at the time of this run `klt place-and-route` raised
instead of writing that GDS, because the DEF→GDS merge's DIEAREA
bounding-box guard rejected it. gf180mcu standard cells deliberately draw
geometry outside their LEF abutment box (every cell by 0.43/0.45 um;
`gf180mcu_fd_sc_mcu9t5v0__endcap` by 2.93 um on its left), so a
`tapcell`-placed endcap at the core edge pushed the merged bbox past DIEAREA
even though every placement was strictly inside it. That was issue #1335,
**since fixed on `main` by #1342** — the guard's tolerance is now the merged
cell library's own measured GDS-vs-LEF abutment-box overhang, described under
"DEF→GDS merge" below. The 0-violation DRC number above was obtained *at run
time* by re-running the merge with only that guard's own documented skip path
taken; it now reproduces with no manual bypass.

**LVS was not verified, and cannot be today.** `klt lvs` compares SPICE
netlists, and nothing in `klt` converts this command's own as-built
`verilog_path` into the matching SPICE reference (see "As-built netlist
(`verilog_path`)" below and `docs/cli/extract.md`'s deferred-capability
note). There is no
failing LVS run to report — there is no available code path to run. Tracked
in **#1336**.

### `sg13g2_stdcell` (issue #1784)

Run 2026-09-14 with `openroad 26Q3-1278-g4421880472` (from
`openroad/orfs:latest` via the wrapper recipe above) against a real fetched
IHP-Open-PDK v0.3.0 install (`--pdk ihp-sg13g2`), on the same GCD worked
example — `klt synthesize` → `klt place-and-route`, floorplan through a full
detailed route, `seed: 1`, nominal corner `typ_1p20V_25C`, `site:
"CoreSite"`, `io.layer_h`/`layer_v` `Metal3`/`Metal2`. Automated as
`tests/test_place_and_route.py::test_integration_real_openroad_gcd_worked_example_sg13g2`,
gated by its own `_find_real_ihp_pnr_variant()` (IHP ships no `techlef/`
subdirectory at all, so the sky130A/gf180mcu pair's shared
`_find_real_pnr_variant()` probe cannot see a real ihp-sg13g2 install); like
the other two, skipped rather than failed when either `openroad` or the PDK
install is absent, and — same as gf180mcu — has no CI equivalent, since
`place-and-route-smoke.yml` provisions sky130A only.

**Routing result**: `status: "ok"`, `stage_reached: "route"`,
`route_drc_violation_count: 0`, `antenna_violation_count: 0`,
`setup_violation_count`/`hold_violation_count` both `0`, 389 placed
components over 418 nets on a 17392.3 µm² die (14455.3 µm² core, 42.95%
utilization), 13383 µm routed wirelength, and a valid merged GDS at the
response's own `gds_path`.

This is what makes the tables below live-verified rather than
config-derived: each value reaches the real tool run verbatim —
`clock_tree_synthesis -root_buf sg13g2_buf_16` (`_CTS_BUFFER_CELLS`),
`set_routing_layers -signal Metal2-TopMetal2` (`_ROUTING_LAYER_RANGE`), and
`repair_antennas sg13g2_antennanp` (`_ANTENNA_DIODE_CELLS`) all appear in
the generated Tcl of the run above.

Two scope notes specific to this platform:

- **The run above omitted `request.power`** — at the time it was made, a
  PDN run against this library raised. That is no longer true; see the
  `request.power` run recorded immediately below.
- **The merged GDS was not DRC-checked in this run.** The `request.power`
  run below measured it and root-caused the resulting findings (issue
  #2444); after that fix the routed GDS is `klt drc --deck sg13g2` clean.

#### `request.power` on `sg13g2_stdcell` (issue #2441)

Run 2026-09-24 with the same `openroad 26Q3-1278-g4421880472` and the same
real fetched IHP-Open-PDK v0.3.0 install, on the same GCD worked example and
the same floorplan/IO/constraint settings as the run above — the only
difference being a `request.power` block built from IHP's own LibreLane
`libs.tech/librelane/config.tcl` PDN geometry (see "Power delivery" below
for the config citation):

```jsonc
"power": {
  "power_net": "VDD",
  "ground_net": "VSS",
  "straps": [
    { "layer": "Metal1",    "width_um": 0.44, "pitch_um":  7.56, "offset_um": 0,    "followpins": true },
    { "layer": "TopMetal1", "width_um": 2.2,  "pitch_um": 75.6,  "offset_um": 13.6, "spacing_um": 4.0 },
    { "layer": "TopMetal2", "width_um": 2.2,  "pitch_um": 75.6,  "offset_um": 13.6, "spacing_um": 4.0 }
  ]
}
```

(`PDN_RAIL_WIDTH 0.44` comes from `sg13g2_stdcell/config.tcl`; the rail's
`pitch_um` is this repo's own derivation — 2× the 3.78 µm `CoreSite` row
height, i.e. one VDD/VSS rail pair — since `-followpins` takes its placement
from the rows themselves. `PDN_CORE_RING_*` has no `request.power` field;
core rings are a documented v1 exclusion.)

**Result**: `status: "ok"`, `stage_reached: "route"`,
`route_drc_violation_count: 0`, `antenna_violation_count: 0`,
`setup_violation_count`/`hold_violation_count` both `0`, 13372 µm routed
wirelength on the same 17392.3 µm² die, and a valid merged GDS. The
response's `power` block reports `pdn: true`, `global_connect: true`,
`tapcell_master: null`, `endcap_master: null`, `filler_masters:
["sg13g2_fill_1", "sg13g2_fill_2"]`, and `placed` (read back from the routed
DEF) reports 2732 components — **0 tapcells, 0 endcaps**, 2343 fillers — with
`VDD`/`VSS` `SPECIALNETS` each carrying 16 followpin segments, 168 stripe
segments and 164 vias over `Metal1`, `Metal2`, `Metal3`, `Metal4`, `Metal5`,
`TopMetal1`, `TopMetal2`.

Automated as
`tests/test_place_and_route.py::test_integration_real_openroad_power_pdn_sg13g2`,
behind the same `_find_real_ihp_pnr_variant()` gate as the no-power test
above. Its request reproduces this manual run's own floorplan/IO/constraint
values verbatim (including `core_margin_um: 4.0`, where
`test_integration_real_openroad_gcd_worked_example_sg13g2` uses `2.0`), so
`power` is the only variable between the measured numbers here and the
test's own assertions.

Three things this run settled that the config alone could not:

1. **`add_pdn_connect -layers {Metal1 TopMetal1}` across a non-adjacent
   pair works.** The generated Tcl asks `pdngen` to bridge the `Metal1`
   followpin rail to the `TopMetal1` strap directly, spanning
   `Metal2`–`Metal5`; OpenROAD built the full via stack (the seven stripe
   layers above are the evidence) rather than rejecting the pairing.
2. **No core ring is needed for a clean route on this library.** The two
   straps plus the rail routed with `route__drc_errors: 0` without one.
3. **This macro-free design needed no row cut.** `filler_placement`
   closed every row gap (2343 instances) and the second `global_connect`
   wired them, with no well-tie step ahead of it.

**`klt drc --deck sg13g2` over the merged GDS: root-caused and fixed
(issue #2444).** The first measurement of both GDS files above reported
2482 violations without `request.power` and 3181 with it, while OpenROAD's
own route DRC said `0`:

| | without `request.power` | with `request.power` |
|---|---|---|
| `metal2.width.1` | 2464 | 3126 |
| `metal1.space.1` | 18 | 19 |
| `metal1.enclosing.via1.1` | 0 | 36 |
| **total** | **2482** | **3181** |

**None of the three groups was a deck defect or a real geometry problem.**
The `sg13g2` deck's `M1.b`/`M2.a`/`V1.c` transcriptions match IHP's own
`beol/5_16_metal1.drc`, `5_17_metaln.drc` and `5_19_via1.drc` line for line,
and the IHP tech LEF's Via1/Via2 pads are all >= 0.20 um wide. The defect
was in this repo's DEF->GDS merge: `_resolve_layer_map` (now `pdk.resolve_klayout_layer_map`) looked for
`libs.tech/klayout/tech/<variant>.map`, and for IHP the variant is
`ihp-sg13g2` while the shipped map is `sg13g2.map` (named after the process).
It found nothing (`layer_map: {"path": null, "resolution": "none"}`), so
KLayout's LEF/DEF reader fell back to sequential default layer numbers for
every OpenROAD-generated via cell. Inspecting `VIA_Via2_YX` in the old GDS
showed the 0.19 x 0.19 um Via2 *cut* on `10/0` (the deck's Metal2), the
Metal2 pad on `9/0` and Metal3 on `11/0`; `VIA_Via1_YY` put the Via1 cut on
`8/0` (Metal1). The "0.19 um Metal2 pad" findings were the via cuts. The
`metal1.space.1` and `metal1.enclosing.via1.1` groups are consistent with the
same cause (cut/pad shapes on mis-numbered layers next to the standard cells'
real Metal1), and both went to 0 with the map fix alone; the per-shape
mechanism for those two was inferred from the 0 re-measurement, not
separately inspected. The fix teaches `resolve_klayout_layer_map` (in `pdk.py`, formerly one copy in
`place_and_route.py`, `lef_abstract.py` and `extract_abstract.py`) to strip an `ihp-` prefix when
looking for the family-level map file, so IHP's `sg13g2.map` is used
(`resolution: "family"`).

Re-measured 2026-10-06 (`openroad 26Q3-1510-g6cb3f2b704`, IHP-Open-PDK v0.3.0,
same GCD request, same floorplan, with and without the `request.power`
block above), `klt drc --deck sg13g2` over each freshly merged GDS:

| | without `request.power` | with `request.power` |
|---|---|---|
| `metal2.width.1` | 0 (was 2464) | 0 (was 3126) |
| `metal1.space.1` | 0 (was 18) | 0 (was 19) |
| `metal1.enclosing.via1.1` | 0 (was 0) | 0 (was 36) |
| **total** | **0** (was 2482) | **0** (was 3181) |

`sg13g2_stdcell` therefore now has a measured 0-violation `klt drc` pass
on the routed GDS, matching `gf180mcu_fd_sc_mcu9t5v0` above. The new
measurement is a manual run (not automated): the PDK was a sparse checkout of
IHP-Open-PDK v0.3.0 and `--pdk-root` pointed at it. The `request.power`
`Metal1` followpin geometry needs no different width/via strategy on this
platform.

#### Straps that reach the die boundary (issue #9946)

Run 2026-12-16 with OpenROAD `26Q3-1510-g6cb3f2b704` and the same install,
on the same GCD worked example with every signal port an edge pin and
`straps[].extend_to_boundary` on the `TopMetal1`/`TopMetal2` straps: with
the opt-in both supply nets' `TopMetal2` stripes run the die's full width
and their `TopMetal1` stripes its full height (`( 0 102960 ) ( 127725
102960 )`, `( 99720 0 ) ( 99720 127725 )`), `route_drc_violation_count: 0`,
`klt drc --deck sg13g2` clean, and a 2 × 2 assembly of four abutted copies
grades `power_connectivity.status: "match"` under `klt lvs`. The request,
the comparison against the same run without the opt-in, and the commands
are under "Reaching the die boundary" in "Power delivery" below.

### `sg13cmos5l_stdcell` (issue #11310)

IHP-Open-PDK's CMOS5L derivative (`ihp-sg13cmos5l`, the CMOS-only 5-metal
SG13G2 sibling: `Metal1`..`Metal4` + `TopMetal1`, no `Metal5`/`TopMetal2`)
ships a `sg13cmos5l_stdcell` library whose LibreLane platform config mirrors
`sg13g2_stdcell`'s field for field, so it now carries the same built-in
tables and its own `"sg13cmos5l"` PDN preset. Every value was read from
IHP-Open-PDK **v.0.4.0** (release `266cbed6`, 2026-11-19, the first release
carrying `ihp-sg13cmos5l/`): `libs.tech/librelane/config.tcl`,
`libs.tech/librelane/sg13cmos5l_stdcell/config.tcl`,
`libs.ref/sg13cmos5l_stdcell/lef/sg13cmos5l_stdcell.lef` and
`lef/sg13cmos5l_tech.lef`.

| Table | Value | Source |
| --- | --- | --- |
| `_POWER_PIN_PATTERNS` | `^VDD$` power, `^VSS$` ground (both primary) | `SCL_POWER_PINS "VDD"` / `SCL_GROUND_PINS "VSS"`; all 84 LEF macros carry only `VDD` (`USE POWER`) / `VSS` (`USE GROUND`) |
| `_NO_TAPCELL_LIBRARIES` | listed (no `tapcell` line) | `sg13cmos5l_stdcell/config.tcl`: *"There are no endcap and welltie cells in ihp-sg13cmos5l"*; `FP_TAPCELL_DIST 0`; no tap/endcap-shaped `MACRO` in the LEF |
| `_FILLER_CELLS` | `sg13cmos5l_decap_4`, `sg13cmos5l_decap_8`, `sg13cmos5l_fill_1`, `sg13cmos5l_fill_2` | `DECAP_CELLS "sg13cmos5l_decap_*"` (the LEF declares `_4` and `_8`) and `FILL_CELLS "sg13cmos5l_fill_1 sg13cmos5l_fill_2"`; LibreLane 3.0.0's `scripts/openroad/fill.tcl` passes both to one `filler_placement` call |
| `_CTS_BUFFER_CELLS` | `sg13cmos5l_buf_16` | `CTS_ROOT_BUFFER "sg13cmos5l_buf_16"`; `MACRO sg13cmos5l_buf_16` in the LEF |
| `_ANTENNA_DIODE_CELLS` | `sg13cmos5l_antennanp`, pin `A` | `DIODE_CELL "sg13cmos5l_antennanp/A"`; the LEF's only `CLASS CORE ANTENNACELL` macro |
| `_ROUTING_LAYER_RANGE` | `Metal2-TopMetal1` | `RT_MIN_LAYER "Metal2"` / `RT_MAX_LAYER "TopMetal1"` |
| `_ROUTING_LAYER_STACK` | `Metal1`..`Metal4`, `TopMetal1` | `sg13cmos5l_tech.lef`: five `TYPE ROUTING` layers; its header states `# Removed: Via4, Metal5, TopVia2, TopMetal2` |
| `_EXTRACT_DECK_FOR_CELL_LIBRARY` | `sg13cmos5l` | the curated `sg13cmos5l` deck family |

Like `sg13g2_stdcell`, it gets no `_ROW_RAIL_STRAP` entry: the signal range
starts on `Metal2`, one layer above the `Metal1` row rail, so the router
never shares a layer with the rail (issue #1442).

**Live verification (2026-12-27).** `openroad 26Q3-1510-g6cb3f2b704` against
a sparse fetch of IHP-Open-PDK v.0.4.0 (`--pdk-root` at a tree holding
`ihp-sg13cmos5l/`), on a hand-mapped 35-cell `sg13cmos5l_stdcell` block
(8 registered and/xor/or bits plus a reduction-or, 27 ports, no constants —
`tests/test_place_and_route_sg13cmos5l_live.py::_probe_netlist`),
`"power": {"preset": "sg13cmos5l"}` and **no** `request.library` block,
`site: "CoreSite"`, `io.layer_h`/`layer_v` `Metal3`/`Metal2`, `seed: 1`,
10 ns clock, `utilization_pct: 38`, `core_margin_um: 4.0`:

- `status: "ok"`, `stage_reached: "route"`, `route_drc_violation_count: 0`,
  `antenna_violation_count: 0`, `warnings: []`, 126 placed components over
  a 2656.4 µm² die (1633.0 µm² core), 1268 µm routed wirelength, and the
  merged GDS resolving `sg13cmos5l.map` (`layer_map.resolution: "family"`).
- `power.placed.status: "complete"`, `missing: []`: **0 tapcells, 0
  endcaps**, 88 fillers (47 `decap_8`, 15 `decap_4`, 13 `fill_2`, 13
  `fill_1`), and `VDD`/`VSS` `SPECIALNETS` each carrying
  followpin segments on `Metal1`, stripes and vias spanning `Metal1`,
  `Metal2`, `Metal3`, `Metal4`, `TopMetal1` -- the non-adjacent
  `add_pdn_connect -layers {Metal1 Metal4}` built the full via stack, as
  it does for `"sg13g2"`.
- `klt drc --deck sg13cmos5l` over the merged GDS: `status: "clean"`,
  `violation_count: 0` -- 39 rules checked, including `metal4.*`,
  `topvia1.*` and `topmetal1.*` on the PDN strap layers.
- `klt lvs`: `status: "match"`, `error_count: 0`, comparing
  `klt extract --abstract-cells 'sg13cmos5l_*' --abstract-cell-lef
  <sg13cmos5l_stdcell.lef> --def-net-names` against the run's own
  `verilog_path` as `reference.form: "gate-level-verilog"` with
  `"library": "sg13cmos5l_stdcell"` (the two decap and two filler masters
  pruned as power-only, 27 top-level pins anchored).

The run reported `timing_status: "unconstrained"` because this fixture has
no register-to-register path and states no IO delays; its clock reaches all
8 registers (`clock_roots: [{port: "clk", clocked_registers: 8}]`,
`unclocked_registers: 0`). Automated as
`tests/test_place_and_route_sg13cmos5l_live.py::test_integration_real_openroad_preset_pdn_sg13cmos5l`,
behind the same `_find_real_ihp_pnr_variant()` gate as `sg13g2_stdcell`
(skipped, never failed, without both halves of the toolchain).

### Hard macro with `post_route_spef` (issue #9312)

Run 2026-12-07 with OpenROAD `26Q3-1510-g6cb3f2b704` (the pinned
`openroad/orfs` image via the wrapper recipe above) against a real sky130A
install (`--pdk sky130A`), on a hand-mapped `top`: 120 `sky130_fd_sc_hd`
instances (`dfrtp_1`, `buf_1`, `inv_1`, `conb_1`) around one
`sky130_sram_1kbyte_1rw1r_32x256_8` declared in `request.macros` with its
`lef`, `gds` and `lib` — explicit 700 × 560 µm die, `halo: 3`, 20 ns clock,
no `request.power`, `post_route_spef: true`, `post_route_sdf: true`. A
manual run on a shared host, not automated.

**Routing result**: `status: "ok"`, `stage_reached: "route"`; floorplan
through route about 30 s, the 17-corner sweep about 30 s, the DEF→GDS merge
about 10 s.

**The SPEF pass**: the extraction took **44 min** with the macro abstracted
— its 161-cell hierarchy (137,724 shapes in its own cell definitions)
contributed none of the 920 recognised devices, and the merged GDS also
carries about 17,000 filler instances — then the OpenSTA session about 2 s.
`spef_sta.design_nets_annotated` 157 / 157, `annotation_complete: true`; the
SPEF has 155 `*D_NET` blocks and 89 `*I u_sram:<pin>` `*CONN` entries, and
the SDF 250 `INTERCONNECT` entries, 89 of them to `u_sram.<pin>`. No flat
baseline was run for this design; the 44 minutes is why the pass's runtime
is tracked separately in #9324. The `post-route-sta-live` lane runs a small
version of the same shape (one macro, one inverter, two top-level ports;
`tests/test_place_and_route_spef_macro_extraction.py`) and asserts the SDF's
`INTERCONNECT` endpoints: the top-level port and both macro pins appear in
the three driver-to-load connections. The run also showed two things #9312
does not change: the session read no `macros[].lib`, so `u_sram` had no `CELL`
block in the SDF — this run predates the fix in #9322, which has the step-2
session read every `macros[].lib` ("Post-route SPEF STA" below) — and the
by-product SPICE black box binds about 15 of the macro's pins to synthesized
nets because the pass's `run_extract` call carries no PDK layer map (#9323).

**Standard cells abstracted too (issue #9324).** Re-run 2026-12-07 on the
same shape — a fresh hand-mapped `top` of 120 `sky130_fd_sc_hd` instances
(`dfrtp_1`, `buf_1`, `inv_1`, `conb_1`; 213 after CTS and repair) around
the same SRAM, 19,374 fillers, the same die, halo, clock and (absent)
`request.power` — on one shared 16-vCPU host under a load average of 6–15
from other work, as one single-threaded process (98% of a core, 580 MB peak
RSS). The pass's own extraction call (`--parasitics --spef --def-net-names`
with `declared_pins` and `def_net_connections`, plus `progress=True` for
the stage timings) ran twice back to back on the same merged GDS:

| `--abstract-cells` | `l2n_extract_netlist` | `parasitics_compute` | wall-clock | devices |
|---|---|---|---|---|
| the macro only (before #9324) | 22.8 s | 1690.4 s | **1782.8 s** | 1794 |
| the macro and all 437 `MACRO`s of the cell LEF | 28.1 s | 1675.8 s | **1800.4 s** | 0 |

(A second abstracted run on the same host took 1636.9 s: run-to-run noise
under that load is about ±10%.)

Abstracting the standard cells does **not** make the pass quicker on this
design. Device recognition over the flat standard cells and fillers costs
about 20 s; `parasitics_compute` — 95% of the run before, 93% after — is
where the time goes, and it is nested inside the `device_extraction`
progress label, which is why the stall reads as sitting in
`device_extraction`. The 44 min above and the 1,431 s in #9312's report
were each measured once on other hosts; the same-host pair above is the
comparison to rely on. What that stage worked on, with the cells
abstracted: 655 nets (262 the DEF knows and 393 unlabelled `$N` nets of
kept metal that an abstracted cell's pin landed on, which the SPEF omits)
and a dead-metal census of 153,092 clusters over 474,722 routing-stack
shapes — the SRAM's kept interior metal and the fillers' local-interconnect
dots (233,099 clusters / 575,093 shapes with the cells flat). The remaining
cost was tracked in #9372.

**The two lookups windowed (issue #9372, PR #9491; measured live
2026-12-21).** `_fragment_port_groups_um` and `_fragment_port_points_um` now
intersect each fragment with only the polygons whose bounding box touches
its own. On the Spot fleet, over one regenerated stand-in for this shape
(120 `sky130_fd_sc_hd` cells around the same SRAM; 261 after CTS and repair,
16,649 fillers, OpenROAD `26Q4-1310-g98c6045c72`), with two wheels that
differ in that one module and nothing else, the pass's own `run_extract`
call measured `parasitics_compute` at **1,849.9 s** with the change reversed
and **388.6 s** with it (4.76x; a second run on another instance, 4.67x) —
same routed DEF, same merged GDS, byte-identical SPEF body and parasitics
report. The whole call went from 2,004 s to 534 s, so the pass now spends
about 9 min in its extraction, 73% of it still in `parasitics_compute`. The
record is `docs/design/sky130-sram-spef-live-run.md`; the driver is
`scripts/sky130_sram_spef_live_bench.py`.

The SPEF and STA side, with the standard cells abstracted: 262 `*D_NET`
blocks under the same 262 net names as before, with identical `*CONN`
entries on 260 of them; `VPWR` and `VGND` gain their `*I` entries (86
same-named rail-island blocks become one block each). A design net's lumped
capacitance drops by a median of 1%, by up to 23% on 14 of the 260 nets,
because a cell's poly gate and diffusion are no longer part of its pin's
net.
`spef_sta`: a 2 s session, `design_nets_annotated` 248 / 248,
`annotation_complete: true` (both before and after), `worst_slack_ns`
9.46486 against 9.46296 flat (ideal clocks, before #10681), `nets_annotated`/`nets_total` 262 / 655; the
SDF has 361 `INTERCONNECT` entries (89 with a `u_sram.<pin>` endpoint),
unchanged. The `post-route-sta-live` lane asserts the same on the small
fixture with its inverter abstracted from the real library LEF.

## Stage granularity and invocation shape

The contract names exactly four stages, in execution order:
`"floorplan"` → `"place"` → `"cts"` → `"route"`. `klt place-and-route` runs
**one OpenROAD process per stage requested**, chained via `write_db`/
`read_db` ODB checkpoints between invocations — every stage's generated Tcl
script re-issues `read_liberty`/`create_clock` (OpenSTA's linked-library/SDC
state is not carried across a process boundary by `write_db`/`read_db`).
This is what makes `target_stage` a simple "how many processes to run"
decision, and what gives each `stages[]` entry its own clean
`-metrics <file>.json` snapshot. A request whose macro signal pins sit on a
footprint edge runs one more process after `floorplan`, for
`macro_pin_gaps`.

`-metrics <file>.json` is the primary structured-output channel — confirmed
working end-to-end for issue #425's own worked example (a real
`openroad/orfs` container run against a real volare-fetched `sky130A`
install): it captures a flat JSON object of every named metric a stage's own
commands populated. The one exception: OpenROAD has no `*_metric` proc for
setup/hold timing-*violation counts* (only the scalar WNS/TNS) — those are
recovered by counting `"(VIOLATED)"` lines in
`report_check_types -violators -format end`'s own stdout, the documented
fallback.

The `"place"` stage's `global_placement` call runs with `-routability_driven
-timing_driven` (issue #745, P&R survey §3.1 Priority 1) — both are OpenROAD
`gpl` module flags, not a new dependency or code path. `-timing_driven`
requires a linked `create_clock`, which is already in effect by this point in
every non-floorplan stage script. `timing_driven_placement: false` drops the
flag and keeps `-routability_driven` (see
[Turning off timing-driven placement and repair](#turning-off-timing-driven-placement-and-repair)).

During `place` and `cts`, OpenROAD can exit zero even when `detailed_placement`
reports unresolved violations. If it emits `DPL-0701`, `klt` exits 1 before
committing that stage or starting the next. With `--format json`, the
single-corner error on stderr identifies the stage in `error.stage` and gives
the legalizer's integer count in `error.placement.remaining_violation_count`.
The invocation record in `error.message` points to the retained OpenROAD logs.
When the tap-cell gap pre-flight (issue #10883) flagged the request, the same
error also carries its advisory as `error.tap_gap_risk` (issue #11402); see
"Masters wider than the tap-cell gap".
`DPL-0700` is a progress warning. The stage can still succeed if recovery
places the remaining cells.

If repair inserts cells too wide for the available row sites, put the
offending wide cells in `library.dont_use`. Keep the patterns narrow so
repair can use other buffers. When the floorplan has room to spread cells,
try lowering `placement_density`.

The `"route"` stage runs `repair_antennas <diode_cell>` (with `-ratio_margin
<m>` when `antenna_repair_ratio_margin` is set, issue #11366) immediately after
`detailed_route`, followed by a second `detailed_route` pass (issue #759, P&R
survey §2.7/§3.3 Priority 3) — inserting a diode instance on a violating net
changes that net's own routing, so this mirrors ORFS's own
`flow/scripts/detail_route.tcl`, which re-runs `detailed_route` right after
`repair_antennas` to route/legalize each newly inserted diode. `check_antennas`
then reports the post-repair violation count (`antenna_violation_count`)
before `write_def`, and writes the per-pin detail behind it (see "Which pins
violate" below). The stage also writes `<top>_route.guide`, its as-built
global-route guides (issue #11364): a DEF carries no guides, and this is the
file `--eco` reads back with a routed DEF. Each `detailed_route` pass keeps a
checkpoint ODB as soon as it returns, so a failing reroute leaves the earlier
passes on disk (issue #11979; see
[Checkpoints inside the route stage](#checkpoints-inside-the-route-stage-issue-11979)).

## Resuming an interrupted run (`--resume`, issue #4411)

A `route` stage on a large block can run for hours; if the `klt` process dies
afterwards (host tool replaced, OOM, kill), the stage ODBs are on disk but a
plain re-invocation starts again from `floorplan` — and, with `outputs.dir`
set, is refused because the directory is populated. `--resume` picks the run
up instead:

```
klt place-and-route request.json --resume
```

After each stage finishes, the flow writes `<top>_<stage>.commit.json` next to
the checkpoint, holding the stage's `stages[]` entry, its LEF rule scan and `engine_logs`, the
artifacts it produced (`<top>_<stage>.odb`, `<top>_<stage>_metrics.json`, plus
`<top>.def` and `<top>.v` for `route`) and an **input hash**. On `--resume`,
each stage in order is skipped iff its record has the current schema, its input hash matches,
and every listed artifact is still on disk. The first stage that fails the
check — and every stage after it — runs normally. If every stage up to
`target_stage` is reusable, only the DEF→GDS merge (and any `post_route_spef`
pass) and response assembly run. The first resume after upgrading from a
version without a committed LEF rule scan reruns the stages once. Later
resumes can reuse the new checkpoints and their recorded scans.

The input hash covers the previous stage's hash (so a change invalidates all
later stages), the request document except `target_stage`, `threads`,
`stage_timeout_s`, `pin_audit_timeout_s`, `fail_on_skipped_lef_rule`, the
`post_route_spef` pass's own keys (`post_route_spef`, `post_route_spef_engine`,
`post_route_spef_rules`, `post_route_sdf`,
`post_route_sdf_time_unit`, `post_route_sdf_preset_clear_arcs`) and the two
antenna-repair keys (`max_antenna_repair_iterations`,
`antenna_repair_ratio_margin`; issue #11979 -- no stage before `route` reads
them, and the `route` stage's own script names them, so that stage's record
still follows them), the stage's generated Tcl script text, and the content
hashes of the netlist, tech/cell LEF, liberty, and any macro LEF/liberty.
A liberty file's hash also covers the files it reads through `include_file`.
For the `floorplan` stage of a
`def`-method floorplan it also covers the DEF at `floorplan.def_path`
(issue #10279): the request and the Tcl name only its pathname, so without
the content hash a DEF edited in place kept the old floorplan and every
stage after it. A stage killed mid-run has no record
(it is written last, and any stale one is deleted before the stage re-runs),
so a partial `.odb` is never reused. A reused stage retains the thread count
that produced it. See [OpenROAD threads](#openroad-threads).

**Hazard: a killed stage may still have a live writer.** The "never reused"
guarantee is about reading a stage's artifacts; it does not cover *writing*
into the directory. `klt` cannot always prevent the OpenROAD container from
outliving the `klt` process that started it — an uncatchable SIGKILL to
`klt` defeats the wrapper's own cleanup handler, and a wrapper installed
before the container-lifetime fix (issue #5726) has no handler at all. The
per-invocation record is written when the stage **launches**, not only when
it completes: a stage's `openroad-logs/<id>/invocation.json` whose
`"outcome"` is still `"running"` (and whose `container_id` names a
container) means the stage's output files may still be growing. `--resume`
re-runs such a stage while the orphan writes the **same filenames
concurrently**, and nothing in the resume machinery detects that race.
Before resuming after a kill, check the newest
`openroad-logs/*/invocation.json` under the output directory: a non-final
`outcome` with a `container_id` identifies the live writer, and
`docker kill <id>` reaps it precisely.

* `--resume` lifts the populated-`outputs.dir` refusal (like `--rerun`). On an
  empty or missing directory it behaves as a normal run.
* Without `--resume`, behaviour is unchanged (the refusal stands) and the
  response has no `resume` field.
* The response gains an optional `resume` object, present only under
  `--resume`: `{"resumed_stages": ["floorplan", "place", ...]}` (empty when
  nothing was reusable), plus `route_checkpoint: <pass>` when the run gave
  `--route-checkpoint <pass>` (issue #11979). All other fields have the same shape and, for
  reused stages, the same values as an uninterrupted run (`engine_logs`
  entries of reused stages are the recorded ones).
* Refused with a clear error (exit 1): `--resume` together with
  `pdk.rebuild_corners` (each corner re-runs in full; resume is not applied
  per corner), and `--resume` together with `--check`.
* A changed [`dont_touch`](#protecting-instances-and-nets-dont_touch-issue-11745)
  (names added, removed or the field dropped) re-runs every stage from
  `floorplan`: it is part of the input hash, so a checkpoint's do-not-touch
  flags are never carried into a request that asks for different ones.
* A [failure in a post-route step](#failures-after-the-route-stage-issue-9493)
  leaves every stage commit in place: `--resume` re-enters at the DEF→GDS
  merge without re-routing (`resume.resumed_stages` lists every stage).
* A run killed inside a merge pass or a later step leaves
  `<top>_post_route_progress.json` naming it: see [Passes, progress lines and the record
  file](#passes-progress-lines-and-the-record-file-issue-10927). `--resume`
  re-enters at the merge.
* Inside the `route` stage, each completed `detailed_route` pass is a
  checkpoint of its own, and `--resume --route-checkpoint <pass>` finishes the
  stage from one: see [Checkpoints inside the route stage](#checkpoints-inside-the-route-stage-issue-11979)
  below. Out of scope: resuming inside any other stage, and the `--backend batch` path.

### Checkpoints inside the route stage (issue #11979)

The `route` stage runs `global_route`, the initial `detailed_route` and each
`repair_antennas`/reroute pair in one OpenROAD script, and writes its DEF,
netlist and ODB only at the end. A reroute that does not converge, or a run
`stage_timeout_s` stops, therefore used to discard a completed initial route
-- reported at 0 violations after about 35 minutes, with the only way out a
rerun from the CTS checkpoint with `max_antenna_repair_iterations: 0`.

Now every `detailed_route` pass of the stage keeps a checkpoint as soon as it
returns, before the next `repair_antennas` or `detailed_route` starts --
with `max_antenna_repair_iterations: 0` too:

| File | Meaning |
| --- | --- |
| `<top>_route_pass_<i>.odb` | The design as pass `i` left it: placement, global-route guides and the detailed wiring. No fillers, none of the end-of-stage reports. `<top>_route_drc.rpt`'s pass is the last one. |
| `<top>_route_pass_<i>_drc.rpt` | That pass's `detailed_route -output_drc` report (`<top>_route_drc.rpt` for the last pass), so its distinct violation count is on disk with it. |
| `<top>_route_checkpoints.json` | The record: `schema` `klt.place_and_route.route_checkpoints/1`, the `input_hash` the checkpoints are bound to, a `status` (`running` until the engine returned, then `complete` or `failed`) and `checkpoints[]`, the completed passes in order. |

The script writes each checkpoint through `<top>_route_pass_<i>.odb.tmp` and
renames it into place, so a file at the final name is complete and an
interrupted write is only ever the `.tmp`. The engine's `write_db`/`read_db`
carry the global-route guides and the routing (ORFS's own `detail_route.tcl`
loads a routed-by-global-routing ODB through `read_db` in a separate process
before `detailed_route` and `repair_antennas`), which the live tests below
confirm. Each checkpoint costs one `write_db` of the design and the disk for
one ODB; the per-pass files stay after a successful run. A route launch
deletes an earlier run's `*_route_pass_*` files and record first, so a rerun
never reports a checkpoint it did not write -- the `KLT_RETRY_BLOCKED_GCELL`
detour retry, which runs the whole route script again, included: the script's
own per-pass `file delete -force` clears the first attempt's. A checkpoint
never counts as a completed `route` stage: no `<top>_route.commit.json`,
`def_path` or `odb_path` points at one unless the finishing steps ran.

**Where they are reported.** On success the `route` entry of `stages[]`
carries `route_checkpoints` (also printed by `--format text`), replayed by a
`--resume` that reuses the stage:

```json
"route_checkpoints": [
  {"pass_index": 0, "odb_path": "/abs/.klt/place-and-route/top_route_pass_0.odb",
   "drc_report_path": "/abs/.klt/place-and-route/top_route_pass_0_drc.rpt",
   "drc_violation_count": 0},
  {"pass_index": 1, "odb_path": "/abs/.klt/place-and-route/top_route_pass_1.odb",
   "drc_report_path": "/abs/.klt/place-and-route/top_route_drc.rpt",
   "drc_violation_count": null}
]
```

| `route_checkpoints[]` field | Type | Meaning |
| --- | --- | --- |
| `pass_index` | integer | The `detailed_route` pass: `0` the initial route, `1..` each antenna-repair reroute. |
| `odb_path` | string | The checkpoint ODB. |
| `drc_report_path` | string | That pass's `detailed_route -output_drc` report. |
| `drc_violation_count` | integer \| null | Distinct violations in that report, counted as `route_drc_violation_count` is; `null` when it is unreadable. |

The stage entry of a run whose route stage failed carries nothing (the run
has no report); the error does. A route stage that exits nonzero, or is
stopped by `stage_timeout_s`, adds `error.route_checkpoints` to the envelope
with the same entries and ends `error.message` with a `--` clause naming
each:

```
... -- completed detailed_route checkpoint(s) on disk: pass 0 (0 DRC violations) /abs/.klt/place-and-route/top_route_pass_0.odb; finish the route stage from one without repeating the earlier passes: klt place-and-route <request> --resume --route-checkpoint <pass>
```

A route failure with no completed pass adds `error.route_checkpoints: []` and
no clause, so the message is unchanged. After a `SIGKILL` nothing is written
by `klt`: the record still says `running`, and each `<top>_route_pass_<i>.odb`
on disk is a completed pass (a `.odb.tmp` beside it is a write that was
interrupted). The [retained log](#retained-openroad-logs) carries a flushed
`KLT_ROUTE_CHECKPOINT pass=<i> <path>` line per checkpoint. With
`--backend batch` the per-pass files reach `outputs/` with the stage
directory on a failure or at the job ceiling, as the other partial artifacts
do (issue #11572).

**Resuming from a checkpoint.** `--route-checkpoint <pass>` with `--resume`
finishes the `route` stage from pass `<pass>`'s checkpoint instead of routing
again:

```
klt place-and-route request.json --resume --route-checkpoint 0
```

The session reads the checkpoint with `read_db` in place of the CTS ODB: no
`global_route`, no row-rail redraw, no `detailed_route` up to `<pass>`. The
route checks the loaded design before its next repair. Any necessary repair
passes and every finishing step -- guides, the antenna
report, the unrouted-net count, filler placement, the metrics, `write_def`,
`write_verilog`, the stage ODB -- run as before, the stage commits like any
other (`resume.resumed_stages` lists the reused stages;
`resume.route_checkpoint` is `<pass>`), and the DEF→GDS merge follows. With
`max_antenna_repair_iterations: 0` in the request and `--route-checkpoint 0`
no `detailed_route` runs at all: the checkpoint's own report becomes
`<top>_route_drc.rpt`, and `route_drc_violation_count` reads it. The reporter's
case is exactly that -- a clean initial route, a repair reroute that cannot
converge -- without the 35-minute reroute.

The record's `input_hash` must equal the current one, or the checkpoint is
refused (exit 1) before anything runs: the binding is the previous stage's
hash, the request without the keys the stage records already leave out (so
editing `max_antenna_repair_iterations` or `antenna_repair_ratio_margin` keeps
the earlier stage records *and* the checkpoint usable: a checkpoint after
pass `i` does not depend on how many repair passes follow it or on their
margin) and the input files' content hashes. A changed netlist, LEF, liberty,
floorplan or seed refuses it. Also refused: a pass the request does not have
(`--route-checkpoint 1` with `max_antenna_repair_iterations: 0`), no record
on disk, and a record whose pass never completed (no `.odb`). A resumed run
keeps only the pass it stands on: the other passes' files are deleted, and
later checkpoints appear only for reroutes that actually ran.

A resumed stage reports less of `congestion`, honestly: `global_route` did
not run in the session, so `congestion.global_route` (and the overflow
regions) are `null` with the usual `null_reasons`, and `congestion.detailed_route`
-- the *first* pass's series -- is `null` too rather than mislabelling a
later pass's; the interrupted run's retained log holds both. `warnings` says
so. The candidates block for the next repair measures the loaded checkpoint.
If no new detailed route runs, its wirelength and iteration counters are
unmeasured in this session.

Refused: `--route-checkpoint` without `--resume`, with `--check`, `--from-def`
or `--eco`, with a `target_stage` short of `route`, a negative pass, and with
`--backend batch` (the job runs without the earlier run's directory).

**Live verification** (OpenROAD `26Q3-1510-g6cb3f2b704`, sky130A, the
[antenna-repair fixture](#antenna-repair-candidate-nets-and-a-failing-pass-issue-10015)
of issue #10015: the initial route is clean and `repair_antennas` fails on
`GRT-0232`). The failed run's `error.route_checkpoints` names pass 0 at 0
violations; the request with `max_antenna_repair_iterations: 0` then finishes
from that checkpoint with no `detailed_route` -- `status: "ok"`,
`route_drc_violation_count: 0`, `antenna_violation_count: 1`, fillers placed,
GDS written. With a 1 um macro `halo` (the repair succeeds), a stage resumed
from pass 0 runs `repair_antennas` and its reroute on the checkpoint and ends
with the full run's `route_drc_violation_count` and `antenna_violation_count`.

### Skipping the `post_route_spef` pass on resume (issue #11401)

The `post_route_spef` pass — the extraction and its own timing session —
runs after the stage loop and has no checkpoint of its own. When it fails or
is killed (an external wall-clock limit, say), every stage record is already
on disk. To get the rest of the report without it, take the pass out of the
request and resume:

```
klt place-and-route request.json --resume    # post_route_spef removed or false
```

Every stage is reused (`resume.resumed_stages` lists them all), nothing is
re-routed, no extraction runs, and the report is the complete report with
`spef_sta: null` — the same report a run that never asked for the pass
produces. Take `post_route_sdf`, `post_route_sdf_time_unit` and
`post_route_sdf_preset_clear_arcs` out with it:
`post_route_sdf` without `post_route_spef` is a request error. The pass's
six keys are not part of the input hash, so the stage records survive in
both directions: putting the pass back and resuming again still re-runs no
stage, and only the merge and the pass run. Changing only
`post_route_spef_engine` or `post_route_spef_rules`, or the bytes of the rules
file, works the same way (issue #12654): a run stuck in the KLayout extraction
can be resumed with [OpenRCX](#extracting-with-openrcx-post_route_spef_engine-issue-12654)
instead, without routing again.

With [`macro_views`](#abstract-lef-and-timing-model-of-the-routed-block-macro_views-issue-11141),
the route checkpoint retains a timing model based on global-routing
parasitics. Resuming with the pass disabled publishes that model. Resuming
with the pass re-enabled writes the Liberty in the `read_spef` session. With
[boundary data constraints](#boundary-data-constraints-input-transition-driving-cell-output-load-issue-11785)
there is no such checkpoint model: every run writes the Liberty after the
stages, in a session of its own.

Before issue #11401 the three keys were hashed, so dropping the pass
re-ran every stage and deleted its record. On upgrade, a request that named
any of the three keys re-runs the stages once because the hash has changed.
If the old request named none of the keys, its records still match, except
for the `route` stage of a `macro_views` request. That stage re-runs once to
write the estimated model checkpoint.

## Merging a committed routed DEF (`--from-def`, issue #7721)

The merge-time repair family — `min_area_repair`, `via_pad_trim` (with its
`tip_check` and the nested `router_fill_scan`), `power_stack_repair`,
`m4_grid_repair` — runs
inside the DEF→GDS merge, so a plain `klt drc` re-grade of an old stream
never invokes it, and `--resume` reuses the merge only when the stage
`.odb` checkpoints and `*.commit.json` records are still on disk with
matching input hashes — artifacts a committed result set does not carry
alongside its GDS/DEF. Every evidence set committed before a repair
therefore stays red on every later pin, with no way to tell "the repairs
would clear this stream" from "they don't cover it".

`--from-def` closes that gap with a local, no-OpenROAD entry point:

```
klt place-and-route request.json --from-def <routed.def>
```

By default it resolves the tech/cell LEF, standard-cell GDS view and macro views from
the request exactly as a placement run does (`--pdk`/`--pdk-root` honored),
runs *only* the existing DEF→GDS merge — repairs included, byte-for-byte
the same code path — on the supplied routed DEF, and writes its GDS to
`<stage_root>/<hdl_toplevel>_from_def.gds` (`outputs.dir` honored). The
distinct `_from_def` name means a re-merge never overwrites the committed
`<hdl_toplevel>.gds` it is being compared against; a populated
`outputs.dir` is allowed (that is the whole point), and the caller's input
DEF is only ever read. No OpenROAD process is launched, no stage ODB or
commit record is read or written, and the output directory is taken under
the same advisory lock every cooperating `klt` writer holds. The merge's
[pass lines and record file](#passes-progress-lines-and-the-record-file-issue-10927)
are written here too; the record is
`<hdl_toplevel>_from_def_post_route_progress.json`.

**Request shape.** The same request document the original run took, with
only the fields the merge consumes required: `hdl_toplevel` and
`pdk.cell_library`. `netlist`, `floorplan` and `seed` may be omitted —
or left in from the original request, untouched and unread. A request
setting `post_route_spef` is refused by name: that pass needs the route
stage's own OpenSTA checkpoint, which only a placement run produces. So is
one setting `macro_views`: those views are written from the routed
database. `dont_touch` may be left in but is not read: the merge changes no
netlist, so neither its shape nor its names are checked here and nothing is
echoed.

**Using a caller-supplied cell library.** For a DEF routed against project
cells, add `external_cells` to the merge-only request. For example, save this
as `design/streamout.json`.

```json
{
  "hdl_toplevel": "top",
  "pdk": {"cell_library": "sky130_fd_sc_hd"},
  "external_cells": {
    "lef": "views/cells.lef",
    "gds": ["views/inverter.gds", "views/buffer.gds"]
  },
  "outputs": {"dir": "artifacts"}
}
```

```sh
klt place-and-route design/streamout.json --from-def route/top.def --pdk sky130A --format json
```

Here `pdk.cell_library` selects the PDK technology LEF. The selected
variant supplies the KLayout layer map, and `pdk.interconnect_corner`
selects the technology LEF corner (default `nom`). The cell LEF and all
standard-cell drawings come from `external_cells`. Paths in that object
are absolute or relative to the request directory (`design/` here).
The command-line DEF path is relative to the working directory. For this
example the merge writes `design/artifacts/top_from_def.gds`.

Each placed standard-cell master must have drawn geometry in exactly one
listed GDS file. Matching uses the cell name inside the file, including
hierarchical cells. Multiple masters can come from one file, and repeated
paths to that file count once. A missing drawing or two files drawing the
same placed master stop the merge before it writes the GDS. Existing hard
macros can still use `macros`. For power evidence, supply any known tap,
endcap or filler policy in `library`.

In the JSON response, `from_def.tech_lef`, `from_def.cell_lef`, and
`layer_map.path` identify the selected inputs. For external cells,
`from_def.cell_gds_files` lists the resolved GDS inputs, and
`from_def.master_gds` maps each drawn placed master to its source. For
example, if `inverter.gds` defines the placed cell `INV_X1`, its path is
the value of `from_def.master_gds.INV_X1`. The installed-library invocation
continues to report its single view in `from_def.cell_gds`.

**Response.** `status`, `hdl_toplevel`, `stage_reached` (`"merge"` — no
flow stage ran), `def_path` (the supplied DEF), `gds_path`, `gds_dbu_um`,
the `power` block measured from the DEF, and the merge's own report fields —
`layer_map`, `def_net_names`, `min_area_repair`, `via_pad_trim` (with
`tip_check.router_fill_scan`), `power_stack_repair`, `m4_grid_repair`,
`pin_conductor`, `gds_view_rounding` and `warnings` —
all in the same shape a route-stage run reports them. Check `warnings` for
[placed macros without a GDS view](#hard-macro-placement-requestmacros)
even when `tip_check` is clean. The additive
`from_def` block reports the actual merge inputs (`tech_lef`, `cell_lef`,
`cell_gds`, `macro_lefs`, `macro_gds`) together with the supplied DEF's
`def_content_hash`, so a consumer can pin which committed routing a report
graded, and — with `--gds` — its `gds` sub-block, the correspondence to the
committed GDS (next section). Routing, stage timing and ODB metrics are
absent: they exist only when a placement run produced them. The response is
a `place-and-route` envelope (`stage_reached` + `power`), so `klt signoff`
classifies it as that kind.

**Errors** (exit 1, existing checks): a missing `--from-def` file, an
unresolvable PDK/LEF pair, a missing standard-cell GDS view, or a DEF that
does not define the request's `hdl_toplevel` top cell. A DEF with an empty
statement — a stray `;` with no tokens before it since the previous `;`,
which the reference flow rejects — is refused before the merge with a
message naming the DEF and the line, and no GDS is written; `;` inside a
`#` comment or a `"…"` string does not count (issue #8289). `--from-def` is
mutually exclusive with `--check`, `--rerun`, `--resume` and `--backend`;
`--gds` requires `--from-def`, and refuses a missing file or the merge's own
output path. `--erc-spec` requires `--gds`, and refuses a missing or invalid
spec.

**Comparing the original and regenerated stream with the same deck** — the
post-hoc repair-validation workflow:

```
# original committed stream
klt drc --engine klayout --deck <deck> artifacts/gcd.gds --format json > old.json
# same routing, merged under the current pin's repair passes
klt place-and-route request.json --from-def artifacts/gcd.def
klt drc --engine klayout --deck <deck> artifacts/gcd_from_def.gds --format json > new.json
```

Success is running the current repair passes on the same routing and
reporting what they did (`min_area_repair`, `via_pad_trim.tip_check`,
`power_stack_repair`, `m4_grid_repair` in the response above) — an arbitrary
consumer design can still have violations afterwards. A pass reporting
`"repaired"` has repaired its own rule families, which is not the whole
deck: `m4_grid_repair.v3_landing_check` counts the V3 cuts that still fail
`V3.M4.AUX.2` on their M4 landing (issue #12601), and `--format text`
prints it under the `m4_grid_repair` line.

**A non-zero count is not by itself a regression.** On ASAP7 a re-merge can
leave `via_pad_trim.m1_v1_enclosures_remaining` and
`via_pad_trim.tip_check.violations` above zero with every repair run, i.e.
none of `min_area_repair`, `via_pad_trim`, `power_stack_repair` or
`m4_grid_repair` reporting `status: "skipped"`. The merge loops its landing,
enclosure and wire-tip passes until none makes progress, so the wire-tip
pass has already revisited the landings the enclosure pass refused for
spacing. What is still counted was refused by a guard or had no eligible
repair, and nothing later in the merge goes back to it. Read a non-zero
count in either family as a remainder to explain, not as evidence that a
repair regressed; the dated per-pin records and the guards that refuse an
edit are in [ASAP7: deck violations that remain after a successful
route](#asap7-deck-violations-that-remain-after-a-successful-route-issue-9122).
`tip_check` is a targeted measurement, not a deck run, so the packaged deck
on the `_from_def` GDS remains the verdict.

### T1 item-11 evidence from a committed routed DEF (`--gds`, issue #11569)

An RTL-flow digital block routed by a standalone OpenROAD script — not by
`klt place-and-route` — already has what T1 item 11 ("Power delivery
(structural)", [`design-evidence-tiers.md`](../design-evidence-tiers.md))
needs to see: a routed DEF carrying its PDN, the GDS merged from it, and —
once `klt erc` and `klt lvs` have run on that GDS — the supply-ERC and
gate-level LVS reports the item cites. What it lacked was the PDN citation:
item 11 read those facts only from a native `klt place-and-route` response's
`power` echo, which describes a run `klt` drove, so the only way to obtain
one was to re-route. `--from-def --gds` collects them from the artifacts
that already exist:

```
# the PDN facts, measured from the committed routing and tied to the committed GDS
klt place-and-route request.json --from-def artifacts/gcd.def --gds artifacts/gcd.gds \
    --erc-spec erc_supply_spec.json --format json > artifacts/gcd_pdn.json
# the two reports item 11 cites beside it, on that same GDS
klt erc artifacts/gcd.gds erc_supply_spec.json --format json > artifacts/gcd_erc.json
klt lvs artifacts/gcd_lvs_request.json --format json > artifacts/gcd_lvs.json
```

`klt lvs` takes a request document. A gate-level one names the GDS as
`layout.file` and the routed Verilog as a `gate-level-verilog` reference
(its paths resolve against the request's directory; `pin_order_files` and
`abstract_cells` are described in [`lvs.md`](lvs.md)):

```json
{
  "layout": {"file": "gcd.gds", "deck": "sky130", "top": "gcd",
             "abstract_cells": ["sky130_fd_sc_hd__*"]},
  "reference": {"netlist": "golden.v", "top": "gcd", "form": "gate-level-verilog",
                "pin_order_files": ["sky130_fd_sc_hd.cdl"]},
  "options": {"supply_nets": ["VPWR", "VGND"]}
}
```

`klt erc` exits `4` where the PDK has no antenna-ratio table for the run; its
report still carries the connectivity verdict item 11 reads.

and the signoff manifest cites the response as item 11's `place-and-route`
part beside those two reports:

```json
{
  "block": "gcd",
  "kind": "digital",
  "evidence": {
    "11": ["artifacts/gcd_erc.json", "artifacts/gcd_lvs.json", "artifacts/gcd_pdn.json"]
  }
}
```

The merge writes its own `<top>_from_def.gds` without rerouting. It copies
each input once into a private temporary directory. The merge, power audit,
geometry checks and hashes use those copies. The response records the
original paths, so signoff can detect a later replacement.

**Required inputs.** The routed DEF (its `COMPONENTS` carry the library's
tap master when the library has one; its `SPECIALNETS`, the grid), the
committed GDS merged from it, and the request document of the original run —
or a trimmed one naming `hdl_toplevel` and `pdk.cell_library`, which is all
the merge needs. Two optional request fields scope the measurement, and are
the only `power`/`library` fields `--from-def` reads: `power.power_net` /
`power.ground_net` name the supplies to grade (defaulting to `VDD`/`VSS`
as a native run does; with no `power` block every `SPECIALNETS` entry is
graded, so a further special net that is not part of the grid must be
excluded by naming the supplies), and `library.tapcell` names the tap master
for a library outside the built-in tables
(`{"master": "<cell>", "distance_um": <n>}`), or is `null` for a library
documented tapless.

**The measured `power` block.** Not an echo of `request.power` — the
facts item 11 grades, counted from the DEF (`power.evidence: "def"`, the
same vocabulary as `power.placed.evidence`):

- `pdn` is `true` only when every graded supply net is in `SPECIALNETS` and
  carries a positive-width `STRIPE` run between distinct points and a PDN
  via. A one-point via attachment, repeated points or a rail-only DEF
  leaves `pdn` false when a supply has no other strap. Item 11 renders
  `no_pdn`.
- `tapcell_master` is the library's master only when the merge of the DEF
  places instances of it (an `UNPLACED` component record places none, and
  `placed.tapcells`/`endcaps`/`fillers` count the same instances), so a
  tap-less DEF on a tapped library names none and item 11
  renders `no_tapcell_master`; `tapless` is `true` only for a library
  documented tapless (`sg13g2_stdcell`, or `library.tapcell: null`).
- `straps[]` lists the stripe layers, in the DEF's own order; item 11
  requires each to be in the cited ERC spec's stackup, both by name and by the
  GDS layer/datatype the strap is drawn on
  (`from_def.gds.strap_gds_layers`).
- `power.placed` is the audit block every native run reports
  ("Measured power delivery" below). Its wiring statement counts can include
  via attachments. The `pdn` and `straps` fields use the actual runs.

**The `from_def.gds` correspondence.** The merge reads the DEF through
KLayout's LEF/DEF reader, so its top cell's instances are the DEF's
`COMPONENTS` as that reader placed them — orientation and LEF origin
included. `--gds` reduces that and the committed GDS's top cell (the cell
named `hdl_toplevel`, else the file's one top-level cell; reported as
`top_cell`) to multisets of `(master cell, orientation, magnification, position)`,
positions quantised to the coarser of the two files' dbu, each element of an
array reference counted, and via/DEF-fill cells skipped as routing.
A non-quarter-turn rotation or non-unit magnification gives a mismatch.
`def_instances`/`gds_instances` are the counts, and up to five `def_only` /
`gds_only` placements name what each side alone holds when they differ.

The comparison reads each special net separately. On every layer the DEF's
`SPECIALNETS` draws (straps, rails, via pads and cuts), the committed GDS must cover that geometry as far as the merge
kept it, within one unit of the coarsest dbu; `pdn_missing_layers` lists the
layers where it does not (`"<layer>/<datatype>"`), and any measured strap
layer that could not be compared, by name. If the reader drops a declared
via, the comparison reports the supply and missing cut. Use point-before-via
syntax such as `NEW M2 100 + SHAPE STRIPE ( 200 2600 ) V1`. DEF is
token-based: `END <section>`, or the next section's header, may share a line
with the statement before it. A section header itself (`SPECIALNETS 2 ;`)
must be on one line.

`verified_grid_nets` lists the special nets with a drawn strap extending
beyond the via pads and a drawn via cut on a technology LEF `CUT` layer
in the committed stream, **joined to each other**: the strap must reach another
conductor layer and its `FOLLOWPIN` rails through the net's vias, and the
committed stream must not split any connected piece of the DEF's grid. The
`+ SHAPE FOLLOWPIN` rails are how the DEF says where the cells' supply pins
are, so a net that annotates none (or only zero-width ones) is not listed. Continuity is not sized by the dbu tolerance, so a one-dbu gap separates.
A net that fails is listed in `pdn_missing_layers` as
`"<net>: strap continuity"`.

`strap_gds_layers` lists the `{"layer", "gds_layer"}` of every strap run found.

A net's own routing cannot show which supply it is on: a standard cell's rail,
which the DEF does not draw, can join a strap recorded as `VPWR` to ground.
`--erc-spec` therefore runs `klt erc`'s labelled connectivity over the whole
committed stream (the spec's `stackup`, `vias` and `devices`).
`supply_bound_nets` lists the verified nets with a strap on the conductor
labelled with their own name or a `same_net_as` alias; a conductor that also
carries another, unaliased supply's label binds neither.
`erc_spec_content_hash` is the spec's byte hash. Without `--erc-spec` the list
is empty and the hash is `null`. A `klt erc --deck` device carve-out is not
applied here: declare such bodies in the spec's `devices[]`.

`matches_def` is `true` only when
the placement multisets agree, neither is empty, and `pdn_missing_layers` is
empty. Signal routing, the DEF's top-level `PINS` and its `BLOCKAGES` are
**not** compared, whatever the layer map draws them on. The limits follow —
a committed GDS that was flattened, that renamed its cells, or that was
merged from a different placement or grid does not correspond. The committed
GDS's `content_hash` is the byte hash of the file.

**What `klt signoff` then checks**
([`signoff.md`](signoff.md), "Item 11 is compound"): the response must carry
`from_def.gds` with `matches_def: true`, its `top_cell` must be the `top`
**both** the cited `erc` and `lvs` parts checked, and that GDS's
`content_hash` must be their layout hash (`provenance.input.content_hash`) —
so an ERC or LVS citation for another stream or cell, a DEF paired with an
unrelated GDS, or a `--from-def` run without `--gds` each refuse the item
(`def_gds_mismatch` / `def_gds_unverified`), with the cause under
`detail.routed_def`. Every supply the ERC spec declares must also have a
measured grid in `supply_bound_nets`, under its own name or a
`same_net_as` alias (`no_pdn`), and `erc_spec_content_hash` must equal the
cited `erc` part's `provenance.spec.content_hash` (`def_gds_unverified` when
absent, `def_gds_mismatch` when it differs). Regenerate older reports that lack
these fields with `--from-def --gds --erc-spec`. The DEF and the committed GDS are re-read at
grading time, and one that no longer hashes to its recorded value is
`stale_evidence`; one that cannot be read keeps the grade, as an unreadable
layout does for a `drc` citation. `portable_paths` responses are resolved
against the checkout root, and a `$PDK_ROOT/` token against this host's install. With the tie proven, the branch's native rules
apply unchanged to the measured facts.

### Bisecting a slow pass from a committed routed DEF (issue #10927)

`--from-def` runs the merge alone, on a DEF that is already committed, with
no OpenROAD and no stage checkpoint, and its pass lines and record file are
the flow's. Together they locate a slow or stuck pass without re-routing
anything:

```sh
# Bound the attempt: a pass that does not finish is killed, not waited out.
timeout 900 klt place-and-route request.json --from-def artifacts/gcd.def \
    2> merge.stderr.log
grep 'post-route:' merge.stderr.log
cat artifacts/gcd_from_def_post_route_progress.json
```

- A run that ends: each `finished in <s>s` line, and each `passes[]` entry
  of the record, is one pass's cost. The largest names the pass to look at.
- A run that `timeout` ends: the last `started` line with no `finished` line
  after it, and the record's `current_pass`, name the pass it was in;
  `passes[]` holds what finished before it, with their times.
- The committed evidence is not at risk. A run that does not reach
  `gds_write` writes no GDS, and the `_from_def` names never overwrite the
  stream being compared against.

Every attempt starts again from the committed DEF and runs the passes before
the slow one, so on each step the lines ahead of it are the price of getting
there; the record keeps every attempt's per-pass times to compare. No flag
runs one pass alone: each repair pass judges the geometry the passes before
it leave, so a merge without them would report repairs the flow never draws.

### Back-annotating an analog GDS hierarchy from Python

Use `backannotate_def` when a placed GDS already contains the device masters and
subcircuits that need standalone LVS. It writes a separate GDS. Each child
receives the wires, cuts and via enclosures needed to connect its own terminals
and formal ports. Two children can own the same supply trunk. The parent retains
the remaining routing. The source GDS supplies the hierarchy and placements.

This call uses the series-resistor fixture from
[the back-annotation tests](../../tests/test_def_backannotation.py). Coordinates
are integer **source GDS database units**. Here one unit is 1 nm, `pair` is
placed at (20000, 10000), and its local OUT lies on a wire to the parent load.

```python
from klayout_tools.def_backannotation import backannotate_def

m1 = (34, 0)
paths = {"u1": ("pair", "one"), "u2": ("pair", "two"), "load": ("load",)}
backannotate_def(
    source_gds="placed.gds",
    routed_def="routed.def",
    lefs=["res.lef"],
    layer_map="layers.map",
    output_gds="result.gds",
    deck="gf180mcu",
    instances=paths,
    pin_points={
        (inst, pin): (m1, x, 2000)
        for inst in paths
        for pin, x in (("A", 1000), ("B", 11000))
    },
    ports={
        (("pair",), "IN"): ("IN", m1, -5000, 2000),
        (("pair",), "OUT"): ("OUT", m1, 34000, 2000),
        ((), "IN"): ("IN", m1, 15000, 12000),
        ((), "OUT"): ("OUT", m1, 54000, 12000),
        ((), "ENDPIN"): ("ENDPIN", m1, 74000, 12000),
    },
)
```

- Supply the technology LEF first, followed by the macro LEFs, and the PDK's
  KLayout LEF/DEF layer map. The extraction deck supplies the ordered metal,
  cut and label layers. The source must have one top cell. Pass `def_top` if
  the DEF design name differs from that cell's name.
- A path starts at the source top (`()`). Each step uses GDS instance property
  1 if present, otherwise the master name. For repeated sibling names, use
  the zero-based position among **all** siblings in KLayout's `each_inst()`
  order, expanding arrays in `each_cplx_trans()` order. An unambiguous final
  step matching a DEF instance name can be inferred.
- `pin_points[(instance, pin)]` identifies a point on the device's native
  conductor in master coordinates. A unique local metal label of the same
  name can supply the point. A route may reach a different part of that
  conductor through native metal and vias. Ordinary and special nets use the
  terminals declared in the DEF. A wildcard such as `( * VDD )` binds every
  component whose LEF master declares that pin. The importer uses the same
  explicit and sibling LEFs (plain or gzip) for pin declarations and routing.
  A missing master declaration raises an error before replacing the output.
- `ports[(owner_path, formal_name)]` gives the flat DEF net, GDS metal layer
  and a point in the owner's local coordinates. Bind each DEF top pin and
  each child formal port that needs a label. Omit internal nodes such as
  the series midpoint. The label must land on a physical conductor.
- The importer partitions Manhattan wires at taps and preserves oblique
  primitives whole. Routed owners support translation, reflection and
  quarter-turn rotation. An off-grid route, a physical open, a short, or
  incompatible local routing for occurrences of one master raises an error
  before the output is replaced. Native PCells and library cells can supply
  device geometry. Assign new routing and port labels to ordinary GDS cells,
  since KLayout regenerates library-managed cells when reopening the stream.

Run `pytest tests/test_def_backannotation.py` to generate the fixtures and
compare child and parent schematics against the same streamed layout.

## Incremental post-route repair (`--eco`, issue #11364)

`--resume` reuses whole stages and `--from-def` only re-merges a stream, so
before `--eco` the one way to change a routed netlist or placement -- to fix
the max-transition and max-capacitance violators `klt sta` reports -- was a
fresh run of the stages, which at scale replaces most of one set of
violators with a new one. `--eco` applies an edit set the caller lists, to
the routed database the caller already has, inside one incremental
global-route session, and measures the result:

```
klt place-and-route <request> --eco <eco.json>
```

**Inputs.** The positional request is the original run's own document. It
resolves the liberty (`pdk.cell_library`/`corner`), the LEF pair (for a DEF
input), the routing layers, the wire RC model (`io.layer_v`, or
`library.wire_rc`) and the timing constraints exactly as a stage does, so
the before/after numbers are measured the way the route stage measures its
own. Only `hdl_toplevel` and `pdk.cell_library` are required -- the
`--from-def` contract. `post_route_spef`, `macro_views` and
`utilization_search` are refused by name: each names flow work a repair
never does. So is
[`dont_touch`](#protecting-instances-and-nets-dont_touch-issue-11745), which
guards against the resizer and clock-tree synthesis: drop it from the request
passed to `--eco`. Flags an earlier run left in an ODB input stay in force, so
an edit that would change a protected object fails in the engine (`ODB-0368`
for a resize, `RSZ-3003`/`RSZ-3017` for a buffer insertion). A DEF input
carries no flags. `route_detailed_iterations`, `route_disable_via_gen` and
`route_pin_access` apply to the repair's one `detailed_route` exactly as to
the route stage's passes.

**Routing layers.** The reroute applies `request.library.route_layers` when
given and the built-in per-library signal range otherwise. That range can
include a top metal your design reserves for power, so pass the original
run's `library.route_layers`.

**Cell exclusions.** Both sessions apply the same `set_dont_use` list a stage
opens with. On ASAP7 that includes the
[hold buffers](#asap7-hold-buffers-are-for-hold-repair-only-issue-11927);
`--eco` runs no automatic repair, and an edit that names one is still applied.

**No antenna repair.** `--eco` reports antenna violations
(`eco.antenna_checks`, below) but never inserts a diode or calls
`repair_antennas`: `max_antenna_repair_iterations`,
`antenna_repair_ratio_margin` and `library.antenna_diode` in a reused
route-stage request are not applied.

The ECO document names the database, the parasitics and the edits; relative
paths resolve against the document's own directory:

```json
{
  "odb": ".klt/place-and-route/gcd_route.odb",
  "spef": ".klt/place-and-route/gcd_route.spef",
  "edits": [
    {"op": "resize", "instance": "_149_", "cell": "sky130_fd_sc_hd__nor2b_4"},
    {"op": "insert_buffer", "cell": "sky130_fd_sc_hd__buf_2", "net": "_126_",
     "load_pins": ["_173_/B", "_241_/B"], "location": [30.0, 12.0]}
  ]
}
```

- `odb`, or `def` plus `guides` -- the routed database, exactly one form.
  An ODB carries its global-route guides. A DEF carries none, so `def`
  requires `guides`: the route stage's own `<top>_route.guide`, written
  after its last `detailed_route`. Without the originals the incremental
  session has no routing to preserve, and the engine leaves the design
  unrouted; a DEF without `guides` is refused before OpenROAD starts.
- `spef` (optional) -- the extracted parasitics the caller's violator list
  was measured against. It is read for the `before` measurement only: once
  the design is edited it is stale, so `after` is never measured against it
  and the response says so (`eco.electrical_checks.
  input_spef_times_the_edited_design: false`).
- `edits` -- at least one of:
  - `resize`: swap `instance`'s master for the library `cell`, which must
    have the same ports.
  - `insert_buffer`: insert one `cell` buffer on `net`. `load_pins`
    (optional) names the loads that move behind the buffer, each of which
    must be on `net`; omitted, the buffer sits right after the driver and
    every load moves. `location` (optional, `[x_um, y_um]`) is a placement
    hint the legalizer snaps to a site. `name` (optional) is the base name
    of the inserted instance; the engine makes it unique, so the as-built
  names are read back and reported.

**What runs.** Two OpenROAD sessions, neither a stage of the flow. The
repair session loads the database, the liberty and the constraints, then:

1. measures the unedited design: with a `spef`, right after `read_spef`
   (basis `input_spef`); then after `estimate_parasitics -global_routing`
   (basis `global_routing_estimate`), and runs `check_antennas`;
2. opens `global_route -start_incremental`. When the edit set inserts a
   buffer, one `detailed_placement` pass precedes it: the engine's
   `insert_buffer` legalizes the new cell through the placer, which a fresh
   session has not initialized, and on a legal input that pass moves
   nothing (`eco.placement` reports what moved);
3. looks every name the edits list up exactly -- instance, net, load pin,
   library cell -- and fails, naming the `edits[i]` entry, before any edit
   applies; then applies them, buffer insertions first, then resizes;
4. `remove_fillers`, `detailed_placement`, `check_placement`,
   `global_route -end_incremental`, `detailed_route`, then
   `filler_placement` of the filler masters the input had and
   `global_connect`;
5. writes the guides before and after the session, the repaired DEF, the
   as-built Verilog (physical-only cells stripped exactly as the route
   stage strips them) and the ODB.

No `initialize_floorplan`, `global_placement`, `clock_tree_synthesis` or
plain `global_route` call runs. The after session is a fresh `read_db` of
the repaired ODB with the same constraints, the global-routing estimate and
a second `check_antennas`:
after an incremental session the router's own route state under-reports
the pins its routes reach (`EST-0026`), and a fresh process loads the saved
guides instead. The route stage avoids the same problem by [reloading the saved
guides](#nominal-route-timing-and-the-sweep-issue-12633) before its estimate.

**Artifacts.** Everything the repair writes takes the `<hdl_toplevel>_eco`
stem under the stage root (`outputs.dir` honored, a populated directory
allowed), so none of it is a stage artifact of the original run:
`<top>_eco.odb`, `<top>_eco.def`, `<top>_eco.v`, `<top>_eco.guide`,
`<top>_eco_before.guide`, `<top>_eco_route_drc.rpt`,
`<top>_eco_before_route_antenna.rpt`, `<top>_eco_route_antenna.rpt`,
`<top>_eco_route_maze.log`, `<top>_eco.tcl`, `<top>_eco_after.tcl`.
The inputs are only ever read -- the container wrapper binds them read-only,
the response carries their content hashes, and a run re-hashes them at the
end. A repair whose output would overwrite its own input (a second round
named like the first) is refused: repair a copy or point `outputs.dir`
elsewhere.

**Response.** The usual envelope with `status`, `engine`, `engine_version`,
`hdl_toplevel`, `corner`, `odb_path`, `odb_content_hash`, `def_path`,
`def_content_hash`, `verilog_path`, `engine_logs`, `warnings` and
`provenance`, and an `eco` block. `odb_content_hash` and `def_content_hash`
(additive, issue #11872; no `schema_version` bump) are
`sha256:<lowercase hex>` over the exact bytes of the repaired files at
`odb_path` and `def_path`, or `null` if no file is there to hash;
`portable_paths` rewrites the paths, never the digests. The `eco` block:

- `eco.input` -- `kind` (`odb`/`def`), the input paths and their content
  hashes. For an ODB input, `eco.input.content_hash` equals the
  `odb_content_hash` of the report that produced that database: the flow run's
  (issue #11872), or the previous `--eco` round's.
- `eco.edits` -- `requested_count`, `resize_count`, `buffer_count`, the
  `targeted_nets` (every buffered net, every new buffer output net, and
  every signal net on a resized instance), and what was applied:
  `inserted_buffers[]` (`instance`, `net`, `new_net`, `cell`, `x_um`,
  `y_um`) and `resized_instances[]` (`instance`, `from`, `to`, `cell`,
  `x_um`, `y_um`) with as-built names and post-legalization locations.
- `eco.placement` -- `moved_instance_count` and `moved_instances[]`
  (`from_um`/`to_um`): the unedited, non-filler instances the legalizer
  moved, normally none or a neighbour of an inserted buffer;
  `filler_count` of the repaired design.
- `eco.electrical_checks` -- `before` keyed by parasitic basis
  (`input_spef` only when a `spef` was given; `global_routing_estimate`
  always) and `after` (`global_routing_estimate`), each entry carrying
  `parasitic_basis`, `max_transition` and `max_capacitance`. A check is
  `coverage: "checked"` with its `violation_count` and `unit`; a report
  the engine raised is `"unsupported"` (count `null`, with the `reason`);
  a block the session never reached is `"not_run"` -- never `0`.
  `after_parasitic_basis` names the basis of `after` once more.
- `eco.guide_changes` -- how many nets' route guides moved, compared net by
  net as the set of GCells covered (`basis: "gcell_coverage"`), so a net
  the engine re-emits with its boxes reordered, split or duplicated is not
  counted unless its coverage moved: `compared_net_count`,
  `changed_net_count`, `targeted_changed_net_count`,
  `untargeted_changed_net_count`, up to 20 `untargeted_changed_nets`
  (`untargeted_changed_nets_sampled: true` when capped), `new_nets` and
  `removed_nets`. A session that reported no grid, or a guide file that
  could not be read, gives `reason` instead of counts. The incremental
  router reroutes the nets that share GCells with an edited cell, so a
  non-zero untargeted count is the normal outcome, not a defect.
- `eco.routing` -- `design_is_routed` (`design_is_routed`'s own verdict),
  `route_drc_violation_count` (distinct records in the detailed-route DRC
  report), `unrouted_net_count` and `signal_net_count` (the route stage's
  own routing-completeness count), and the report and guide paths.
- `eco.antenna_checks` (additive, issue #11829) -- `before` (the unedited
  input) and `after` (the repaired design), each carrying the route stage's
  `antenna_violation_count`, `antenna_violations` (at most 100),
  `antenna_violation_entry_count` and `antenna_report_path`, with the
  meanings and `null` rules of
  [Which pins violate](#which-pins-violate-antenna_violations-issue-11119):
  an unmeasured count is `null`, never `0`, and a list that cannot be
  trusted is `null`, never partial. `antenna_report_path` is `null` when the
  check wrote no report; a report left by an earlier run is deleted first.
  Beside them, `new_violating_nets` (violating after only),
  `fixed_violating_nets` (before only) and `persisting_violating_nets`
  (both), matched by net name, sorted, never capped and not limited to the
  edit set's nets; all three are `null` unless both sides list their
  violations. `check_antennas` judges at the tech LEF's own limits.

**Exit codes.** `0`: the repair completed, `check_placement` passed, the
detailed route left no DRC violation and no unrouted net, and the repaired
design was measured (`status: "ok"`). `1`: a refused request or document,
an edit that names nothing, a `check_placement` failure, a legalizer that
did not converge, a router or engine error, an output that would overwrite
an input, or a repair that completed with DRC violations or unrouted nets
-- the full report is still emitted, with `status: "failed"` and the
counts, and the response's `warnings` go to stderr in both formats. A
routing count that could not be measured is never reported as `0` and never
as `ok`. **Antenna violations change neither `status` nor the exit code**, as
on the route stage: a nonzero `after` count, or an `after` check that could
not be measured, is reported in `warnings`, so gate on
`eco.antenna_checks.after.antenna_violation_count == 0`.

**The two bases are not interchangeable.** `global_routing_estimate` is the
route stage's own coarse wire model; `input_spef` is the extracted
parasitics signoff uses. Only `before.global_routing_estimate` and `after`
compare like with like. `before.input_spef` is there to confirm the
caller's own violator count is reproduced in this session (same liberty,
same constraints) before it is repaired; a design can show a different
number there, and that difference is the estimate's optimism, not a
regression. Re-extract (`klt extract --parasitics`) and run `klt sta` on
the repaired DEF for a signoff-quality number.

**Round trips.** The repaired `<top>_eco.def` is an ordinary routed DEF:
`klt sta` analyses it and `klt place-and-route --from-def` merges it. Its
Verilog is the LVS reference for that stream, as `verilog_path` is for a
flow run. A further round takes `<top>_eco.odb` as its `odb` (or the DEF
with `<top>_eco.guide`), into a different `outputs.dir`.

### Live GF180 resize from ODB and DEF (issue #12271)

At `7d787d69e6`, OpenROAD `26Q3-1510-g6cb3f2b704` completed the same
one-cell resize from both artifacts of a freshly routed `gf180mcuC` block
(open_pdks `f6eeac7dad085ffcc829ccfd721f7b4ce39edcf7`). The original
netlist, request and instance name were unavailable. The representative
pipeline has 600 NAND gates and 600 flip-flops, with 1,277 instances in
the as-built Verilog after placement and CTS.

The run used `gf180mcu_fd_sc_mcu7t5v0` at `tt_025C_3v30`, the
`gf180mcu_7t_6M` power preset, 38% floorplan utilization, a 20 ns clock,
seed 1 and one thread. The initial route finished with zero route DRC
violations and zero unrouted signal nets. Its `ok_partial` status records
OpenROAD skipping the Via1 through Via4 `LEF58_EOLENCLOSURE` rules.
Each ECO request kept the original constraints, routing settings and
300 s per-stage timeout. Its sole edit changed `gate_10_15` from
`gf180mcu_fd_sc_mcu7t5v0__nand2_1` to `gf180mcu_fd_sc_mcu7t5v0__nand2_2`.

| Input | CLI elapsed | Exit / status | DRT-0199 violations by iteration | Untargeted nets with changed guides |
| --- | ---: | --- | --- | ---: |
| `pipeline_route.odb` | 22.6 s | 0 / `ok` | 13, 7, 7, 0 | 15 |
| `pipeline.def` + `pipeline_route.guide` | 27.8 s | 0 / `ok` | 13, 7, 7, 0 | 2 |

Both repair logs recorded `KLT_ECO_DESIGN_IS_ROUTED 1` and
`KLT_ROUTING_COMPLETENESS signal_nets=1230 unrouted=0`. Each output
netlist contained the new master, and each report counted one resize and
zero buffers. All three input files retained their SHA-256 hashes.
Neither the reported ODB guide error nor the prolonged DEF
reroute reproduced on this block. The original DEF run was stopped by
hand, so its final violation count is unknown.

With OpenROAD on `PATH` and a discoverable GF180 7-track PDK, run
`uv run --extra dev pytest -v tests/test_place_and_route_eco_gf180_live.py`.
The paired check generates the netlist, routes it once, runs each repair
in a separate directory and checks the input hashes and the Tcl scripts
that OpenROAD ran. [Netlist generator and requests](../../tests/test_place_and_route_eco_gf180_live.py).

## Floorplan methods

Three of ORFS's four floorplan-initialization methods are supported (the
fourth, IO-ring/footprint, is out of scope for a core-only block per the
survey section 2):

| `floorplan.method` | Required fields | Tcl call |
| --- | --- | --- |
| `"utilization"` (default) | `utilization_pct`, `site`, `core_margin_um` (optional: `aspect_ratio`) | `initialize_floorplan -utilization ...` |
| `"explicit"` | `die_area_um`, `core_area_um` (each `[llx, lly, urx, ury]`), `site` | `initialize_floorplan -die_area ... -core_area ...` |
| `"def"` | `def_path` | `read_def -floorplan_initialize <def_path>`. If the DEF's `PINS` section places (`PLACED`/`FIXED`/`COVER`) **every** top-level port bit of the netlist (bus bits matched across DEF `\a[3]` escaping), the `place` stage emits no `place_pins` (OpenROAD rejects re-placing them, `PPL-0107`; issue #8293) and goes straight to `global_placement`. If any port is unplaced, or the DEF or netlist cannot be read, `place_pins` runs as before. In the skip case `io.pin_constraints` is a request error naming `io.pin_constraints` and `floorplan.def_path`. The generated `pnr_<hdl_toplevel>_place.tcl` shows which path was taken. |

A request naming fields from more than one method is rejected (exit 1),
mirroring ORFS's own `methods_defined > 1` check.

`core_margin_um` is **required** for `"utilization"` (issue #4191): OpenROAD's
`initialize_floorplan -utilization` needs `-core_space` (`IFP-0034`), so a
request without it is rejected before any OpenROAD run, naming the field,
rather than failing after the engine starts.

### Explicit tracks (`floorplan.tracks`)

By default the floorplan stage emits a bare `make_tracks`, which derives each
layer's track grid from the tech LEF. OpenROAD rejects a routing layer whose
`OFFSET` is negative (`IFP-0039`), which is legal LEF (the ASAP7 tech LEF has
`OFFSET -0.27` on M2). `klt place-and-route` now reads the resolved tech LEF
before OpenROAD launches and, for such a layer, fails with a
`PlaceAndRouteError` naming each offending layer, its offset, and
`floorplan.tracks`.

`floorplan.tracks` (optional, any `floorplan.method`) replaces the bare
`make_tracks` with one `make_tracks <layer> -x_offset .. -x_pitch .. -y_offset
.. -y_pitch ..` per entry, in list order, and skips that preflight:

```json
"tracks": [
  {"layer": "M2", "x_offset_um": 0.0, "x_pitch_um": 0.048,
   "y_offset_um": 0.0, "y_pitch_um": 0.048}
]
```

Each entry needs `layer` (non-empty string) and the four finite numbers
`x_offset_um`, `x_pitch_um`, `y_offset_um`, `y_pitch_um` (pitches `> 0`,
offsets `>= 0`). A layer may be named by several entries (issue #5671):
repeated `make_tracks` calls on one layer accumulate track patterns in list
order, which is how non-uniform grids (e.g. a 7.5-track row) are expressed.
Only a byte-identical repeated entry — same `layer` and all four numbers — is
a request error, since it is a transcription mistake and a no-op in OpenROAD.
Layers not listed get no tracks, so list every layer routing needs. Omitted,
the script is byte-identical to before.

#### ASAP7 RVT example (M4-M7 on the DRC deck's grid)

Prepare the descriptor, cell views and GDS routing layer map with
`uv run python scripts/assemble-asap7-pdk-root.py --asap7 "$ASAP7" -o "$ROOT"`.
Use `--pdk asap7 --pdk-root "$ROOT"` and request library `asap7sc7p5t_rvt`,
corner `TT`. [ASAP7 root assembly](pdk.md#assembling-an-asap7-root)

The packaged ASAP7 deck's `M4.AUX.*` rules assume wire centres sit at a 0 nm
origin plus a fixed offset per pitch class. For `asap7sc7p5t_rvt`, give M4/M5
(0.048 um pitch) a 0.012 um offset and M6/M7 (0.064 um pitch) a 0.016 um
offset, so wire centres land at `48k + 12` nm and `64k + 16` nm and
minimum-width edges fall on that grid:

```json
"tracks": [
  {"layer": "M4", "x_offset_um": 0.012, "x_pitch_um": 0.048,
   "y_offset_um": 0.012, "y_pitch_um": 0.048},
  {"layer": "M5", "x_offset_um": 0.012, "x_pitch_um": 0.048,
   "y_offset_um": 0.012, "y_pitch_um": 0.048},
  {"layer": "M6", "x_offset_um": 0.016, "x_pitch_um": 0.064,
   "y_offset_um": 0.016, "y_pitch_um": 0.064},
  {"layer": "M7", "x_offset_um": 0.016, "x_pitch_um": 0.064,
   "y_offset_um": 0.016, "y_pitch_um": 0.064}
]
```

Remember to also list the lower layers (M1-M3) your routing uses, since
unlisted layers get no tracks. This is a documented preset, not a default:
no offsets are applied unless you set `floorplan.tracks`. The offsets come from
the reporter of issue #4493; the `M4.AUX.1`/`M4.AUX.2` improvement versus
offset 0 (~9.6k violations each on ~1,000 um^2) has not been re-measured in
this repo, so check it with `klt drc --engine klayout` on your own block.

#### ASAP7 7.5-track row (repeated layer, issue #5671)

A row whose M2 tracks are not on one uniform pitch needs several `make_tracks`
calls on the same layer. The shipped `asap7sc7p5t` APR script (lambdapdk
v0.2.17, `libs/asap7sc7p5t_rvt/apr/openroad/tracks.tcl`) lays M2 out as six
0.036 um steps plus a 0.045 um step at the row boundary — seven calls on one
layer. `floorplan.tracks` accepts this directly: repeated layers accumulate in
list order, one `make_tracks` per entry:

```json
"tracks": [
  {"layer": "M2", "x_offset_um": 0.009, "x_pitch_um": 0.036,
   "y_offset_um": 0.045, "y_pitch_um": 0.270},
  {"layer": "M2", "x_offset_um": 0.009, "x_pitch_um": 0.036,
   "y_offset_um": 0.081, "y_pitch_um": 0.270},
  {"layer": "M2", "x_offset_um": 0.009, "x_pitch_um": 0.036,
   "y_offset_um": 0.117, "y_pitch_um": 0.270},
  {"layer": "M2", "x_offset_um": 0.009, "x_pitch_um": 0.036,
   "y_offset_um": 0.153, "y_pitch_um": 0.270},
  {"layer": "M2", "x_offset_um": 0.009, "x_pitch_um": 0.036,
   "y_offset_um": 0.189, "y_pitch_um": 0.270},
  {"layer": "M2", "x_offset_um": 0.009, "x_pitch_um": 0.036,
   "y_offset_um": 0.225, "y_pitch_um": 0.270},
  {"layer": "M2", "x_offset_um": 0.009, "x_pitch_um": 0.036,
   "y_offset_um": 0.270, "y_pitch_um": 0.270}
]
```

Only M2 is shown; a working request lists the remaining layers too (M1 and
M3-M7 as in the M4-M7 example above, all read from the same shipped
`tracks.tcl`).

#### ASAP7 track-alignment residual (router M4 stub ends)

Setting `floorplan.tracks` offsets to the packaged ASAP7 deck's grid (#4493)
aligns the router's *track* positions, not its *wire ends*. The detailed router
chooses where a short M4 stub ends (e.g. a stub running from a via landing to a
coordinate 61 nm from the via centre), and that choice is not checked against
the deck's track-alignment rules. The request has no control for it, and
`klt place-and-route` does not snap routed geometry after the fact (the
post-merge repair below grows flagged polygons onto the grid; it moves no
line end). There is
also no router option for a request field to drive: the flow runs
`detailed_route -output_drc ... -output_maze ... -or_seed ...`, and OpenROAD
`26Q3-1510-g6cb3f2b704`'s `help detailed_route` (read 2026-11-18) lists no
option that places or snaps line ends. Its options include report paths, the
routing-layer window, via and pin access (`-via_access_layer`,
`-min_access_points`, `-no_pin_access`), the seed, distribution, and
`-clean_patches` / `-repair_pdn_vias`.

A residual of `M4.AUX.1` / `M4.AUX.2` (M4 off the deck's across-track grid) and
`M4.W.3` (vertical M4 width an even multiple of 24 nm) point markers from
`klt drc` on the merged GDS has been **reported, not established**. Two dated
reports exist, and this repo has reproduced neither (see below):

- 2026-10, issue #4501's author, ASAP7 reproducer, `floorplan.tracks` offsets
  above, PDN straps disabled (#4494): about 7 markers per block (4
  `M4.AUX.2`, 3 `M4.W.3`) against several thousand router shapes.
- 2026-11-18, issue #6596's reporter, klayout-tools 0.9.2, packaged deck,
  KLayout 0.30.12: `M4.AUX.1` and `M4.AUX.2`, 4 + 4 markers per routed slice
  and 64 + 64 on a 16-instance column of the same stream, all at two x
  positions off the 48 nm grid. The count scales with instance count, so it is
  not a fixed per-block number, and it is route-dependent: a re-route that
  changed only the cell mapping brought the family back.

Neither report is a guarantee or a pass/fail threshold.

**Not reproduced on a fresh run (2026-11-18).** With klayout-tools
0.9.3.dev1789+g94950eeee19e, the OpenROAD build above, the packaged
`asap7.drc`, `output_dbu_um` 0.00025 and the `floorplan.tracks` offsets above,
six runs of `klt place-and-route` then `klt drc --engine klayout` on the merged
GDS gave **zero** `M4.AUX.1`, `M4.AUX.2` and `M4.W.3` markers: a 97-inverter
chain at 20 % utilization (4-5 routed M4 segments in the DEF `NETS` section)
and a 32-output fan-out block (one `BUFx4` driving 32 three-inverter chains;
74-89 routed M4 segments) at 20 % and 40 % utilization, each with the
`asap7sc7p5t` power preset and with `power` omitted. The only M4-related
markers were `V4.M4.EN.1` (12-17), present only with the power preset and
documented under the preset below. This does not show the report is wrong: the
reporter's cell mapping, floorplan and routed stream are not available here. It
does mean this section cannot attribute the family to router metal, and **does
not support recording it as recipe-inherent**.

One reading of the report does not fit the packaged deck. M4 is a
horizontally routed layer there, `M4.AUX.1` checks only the across-track (y)
coordinate of M4 vertices against the 24 nm grid, and `M4.AUX.2` the y position
of rectangles exactly 24 nm high against the 48 nm track grid. A router *line
end* is an x position, which neither rule examines, and markers repeating at
the same two x positions on every instance of a column look more like geometry
repeated per instance than independent per-route line-end choices. Neither
explanation is traced.

**These three families are repaired after the merge (issue #7817).** No
router option places or snaps line ends (above), and a global snap of every
routed M4 shape is what closing #4501 rejected, so the DEF → GDS merge now
runs an ASAP7-only `m4_grid_repair` pass (the response field above) that
repairs the flagged geometry itself, grow-only: each M4 polygon the deck's
`M4.AUX.1`/`AUX.2`/`W.3` classes flag is grown — metal added only, never
removed or moved in x, so no open and no shrunk via enclosure — into the
smallest containing band whose edges sit on the deck's 24 nm across-track
grid and whose height is an odd multiple of it (a 24 nm band must
additionally sit on the 48 nm track grid), which also escapes `W.3`'s
even-multiple width classes and straightens a bent or notched polygon
(`M4.AUX.3` clears as a side effect). A band is drawn only when the metal
it adds plus the `M4.S.1`/`S.2` spacing ring around it holds no other M4
polygon — a patch can only merge with the conductor it repairs, never
bridge two nets — and only when re-running the deck's whole M4
width/space/grid family plus `V3.M4.AUX.2` on the local geometry, with and
without the patch, shows no violation the layout did not already have.
What the pass cannot repair safely stays in `left`, reported and never
forced, and remains exactly what the packaged ASAP7 deck flags (the
`klt drc --engine klayout --deck-file` command in
[`drc.md`](drc.md#asap7-deck---engine-klayout-issues-2760-2810-2811)): most
often an off-grid wire carrying its own V3, whose cut's horizontal edges
coincide with the wire's — growing the M4 past them would newly flag
`V3.M4.AUX.2`, and realigning it needs via geometry the pass deliberately
does not touch — or a target whose patch ring holds a neighbouring
conductor. Neither report's routed DEF was available here, so the pass is
verified against the reporter's measured shapes as a synthetic fixture,
not a live routed block: the packaged deck flags `M4.AUX.1`, `M4.AUX.2`
and `M4.W.3` on that fixture before the repair and none after, with no
other rule family rising (`tests/test_place_and_route_m4_grid.py`,
2026-11-24). Every non-ASAP7 PDK reports
`m4_grid_repair: {"status": "skipped", ...}` and its GDS is
byte-identical. The added metal must preserve the conductor's V3 and V4 connections and M4 pin labels.

**What is left, by class (issue #12571).** `m4_grid_repair.left_by_class`
splits `left`, so a consumer can tell the cases above apart without opening
the DEF. Each unrepaired target — one merged M4 polygon — is counted once,
under the first class below that fits, however many candidate bands were
refused and whatever mix of checks refused them. The four counts add up to
`left`, a repaired target is in none of them, and a `clean`, `repaired` or
`skipped` report carries all four as 0. The breakdown reads the pass's
decisions and changes none: statuses, totals, skip reasons and the written
GDS are what they were.

| Class | A target is counted here when |
|---|---|
| `v3_v4_stack` | its own V3 pins it (below), and a V3 and a V4 overlap each other on it: a stacked landing. |
| `v3_only` | its own V3 pins it, and no V4 lies over a V3 on it — a wire with a V3 at one end and a V4 at the other, for example. |
| `neighbour_spacing` | no V3 pins it, and the `M4.S.1`/`S.2` ring of at least one candidate band held another M4 conductor. |
| `other` | neither: a foreign V3/V4 cut or M4 pin label under every patch, another rule of the family, or no candidate band at all. |

*Its own V3 pins it* is one question, asked of the target polygon and the
merged V3 polygons overlapping it, with nothing around them: would **every**
band the pass could draw newly flag `V3.M4.AUX.2`? That rule ("V3 must be
exactly as wide as M4 across the M4 length") takes the horizontal edges of
each V3 overlapping M4 and removes those that lie on a horizontal M4 edge;
what remains is a violation. A band replaces the target by a rectangle
whose two horizontal edges are on the 24 nm grid, so a V3 edge that lies on
the target's edge now is left inside the metal unless the band keeps that
exact edge — and a band that adds a violation is refused. Because
neighbours play no part in the question, a target every band of which a
neighbour's ring refused first is still counted under its V3 class.

**A V3/V4 stack landing off an M4 track.** One shape the first class
counts is the landing of a stack that joins a vertical M3 wire to a
vertical M5 wire with no M4 wire between them. In a routed DEF it reads

```
NEW M3 ( x y ) VIA34
NEW M4 ( x y ) VIA45
NEW M4 ( x y ) RECT ( -61 -12 0 12 )
```

and merges into one 24 nm-high M4 rectangle centred on `y`, carrying a V3
under a V4 that both span the same 24 nm. It has no line end to place:
`y`, the across-track coordinate, is what `M4.AUX.1` and `M4.AUX.2` check.
With the M4 tracks of the example above at 12 + 48k nm, the packaged deck
under KLayout 0.30.12 counts (2027-01-01, on that geometry built directly
as M4, V3 and V4 boxes):

| `y` is | M4 edges | `M4.AUX.1` | `M4.AUX.2` | `V3.M4.AUX.2` | `m4_grid_repair` |
|---|---|---:|---:|---:|---|
| on a track | on the 24 nm grid and the 48 nm track grid | 0 | 0 | 0 | no target |
| 24 nm past one | on the 24 nm grid, off the track grid | 0 | 4 | 0 | 1 left, `v3_v4_stack` |
| 12 or 36 nm past one | 12 nm off the 24 nm grid | 4 | 4 | 0 | 1 left, `v3_v4_stack` |

The V3 is what holds the landing, not the V4. Its horizontal edges
coincide with the landing's, so every band moves at least one M4 edge off
a V3 edge: drawn by hand on the landing 36 nm past a track, the 72 nm band
the pass would try first clears the 4 + 4 M4 markers and puts 2
`V3.M4.AUX.2` markers in their place, and on the landing 24 nm past one, a
band that keeps one edge still adds 1. The same landing with the V4 alone
is repaired; with the V3 alone it is left as `v3_only`. Bringing such a
landing onto the grid means moving or resizing the cut with the metal,
which this pass does not do. The request's router settings —
`route_detailed_iterations`, `route_disable_via_gen` and `route_pin_access`
— bound the router's iterations, via generation and pin access; none of
them says where a stack lands on M4 (read 2027-01-01). The in-repo routed
DEF writes this statement pattern for net `y`
(`tests/fixtures/place_and_route_drcfill/routed.def`) with `y` = 108 nm,
which is on a track (12 + 2 × 48): the table's first row. The table and
the counts of this paragraph are pinned in
`tests/test_place_and_route_m4_grid_left_classes.py`, and
`tests/test_place_and_route_m4_grid_left_classes_flow.py` runs the pattern
through the merge on both the route stage and `--from-def`.

What a class establishes is geometric and no more. `v3_v4_stack` says that
a merged M4 polygon the deck flags carries a V3 and a V4 overlapping each
other, and that M4 growth alone cannot clear it. It does **not** say which
DEF statements drew the polygon — a patch `RECT` with no wire, a wire that
happens to carry a stack somewhere along it, a signal net or a PDN strap
all merge the same way — so attribute a count only after the overlay
described below. `neighbour_spacing` says a ring refused at least one
band, not that the target would be repaired with the neighbour gone: the
checks after the ring were never asked of that band. Nor does the
breakdown date backwards: issue #12571's reporter measured 15 such points
among 525 targets on one routed block, a count this repo has not
reproduced from a live route, and neither earlier report's routed DEF was
available, so whether #4501 or #6596 saw this shape is not known.

**`repaired` is not a deck verdict for the landing (issue #12601).** The
pass's `targets`, `repaired` and `left` count merged M4 polygons against
`M4.AUX.1`/`AUX.2`/`W.3` and nothing else, and `targets` is always
`repaired` + `left`. The `V3.M4.AUX.2` re-check above only refuses a band
that would *add* that violation. A landing that already has it — an M4 pad
taller than the 24 nm V3 cut under it — has it with and without the band,
so the pad is banded, counted `repaired`, and the written GDS still fails
the deck; `power_stack_repair` reads `"repaired"` for the same stack
without looking at the rule. `m4_grid_repair.v3_landing_check` reports what
those counts cannot: the deck's own `V3.M4.AUX.2` expression, measured once
over the whole M4 and V3 after the bands are drawn. Its `cuts` counts each
affected V3 cut **once**; its `edges` counts the failing edge fragments,
which is the deck's marker count. A non-zero `cuts` also adds one
`warnings` entry.

Measured through `--from-def` on synthetic ASAP7 power nets (one VIA34 +
VIA45 pair per stack — 18 × 24 nm V3 under a 40 × 24 nm M4 pad, 24 × 24 nm
V4 under a 46 × 24 nm one — with a top-level M4 pad over it), against the
packaged deck on the written GDS at 0.00025 µm
(`tests/test_place_and_route_v3_landing_from_def.py`, 2027-01-02):

| M4 at the V3 before the pass (nm) | After (nm) | `targets` / `repaired` / `left` | `v3_landing_check` `cuts` / `edges` | Deck `V3.M4.AUX.2` markers |
|---|---|---|---|---|
| 46 × 46 pad, 11 nm past the cut each side | 46 × 72 | 1 / 1 / 0 | 1 / 2 | 2 |
| 55 × 46 pad | 55 × 72 | 1 / 1 / 0 | 1 / 2 | 2 |
| 46 × 72 pad sharing the cut's lower edge | unchanged | 0 / 0 / 0 | 1 / 1 | 1 |
| 46 × 24 landing on the track | unchanged | 0 / 0 / 0 | 0 / 0 | 0 |
| 46 × 24 landing off the track | unchanged | 1 / 0 / 1 | 0 / 0 | 0 |
| the first, second, fourth and fifth rows in one merge, 576 nm apart | as above | 3 / 2 / 1 | 2 / 4 | 4 |

The band leaves the count as it found it (two failing edges on a tall pad
before and after), so the pass neither creates these markers nor clears
them: clearing one means taking M4 away from a via landing, or building
the stack with an M4 landing exactly as high as the cut, and the merge's
repairs only add metal. The cuts stay in `v3_landing_check` and in the
deck's report until the stack's generator changes. The off-track landing
in `left` is a different residual (`v3_v4_stack` above) and passes this
rule. Which generator draws the tall pad on a routed block is not traced
here — the `asap7sc7p5t` preset's checked-in crossing uses a 216 × 24 nm
V4 bar, not this pad.

To narrow the search, re-run the same request with `power` omitted. A marker
that persists shows the violation can occur without the generated PDN. A marker
can disappear because removing the PDN changes the routing obstructions and a
signal wire takes a different path.

To identify the source, overlay each marker on the M4 geometry in the **same
failing run's routed DEF**. Check signal wires in `NETS` and PDN straps in
`SPECIALNETS`, including the M4 shapes of vias in both sections. If the
geometry at the marker leaves the source ambiguous, leave it unattributed.
Include the request and that routed DEF in an issue referencing #6596.

For these top-cell markers, `null` values for `source_cell` and `source_path`
mean that no single placed instance fully contains the marker's bounding box.
This can happen on top-level geometry or where the box crosses an instance
boundary. Either signal or PDN geometry can yield those values. See the
[DRC guide](drc.md) for rule definitions and instance attribution.

## PDK / LEF / liberty resolution

`request.pdk.cell_library`/`corner` resolve a liberty exactly as `klt
synthesize` already does, via `find_pdk()`/`libs_ref` discovery
(`src/klayout_tools/pdk.py`). The tech + merged-cell LEF pair resolves via
the new `klayout_tools.pdk.lef_files()` resolver (issue #397/#425 — the
survey's own finding that `_ASSET_LAYOUT` never carried a `lef` key), which
looks for open_pdks' own `<libs_ref>/<cell_library>/techlef/<cell_library>
__<corner>.tlef` and `<libs_ref>/<cell_library>/lef/<cell_library>.lef`.
`lef_files()` also resolves IHP-Open-PDK's distinct tech-LEF layout (issue
#1790): when a library ships no `techlef/` subdirectory at all, a single,
corner-invariant tech LEF staged directly under `lef/` (e.g.
`sg13g2_stdcell`'s `lef/sg13g2_tech.lef`, named after the process rather
than the library) resolves instead, ignoring `interconnect_corner`.

The tech LEF's own `<corner>` is a **parasitic-extraction corner**
(`min`/`nom`/`max` routing-layer resistance/capacitance) — a wire-model
choice independent of the liberty (device) corner `request.pdk.corner`
names. It is caller-selectable via the optional `request.pdk.
interconnect_corner` (issue #1100, one of `"min"`/`"nom"`/`"max"`, default
`"nom"` — omitting it preserves this command's original behavior
byte-for-byte). The response echoes back whichever value was actually
resolved as its own top-level `interconnect_corner` field, distinct from
the liberty corner baked into `provenance.deck.name` — so a caller sweeping
both axes can always tell which (device, interconnect) corner pair produced
a given result, even when they name different corners in the same request
(e.g. `corner: "ss_125C_3v00"`, `interconnect_corner: "max"`).
Consumers and later stages use `provenance.deck.name` to locate artifacts by
cell library and Liberty corner. Changing the wire RC corner therefore changes
the separate `interconnect_corner` field and preserves the artifact name.

An unresolvable liberty or LEF is a clear **"liberty/LEF not found for
deck"** application error (exit 1), matching `klt drc`'s existing "deck
requires an asset the resolved install doesn't ship" posture — including a
caller-selected `interconnect_corner` that the resolved PDK install doesn't
stage (e.g. `interconnect_corner: "max"` against an install that only ships
a `"nom"` tech LEF): this raises the same clear error rather than silently
falling back to `"nom"`.

**Naming conventions beyond open_pdks (issue #1790, resolved).** Neither
resolver is limited to the open_pdks-wide `<cell_library>__<corner>`
convention (a literal double underscore, plus a `techlef/` subdirectory for
the tech LEF) that `sky130_fd_sc_hd`/`gf180mcu_fd_sc_mcu9t5v0` both follow.
IHP-Open-PDK's `sg13g2_stdcell` library (`libs.ref/sg13g2_stdcell/`) does
not follow it: its liberty views are named
`sg13g2_stdcell_typ_1p20V_25C.lib` (a single underscore before the corner
tag), and its tech LEF is a single, corner-invariant
`libs.ref/sg13g2_stdcell/lef/sg13g2_tech.lef` with no `techlef/`
subdirectory at all. Both shapes are handled: `_resolve_liberty` falls back
to the single-underscore form, and `lef_files()` falls back to the
corner-invariant `lef/` tech LEF (both described above). So
`klt place-and-route` against a real IHP-Open-PDK install resolves its
liberty/LEF and reaches the per-library reference-data tables below (CTS
buffer, routing range, antenna-diode cell, power-pin patterns, filler
cells, extraction deck), each of which carries a verified `sg13g2_stdcell`
entry — live-verified end to end under "Live verification" above.

Neither resolver is restricted to a single PDK family — any standard-cell
library the resolved install ships `libs_ref`/LEF assets for resolves the
same way. The CTS and routing stages also need a clock buffer, a signal
routing range, and an antenna-diode declaration. A request can supply these in
`library` or use the verified defaults below.

| `cell_library` | CTS buffer | `set_routing_layers -signal` | Antenna-diode cell |
| --- | --- | --- | --- |
| `sky130_fd_sc_hd` | `sky130_fd_sc_hd__buf_4` | `met1-met5` | `sky130_fd_sc_hd__diode_2` |
| `gf180mcu_fd_sc_mcu9t5v0` | `gf180mcu_fd_sc_mcu9t5v0__buf_4` | `Metal2-Metal5` | `gf180mcu_fd_sc_mcu9t5v0__antenna` |
| `sg13g2_stdcell` | `sg13g2_buf_16` | `Metal2-TopMetal2` | `sg13g2_antennanp` |
| `asap7sc7p5t_rvt`, `asap7sc7p5t_28_R` | `BUFx4_ASAP7_75t_R` | `M2-M7` | None. The route checks antennas and skips repair. |

For both ASAP7 RVT names the primary power and ground pins are `VDD` and
`VSS`. Tap and endcap insertion use `TAPCELL_ASAP7_75t_R` at 25 µm.
The fillers are `FILLERxp5_ASAP7_75t_R` and `FILLER_ASAP7_75t_R`.
[lambdapdk v0.2.17 cell LEF](https://github.com/siliconcompiler/lambdapdk/blob/v0.2.17/lambdapdk/asap7/libs/asap7sc7p5t_rvt/lef/asap7sc7p5t_28_R.lef) ·
[Global connections](https://github.com/siliconcompiler/lambdapdk/blob/v0.2.17/lambdapdk/asap7/libs/asap7sc7p5t_rvt/apr/openroad/global_connect.tcl) ·
[Tap and endcap script](https://github.com/siliconcompiler/lambdapdk/blob/v0.2.17/lambdapdk/asap7/libs/asap7sc7p5t_rvt/apr/openroad/tapcells.tcl)

The RVT clock buffer and both signal and clock wire-RC arguments match the
captured powered route. OpenROAD receives `-resistance 4.32e-05` in the
Liberty resistance unit (kΩ/µm for this install) and `-capacitance 0.00016579`
in pF/µm. The signal range follows the ORFS platform.
[Captured request](../../tests/fixtures/place_and_route_drcfill/request.json) ·
[ORFS ASAP7 routing limits](https://github.com/The-OpenROAD-Project/OpenROAD-flow-scripts/blob/f5504444e08f756336ed39935baafaaa98d45374/flow/platforms/asap7/config.mk#L70-L72)

A library missing a required input gets a validation error naming the field.
For sky130 and gf180mcu, neither ORFS platform's
own `config.mk` names an antenna-diode cell at all — ORFS's own
`detail_route.tcl` calls `repair_antennas` with no diode-cell argument,
relying on OpenROAD's null-diode "jumper only" fallback. So the antenna-diode
table's source of truth is each platform's own standard-cell LEF instead: the
one macro each platform's LEF marks `CLASS CORE/core ANTENNACELL` (see
`_ANTENNA_DIODE_CELLS`'s own docstring in `place_and_route.py` for the full
verification trail).

The sky130/gf180mcu rows are read from ORFS's own platform reference data —
`platforms/sky130hd/config.mk` and `platforms/gf180/config.mk` (whose
defaults `TRACK_OPTION ?= 9t`/`POWER_OPTION ?= 5v0` resolve to exactly
`gf180mcu_fd_sc_mcu9t5v0`) — cross-checked against those platforms' own
open-source LEFs, and never a runtime dependency on an ORFS checkout. IHP
ships no ORFS platform config at all; the `sg13g2_stdcell` row (issue #1784)
is instead read from IHP-Open-PDK's own LibreLane platform config
(`libs.tech/librelane/{,sg13g2_stdcell/}config.tcl`, IHP-Open-PDK v0.3.0:
`CTS_ROOT_BUFFER`, `RT_MIN_LAYER`/`RT_MAX_LAYER`, `DIODE_CELL`), the direct
analog for a PDK whose own upstream never published an ORFS platform. A few
asymmetries in that table are deliberate, not typos:

- **gf180mcu's and sg13g2_stdcell's routing ranges both start at `Metal2`,
  not `Metal1`**, matching `platforms/gf180/config.mk`'s `MIN_ROUTING_LAYER
  ?= Metal2` and IHP's own `RT_MIN_LAYER "Metal2"` respectively. Both
  libraries' standard cells pin out on `Metal1` itself, so `Metal1` is left
  to pin access and intra-cell/power-rail geometry. sky130hd has no
  equivalent constraint — its cells pin out on `li1`, below `met1`
  entirely — hence `met1-met5` there.
- **sg13g2_stdcell's routing range reaches `TopMetal2`**, the topmost of
  this stack's seven routing layers (`Metal1`..`Metal5`, `TopMetal1`,
  `TopMetal2`), matching IHP's own `RT_MAX_LAYER "TopMetal2"` -- i.e. this
  stack's full routing-layer set, above the one-layer-reserved-for-pin-
  -access floor.
- **The layer-name case differs** (`Metal1` vs `met1`) because each PDK's
  own LEF uses that convention; the string is passed through to OpenROAD
  verbatim.

Neither ORFS platform pins a CTS buffer of its own (`CTS_BUF_LIST` is
optional and unset in both; there is no `CTS_BUF_CELL` variable in ORFS at
all), so ORFS lets OpenROAD auto-select. `klt place-and-route` names one
explicitly instead, for a run-to-run reproducible clock tree. IHP's own
LibreLane config *does* name a CTS root buffer (`CTS_ROOT_BUFFER
sg13g2_buf_16`), which the `sg13g2_stdcell` row above uses directly — see
`_CTS_BUFFER_CELLS`' own docstring in `place_and_route.py` for each entry's
exact source.

### DEF-placed I/O pads

Use `pdk.io_library` to load pads alongside the core library from the same
open_pdks install. For example, this selection loads the Sky130 analog mux
splitter's timing model at the nominal core corner.

```json
{
  "pdk": {
    "cell_library": "sky130_fd_sc_hd",
    "corner": "tt_025C_1v80",
    "io_library": {
      "name": "sky130_fd_io",
      "lib": {
        "tt_025C_1v80": ["sky130_fd_io__top_amuxsplitv2_tt_tt_025C_1v80_3v30.lib"]
      }
    }
  },
  "floorplan": {"method": "def", "def_path": "pads-and-core-rows.def"}
}
```

The netlist must instantiate each pad. Supply its location and orientation
in the floorplan DEF with `+ PLACED` or `+ FIXED`, and provide rows for the
standard cells. After DEF initialization, the flow fixes the I/O instances
at those placements before global placement. Pads need no `macros[]` entry.
The core library still selects the technology LEF and routing and CTS settings.

Under `libs.ref/<name>/`, the flow reads `lef/<name>.lef` when present,
otherwise the per-cell `lef/<name>__*.lef` files in filename order. The
route and `--from-def` merges use `gds/<name>.gds` alongside the core GDS.
This selects the views named for the requested library.

The optional `lib` object maps a **core corner** to a list of filenames in
the I/O library's `lib/` directory. Name each pad model needed at that
corner. Files explicitly listed for a corner must exist. With no entry
for a corner, the flow tries the exact filename `<name>__<corner>.lib`.
For example, `{"name": "gf180mcu_fd_io"}` selects the installed aggregate
Liberty at matching GF180 corners. Sky130 pad models can have an independent
I/O supply voltage, so select their filenames explicitly. Each routed
`stages[].corners[].io_library` record lists the Liberty files loaded, their
`liberty_content_hashes`, and
the instantiated I/O masters missing a Liberty cell at that corner. Use the
same selector for standalone timing or gate-level simulation.
[STA](sta.md#io-library-timing) · [Functional verification](functional-verification.md#gate-level-cell-models-requestpdk)

## DEF→GDS merge

Ported directly from ORFS's `def2stream.py` (survey section 4) onto this
repo's `klayout.db` package, in-process — never a `klayout.sh -zz -rd ... -r
def2stream.py` subprocess. Runs only once a `"route"`-stage `write_def` has
completed; merges the routed DEF with the resolved standard-cell GDS view
(and the tech+cell LEF, for layer/pin geometry) into a single top-level-only
GDS, the same "0 missing/orphan cells" check `def2stream.py` performs.

**DIEAREA bounding-box guard, and its gf180mcu `request.power` tolerance
(issue #1335).** After the merge, a top cell whose bounding box extends
beyond the DEF's own `DIEAREA` is treated as a defect — this is exactly the
symptom a DBU mismatch between the DEF-derived geometry and a subsequently
merged GDS view produces (a doubled/halved coordinate system silently blows
the merged extent past the die). Originally this guard used a fixed 0.01 um
tolerance, which rejected **every** gf180mcu `request.power` run: open_pdks'
gf180mcu standard-cell library deliberately draws GDS geometry beyond its
own LEF abutment box (so abutting cells' wells/implants merge across a
row) — e.g. `gf180mcu_fd_sc_mcu9t5v0__endcap` overhangs by 2.93 um on its
left, every other cell in that library by ~0.43/0.45 um — and `tapcell`
places `__endcap` instances flush at each row end, so that legitimate
per-cell overhang reaches the die boundary itself once `request.power` is
set. The guard's tolerance is now the merged cell library's own *measured*
GDS-vs-LEF abutment-box overhang (capped at the tech LEF's own row/`SITE`
height, since well/implant-merge geometry never spans multiple rows) rather
than a fixed constant — wide enough to admit a real standard-cell library's
own deliberate overhang, but still bounded well below the die-sized
excursion a doubling/halving DBU defect produces, so the doubling/halving
regression this guard exists to catch is still rejected. sky130hd's cells
have no such overhang and are unaffected either way.

This closes the blocking half of issue #1331's "confirm the routed GDS is
DRC-clean" acceptance criterion for gf180mcu: **without** `request.power`,
the merge succeeds but the resulting GDS has unfilled standard-cell row gaps
(`klt drc --deck gf180mcu` reports `nwell.space.1` violations); **with**
`request.power`, the same design's merged GDS is `klt drc --deck gf180mcu`
clean.

**Reproducible output (issue #1367).** The merge writes with
`SaveLayoutOptions.gds2_write_timestamps = False`, so the merged GDS's
`BGNLIB`/`BGNSTR` record timestamps are always zeroed rather than stamped
with the merge's own wall-clock time — running the same request twice in a
row produces a byte-identical `gds_path`, not just a byte-identical
`def_path`.

**Stream dbu (issue #11211).** The DEF is read, and every repair pass runs,
at the tech LEF's own `DATABASE MICRONS` dbu (gf180mcu: `0.0005`); only the
finished stream is converted onto the dbu it is written at, in the
`dbu_refine` pass just before `gds_write` (unless recovering library geometry
the LEF grid rounds, below, already put the repairs on that dbu). That dbu is the family's
**required stream dbu** when it declares one -- `0.001` for gf180mcu, where
every GDS the install ships sits and whose native runset marks any other
dbu with a whole-cell `DBU` violation, so a merged `gds_path` now passes
that rule, and `0.00025` for asap7 (issue #12081), the grid its packaged
FinFET extraction deck measures at and refuses to rescale from
(`finfet_dbu_mismatch`), so a default route stream is one `klt extract`
and `klt lvs` can read -- and the tech LEF's own dbu otherwise (sky130
output is byte-identical to before). `request.output_dbu_um` overrides it in
either direction: a finer target is a lossless refinement, refused with the
offending coordinate or size when a scaled value would leave the signed 32-bit
coordinate range or a scaled shape would be wider or taller than
`2147483647` dbu; a coarser one is the exact rescale `klt rescale` performs,
refused likewise when any stored value is not a whole multiple of the ratio.
To keep a gf180mcu stream at the LEF's `0.0005`, request that `output_dbu_um`.
See [`output_dbu_um`](#request).

**Library geometry finer than the LEF grid (issue #12174).** A standard-cell
or macro GDS view may be drawn finer than the tech LEF's dbu: asap7's cells
are at `0.00025` um against a `0.001` um LEF, with vertices and label anchors
between the LEF grid points. The merge imports every view onto the LEF grid,
which rounds them, and refining the finished stream cannot restore them, so:

- when the stream dbu is **finer** than the LEF's and a cell the design places
  was rounded (the asap7 default), the views are merged a second time directly
  at the stream dbu, and those cells (geometry, labels and child placements)
  replace the rounded ones **before** the pin-marker and repair passes, which
  therefore judge the geometry that is written. What a pass draws still takes
  whole LEF database units. This can recover a cell whose geometry collapsed
  on the LEF grid. A view coordinate that would leave the signed 32-bit range
  at the stream dbu is refused, naming the view, cell and coordinate.
- if the written grid rounds a cell, `gds_view_rounding.status` is `"rounded"`
  and `warnings` names the view, cells and grid. When a common grid is
  available, the warning gives its `output_dbu_um` (for example, `0.00005`
  for a `0.00015` view and a `0.001` LEF).
- the merge refuses with a diagnostic naming the view, cell and grid if a
  cell loses all its drawn area on the grid used for the written hierarchy, or
  an off-grid standard-cell view defines a name already occupied by DEF
  geometry.

A view that merely *declares* a finer dbu while every coordinate sits on the
LEF grid rounds nothing and is not reported.

**Reader diagnostics (issue #9539).** KLayout's stream reader writes its
`Warning: ...` lines to file descriptor 1, outside Python's `sys.stdout`, so
the merge forwards them to **stderr** for the duration of every read: the
DEF read (issue #7202) and each standard-cell or macro GDS view read,
including the scratch round trip that keeps the merged DBU (issue #1090).
Under `--format json` stdout stays one JSON document, and the diagnostic is
not dropped; under `--format text` the same lines are on stderr (they are
diagnostics, not report content). A stream the reader reads silently prints
nothing on either stream. See
[`docs/json-contract.md`](../json-contract.md)'s "Error shape".

**Downstream `klt extract`/`klt lvs` pin promotion (issues #1385, #1390).**
The merge flattens the whole design into the top cell, so a subsequent `klt
extract --top-cell-pins` cannot tell a genuine DEF `PINS`-section top-level
port from an internal DEF `NETS`-section connection point — both land "in
the top cell" once flattened. `klt extract --def-pins <def_path>` (passing
this stage's own `def_path`) is the fix: it derives the genuine top-level
port set directly from the DEF's own `PINS` section, no hand-derived `--pins`
list needed. See [`docs/cli/extract.md`](extract.md)'s "DEF→GDS-merged
layouts" and "DEF-derived declared pins" sections for the full mechanism.

### ASAP7 via-pad trim on large blocks (`via_pad_max_placements`, issue #11779)

`via_pad_trim` edits and re-checks the geometry around each placed `VIA_*`
cell, so it has a placement bound: **100,000** top-level via placements (array
elements counted) by default. Set `request.via_pad_max_placements` to move it.
`--from-def` reads the same key, so a committed routed DEF can be re-merged
with the pass without re-routing:

```json
{ "via_pad_max_placements": 1000000 }
```

Above the bound `via_pad_trim.status` is `"skipped"` and `reason` names the
count, the bound and this key. No pad is trimmed or shrunk, no M1 repair runs
(the `m1_*` counters are absent) and the layout is untouched.
`via_pad_trim.tip_check` still runs, so the residual tip violations are
counted; it took 7 s at 200,000 placements.

**Expected cost of raising the bound.** These are wall times of the whole
pass on a synthetic layout where every repair fires (one tile of 12 via
placements in it shrinks, drops, extends and retracts metal and leaves tip
violations behind), so it is likely denser in work than a routed block:

| Top-level via placements | `via_pad_trim` | Peak RSS of the process |
| --- | --- | --- |
| 16,000 | 22 s | not measured |
| 64,000 | 108 s | 0.4 GB |
| 200,000 | 9 min | 1.0 GB |
| 782,000 | 53 min | 3.7 GB |

The host was a shared 16-vCPU worker at load 10 to 28, and the largest run got
about half a core, so plan for tens of minutes at that size and set any flow
timeout to match. The pass runs on one thread.

The M1 repairs read each conductor whole, because the spacing rules depend on
edge length. A landing on a long merged M1 polygon, such as a follow-pin rail
with its cell stubs, therefore costs in proportion to that polygon's length,
and on a square block whose rails span it the total grows faster than linearly
(about n^1.5). At 6,144 placements the pass took 20 s of CPU with 67 um rails,
44 s with 270 um rails and 153 s with 1,075 um rails.

### Passes, progress lines and the record file (issue #10927)

On a block of about 660,000 DEF components the merge ran for about 94 minutes
on one thread, wrote nothing to stderr but the reader's warnings, and was
ended by an external `timeout`, with no word on the pass it was in. The merge
now names every pass twice: on stderr as it runs, and in a record file it
writes ahead of each pass. Neither needs a flag, and neither changes stdout,
the report, the exit codes or the merged GDS.

**The passes of the merge**, in the order it runs them (a full `route` run
[goes on to name the steps after it](#after-the-merge-issue-11743)):

| Pass | What runs |
| --- | --- |
| `def_read` | The routed DEF, with its LEF files and layer map, into a layout. |
| `library_merge` | The standard-cell and macro GDS views into that layout, then the top cell's tree into the layout the repairs run on. |
| `single_pin_nets` | [Unrouted single-pin net names](#unrouted-single-pin-net-names-issue-1488) stamped onto the merged geometry. |
| `merge_checks` | The empty-/orphan-cell check and the `DIEAREA` bounds check. |
| `min_area_repair` | The [minimum-area repair](#minimum-area-repair-issue-2139). |
| `power_stack_repair` | The ASAP7 power-stack repair. |
| `m4_grid_repair` | The ASAP7 M4 track-grid repair. |
| `via_pad_trim` | The ASAP7 via-pad trim, with its `tip_check` and `router_fill_scan`. |
| `dbu_refine` | The finished stream's conversion to the selected dbu, either a lossless refinement or an exact coarsening (see [`output_dbu_um`](#request)). |
| `gds_write` | The merged GDS, and the check that it exists and is not empty. |

**stderr.** Each pass writes a `started` line when it begins and a `finished`
line with its elapsed seconds when it returns, flushed at once, on the full
flow and on `--from-def` alike and in both `--format` values:

```
klt place-and-route post-route: def_read started (0s total) -- the heartbeat may stay silent until it returns: KLayout calls hold the interpreter lock
Warning: No mapping for purpose 'OUTLINE' - layer is ignored (line=6, cell=, file=gcd.def)
klt place-and-route post-route: def_read finished in 811.4s (811s total)
klt place-and-route post-route: library_merge started (811s total) -- the heartbeat may stay silent until it returns: KLayout calls hold the interpreter lock
klt place-and-route post-route: library_merge finished in 96.2s (907s total)
klt place-and-route post-route: single_pin_nets started (907s total)
klt place-and-route post-route: single_pin_nets finished in 3.1s (910s total)
klt place-and-route post-route: merge_checks started (910s total)
klt place-and-route post-route: merge_checks finished in 20.6s (931s total)
klt place-and-route post-route: min_area_repair started (931s total)
klt place-and-route post-route: min_area_repair still running (60s in stage, 991s total)
klt place-and-route post-route: min_area_repair finished in 1204.7s (2136s total)
klt place-and-route post-route: power_stack_repair started (2136s total)
klt place-and-route post-route: m4_grid_repair started (2150s total)
klt place-and-route post-route: m4_grid_repair found 1204 targets
klt place-and-route post-route: m4_grid_repair still running (60s in stage, 2210s total) -- 412/1204 targets
klt place-and-route post-route: m4_grid_repair finished in 96.3s (2246s total) -- 1204/1204 targets
...
klt place-and-route post-route: gds_write finished in 14.9s (2251s total)
```

`total` counts from the start of the merge. A pass open for longer than 30 s
gets a `still running` line per interval, naming it and the seconds it has
taken. A pass that learns the size of its job before doing it says so first
(issue #11644): once its scan of the merged M4 is done, `m4_grid_repair`
writes `m4_grid_repair found <n> targets` before it repairs the first, so a
run ended inside the repairs still records how many there were, and its
`still running` and `finished` lines then end in `-- <done>/<n> targets`: `def_read`, `library_merge`, `dbu_refine` and `gds_write` are native
KLayout calls that hold the interpreter lock, so their `started` line says
that no heartbeat is expected until they return: the silence is not a hang
signal, and a `finished` line that never comes is. A pass that raises still
gets its `finished` line (the pass closed), then the error. Progress never
changes how a merge ends: a stderr nobody reads, or a pipe that is full,
drops the line it cannot take instead of waiting, as for
[`klt extract --progress`](extract.md#progress-and-timing-issue-3181).
KLayout's own [reader diagnostics](#defgds-merge) keep their place between
the lines. Under `--format json` stdout stays the one envelope. When a pass
fails, its lines are on stderr ahead of the error envelope, which remains the
last object that starts at column 0
([`json-contract.md`](../json-contract.md), "Error shape").

**The record file.** `<GDS stem>_post_route_progress.json` sits beside the
merged GDS: `<top>_post_route_progress.json` for the flow,
`<top>_from_def_post_route_progress.json` for `--from-def`, so a re-merge
never overwrites the flow's record. It is rewritten before every pass starts
and again when the pass returns, each time written whole and renamed into
place, so a kill mid-write leaves the previous record intact:

```json
{
  "schema_version": 1,
  "step": "def_to_gds_merge",
  "status": "in_progress",
  "hdl_toplevel": "gcd",
  "gds": "gcd.gds",
  "pid": 424242,
  "started_at": "2026-12-08T14:02:11.019624+00:00",
  "updated_at": "2026-12-08T14:31:35.161330+00:00",
  "elapsed_s": 1764.1,
  "current_pass": "min_area_repair",
  "passes": [
    {"pass": "def_read", "elapsed_s": 811.4},
    {"pass": "library_merge", "elapsed_s": 96.2},
    {"pass": "single_pin_nets", "elapsed_s": 3.1},
    {"pass": "merge_checks", "elapsed_s": 20.6}
  ]
}
```

| Field | Meaning |
| --- | --- |
| `current_pass` | The pass that is running; `null` between passes, and once the run has returned. |
| `passes[]` | The finished passes, in the order they finished, each with its `elapsed_s`. |
| `status` | `in_progress` until the merge returns (`--from-def`) or the whole run does (a full `route`); then `complete`, or `failed` with an `error` message when it raised, before its first pass included. |
| `pid` | The process that wrote the record. |
| `gds` | The file the record describes, by name, in the record's own directory. |
| `started_at`, `updated_at`, `elapsed_s` | When the merge started, when the record was last rewritten (UTC), and the seconds between the two. |
| `step` | Always `def_to_gds_merge`, the step that opens the record; `current_pass` says what is running. |

A record a merge cannot write is dropped, never raised: the merge ends as a
merge whose record was written does.

**A run ended by SIGTERM or SIGKILL** leaves the record as the last pass
boundary wrote it: `status: "in_progress"`, `current_pass` naming the pass
that was running, `passes[]` what finished before it. The merge installs no
signal handler on purpose. A Python handler runs only between bytecodes, so
inside one long native KLayout call it would wait for the call to return, and
`timeout`'s SIGTERM would no longer end the process at once. `pid` tells a
later reader whether that process is still alive.

Such a run does not read as success. The report is written only after every
pass has returned: killed inside one, `klt` has printed nothing on stdout, so
there is no report to read, and before `gds_write`, the merge's last pass, no
GDS either. The shell sees the signal (`timeout` reports exit `124`). A wrapper
around `klt` that writes its own report on any exit writes it from an empty
stdout; check the exit status and the record before reading such a file.
[`--resume`](#resuming-an-interrupted-run---resume-issue-4411) re-enters at
the merge, which rewrites the record from its first boundary.

#### After the merge (issue #11743)

A full `route` run has more work after its merge, and one reported run spent
7 h 17 min there on one thread with nothing on stderr until a job ceiling ended
it. These steps are passes of the same record and the same stderr lines, after
`gds_write`. The merge's passes and their times stay in the record.

| Pass | Runs when | What runs |
| --- | --- | --- |
| `pin_connectivity_audit` | Every `route` run | The [pin connectivity audit](#pin-audit-time-limit), within its time limit. |
| `well_overlap_check` | Every `route` run | [`physical_only_well_overlap`](#response); returns at once when it is `"skipped"`. |
| `spef_extraction` | `post_route_spef` | With `post_route_spef_engine: "openrcx"`, one OpenROAD session on the routed DEF, with no lines of its own. Otherwise `klt extract --parasitics` on the merged GDS, with its own `klt extract: <stage> started` / `finished` lines and heartbeats ([stages](extract.md#progress-and-timing-issue-3181)). A `parasitics_compute` heartbeat names its [phase and completed/total count](extract.md#phases-inside-parasitics_compute-issue-12168). |
| `spef_sta` | `post_route_spef` | The second OpenROAD session: `read_spef`, the reports and any `sdf_time_unit` conversion. |
| `sdf_write` | `post_route_sdf` | `write_sdf`, inside `spef_sta`, including the delay calculation it triggers. It finishes, and is listed, before `spef_sta`. |
| `split_cuts_drc` | `power.split_cuts_drc` applies | The split-cut DRC rules on the merged GDS. |
| `timing_models` | `request.macro_views` with swept corners or boundary data constraints | One OpenROAD session per swept corner, plus a clean `pdk.corner` session when the run uses boundary data constraints. |

A step that does not run is not listed. `--from-def` returns after its merge:
its record holds the merge's passes only. A step that raises is left as
`current_pass` in a `failed` record, and the error envelope carries it as
[`error.step`](#failures-after-the-route-stage-issue-9493) (for `sdf_write`,
`error.step` is `spef_sta`).

`klt` sees `write_sdf` begin and end through two files the session's script
creates in a hidden `.klt-markers-*` directory made for that session beside the
SDF, and removed when it returns. The pass's `elapsed_s` is the time between
the two files' own timestamps. Failing to create one loses the narration, never
the SDF. The engine's own output stays in its
[retained log](#retained-openroad-logs).

**A job ceiling must allow for all of it.** The GDS exists when `gds_write`
finishes, but the run is not done: budget the audit (up to its limit), then,
with `post_route_spef`, the extraction and the timing session, which have **no
time limit** (`stage_timeout_s` bounds the four stages only). **There is no
measured SPEF runtime at the reported size** (3.46 mm square, 607,305
polygons, 58,227 routed signal nets) for the default engine;
[OpenRCX](#extracting-with-openrcx-post_route_spef_engine-issue-12654) reads the
DEF instead of that geometry. The record of a run ended at its ceiling
says which of these steps it was in and how long the earlier ones took.

## Hard-macro placement (`request.macros`)

`lef` stays required here: the LEF-less (blackbox-only) macro declaration is
`klt synthesize`-only (issue #5612), and a LEF-less entry is a request error.

Issue #438 (Epic #393 Phase 2 Capability A) turns the "macro placement" line
in "Out of scope" below into an additive request field, closing that gap
exactly the way its own note anticipated. `request.macros` is an optional
array of hard-macro instances — e.g. a LEF abstract
[`klt lef-abstract`](socket-check.md#lef-translation) emitted from an analog
block — each fixed at a caller-given location during the `"floorplan"`
stage, via OpenROAD's own `place_macro -macro_name <instance> -location {x
y} -orientation <orientation> -exact` (verified live against a real
`openroad/orfs` container's own `help place_macro` usage string; `-exact`
places at exactly the given location rather than snapping to the nearest
legal site). Never OpenROAD's automatic macro placer (`rtl_macro_placer`) —
a socket-driven macro's location is a caller decision, not something to
optimize away.

OpenROAD reads each macro LEF before `read_verilog` and `link_design`.
If the netlist instantiates module `Y` and the vendor LEF declares `MACRO X`,
set `"cell": "Y"` on that instance's entry. Klt writes a copy in the run
directory with `MACRO Y` and its closing `END Y`, preserving the vendor file,
`FOREIGN`, and pin names. The netlist port list must match the LEF pins.
Any supplied Liberty or GDS view must already name the cell used in the design.

For each derived LEF, `provenance.derived_macro_lefs[]` records the vendor
`lef_master`, netlist `cell`, `filename` in the run directory, and `sha256:`-prefixed
`content_hash`. The accompanying `{path, scope}` locates the file relative
to the request’s repository. The response’s `macros[].lef` identifies the source LEF.
A request the joint floorplan/PDN pre-flight rejects removes the derived LEFs
it wrote again, so a fresh `outputs.dir` stays as it was and the retry reports
the request error.

| `macros[]` field | Type | Description |
| --- | --- | --- |
| `instance` | string | The RTL/netlist instance name this macro placement applies to, written as OpenROAD names it. A name with escaped brackets (generate-loop instance) takes a **single** backslash per bracket, e.g. `top/blk/gen\[0\].inst`; the same brace-quoted string reaches both `place_macro` and the macro PDN grid. The old three-backslash workaround no longer works. Required, and must be unique across the array — a different thing from `cell` below, the *master* name, since a design may place several instances of one master. |
| `lef` | string | Path to the macro's LEF abstract (e.g. `klt lef-abstract`'s own `output`). Required; must declare exactly one `MACRO`. Resolved relative to the request file's own directory. |
| `x_um` / `y_um` | number | The macro's lower-left corner, in micrometres, in `place_macro -location`'s own coordinate space. Both required. |
| `orientation` | string | One of `R0` (default) `R90` `R180` `R270` `MX` `MY` `MXR90` `MYR90` — OpenROAD's own orientation vocabulary. |
| `gds` | string \| omitted | The macro's own GDS view. When given, merged into the final `gds_path` alongside the standard-cell GDS view (same "0 missing/orphan cells" check). A cell the view names like one already merged — a routed block used as a macro carries the library masters it placed (issue #11290) — is reused when the two definitions agree (same geometry, labels and child placements), so nothing is laid over it. A different definition is kept beside the first as `<name>$<n>`, referenced only by the view that carries it. Such a generated name skips every name that a macro or `external_cells` view spells out, including one it only references, so it never satisfies that view's unresolved reference. Two different definitions of one declared macro master are an error naming the cell and both files, since the DEF places a single definition of that name. Another view's own cell that happens to carry a declared master's name never fills that master, whatever the order of the entries and also when the master is LEF-only: unless it matches the master's own view, it is kept as `<name>$<n>`. When every entry naming a master omits it, that master's cell is expected to stay empty in the merged GDS — not an error — for a caller only after this issue's own DEF-level placement/obstruction verification. A master shared by several placements has a physical view as soon as one entry declares `gds`, and every declared file must then define it: a file that leaves the master empty or lacks it is an error naming the file and the master, even when another entry's file or the standard-cell GDS carries a cell of that name. A cell that the standard-cell or `external_cells` GDS explicitly defines as empty counts as already merged too, so a macro's different cell of that name is renamed, not laid into it. A leaf that the view explicitly defines with no shapes or instances, at any depth below that master, stays empty without error (issue #12389). An unresolved GDS reference still fails the check, as does a master the DEF places directly that draws nothing, even through its children, unless every entry naming it omits `gds`. |
| `cell` | string \| null \| omitted | Netlist module name. Omitting it — or giving an explicit `null`, which means the same in all three verbs that take `macros` — uses the LEF’s own `MACRO` name. A different name binds the LEF to that module for this run. |
| `lib` (alias `liberty`) | object\<string, string\> \| omitted | Additive field (issue #2635), the same per-corner liberty map `klt synthesize`/`klt sta` accept: `{"<corner>": "<path>"}`, with a reserved `"default"` fallback key. `read_liberty`'d alongside the standard-cell liberty in every stage (the floorplan stage's own load, and every later stage's post-`read_db` reload) and in the `post_route_spef` session (issue #9322), at whichever corner each stage runs, and once per swept corner in the post-route multi-corner sweep (issue #9340) — a macro `lib` map with no entry for the corner a session runs at (and no `"default"`) is an error naming the macro, the corner, and the keys that are available: at request validation, for `pdk.corner` and for every corner the sweep covers, before any stage runs (issue #9346). **Timing-driven stages need an output-transition table on every output arc** (issue #10204): each file resolved for the run's corner and for every swept corner is checked before any stage runs, and an output-pin `timing()` group that states `cell_rise`/`cell_fall` with no matching `rise_transition`/`fall_transition` is a `PlaceAndRouteError` (exit 1) naming the file, cell, pin, related pin and missing table(s) — per resolved file, so a per-corner map can fail on one corner's file alone. A pin declared inside a `bus()` or `bundle()` group is read the same way (issue #11223), whether the `timing()` group sits on the inner pin or on the group itself, and the inner pin takes the group's `direction` when it states none — the shape the sky130 SRAM macros use, `bus(dout0)` with `direction : output` and the `clk0` arc on `pin(dout0[31:0])`; the line names it `output pin 'dout0[31:0]' (bus 'dout0')`, or `output bus 'dout0'` for an arc on the group. OpenROAD otherwise reads such a delay-only arc without complaint, `floorplan` passes, and the `place` stage ends in exit 139 whose only hint is `sta::GateTableModel::driveResistance` in a stack trace; add the transition tables or drop the delay tables. A file the check cannot parse is left to OpenROAD as before. The check reads each file with its `include_file` statements expanded, as OpenSTA does: an included name is relative to the directory `klt` runs in (not to the including file), and included files cannot include further files. Omitted leaves every stage script and the sweep script byte-identical to before this field existed; the instance is still placed and merged into the GDS exactly as it was. |
| `halo` | number \| object \| omitted | Additive field (issue #2635). A keep-out margin around the macro, in micrometres: either one non-negative number (uniform on all four sides) or an object naming any of `left`/`right`/`top`/`bottom` (each defaulting to `0`). Honored two ways during `"floorplan"` — see "Macro halos" below. Omitted emits neither and leaves the floorplan/PDN Tcl byte-identical. |
| `pg_pin_stubs` | boolean \| omitted | Additive field (issue #11122), default `false`. Draw a same-layer stub from the power grid into each of this macro's boundary `USE POWER`/`USE GROUND` pins, and give the macro no macro PDN grid. Needs `request.power` and a supply pin with `PORT` geometry. See "Macro supply pins" below. |
| `keepout` | number \| object \| omitted | Additive field (issue #5313). Same shape and validation as `halo`, but **placement-only**: it widens the `create_blockage` rectangle around the macro and never reaches `define_pdn_grid`, so it is not subject to pdngen's halo limit (`PDN-0008`), needs no `request.power`, and needs no power pin in the LEF. When a macro declares both, each side of the single blockage is `max(halo, keepout)`; the PDN halo stays `halo` alone. Omitted leaves the Tcl byte-identical. The blockage binds the placer only: `tapcell` reads neither `halo` nor `keepout`, so tap cells, and the end caps at cut row ends, can land inside it (issue #10925) — `power.placed.tapcells_in_blockage`/`endcaps_in_blockage` count them. See "Macro keep-outs" below. |
| `require_pins_on_track` | boolean \| omitted | Additive field (issue #10922). `true` fails the `floorplan` stage, before placement starts, when a routing track crosses none of the figures of any checked pin of this macro — the condition the detailed router reports as `DRT-0418`, for a pin it may then fail to connect. The error names the macro and the pins and carries the report in `error.macro_pin_tracks` with code `macro_pins_off_track`. Omitted (`false`) reports the pins in `stages[0].macro_pin_tracks` and `warnings` and changes nothing else: the origin is never moved. See "Macro pins on routing tracks" below. |

The merge can reorder elements when writing GDSII. To isolate record order
during verification, run [`klt restore-cells`](restore-cells.md) on the
finished layout with the macro's original `gds` view as `--source`. This
optional step writes a separate copy after checking that the selected cells
are unchanged and the entire layout compares equal at zero tolerance.

**Macros without a GDS view.** If every placement of a master omits
`macros[].gds`, the merge still succeeds, and the master is normally empty in
the merged GDS. Both `route` and `--from-def` add one `warnings[]` entry per
placed master left empty this way. There is no entry when the standard-cell
library GDS draws the master itself. With `external_cells` or
`pdk.io_library`, the merge never takes a macro master from a cell library
view, so the master stays empty and is reported.

A routed via on a LEF pin of an empty master can leave an isolated landing pad
without the pin metal. On ASAP7 that can change which spacing rule applies.
For example, the deck can flag `M3.S.6` even when `via_pad_trim.tip_check`
is clean because that check covers only S.2–S.5. To include the pin metal,
supply the matching GDS view on any one placement of the master.

`post_route_spef` consumes the same `lef`: its extraction abstracts every
declared macro whose pins `klt extract` can resolve (issue #9312), so the GDS
hierarchy a `gds` view merged is never searched for devices, and abstracts the
platform's standard cells as well (issue #9324) — see "Hard macros are
abstracted" under "Post-route SPEF STA" below. Not on a FinFET deck (`asap7`),
where `klt extract` refuses the abstraction and the macro is extracted flat
(issue #10309).

**Macro-pin routability cross-check (#464).** A macro LEF pin that `klt
lef-abstract` emitted with no `PORT` geometry at all (a pin whose declared
layer is not a routing-type tech-LEF layer — e.g. a device gate pin on bare
poly, see [`klt lef-abstract`'s "Pins"](lef-abstract.md#pins) section, and
that command's own `unroutable_pins[]` echo) is validated by this command
**before** OpenROAD is invoked: for each declared macro, this command reads
the macro LEF's own `PIN` blocks and, for every pin with no `PORT`, does a
best-effort scan of the netlist's own named port connections for that
instance (`.PIN(NET)`, the form every real synthesis tool emits for a
blackbox instance). A `PORT`-less pin actually wired to a non-empty net is
rejected with a specific application error (exit `1`) naming the macro
instance, pin, and net — never surfacing only as OpenROAD's opaque
`GRT-0029` several stages into a real run. A `PORT`-less pin the netlist
leaves unconnected (or never names in that instantiation's own port list)
is **not** an error — an internally-terminated node is a legitimate macro
state. The netlist scan is deliberately conservative: when the specific
`<MACRO> <instance>( ... )` instantiation cannot be confidently located
(e.g. a positional-connection instantiation, or a placeholder/non-Verilog
netlist), the cross-check is silently skipped for that macro rather than
risk a false positive or negative — OpenROAD's own `link_design` remains
the authority on whether the netlist and LEF actually agree structurally.
Discovered during Epic #393 Phase 3 (#456); see #464 for the full repro.

### Macro halos (`macros[].halo`, issue #2635)

A declared `halo` is honored two ways in the `"floorplan"` stage, both after
`place_macro` (a halo needs the macro's own placed footprint, which only
exists once it has a location):

1. **Placement** — a `create_blockage` over the macro's own footprint
   (its LEF `SIZE`, swapped for a rotated `orientation`) expanded by the
   halo on each side, keeping standard cells (and the detailed placer's own
   legalization) out of the margin so the macro's pins stay reachable and
   its edges are not abutted by logic. It is dropped for the `"route"`
   stage's `filler_placement` call only, so physical-only fillers do fill
   under it (issue #10894; see "Macro keep-outs" below).
2. **Power delivery** — only when `request.power` is also given: a
   `define_pdn_grid -macro -halo ... -grid_over_boundary` /
   `add_pdn_connect` pair per halo'd macro, connecting the macro's own
   `USE POWER`/`USE GROUND` LEF pins (whichever routing layer their `PORT`
   geometry is actually on — read from the LEF, never asked for in the
   request) up to the next strap layer above it in `power.straps`. A pin
   layer that is not itself a strap layer (e.g. `met3` with straps
   `met1`/`met4`/`met5`) connects to the lowest strap above it, so no core
   strap is needed on the pin layer (issue #4703). "Above" is the order of
   the tech LEF's `TYPE ROUTING` layers, not the number in the layer name:
   on sg13g2, `TopMetal1` is above `Metal5`, so a `Metal2` pin layer with
   the `sg13g2` preset connects to `TopMetal1` (issue #11123). A pin layer
   with no strap above it in that order (including one the tech LEF does not
   declare as a routing layer, or a tech LEF no order can be read from) is a
   named request error. This is
   the `v1` exclusion `request.power`'s own docstring has flagged since
   issue #1091 ("a design with hard macros needs a caller-supplied macro
   halo/grid spec"), closed by this field.

**Macro PDN `-instances` selection, live-verified (issues #5302, #12384,
OpenROAD 26Q3-1510-g6cb3f2b704).** `define_pdn_grid -macro -instances` is a
list of Tcl **regular expressions**, not names or globs: pdngen runs `regexp
$pattern [$inst getName]`, unanchored, over every instance, and an instance
stays with the first grid that claims it. Each macro PDN grid therefore emits
its db name regex-escaped and anchored (`^u_sub/u_mem$`), so it selects that
instance and no other, in any `macros[]` order. A bare `u_sub/u_mem` would also
match `u_sub/u_mem_b`, leaving the second macro's grid uncreated (`PDN-0182`,
then `PDN-0217` "No grid found"), and an unescaped `.` in
`g_bank\[0\].u_mem` would also match `g_bank\[0\]_u_mem`. For the db name
`g_bank\[0\].u_mem` (one backslash before each bracket) the emitted word is
`^g_bank\\\\\\[0\\\\\\]\\.u_mem$`: the Tcl list parse halves the backslashes
before the regex sees them.

A `PDN-0231` ("not connected to any power/ground nets") followed by `PDN-0217`
is *not* a selection failure: it reproduces for a plain instance name whose
macro supply pins no `add_global_connection -pin_pattern` matches. Add a
`power.global_connections` rule for those pin names (issue #10923; see
"Hard-macro supply pins"). A `halo` wider than the row cut fails separately
with `PDN-0008`. Widen `library.tapcell.row_cut_halo` when using a tap master.
For a tapless library, supply a DEF with a wider cut or reduce the PDN halo
(see "Row cut around a hard macro").

A `halo` with no `request.power` in the same request gets only the
placement blockage — a geometry-only run has no PDN grid to extend a macro
grid from in the first place. A `halo` whose macro LEF declares no `SIZE`,
or no power/ground pin with `PORT` geometry (when `request.power` is also
given), is a named request error — never a halo silently skipped, since
that would honor it in the response and not in the actual run.

### Macro supply pins (`macros[].pg_pin_stubs`, `power.macro_pg_pins`, issue #11122)

The macro PDN grid a `halo` declares can only drop **via stacks** onto a
macro's supply pins. A small pin on the macro boundary, on a lower routing
layer, with `OBS` above and below it, has no such access: pdngen fails with
`PDN-0006 ... is blocked by obstructions on ...`. Without a macro grid, a core
strap on the pin's layer stops short of the pin and the run still succeeds.
The only way in is sideways, on the pin's own layer.

#### Drawing the stubs

```json
{
  "macros": [
    {"instance": "u_adc", "lef": "adc.lef", "x_um": 40, "y_um": 40,
     "pg_pin_stubs": true}
  ],
  "power": {
    "straps": [
      {"layer": "Metal1", "width_um": 0.44, "pitch_um": 7.56, "followpins": true},
      {"layer": "Metal2", "width_um": 0.5, "pitch_um": 30, "offset_um": 10},
      {"layer": "Metal5", "width_um": 1.6, "pitch_um": 30, "offset_um": 10}
    ]
  }
}
```

After `pdngen`, in the `"floorplan"` stage, each supply pin of such a macro
that no wiring of its net touches gets one **straight** stub on the pin's
layer, as wide as the pin edge, from that edge outward into the nearest wiring
of the same net. It is written to the DEF as `SPECIALNETS` wiring
(`SHAPE BLOCKWIRE`). The rules:

- **The stub starts from wiring on the pin's own layer** (a strap, ring or
  rail `pdngen` drew). klt adds no vias: put a strap of that layer in
  `power.straps`, and `pdngen` ties it to the rest of the grid. A top-level
  pin of the net that has no such wiring under it is not a starting point, and
  abutting one does not count as connected.
- That wiring must lie straight out from a boundary edge of the pin. A strap
  running **along** the edge (a vertical strap beside a left or right pin)
  always qualifies. A strap running **into** the edge must overlap the pin
  across its width by at least the layer's minimum width, so set the strap's
  `offset_um`/`spacing_um` to line it up with a top or bottom pin.
- The path must be clear, at the layer's minimum spacing, of other nets'
  wiring and via pads, other instances' pins and obstructions, routing
  obstructions and top-level pins. The pin's own macro is exempt: the stub
  stays outside its footprint.
- A pin that cannot be connected is reported (below) and named in
  `warnings`; the run goes on.
- On a layer the standard cells also draw on (such as `met1`/`Metal1`), a
  placement blockage is added under each stub so no cell lands on it.
- A `pg_pin_stubs` macro gets **no** `define_pdn_grid -macro`, even with a
  `halo`: the stubs are its supply connection, and `halo` then only keeps
  standard cells out. A pin reachable from above needs `halo` without
  `pg_pin_stubs`.

Omitting the field, or `false`, leaves the generated Tcl unchanged.

#### The contact check

Every `request.power` run with macros checks, on the DEF it wrote, that each
macro `USE POWER`/`USE GROUND` pin is touched by wiring of its own net: a
routed or special-net shape or via pad on the pin's layer that overlaps or
abuts a `PORT` shape (a corner-to-corner meeting does not count). This runs
whether or not `pg_pin_stubs` is used. The result is `power.macro_pg_pins`:

| Field | Type | Description |
| --- | --- | --- |
| `status` | string | `"measured"` or `"unmeasured"`. |
| `reason` | string \| null | Why the check could not be made (no DEF at `"floorplan"`, a truncated DEF, an unreadable LEF, ...). |
| `untouched` | array \| null | `{instance, pin, net}` for each supply pin no wiring of its net touches; `net` is `null` for a pin on no net. `[]` means every one is touched. `null` exactly when `status` is `"unmeasured"` — never an empty list. |
| `stubs` | array | One `{instance, pin, outcome, net, layer, bbox_um, reason}` per supply pin of a `pg_pin_stubs` macro; `[]` without any. `outcome` is `"drawn"`, `"already_connected"` or `"failed"`. |

`power.macro_pg_pins` is `null` when the request has no `request.power` or no
macros. Failed stubs, untouched pins and an unmeasured check each add a
`warnings` entry; `status` and the exit code do not change. The floorplan
stage entry keeps the stub outcomes as `macro_pg_stubs`.

The check says that metal reaches the pin, not that the pin is powered: it
does not follow the net back to a supply. Run `klt drc`/`klt lvs` on the
merged GDS for the signoff verdict.

### Macro keep-outs (`macros[].keepout`, issue #5313)

`halo` couples two things: the placement blockage and the PDN macro-grid halo.
pdngen rejects a halo beyond a small limit (about 2.3 µm on the reproducer
chip), so a halo cannot be widened enough to keep standard cells off a macro's
pin edges. `keepout` is the placement half only: one `create_blockage` over
the macro footprint plus the keep-out, emitted after `place_macro` in the
`"floorplan"` stage. With both fields set, each side of the blockage is
`max(halo, keepout)`; `define_pdn_grid -halo` still receives `halo` alone.
A `keepout` whose macro LEF declares no `SIZE` is a named request error.

```json
{"instance": "u_sram", "lef": "sram.lef", "x_um": 10, "y_um": 10,
 "keepout": {"left": 8, "right": 8}}
```

The response echoes the applied value under `macros[].keepout`
(`{left, bottom, right, top}` in µm, `null` when omitted). Whether a keep-out
lowers `GRT-0116` overflow on a given chip is a measurement, not a guarantee.

**Which field moves what around a macro (issue #10203).** `macros[].halo` is
the PDN margin: it is the halo `define_pdn_grid -macro` keeps the core grid
off the macro by, and it also contributes to the placement blockage, so
placer-movable standard cells stay out of that ring. `macros[].keepout`
affects only placement — it widens the one `create_blockage` around the
macro and never reaches pdngen. Neither moves the row cut: `tapcell` cuts
every row that meets the macro at OpenROAD's own 2 µm by default and puts an
end cap at each cut end, wherever the halo and keep-out put the blockage.
The row-cut setting, `library.tapcell.row_cut_halo`, controls where those
cut rows and their end caps end up; see ["Row cut around a hard
macro"](#row-cut-around-a-hard-macro-librarytapcellrow_cut_halo-issue-10203)
below.

**The blockage does not restrict `tapcell` (issue #10925).** The one
`create_blockage` keeps *placer-movable logic* out of the ring; `tapcell`
reads neither `halo` nor `keepout`. It cuts only the rows that meet the
macro and fills every other row at its pitch, straight through the
blockage, and the tap nearest the macro in a cut row's piece sits between
the cut and the blockage's edge. Tap cells along the rows, as well as the
end caps at the cut row ends, therefore land inside the blockage — for
`halo` exactly as for `keepout`. Placement is deliberately unchanged: tap
cells are well ties, and dropping the ones under the blockage could leave
logic near the macro too far from a tie (inferred, not measured). The
response says when it happens. `power.placed.tapcells_in_blockage` and
`power.placed.endcaps_in_blockage` count the instances whose footprint (DEF
placement point plus the master's LEF `SIZE`) overlaps a blockage
rectangle, and a nonzero count adds one `warnings[]` entry; `status` and
`power.placed.status` are unchanged. The control is
`library.tapcell.row_cut_halo`: with both axes at or beyond the keep-out,
`tapcell` cuts every row in the band and the blockage stays empty (on the
reporter's reproducer, 14 of 74 tap cells inside at the default cut, none
at `{"x_um": 8, "y_um": 8}`). It is a row cut, not a placement-only
keep-out — it removes the row pieces, standard-cell sites included.

**The blockage and the filler pass (issue #10894).** A placement blockage
keeps *logic* off the margin; it does not keep off the physical-only cells
`tapcell` and `filler_placement` insert — but only the second of those
honors it. `tapcell` cuts each row that meets the macro and puts an end cap
at the cut end and a tap cell inside the piece without looking at the
blockage, so a piece wider than the blockage can carry both with one site
between them, and `filler_placement` then leaves that site — and every other
site under the blockage — empty. Two gf180mcu cells one site (0.56 µm) apart
leave 0.16 µm between their implants: `klt drc --deck gf180mcu` reports
`nplus.space.1`/`pplus.space.1` while the route reads `status: "ok"` with
`route_drc_violation_count: 0`. The `"route"` stage therefore destroys the
blockages it wrote immediately before its `filler_placement` call and
re-creates them, unchanged, immediately after it: by that point nothing
movable is placed any more, the DEF and the checkpoint keep the blockage,
and every site of every cut row piece gets a filler. The generated
`pnr_<top>_route.tcl` shows the `odb::dbBlockage_destroy` loop, then
`filler_placement`/`global_connect`, then the floorplan stage's own
`create_blockage` line again. Only a blockage this flow wrote is touched —
one whose rectangle is a `macros[].halo`/`keepout` blockage and that is
hard, instance-less and without a density cap, exactly what
`create_blockage -region` creates — so a blockage a DEF floorplan brought in
keeps its attributes and its effect on the fill, and a request whose macros
declare neither field keeps byte-identical route Tcl. Live on a 4-bit
register beside a 22.4 x 25.2 µm macro with `keepout: 10` and the default
row cut (`tests/test_place_and_route_blockage_fill_live.py`): 4
`nplus.space.1`, 4 `pplus.space.1` and 1 `nwell.space.1` before, 0 after.

## Timing-driven/repair-iteration routing flags (`route_critical_nets_percentage`, `max_antenna_repair_iterations`)

Issue #939 (Epic #700 Phase 2's native-routing survey, `docs/design/
native-routing-survey.md` §4.1) audited `detailed_route`/`global_route`'s
own flag surface for a timing-driven or congestion-tuning mode not already
passed, and `repair_antennas`'s optional iteration count as a bounded
multi-pass alternative to the single-pass reroute #759 shipped.

**Methodology note.** Unlike issue #783's `clock_tree_synthesis` audit
(live `info body`/`help` introspection against a real `openroad/orfs`
container), no such container was reachable in this task's environment.
This audit instead reads OpenROAD's/OpenROAD-flow-scripts' own upstream Tcl
and C++ source directly (`The-OpenROAD-Project/OpenROAD`@`9b2de5c`/
`The-OpenROAD-Project/OpenROAD-flow-scripts`@`ef52564`, `master`, fetched
2026-08-13) — real and citable, but not independently container-verified,
and not cross-checked against the exact pinned build #783 used
(`26Q3-1080-gab6fd26351`). That audit established the original defaults of both
fields. The `detailed_route` flag audit and the `repair_antennas`
iteration finding below are the full record.

- **`global_route`** does carry a real timing-aware congestion knob,
  `-critical_nets_percentage <percent>` — the percentage of worst-slack
  nets given routing preference during congestion-removal iterations,
  force-reset to `0` internally whenever no timing data is loaded (never a
  silently-wrong result). Exposed as the optional
  `route_critical_nets_percentage` request field.
- **`detailed_route`** has **no** timing-driven or congestion-tuning flag
  at all — a genuine, cited negative result (every flag in its
  `sta::define_cmd_args` block was checked; none are timing-related).
- **`repair_antennas`** does carry a real `-iterations` flag, but OpenROAD's
  own source explicitly warns against using it once `detailed_route` has
  already run — exactly this stage's own call pattern — so a bounded
  multi-pass option is built at the **flow level** instead (mirroring
  OpenROAD-flow-scripts' own `MAX_REPAIR_ANTENNAS_ITER_DRT` loop shape):
  `max_antenna_repair_iterations` caps the number of
  `repair_antennas`/`detailed_route` pairs. With zero ratio margin, a
  successful `check_antennas -verbose` returning zero after a route (or
  on the loaded checkpoint) skips all remaining pairs. A failed check or
  an unknown result leaves the remaining repair budget available. With a
  positive `antenna_repair_ratio_margin`, every remaining pair runs because
  the candidate check measures only the ordinary LEF limits.
- **Inside** one `detailed_route` call, `-droute_end_iter` caps the router's
  own optimization iterations, and `-disable_via_gen` turns off on-the-fly
  via generation: `route_detailed_iterations` and `route_disable_via_gen`
  (issue #11677) pass both to every pass. See
  [Bounding detailed-route iterations](#bounding-detailed-route-iterations-route_detailed_iterations-route_disable_via_gen-issue-11677)
  for how that bound composes with the two above.

Each detailed-routing pass writes a separate DRC report and maze log (issue
#2089). Intermediate passes use `<top>_route_pass_<n>_drc.rpt` and
`<top>_route_pass_<n>_maze.log`, numbered from zero. The final pass keeps the
stable `<top>_route_drc.rpt` / `<top>_route_maze.log` paths, whether repair is
disabled, stops early, or reaches its cap. On early exit the last pass's
numbered artifacts supply the stable paths. A missing engine artifact
stays missing. Skipped passes have no checkpoints or operation markers.
The route entry in `stages[]` reports `antenna_repair_early_exit` only when
it skips work. For example, with a cap of five and a clean initial route
the field is `{"reason": "zero_antenna_violations", "last_pass": 0, "skipped_passes": 5}`.
The ordinary final antenna check, routing completeness, fillers and design
exports still run on the design from pass 0.
Each pass removes its old outputs before routing, so an append-style engine
cannot retain violations from an earlier run. Only the final report supplies
`route_drc_violation_count`; identical complete records within that report
count once, including repeated records emitted within a single engine pass.

The saved `<top>_route_metrics.json` is normalized after routing to contain
unique JSON keys and one authoritative `route__drc_errors` equal to that final
report count (`null` if the report is unreadable). Intermediate routing metrics
are scoped as `route_pass:<n>__<metric>` using OpenROAD's metrics-stage formatter;
the final pass keeps the ordinary keys. If the engine still repeats a key within
a pass, the last emitted diagnostic is exposed and **all** its values are kept
in the `klt__repeated_metrics` object as arrays, in emission order. Those arrays
and the per-iteration metrics describe engine history; `route__drc_errors`
is the distinct final-site count, never an accumulated engine counter.

### Antenna repair: candidate nets and a failing pass (issue #10015)

Before each potential repair, the flow runs `check_antennas -verbose` inside its own
`===KLT_ANTENNA_CANDIDATES_BEGIN===` / `===KLT_ANTENNA_CANDIDATES_END===`
stdout block, tagged `KLT_ANTENNA_REPAIR_PASS pass=<i> of <n>`. It is the
only evidence that names nets: `repair_antennas` prints counts alone
(`[INFO GRT-0012] Found 1 antenna violations.`, `[WARNING GRT-0243] Unable to
repair antennas on net with diodes.`). It costs one antenna check per pass;
with `max_antenna_repair_iterations: 0` there is no block, as before. The
post-repair `antenna_violation_count` comes from its own marked `check_antennas`
block. In the saved metrics, the pre-repair net and pin counts use
`route_pass:<i-1>__antenna__violating__nets` and
`route_pass:<i-1>__antenna__violating__pins`, where `i-1` is the index of the
route that the check measured. The post-repair counts use the unqualified
`antenna__violating__nets` and `antenna__violating__pins` keys.

`repair_antennas` re-runs global routing incrementally, and when that fails
the engine's error names neither the step nor a net. On the reported case
one request ends in `[ERROR GRT-0232] Routing congestion too high. Check the
congestion heatmap in the GUI.` on one run and `[ERROR ODB-0269] Unable to
open <bytes> to write markers` on the next. When the engine's own
`Error: <script>, <line> <code>` trailer lands on a `repair_antennas` call,
or on the `detailed_route` reroute that closes a pass, the route-stage
failure keeps its original diagnostic, exit status and `congestion`
evidence, and additionally carries:

- a `--` clause in `error.message`:

  ```
  openroad 'route' stage failed: [ERROR GRT-0232] Routing congestion too high. Check the congestion heatmap in the GUI. -- antenna repair pass 1 of 1 failed in `repair_antennas sky130_fd_sc_hd__diode_2`, which re-runs global routing incrementally, the antenna-violating nets entering the pass were (candidates; the engine reports the set, not which one failed): n1; `max_antenna_repair_iterations: 0` skips repair, leaving antenna violations in place
  ```

- an `error.antenna_repair` object next to `error.congestion`:

  ```json
  "antenna_repair": {
    "failed_step": "repair_antennas",
    "pass_index": 1,
    "pass_count": 1,
    "diode_cell": "sky130_fd_sc_hd__diode_2",
    "script_line": 23,
    "command": "repair_antennas sky130_fd_sc_hd__diode_2",
    "candidate_nets": ["n1"],
    "candidate_violation_count": 1
  }
  ```

| `error.antenna_repair` field | Type | Meaning |
| --- | --- | --- |
| `failed_step` | string | `"repair_antennas"`, or `"detailed_route"` for the reroute that closes the pass. |
| `pass_index` / `pass_count` | integer | Which `max_antenna_repair_iterations` pass failed, 1-based, out of how many were requested. |
| `diode_cell` | string | The `repair_antennas` diode of that pass. |
| `script_line` | integer | The 1-based line of the failing command in the stage's generated `pnr_<top>_route.tcl`. |
| `command` | string | That script line, verbatim. |
| `candidate_nets` | array\<string\> \| null | Nets with antenna violations at the start of the pass, in report order and deduplicated. A single entry identifies the sole antenna-violating net at that point. The reroute can diagnose a different net. `null` when the captured log contains no candidates block for that pass. |
| `candidate_violation_count` | integer \| null | The engine's own `Found N net violations.` for that block; `null` under the same condition. |

The message names at most 20 candidates inline (`(+N more)` after); the
object lists them all. A failure anywhere else in the route script — the
initial `global_route` or `detailed_route`, the post-repair check — adds
neither the clause nor the object: its message and envelope are unchanged.
Every `detailed_route` pass that returned before the failure is a
[checkpoint](#checkpoints-inside-the-route-stage-issue-11979) (issue #11979):
the same error carries `error.route_checkpoints` and ends in a further `--`
clause naming them, and `--resume --route-checkpoint 0` finishes the stage
from the clean initial route instead of routing it again with
`max_antenna_repair_iterations: 0`.

**Congestion-report path.** `-congestion_report_file` now reaches
`global_route` as a Tcl variable (`set klt_grt_congestion_report <path>`
near the top of the route script, then
`global_route -verbose -congestion_report_file $klt_grt_congestion_report`),
with the same destination and flags. The pinned engine stores that
argument's `const char*` without copying it (`GlobalRouter::
setCongestionReportFile`) and reads it back whenever a re-route saves
congestion (`GlobalRouter::saveCongestion`). A literal command word is
released once `global_route` returns, so that later read saw freed bytes:
the `ODB-0269` form above, and a report that was never written. A repair
failure that reaches that save now leaves its `*_route_congestion.rpt`, so
`error.congestion.global_route.overflow_regions` and `overflow_by_region`
are populated for it instead of `null`. `GRT-0232` itself is the engine's
own incremental-routing verdict and is unchanged.

**Live verification** (`main` at `ee6551ac4`, OpenROAD
`26Q3-1510-g6cb3f2b704`, sky130A `sky130_fd_sc_hd` / `tt_025C_1v80`).
Request: [tests/fixtures/place_and_route/antenna_repair_macro_square.lef](../../tests/fixtures/place_and_route/antenna_repair_macro_square.lef)
— a 345 x 345 um `blocked_gcell_macro`, met2-met5 obstructed throughout,
met1 notched behind two edge pins — as `u_blk` at `(69, 69)`, die `[0, 0,
500, 500]`, core `[10, 10, 490, 490]` (`floorplan.method: "explicit"`, site
`unithd`), netlist `module top(output wire out); wire n1; blocked_gcell_macro
u_blk(.L(n1), .R(n1)); sky130_fd_sc_hd__inv_1 u_t(.A(n1), .Y(out));
endmodule`, default `max_antenna_repair_iterations`. `n1` violates the sky130
met1/met2 side-area ratio around the macro (981.89 against 400); after the
diode is inserted its re-route ends with one overflowed, zero-capacity GCell
at the macro's top edge.

| Default-repair outcome, 24 runs per build | before | after |
| --- | --- | --- |
| `[ERROR GRT-0232]` in `repair_antennas` | 23 | 24 |
| `[ERROR ODB-0269]` naming garbage bytes | 1 | 0 |
| `*_route_congestion.rpt` present on the failure | 0 | 24 |
| `error.antenna_repair` naming the pass and `n1` | — | 24 |

Two samples of 12 runs per build: the first on an earlier notch-less
variant of the same macro, the second on the committed fixture. Running the
generated script directly under the engine isolates the cause: literal path
versus variable, each with and without the candidates block (3 runs each),
the report is written exactly when the path arrives through the variable.

With `max_antenna_repair_iterations: 0` the same request routes clean on
both builds (`status: ok`, `route_drc_violation_count: 0`,
`antenna_violation_count: 1`, left unrepaired). A 1 um macro `halo` on the
same request lets the repair succeed instead: the candidates block names
`n1`, `repair_antennas` inserts one diode, and the post-repair count is `0`.

### Which pins violate: `antenna_violations` (issue #11119)

`antenna_violation_count` counts violating **nets**. The same post-repair
`check_antennas` run also writes `-report_file
<output_dir>/<hdl_toplevel>_route_antenna.rpt`, and the response reads it:

```json
"antenna_violation_count": 1,
"antenna_violations": [
  {"net": "n1", "instance": "u_t", "pin": "A", "layer": "met2",
   "check": "partial_side_area", "ratio": 503.94, "limit": 400.0},
  {"net": "n1", "instance": "u_t", "pin": "A", "layer": "met1",
   "check": "partial_side_area", "ratio": 491.07, "limit": 400.0}
],
"antenna_violation_entry_count": 2,
"antenna_report_path": "/abs/path/.klt/place-and-route/top_route_antenna.rpt"
```

All three appear at top level and in the `route` entry of `stages[]`; before
`"route"` they are `null` at top level and absent from the earlier entries,
like `antenna_violation_count`.

| `antenna_violations[]` field | Type | Meaning |
| --- | --- | --- |
| `net` | string | Violating net, named as OpenROAD names it. |
| `instance` / `pin` | string | The gate pin the ratio was computed for, as OpenROAD names them. |
| `layer` | string | Routing or cut layer the ratio belongs to. |
| `check` | string | Which ratio failed: `partial_area`, `partial_side_area`, `cumulative_area` or `cumulative_side_area` (the engine's "Gate area", "Side area", "Cumulative area" and "Cumulative side area"). |
| `ratio` / `limit` | number | The computed ratio and the ratio required by the PDK rule, to the engine's two decimals. `limit` is the diffusion-credited limit where the engine applies one. |

One net can yield several entries (one per pin, layer and check). Entries are
ordered worst first (largest `ratio / limit`) and the list holds at most 100;
`antenna_violation_entry_count` is the total, so the list is truncated exactly
when it is larger than the list's length. The report file holds every entry.
The engine does not evaluate a layer's cumulative-area ratio for a pin whose
partial-area ratio on that layer already failed, so no such entry appears.

A route with no violations reports `[]` and `0`. When the list cannot be
trusted, both it and `antenna_violation_entry_count` are `null`, never `[]` or
a partial list: `antenna_violation_count` is `null`, the report is missing or
unreadable, a line of it is not in the format this `klt` knows, or the nets it
names do not number `antenna_violation_count`. `antenna_report_path` is `null`
only when no report was written.

With `--backend batch` the report is collected with the other artifacts and
`antenna_report_path` points at the local copy; the runner's `klt` must itself
report these fields. With `portable_paths: true` the path is rewritten like the
other path fields, while the names in `antenna_violations` are left as they are.

### Antenna repair's ratio margin (`antenna_repair_ratio_margin`, issue #11366)

`repair_antennas` decides which nets get a protection cell with the tech LEF's
own model. For a net with gate area `G` and diffusion area `D` on a layer that
declares `ANTENNAGATEPLUSDIFF F`, OpenROAD judges its partial side-area ratio
`S / (G + F * D)` against `ANTENNADIFFSIDEAREARATIO` (`src/ant/src/
AntennaChecker.cc`). A PDK's signoff deck can weight the same diffusion
differently: gf180mcu's `mcu7t5v0` tech LEF declares `ANTENNAGATEPLUSDIFF 15`
on Metal2-Metal5, while its deck's `antenna.rb` weights a thin-oxide gate's
diffusion by `2`. A net with

```
limit * (G + F * D) >= S > limit * (G + f * D)
```

is inside the LEF limit after the credit and over the deck's, so the default
pass inserts nothing, the deck fails it, and further
`max_antenna_repair_iterations` change nothing because the router's own check
finds no violation. The same happens when the credit comes from a hard
macro's output pin: a macro LEF without pin antenna data gets a cell on each
flagged net, and the same LEF with `ANTENNADIFFAREA` on those pins may not.

`antenna_repair_ratio_margin` (integer `0..99`, default `0`) is OpenROAD's own
lever for that gap: every repair pass runs `repair_antennas <diode_cell>
-ratio_margin <m>`, which lowers both the plain and the diffusion-adjusted
limit by `m` percent before the pass chooses nets. The pass then inserts a
cell on any net whose ratio exceeds `limit * (1 - m/100)`; the reroute and
legalization are the ones every repair pass already gets. Omitted or `0`, the
generated Tcl is unchanged. The value is echoed as
`applied.antenna_repair_ratio_margin`, on the local and the batch backend
(the runner's `klt` must know the field). Setting it together with
`max_antenna_repair_iterations: 0` or `library.antenna_diode: null` is a
request error, since no repair pass could apply it.

**What strength is needed.** A margin covers, on every net, a deck weight
`f` against a LEF weight `F` when `(1 - m/100) * (G + F * D) <= G + f * D`;
the binding case is a net whose protection is all diffusion (`G -> 0`), so
`m >= 100 * (1 - f / F)`. For 15 vs 2 that is 86.7, i.e. `87`. For one net
with a known gate area less suffices: `m >= 100 * (1 - (G + f * D) / (G + F * D))`.

What it does **not** guarantee:

- Router-model clean is not deck clean. The margin makes the router's model
  stricter; it is still the LEF's model, not the deck's. `klt drc`/`klt erc`
  with the PDK's antenna deck on the merged GDS is the signoff gate.
- It is one global percentage, not per layer or per net. Nets with little or
  no diffusion credit are tightened by the same share: a margin of 87 cuts
  every net's limit to 13 percent of the LEF's, so the pass inserts cells on
  many nets the deck never required, which costs area and load and lengthens
  the pass.
- `antenna_violation_count`, `antenna_violations[]` and each pass's
  candidates block come from `check_antennas`, which has no margin flag.
  They are judged at the unmargined LEF limit: a margined run reports `0`
  there while having inserted cells, and a net the deck fails stays absent
  from `antenna_violations`.

**Live verification** (`main` at `aa21c93a9`, OpenROAD `26Q3-1510-g6cb3f2b704`,
gf180mcuD `gf180mcu_fd_sc_mcu7t5v0`, `tt_025C_1v80`). One net `n1` drives
`inv_1`'s input (`ANTENNAGATEAREA 1.102`) across a 700 um (macro) or 1250 um
(std-cell) die, with the load fenced to the far edge and, in the std-cell
case, the driver to the near one; the router puts the run on Metal3
(`THICKNESS 0.54`). The reproducible form is
`tests/test_place_and_route_antenna_ratio_margin.py`.

| `n1`'s diffusion | Metal3 run | router ratio (15x) | deck ratio (2x) | diodes, default | diodes, margin 90 | least margin that inserts |
| --- | --- | --- | --- | --- | --- | --- |
| macro pin `ANTENNADIFFAREA 0.1` | 572 um | 237 | 474 | 0 | 3 | 41 |
| `tieh` output `ANTENNADIFFAREA 0.5368` | 1056 um | 125 | 524 | 0 | 4 | 69 |

Both default runs: `status: ok`, `antenna_violation_count: 0`, no
`__antenna` instance in `verilog_path`. Both margined runs: the same `0`
count, `route_drc_violation_count: 0`, and the cells above on `n1`. The
least-margin column is the formula's value rounded up to the next percent,
found by bisecting `-ratio_margin` on the default run's routed checkpoint
with the same command the pass uses; it matches the measured ratios exactly.
The gap is therefore coverable, at the stated price.

## I/O timing constraints (`input_delay_ns`, `output_delay_ns`) and `timing_status` (issue #1865)

For multiple real roots, declare their ports and periods in request order.
The first clock supplies the reference for scalar I/O delays. All declared
clock ports are excluded from the input delay.

```json
{
  "constraints": {
    "clocks": [{"port": "clk_a", "period_ns": 40}, {"port": "clk_b", "period_ns": 80}],
    "clock_groups": [["clk_a"], ["clk_b"]]
  }
}
```

The optional groups apply an asynchronous timing exception between groups.
Omit them to time paths between the clocks. Each implementation stage and
post-route timing session recreates these constraints after loading the design.

Before issue #1865, this command's entire timing-constraint surface was
`constraints.clock_port` + `.clock_period_ns` — one `create_clock` line in the
generated Tcl and nothing else. That is enough for a design whose timing paths
are all **register-to-register**. It is not enough for a design whose paths are
**input port → register** and **register → output port**: a pipeline stage, a
registered interface adapter, a boundary/IO block, or the first slice of any
design built bottom-up.

With no arrival time on the inputs and no required time on the outputs, OpenSTA
has no constrained startpoint or endpoint at all, so every timing field in the
response degrades to its unconstrained-design sentinel:

```
worst_slack_ns            = 1e+39
total_negative_slack_ns   = 0
worst_hold_slack_ns       = 1e+39
setup_violation_count     = 0
hold_violation_count      = 0
```

**`1e+39` is a positive number.** This command reports timing slack as data (a caller wanting a timing gate composes this contract into `klt eval`), so
a naive gate reading `worst_slack_ns >= 0 && total_negative_slack_ns == 0`
reports "timing closed with maximum confidence" on a design that was never
timed at all.

**Two independent halves close that gap, and both are in this response.**

### Constrain the boundary: `input_delay_ns` / `output_delay_ns`

Each optional delay is a non-negative number relative to the primary clock. Input
delay applies to every data input and output delay applies to every output. Given

```json
"constraints": {
  "clock_port": "clk",
  "clock_period_ns": 10.0,
  "input_delay_ns": 2.0,
  "output_delay_ns": 2.0
}
```

the generated Tcl gains, immediately after `create_clock`:

```tcl
set klt_clock_port [get_ports clk]
set klt_non_clock_inputs [lsearch -inline -all -not -exact [all_inputs] $klt_clock_port]
set_input_delay 2.0 -clock clk $klt_non_clock_inputs
set_output_delay 2.0 -clock clk [all_outputs]
```

Two details are deliberate:

- **The clock port is excluded from the input set.** `all_inputs` includes it,
  and an *arrival time* on the clock port is not what a caller asking for
  "input delay" means. The non-clock set is computed with the same plain-Tcl
  `lsearch` idiom OpenROAD-flow-scripts' own `constraint.sdc` templates use,
  rather than a `remove_from_collection` this repo has not verified against the
  OpenSTA builds it targets.
- **The constraints are re-emitted in every generated session**, not just the
  stage scripts: the post-route corner sweep and the `post_route_spef` STA pass
  are separate `openroad` processes seeded from a `read_db`, and `read_db` does
  not carry SDC state across a process boundary any more than it carries linked
  library state. Without re-emission, the stage scripts would be constrained
  and the swept corners would not.

Omitting both fields emits neither line and leaves the generated Tcl
byte-identical to before this field existed.

Full caller-supplied SDC remains follow-on work to issue #1865. For per-port
delays, see the next section; for multicycle exceptions, use
`constraints.multicycle_paths`.

### Per-port delays (`input_delays` / `output_delays`, issue #10678)

The two scalars give every non-clock input, and every output, the same
arrival time against the first clock. A design whose inputs arrive at
different times could not be given the constraints `klt sta` signs it off
with: a reset that settles early in the cycle beside data that arrives late,
or a port launched by a second clock. Omitting the scalar left those paths
untimed, so `repair_design` and `repair_timing` never saw them; one scalar
timed every input with the earliest arrival.

The two maps take `klt sta`'s shape and go through its validator, so a
request one command accepts the other accepts, with the same request errors.
The one exception is `reference_pin` (issue #11037): it is a `klt sta` key,
no `place-and-route` stage emits `-reference_pin`, and an entry that names it
is a request error here:

```json
"constraints": {
  "clocks": [{"port": "clk_slow", "period_ns": 40}, {"port": "clk_fast", "period_ns": 10}],
  "input_delay_ns": 3.0,
  "output_delay_ns": 2.0,
  "input_delays": {
    "rst_n": {"max_ns": 0.3, "clock": "clk_slow"},
    "data":  {"clock": "clk_fast", "min_ns": 0.2, "max_ns": 1.5}
  },
  "output_delays": {"q": {"max_ns": 0.4}}
}
```

Every generated session — the four stages, the corner sweep and the
`post_route_spef` pass — emits the port check `klt sta` runs and then the
delays, right after the clock declarations. For the inputs of the request
above:

```tcl
set klt_input_excluded [list clk_slow clk_fast rst_n data]
set klt_input_default_ports {}
foreach klt_port [all_inputs] {
    if {[lsearch -exact $klt_input_excluded [get_full_name $klt_port]] < 0} {
        lappend klt_input_default_ports $klt_port
    }
}
if {[llength $klt_input_default_ports] > 0} {
    set_input_delay 3.0 -clock clk_slow $klt_input_default_ports
}
set_input_delay -max 0.3 -clock clk_slow [dict get $klt_ports_by_name rst_n]
set_input_delay -min 0.2 -clock clk_fast [dict get $klt_ports_by_name data]
set_input_delay -max 1.5 -clock clk_fast [dict get $klt_ports_by_name data]
```

The output side follows the same shape. Details that are deliberate:

- **A scalar is the default for the ports its map leaves out.** `3.0` above
  reaches every input that is neither `rst_n` nor `data` nor a clock port. A
  mapped port never receives the scalar, not even on the side its entry
  omits: an entry with only `min_ns` leaves that port's setup arrival
  unconstrained. Without a scalar, the unmapped ports stay unconstrained.
- **All declared clock ports stay out of the input default**, as without a
  map.
- **An entry's `clock` picks the clock its arrival is measured from.** It
  may name any `constraints.clocks` port or `constraints.generated_clocks`
  name; `data` is timed against `clk_fast`. Without `clock` the entry uses
  the clock the scalars use: the first clock, or `klt_virtual_clk` on a
  port-less run. An entry with `clock` but no bound is a request error, and
  a map on a run with no clock at all is one too, as the scalars are.
- **Keys are literal port names, checked in the session.** Each key must
  name exactly one port of a direction its map allows (`input`/`inout` for
  `input_delays`, `output`/`inout` for `output_delays`). A key that does not
  stops the first session, `floorplan`, before any stage work, as a request
  error in `klt sta`'s wording:

  ```text
  per-port I/O delay constraint(s) rejected: constraints.input_delays['nope']: no port with exactly this name in the design
  ```

- **The response echoes what was applied.** `input_delays` and
  `output_delays` appear only when the request gave them, each port with the
  bounds and `clock` its entry gave, so a caller can compare this request
  with the `klt sta` request it is signed off under.
- **A request without the maps is unchanged.** With both fields omitted or
  `{}`, the generated Tcl is byte-identical to the scalar-only Tcl above and
  the response carries neither echo.

### Boundary data constraints (input transition, driving cell, output load, issue #11785)

The delays say when data arrives and is required at a port. These fields say
what is on the other side of it. Without them `repair_design` and
`repair_timing` optimise for ideal input edges and unloaded outputs, so a
port driver can be left too small for its real load, and the in-flow slacks
and violation counts cannot be compared with a `klt sta` run that declares
them.

```json
"constraints": {
  "clock_port": "clk",
  "clock_period_ns": 10.0,
  "driving_cell": {"cell": "sky130_fd_sc_hd__buf_2", "pin": "X"},
  "driving_cells": {
    "data[0]": {"cell": "sky130_fd_sc_hd__inv_2", "pin": "Y", "input_pin": "A"}
  },
  "input_transitions": {"rst_n": 0.4},
  "output_load_pf": 0.05,
  "output_loads": {"q": 0.2}
}
```

The names, shapes, units (ns, pF) and request errors are
[`klt sta`'s](sta.md), from the same validator. `klt sta`'s
`clock_driving_cell` is not accepted here.

| Field | Applies to |
| --- | --- |
| `input_transition_ns` | every data input not in `input_transitions` |
| `input_transitions` | exactly the named ports |
| `driving_cell` | every data input not in `driving_cells` or `input_transitions` |
| `driving_cells` | exactly the named ports |
| `output_load_pf` | every output not in `output_loads` |
| `output_loads` | exactly the named ports |

- **No declared clock port takes an input default**, and naming one in
  `input_transitions` or `driving_cells` is a request error. `klt sta`'s
  `input_transition_ns` and `driving_cell` defaults leave out only the first
  clock's port, so on a multi-clock design its other clock ports do receive
  them.
- **No clock is needed.** A virtual-clock or unconstrained run applies the
  defaults to every input. An unconstrained run still skips the timing-driven
  passes, so nothing is repaired for them there.
- **Every timing session applies them**, after it links or reloads the design
  and before it places, repairs or times anything: the four stages, each
  corner sweep session, the `post_route_spef` pass (so a `post_route_sdf`
  file carries them too) and both [`--eco`](#incremental-post-route-repair---eco-issue-11364)
  sessions.
- **Mapped keys are checked in the session** with `klt sta`'s port check. A
  missing port, a whole bus, a wildcard or a port of the wrong direction
  stops `floorplan`, before any stage work:

  ```text
  constraints.output_loads rejected: constraints.output_loads['nope']: no port with exactly this name in the design
  ```

  An unknown driving cell or pin is the engine's own error (`STA-0453`,
  `STA-0455`, `STA-0457`).
- **Timing models do not carry them.** `write_timing_model` would bake a
  declared load or driver into the block's arcs, and a parent would then
  count it twice. With any of these fields,
  [`macro_views.lib`](#abstract-lef-and-timing-model-of-the-routed-block-macro_views-issue-11141)
  is written by a session of its own that does not apply them, as the
  per-corner `timing_models[]` are. `output_loads` and the other fields still
  shape the routed design the models describe.
- **The response echoes each field the request gave** (an empty map counts as
  omitted). With all six omitted, the generated Tcl and the response are
  unchanged.

### Multicycle paths

Each entry supplies a launch selector (`from`), a capture selector (`to`),
positive `setup` and `hold` multipliers, and an optional `through` pin selector.
A clock period is required. Floorplan checks that the endpoints resolve and
share a timed path before placement starts. Every checkpoint, corner sweep and
SPEF timing session reapplies the pair after restoring the design and clocks.
An invalid entry exits with status 1 and names its request index.

Either side may instead name a top-level port (`from_port` / `to_port`) and
carry an edge qualifier (`from_edge` / `to_edge`, `"rise"` | `"fall"`), as in
issue #10036: the floorplan connectivity check and every reapplied pair use
the same edge-qualified selection, and the echo keeps the request spelling.
A request using none of these keys generates the #6923 Tcl byte for byte.

The response echoes `multicycle_paths` in request order, including each index
and an optional `through` value (`null` when omitted). Each rebuilt corner
carries its own echo. Omitted or empty entries leave the Tcl and response
unchanged. All checks run in the existing engine sessions. For selector syntax
and path-specific timing measurements, see [standalone STA multicycle paths](sta.md#multicycle-paths-constraintsmulticycle_paths-issue-6921).
`constraints.false_path_edges` is `klt sta` only and is rejected here.

### Timing-repair margins

`repair_timing` runs in `place` (setup and hold) and again in `cts` once
the clock trees exist — the same call with the tree in the timing, then
`-hold` (issue #10098) — each right after `estimate_parasitics
-placement`. That placement-stage estimate is optimistic: a small gf180mcu
block whose in-flow `corners[]` read `+0.97 … +1.39 ns` setup slack at the
slow 1.62 V corner read `−0.13 … −0.51 ns` under `klt sta` on its own
`klt extract --parasitics` SPEF (issue #8464), and no placement seed moved
the worst path because the resizer, timing it against the optimistic
estimate, had no reason to touch it. `constraints.setup_margin_ns` and
`constraints.hold_margin_ns` ask OpenROAD's own `repair_timing
-setup_margin`/`-hold_margin` to leave that much slack at the repair corner
instead. Given

```json
"constraints": {
  "clock_port": "clk",
  "clock_period_ns": 10.0,
  "setup_margin_ns": 0.5,
  "hold_margin_ns": 0.1
}
```

the stage scripts gain, in place of the bare calls (on ASAP7, where the first
call of each stage is
[split into its `-setup` and `-hold` phases](#asap7-hold-buffers-are-for-hold-repair-only-issue-11927),
every call carries the same flags),

```tcl
repair_design
repair_timing -setup_margin 0.5 -hold_margin 0.1      ; place
repair_timing -setup_margin 0.5 -hold_margin 0.1      ; cts
repair_timing -hold -setup_margin 0.5 -hold_margin 0.1 ; cts
```

Three details are deliberate:

- **The margin is a repair target, not a clock change.** `clock_period_ns`
  still defines the slack every report measures, so `worst_slack_ns`,
  `corners[]`, `spef_sta` and `fmax_mhz` keep their meaning and stay
  comparable across requests; only what the optimiser aims at moves. A
  longer period would instead shift every corner and the CTS/hold target.
- **Both flags reach `cts`.** The stage's second `repair_timing` carries
  the place stage's own flags, so a loop the tree changed is held to the
  same target `place` met (issue #10098). `repair_timing -hold` then
  inserts hold buffers; its `-setup_margin` protects the setup slack from
  that insertion, and its `-hold_margin` sets the hold target, so post-CTS
  hold repair cannot spend the margin again. It runs last: hold repair
  refuses to create a setup violation unless asked to.
- **Nothing is repaired after `place`/`cts` estimates.** The route stage
  and the `post_route_spef` pass report only, so a margin large enough to
  cover the estimate-to-SPEF gap is the caller's call; `timing_repair.
  parasitic_basis` states `"placement"` beside the echoed margins so a
  consumer can cite what the repair was enforced against. Sizing the margin
  is design-specific: the issue's own measurement is a 1.4–1.9 ns gap on one
  ~400-instance block, not a rule.

Omitting both fields emits the bare `repair_timing` / `repair_timing -hold`
lines and leaves the generated Tcl byte-identical to before these fields
existed. Either field on an unconstrained run is an error: no repair runs
to carry a margin. A run whose declared clocks have no registered fanout
builds no tree and runs neither `cts` repair.

### Turning off timing-driven placement and repair

A clock does two separate things: it emits the constraints, and it turns on
the passes that resize and buffer toward them. Two top-level request booleans
(issue #11833), both `true` when omitted or `null`, switch the passes off
without giving up the constraints or the timing report:

| Field | `false` removes |
|---|---|
| `timing_driven_placement` | `-timing_driven` on the `place` stage's `global_placement`. `-routability_driven` stays. |
| `resizer_repair` | `repair_design` and `repair_timing` in `place`; `repair_timing` and `repair_timing -hold` in `cts`. |

```json
"constraints": {"clock_port": "clk", "clock_period_ns": 10.0},
"timing_driven_placement": false,
"resizer_repair": false
```

- **The two are independent, and no resizing needs both.** `global_placement
  -timing_driven` runs a `repair_design` of its own, so `resizer_repair:
  false` alone still lets placement resize and buffer. With only
  `timing_driven_placement: false`, the explicit `repair_design` and
  `repair_timing` calls still run.
- **Everything else is unchanged.** Every stage session still emits the
  clocks, I/O delays and the other constraint lines,
  `clock_tree_synthesis` still builds a tree for registered clocks (and
  inserts its own buffers), and slack, violation counts, `timing_status`,
  the corner sweep and `post_route_spef` are reported as before.
- **Nothing repairs toward the limits.** With the relevant passes off,
  `constraints.max_transition_ns`, `.max_capacitance_pf` and `.max_fanout` are
  still declared and checked, but no pass works to meet them:
  `resizer_repair: false` removes the explicit repair, and
  `timing_driven_placement: false` the one inside placement. Setup and hold
  violations likewise stay as placement and CTS left them; with no
  `repair_timing -hold`, expect the hold side in particular to need
  checking.
- **A margin needs the repair.** `constraints.setup_margin_ns` or
  `.hold_margin_ns` with `resizer_repair: false` is a request error naming
  the field.
- **The response states the effective choice** as
  `applied.timing_driven_placement` and `applied.resizer_repair`. Both read
  `false` on an unconstrained run, which skips those passes whatever the
  request says. `timing_repair.parasitic_basis` is `null` when no
  `repair_timing` ran.
- A generated clock's `feedback_paths` is still measured; its
  `setup_slack_after_repair_ns` is then the end-of-`cts` slack with no
  repair in between, and the warning says so.

The fields apply to every run that builds the `place`/`cts` scripts from the
request: local, each `pdk.rebuild_corners` corner, each `utilization_search`
trial, and `backend: "batch"` (the runner reads the uploaded request). The
`--eco` repair session is separate and does not read them.

### Clock uncertainty (`clock_uncertainty_ns`, issue #12204)

`constraints.clock_uncertainty_ns` is [`klt sta`](sta.md)'s field, checked by
its validator: a finite number `>= 0` applied to setup and hold, or
`{"setup_ns": …, "hold_ns": …}` with at least one of the two (a side that is
omitted or `null` gets no uncertainty). A bad value is a request error naming
`request.constraints.clock_uncertainty_ns`, and so is giving it with no clock.

```json
"constraints": {
  "clock_port": "clk",
  "clock_period_ns": 10.0,
  "clock_uncertainty_ns": {"setup_ns": 0.25, "hold_ns": 0.05}
}
```

It becomes `set_clock_uncertainty -setup`/`-hold` on every clock the run
declares: each root port, each generated clock, or the virtual clock of a
run with no clock port. Every session that declares the clocks declares it:
the four stages, the combined and per-corner sweep sessions, the
`post_route_spef` session and both `--eco` sessions.

- **It is part of the slack.** Repair aims at it and every report includes it,
  so `worst_slack_ns`, `corners[]` and `spef_sta` move by it. This is the
  difference from `setup_margin_ns`/`hold_margin_ns`, which move only the
  repair target and stack on top of it.
- **The response echoes it** as `clock_uncertainty`, `klt sta`'s block:
  `{applied, setup_ns, hold_ns, clocks}`. When the field is omitted there is
  no key, and the generated Tcl and the response are unchanged. The `--eco`
  report echoes no constraints.
- **Written timing models carry none.** A parent design sets its own
  uncertainty on the clock it drives the block with, so a model that already
  included the block's would count it twice. The sessions that write
  `macro_views` models (`timing_models[]` and `lib`) declare no uncertainty,
  and the `pdk.corner` model gets a session of its own, as it does for
  [boundary data constraints](#boundary-data-constraints-input-transition-driving-cell-output-load-issue-11785).

### Multi-corner timing repair (`pdk.repair_corners`, issue #12204)

By default `place` and `cts` repair timing at one Liberty corner,
`pdk.corner`. `pdk.repair_corners` names more corners for those two sessions
to load, so `repair_design` and `repair_timing` see all of them at once, for
example setup at a slow corner and hold at a fast one:

```json
"pdk": {
  "cell_library": "sky130_fd_sc_hd",
  "corner": "tt_025C_1v80",
  "repair_corners": ["ss_100C_1v60", "ff_n40C_1v95"]
}
```

Each session loads every corner's standard-cell deck, and every `macros[].lib`
resolved for that corner, into a corner of its own.
`pdk.corner` is always loaded and comes first, whether or not the list names
it. Corner names are the ones `pdk.sweep_corners` takes.

**Both OpenSTA command sets load the corners (issue #12392).** As in the
post-route sweep, the script checks for `define_corners` when it runs. Where it
exists, the session declares the corners and reads each deck with
`read_liberty -corner`. OpenROAD 26Q4 builds removed both, so there the session
reads every deck with `read_liberty`, binds each corner's own with
`define_scene`, and selects `pdk.corner` with `set_scene` (the last corner
defined would otherwise be the current one, and repair's buffering depends on
it). Checked live on 2027-01-01 against `26Q3-1510-g6cb3f2b704`
(`define_corners`) and `26Q4-4490-g51b519df38` (`define_scene`): on both,
`route` runs with three repair corners and with `pdk.corner` alone completed,
and setup, hold and maximum-slew violations present only at a corner other than
`pdk.corner` were reported, and repair had reduced or removed them by the end of
`cts`. The two builds' resizers differ, so their repaired layouts and slacks do
too.

**At `place` and `cts`, the timing fields cover all loaded repair corners.**
OpenSTA reports slack, total negative slack and `fmax_mhz` for the combined
session. The setup and hold counts each count the endpoints in that session's
violator report, once per failing endpoint per path group. For example, if
one endpoint fails setup only at TT and another fails setup only at SS, each
corner alone reports 1 and the combined `setup_violation_count` is 2. An
endpoint that fails at both corners in the same path group contributes once.
The top-level fields copy the last completed stage, so these rules apply to
them when `target_stage` is `place` or `cts`. Power still uses `pdk.corner`.

| With | Behaviour |
|---|---|
| `pdk.corner` | Always one of the loaded corners. `floorplan`, `route`, `spef_sta`, the SDF and the `pdk.corner` timing model read it alone. |
| `pdk.sweep_corners` | Independent: the report-only post-route sweep. To grade the routed layout at the repair corners, keep them in the swept set (omitting the field sweeps everything). |
| `pdk.rebuild_corners` | Request error: that builds one layout per corner; this repairs one layout at several. |
| `constraints.setup_margin_ns` / `hold_margin_ns` | Applied on top, to the slack at whichever loaded corner is worst. |
| `resizer_repair: false` | Request error: there is no repair to run at the corners. |
| `timing_driven_placement: false` | Allowed. When on, timing-driven placement sees the corners too. |
| No clock | Request error. |
| `--eco` | Not read: that session repairs no timing. |

- An unknown corner name is a request error before any stage runs. Every
  signal macro needs a `lib` entry for each loaded corner or a `"default"`
  model. Each selected file must declare the bound macro cell, including
  when a `"default"` entry supplies it. A macro with only power, ground or
  no-connect pins can omit `lib`.
- **Every `include_file` of a loaded deck must open** from the directory `klt`
  runs in, or the request fails before any stage runs. OpenROAD only warns
  about a missing one and times the design without what it held, so a run whose
  engine reports one (`STA-0025`) in a timing session, the post-route sweep
  included, also fails, before that stage is checkpointed.
- **Leave the decks in place while the run is in progress.** Their digests are
  taken once, before the first stage, and checked around each engine run that
  reads them: every loaded deck for `place` and `cts`, `pdk.corner`'s and its
  macro models for `floorplan` and `route`. The same applies to the loaded
  decks the post-route sweep reads, so a grade from other bytes never enters
  the `route` checkpoint; the later post-route sessions are checked once they
  finish. A deck that no longer matches fails the run. A swept corner that is
  not a repair corner is not pinned. `--resume` keys its stages on those same
  digests, and
  `provenance.deck` and `provenance.repair_decks` record them, so a file
  replaced after its last use shows up as drift in `--check`.
- **A deck's digest covers its `include_file` files.** For a deck with none it
  is the file's own SHA-256. Otherwise it is one SHA-256 over the file and each
  included file, resolved from the directory `klt` runs in; so run `--check`
  and `--resume` from the same directory.
- **The response records the corners** as `timing_repair.corners`,
  `pdk.corner` first. It is `null` when the run stopped before `place`, and
  absent when the field was omitted, in which case the generated Tcl and the
  response are unchanged.
- One wire RC model serves every corner: interconnect RC is not varied.
- **CTS inserts no dummy loads** when more than one corner is loaded (`cts`
  adds `-dont_use_dummy_load`), on either command set. With `define_corners`,
  OpenROAD picks them from every loaded library but can place only the first
  corner's, and fails on any other (`CTS-0118`). `26Q4-4490` inserted them
  without that error, but gets the same flag so the two behave alike. The clock
  tree's load balance, and so its skew, can differ from a single-corner run's.
- With a generated clock, a session holding several corners can pair one
  corner's clock delay with another's data path
  ([issue #10681](#clock-mode-clock_mode-issue-10681)), so the `cts` slacks
  can be pessimistic.
- `--resume` re-runs from `place` when a repair corner's Liberty file changes.
- Batch runs, including `--attach`, check the runner's timing-repair
  inventory and compare each locally available repair deck's submit-time
  digest with the runner's provenance before installing artifacts. A missing
  or mismatched inventory or expected digest fails with `batch_deck_mismatch`.

### Clock duty cycle (`clock_duty_pct`, `duty_pct`, issue #11014)

By default every clock this command declares is timed at 50 % duty:
`create_clock` names only a period, so the opposite-edge checks of a clock
specified as, say, 45–55 % high time never see its extremes. Declare the duty
per clock, in the scalar form [`klt sta`](sta.md#clock-duty-cycle-issue-11013)
takes (issue #11013), and every session that declares the clock emits
`-waveform {0 <period_ns * duty_pct / 100>}`: the four stage scripts, the
post-route corner sweep and the optional `post_route_spef` timing session
alike, since `read_db` carries no SDC state across them. The single-clock
shorthand takes `constraints.clock_duty_pct`, with or without a `clock_port`:

```json
"constraints": {"clock_port": "clk", "clock_period_ns": 10.0, "clock_duty_pct": 45}
```

emits, in every one of those sessions:

```tcl
create_clock -name clk -period 10.0 -waveform {0 4.5} $klt_root
```

A 10 ns clock at 45 % falls at 4.5 ns. With `constraints.clocks[]` the same
number goes on the entry as `duty_pct`, on the primary root or any secondary
one, and only the clocks that declare one get a `-waveform`:

```json
"clocks": [{"port": "clk_a", "period_ns": 10.0, "duty_pct": 45},
           {"port": "clk_b", "period_ns": 80}]
```

```tcl
create_clock -name clk_a -period 10.0 -waveform {0 4.5} $klt_root
create_clock -name clk_b -period 80.0 $klt_root
```

- **Value.** A finite number strictly between 0 and 100: the percentage of
  the period spent high. A boolean, a string, a bare `NaN` / `Infinity`
  literal, an integer too large for a float, `0` and `100` are request errors
  (exit 1) naming the field and its request path —
  `request.constraints.clock_duty_pct` or
  `request.constraints.clocks[<i>].duty_pct` — raised before OpenROAD runs.
  The computed falling edge must round to a value strictly between zero and
  the clock period so both the high and low intervals have positive width.
  A falling edge that rounds to either endpoint raises the same request error.
  This command's periods are scalars, so a `klt sta` per-corner
  `{"<corner>": <value>}` map is refused the same way here.
- **Shorthand only.** `clock_duty_pct` qualifies the `clock_port` /
  `clock_period_ns` clock, including the period-only virtual clock: without
  `clock_period_ns` it is a request error, and together with
  `constraints.clocks` it is one too — declare `duty_pct` on that list's
  entry instead. A `generated_clocks[]` entry takes no `duty_pct`: a
  generated clock's edges derive from its source clock.
- **Echo.** `clock_roots[]` states the declared duty as `duty_pct` on the
  entry of the clock that declared it, at the top level and on every
  `stages[]` entry; a clock without one has no such key. The port-less
  virtual clock has no `clock_roots` row, so a duty declared for it is
  echoed instead as a top-level `virtual_clock` object
  (`{name, period_ns, duty_pct}`), the one place the response states it.
- **Unchanged when omitted.** Omitted or `null`, the clock keeps OpenSTA's
  50 % default: the generated Tcl and the response are what they were before
  the field existed — no `-waveform`, no `duty_pct`, no `virtual_clock`. A
  request with no declared clocks is unaffected.

What a duty moves is everything keyed to the falling edge: a path launched on
one edge and captured on the other is timed, and repaired, at that edge in
every session. For what else a declared duty does and does not move, and a
measured example, see [`klt sta`'s Clock duty cycle](sta.md#clock-duty-cycle-issue-11013).

### Generated clocks

A register can make a clock: a toggle flip-flop whose Q clocks other
registers divides the root clock by two. Without a declaration that net is an
ordinary signal net — whatever fanout buffering `repair_design` inserts,
not a clock tree — and no path in the domain is timed, so
`setup_violation_count: 0` reads clean while `klt sta` on the same DEF, given
`generated_clocks`, reports violations there. Declare it with
`constraints.generated_clocks`, in `klt sta`'s shape
([standalone STA generated clocks](sta.md#generated-clocks)):

```json
"constraints": {
  "clock_port": "clk",
  "clock_period_ns": 10.0,
  "generated_clocks": [{"source": "clk", "pin": "div_ff/Q", "divide_by": 2}]
}
```

Every session that re-emits the root clocks then also emits, right after
them, the target check and one `create_generated_clock` per entry:

```tcl
set klt_gen_source_0 [get_ports -quiet [list clk]]
if {[llength $klt_gen_source_0] != 1} { ...; exit 3 }
set klt_gen_pin_0 [get_pins -quiet [list div_ff/Q]]
if {[llength $klt_gen_pin_0] != 1} { ...; exit 3 }
create_generated_clock -name klt_gen_clk_0 -source $klt_gen_source_0 -divide_by 2 $klt_gen_pin_0
```

That is each stage script, the corner sweep and the `post_route_spef` pass,
since `read_db` carries no SDC state. Three things follow:

- **CTS.** The `cts` stage resolves every declared clock's source net — the
  port's net for a root clock, the declared pin's net for a generated clock
  — and names them all in `-clk_nets`, so the divider's Q net gets a real
  tree instead of signal-net buffering.
- **Timing repair and the sweep.** The derived domain's registers are clocked
  in every session, so `repair_timing` (`place`, and both `cts` repairs) and
  the corner sweep time them. Each generated clock belongs to its source
  port's asynchronous clock group when that port appears in `clock_groups`.
  Paths within the group remain timed. `generated_clocks` reports the engine's
  measured period and register count as the evidence.
- **Request errors.** Validation is `klt sta`'s: same keys, same rules,
  messages prefixed `request.constraints.generated_clocks[<i>]`. A `source`
  or `pin` that names no — or several — linked objects stops the first
  session that resolves it with
  `constraints.generated_clocks[<i>].<field>: <name> matches <n> linked pins`
  (exit 1, the shared error envelope). The one difference is the `port`
  target `klt sta` accepts for a block that forwards its clock (issue
  #10193): here a generated clock is a CTS root at a linked pin, so
  `constraints.generated_clocks[<i>].port is accepted by klt sta only -- name
  a linked pin in 'pin'` is a request error. An entry's `name` and a
  `divide_by` of `1` are accepted as in `klt sta`.

Measured on OpenROAD `26Q3-1510-g6cb3f2b704` with `sky130_fd_sc_hd`: a
toggle flip-flop (an inverter feeding its own D) driving four registers,
beside one register on the root clock. Declared, the CTS log reads
`Running TritonCTS with user-specified clock roots: clk div_q` and
`Clock net "div_q" has 4 sinks` (the four registers; the feedback
inverter's input is kept off the tree, see below), the CTS DEF carries
`clkbuf_0_div_q`, and every stage reports `klt_gen_clk_0` at 20 ns with
four clocked registers. Undeclared, the same net gets no tree and
`timing_coverage.unclocked_registers` is `4`.

### The divider's own feedback path (`feedback_paths`, issue #10098)

A toggle flip-flop's Q clocks the other registers *and* feeds the gate (an
inverter, or a NOR with the reset) that drives its own D. That gate input
is a load on the generated clock's root net, and a tree built to every
load puts two buffers inside the loop: `Q -> root buffer -> leaf buffer ->
feedback gate -> D`, a one-period path on the root clock. The reporting run
measured the two stages at about 0.3 ns each at its slow corner, turning a
loop with 0.1 ns of setup margin into -0.47 ns, with no `cts_buffer` choice
recovering it: the smallest buffer in the library's tables still cost
0.17 ns at 2 fF.

The `cts` stage keeps that load off the tree. For every declared generated
clock it takes the non-clock inputs on the root net, keeps those that
start a timed path back into the divider's own input pins, measures the
divider pin -> input setup slack, and detaches them from the net
(OpenDB). `clock_tree_synthesis` then serves the register sinks alone, the
loads are reconnected to the root net — the divider's Q net — before the
post-CTS parasitics are estimated, and the slack is measured again. No
request field is needed: the rule is the one that names the problem, a
load that is the startpoint of a path into the same divider's D pin is
never buffered.

The three slacks come back on the `cts` entry of `stages[]`:

```json
"feedback_paths": [
  {
    "clock": "klt_gen_clk_0",
    "from_pin": "div_ff/Q",
    "to_pin": "div_ff/D",
    "off_tree_pins": ["inv/A"],
    "setup_slack_before_cts_ns": 9.514419,
    "setup_slack_after_cts_ns": 9.545728,
    "setup_slack_after_repair_ns": 9.545728,
    "cts_changed_slack": true
  }
]
```

- `off_tree_pins` are the loads kept off the tree, each left on the root
  net. `to_pin` is the divider input with the worst slack.
- The tree-side pair brackets `clock_tree_synthesis` alone — before the
  repair can mask it — and both run under propagated clocks: CTS switches
  to them, and an ideal clock leaves the divider's own CLK->Q arc out of
  the path. The pre-tree measurement restores ideal clocks before CTS runs.
  The post-tree measurement keeps clocks propagated through setup and hold
  repair so both see the divider's CLK->Q delay. The stage then measures
  `setup_slack_after_repair_ns`, and leaves the clocks propagated whether or
  not CTS built a tree (see "Clock mode" below).
- `cts_changed_slack` is `true` when the pair differs by at least 0.01 ns
  (the tree the issue describes moved the path by hundreds of ps; the root
  net's own load change moves it by a few ps), `false` below that, `null`
  when either measurement is unavailable. A measurement the engine did not
  report is `null`, never a number.

A path whose slack the tree changed, or that still has negative setup
slack after the repair, adds a `warnings[]` entry with the clock, the pins
and the three slacks:

```
generated clock klt_gen_clk_0's own feedback path div_ff/Q -> div_ff/D at the 'cts' stage: setup slack 9.5144 ns before clock_tree_synthesis, 9.5457 ns after it (+0.0313 ns), 9.5457 ns after post-CTS repair; inv/A stayed on the clock's root net, off the tree.
```

It ends `; the path is still violated.` when the residual is negative —
the loop the tree broke and the repair could not close. The entry is read
off the `cts` stage entry, so a `target_stage: "route"` response carries
it too. A design with no generated clock has no `feedback_paths` field and
no such entry; generated clocks without a feedback path give `[]`.

Measured on the same toggle flip-flop at `tt_025C_1v80`: the CTS DEF
connects `div_q` to `div_ff/Q`, `clkbuf_0_div_q/A` and `inv/A`, with the
four registers on `clknet_1_0__leaf_div_q` and `clknet_1_1__leaf_div_q`;
before this change the net had 5 sinks and `inv/A` sat behind
`clkbuf_1_0__f_div_q`. The path's slack moved from 9.514 ns to 9.546 ns
across the tree — the root clock's own tree changes the slew at the
divider's clock pin, and the root net no longer carries the register loads
— and the post-CTS repair left it there. On the root-clock-only GCD worked
example the stage's new setup repair works on 50 endpoints and reports
`RSZ-0062 Unable to repair all setup violations` at a 1.1 ns period; the
residual stays in `setup_violation_count`, and the hold repair after it
finds none.

### Clock mode (`clock_mode`, issue #10681)

An **ideal** clock reaches every register at time zero. A **propagated** clock
arrives through the tree `cts` built, with its insertion delay and skew. Every
stage, `spef_sta` and the top level say which one their slacks were taken
with, in `klt sta`'s own `clock_mode` values:

| Session | `clock_mode` |
|---|---|
| `floorplan`, `place` | always `"ideal"`: there is no tree yet |
| `cts` | measured at the end of the stage |
| `route`, the corner sweep (combined and per corner), `spef_sta` | the mode `cts` measured, for every clock, generated ones included |

`corners[]` entries do not repeat the field: they share the `route` entry's
mode. The top-level field restates the last stage's.

The `cts` mode is read from OpenSTA (`get_property <clock> is_propagated`), not
inferred. `clock_tree_synthesis` marks every clock propagated once it builds a
tree. When it builds none — no clock, no clocked register, or only nets it
skips, such as a net with a single register — a design of root clocks only
reports `"ideal"` for every stage and later sessions use ideal clocks: with no
tree the two modes agree. A declared generated clock does not (issue #10707).
It reaches its registers late by its source flop's CLK->Q delay whether or not
a tree was built, and an ideal clock leaves that delay out, so with a
generated clock declared and a clocked register to time, the `cts` script
switches to propagated clocks before its own setup and hold repair and every
later session follows. A constrained `cts` stage that does not report the
measurement is an error.

Each session is a separate OpenROAD process and `read_db` restores no clock
state, so the later scripts declare the clocks again and then add
`set_propagated_clock [all_clocks]`. Before #10681 they did not: `route`, the
sweep and `spef_sta` timed a design that had a clock tree with ideal clocks,
and nothing in the response said so. The error went either way, because the
capture edge lost the tree's delay while the data path kept its own.

**These numbers move for any run with a clock tree**: the `route`, `corners[]`
and `spef_sta` slacks, violation counts and `fmax_mhz`, and the SDF
`post_route_sdf` writes, where register clock pins now see the tree's slew.
Measured on 2026-12-23 on a 120-flop sky130 ring (2 ns clock, 0.2 ns I/O
delays, `tt_025C_1v80`, OpenROAD `26Q3-1510-g6cb3f2b704`), setup / hold in ns:

| Session | Ideal (before) | Propagated (now) |
|---|---|---|
| `route` stage | 1.1444 / 0.33791 | 1.1959 / 0.34432 |
| corner sweep | 1.1444 / 0.3441 | 1.1245 / 0.35959 |
| `spef_sta` | 1.14 / not reported | 1.12899 / not reported |
| `klt sta`, same DEF, SPEF and constraints | 1.14 / 0.34619 | 1.12899 / 0.36235 |

`spef_sta` equals `klt sta` with
[`propagated_clock: true`](sta.md#propagated-clock-timing-constraintspropagated_clock-issue-2739).
The routed DEF and the as-built netlist were byte-identical before and after.
That is not promised with `route_critical_nets_percentage` above 0, where the
router ranks nets by slack; it was not tested. In the SDF, 858 of 3,821 lines
changed — from v0.10.11 on; what each member of its triplets is, and how much
of an SDF difference this mode accounts for, is under
[SDF `min:typ:max` members](#sdf-mintypmax-members-issue-11545). `route` and
the sweep differ at the same corner because the two sessions estimate
different loads on the clock's root net, which only counts once the clock is
propagated.

**The numbers also move for a design with a generated clock whose tree `cts`
did not build** (issue #10707). Before, such a run reported `"ideal"`
throughout and timed the routed design without the divider's CLK->Q delay. A
two-flop sky130 divider whose generated clock drives one register (2 ns clock,
0.2 ns I/O delays, `tt_025C_1v80`, OpenROAD `26Q3-1510-g6cb3f2b704`), hold
slack in ns; each `klt sta` row ran with `propagated_clock: true` on that
run's own DEF and SPEF:

| Source | Before | Now |
|---|---:|---:|
| `route` stage (`nominal_hold_slack_ns`) | +0.22778, 0 violations | +0.2277, 0 violations |
| `klt sta`, worst hold | -0.06215, 1 violation | +0.22772, 0 violations |
| `spef_sta.worst_slack_ns` (setup) | 1.52816 | 1.22843 |
| `klt sta`, worst setup | 1.22843 | 1.22843 |

Hold repair now sees the divider's delay and inserts a hold cell, which
moves `klt sta` on the routed DEF too; `spef_sta` matches `klt sta`. At the
`ss_100C_1v60` sweep corner the reported hold slack was +0.2669 against
`klt sta`'s -0.33499 before, and +0.2668 in both now. With the divider's
own feedback path on a 0.5 ns clock, hold repair will not worsen a setup
path that is already violated, so the run reports the setup and the hold
violation (`nominal_hold_slack_ns` -0.08865) it used to miss.

**A reset port shows the mode in hold.** The removal check on a register's
asynchronous reset compares the reset's release with the clock edge as it
reaches that register. An ideal clock delivers the edge at time zero; a
propagated one delivers it after the tree's delay, so the same release has
that much less slack. `nominal_hold_slack_ns` and `worst_hold_slack_ns`
include the check, as `worst_slack_ns`, `total_negative_slack_ns` and
`worst_setup_slack_ns` include recovery (issue #10910). Measured on
2026-12-24 on 201 `dfxtp_1` flops in a chain and one `dfrtp_1` whose
`RESET_B` is the input port `rst_n` with `input_delay_ns: 0.3` (10 ns
clock, no hold margin, `tt_025C_1v80`, the same OpenROAD build;
`tests/test_place_and_route_clock_mode.py` keeps the fixture), hold slack
in ns:

| Session | Removal check | Worst data path | Reported worst hold slack |
|---|---:|---:|---:|
| `klt sta`, ideal clocks | 0.52664 | 0.31595 | 0.31595 |
| `route` stage, `nominal_hold_slack_ns` | | | 0.05356 |
| corner sweep, `worst_hold_slack_ns` | | | 0.06238 |
| `klt sta`, propagated clocks | 0.07315 | 0.32760 | 0.07315 |

The in-flow sessions report one number per side and do not split it by
check. Each is within 0.05 ns of the sign-off removal slack, which `klt sta`
with `propagated_clock: true` reports as `worst_hold_path.check_type` on
the routed DEF and SPEF. Read with ideal clocks, the same reset is 0.45 ns
better than it is, and the worst hold check is a data path. Hold repair at
`cts` had buffered the reset net, so the check is met: `repair_timing -hold`
fixes removal too, with `constraints.hold_margin_ns` as its target there as
on a data path. No margin was requested, and the removal check is the one
left with the least slack.

No request field selects the mode. For ideal numbers on a routed design, run
`klt sta` on `def_path`, whose default is ideal.

### Timing coverage (`timing_coverage`, issue #10034)

`timing_status: "constrained"` says the slack fields are measurements; it
does not say every register was timed. Every stage counts the registers that
no declared clock reaches, and the response reports the last stage's count:

```json
"timing_coverage": {
  "unclocked_registers": 4,
  "corner_sweep_excludes_unclocked_registers": true
}
```

A positive count adds a `warnings[]` entry with the number,
because the post-route corner sweep (`corners[]`,
`worst_setup_slack_ns`, `worst_hold_slack_ns`) and `spef_sta` then time no
path through those registers: `setup_violation_count: 0` does not cover that
domain. With no clocks declared, the count includes every register OpenSTA
finds in the linked design. A measured zero sets the exclusion flag to
`false`. If the engine omits the count, both fields are `null`.
Sign that domain off with
`klt sta` on the routed DEF, or declare the clock as above.

### Detect the sentinel mechanically: `timing_status`

Independent of whether a caller sets any I/O constraint, this command now never
reports the raw sentinel *as if it were a measurement*. Every scope that
carries slack numbers also carries a `timing_status`:

| Scope | Field |
|---|---|
| Top level | `timing_status` |
| Per stage | `stages[].timing_status` |
| Per swept corner | `corners[].timing_status` |
| SPEF re-report | `spef_sta.timing_status` |

`"constrained"` means every slack value in that scope is a real measurement.
`"unconstrained"` means at least one is the sentinel — the conservative
reading on purpose, so a gate can require `timing_status == "constrained"` once
rather than reason about which of four numbers it may trust. `null` means the
scope reported no slack metric at all (e.g. a stage whose own OpenROAD reports
populate no timing key); it is "nothing to classify", not a claim either way.

This is **additive**: the slack fields themselves still report exactly what
OpenROAD reported, sentinel included (`docs/json-contract.md`'s additive
posture — retyping `worst_slack_ns` to `number | null` would be a breaking
change and would earn a `schema_version` bump, which this change deliberately
does not need). A consumer that has been special-casing `1e+39` by value keeps
working unchanged; a consumer that keys on `timing_status` no longer has to.

## Wire RC models (`applied.wire_rc`, issue #12167)

OpenROAD estimates wire parasitics two ways, from two separate RC models:

| Estimator | Reported figures it produces | RC it reads |
|---|---|---|
| `estimate_parasitics -placement` | `stages[]` `place` and `cts`, and what timing-driven placement, `repair_design`, `repair_timing` and CTS decide against | signal/clock wire RC from `set_wire_rc`, plus pin via resistance from `set_layer_rc -via` |
| `estimate_parasitics -global_routing` | `stages[]` `route`, `corners[]`, `--eco` estimates, timing models written without SPEF | per-layer and per-via RC from `set_layer_rc`, else the tech LEF. `set_wire_rc` does **not** change it |

`post_route_spef` timing (`spef_sta`) is timed on extracted SPEF, so neither
model applies to it.

By default both models come from the tech LEF, with `set_wire_rc -layer
<io.layer_v>`.

### `sg13g2_stdcell` defaults to the PDK's fit

The SG13G2 tech LEF's wire RC is far below the PDK's own fit (on `Metal2`,
0.515 Ω/µm and 0.09302 fF/µm against 2.53519 Ω/µm and 0.169121 fF/µm). So for
`sg13g2_stdcell` every estimating session (`place`, `cts`, `route`, the corner
sweep, `--eco`, timing models) first declares the `LAYERS_RC`/`VIAS_R` values
of [IHP-Open-PDK v0.3.0's LibreLane config](https://github.com/IHP-GmbH/IHP-Open-PDK/blob/v0.3.0/ihp-sg13g2/libs.tech/librelane/config.tcl)
with `set_layer_rc`. The values are pinned in `klt`, not read from the
installed PDK. They are physical values, shown below in kΩ and pF. OpenROAD
reads RC numbers in the session's command units (set by the first Liberty), so
the generated scripts convert each one with `sta::resistance_sta_ui` /
`sta::capacitance_sta_ui`, and a corner with a different
`pulling_resistance_unit` gets the same RC.

| Layer | kΩ/µm | pF/µm | | Via | kΩ per cut |
|---|---|---|---|---|---|
| `Metal1` | 0.00854576 | 1e-10 | | `Cont` | 0.0022 |
| `Metal2` | 0.00253519 | 0.000169121 | | `Via1`–`Via4` | 0.002 |
| `Metal3` | 0.00154329 | 0.000182832 | | `TopVia1` | 0.0004 |
| `Metal4` | 0.000631424 | 0.000166454 | | `TopVia2` | 0.00022 |
| `Metal5` | 0.000684051 | 0.0000857431 | | | |

`TopMetal1` and `TopMetal2` have no fitted value and keep the tech LEF's. The
fitted vias are about ten times *less* resistive than the tech LEF's (2 Ω
against 20 Ω on `Via1`–`Via4`), so total net resistance can fall while
capacitance rises. `set_layer_rc` also writes these values into the database's
technology layers, so the run's `.odb` files carry them.

`library.wire_rc` still sets signal and clock wire RC, which changes the
**placement** estimate only. The global-routing estimate keeps the fit. Pin via
resistance in the placement estimate comes from the fit either way. The
override is not converted: OpenROAD reads `resistance_ohm_per_um` in the
session's command units (see `library` under [Request](#request)). With the
PDK's 1 kΩ Liberty that is **kΩ/µm**: pass `0.00253519`, not `2.53519`.

The response names the model behind each estimate. `global_routing` is `null`
for a run stopping before `route`, and both are `null` at `floorplan`:

```json
"applied": {
  "wire_rc": {
    "placement": {
      "estimates": ["place", "cts"],
      "model": "ihp-sg13g2-v0.3.0-fit",
      "layer": "Metal2",
      "resistance_kohm_per_um": 0.00253519,
      "capacitance_pf_per_um": 0.000169121,
      "via_resistance_model": "ihp-sg13g2-v0.3.0-fit"
    },
    "global_routing": {
      "estimates": ["route", "corners"],
      "model": "ihp-sg13g2-v0.3.0-fit",
      "tech_lef_layers": ["TopMetal1", "TopMetal2"]
    }
  }
}
```

`global_routing.estimates` lists `corners` only when the corner sweep returned
results (`pdk.sweep_corners: []` gives `["route"]`).

`placement.model` is `"request.library.wire_rc"` under an override (with
`layer: null`, and the supplied values converted from command units to kΩ and
pF; a value is `null` if the Liberty header does not declare the unit needed),
or `"tech_lef"` when `io.layer_v` is a layer the fit leaves alone (with `null`
values). An `--eco` run reports only `global_routing`, for
`eco.electrical_checks.before.global_routing_estimate` and
`eco.electrical_checks.after`. Other libraries have no `applied.wire_rc`.

**The fit is an average, not an extraction.** Measured on two synthetic
designs at the `slow_1p08V_125C` corner, each routed once and then timed three
ways on the same geometry, against OpenRCX with the PDK's
`IHP_rcx_patterns.rules`:

| Design | Figure | Tech LEF estimate | Fit estimate | OpenRCX |
|---|---|---|---|---|
| 900 flops, 60 % utilization | total capacitance (pF) | 23.9 | 44.8 | 41.5 |
| | setup slack (ns) | 2.52 | 1.97 | 1.86 |
| 200 flops, 30 % utilization | total capacitance (pF) | 2.08 | 3.90 | 2.50 |
| | setup slack (ns) | 1.24 | 1.00 | 1.19 |

On the dense design the fit is much closer to extraction. On the small sparse
one, where there is little coupling capacitance, it is pessimistic. Confirm
signoff timing with extracted parasitics either way.

## Multi-corner setup/hold sweep (`worst_setup_slack_ns`, `worst_hold_slack_ns`)

Issue #949 (Epic #700 Phase 3's post-route-STA survey, `docs/design/
post-route-sta-survey.md` §4.2) closed two gaps `docs/design/
post-route-sta-survey.md` §1.2 documented: the `"route"` stage's OpenSTA
session resolved exactly one PDK corner (the nominal, typical-process/
room-temperature pick), and the response had no hold-slack **value** at
all (only `hold_violation_count`, a count).

Once the `"route"` stage's own script (single-corner, unchanged) has
written its checkpoint, a **second** OpenROAD invocation reads that
checkpoint back. For a library mapped in `klt-pdk.json`, the descriptor's
corner names define the sweep. A list of Liberty members forms one merged
deck for that corner, including when the members live outside the library's
`lib/` directory. Other libraries use the conventional filename discovery.
The session loads each selected corner's deck into that corner and re-estimates
parasitics (`estimate_parasitics -global_routing`, on the
[same basis](#nominal-route-timing-and-the-sweep-issue-12633) as the
single-corner `worst_slack_ns`) before calling
`report_worst_slack_metric -setup`/`-hold`. Its clocks are in the `route`
stage's own [clock mode](#clock-mode-clock_mode-issue-10681). Along with each
corner's deck it loads every `request.macros[].lib` resolved for that corner
into the same corner, in request order (issue #9340), so a hard macro
is timed in every swept corner — in the combined session and in each
corner's own single-corner session — instead of staying an untimed black box
in that corner's slack, TNS and library-limit verdicts. A macro `lib` with
no entry for a swept corner (and no `"default"`) is a `PlaceAndRouteError`
raised at request validation, before any stage runs, naming the macro and
the corner (issue #9346 — it used to surface only after `route`, so the
minutes the stages had already run were spent on a request whose fix would
invalidate every `--resume` commit; whatever `target_stage` is, nothing is
run first): add that corner's macro liberty, key one entry `"default"`, or
scope `pdk.sweep_corners` to the corners the macro is keyed for. A request with
no `macros`, or none declaring a `lib`, gets the sweep script it got
before #9340, byte for byte. OpenSTA reports the worst value
across every **loaded** corner — confirmed live (against a real
`openroad/orfs:latest` container over a real volare-fetched `sky130A`
install, 2026-08-13) that this automatically worst-cases setup at the
slowest loaded corner and hold at the fastest, the standard "setup at slow
PVT, hold at fast PVT" sign-off convention — no manual slow/fast corner
classification is needed on the Python side. With more than one corner the
response does not use that session's slack: the two aggregates are the worst
of the per-corner sessions' values (issue #10681, see "Which session the
aggregates come from" below).

- **Both OpenSTA command sets load the corners (issue #12383).** The script
  checks for `define_corners` when it runs. Where it exists, the session
  declares the corners and reads each deck with `read_liberty -corner`.
  OpenROAD 26Q4 builds removed both, so there the session reads every deck with
  `read_liberty` and binds each corner's own with `define_scene <corner>
  -liberty`. Checked live on 2026-12-31 against `26Q3-1510-g6cb3f2b704`
  (`define_corners`) and `26Q4-4490-g51b519df38` (`define_scene`).
- **A separate session, not more Tcl in the route stage's own script.**
  `report_worst_slack_metric` has no way to scope its result back to one
  corner once more than one is loaded (live-verified), so folding the sweep
  into the route stage's own session would silently turn the existing
  `worst_slack_ns`/`total_negative_slack_ns`/`setup_violation_count`/
  `hold_violation_count` fields from nominal-corner-only into swept-worst-
  case — breaking the backward-compatibility `docs/json-contract.md`'s
  additive posture requires. A wholly separate OpenROAD process avoids that
  risk, at the cost of a second engine invocation per `"route"`-stage run.
- **A `_ccsnoise`-suffixed `.lib` view is excluded from the sweep.** sky130
  ships a CCS-noise-model view alongside some corners' regular timing view
  (e.g. `sky130_fd_sc_hd__ff_n40C_1v95_ccsnoise.lib`) that shares its
  sibling's exact PVT point — loading both raises `[WARNING STA-1140] ...
  library <name> already exists` (live-verified) rather than adding a real
  second corner, so `list_lib_corners` skips it.
- **Wall-clock cost, measured.** The sweep is a second, full OpenROAD
  subprocess launch (parasitics re-estimation plus one `read_liberty` per
  shipped corner) on top of the four stage invocations `target_stage:
  "route"` already runs — a real, non-zero addition to total run time, not
  assumed free. Measured against a real `openroad/orfs:latest` container +
  volare `sky130A` install (`sky130_fd_sc_hd`, all 16 non-`_ccsnoise`
  corners) on the `gcd`/`modexp`/`mult8` corpus (issue #949): the sweep
  itself adds **~5–6 seconds** per run (the gap between the `"route"`
  stage's own `-metrics` write and the sweep's own), a small, roughly
  design-size-independent fixed cost relative to the `"route"` stage's own
  100+ second detailed-routing time in this corpus.
- **Corner-to-corner spread, measured** (with ideal clocks, before
  [#10681](#clock-mode-clock_mode-issue-10681)). On the same corpus, the sweep's
  worst-case setup slack is substantially worse than the single nominal
  corner's own `worst_slack_ns` — `gcd`: `-1.94402` ns (nominal) vs.
  `-22.2093` ns (swept); `modexp`: `2.42586` ns (nominal, timing-clean at
  the nominal corner) vs. `-36.479` ns (swept, timing-**failing** once the
  slowest process corner is considered) — exactly the false-positive T1
  item 5 exists to catch. Hold slack stays positive (no hold violations) at
  both nominal and swept worst-case on this corpus (`gcd`: `0.28443` ns
  swept; `modexp`: `0.22504` ns swept). `mult8`'s clock port is an
  unconstrained output pin (`tests/corpus/place_and_route/regenerate.sh`'s
  own documented fixture choice) — `worst_slack_ns`,
  `worst_setup_slack_ns`, and `worst_hold_slack_ns` all correctly report
  OpenSTA's own unconstrained-design sentinel (`1e+39`) identically, a real
  regression check that the sweep does not fabricate a number where none
  exists. Since issue #1865 that run additionally reports `timing_status:
  "unconstrained"` (top level, per stage, and on every `corners[]` entry),
  so a consumer no longer has to recognise `1e+39` by value to know those
  three fields are not measurements.
- **Only runs for the `"route"` stage.** A `target_stage` before `"route"`
  never reaches the sweep — `worst_setup_slack_ns`/`worst_hold_slack_ns`
  are `null`, the same convention `route_drc_violation_count` already
  follows for a route-stage-only metric.
- **A hard macro is timed at a swept corner only once its `lib` is read
  there** (issue #9340): the session reads each `request.macros[].lib` for
  a corner along with that corner's standard-cell deck, into the same corner.
  Measured live on 2026-12-07 (OpenROAD
  `26Q3-1510-g6cb3f2b704`, the pinned `openroad/orfs` image, sky130A). On a
  three-cell design with one macro whose liberty declares a single arc of
  0.5 ns at `tt_025C_1v80` and 1.0 ns at `ss_100C_1v60`, the setup slack of
  a one-corner sweep dropped by 0.503 ns and 1.003 ns once the liberty was
  read (`0.57555` ns at `tt`, `0.06326` ns at `ss`). The two-corner sweep
  made two measurements, each checked against those: its per-corner
  breakdown — one single-corner session per corner — reported the same two
  numbers, and its combined session's own worst setup slack, a
  separate figure, was `0.06326` ns, the smaller of the two. The first
  alone would not show the combined session read the right liberty at each
  corner, since it does not come from that session. With the real
  `sky130_sram_1kbyte_1rw1r_32x256_8`
  keyed for `tt_025C_1v80`, its `clk0 → dout0[0]` arc (0.52 ns) decided that
  corner's slack (`0.9788` → `-0.09142` ns) and its `max_capacitance` limit
  entered the library-only verdict; sweeping all 16 shipped corners with
  that one-corner `lib` is the hard error above. These are the sweep
  sessions alone, over hand-written DEFs — the full flow was not run. The
  one-arc form of both is the `live_openroad` test in
  `tests/test_place_and_route_corner_sweep_macro_lib_live.py`.

### Nominal route timing and the sweep (issue #12633)

The `route` stage's own timing and the sweep use one wire estimate: the route
guides saved in the stage's checkpoint, timed by `estimate_parasitics
-global_routing`. So with the nominal corner (`pdk.corner`) swept alone,
`worst_slack_ns` equals `worst_setup_slack_ns` and `nominal_hold_slack_ns`
equals `worst_hold_slack_ns`, to the reported 1e-5 ns. `fmax_mhz` is the
engine's Fmax on that same basis. The stage's total negative slack,
setup/hold violation counts, clock skew and power use it too. All of them describe `pdk.corner`
whatever `pdk.sweep_corners` names, including `[]`.

Before this fix the route session estimated from the router's in-memory routes.
After `repair_antennas` those no longer match the positions of some pins.
OpenROAD warns `EST-0026 Missing route to pin` and times the net without all of
its wire, so a path could read as if it had no parasitics. The script now
empties the in-memory routes first (`read_global_route_segments /dev/null`), and
OpenROAD loads the saved guides, as it does in every later session. The DEF,
netlist and guides do not change.

Measured on 2027-01-02 with OpenROAD `26Q3-1510-g6cb3f2b704`. Each design is
one routed checkpoint. The first is sky130A with 60 flops and a timed hard macro
(3 diodes inserted), and is the `live_openroad` test in
`tests/test_place_and_route_nominal_timing_live.py`. The other two are a
120-flop sky130A ring. The last was forced onto the CUGR detour that `klt`
falls back to when the first global route uses a fully blocked GCell. On the
first design `fmax_mhz` moved from 889.186 to 872.555, the value the engine
reports in the sweep's session:

| Design | Setup / hold WNS (ns) | Route, before | Route, now | Nominal-only sweep | No parasitics |
|---|---|---:|---:|---:|---:|
| With a macro, antenna repair | setup | 3.87538 | 3.85394 | 3.85394 | 3.88202 |
| | hold | 0.44006 | 0.43500 | 0.43500 | 0.42454 |
| Ring, no repair | setup | 4.23246 | 4.23259 | 4.23259 | 4.33967 |
| | hold | 0.43206 | 0.43206 | 0.43206 | 0.42701 |
| Ring, CUGR detour | setup | 4.23814 | 4.25934 | 4.25934 | 4.33967 |
| | hold | 0.43286 | 0.43218 | 0.43218 | 0.42701 |

On OpenROAD `26Q4-4490-g51b519df38` the first design's route went from 3.86030
and 0.43613 to 3.85826 and 0.42757, again equal to the sweep's session.

The CUGR row is a limit of the shared basis. OpenROAD does not recover every pin
from CUGR's saved guides (47 drivers were only partly annotated), so after a
detour the route stage and the sweep agree but both miss some wire. Use
`post_route_spef` for timing on the real wires.

### Per-corner breakdown (`corners`) and request-scoped sweeping (`pdk.sweep_corners`, issue #1092)

The two aggregates above answer "what is the worst case across everything
swept" but never *which* corner produced either one, and the swept set was
always "everything the cell library ships" — for a library characterised at
several nominal supplies (e.g. 15 `.lib` files across three ~1.8V/3.3V/5.0V
families), the aggregate is dominated by decks a design running on one rail
never operates at. Issue #1092 closes both gaps additively:

- **`corners`** — a `{"name": ..., "setup_slack_ns": ..., "hold_slack_ns":
  ..., "total_negative_setup_slack_ns": ..., "total_negative_hold_slack_ns":
  ...}` entry per swept corner (see the response field table above; the two
  TNS fields are issue #1866 — see "Per-corner total negative slack" below).
  The
  entry with the lowest `setup_slack_ns` is the corner `worst_setup_slack_ns`
  came from; likewise the lowest `hold_slack_ns` for `worst_hold_slack_ns`.
  When exactly one corner is swept (today's common case — a single-supply
  library, or a `sweep_corners` request naming one corner), `corners` is a
  one-element array built directly from the combined sweep's own numbers
  — **no extra OpenROAD invocation**. When more than one corner is swept,
  each corner's own setup/hold slack is measured via its own lightweight
  single-corner OpenROAD invocation (reusing the exact same single-corner
  session shape the combined sweep already reduces to at one corner) — one
  additional subprocess launch per swept corner, on top of the combined
  sweep's own single invocation. The two aggregates are the lowest values in
  `corners`, and `null` if any corner did not report one; see "Which session
  the aggregates come from" below.
  This design was chosen over adding a `-corner` argument to
  `report_worst_slack_metric` inside the existing combined session because
  this module's own live-verified finding (above) is that
  `report_worst_slack_metric` cannot be scoped back to one corner once more
  than one is loaded — the N-single-corner-invocation alternative was
  explicitly left open by `docs/design/post-route-sta-survey.md` §4.2
  ("N re-runs (or one `define_corners` session)... an open implementation
  question"), and reuses only already-tested single-corner-session
  mechanics rather than new, unverified Tcl surface.
- **`pdk.sweep_corners`** — scopes both the combined sweep and the
  per-corner breakdown to a caller-named subset of the shipped corners
  (see the request field table). For a library mapped by the PDK descriptor,
  use the descriptor's corner keys. For an unmapped library, use the unfiltered
  `list_lib_corners` enumeration. The tool validates the names at request
  validation, before any stage runs (issue #9346). An unknown name raises
  `PlaceAndRouteError` listing the unknown names and all available corners.

**Which session the aggregates come from (issue #10681).** With several
corners, `worst_setup_slack_ns` and `worst_hold_slack_ns` are the lowest
values in `corners`, not the combined session's own. With propagated clocks
that session can report a slack no corner has: it times a generated clock with
one corner's divider delay against another corner's data path. Measured on
2026-12-23 on a divide-by-2 flop clocking eight flops (sky130A, 10 ns clock,
OpenROAD `26Q3-1510-g6cb3f2b704`):

| Session | Worst hold slack (ns) | Divider CLK->Q on the `ff_n40C_1v95` hold path (ns) |
|---|---:|---:|
| combined, three corners loaded | -1.82395 | 2.2619 |
| `ff_n40C_1v95` alone | 0.20317 | 0.1967 |
| `tt_025C_1v80` alone | 0.22331 | |
| `ss_n40C_1v28` alone | 0.40043 | |

2.2619 ns is the `ss_n40C_1v28` delay. The response now reports `0.20317`.

The top-level design-rule counts still come from the combined session, which
counts a pin once however many corners it violates at. On the same design,
with limits tight enough to list every pin, that session listed the same 36
slew pins and 16 capacitance pins as each corner alone, each with the worst
corner's value.

**Wall-clock cost, updated.** A `sweep_corners`-scoped or naturally
single-corner run pays exactly the original #949 cost above (one combined
invocation, no more). An unscoped multi-corner sweep additionally pays one
more OpenROAD subprocess launch per swept corner beyond the first — for the
16-corner `sky130_fd_sc_hd` measurement above, that is up to 15 more
per-corner invocations on top of the ~5–6 second combined-sweep cost already
measured; not evaluated with a real OpenROAD container as of this field's
introduction. A caller with a real wall-clock budget and a
many-corner library should use `sweep_corners` to scope the sweep down to
the corners the design actually operates at, which also caps this added
cost at the scoped subset's own size.

**Iterating on timing after a route (recipe).** Run `place-and-route` once
with `pdk.sweep_corners` naming only the corners the design operates at,
keep the routed `.def` (and SPEF if `post_route_spef` is set), then re-time
other corners with `klt sta` and `pdk.corners` on that DEF — no
floorplan/place/CTS/route is repeated (see `docs/cli/sta.md`). Any change
that feeds implementation still needs a full run; there is deliberately no
cross-request checkpoint cache today. Design analysis and the proposed
(unimplemented) routed-bundle replay: `docs/design/place-and-route-improvements-survey.md`
section 6 (issue #2783).

### Design-rule-check verdict (`max_transition_violation_count`, `max_capacitance_violation_count`, issue #1709; library-only counterpart issue #2357)

The sweep re-times the routed design at the `sweep_corners` decks, but until
issue #1709 the response said nothing about **design-rule** checks at those
same decks — a caller closing max-transition at the implementation corner had
to discover a violation at a signoff corner in a separate downstream tool
three steps later, even though this run already had every one of those decks
loaded in a session.

Two additive fields close that, at both top level and inside each `corners[]`
entry:

- **`max_transition_violation_count`** — pin count violating the
  max-transition limit (`report_check_types -max_slew -violators`).
  OpenSTA's own name for the check `set_max_transition` / the liberty's
  `max_transition` constrains is *max slew*; the field is named after the
  request field (`constraints.max_transition_ns`) that aims it.
- **`max_capacitance_violation_count`** — pin count violating the
  max-capacitance limit (`report_check_types -max_capacitance -violators`).

Both are counted the same marker-delimited `"(VIOLATED)"` stdout scrape
`setup_violation_count`/`hold_violation_count` already use (OpenROAD ships no
`*_metric` proc for a design-rule violation *count*, only the scalar slack
metrics), and both run **inside the sweep invocation that already exists** —
after its `estimate_parasitics -global_routing` (a slew/capacitance check
against an un-estimated network is not a meaningful number) and after the two
`report_worst_slack_metric` calls. **No additional OpenROAD process launch**,
so the wall-clock cost measured above is unchanged.

The verdict is against whatever limit ends up *tighter* at each pin — the
caller's own stated `constraints.max_transition_ns`/`.max_capacitance_pf`
when given, or the loaded liberty deck's own per-pin limit otherwise — so it
is reported whether or not the caller set either constraint field. With
those set, it additionally answers whether the `repair_design` pass that was
aimed at the caller's own tighter target actually hit it. That dual meaning
is exactly what issue #2357 closes below: the two fields above alone cannot
say *which* limit a given count reflects.

#### Sizing macro channels (issue #5313)

Read `congestion.global_route.overflow_regions` before widening a channel. In
the `soc_top` reproducer (sky130-riscv-soc#37, eight 683 × 417 µm macros,
123 signal pins each, 78.5 µm channels, 6.9 µm GCells), 92–97 % of the
overflow sat in GCells whose centre is *inside* a macro footprint, on tiles
with capacity 0 (e.g. 1357 of 1360 in the baseline). Those rows report
`where: "inside_footprint"`. A wider channel or `macros[].keepout` does not
touch them. Demand facing a channel is `pins / channel_height_um`: that run
had 144 pins facing a 78.5 µm gap (1.83 pins/µm) and 70 facing another
(0.89 pins/µm), yet moving the whole arrangement 5.44 µm changed total
overflow from 1490 to 5119 at identical channel demand. When most regions
are `keepout_band` or `macro: null` rows next to macro edges, a `keepout`
(placement-only, independent of the PDN halo) is worth trying; when they are
`inside_footprint`, change macro position against the GCell grid instead.
These figures are from the reproducer's own records, not re-run here.
`congestion.global_route.overflow_by_region` (issue #6949) computes exactly
those shares over the full report every run — no external report parser or
re-run needed: the 92–97 % / 1357-of-1360 figures above read as
`overflow_by_region.<direction>.inside_footprint.zero_capacity_overflow_sum`
against `overflow_sum`, and the `keepout_band`-vs-`elsewhere` split of the
rest comes from the sibling groups.

#### Congestion and routability (`congestion`, issue #2994)

Comparing floorplans of one netlist (a utilization or aspect-ratio sweep) needs
a measure of how close each point is to unroutable, which the headline fields
above do not give. The route-stage entry carries a typed `congestion` block of
the engine's raw values:

- **`global_route`** — the global router's final congestion table
  (`global_route -verbose`, OpenROAD `GRT-0096`): `total_overflow` and the
  worst `max_horizontal_overflow`/`max_vertical_overflow`, `usage_pct` (all
  layers) and `max_layer_usage_pct`, `overflow_per_layer` (name →
  `resource`, `demand`, `usage_pct`, per-direction and total overflow) and
  `routed_net_count`. Overflow `0` everywhere means the global router found a
  legal solution. `max_gcell_usage_pct` is always `null`: the engine reports
  usage per layer, not per GCell. `overflow_regions` (issue #5313) is the
  worst-20 overflowed GCells from `global_route -congestion_report_file`,
  worst first: `direction` (`horizontal`/`vertical`), `layer`, `bbox_um`
  (`[x1, y1, x2, y2]`), `capacity`, `usage`, `overflow`, `macro`/`where`
  naming the macro whose footprint holds the GCell centre
  (`inside_footprint`) or whose footprint plus `halo`/`keepout` margin does
  (`keepout_band`), else `null`, and `nets` (issue #10002): every net the
  engine's `srcs:` line puts on that GCell edge, `net:` prefix dropped.
  `layer` is `null` because OpenROAD
  26Q3-1510-g6cb3f2b704 prints `-` in that field. The whole list is `null`
  (reason in `null_reasons`) when no report was written or it held no
  violation. `overflow_by_region` (issue #6949) aggregates the *same* full
  violation table that list samples, using the same GCell-centre
  attribution (footprint precedence over any keepout band): for each of
  `horizontal`/`vertical` and each of `inside_footprint`/`keepout_band`/
  `elsewhere`, the counters `overflow_sum`, `violation_tile_count` (report
  records, one per directional violation — a GCell shared by both
  directions counts once per direction), `zero_capacity_tile_count` and
  `zero_capacity_overflow_sum` (the overflow sitting on capacity-0 tiles).
  Every parsed record contributes to exactly one group, so a group with no
  record reads as all four counters `0`, and the counter sums over all
  groups are the full-report reference totals — which the worst-20 sample
  cannot provide and which `total_overflow` above (scraped independently
  from the router log) need not match. Read the shares a floorplan
  comparison needs directly: a region's overflow share is
  `overflow_sum / Σ overflow_sum`, the zero-capacity overflow share is
  `zero_capacity_overflow_sum / overflow_sum`, the tile share is
  `zero_capacity_tile_count / violation_tile_count`. The whole object is
  `null` (same reason in `null_reasons`) when no report was written or it
  held no violation. `blocked_gcell_segments` (issue #10002) counts directional
  edges with zero aggregate capacity across the signal routing layers.
  `edge_count` and `overflow_sum` count each qualifying report record once.
  `net_count` counts distinct names. The `nets` list contains the worst 20,
  ranked by `edge_overflow_sum`. Each entry gives the net name, its
  `edge_count`, and the full overflow of those edges in `edge_overflow_sum`.
  A shared edge contributes to each named net, so these per-net sums can
  overlap. Each net's `macros.inside_footprint` and `macros.keepout_band`
  list the instances attributed by GCell centre. Each entry's `macro_pins`
  and the block's `by_macro_edge` (issue #10486) name the macro pin edges
  those nets leave from; see “Macro pin gaps” below. A report containing only
  ordinary overflow yields zero counters and an empty list. An absent or
  empty report yields `null` with a reason. See “Fully blocked GCells” below.
- **`detailed_route`** — the violation series of the *first* `detailed_route`
  pass (the primary route, before antenna-repair reroutes): the count after the
  first iteration, `iteration_count`, the full `drc_violations_per_iteration`
  list and whether it `converged` to `0`. The final count stays in
  `route_drc_violation_count`.
- **`completeness`** records OpenROAD's `signal_net_count` and
  `unrouted_net_count` for multi-terminal signal nets, including those with
  no routed wire. Any positive `unrouted_net_count` yields a full route report
  with `status: "failed"` and exit 1, even if every wired net passes the pin
  check. A net without a routed wire is not necessarily open (issue #10154):
  where the pins of abutting hard macros already meet, the router adds no
  wire. `abutted_net_count` counts the wireless nets whose terminals form one
  connected group through same-layer pin contact, and `abutted_nets` names the
  first 20 of them in engine net order. Two shapes make contact when they lie
  on one routing layer and overlap or share an edge; contact at a corner
  alone, shapes on different layers, shapes on cut layers and shapes without
  area (zero width or height) do not connect, and every terminal of the net
  must be in the group. Instance pins are the
  LEF `PIN` shapes placed through their instance's orientation and location,
  top-level pins their DEF `PINS` shapes, both read from OpenDB after the
  final `detailed_route`. An abutted net leaves `unrouted_net_count` but
  stays in `signal_net_count`: `signal_net_count` = wired nets +
  `abutted_net_count` + `unrouted_net_count`, and the pin check's
  `def_wired_signal_net_count` comparison expects the wired nets alone.
  Without the measurement both fields are `null`, with the reason in
  `null_reasons`, and every wireless net stays in `unrouted_net_count`.
  After the DEF-to-GDS merge, `pin_connectivity` (the
  [time-limited](#pin-audit-time-limit) pin audit) compares every
  intended terminal on each wired, multi-terminal signal or clock net against
  the metal and via islands in the final stream. Top-level ports count as
  peers. Intentionally unused single-terminal outputs are excluded.
  Instance names come from the routed DEF identifiers preserved in the GDS.
  The DEF reader collects each multiline `NETS` record through the semicolon.
  It reads terminals before the first net-level `+` clause because routed
  coordinates use the same parentheses. A `+ SYNTHESIZED` annotation inside a
  terminal's parentheses stays part of that terminal in `NETS` and
  `SPECIALNETS`. A `( PIN name )` entry identifies a top-level port
  and stays separate from instance terminals in the SPEF connection list.
  The check follows each labeled pin to alternate metal pads through the
  master's own conductors.
  For a `request.macros` signal pin without a usable label, the audit looks
  for metal overlapping the placed LEF `PORT` shapes on their mapped routing
  layers. For a `PORT` `VIA`, the audit uses the last via definition the merge
  reads, including definitions in LEFs beside the routed DEF. Only the pin's
  own via landings count. A `PATH` without a `WIDTH` takes its layer's width
  from the technology LEF. With a GDS view, the macro must supply that
  metal. A wire that stops short of an isolated pad
  leaves an open. For a LEF-only macro, the routed metal itself must reach the
  port. A gap leaves the pin unresolved.
  The fallback requires a single metal and via island. Conflicting labels
  or overlaps on disconnected islands leave the net unchecked. The audit
  never adds the LEF shapes to the stream or uses them to join islands.
  The macro LEF may have any filename. If its `PORT` geometry cannot be used,
  `reason` names the file and the error.
  - `checked` means all eligible nets were compared and physically connected.
    `checked_net_count` gives the number compared. A checked clean
    `partially_routed_net_count` is zero.
  - `open` means a routed net has terminals on separate islands.
    `partially_routed_net_count` counts distinct nets. Each `open_nets` entry
    names the net, the terminals on each island, and the affected instance pins.
    With a unique driver, affected pins are those separated from it. Ambiguous
    splits include the competing islands. Confirmed opens yield `status:
    "failed"` and exit 1 with the route report and artifacts available.
  - `unchecked` means coverage is incomplete. The partial count is `null`,
    and `reason` explains the gap. `unresolved_nets` names terminals when pin
    geometry could not be identified. The check also compares
    `def_wired_signal_net_count`, the number of wired multi-terminal DEF
    signal nets, with the OpenDB counters, counting an abutted net as
    unwired on both sides. Confirmed
    opens on other nets still fail the run.
  - <a id="pin-audit-time-limit"></a>**Time limit (issue #11743).** The audit
    reads the GDS, extracts one flat connectivity graph and probes it, all in a
    child process that is killed after `request.pin_audit_timeout_s` seconds of
    wall time (default `3600`). The limit covers the extraction as well as the
    probing. An audit it ends is `unchecked`, with `time_limit_exceeded: true`,
    a `reason` naming the limit and what it was doing, and a `warnings[]`
    entry. No net verdict is reported for it, and the run's `status` does not
    fail on its account, so do not cite such a run as free of opens. Every
    result also carries `elapsed_s`, `time_limit_s` and `workload`
    (`def_bytes`, `gds_bytes`, `routed_signal_net_count`, `terminal_count`,
    `instance_count`, as far as the audit got), and the counts are on stderr
    while it runs. A platform without `os.fork` (Windows) runs the audit in
    `klt`'s own process with no limit, and reports `time_limit_s: null`.
    `elapsed_s`, `time_limit_s` and `workload` describe the run, so
    `--check --rerun` leaves them out of its comparison.
    On the reported 607,305-polygon stream (58,227 routed signal nets, 198,958
    terminals, 294,529 instances) the audit completed `checked` in 3 to 10
    minutes on a shared 16-vCPU host, depending on its load.
  - On the archived GF180 `ext_mem_instr` stream, the `I` labels on
    `_10285_`, `clkload1`, `clkload2` and `clkload3` lie on pads with no
    Via1. Each master connects that pad internally to another Metal1 pad
    with a Via1 landing on the intended routed net. A label-only probe can
    therefore report a floating input on this layout.
  - Before citing T1 item 2, inspect the route-stage verdict, a zero
    `route_drc_violation_count`, zero `unrouted_net_count`, and
    `pin_connectivity.status == "checked"` with a zero partial count.
    Deck DRC and LVS have their own evidence requirements.
- **`placement`** — the last routability-driven placement iteration's
  `total_routing_overflow` / `overflowed_tile_count` and the final weighted
  congestion (`GPL-0041`/`GPL-0042`/`GPL-1005`).

Observed on `gcd` (sky130_fd_sc_hd, OpenROAD 26Q3-1510): 38% utilization gave
`usage_pct` 16.94 / `max_layer_usage_pct` 30.81 / `final_weighted_congestion`
0.6277; 58% gave 25.64 / 40.81 / 0.717. Neither overflowed, so `total_overflow`
was `0` in both — usage and weighted congestion are the early signal on a
design this small.

#### Congestion on a failed route (`error.congestion`, issue #6952)

A route stage that exits nonzero — the `GRT-0116` global-routing congestion
failure above all — exits `1` with empty stdout and its JSON error envelope
on stderr like every application failure, but the error object additionally
carries `congestion.global_route` with the evidence **that attempt**
produced: the same fields and `null_reasons` shape as the success block
above, built by the same assembler. `congestion_report_path` (failure-path
only) names the raw `*_route_congestion.rpt` location. The `GRT-0096` table
(from the captured stdout) and the region report are independent inputs:
each is `null` with a field-specific reason when that attempt did not
produce it, and the other's data is still returned. A report file left by a
*prior* attempt in a reused output directory is cleared before the route
stage launches OpenROAD, so only a report this invocation wrote counts as
evidence.

A failure inside an antenna-repair pass additionally carries
`error.antenna_repair` (issue #10015) — see [Antenna repair: candidate nets
and a failing
pass](#antenna-repair-candidate-nets-and-a-failing-pass-issue-10015). There
the `GRT-0096` figures are the initial route's (the first table in the log),
while `overflow_regions` / `overflow_by_region` come from the report the
failed re-route saved just before exiting.

When that report holds aggregate records (`on Layer -`) at `capacity: 0`, the same error also carries
`code: "route_blocked_gcell_overflow"` and ends (before the appended
invocation record) in the clause named under "Fully blocked GCells" below;
`congestion.global_route.blocked_gcell_segments` is in the envelope either
way. A report with only ordinary overflow, or none, leaves the message and
the absent `code` as they were.

#### Fully blocked GCells (`route_blocked_gcell_overflow`, issue #10002)

A GCell edge whose capacity is zero on every signal routing layer has no
layer that can host a wire. Macro interiors are the usual case: a `CLASS
BLOCK` whose `OBS` spans the layers `set_routing_layers -signal` names, plus
the top routing layer wherever the one below it is obstructed, which the
global router blocks as well. OpenROAD 26Q3-1510-g6cb3f2b704 charges such an
edge a finite cost rather than treating it as impassable -- its
two-dimensional maze prices every edge by usage alone, so a blocked edge
costs what a full one does, and only the later layer assignment refuses it.
The router therefore sends a net straight through a macro whenever that is
cheaper than the detour: when the perimeter is congested enough to cost the
same, or when the detour lies outside the maze's search region. The result
is `GRT-0116` with overflow that reads like congestion but cannot be
relieved by widening a channel. The `sky130-npu` keep-out record
(2026-12-19, `20261219-klt092-keepout-5`) holds 3,272 such records of
3,345, on 55 nets -- led by the banks' `rw_addr`, `rw_wdata` and `dout`
buses, whose macro pins sit on the macro edges while their routes run deep
into the interiors.

`klt place-and-route` reads the directional congestion records written by
`global_route`. In the pinned engine, `on Layer -` reports effective capacity
summed across signal routing layers. An aggregate record at `capacity:0`
establishes blockage on that edge. Its `srcs:` line names the affected nets.
Records naming an individual layer remain available in `overflow_regions`
and `overflow_by_region`. Another layer over the same macro can still carry
the net.

When FastRoute marks a zero-capacity aggregate edge, klt gives OpenROAD's
experimental CUGR solver one attempt from the same CTS checkpoint with the
requested routing layers and capacity adjustments. Before detailed routing, klt
requires zero overflow in CUGR's fractional congestion table and a fresh,
empty marker report. It checks each planar segment against the net's routing
layer range and FastRoute's adjusted capacity on the selected layer and
direction. The FastRoute grid starts with no wire demand, so its OpenDB usage
counts the tracks lost to blockages and adjustments. Pin-access vias can still
reach the signal layers, and over-macro tracks with capacity remain usable.

klt runs the same CUGR checks on the repaired design before each antenna
reroute's detailed-routing pass and requires a routed design. A verified
detour reports zero global overflow. The CUGR run has
its own retained engine log. Its fractional layer table uses a different
schema, so the FastRoute layer breakdown is unavailable on this path.

If the solver cannot produce a verified detour, the original
`route_blocked_gcell_overflow` diagnostic names the nets on the blocked
edges. This also applies with `route_allow_congestion: true`. Up to five
names appear in the message and up to 20 in
`congestion.global_route.blocked_gcell_segments`. Two nets sharing one
edge of overflow 2 contribute one edge and two units to the total. Each
net's `edge_overflow_sum` is 2. With `--resume`, older route checkpoints
replay while earlier matching stages remain eligible for reuse.

On the pinned OpenROAD `26Q3-1510-g6cb3f2b704` with sky130A, FastRoute
finds the detour around the 345 µm square macro on its first attempt.
For the 69 × 552 µm fixture it reports ten blocked edges on `n1`.
The checked CUGR route connects both edge pins with zero DRC violations.
The 544 µm die-spanning wall cuts every eligible layer and produces the
named diagnostic in both congestion modes. The engine-backed regression
reads the tall fixture's final global segments from the route checkpoint.
See `tests/test_place_and_route_blocked_gcell_live.py`.

For the downstream retry, pin the klt version whose release notes announce
the checked detour and use the pinned OpenROAD build above, the oldest
verified for this path. Each chip has one retry.
[sky130-riscv-soc #37](https://github.com/2AMLogic/sky130-riscv-soc/issues/37),
[sky130-npu #43](https://github.com/2AMLogic/sky130-npu/issues/43).

##### Why zero-capacity GCells survive the detour (issue #10149)

The checked detour adds a diagnostic and a second router; it does not change
what FastRoute pays for a blocked edge. On sky130-npu#43 and
sky130-riscv-soc#37 it therefore changes nothing. On klt 0.10.8 with
OpenROAD `26Q3-1510-g6cb3f2b704` and sky130A, FastRoute reproduces each
design's own congestion report byte for byte, `route_blocked_gcell_overflow`
fires (3,161 edges on 56 nets; 85 edges on 14 nets) and the CUGR retry is
rejected for fractional overflow (1,538.08 wire and 83.98 via; 1,719.10).

`tests/fixtures/place_and_route/blocked_gcell_sram_stack.lef` reduces the
shared cause. It keeps the sky130 OpenRAM SRAM's routing geometry, 699.89 ×
677.565 µm with `met1`-`met4` obstructed over the interior, **no `met5`
obstruction** and 0.38 µm `met4` pins on the north and south edges. Two
copies stacked at sky130-npu's bank 0 and bank 1 coordinates leave a 15.4 µm
(two GCell) channel that holds bank 0's north pins and bank 1's south pins
and opens only at its east end. With 64 standard cells and 32 nets per bus,
measured on the pinned engine and sky130A:

- Every interior GCell has zero capacity on all five signal layers. The LEF
  removes `met1`-`met4`. The engine removes `met5` as well: it blocks the
  top signal layer wherever the layer below it is obstructed, one GCell
  beyond the footprint. Strip the `met4` obstruction from the same LEF and
  `met4` and `met5` carry tracks everywhere. A sky130 macro obstructed
  through `met4` therefore has no over-the-top layer, whatever
  `set_routing_layers -signal` names.
- The channel's mouth holds 63 tracks (`met1` 41, `met3` 20, `met5` 2). Its
  lower row lies outside both footprints and still has no `met5` track.
- At 32 nets per bus FastRoute sends pin nets through the interiors:
  `route_blocked_gcell_overflow`, 189 blocked edges on 8 named nets, every
  record `capacity:0 usage:1`. The CUGR retry stays off the blocked GCells
  and ends with 347.91 fractional overflow on legal resources, worst on
  `met2` in the GCell row that holds bank 1's south pins; 200 iterations
  leave 521.20. FastRoute with 200 iterations reports 877 blocked edges
  instead of 189. Neither router's budget is the limit.
- At 24 nets per bus the same stack routes with FastRoute alone: zero
  overflow and zero route DRC violations.

This is insufficient capacity under competing demand. A net on a stacked
SRAM's channel-side pin has two ways out: the channel, or the interior. Once
the pin nets that need the channel outnumber its tracks, the interior's
finite price wins, and no retry creates tracks. `macros[].keepout` is a
placement blockage and adds none either. sky130-npu's channel carries 110
such pins against the same 63 tracks.

What the reduced case does not establish: the exact threshold of either
block, since placement decides which nets share a channel, and anything
about designs whose macros are obstructed below the top signal layer, where
that layer stays available over the interior. It also does not show that
either block routes once its channels are relieved of that demand.

The limit is documented rather than fixed. klt cannot make FastRoute treat a
zero-capacity edge as impassable, and the CUGR retry starts every net over,
so it inherits the whole design's congestion rather than relieving it. When
`blocked_gcell_segments` names nets inside a macro footprint, count that
macro's channel-side pins against the channel they face. Since issue #10486
the floorplan stage makes that count itself, and the envelope names the pin
edge behind each net: see "Macro pin gaps" below.

Recommended workaround, each a downstream decision:

- **sky130-npu#43**: banks 0 and 1 are stacked 15.4 µm apart with 110 pins
  facing the channel between them. Give those pins more than one open side,
  or widen the channel. Each GCell row of channel adds about 32 tracks
  (`met1` 20, `met3` 10, `met5` 2), so a gap of five rows or more roughly
  doubles what the two-row channel offers. The same applies to any further
  stacked pair.
- **sky130-riscv-soc#37**: the 73-80 µm gaps already hold far more tracks
  than their 144 facing pins need. There the 85 blocked edges on 14 nets sit
  beside 75 units of ordinary overflow outside the footprints, so the
  zero-capacity segments are where FastRoute gave up on nets in a design
  that is congested on its legal resources. Relieving that congestion comes
  first; the blocked segments follow it.

See `tests/test_place_and_route_blocked_gcell_sram_live.py`.

#### Macro pin gaps (`stages[0].macro_pin_gaps`, issue #10486)

A net on a hard macro's pin leaves through the space in front of that pin:
the gap to the next macro, or to the die boundary. When the wired pins that
open into a gap outnumber its routing tracks, the remaining nets go through
the macro interiors and the route fails with `route_blocked_gcell_overflow`,
one gap per attempt. The floorplan stage reports every such gap, so a
`target_stage: "floorplan"` run of a few seconds answers what a full route
takes minutes to raise.

The `floorplan` entry of `stages[]` carries `macro_pin_gaps`. For the
stacked SRAM fixture above with 32 nets per bus (the two outer gaps, which
face the die boundary, are left out here):

```json
{
  "status": "measured",
  "reason": null,
  "undersized_count": 1,
  "gaps": [
    {
      "kind": "macro",
      "direction": "horizontal",
      "edges": [
        {"instance": "u0", "side": "north", "pin_count": 32, "connected_pin_count": 32},
        {"instance": "u1", "side": "south", "pin_count": 32, "connected_pin_count": 32}
      ],
      "pin_count": 64,
      "connected_pin_count": 64,
      "gap_um": 15.435,
      "gcell_count": 2,
      "tracks": 62,
      "tracks_by_layer": {"met1": 41, "met3": 20, "met5": 1},
      "pins_exceed_tracks": true
    }
  ]
}
```

| Field | Meaning |
|---|---|
| `status`, `reason` | `"measured"` when the probe's run finished and the engine reported every gap. `"unmeasured"` names why in `reason`; every gap keeps its edges and `pin_count`. A gap whose measurement the engine completed before the failure keeps its measured fields. The engine-measured fields of a gap it never completed are `null`. |
| `undersized_count` | Gaps whose `pins_exceed_tracks` is `true`. |
| `gaps[].kind` | `"macro"`: two macro edges face each other. Both are in `edges`, the lower or left one first, and their pins are summed. `"die"`: one edge faces the die boundary. |
| `gaps[].direction` | `"horizontal"` for a gap between north and south edges: nets leave along it on the horizontal layers and `gcell_count` counts GCell rows. `"vertical"` for east and west edges, vertical layers and GCell columns. |
| `gaps[].edges[]` | `instance` and `side` (`north`, `south`, `east` or `west` of the placed footprint, after `orientation`). `pin_count` is the LEF signal pins with a shape on that edge that look into this gap. `connected_pin_count` is how many of them the netlist wires to a signal net, read from the engine. |
| `gaps[].pin_count`, `connected_pin_count` | The sums over `edges`. |
| `gaps[].gap_um` | Distance between the facing edges, or from the edge to the die boundary. |
| `gaps[].gcell_count` | Whole GCell rows or columns that lie inside the gap. |
| `gaps[].tracks`, `tracks_by_layer` | Free tracks in those GCells on the signal layers that run along the gap, at the cross-section along the pins' extent that offers the fewest. |
| `gaps[].pins_exceed_tracks` | `connected_pin_count > tracks`. Always `false` for abutting edges (`gap_um` 0), whose pins connect without a wire (issue #10154). |

The whole block is `null` when no macro signal pin sits on a footprint edge,
which includes every macro-free request.

The track count is FastRoute's own, not a pitch estimate. After the
floorplan stage succeeds, klt reloads its checkpoint in a second OpenROAD
process (below) and builds the router's capacity grid on the
fixed geometry alone (macros, power grid, tap cells) under the request's own
`library.route_layers`, `route_clock_layers` and `route_layer_adjustments`,
and reads capacity minus blocked usage per GCell. That is what removes the
tracks under the power straps and the top signal layer beside an obstructed
macro; a pitch estimate credits both and reports no shortage here.

A pin faces the nearest macro whose footprint overlaps the pin's own extent
along the edge, and otherwise the die boundary. One edge can therefore appear
in more than one gap, when a neighbour covers only part of it.

Each gap with `pins_exceed_tracks: true` adds one entry to `warnings`. It is
also written to stderr when the floorplan stage finishes, before placement
starts, so it is visible when the route later fails and no response is
assembled. A `--resume`d floorplan replays the block and the `warnings`
entry from its record.

```text
macro pin gap (issue #10486): u0.north (32 of 32 pins wired) and u1.south
(32 of 32 pins wired) face each other across 15.435 um: 2 whole GCell rows
offer 62 horizontal routing tracks (met1 41, met3 20, met5 1) for 64 wired
pins. Nets that find no track there are routed through macro interiors and
fail global routing with route_blocked_gcell_overflow; widen the gap or
move pins to an edge with more room (stages[0].macro_pin_gaps)
```

Measured on OpenROAD `26Q3-1510-g6cb3f2b704` with sky130A and the `sky130hd`
power preset:

| Case | Wired pins | Gap | Whole GCells | Tracks | Warning | Route |
|---|---|---|---|---|---|---|
| Stacked SRAMs, 32 nets per bus | 64 | 15.435 µm | 2 rows | 62 (`met1` 41, `met3` 20, `met5` 1) | yes | `route_blocked_gcell_overflow` |
| Stacked SRAMs, 24 nets per bus | 48 of 64 | 15.435 µm | 2 rows | 62 | no | clean |
| One SRAM at `R90`, west edge 12 µm from the die boundary | 32 | 12 µm | 1 column | 22 (`met2` 15, `met4` 7) | yes | not run |
| The same, 30 µm from the die boundary | 32 | 30 µm | 4 columns | 78 (`met2` 52, `met4` 26) | no | not run |

The 62 tracks are one fewer than the 63 quoted for the channel's mouth
above. That probe ran without a power grid and read the channel's east end.
This report runs with the power grid in place and reads the cross-section
with the fewest tracks along the pins' own extent, which has one `met5`
track.

Limits:

- It is a pointer, not a routability proof. A gap with enough tracks can
  still fail on congestion elsewhere (sky130-riscv-soc#37 above), and a
  flagged gap can route when its nets end inside the gap, for example on a
  die-edge pin directly in front of the macro pin. The comparison counts
  wired pins, not nets that must travel along the gap.
- Only whole GCells count. The partial rows beside the fixture's channel
  hold 0 and 4 `met1` tracks, and the route fails at 64 pins against the 62
  tracks of the whole rows. A gap narrower than one GCell reports 0 tracks.
- Only pins with a shape on the footprint boundary are counted, and LEF pin
  coordinates are read relative to the footprint's lower-left corner
  (`ORIGIN 0 0`).
- A run without `request.power` draws its `met1` row rails at the route
  stage, after this measurement, so their tracks are not subtracted.
- The measurement can fail. The stage still succeeds, `status` is
  `"unmeasured"`, `reason` says why and one `warnings` entry says so. See
  "The measurement runs in its own process" below.

##### The measurement runs in its own process (issue #11124)

The measurement empties the design it works on, and some designs end
OpenROAD while it runs (`[CRITICAL ORD-2008] unknown master term type`). A
`CRITICAL` exits the process, which a Tcl `catch` cannot intercept. The
measurement runs after the floorplan stage succeeds. Its separate invocation,
`pnr_<top>_floorplan_macro_gaps.tcl`, reads the floorplan checkpoint with
`read_db`. Later stages read the same, unchanged checkpoint.

| What happens to the measurement | `reason` |
|---|---|
| The process exits nonzero, including a `CRITICAL` or a crash part-way | `the probe's OpenROAD run exited with code <N>`, followed by the engine's first `[CRITICAL`/`[ERROR` line, or failing that its last bare `Error:` line. With neither, the last three lines of stderr follow, or of stdout when stderr has none (at most 500 characters, without a crash stack trace or the measurement's own records) |
| Its script cannot be prepared or written, it cannot launch, or it runs past `stage_timeout_s` (which bounds it separately from the stage) | `the probe's OpenROAD run failed: <cause>` |
| A command raises an ordinary Tcl error | The Tcl error message; the script catches it and exits 0 |
| The cell library has no verified signal routing range | `no verified signal routing range for cell_library '<name>'`; no process is launched |

A gap counts as measured only when the process printed its whole record,
newline included. A line cut short by a crash is ignored. Records printed
before a nonzero exit or a timeout are kept.

The gap records come from the LEF and the placement, not from that process,
so every gap keeps its edges and `pin_count` however it ends. Its output is
retained with the other invocations (see "Retained OpenROAD logs") and listed
in `engine_logs`, where its `returncode` can be nonzero while `status` is
`"ok"`. A request with no macro signal pin on a footprint edge launches no
extra process.

When the route does fail with `route_blocked_gcell_overflow`, the envelope
names the pin edges behind the nets. Just before `global_route` the route
stage writes `<top>_route_macro_pin_nets.tsv` (instance, pin, net) from
OpenDB, so the nets are the ones the router saw. Then, in
`congestion.global_route.blocked_gcell_segments`:

- `nets[].macro_pins` lists `{"instance", "pin", "side"}` for each macro pin
  on that net. `side` is `null` for a pin that touches no footprint edge, and
  a corner pin has one entry per side. A net with no macro pin of its own,
  such as the input of a buffer that drives one, lists `[]`.
- `by_macro_edge` lists `{"instance", "side", "net_count", "edge_count",
  "overflow_sum"}`, worst first. It covers every blocked record, not only the
  20 nets listed. A record counts once for each distinct pin edge its nets
  have a pin on, so the sums across edges can exceed the block's own
  `overflow_sum`.
- Both are `null` when the record is missing, with the reason under
  `null_reasons["global_route.blocked_gcell_segments.by_macro_edge"]`.
  `by_macro_edge` is `[]` for a macro-free request.

The error message gains one clause naming up to five edges. On the 32-net
stack, 189 blocked edges are on 8 nets. Two of them are bank 0's read-data
nets `u0_out[1]` and `u0_out[8]`, on `dout1[1]` and `dout1[8]`, and the
clause reads `Their macro pins sit on u0.north (2 net(s), overflow 76).`
That is the edge the floorplan stage flagged. The other six are top-level
inputs with no macro pin.

See `tests/test_place_and_route_macro_gaps_live.py`.

#### Macro pins on routing tracks (`stages[0].macro_pin_tracks`, issue #10922)

The detailed router warns about a terminal when no routing track crosses any
of its pin figures:

```text
[WARNING DRT-0418] Term u_sram/A[3] has no pins on routing grid
```

Such a pin is a routing risk, not a proven open: the router may fail to
connect it, leaving routing to fail or the net open, or it may reach the pin
anyway. On the engine test design a net from one such pin to an on-track pin
routes with zero violations. OpenROAD prints the warning when the route stage
starts, after placement, CTS and global routing have been paid for, and only
in its log. A macro whose pins are narrower than
the pitch of their layer has a track through a pin only where its origin puts
one there, so many of its terminals can sit between the tracks at one origin
and none at an origin a fraction of a micrometre away.

The `floorplan` entry of `stages[]` carries `macro_pin_tracks`, read as soon
as `make_tracks` has run, so a `target_stage: "floorplan"` run has it. For
the test macro of `tests/test_place_and_route_macro_pin_tracks_openroad.py`
at `(1.075, 1.045)` µm, `R0`:

```json
{
  "status": "measured",
  "reason": null,
  "off_track_pin_count": 1,
  "off_track_macro_count": 1,
  "macros": [
    {
      "instance": "u0",
      "cell": "blk",
      "status": "measured",
      "reason": null,
      "checked_pin_count": 6,
      "off_track_pin_count": 1,
      "off_track_pins": ["C"],
      "on_track_offset_um": [0.0, -0.025],
      "on_track_origin_um": [1.075, 1.02]
    }
  ]
}
```

| Field | Meaning |
|---|---|
| `status`, `reason` | `"measured"` when every macro was evaluated. `"unmeasured"` names each macro that was not and why in `reason`; both totals are then `null`. |
| `off_track_pin_count`, `off_track_macro_count` | Over the measured macros: the pins no track crosses, and the macros with at least one. |
| `macros[].cell` | The master OpenDB placed: the LEF's `MACRO`. |
| `macros[].status` | `"measured"`, `"not_checked"` or `"unmeasured"`. The router checks the OpenDB block family (`BLOCK`, `BLOCK SOFT`, and `BLOCK BLACKBOX`), so any other is `"not_checked"`, with the reason and `null` counts: never a clean zero. `"unmeasured"` is a macro that could not be evaluated (the probe failed, the engine reported nothing for the instance, or OpenDB could not report all its pin figures). |
| `macros[].checked_pin_count` | The terminals the router checks: those connected to a net that is not special, as OpenDB has them once the power grid exists. An unconnected pin and one on a power net are left out. |
| `macros[].off_track_pin_count`, `off_track_pins` | The count and names of checked pins whose figures all miss the tracks. If only some pins could be read, the count is `null` and the list names the confirmed failures. |
| `macros[].unmeasured_pins` | Present when OpenDB could not report individual checked pins. Lists their names. The macro’s off-track count and suggested placement are then `null`. |
| `macros[].on_track_offset_um`, `on_track_origin_um` | The offset from the placed lower-left location and the nearest manufacturing-grid location where every checked pin is on a track, by Euclidean distance. Both are `null` if the finite track patterns permit no such location. An already feasible location has offset `[0, 0]`. |

The whole block is `null` when the request has no `macros`.

The rule is the router's own (`checkFig` in `drt/src/io/io_parser_helper.cpp`,
read at `26Q3-1510-g6cb3f2b704`), evaluated in database units as it is:

- A track crosses a figure when its coordinate lies within the figure's
  placed extent, edges included.
- The tracks are the ones `make_tracks` wrote, read back from OpenDB for the
  figure's own layer: every pattern of it, each up to its own track count.
- A `LEF58_BACKSIDE` layer counts for nothing: the router imports neither its
  tracks nor its pin figures.
- That build routes on non-preferred-direction tracks by default and
  `detailed_route` has no switch for it, so a line in either direction
  counts on bidirectional layers. Multi-mask and LEF58 rect-only layers count
  tracks in their preferred direction only.
- The check reads integer pin figures from the same OpenDB master as the
  router. These include decomposed polygons, rectangles imported from a
  `PATH`, each imported `ITERATE` copy, and the per-layer bounds of a via.
  Edges that fell between database units use the coordinates OpenDB stored.
- A terminal is off-grid when none of its figures is crossed.

Measured on that build with the test design: `met3` horizontal with a 0.68 µm
pitch, `met4` vertical with a 0.92 µm pitch, and six signal pins of 0.38 µm
squares.

| Origin (µm), orientation | Off-track pins | Nearest on-track origin (µm) | `DRT-0418` names |
|---|---|---|---|
| `(1.0, 1.0)`, `R0` and `R90` | none | the same | none |
| `(1.075, 1.045)`, `R0` | `C` | `(1.075, 1.02)` | `u0/C` |
| `(1.07, 1.03)`, `R0` | `C` | `(1.07, 1.02)` | `u0/C` |
| `(1.0, 1.0)`, `MYR90` | `C`, `D`, `E` | `(1.0, 1.2)` | `u0/C`, `u0/D`, `u0/E` |
| `(1.3, 2.1)`, `R270` | `B`, `C`, `D`, `E` | `(1.3, 2.13)` | the same four |

At each nearest origin the router prints no `DRT-0418`. With a single
0.38 µm square pin and the nearest tracks at x = 10 µm and y = 10 µm,
the engine test moves the macro from (1, 1) to (1, 9.52) µm. The pin edge
then touches the horizontal track.

The origin is never moved. To fail instead, set `macros[].require_pins_on_track`
on the macros that must be clean. The `floorplan` stage then fails before
placement starts, exit `1`, with an error that names each macro and its pins:

```text
klt place-and-route: openroad 'floorplan' stage failed: macro u0 has 1 checked
pin(s) that no routing track crosses (DRT-0418): C. The nearest origin with
every pin on a track is offset by (0, -0.025) um (macros[].require_pins_on_track)
```

Under `--format json` the envelope carries `error.code`
`macro_pins_off_track` and the block above as `error.macro_pin_tracks`. A
confirmed off-track pin triggers strict mode even when a sibling pin could
not be read. An unread pin alone does not trigger it.

Without the opt-in, each macro with off-track pins adds one entry to
`warnings`, also written to stderr when the floorplan stage finishes. A
`--resume`d floorplan replays the block and the `warnings` entry from its
record.

```text
macro pins off routing tracks (issue #10922): u0 has 1 of 6 checked pins that
no routing track crosses (C); the nearest origin with every pin on a track is
offset by (0, -0.025) um. The detailed router reports such a pin as DRT-0418
and may fail to connect it; move the macro, or set
macros[].require_pins_on_track to fail here (stages[0].macro_pin_tracks)
```

Limits:

- It is the `DRT-0418` condition, not an access-point proof. A pin no track
  crosses can still be routed, and a pin a track
  crosses can still get no access point (`DRT-0073`) when the via does not
  fit the figure or the layer above is obstructed.
- The suggested location accounts for the manufacturing grid and the routing
  tracks. Confirm die bounds, halos, and keep-outs before moving the macro.
- OpenDB supplies the loaded master, the placed orientation and the
  translation, including any nonzero LEF `ORIGIN`. When OpenDB cannot
  return the figures of a checked pin, `unmeasured_pins` identifies it.
  `off_track_pins` still lists proven failures on the other checked pins.
- Which terminals are checked is read at the floorplan stage, after the power
  grid exists. It is not read again at the route stage.
- The read-only probe runs inside a Tcl `catch` in the floorplan process.
  If it catches a Tcl error, the stage still succeeds and the report's
  `status` is `"unmeasured"`.

#### Library-only counterpart (`max_transition_violation_count_vs_library`, `max_capacitance_violation_count_vs_library`, issue #2357)

A caller-stated `constraints.max_transition_ns`/`.max_capacitance_pf` is
usually a **guard-band** handed to `repair_design` — tighter than the
liberty deck's own limit — so a nonzero
`max_transition_violation_count`/`max_capacitance_violation_count` above
does not by itself say whether the design breaks the *library's* own
design rule (a real signoff violation) or only overran the caller's own,
stricter target while staying comfortably inside the library's limit.
Open `library_limit_report_path` to read the pin names, limits, measured
values and slack for the library-only checks. Each report retains the
original OpenSTA slew and capacitance blocks under separate headings.
The top-level path and route-stage path identify the combined sweep.
For one corner they point to that corner's report. For several corners,
each `corners[]` entry has its own path. A clean or unswept corner and a
report that could not be written have a null path. Rerunning the sweep
clears the previous reports, including any corner removed from the request.

Two more additive fields, at the same top level / `corners[]` locations as
the pair above, close that: **`max_transition_violation_count_vs_library`**
and **`max_capacitance_violation_count_vs_library`** are the same
`report_check_types -max_slew`/`-max_capacitance -violators` check, run a
**second time** in the same already-paid-for sweep invocation —
immediately after `estimate_parasitics -global_routing` but **before**
`_design_rule_constraint_lines` applies any caller-stated
`set_max_transition`/`set_max_capacitance` override to the session. That
ordering is what makes this pass a pure liberty-limit verdict: nothing but
the loaded `.lib` decks' own declared limits is in force yet. Still **no
additional OpenROAD process launch** — the wall-clock cost above is
unchanged.

Reading the two pairs together: `max_transition_violation_count_vs_library
== 0` while `max_transition_violation_count > 0` means the design is clean
against the library and the nonzero count above is only a guard-band
overrun; both nonzero means the design genuinely breaks the library's own
limit. When the caller sets neither `constraints.max_transition_ns` nor
`.max_capacitance_pf`, the two passes never diverge — every field in this
pair is numerically identical to its non-`_vs_library` counterpart, since
nothing overrides the library check in between.

**There is deliberately no `max_fanout_violation_count`** (library-only or
otherwise). `constraints.max_fanout` is still emitted as a *constraint*, but
OpenSTA's
`sta::max_fanout_violation_count` takes OpenROAD down with a SIGSEGV inside
`sta::CheckFanouts::check` on a library that declares no fanout limit at all
(no `default_max_fanout`, no per-pin `max_fanout`) — reproduced at every
corner on `26Q3-1510-g6cb3f2b704` on a ~2500-cell design, issue #1709;
`sta::max_fanout_check_limit` on the same session returns the `1e30` sentinel
and is fine. That is exactly the class of library `constraints.max_fanout`
exists to serve, so a fanout *check* is not wired in here. If fanout
reporting is ever wanted, it has to come from the topology walk (`get_pins
-of_objects` per net, counting inputs) — slower, but it does not crash.

### Per-corner total negative slack (`total_negative_setup_slack_ns`, `total_negative_hold_slack_ns`, issue #1866)

Each `corners[]` entry's `setup_slack_ns`/`hold_slack_ns` are **worst-slack**
(WNS) only — how bad the single worst path at that corner is. They say
nothing about how *much* of the design fails at that corner: a corner with
WNS `-0.05 ns` from one marginal path and a corner with WNS `-0.05 ns` from
thousands of failing paths reported identically before this field existed.

Two additive fields close that, inside each `corners[]` entry only (the
top-level `total_negative_slack_ns` field already reports this for the
single nominal `pdk.corner` the design was built against, and is unaffected):

- **`total_negative_setup_slack_ns`** — that corner's own setup TNS
  (`report_tns_metric -setup`).
- **`total_negative_hold_slack_ns`** — that corner's own hold TNS
  (`report_tns_metric -hold`).

Both run in the exact same OpenSTA session that already produces that
corner's `setup_slack_ns`/`hold_slack_ns` — the combined sweep invocation
when exactly one corner is swept, or that corner's own single-corner
invocation otherwise (see "Per-corner breakdown" above) — mirroring the
`report_tns_metric -setup`/`-hold` pair `klt sta`'s own script already
issues alongside `report_worst_slack_metric`. **No additional OpenROAD
process launch**, so the wall-clock cost documented above is unchanged.
Before this field, recovering per-corner TNS cost one extra `klt sta`
invocation per corner against the same routed `def_path` — a full second
OpenSTA session re-reading the same ODB/DEF and liberty files this sweep's
own session already had loaded.

Naming deliberately spells both sides explicitly
(`total_negative_setup_slack_ns` / `total_negative_hold_slack_ns`), unlike
`klt sta`'s own implicit-setup `total_negative_slack_ns` — `corners[]`
already carries both an explicit `setup_slack_ns` and `hold_slack_ns` next
to each other, so an implicit-setup TNS field there would read
inconsistently.

## Post-route SPEF STA (`post_route_spef`, issue #948)

Issue #948 (Epic #700 Phase 3's
[post-route STA survey](../design/post-route-sta-survey.md) §4.1) closes the
gap that section's own §1.2 documents: today's `"route"`-stage timing
(`worst_slack_ns`/`total_negative_slack_ns`/violation counts, the top-level
fields below) is computed from `estimate_parasitics -global_routing` — a
coarse Elmore-style RC estimate over the global-routing Steiner topology, not
parasitics extracted from the actual detailed-routed geometry `write_def`
commits to disk.

`post_route_spef` / `post_route_sdf` accept the ASAP7 RVT library keys
`asap7sc7p5t_rvt` and `asap7sc7p5t_28_R` (issues #4559 and #7001).
The ORFS key `asap7sc7p5t_28` supports the PDN preset only. Both RVT keys
select `klt extract --deck asap7`, whose FinFET path
honours the `--def-net-names` and `--pins` options the pass passes, and
refuses the abstraction and `--pdk` the pass applies on a planar deck: an
ASAP7 pass extracts flat and abstracts neither `request.macros` nor the
standard cells (issue #10309; "Hard macros are abstracted" below). Both
gf180mcu standard-cell families are supported —
`gf180mcu_fd_sc_mcu9t5v0` and `gf180mcu_fd_sc_mcu7t5v0` (issue #5825)
resolve to the same `klt extract --deck gf180mcu` parasitics deck, which is
metal-stack-level first-order RC data shared by the two families (both route
over `Metal2-Metal5`). A library with no built-in extract deck fails at
request validation, before any engine runs, unless the request
[names one](#naming-the-extract-deck-for-a-custom-library-libraryextract_deck-issue-11834).

The optional boolean `post_route_spef` request field (default `false`) opts
in to a real-parasitics **A/B** pass on top of that existing behaviour, never
a replacement of it:

1. Once the `"route"` stage's DEF→GDS merge completes, `klt extract
   --parasitics` runs against the merged routed GDS (the same first-order
   lumped-RC engine [`docs/cli/extract.md`](extract.md) documents), and its
   per-net R/C model is written as SPEF via `--spef`. That extraction also
   passes `--def-net-names` (issue #951), so each routed net is named from
   the DEF net name KLayout's LEF/DEF reader left on its geometry rather
   than from GDS text labels — which the merge emits for top-level pins
   only. This is what makes the SPEF's `*D_NET` names the same strings the
   OpenSTA session in step 2 has linked.
2. A **second** `openroad` invocation, seeded from the `"route"` stage's own
   ODB checkpoint (`read_db`), loads that SPEF via `read_spef` and re-runs
   the identical `report_worst_slack_metric`/`report_tns_metric`/
   `report_check_types` calls the primary `"route"`-stage script itself
   uses — so `spef_sta`'s own `worst_slack_ns`/`total_negative_slack_ns`/
   `setup_violation_count`/`hold_violation_count` are directly comparable to
   the top-level fields on the identical routed design, differing only in
   parasitics source. Both use the same
   [clock mode](#clock-mode-clock_mode-issue-10681), which
   `spef_sta.clock_mode` states. Both sessions emit the violator reports from the same
   shared helper, so `spef_sta`'s counts cover the same check families
   (data + recovery/removal + clock-gating, issue #2741) as the top-level
   ones. That session also reads every `macros[].lib` resolved for the
   run's corner, in request order, right after the standard-cell liberty
   (issue #9322) — the same reload each stage script makes after its own
   `read_db`, which restores no library state — so a hard macro is timed
   there too: through `spef_sta`, and in the SDF `post_route_sdf` writes
   from the same session. A request with no `macros`, or none declaring a
   `lib`, gets the script it got before #9322, byte for byte.
3. **Net-name correlation is explicitly checked, not assumed** (the survey's
   own flagged open risk: does `klt extract`'s net naming correlate with
   OpenSTA's own flat linked-design net list?) — before `read_spef` runs,
   the check is measured in **both directions** against the design already
   loaded from the checkpoint:

   - `spef_sta.nets_annotated` / `.nets_total` — SPEF-side: how many of the
     names the SPEF declares exist in the design (`get_nets -quiet` per
     name). Extraction is flat, so the SPEF also carries every standard
     cell's own internal nodes, which a gate-level linked design has no
     counterpart for; **this ratio cannot reach 1 by construction** and is
     reported for completeness, not as a gate.
   - `spef_sta.design_nets_annotated` / `.design_nets_total` — design-side:
     how many of the nets OpenSTA actually times the SPEF names at all.
     This is a **name-match count, not evidence that parasitics were
     applied to the timing**; it is the ratio the in-flow
     `annotation_complete` is keyed on, and that field is name-correlation
     based only (it does not have the four-check semantics of
     `klt sta`'s `spef_annotation.annotation_complete` — see
     [`sta.md`](sta.md), the machine-checkable signal).

   A shortfall is spelled out in words in `spef_sta.annotation_warning`
   (`null`, with `annotation_complete: true`, only on a full design-side
   match). A caller comparing `spef_sta`'s timing numbers against the
   top-level ones **must** check the design-side pair first.

### Extracting with OpenRCX (`post_route_spef_engine`, issue #12654)

Step 1 above is the default engine, `"klt"`. `"openrcx"` runs OpenROAD's
OpenRCX on the routed DEF instead, as [`klt extract`'s OpenRCX
engine](extract.md#openrcx-engine-spef-from-a-routed-def-issue-12076) does,
with the PDK's own rules file. Steps 2 and 3, `post_route_sdf` and its options
are the same for both engines.

```json
{
  "post_route_spef": true,
  "post_route_spef_engine": "openrcx",
  "post_route_sdf": true
}
```

OpenRCX reads the routed DEF, the tech LEF of `pdk.interconnect_corner`, and
the cell, I/O and macro LEFs the flow used. It reads no GDS and no `klt
extract` deck, so "Hard macros are abstracted" below does not apply, and a
library with no deck can use it. The two engines are
[different parasitic models](extract.md#which-parasitic-model-this-is) and are
not expected to give the same slack. Selecting an engine does not turn the pass
on; `post_route_spef` does.

**Which rules file.** One file is used, for `pdk.interconnect_corner` (default
`nom`). Without `post_route_spef_rules` it is the first of these that the
resolved PDK variant ships in `libs.tech/librelane/`:

| File | Shipped by |
| --- | --- |
| `rules.openrcx.<variant>.<corner>` | gf180mcuC, gf180mcuD |
| `rules.openrcx.<variant>.<corner>.calibre` | sky130A |
| `rules.openrcx.<variant>.<corner>.spef_extractor` | sky130A, sky130B |

That is the flavour the PDK's own LibreLane `config.tcl` selects. Any other
file, such as a `.magic` flavour, has to be named:

```json
"post_route_spef_rules": "$PDK_ROOT/gf180mcuD/libs.tech/librelane/rules.openrcx.gf180mcuD.nom.magic"
```

The value is an absolute path, a path relative to the request file, or a path
under `$PDK_ROOT`, which is the root of the PDK the run resolved. `klt` does not
check that a named file belongs to the variant or the corner. With `--backend
batch` a file outside the request directory is refused, and a `$PDK_ROOT` path
is looked up in the worker's PDK.

**Failures.** Each of these is an error (exit 1), and neither engine falls back
to the other:

- before the first stage runs: an unknown engine; `post_route_spef_rules`
  without `post_route_spef_engine: "openrcx"`; a rules file that is missing or
  unreadable; a variant that ships none of the three files for the corner, such
  as gf180mcuA, gf180mcuB or any PDK that names its rules differently. The
  message names the file that was looked for;
- at `spef_extraction`, after routing: an OpenRCX failure, no SPEF, a SPEF with
  no nets, or an input (the rules file, say) that is itself the
  `<top>_route.spef` this run would write. The timing session does not run, so an
  older SPEF in the output directory is never timed. Fix the request and use
  `--resume`.

**Response.** `spef_sta` has the same fields, and four more that are present
only with this engine:

| Field | Meaning |
| --- | --- |
| `engine` | `"openrcx"`. |
| `rules_path` | The rules file used, with symbolic links resolved. |
| `rules_content_hash` | `sha256:` digest of the bytes OpenRCX read. |
| `extraction_warnings` | OpenRCX's own `[WARNING RCX-...]` lines, and a line when the SPEF has fewer nets than the DEF. `[]` when there are none. |

The SPEF is `<top>_route.spef`, whichever engine wrote it. A symbolic link
already under that name is replaced, not followed. Every net it names
is a design net, so `nets_annotated` normally equals `nets_total`; the
design-side pair is still the one to check. `--check --rerun` runs OpenRCX
again. It compares `rules_path` by file name and `rules_content_hash` exactly,
so new bytes at the same path are drift even when no slack moved.

### Naming the extract deck for a custom library (`library.extract_deck`, issue #11834)

The built-in deck table is keyed on the library name. A custom standard-cell
library on a supported process names its deck in the request instead, beside
the other [`request.library`](#request) inputs it supplies:

```json
{
  "library": {
    "extract_deck": "sky130",
    "cts_buffer": "acme_clkbuf_4",
    "route_layers": {"low": "met1", "high": "met5"},
    "antenna_diode": {"cell": "acme_diode_2", "pin": "DIODE"},
    "wire_rc": {"resistance_ohm_per_um": 0.0016, "capacitance_pf_per_um": 0.0002}
  },
  "post_route_spef": true
}
```

The accepted names are `asap7`, `gf180mcu`, `sg13cmos5l`, `sg13g2` and
`sky130`. The named deck is used by both consumers of a deck:

- the `post_route_spef` extraction, and so `post_route_sdf`;
- the routed pin-connectivity audit
  (`congestion.completeness.pin_connectivity`), with or without
  `post_route_spef`. Without a deck that audit reports
  `status: "unchecked"` for a custom library. With one it runs, and a
  confirmed open fails the run as it does for a built-in library.

These requests are refused, each before any engine runs:

- a value that is not one of the accepted names, a non-string included;
- a name that differs from a built-in library's own deck. Repeating that
  deck is accepted and changes nothing;
- a deck of another process family than the resolved PDK variant. The family
  is read from the variant's name (`sky130A` is `sky130`, `ihp-sg13g2` is
  `sg13g2`). A variant whose name states no family, such as a `klt-pdk.json`
  install named `acme`, is refused too, because the match cannot be verified.
  This check applies whenever the field is given;
- `post_route_spef: true` for a library with neither a built-in deck nor this
  field, unless `post_route_spef_engine` is `"openrcx"`, which uses no deck.

The family check reads the PDK that liberty resolution picks. It is skipped
when that resolution fails, so the run reports that failure instead. A batch
submitter without the library installed leaves the check to the runner.

The deck supplies the layer map and first-order RC values of its process. It
says nothing about the custom cells, so check
`spef_sta.annotation_complete` as for any run. `--eco` and `--from-def` run
no extraction and no pin audit: they check the name and any built-in match,
and use no deck.

### Hard macros are abstracted (`request.macros`, issue #9312)

**Not on a FinFET deck (issue #10309).** `klt extract` refuses
`--abstract-cells`, `--abstract-cell-lef` and `--pdk` on `asap7` before it
reads a device ([`extract.md`](extract.md#asap7-finfet-extraction-issue-2761),
"Not supported"), so a `post_route_spef` pass on either ASAP7 RVT library
abstracts nothing: the macros and the standard cells are left as they are and
their interiors are searched for devices, as before #9312 and #9324. The SPEF
still carries the routed DEF's nets with their `*CONN` entries
(`tests/test_place_and_route_asap7_spef_sdf.py` runs that route). That is
what the pass did at `klayout-tools` 0.10.0. At 0.10.9 it handed the FinFET
path the standard-cell abstraction and exited with that refusal after the
route and the DEF→GDS merge had completed, writing no SPEF and no SDF; the
pass now withholds the abstraction instead. A `request.macros` entry is
searched flat on that deck too — the case #9312 exists to avoid on a real
hard macro, whose hierarchy has no FinFET black-box mode.

**Abstract-only macros on the FinFET deck (issue #10321).** A hard macro
placed from an abstract LEF view contributes pin metal and no devices to the
merged GDS. When KLayout purges these device-free instances, the pass's
`--def-net-names` extraction preserves the named nets wired only to their
pins. A port-to-macro net such as `( PIN in_a ) ( u_macro A )` keeps its
`*PORTS` entry. A net between two macro pins stays internal. Both kinds
have a `*D_NET` block with the routed wire's parasitics and `*CONN` entries
for the endpoints listed in the DEF. A bare `klt extract --deck asap7`
without `--def-net-names` still purges these nets
(`tests/test_place_and_route_spef_finfet.py`).

The extraction in step 1 abstracts every `request.macros[]` entry whose pins
`klt extract` can resolve (see "Hard-macro placement" above). A black box's
pins come from **either** source: pin labels drawn on the macro's own cell in
the routed GDS, or `PORT` `RECT`/`POLYGON` geometry of its LEF `MACRO` (a
port drawn as `PATH` gives the LEF reader no box). Such a macro is handed to
`klt extract` as `--abstract-cells <master>` with `--abstract-cell-lef
<lef>` — the master is `macros[].cell`, the LEF is `macros[].lef`, and there
is no request knob. The macro's interior is never
searched for devices (a real hard macro's GDS is a hierarchy of thousands of
leaf cells, and flat device recognition over one does not complete in any
practical bound). The macro's pins reach the written SPEF's `*CONN` entries
through the routed DEF's own `NETS` section (`def_net_connections`, issue
#961) exactly as any other instance's do, and the top-level nets keep their
`*D_NET` blocks. A macro with neither pin source — no readable LEF `PORT`
box and no label on its GDS cell — gives a black box no pin to bind (`klt
extract` refuses it, after device recognition has already run), so it is
left flat as before rather than failing the pass. The routed GDS is read an
extra time, by the pass itself, only to look for those labels on a macro
whose LEF gave no box.

**The platform's standard cells are abstracted in this pass too (issue
#9324).** Every `MACRO` the cell LEF declares — the merged library LEF the
flow already linked and merged against, so the set is exactly the platform's
standard cells, fillers and tap cells included, whatever their naming
convention — is handed to `klt extract` as an `--abstract-cells` pattern,
with that LEF as a further `--abstract-cell-lef` pin source. This is always
on and has no request knob: the pass times the top-level routing and never
wants a standard cell's internal parasitics. A standard cell keeps and
loses what a macro does — routing, via and label layers stay so a parent's
connection to a pin reaches through them, device-recognition layers are
erased. Unlike a macro, a standard cell that resolves no pin from either
source **fails the pass** rather than being left flat:
`PlaceAndRouteError` naming `request.post_route_spef` and the cell type.
The extractor refuses to abstract such a cell, and leaving it flat would
quietly put one cell's internal devices back into a SPEF whose nets are
meant to carry none.

When a macro's LEF is that pin source, the same extraction is also given the
PDK the request already resolved — `--pdk <variant> --pdk-root <root>`, the
install the liberty and the LEFs came from, never a re-search — so each
`PORT` box is probed on its own declared `LAYER` (issue #2658) instead of
bottom-up through the deck's metals. Without it a `PORT` on an upper metal
whose centre sits over the macro's own interior `li1`/`met1` wiring resolves
onto that wiring's synthesized net: in issue #9323's live run, a 123-pin
sky130 SRAM with `met3`/`met4` ports had about 15 signal pins of its `X` card
in `<top>_route_parasitics.spice` bound to `net25`..`net40` instead of their
DEF nets. The SPEF's `*CONN` entries never had that fault; they come from the
DEF. Two limits. A resolved PDK also binds device models, so on such a request
the by-product deck's `M` cards become PDK-bound `X` cards, exactly as `klt
extract --pdk` writes them (the SPEF and every `spef_sta` field are
unchanged). The standard-cell library alone leaves device-model binding at
the extractor's default. A hard macro with no resolvable pins also leaves
that default in place. The pass withholds `--pdk` on `asap7`, because
`klt extract` refuses it on a FinFET deck.

What this does **not** change:

- The top-level nets' `*D_NET` blocks and their `*CONN` entries. Both come
  from the routed DEF's `NETS` and `PINS` sections, not from the
  abstraction, so the net names and the `*I` pin entries are the same with
  the standard cells abstracted, and the `*I` caveats below still apply. On
  the small fixture (`tests/test_place_and_route_spef_macro_extraction.py`)
  the `*CONN` lines are identical with the inverter flat and abstracted,
  and the live lane's SDF `INTERCONNECT` endpoints,
  `design_nets_annotated`/`design_nets_total` and `annotation_complete` are
  the same too. `spef_sta.nets_annotated`/`nets_total` (SPEF-side) is still
  reported for completeness, not gated: `nets_total` also counts the
  unlabelled islands of kept metal that an abstracted cell's pins land on
  (a standard cell's internal stub, a macro's interior net), which the
  gate-level design has no name for and the SPEF omits.
- Routing metal stays in the layout. Abstraction keeps a matched cell's
  routing, via and label layers, so the pass's cost still scales with the
  metal that remains — the macro's own metal, the fillers' rails and
  local-interconnect dots — and abstracting the standard cells does **not**
  make the pass quicker: on the same host and the same 120-cell + SRAM top
  the extraction took 1782.8 s with the macro alone abstracted and 1800.4 s
  with every standard cell abstracted too, 93% of it in `parasitics_compute`
  over the kept routing stack ("Hard macro with `post_route_spef`" under
  "Live verification"). That remaining cost was #9372's: windowing the two
  per-fragment lookups then took `parasitics_compute` from 1,850 s to 389 s
  on the same shape, live (`docs/design/sky130-sram-spef-live-run.md`).
- The session in step 2 links the same libraries either way: the abstraction
  alters only what `klt extract` sees, and that session reads every
  `macros[].lib` for the run's corner, so a hard macro is timed there too, in
  `spef_sta` and in the SDF (issue #9322; step 2 above has the contract).

### Net-name correlation: measured, and it is now complete

The survey's flagged risk materialised when `post_route_spef` first shipped
(issue #948): correlation measured **0 of 981 / 1904 / 449** nets on
`gcd`/`modexp`/`mult8`. Issue #951 closed it. Re-measured live against
`openroad/orfs:latest` (OpenROAD `26Q3-1080-gab6fd26351`), sky130A,
`seed: 1`, `target_stage: "route"`, on all three corpus proxy designs:

| design | `design_nets_annotated` / `design_nets_total` | `nets_annotated` / `nets_total` |
|---|---|---|
| `gcd` | **537 / 537** (100%) | 537 / 1356 |
| `modexp` | **760 / 764** (99.5%) | 760 / 2458 |
| `mult8` | **276 / 276** (100%) | 276 / 655 |

**What was wrong**: `klt extract` derived every net name from GDS *text
labels* ([`docs/cli/extract.md`](extract.md)'s "Coverage"), and the
`"route"` stage's DEF→GDS merge emits labels for **top-level pins only** (52
texts on `met2.LABEL` for `gcd`). Every internal routed net therefore
reached the SPEF under a name KLayout synthesised for an unlabelled net
(`$1009`, …) or built by joining the standard-cell pin labels that happen to
touch it (`A,X`) — neither of which is what OpenSTA calls that net in the
linked design (`_019_`, `req_msg[3]`, …).

**What fixed it**: the names were in the routed GDS all along, just not as
labels. KLayout's LEF/DEF reader records each routed-net shape's DEF net
name as a **GDS shape property** (`net_property_name`, default `1`), and
GDS `PROPATTR`/`PROPVALUE` round-trips it. The extraction behind
`post_route_spef` now passes `--def-net-names`
([`docs/cli/extract.md`](extract.md)) to read it. **No routed-GDS artifact
change and no corpus fixture regeneration were needed** — the committed
`tests/corpus/place_and_route/gcd.gds.gz` already carried all 458 of that
design's DEF net names, which is what
`tests/test_extract.py::test_def_net_names_recovers_the_routed_corpus_designs_own_net_names`
asserts.

**Re-deriving a deck rule natively over this GDS (issue #7715).** The
property sits on the routed wires only; library cell and via-cell shapes
carry none. A native `klayout.db` rebuild of a deck rule that builds its
regions with `kdb.Region(cell.shapes(layer))` sees it: merged semantics then
keeps a wire that ends inside a via pad as its own polygon, and
`Edges.enclosing_check` reports wire-to-pad abutments the packaged deck does
not. For such a rebuild, read the GDS with
`LoadLayoutOptions.properties_enabled = False` (or otherwise ignore the
properties); keep the default read for `klt extract --def-net-names`, which
needs them. Recursive regions ignore properties by default. Both
`klt drc` engines gave the same results with and without the tag. Measured on the
`klayout` module 0.30.13 and 0.30.14 for the `enclosing_check` rebuild only
-- no claim for other primitives. The minimal repro, its numbers and the
`klt drc` measurements are in [`drc.md`](drc.md#re-deriving-a-deck-rule-natively-over-a-routed-gds-issue-7715).

**Why the two ratios differ so much.** When #951 landed, extraction was
flat, so the SPEF also carried every standard cell's *internal* nodes (819 of
`gcd`'s 1356 `*D_NET` blocks). Since #9324 the pass abstracts the standard
cells ("Hard macros are abstracted" above), so what keeps `nets_total` above
the design's net count now is the unlabelled islands of kept metal that an
abstracted cell's pins land on — 393 `$N` nets of 655 on the 120-cell + SRAM
top, which the SPEF omits. A gate-level linked design has no counterpart for
any of those by construction, so the SPEF-side ratio says nothing about
annotation quality; the design-side ratio is the one that does.

**Which nets the design-side counters exclude.** Both timing flows exclude
internal nets with no terminals, and internal nets connected to just one
instance output and no top-level port. Both have no load for routed
parasitics to delay. Nets with a sink or a top-level port count. When
OpenSTA lists no pins, the check confirms the net has no physical
terminals in OpenDB. A failed connectivity query keeps the net in the
comparison. `klt sta`'s
[`spef_annotation`](sta.md) field documents the same exclusion.

**`modexp`'s 4 unmatched nets were the shape issue #1488 later closed.** They
are `_0583_`…`_0586_` — tie-cell (`conb_1`) `LO` outputs whose DEF entry is
`- _0583_ ( _1300_ LO ) + USE SIGNAL ;` with **no `ROUTED` geometry at
all**. A net with no wire had no shape to carry a net-name property (it
equally has no interconnect parasitics to report, so `annotation_complete`
stayed `false` for that run, correctly and conservatively). The merge now
synthesizes that missing name carrier from the net's own pin geometry — see
"Unrouted single-pin net names" below.

### Top-level pins on the conductor layer (issue #5700)

Some KLayout LEF/DEF layer maps declare a routing layer's `NET` and `PIN`
purposes on **separate** lines (`met1 NET,SPNET,VIA 68 20` / `met1 PIN 68 16`).
KLayout's DEF reader then draws a top-level `PINS` rectangle on the pin
purpose only, and its name label sits at that rectangle's *centre*. When the
router's wire merely touches one end of a long rectangle, no conductor covers
the label point, so `klt extract` never names the net, promotes no pin, and
every downstream `klt lvs` / `klt pex` / `klt signoff` reports a design-level
connectivity mismatch.

The merge therefore reads the DEF through a derived layer map: every original
line (pin-purpose and `NAME` entries included) is kept, and one
`<layer> PIN <conductor layer> <conductor datatype>` line is appended per
layer that declares both purposes on separate lines. The pin rectangle is then
drawn on both pairs, the label stays where the deck reads it and is not
duplicated. A layer declaring only one purpose, or both on a single line
(sky130's `LEFPIN,NET,SPNET,PIN,VIA`), is passed through unchanged, and the
PDK's own map file is never modified. The additive `pin_conductor` response
field reports what was staged.


### Unrouted single-pin net names (issue #1488)

The `net_property_name` mechanism above only reaches geometry KLayout's DEF
reader **draws**: a `NETS` record's `ROUTED`/`NEW` wires, in the top cell. A
net with exactly one instance pin and nothing to route to — the tie-cell
outputs above, and any synthesis-inserted constant driver — has no wire, so
nothing carried its name and `klt extract --def-net-names` fell back to
extraction's synthesized `$<id>`. That is not cosmetic: several
structurally identical unnamed nets in one design are exactly what makes a
downstream `klt lvs` comparison report an ambiguous-pairing `topology`
warning per net (`status` stays `"match"`, but `mismatch_count` climbs and a
caller has to know to special-case them).

Such a net's only physical presence is its instance's **pin geometry**,
which lives inside the standard cell's own macro cell — shared by every
instance of that cell type, and referenced from the top cell rather than
drawn into it — so no change to which property `--def-net-names` reads could
have found it. The merge closes it from the other side instead, resolving
each such net to a *point* and drawing the missing name carrier there:

1. The DEF's own `NETS` section gives each net's `(instance, pin)` list (the
   same parse issue #961's SPEF `*CONN` correlation already uses). Only nets
   with exactly one entry are considered, and only those no routed-metal
   shape already names — so the issue #951 path above is untouched.
2. KLayout's LEF/DEF reader already records each DEF `COMPONENTS` entry's own
   instance name on the placement it creates
   (`LEFDEFReaderConfiguration.instance_property_name`, default property
   `1`), which is what resolves `(instance, pin)` to **one** placement rather
   than to the macro cell every instance shares.
3. The macro's LEF `PIN`/`PORT` rectangle, mapped through that placement's
   transform, gives the pin's placed centre; the open_pdks layer-map file
   (`layer_map` above) maps the `PORT`'s LEF layer name to the GDS
   layer/datatype the cell's GDS view draws that pin on.
4. A marker box carries the DEF net name under the same shape property.
   For a coarser stream, the pass tries each one-output-dbu square on the
   **chosen stream grid** that contains or touches the pin centre. It
   draws a marker when KLayout's integer-region subtraction finds the
   entire square covered. For a native or finer stream, it first tries the
   2 dbu square with even source-dbu edges (issue #9197), then the box
   centred on the pin.
   `LayoutToNetlist.probe_net` can resolve the marker to the real net.

**Manufacturing grid** (issue #12379). A marker sized in database units can
sit off the tech LEF's `MANUFACTURINGGRID`: on gf180mcu it was a 1 or 2 nm
Metal1 box against a 0.005 um grid. The pin's own metal covers it, so the
merged-region `klt drc` reads clean, while `klt precheck --grid-um 0.005`
checks each shape and reports `offgrid`. When a candidate above could be off
the grid, the pass first tries squares whose edges are on both the grid and
the stream dbu, containing or touching the pin centre: an even-source-dbu
square, then a single grid cell. On a gf180mcu DEF at 0.0005 um the two are
the same 5 nm square. The marker is larger than before on any such PDK (for
example 10 nm on a sky130 DEF at 0.001 um), and a PDK whose grid already
divides the marker is unaffected.

If conductor covers no on-grid square, the pass still draws the stream-grid
marker, so the net keeps its name, and reports it: one entry in
`def_net_names.off_grid_markers` and one `warnings` line, on both the route
stage and `--from-def`.

**Scale** (issue #11673). The pass checks pins in DEF order. Each coverage
test includes earlier accepted markers that touch the candidate on the same
layer. This matters at diagonal conductor edges, where integer rounding can
make even an edge-touching marker affect the next pin. The pass writes all
markers after the last query, so KLayout can reuse the top cell's shape
index throughout.

On a synthetic layer read from GDS with KLayout 0.30.14, finding and
writing 200 markers took 0.071, 0.082 and 0.087 ms per marker at 100,000,
400,000 and 1,600,000 shapes, respectively. Inserting each marker immediately
took 5.3, 19.4 and 87.7 ms per marker on the same inputs. These medians
from three runs exclude the initial index build and the scan for routed names.

The additive `def_net_names` response field reports what the pass did.
Anything it could not resolve — no layer-map file to translate the `PORT`
layer name through, a macro or pin the LEF never declares, or no covered
marker box at the pin centre on the applicable grid — is named in
`def_net_names.unresolved_single_pin_nets` and simply keeps the pre-#1488
`$<id>` fallback downstream; the merge itself never fails over it.
`def_net_names.off_grid_markers` is present only when a marker had to be drawn
off the manufacturing grid. Each entry carries `net`, `layer`
(`"<layer>/<datatype>"`), `bbox_um` (`[left, bottom, right, top]`) and
`grid_um`.

### Metal density coverage declaration (`coverage`, issue #2781)

Every successful response, at every `target_stage` (`floorplan`, `place`,
`cts`, `route`), carries an additive top-level `coverage` object stating what
this command does **not** do:

```json
"coverage": {
  "metal_density_fill": {"status": "unsupported", "inserted": false, "reason": "..."},
  "density_compliance": {"status": "unsupported", "evaluated": false, "reason": "..."}
}
```

No metal density fill is inserted and density compliance is never evaluated.
The standard-cell gap fillers placed by `filler_placement` at `route` are not
metal fill, and a zero `route_drc_violation_count` (routing DRC only) must not
be read as density compliance. Whether density rules are covered for a layout
must be determined separately: `klt drc --deck sky130` density coverage comes
from that deck's own rule inventory, not from this field. Failures use the
standard error envelope and do not carry `coverage`. The field is additive;
`schema_version` is unchanged.

### Technology-LEF rules OpenROAD skips (`lef_rule_coverage`, issue #10982)

OpenROAD does not implement every rule a technology LEF can state. For a
layer `PROPERTY LEF58_*` rule it does not support, or whose value it cannot
parse, the reader says so and carries on. `read_lef` succeeds and exits `0`,
so a block can be placed and routed without a rule its own LEF states —
three disclosures, captured on OpenROAD `26Q3-1510-g6cb3f2b704` with
invented LEFs:

```
[WARNING ODB-0254] unsupported LEF58_SPACING property for layer metA :"SPACING 0.09 SAMEMASK ; "
[INFO ODB-0388] unsupported LEF58_CORNERLENGTH property for layer metA :"CORNERLENGTH 0.05 ;"
[WARNING ODB-0279] parse mismatch in layer property LEF58_MINSTEP for layer metA : "MINSTEP notanumber ;"
```

Every successful response, at every `target_stage`, carries an additive
top-level `lef_rule_coverage` object: a version 1 checked-work block
([coverage-contract.md](../coverage-contract.md)) for a second scope,
`lef_rule_skips`. The `coverage` key keeps the metal-density declaration
above, unchanged:

```json
"lef_rule_coverage": {
  "scope": "lef_rule_skips",
  "schema_version": 1,
  "known": true,
  "checked": ["lef_rule_skip_scan:[\"floorplan\"]", "lef_rule_skip_scan:[\"place\"]"],
  "skipped": [
    {"id": "lef_rule:[\"Via1\",\"LEF58_EOLENCLOSURE\",\"ODB-0388\"]", "reason": "engine_unsupported_rule"}
  ],
  "inapplicable": [],
  "unknown": [],
  "nothing_checked": false,
  "nothing_checked_reasons": [],
  "skipped_rules": [
    {
      "layer": "Via1",
      "property": "LEF58_EOLENCLOSURE",
      "code": "ODB-0388",
      "kind": "unsupported",
      "level": "info",
      "message": "[INFO ODB-0388] unsupported LEF58_EOLENCLOSURE property for layer Via1 :\"...\""
    }
  ]
}
```

- **Each skipped rule appears once**, by `(layer, property, code)`, however
  many stages repeat the line and on a `--resume`d run; `skipped_rules[i]`
  describes `skipped[i]`. `kind` is `unsupported` (the engine has no
  implementation for the rule — `skipped[].reason` is
  `engine_unsupported_rule`) or `parse_mismatch` (it could not parse the
  stated value — `engine_rule_parse_mismatch`). `level` is how OpenROAD
  itself graded the line, `warning` or `info`; either way the rule was not
  applied, and both count.
- **Lines are matched by shape, on stdout and stderr, not by a code list.**
  OpenROAD numbers the `unsupported` message per property (`ODB-0254` for
  `LEF58_SPACING`, `ODB-0256` for `LEF58_SPACINGTABLE`, `ODB-0388` for the
  rest), so the code is read off each line. Only `LEF58_*` layer properties
  are rules: any other layer property is a user property and is not listed.
  Parse mismatches may include a qualifier such as `ENDOFLINE` after the
  property. If OpenROAD omits the layer name, the record and work ID use
  `null` for the layer.
- **`status` follows the block** (the common rollup rule, in this verb's
  vocabulary): `ok_partial` when `skipped` is non-empty, `ok` otherwise,
  and `failed` still wins. Both exit `0`, but only `ok` is the unconditional
  success word: `klt signoff` counts an `ok_partial` envelope as a passing
  check for T1 item 11 only when other evidence resolves every skipped rule
  (issue #11758; see
  [`signoff.md`](signoff.md#resolving-a-routes-skipped-lef-rules-issue-11758)),
  and reports how. The default `place-and-route`
  gate of [`klt eval`](eval.md), which the digital fleet uses too, does pass
  `ok_partial` and lists the rules in `gates[].skipped_rules`. A run with no
  skipped rule keeps `ok`, its exit code and an empty `warnings`.
- **`warnings`** carries one entry naming the rules (the first five; the
  block lists them all), written to stderr in both formats like every other
  entry.

**What this block does not say.** Only the skips are known. OpenROAD does
not list the rules it enforced; a value it silently ignores produces no line
at all (`LEF58_WIDTH "NOTLEF"` draws nothing on the build above); and on
that build only the *first* technology LEF read in a session is disclosed
— a second one's layers are dropped with no diagnostic. So `checked` names
what `klt` itself checked (each stage's engine output, scanned for these
lines), and `full` means *no rule was disclosed as skipped*, never *every
rule in the LEF was enforced*. For the deck's verdict run `klt drc` with the
packaged deck on `gds_path`.

**`request.fail_on_skipped_lef_rule`** (default `false`) makes a skipped
rule an error instead: the run stops after the first stage that discloses one
— `floorplan`, the stage whose script reads the LEFs — with exit `1` and the
standard error envelope, `error.code: "lef_rule_skipped"`, the message naming
each rule and `error.lef_rule_skips` listing them with `error.stage`. Nothing
is written to stdout. A `--resume` with the flag set reuses the stages an
earlier run committed and applies the strict policy to their stored scans. Under
`pdk.rebuild_corners` only the skipping unit fails, with
`corner_runs[].error_code: "lef_rule_skipped"`.

Each stage commit stores its scan result, including an empty list for a
clean scan. Archiving the OpenROAD logs leaves this result available on
`--resume`. Stage records from earlier versions are replayed once to
produce a committed scan.

**Measured on the real installs** (OpenROAD `26Q3-1510-g6cb3f2b704`,
2026-12-24, `tests/test_place_and_route.py`'s live integration runs):
`sky130_fd_sc_hd` and `sg13g2_stdcell` disclose nothing and stay `ok`;
`gf180mcu_fd_sc_mcu9t5v0` and `gf180mcu_fd_sc_mcu7t5v0` (5LM) disclose
`LEF58_EOLENCLOSURE` on `Via1`–`Via4` at `[INFO ODB-0388]` — the cut layers'
end-of-line enclosure, stated in the tech LEF and not enforced by the router
— so every gf180mcu run reports `ok_partial` naming those four rules. For T1
item 11, cite a PDK-runset DRC report of the routed GDS beside the route
([`signoff.md`](signoff.md#resolving-a-routes-skipped-lef-rules-issue-11758)).

### Minimum-area repair (issue #2139)

A routed design's metal on any one layer is the **merge** of everything the
router, the PDN generator and the PDK's own tech-LEF via cells drew there.
Two sources routinely contribute a shape that is legal in isolation but
lands below that layer's own minimum-**area** rule once it is the whole
merged polygon:

1. **Tech-LEF via enclosures instantiated with too little attached wire.**
   sky130's `sky130_fd_sc_hd__nom.tlef` defines `VIA L1M1_PR_MR` with a
   `0.29 x 0.23 um` (`0.0667 um²`) met1 landing and `VIA M2M3_PR` with a
   `0.33 x 0.33 um` (`0.1089 um²`) met3 landing — both below the *same*
   PDK's own `m1.6` (`0.083 um²`) / `m3.6` (`0.240 um²`) minimum-area
   rules. That is legal in the LEF: the enclosure is expected to merge with
   the routing wire it terminates. It becomes a real violation only where
   the router leaves too little attached metal on that layer for the merged
   polygon to clear the rule. The margin is genuinely thin, not
   theoretical — on the 48-stage inverter-chain reproducer issue #2139
   filed, re-run here against OpenROAD `26Q3-1510-g6cb3f2b704` and sky130A
   open_pdks `c6d73a35`, the smallest merged met1 polygon measures
   `0.0832 um²` against that `0.083 um²` floor (a 0.24% margin), and 38 of
   that run's 108 merged met1 polygons sit within 10% of it. **Which side
   of the line such a polygon lands on is decided by the router/`pdngen`
   build in use, not by the design**: that re-run measured zero violations,
   whereas issue #2139 reports 81 real `m1.6` (and 18 `m5.4`) violations
   from the same reproducer on the `openroad/orfs:latest` build it was
   filed against. That build-to-build swing is exactly why the floor is
   enforced here rather than assumed: the repair pass is a verified no-op
   on the clean run (byte-identical merged GDS) and repairs the geometry on
   a run that is not. The two checked-in routed corpus fixtures (`gcd`,
   `modexp_canary`) sit on the same knife edge — both clean, both with a
   smallest met1 polygon of exactly `0.0832 um²`;
   `tests/test_place_and_route_min_area.py` pins that measured baseline.

   > **Historical measurement (open_pdks `c6d73a35`).** Measured at
   > `c6d73a3`; **not** re-run under `f6eeac7` — the margin above needs
   > that specific OpenROAD build and the 48-stage reproducer; see the
   > superseded-revision note in the `gf180mcu_fd_sc_mcu9t5v0`
   > live-verification record above.
2. **PDN via patches on a strap layer with a large area floor.** sky130's
   `m5.4` is `4.0 um²`, ~17x met3's; a `1.42 x 1.60 um` (`2.272 um²`) met5
   via landing violates it by construction.

Neither geometry is `klt`'s to change — one is the foundry's tech LEF, the
other OpenROAD's `pdngen` — so the DEF→GDS merge applies the same fix PR
#2075 already shipped on the analog side for `klt gen-compose`'s via-drop
landing pads: resolve the **landing layer's own** `*.area.*` rule out of the
resolved PDK family's deck (the *same* rule set `klt drc` judges the
geometry with, never a private hard-coded threshold) and floor the drawn
metal against it. `gen-compose` authors its landing pads itself and can
simply draw them bigger; the digital flow receives finished geometry, so the
floor is applied afterwards, by extending a violating merged polygon with an
abutting patch drawn into the **top cell** (never into the shared via-cell
or standard-cell definition, which would replicate it at every other
instance).

For a family with a curated rule table the rules are read straight from it.
ASAP7's deck is a KLayout script instead (`klt drc --engine klayout`), which
this pass cannot read, so until issue #9447 it answered `"status": "skipped"`
for every ASAP7 block with a reason that read as "no deck" — although the
script states `M1.A.1`–`M3.A.1` and `M8.A.1`/`M9.A.1`. The pass now reads
those floors from a transcription of the script's own `*.A.1`, `*.W.1` and
`*.S.*` values (`src/klayout_tools/decks/asap7_plain_limits.py`), which
`tests/test_asap7_plain_limits.py` parses the deck to hold in step; the
authoritative verdict remains the script itself.

Scope is the intersection of two sets: the `(layer, datatype)` pairs the
PDK's own KLayout layer map (`layer_map` above) names as *routed net*
geometry, and the layers the resolved family's deck carries a plain
`*.area.*` rule for. For sky130A that is exactly met1–met5; for asap7, M1–M3
(`M{1,2,3}.A.1`, 504 nm²) and M8–M9 (`M{8,9}.A.1`, 7520 nm²) — M4–M7 state
no area rule in the deck, so they are left alone. Standard-cell
internals on non-routing layers are the foundry's already-signed-off
geometry and are never touched; a `derived_layer` rule such as
`met1.holes_area.1` is excluded too, since it checks an interior *void*,
which drawing more metal can never satisfy.

**Safety.** A repair that traded a minimum-area violation for a *short*
would be strictly worse than the violation it fixes, so every candidate
patch must stay inside the DEF's own `DIEAREA`, keep at least the layer's
own minimum-*spacing* rule away from every other shape already on that layer
(including patches this same pass drew earlier), be at least the layer's own
minimum-*width* thick along a shared boundary at least that wide, and be
*verified* to produce one merged polygon of at least the required area. A
patch's depth is also rounded up to an even number of dbu (issue #9260), so
its far edge keeps the parity of the edge it grows from. That removes the
odd depth that used to make `klt gen-compose` refuse a block at a stream
twice the source dbu — a `0.0005` um gf180mcu DEF composed at the family's
`0.001` um — where every coordinate must halve exactly. Only the depth is
adjusted: the patch's span along the polygon's own boundary is used as
drawn, so a polygon whose boundary already carries an odd coordinate can
still yield a patch edge the composer refuses (issue #9272). When a
candidate fails a check above the pass tries the next growth direction; a
violation with no passing candidate in any direction is reported in
`min_area_repair.unrepaired[]` rather than repaired unsafely.

**Scale** (issue #10927). The pass judges every candidate before it draws a
patch, then inserts the accepted patches together. It used to insert each
patch as it was accepted and judge the next candidate against the cell. On
the merged top cell, a copy of the DEF read, the first layer query after an
insert rebuilds the cell's whole shape index, so the pass cost violations x
shapes: about 9.4 ms per violation at 320,000 shapes on met1, growing with
the layer. It is now 0.08 ms per violation at that size and flat in the
layer size; what stays proportional to the layer is two merges of it, to
find the violations and to re-measure. Patches, report counts and GDS bytes
are those of the insert-as-you-go pass:
`tests/test_place_and_route_min_area_deferred_inserts.py` holds the pass to
that loop on seeded layouts and on its fixture, and
`benchmarks/min-area-repair/README.md` records the measurement.

**Known limits.** The pass reasons about area, width and spacing only: a
patch narrower than the side it attaches to leaves a concave step, a *notch*
geometry no rule modelled here scores — the same scoping trade-off PR
#2075's `_landing_pad_floor_um` already makes for `gen-compose`'s landing
pads. And because `status: "skipped"` is never reported as clean, a
run with no resolvable layer map, or whose family's deck states no area rule
it can read, says so explicitly rather than implying geometry it did not
measure — naming a script deck as such, never as "no curated deck". Run
`klt drc` on
`gds_path` for the authoritative verdict either way — note that the
`met*.area.*` rules themselves only entered the curated `sky130` deck with
issue #1989, so a `klt` release predating it reports `"status": "clean"` on
geometry these rules would flag.

### `*PORTS` lists only real design ports (issue #961 defect 1, fixed)

`--def-net-names` (previous section) gives *every* routed net a real name —
not just top-level pins, unlike the text-label-only naming it replaces. `klt
extract`'s own `Netlist.make_top_level_pins()` promotes *every* named net to
a top-level circuit pin with no concept of "design port" beyond "has a
name," so left unguarded, the written SPEF's `*PORTS`/`*P` list wrongly
declared every routed net a top-level port instead of just the design's
actual I/O (issue #961's own repro: `*P _019_ B` for an ordinary internal
net).

`_post_route_spef_metrics` now parses the routed DEF's own `PINS`
section — the DEF's own declaration of which nets are genuine
design-boundary ports, independent of the `--def-net-names` renaming above —
and passes that set to `klt extract` as `declared_pins` (the pre-existing
`--pins` mechanism, issue #514): every promoted pin *not* in the declared
set is demoted back to an internal net, so `*PORTS`/`*P` lists only real
top-level design ports. A DEF with no parseable `PINS` section (not expected
for a real routed DEF) falls back to the pre-#961 behaviour rather than
wrongly declaring zero ports — a routed design always has at least the
required `constraints.clock_port`, so an empty parse result is a parse
failure, never a real portless design.

Measured on the committed routed corpus fixture
(`tests/corpus/place_and_route/gcd.gds.gz`, extracted with `--def-net-names
--parasitics --spef` exactly as `post_route_spef` does):

| | `*PORTS` entries | `*D_NET` blocks |
|---|---|---|
| before (every named net promoted) | **463** | 1392 |
| after (DEF `PINS`-derived `declared_pins`) | **54** — `gcd`'s 52 I/O + `VPWR`/`VGND` | 1392 |

The `*D_NET` set is bit-for-bit unchanged, which is the point: the demotion
changes which nets are *declared ports*, never which nets carry parasitics,
so the 537 / 537 net-name annotation ratio above is untouched.
`tests/test_extract.py::test_declared_pins_restricts_spef_ports_on_the_routed_corpus`
asserts both columns.

### `*CONN` device-terminal pin correlation (issue #961, root-cause topology fix and residual fix both landed and live-verified)

Correct net *names* and a correct `*PORTS` list are necessary but not
sufficient, and the finding below was the last **live-measured** state
before this section's own fix landed. With 537 of 537 `gcd` nets matched,
`read_spef` found every net — and then rejected every node inside them:

```
[WARNING STA-1656] gcd_route.spef line 108313, pin _031___t0 not found.
...
report_parasitic_annotation
  Found 3 unannotated drivers.
  Found 537 partially unannotated drivers.
```

`klt extract`'s SPEF omitted device-terminal (`*I <instance>:<pin>`)
connectivity by design (issue #948's own original scope — see
[`docs/cli/extract.md`](extract.md)'s "SPEF export"), because the terminals
it *does* know are **transistor** terminals under this repo's own
layout-driven device naming (`$1517:G`), not the standard-cell instance pins
the linked design is built from. The `*CAP`/`*RES` node names it emitted
(`_031___t0`, …) therefore resolved to no pin in the design, so OpenSTA had
nowhere to attach the RC network: the parasitics were read, matched by name,
and then not used. Confirmed directly — `worst_slack` was bit-identical
before and after `read_spef` in the same session
(`-1.7253174444675778e-9` both times on `gcd`). The `*PORTS` fix above did
not change this — it corrects which nets are declared ports, not whether
OpenSTA can attach an RC network to the nodes inside any of them.

**What issue #961 added**: `_post_route_spef_metrics` now parses the routed
DEF's own `NETS` section (`extract.def_net_instance_pins`) for each net's
real `(instance, pin)` connections — the same instance/pin spelling the
linked gate-level design already uses, since DEF preserves the flow's
original names verbatim — and passes that mapping to `klt extract` as
`def_net_connections`. The SPEF writer emits one `*I <inst>:<pin> B` `*CONN`
entry per connection and wires it into the RC network with a zero-ohm
`*RES` leg from the net's own primary node; see
[`docs/cli/extract.md`](extract.md)'s "SPEF export" section for the exact
shape and the duplicate-net-name guard (a name shared by several un-strapped
islands, e.g. `gcd`'s 105 `VGND` islands, is skipped rather than asserting
connectivity no single island actually has). This does not model resistance
*between* DEF-level pins — this repo's own extracted parasitics have no
notion of which pin drives a net or the physical wire path to each load —
only that each real design pin sits at the net's own lumped potential, which
is what should let OpenSTA actually attach a net's capacitance to a real
driver/load pin instead of discarding the `*D_NET` block outright.

**This was verified structurally, not live, when it landed.**
`tests/test_extract.py` asserts the exact written `*CONN`/`*RES` text for
both a plain case and the duplicate-net-name skip, and defect 2 (coupling
`*CAP` entries referencing the coupled net's own hub node rather than its
bare name) is fixed and tested the same way — but no running Docker daemon
was available while implementing it, so the
`report_parasitic_annotation`/`worst_slack` before/after measurement above
had **not** been re-run against a real OpenSTA session at merge time.

**Re-measured live** (2026-08-14, `openroad/orfs:latest` OpenROAD
`26Q3-1080-gab6fd26351`, sky130A, `gcd`, `seed: 1`, fresh
`klt synthesize` → `klt place-and-route --post_route_spef` run, not the
committed corpus fixture): `report_parasitic_annotation` in the same
session that ran `read_spef` against the freshly written SPEF reports

```
Found 3 unannotated drivers.
Found 533 partially unannotated drivers.
```

— a marginal improvement over the pre-`*CONN`-correlation baseline above
(537 partially unannotated) but **not** the "no partially unannotated
drivers" the acceptance criteria require: 533 of `gcd`'s 537 annotated
drivers are still only partially wired to their RC network.

**Root cause, isolated live**: the warnings are `[WARNING STA-1656] ...
pin <net-name> not found`, and the unresolved name is consistently a
**bare net name** — including, in a minimal 2-net reproduction built
directly from `gcd_route.spef`'s own text, the *referencing* net's own
name (e.g. net `_031_`'s own `*RES 1 _031_ _704_:D 0.000000` leg warns
`pin _031_ not found`, with `_031_` being that same `*D_NET`'s own header
name, defined on the very next line up — this is not a forward-reference
ordering problem; reordering the two `*D_NET` blocks in the reproduction
made no difference). OpenSTA's SPEF reader accepts a bare net name as a
**single-node** self-capacitance-to-ground entry (`1 _031_ 2.247894`, no
warning) but does **not** accept it as one of the two endpoints of a
**two-node** `*RES` or coupling `*CAP` entry — only identifiers already
introduced via that net's own `*CONN` section (`*I <inst>:<pin>` /
`*P <port>`) resolve as a "pin" there. This repo's SPEF writer emits
exactly that invalid shape: every zero-ohm `*RES` leg (`*RES 1 <net>
<inst>:<pin> 0.000000`) and every coupling `*CAP` entry (`<n> <net>
<other-net> <val>`) uses the **bare net name** as one endpoint, standing
in for "the net's own lumped node" — a convention this repo's writer
invented and unit-tests assert, but that OpenSTA's own `read_spef` does
not recognize outside the single-node self-capacitance case.

**The fix, landed and live-verified (2026-08-14).** `_write_spef` no longer
uses a bare net name as either endpoint of any two-terminal `*RES`/coupling
`*CAP` entry. Every `*D_NET` block now plans two internal, properly-scoped
SPEF nodes (`extract._spef_net_topology_nodes`): `net_node` (`<net>:1`,
always — never the bare net or port name, even for a declared port) is
where every device-terminal leg, DEF-instance-pin (`*I <inst>:<pin>`) leg,
and the no-device-terminal Gamma-shunt resistor originate; `hub_node` is a
second node (`<net>:2`) only in that Gamma-shunt case, otherwise it is
simply `net_node`. Every self- and coupling-`*CAP` entry attaches at
`hub_node`, and a coupling entry's *other* net is referenced by *that* net's
own `hub_node` (never its bare name) via a `net -> hub_node` lookup built
up front. A `*P <port> B` `*CONN` line is still emitted for a declared port
— that block-level "this net is also a port" association needs no separate
resistor tying the bare port name into the internal RC network (see the
live finding below for why attempting one is actively harmful).

**This reworked topology was arrived at through six isolated live
reproductions**, built directly against a fresh `gcd_route.spef` and a real
OpenSTA session (`read_db`/`read_liberty`/`create_clock`/`read_spef`,
`openroad/orfs:latest`, sky130A, `gcd`, `seed: 1`), each testing one
specific node-naming hypothesis:

- A same-block `*RES` leg between a `<net>:<N>` internal node and a real
  `*I <inst>:<pin>` `*CONN` entry resolves cleanly (no warning, that one
  net fully annotated).
- A **cross-block** coupling `*CAP` entry referencing *another* net's own
  `<net>:<N>` internal node **also** resolves cleanly — internal SPEF nodes
  are visible across `*D_NET` blocks by net name, contrary to this
  section's own earlier (incorrect) assumption.
- A bare, single-token identifier — even the block's own `*P`-declared port
  name, referenced from *within that same block* — is **never** a valid
  two-node `*RES`/`*CAP` endpoint (`[WARNING STA-1656] ... pin <port> not
  found`), contradicting this section's own earlier (unverified) claim that
  a same-block `*CONN`-declared bare name would resolve. Only a
  colon-scoped, two-part identifier (`*I <inst>:<pin>` or `<net>:<N>`)
  resolves as a two-node endpoint, without exception.
- SPEF's `*<N>` positional shorthand (referencing the Nth `*CONN` entry by
  index instead of by name) and a `PIN:<port>`-style pseudo-instance form
  were both tried as alternate ways to reference a top-level port pin from
  inside a `*RES`/`*CAP` entry; neither changed the outcome described below.

**Live re-measurement of the full fix, `gcd`** (fresh `klt synthesize` →
`klt place-and-route --post_route_spef` run, not the committed corpus
fixture; its slacks were taken with ideal clocks, before
[#10681](#clock-mode-clock_mode-issue-10681)): a raw OpenSTA session's `report_parasitic_annotation`, run
immediately after `read_spef` against the freshly written SPEF, now reports

```
Found 3 unannotated drivers.
Found 52 partially unannotated drivers.
```

— down from **533** (the pre-topology-fix baseline measured above) to
**52**, a better than 90% reduction. `spef_sta.worst_slack_ns` /
`.total_negative_slack_ns` on the same run came back `-2.09926` /
`-79.5244`, genuinely **different from, and more pessimistic than**, the
top-level (rung 2) `worst_slack_ns` / `total_negative_slack_ns` of
`-1.94402` / `-72.6797` — the first time `read_spef` has ever changed this
design's measured slack in either direction. This is the acceptance
criteria's "`worst_slack` changes (pessimistically) across `read_spef`"
requirement, now genuinely met and live-verified. `klt`'s own
design-side annotation check (`spef_sta.design_nets_annotated` /
`.design_nets_total`) stays `537 / 537`, unaffected — it measures net-name
correlation, not RC-topology completeness, and was already saturated before
this fix.

**The residual 52 drivers were narrowly characterized in the prior pass,
and the root mechanism was found and fixed (issue #961's own residual,
2026-08-14).** Every one of the 52 involved a connection directly adjacent
to a **top-level design port pin** — either an input port (`a_in[0]`,
`clk`, `rst_n`, …) whose fanout to a real `*I`-declared cell pin was
flagged unannotated, or an internal driver pin (`_747_/Q`, …) whose
connection to a top-level *output* port (`result[11]`) was flagged.

**Root cause, found by cross-checking against OpenSTA's own shipped SPEF
test fixture (`examples/gcd_sky130hd.spef` in
`The-OpenROAD-Project/OpenSTA`) and by reading `SpefReader::findParasiticNode`
directly.** OpenSTA's SPEF reader resolves a *bare* (colon-free) `*RES`/
`*CAP` node through `findPortPinRelative` — a `Network::findPin` lookup on
the design's own top-level pin — **not** through any net-name lookup. A
bare port name genuinely *is* a valid two-node endpoint there (the prior
pass's own live reproductions, which concluded otherwise, did not isolate a
bus-indexed port from a non-bus one — see below for why that distinction
turned out to matter): `examples/gcd_sky130hd.spef`'s own `*RES 1 clk
*198:13 46.6763` line ties its `clk` port directly to an internal node with
zero parse warnings and zero unannotated loads, confirmed by running that
exact fixture's own OpenSTA regression test
(`parasitics/test/parasitics_gcd_spef.tcl`) against a plain `sta` binary.
Reproducing the identical shape for this repo's own routed `gcd`'s
non-bus ports (`clk`, `done`) confirmed the same result live.

**The remaining piece was bus-index bracket escaping.** A **bus-indexed**
port (`a_in[0]`, `result[13]`) only resolves the *same* way when its
brackets are left **un-escaped** (`a_in[0]`, not `a_in\[0\]`) — this
writer's own general escaping helper (`_spef_name`, used everywhere else in
the file) backslash-escapes `[`/`]`, which tells the reader "this is a
literal backslash-bracket character, not a bus index" per this file's own
`*BUS_DELIMITER [ ]` declaration, so `findPin` looks for a pin literally
named `a_in\[0\]` — which does not exist, only the real, bus-expanded
`a_in[0]` pin does — and warns `pin a_in\[0\] not found`. Isolated live by
testing `a_in[0]` (escaped, fails), `clk`/`done` (no brackets, already
worked), and `a_in[0]` un-escaped (works) as three separate single-net SPEF
reproductions against this repo's own routed `gcd` design.

**The fix (`_spef_port_node_name`, `src/klayout_tools/extract.py`):** for
any net that is both a declared port *and* unambiguously named
(`name_counts[net] == 1` — the same duplicate-name guard `--def-net-connections`
already uses, so a shared label like `VGND`'s un-strapped islands keeps the
pre-fix internal-node behavior), that net's own `net_node`/`hub_node` (see
above) becomes the port's own bare name, brackets left un-escaped, instead
of the internal `<net>:1` node. Every other identifier position — the
`*D_NET`/`*PORTS`/`*P` text, `*I <inst>:<pin>` device-pin references, and
every non-port net's internal `<net>:<N>` nodes — is unaffected and keeps
escaping brackets as before; this is a narrowly-scoped exception to one
specific identifier position for unambiguously-named port nets only.

**Live-verified end to end (2026-08-14, `openroad/orfs:latest`, fresh `klt
synthesize` → `klt place-and-route --post_route_spef` run, not the
committed corpus fixture, real `read_db`/`read_liberty`/`create_clock`/
`read_spef` session):**

```
Found 3 unannotated drivers.
Found 0 partially unannotated drivers.
```

**Zero partially unannotated drivers** — down from 52 (this section's own
prior residual) and 533 (the pre-topology-fix baseline) — satisfying the
issue's own "no partially unannotated drivers" acceptance criterion in
full. The 3 fully-unannotated drivers (`clkload0/Y`, `clkload1/Y`,
`clkload2/Y`) are unused clock-load dummy buffers with genuinely no
fanout — a correct, pre-existing report, not a defect. `spef_sta.worst_slack_ns`
stays `-2.09926` (unchanged by this fix, as expected: it was already
correctly wired for the paths it changed; the residual only affected
`report_parasitic_annotation`'s own completeness bookkeeping for
port-adjacent connections, never the delay values already attached through
the rest of the RC network). The pre-existing, unrelated `net VPWR/VGND not
found` warning count (1001, `gcd`'s 105 un-strapped power-net islands, "a
known, inherited limitation" per `docs/cli/extract.md`'s "Duplicate net
names" section) is unchanged by this fix.

Off by default: this adds real wall-clock cost on top of every existing
`"route"`-stage caller (one more `klt extract --parasitics` pass over the
merged GDS, plus one more `openroad` subprocess invocation), matching this
command's own convention for every other flag whose added cost a survey
flagged rather than assumed free (`route_critical_nets_percentage`,
`max_antenna_repair_iterations` above). Has no effect for a request whose
`target_stage` does not reach `"route"` — `spef_sta` stays `null`, mirroring
`def_path`/`gds_path`'s own pre-`"route"` `null`.

**Not (yet) in this contract**: a combined "three-point fidelity ladder"
comparing this field against `klt-statime-native`'s own pre-route wire-free
`sta` value (`klt synthesize`'s response, a separate command entirely) — a
caller building that comparison runs both commands and diffs the two JSON
responses directly; nothing here fabricates a cross-command field.

**Relationship to the multi-corner sweep above.** Survey §4.2's corner sweep
has since shipped (issue #949) and is *orthogonal* to this field rather than
layered on it: it re-estimates parasitics per corner (`estimate_parasitics
-global_routing`) across every `.lib` corner the resolved `cell_library`
ships, while `spef_sta` reads real extracted parasitics at the single
resolved `pdk.corner`. A `"route"`-stage run reports both axes independently
— the sweep always, `spef_sta` only under `post_route_spef: true` — in
separate OpenROAD invocations that share neither script nor `-metrics` file.
OCV derating (survey §4.4) remains a separate follow-on this field's own SPEF
artifact is meant to feed; SDF write-back (survey §4.3) has since shipped as
`post_route_sdf`, below.

### Comparing the SPEF across klt pins (`*VERSION`, issue #11544)

Unless `post_route_spef_engine` is `"openrcx"`, whose SPEF carries the time of
the run in `*DATE`, the SPEF at `spef_sta.spef_path` is written by `klt extract
--spef`'s writer, so the header guidance in
[`extract.md` "Comparing SPEFs across klt pins"](extract.md#comparing-spefs-across-klt-pins-version-issue-11544)
applies to it unchanged. In short: the fixed `*DATE` and the `*SPEF` format
declaration never differ between two runs on one routed design, but
`*VERSION` is producer metadata — the klt version that wrote the file — and
changes on every klt pin bump even when the extracted R/C did not. For
identical parasitics, a bump moves that one line and nothing else.

A regeneration gate that byte-compares this SPEF across a pin bump, or
compares whole-file SHA-256 digests of it, therefore reports drift on every
bump. To compare **parasitics**, normalize just that one header line in
comparison copies and compare those:

```sh
sed '/^\*VERSION /d' old_route.spef | sha256sum
sed '/^\*VERSION /d' new_route.spef | sha256sum
```

A header-only version difference then compares equal; a changed `*CAP` or
`*RES` value still compares different. Keep the written file as it is. This
pass reports `spef_sta.spef_path` only — no SPEF digest — while `klt
extract`'s own `spef_content_hash`/`spef_sha256`, and the
`spef_content_hash` a [`klt sta`](sta.md) run on this SPEF reports, are all
digests of the original emitted bytes and so move with the header, not with
the parasitics.

### SDF export (`post_route_sdf`, issue #1002)

Survey §4.3 names `write_sdf` the upstream half of an SDF-annotated
gate-level re-simulation, and is explicit about where it belongs: *"after
§4.1's `read_spef`, so the written SDF reflects real routed-parasitic delays,
not the global-routing estimate."* The optional boolean `post_route_sdf`
request field (default `false`) adds exactly that — one `write_sdf` call
inside the **same** `post_route_spef` OpenSTA session, immediately after its
`read_spef` and before any report command:

```tcl
read_spef  .../gcd_route.spef
write_sdf -divider . -include_typ .../gcd_route.sdf
```

**Asynchronous set/reset arcs are written as zero** (issue #12089): OpenSTA
disables preset/clear arcs by default, so `IOPATH RN Q`, `IOPATH RESET_B Q`
and the like read `0.000` although the Liberty file characterises them, and a
simulation annotated from the file applies no set/reset delay. Set
`"post_route_sdf_preset_clear_arcs": true` to write their delays. The
`write_sdf` then moves behind every report of this session (and behind the
`macro_views` timing model), with `sta_preset_clear_arcs_enabled` set only
around it, so `spef_sta`'s timing values are unchanged. Details, and what else
in the file can move:
[`sta.md` "Set/reset arcs in the SDF"](sta.md#setreset-arcs-in-the-sdf-sdf_preset_clear_arcs-issue-12089).

The written file is reported as **`spef_sta.sdf_path`** (`null` when not
requested, mirroring `spef_path`'s own shape). Its delays are the ones that
session computed from the design's own resolved liberty (`request.pdk.corner`)
plus the extracted routed parasitics — never a synthetic or uniform delay
model. After `cts` builds a tree its clocks are propagated
([issue #10681](#clock-mode-clock_mode-issue-10681)), so a register's CLK->Q
delay reflects the slew the tree delivers. An SDF written before that change
— at **v0.10.10** or earlier; **v0.10.11** is the first release with it — used
an ideal clock edge and differs from one written now over the same netlist,
DEF and SPEF. What each `min:typ:max` member is, which inputs reach it and
how much of a 0.10.0 → 0.10.12 difference #10681 accounts for is
[below](#sdf-mintypmax-members-issue-11545).

- **`post_route_sdf: true` requires `post_route_spef: true`**, and says so
  (exit 1) rather than quietly writing nothing. That is the whole point of
  §4.3's sequencing: an SDF written from a session fed by `estimate_parasitics
  -global_routing` would carry the coarse estimate's delays while *looking*
  exactly like a post-route measurement to every downstream simulation that
  annotates it.
- **`-divider .`** — SDF hierarchy divider. OpenSTA's own default is `/`, but
  the consumer is a Verilog simulator whose hierarchy separator is `.`;
  emitting `/` would leave every `INSTANCE` name unmatchable.
- **`-include_typ`** — populate the *typ* member of every `min:typ:max`
  triplet. Icarus selects a triplet member at compile time (`iverilog -T
  min|typ|max`, defaulting to `typ`), so a triplet with an empty typ member —
  OpenSTA's default — would leave the default corner selecting nothing. The
  member OpenSTA then writes is the arithmetic mean of `min` and `max`, not a
  Liberty `typ` column: see
  [below](#sdf-mintypmax-members-issue-11545).
- **Another corner, same layout:** `sdf_path` is written at the flow's own
  `request.pdk.corner` only. To get an SDF at a different liberty corner for
  an already-routed DEF without re-running (and so re-placing/re-routing) the
  flow, run [`klt sta`](sta.md#post-route-sdf-per-corner-sdf-issue-2886) on
  that DEF and its SPEF with `sdf: true` and `pdk.corners` — one SDF per
  corner, written by the same `write_sdf` command and flags (issue #2886).
- **A reported-but-missing file is an error**, not a silent success: a
  `sdf_path` a downstream run cannot open surfaces there as a *silent*
  zero-delay simulation, since Icarus treats an unopenable SDF as a non-fatal
  `SDF WARNING` and `vvp` still exits `0`
  ([`docs/design/sdf-annotate-feasibility-spike.md`](../design/sdf-annotate-feasibility-spike.md)
  §3.3).
- **A hard macro has a `CELL` block only when its `lib` is read** (issue
  #9322): `write_sdf` emits arcs only for instances whose liberty the
  session loaded. The session reads every `macros[].lib` for the run's
  corner right after the standard-cell liberty (step 2 above), so a macro
  that declares one gets its `IOPATH`s, and one that declares none stays an
  untimed black box that appears only as `INTERCONNECT` endpoints. Measured
  live on 2026-12-07 (OpenROAD `26Q3-1510-g6cb3f2b704`, the pinned
  `openroad/orfs` image): the pass's own session over a real ODB with one
  `sky130_sram_1kbyte_1rw1r_32x256_8` and one inverter wrote no `CELL` for
  `u_sram` without the macro's liberty (878 bytes), and a `CELL` block with
  64 `IOPATH` arcs (`clk0 → dout0[*]`, `clk1 → dout1[*]`) with
  `sky130_sram_1kbyte_1rw1r_32x256_8_TT_1p8V_25C.lib` read (10,577 bytes).
  That is the session alone, on a hand-written DEF and a fixture SPEF; the
  full flow's extraction over the SRAM's own GDS was not run. The one-arc
  form of the same A/B is the `live_openroad` test in
  `tests/test_place_and_route_spef_macro_lib_live.py`.

The artifact's consumer is [`klt functional-verification`](functional-verification.md)'s
own `options.sdf` block — hand it `spef_sta.sdf_path` and the design's
existing gate-level testbench re-runs with real post-route delays applied.

**How many `INTERCONNECT` entries carry a delay (`spef_sta.sdf_interconnect_delays`,
issue #11383).** This flow's SPEF models every net as one series resistance
into a single lumped capacitance that each load pin reaches through zero
ohms, so the extracted parasitics reach timing through the `IOPATH` delays
(each driver's load) and `write_sdf` can emit an `INTERCONNECT` population
whose every `min:typ:max` triplet is `(0.000:0.000:0.000)` — 700 of 700 on
one routed GF180 block. A downstream run that selects `options.sdf.entries:
"interconnect"` on such a file annotates no delay at all, however many
entries it has. The report therefore counts them, from the delivered file
(after any `post_route_sdf_time_unit` rewrite), as
`"sdf_interconnect_delays": {"total": 700, "non_zero": 0, "unclassified": 0}`:
`total` is the `INTERCONNECT` entries in the file, `non_zero` those carrying a
non-zero delay, and `unclassified` those whose values could not be read (not
known to be zero). An entry is non-zero when **any** member of **any** of its
`min:typ:max` triplets is non-zero, whatever corner a consumer later
selects, so `non_zero: 0` means the population is timing-empty at every
corner. The field is present whenever `sdf_path` is, and only states a
fact about the file: the `IOPATH` delays beside it are unaffected, and a
full-SDF (`entries: "all"`) simulation applies them as before. Modelling
distributed wire resistance in the SPEF writer so that `INTERCONNECT`
delays become non-zero is not done; `klt functional-verification` reports
the same pair as `environment.sdf.interconnect_delays` over the entries it
actually annotated.

**Header `DATE`, digests and `--rerun` (issue #12499).** OpenSTA's `write_sdf`
stamps the wall clock into the file it writes, for example
`(DATE "Fri Jan  1 13:58:51 2027")`. When the session ends, klt replaces that
value with `(DATE "Thu Jan 01 00:00:00 1970")`, the value `klt extract --spef`
gives `*DATE`, before any `post_route_sdf_time_unit` rewrite and before
anything is counted or hashed. The file at `spef_sta.sdf_path` therefore never
carries the time of the run, and two runs whose engine output differs only in
that timestamp deliver byte-identical files. Only the quoted value changes,
and a file with no header `DATE` clause gets none; the rules are `klt sta`'s
([`sta.md` "Post-route SDF per corner"](sta.md#post-route-sdf-per-corner-sdf-issue-2886)).

- **Which digest is reported is unchanged.** By default `spef_sta` names the
  SDF by `sdf_path` alone and carries no digest of it. With
  `post_route_sdf_time_unit`, `spef_sta.sdf_content_hash` is the `sha256:`
  digest of the delivered file — fixed `DATE`, converted values — as it is on
  disk when the run returns.
- **[`--check --rerun`](#full-mode---rerun) compares `sdf_path` by file name
  and `sdf_content_hash` like any other field.** Before this change an
  explicit-unit request drifted at `spef_sta.sdf_content_hash` on every
  re-run, for the timestamp alone. It now drifts there only when the delivered
  bytes differ, for example after a changed delay. A report committed before
  the change carries the digest of a dated file and reads `drifted` there
  until it is regenerated. With the default unit the report carries no SDF
  digest, so `--rerun` does not compare the file's bytes at all: only
  `sdf_path`'s file name and the `sdf_interconnect_delays` counts.

**SDF time unit (`post_route_sdf_time_unit`, issue #8332).** The file is in
the Liberty `time_unit`; OpenSTA offers no other. On a ps-Liberty PDK whose
Verilog models are in ns — public ASAP7: Liberty `1ps`, models
`` `timescale 1ns/10ps `` — `klt functional-verification` refuses the default
export (issue #7983) because Icarus would apply every delay 1000x too large.
Request `"post_route_sdf_time_unit": "1ns"` (with `post_route_sdf: true`) to
get the file rewritten exactly into the models' unit and the
`spef_sta.sdf_time_unit`/`sdf_converted_from`/`sdf_content_hash` fields;
`klt sta`'s `sdf_time_unit` does the same for a re-timed corner. Supported
constructs, the fail-closed behavior and measured simulator precision:
[`sta.md` "Explicit SDF time unit"](sta.md#explicit-sdf-time-unit-sdf_time_unit-issue-8332).

**Verification status**: the generated Tcl is asserted by unit tests
(`tests/test_place_and_route.py`), **not** yet re-measured against a real
`openroad`/OpenSTA session — no `openroad` binary or `openroad/orfs`
container was available when this shipped, the same constraint recorded for
issues #961/#996 above. The Icarus half *was* verified live against real
`iverilog` 13.0 (see `functional-verification.md`'s "SDF back-annotation").
The `post_route_spef` session itself has since been measured live — most
recently for the subsection below.

#### SDF `min:typ:max` members (issue #11545)

`IOPATH`, `TIMINGCHECK` and `INTERCONNECT` values are triplets from one
analysis corner. **Source** refers to OpenSTA `509913b1`, the `src/sta`
submodule of OpenROAD `26Q3-1510-g6cb3f2b704` (`sdf/SdfWriter.cc` unless
another file is named).
[Pinned OpenSTA source](https://github.com/The-OpenROAD-Project/OpenSTA/tree/509913b1398b36eda23caa1f1f380167465dceee)

**Measured** is a live session on that build, on 2026-12-27 unless dated
otherwise. The *ring* is the
120-flop sky130 design of "[Clock mode](#clock-mode-clock_mode-issue-10681)"
above, run through `route` with `post_route_spef: true` and
`post_route_sdf: true` (`clock_mode: "propagated"`, 1,307 triplets); the
probe sessions re-run its `post_route_spef` Tcl by hand over the same ODB and
SPEF. The requests behind the 2026-12-27 runs gave no
[boundary data constraint](#boundary-data-constraints-input-transition-driving-cell-output-load-issue-11785).

- **`min` and `max` are the arc's timing-graph values at the early and late
  analysis points, respectively.** `writeArcDelays`, `writeCheck` and
  `writeTimingChecks` read both indices for `IOPATH` and `INTERCONNECT` arcs,
  setup/hold/recovery/removal checks, and `WIDTH` checks, respectively. A
  `PERIOD` check repeats the
  Liberty minimum-period constraint in all three members (`writePeriodCheck`).
- **`typ` is `(min + max) / 2` of the unrounded graph values.** OpenSTA
  computes it in `writeSdfTriple` and defaults to three decimal places in
  the writer's native `TIMESCALE` (`sdf/Sdf.tcl`, `writeSdfDelay`). The
  midpoint of the printed endpoints can differ from the printed `typ`, as in
  the measured sky130 triplet `(0.034:0.035:0.035)` below. When
  `post_route_sdf_time_unit` changes the unit, klt scales each member as
  written. For example, `44.373` in the checked-in ASAP7 export at `1ps`
  becomes `0.044373` at `1ns`.
- **Distinct members are possible at a single corner, even with an ideal
  clock.** For example, at a multi-input gate OpenSTA merges output slews for
  the same transition, keeping the smallest at the early point and the
  largest at the late point (`GraphDelayCalc::annotateDelaySlew`). Different
  slews can then produce different delays or check values downstream.
  Driver load can also differ at equal input slew. The ASAP7 TT Liberty's
  `BUFx10_ASAP7_75t_R` input `A` has a `rise_capacitance_range` of
  `(0.904988, 1.20694)` fF, and OpenSTA selects the endpoint for each analysis
  point (`LibertyReader::readCapacitance`, `Sdc::portCapacitance`). Equality
  can occur at different slews. For example, the `toy_reg` Liberty fixture's
  setup table returns 0.2 ns at both ends of its slew range. Rounding can also
  hide a difference. In a measured 5-cell sky130 netlist with no clock tree,
  the inverter driven by `nand2` had `IOPATH` triplets `(0.034:0.035:0.035)`
  and `(0.027:0.028:0.029)`, and the last flop's `SETUP (negedge D)` was
  `(0.108:0.109:0.109)`. The ring with propagated clocks had equal members
  in all its `IOPATH`, `SETUP`, `HOLD` and `WIDTH` triplets.
- **`SETUP`, `HOLD`, `RECOVERY` and `REMOVAL` each evaluate both analysis
  points.** In the measured session's analysis mode, `on_chip_variation`
  (OpenSTA's default), `min` uses **early constrained-pin slew and late clock
  slew**, and `max` uses **late constrained-pin slew and early clock slew**
  (`GraphDelayCalc::findCheckEdgeDelays`, `Scene::checkClkSlewMinMax`). For an
  ideal clock the slew comes from the clock's transition, which defaults to
  zero here and can be set in OpenSTA with `set_clock_transition`
  (`Clock::slew`, `sdc/Sdc.tcl`). For a propagated clock OpenSTA uses the
  computed slew at the CLK pin. For each conditional (`COND`) or plain
  check, `writeCheck` reads the graph values for that check's own arc. A
  matching conditional and plain pair can therefore have equal or different
  triplets.

**Which inputs reach the values.** The session uses one corner,
`request.pdk.corner`. It reads the standard-cell Liberty and any supplied
macro Liberties for that corner (`place_and_route_sta._spef_sta_script_lines`).
OpenSTA takes the header's `VOLTAGE`, `PROCESS` and `TEMPERATURE` pairs from
the first Liberty at each analysis point when both have default operating
conditions (`writeHeader`). The routed SPEF contributes to driver loads and
thus can change cell delays and slews. In the measured ring, `g10`'s
`IOPATH CLK Q` was `(0.301:0.301:0.301)` without SPEF and
`(0.314:0.314:0.314)` with it. `INTERCONNECT` carries each wire edge's computed
delay (`writeInterconnectFromPin`). All 275 wire edges in the ring's extraction
had zero delay at seven printed decimal places. Clock mode selects which
slews reach clock-driven arcs and checks as described above.

The generated Tcl omits `set_timing_derate`, `set_operating_conditions` and
`set_clock_transition`. The post-route session therefore applies no derating,
operating-condition override or clock transition. It emits
`set_clock_uncertainty` only when the request gives
[`clock_uncertainty_ns`](#clock-uncertainty-clock_uncertainty_ns-issue-12204).
Clock period and uncertainty constrain timing paths, while the SDF writer reads
the graph delays and library constraints. In the measured ring,
changing the period from 2 ns to 1 ns over the same ODB and SPEF changed only
the engine's own `(DATE …)` timestamp (these are hand-run sessions, so the
files are as OpenSTA wrote them; a delivered file's `DATE` is
[fixed](#sdf-export-post_route_sdf-issue-1002)). Changing period or I/O delays upstream can affect CTS,
repair and routing and yield different DEF and SPEF inputs.

**Boundary data constraints also reach the values.** When the request gives any
of `constraints.input_transition_ns`, `input_transitions`, `driving_cell`,
`driving_cells`, `output_load_pf` or `output_loads`, the session applies it
before `write_sdf`
([Boundary data constraints](#boundary-data-constraints-input-transition-driving-cell-output-load-issue-11785)).
The earlier stages apply these fields too, so they can also yield a different
DEF and SPEF. Their effect over one DEF and SPEF was **measured** on
2026-12-29: the `post_route_spef` Tcl of a routed sky130 netlist (two flops, a
`nand2`, an inverter and the clock tree, `tt_025C_1v80`), re-run with one field
added at a time.

| Field added | SDF entries that changed |
|---|---|
| `input_transition_ns: 0.5`, or `input_transitions` on port `a` | `IOPATH` of the `nand2` the port feeds; `SETUP` and `HOLD` of both flops (one fed by `a` directly, one through the `nand2`) |
| `driving_cell`, or `driving_cells` on port `a` (an `inv_1`) | the same kinds, plus the driven port's `INTERCONNECT` entries, zero without the field (`a → g1.A` rise: 0.036 ns) |
| `output_load_pf: 0.05`, or `output_loads` 0.05 on port `q` | only `IOPATH` of the cells driving a loaded port (`CLK → Q` rise of the flop on `q`: 0.287 → 0.609 ns) |

A non-zero `INTERCONNECT` entry counts in
`spef_sta.sdf_interconnect_delays.non_zero`. `input_transitions` on `a` alone
also spread the `nand2`-fed flop's `SETUP (posedge D)` to
`(0.056:0.064:0.072)`, through the output-slew merge described above. The
netlist has no asynchronous pin or macro, so `RECOVERY`, `REMOVAL` and macro
arcs were not measured.

The same writer and member rules apply to the per-corner SDF from
[`klt sta`](sta.md#post-route-sdf-per-corner-sdf-issue-2886). Its session
accepts the same six fields and `constraints.clock_uncertainty_ns`, and also
`constraints.timing_derate`, `clock_transition_ns` and `clock_driving_cell`,
which `klt place-and-route` does not.

**What moved between 0.10.0 and 0.10.12, and how much of it is #10681.** From
**v0.10.11** (#10681, commit `e4d555413`) the
`post_route_spef` session times a design whose `cts` built a tree with
propagated clocks. `CLK → Q` arcs and setup, hold, recovery and removal
checks on that tree use its computed clock slew. This can change the SDF
over the same netlist, DEF and SPEF. In the filer's `klt sta` replay at the TT
corner, toggling only `constraints.propagated_clock` matched all 23,012
compared `IOPATH` and `TIMINGCHECK` entries to each respective original
export (ideal for 0.10.0, propagated for 0.10.12). The comparison excluded
`INTERCONNECT` because the order differed. Between the two modes, 4,183
`IOPATH` and 2,640 `TIMINGCHECK` entries changed, including a tree flop's
`CLK → QN` rising `typ` by +8.8 ps.
[Filer's comparison and method](https://github.com/2AMLogic/klayout-tools/issues/11545#issuecomment-8128866094)

In that design 3,798 of 6,652 timing-check triplets already had distinct
members with ideal clocks. A propagated tree flop saw 0.0237 ns early and
0.0310 ns late at CLK, so those two slews contributed to its triplets.
The ring measurement found 0.0802 ns on both sides at every register CLK
pin, even after seeding differing input transitions at the clock port. The
replay attributes the changed entries to using the computed clock slews.
What caused the filer's early and late tree slews to differ remains open.

### Measured fidelity ladder (`gcd` / `modexp` / `mult8`, sky130A, `seed: 1`)

Run live against `openroad/orfs:latest` (OpenROAD `26Q3-1080-gab6fd26351`),
sky130A, `utilization_pct: 38`, `target_stage: "route"`. Each rung is one
JSON field from one of the two commands, diffed by hand rather than by a
field this contract fabricates:

Re-measured end to end on 2026-08-14 (issue #951). Every rung below comes
from one live run of the current tree — none are carried over from the
#948-era table, since intervening synthesis changes moved `modexp`'s and
`mult8`'s netlists (`gcd`'s rungs 1 and 2 reproduce bit-identically).

**Rungs 2 and 3 were taken with ideal clocks**, before
[#10681](#clock-mode-clock_mode-issue-10681), and have not been re-measured. A
run today times both with propagated clocks wherever `cts` built a tree, so
expect different `gcd` and `modexp` slacks. The two rungs still compare with
each other, since both used the same mode.

| Rung | Source | `gcd` (1.1 ns) | `modexp` (5.0 ns) | `mult8` (6.0 ns) |
|---|---|---|---|---|
| 1 — pre-route, wire-free | `klt synthesize` → `sta.worst_path.delay_ns` (`klt-statime-native`) | 2.86419 ns | 4.63728 ns | 3.74825 ns |
| 2 — post-route, global-routing RC estimate | `klt place-and-route` → top-level `worst_slack_ns` / `total_negative_slack_ns` | −1.94402 / −72.6797 ns (50 setup viol.) | −0.03895 / −0.20145 ns (10 setup viol.) | 1e+39 / 0 (unconstrained) |
| 3 — post-route, `read_spef` of real extracted RC | `klt place-and-route` → `spef_sta.worst_slack_ns` / `.total_negative_slack_ns` | −2.09926 / −79.5244 ns (50 setup viol.) | −0.20604 / −2.20498 ns (16 setup viol.) | 1e+39 / 0 (unconstrained) |
| — net-name correlation, design-side | `spef_sta.design_nets_annotated` / `.design_nets_total` | **537 / 537** | **760 / 764** | **276 / 276** |
| — net-name correlation, SPEF-side | `spef_sta.nets_annotated` / `.nets_total` | 537 / 1356 | 760 / 2458 | 276 / 655 |

`read_spef` accepted the written SPEF **without error on all three
designs**, and — since issue #951 — resolves essentially every net name in
it against the linked design.

**Both `gcd`'s and `modexp`'s rung 3 above reflect issue #961's reworked RC
topology (PR #984's `<net>:<N>` two-node endpoints plus this issue's own
residual fix, a unique port's own bare-name node, 2026-08-14) and now read
pessimistically relative to rung 2, as the acceptance criteria require** —
`gcd`'s `spef_sta.worst_slack_ns` / `.total_negative_slack_ns` moved from
`-1.72532` / `-63.8855` (the net-name-only, pre-topology-fix baseline this
table carried since issue #951) to `-2.09926` / `-79.5244`, genuinely more
negative than rung 2's `-1.94402` / `-72.6797`; `modexp`'s moved from
`+0.26564` / `0` (the same pre-topology-fix baseline — genuinely
*optimistic* relative to rung 2's `-0.03895` / `-0.20145`, the exact defect
this issue tracks) to `-0.20604` / `-2.20498`, now likewise more negative
than rung 2. Both designs' `report_parasitic_annotation` (run live in the
same sessions) reports **0** partially unannotated drivers — `gcd`'s down
from 52 after PR #984's topology rework alone (and 533 before any of this
issue's fixes); `modexp`'s 23 *fully* unannotated drivers are the design's
own 4 net-name-unmatched nets' fanout (`spef_sta.design_nets_annotated` /
`.design_nets_total` = 760 / 764 above — a correct, pre-existing report,
not a defect this issue tracks) — see "`*CONN` device-terminal pin
correlation" above for the full live-verification log and the exact fix.
`mult8` is unaffected regardless (purely combinational, both post-route
rungs report OpenSTA's own unconstrained `1e+39` sentinel either way — and,
since issue #1865, `timing_status: "unconstrained"` alongside it, at top
level and inside `spef_sta` — so there is no rung-3-vs-rung-2 comparison to
make there).

Historical note, retained for context: as measured on 2026-08-14 (issue
#951, pre-`*CONN`-correlation at all — before either #961 increment), rung 3
read optimistically relative to rung 2 because `read_spef` matched every net
by name but discarded its RC network outright (the `*CAP`/`*RES` node names
correlated to no pin in the design at all, since device-terminal
connectivity was not emitted). The DEF-driven `*CONN` correlation that
landed first (`def_net_connections`/`--def-net-connections`, still in
place) supplies the `*I <inst>:<pin>` `*CONN` entries themselves, but on its
own still used a bare net name as the `*RES` leg's other endpoint — the
defect this section's topology rework (above) actually fixes.

`klt drc`/`klt lvs` are unchanged by this section's SPEF-writer topology
rework — it only changes the *text* `klt extract --spef` writes for
`*RES`/`*CAP` node identifiers, touching no geometry or connectivity either
command reads, and `route_drc_violation_count` stayed `0` on `gcd` in the
live re-measurement above.

## Request

```json
{
  "schema": "klt.place_and_route.request/1",
  "engine": "openroad",
  "netlist": "gcd_synth.v",
  "hdl_toplevel": "gcd",
  "pdk": {
    "cell_library": "sky130_fd_sc_hd",
    "corner": "tt_025C_1v80",
    "interconnect_corner": "nom",
    "sweep_corners": ["tt_025C_1v80", "ss_100C_1v60", "ff_n40C_1v95"]
  },
  "floorplan": {
    "method": "utilization",
    "utilization_pct": 38,
    "aspect_ratio": 1.0,
    "core_margin_um": 2.0,
    "site": "unithd"
  },
  "io": { "layer_h": "met3", "layer_v": "met2" },
  "macros": [
    { "instance": "u_analog", "lef": "analog_block.lef", "x_um": 12.5, "y_um": 3.0, "orientation": "R0" }
  ],
  "power": {
    "power_net": "VDD",
    "ground_net": "VSS",
    "straps": [
      { "layer": "met1", "width_um": 0.48, "pitch_um": 5.44, "followpins": true },
      { "layer": "met4", "width_um": 4.48, "pitch_um": 44.8, "offset_um": 22.4, "spacing_um": 0.56 },
      { "layer": "met5", "width_um": 1.6, "pitch_um": 27.2, "offset_um": 13.6 }
    ],
    "connects": [
      {
        "layers": ["met1", "met4"],
        "max_columns": 5,
        "ongrid": ["met2", "met3", "met4"],
        "split_cuts": { "layer": "met3", "width_um": 0.128 }
      }
    ]
  },
  "constraints": { "clock_port": "clk", "clock_period_ns": 1.1 },
  "seed": 1,
  "target_stage": "route"
}
```

| Field | Type | Description |
| --- | --- | --- |
| `schema` | string | Request contract identifier + major version. Not validated — user-authored input, never emitted by this tool. |
| `engine` | string | `"openroad"` (default; only value implemented). |
| `netlist` | string | The gate-level netlist path — typically `klt synthesize`'s own `netlist_path` output. Required. Resolved relative to the request file's own directory. **Committed pair flow (recommended):** give the `klt synthesize` request `"outputs": {"dir": "build/syn"}` so the netlist lands at a stable, committable path — `build/syn/<top>_synth.v` (e.g. `build/syn/gcd_synth.v`) — and name that path here, in a request committed alongside the synthesize request, without waiting for the synthesize response; see [`synthesize.md`](synthesize.md#artifacts-written-to-kltsynthesizerun_id) for `outputs.dir`. A re-run of the same pair must be given an empty or absent `outputs.dir`: a populated one is refused to retain prior evidence, so clear the directory between runs. **Single-use alternative:** set `run_id` (e.g. `"gcd-v1"`) in the `klt synthesize` request, then point `netlist` at `.klt/synthesize/<run_id>/<top>_synth.v` — there is no "latest" alias, and a `run_id` whose directory already exists is an error, so a re-run needs a fresh ID. |
| `hdl_toplevel` | string | The design's top module name. Required. |
| `pdk.cell_library` | string | Standard-cell library name. Required. |
| `pdk.io_library` | object, optional | Installed pad library with required `name` and optional corner-to-Liberty-filenames map `lib`. See [DEF-placed I/O pads](#def-placed-io-pads). |
| `pdk.corner` | string \| omitted | Liberty (device) corner selector; defaults to the nominal corner when omitted. Unless `pdk.repair_corners` adds more for `place`/`cts`, this single deck is the **only** liberty the `place`/`cts`/`route` stages' `repair_design`/`repair_timing`/`repair_timing -hold`/`repair_antennas` passes see; the other corners in the post-route sweep (`pdk.sweep_corners`) are analysed afterwards and never feed back into repair. To aim repair at a low-voltage deck, name it here. A tight `constraints.max_transition_ns`/`.max_capacitance_pf` is one absolute value for every corner and, at a slow corner, can grow the design sharply without meeting it (see `docs/design/place-and-route-improvements-survey.md` section 3.7); check `corners[]` and the `..._vs_library` counts afterwards. |
| `pdk.interconnect_corner` | string \| omitted | `"min"` \| `"nom"` \| `"max"` — tech-LEF *parasitic-extraction* corner selector, independent of `pdk.corner` (issue #1100). Default `"nom"`, byte-identical to this command's behavior before this field existed. An install that doesn't stage the requested corner's tech LEF is a clear application error (exit 1), never a silent fallback. Echoed back as the response's own `interconnect_corner` field — see "PDK / LEF / liberty resolution" above. |
| `pdk.rebuild_corners` | array\<string\> \| omitted | Additive field (issue #3507). Re-runs the **whole** flow (`floorplan` through `target_stage`) once per named corner, serially, into one aggregated report — see "Physical rebuild per corner" below. Non-empty, no duplicates, mutually exclusive with `pdk.corner`; every name must be one of `cell_library`'s shipped liberty corners (an unknown name is a `PlaceAndRouteError` raised before any unit starts). Not the same as `pdk.sweep_corners`, which only re-times an already-routed design. |
| `pdk.sweep_corners` | array\<string\> \| omitted | Additive field (issue #1092). Scopes the "Multi-corner setup/hold sweep" below to the named subset of `cell_library`'s shipped `.lib` corners. Omitting the field sweeps every descriptor corner for a mapped library, or every conventionally discovered corner otherwise. An explicit `[]` sweeps zero corners (`worst_setup_slack_ns`/`worst_hold_slack_ns`/`corners` all degrade to `null`/`[]`). Every named corner must actually be one of `cell_library`'s own shipped corners (`corners[].name` in the unfiltered sweep) — an unresolvable name raises a `PlaceAndRouteError` naming the corner(s) it could not find and every corner that *is* valid. |
| `pdk.repair_corners` | array\<string\> \| omitted | Additive field (issue #12204). Corners the `place` and `cts` sessions load together with `pdk.corner` so timing repair sees all of them. Non-empty, no duplicates; needs a clock and `resizer_repair`, and cannot be combined with `pdk.rebuild_corners`. See [Multi-corner timing repair](#multi-corner-timing-repair-pdkrepair_corners-issue-12204). |
| `floorplan.method` | string | `"utilization"` \| `"explicit"` \| `"def"` — see "Floorplan methods" above. Required. |
| `floorplan.tracks` | array\<object\> \| omitted | Additive field (issue #4088). Explicit `make_tracks` definitions (`layer`, `x_offset_um`, `x_pitch_um`, `y_offset_um`, `y_pitch_um`) replacing the bare `make_tracks`; needed for a tech LEF with a negative routing-layer `OFFSET`, which is otherwise rejected at request time. Repeated layers are allowed (issue #5671) and accumulate in list order — one `make_tracks` call per entry, exactly as listed; only a byte-identical repeated entry (same `layer` and all four numbers) is a request error. See "Explicit tracks" above. |
| `io.layer_h` / `.layer_v` | string | Horizontal/vertical I/O routing layers for `place_pins`. Required once `target_stage` reaches `"place"` or later. `place_pins` is skipped when a `floorplan.method: "def"` DEF already places every top-level port (issue #8293, see "Floorplan methods"). The layers are still required then, because `io.layer_v` also drives `set_wire_rc`. |
| `io.pin_constraints` | array\<object\> \| omitted | Additive field (issue #3885). Pins top-level ports to a die edge so a block can abut or tile with a neighbour. Each entry: `pins` (non-empty array of port names or globs; bus bits are `a[3]`, `a[*]` matches a bus), `edge` (`"north"` \| `"east"` \| `"south"` \| `"west"`), `range_um` (optional `[lo, hi]` offset along that edge, `0 <= lo < hi`), `ordered` (optional boolean, default `false`; keeps the matched pins in listed order via `-group -order`). Each entry emits one `set_io_pin_constraint` before `place_pins`. A pattern matching no top-level port of `netlist`, or a port matched by two entries, is a request error. A `range_um` with fewer pin slots than the entry has pins fails `place`; the error names the `pin_constraints[i]` entry (or quotes OpenROAD's `PPL-0110` line) with its pin and slot counts. See "Pin placement" for slot pitch and range semantics. Omitted or `[]`, the Tcl is byte-identical to before. |
| `io.macro_pins` | array\<object\> \| omitted | Each entry names an exact `port`, hard macro `instance`, and signal `pin` on the same two-terminal net. The port takes its position and layer from the placed macro. See [Ports on hard macro pins](#ports-on-hard-macro-pins). |
| `pins` (response) | array\<object\> \| null | Additive field (issue #3885). Final placement of every top-level pin, read from the DEF this run wrote: `name`, `edge` (nearest die edge, or `null` for an `io.macro_pins` assignment), `x_um`, `y_um`, `layer`. Present for every run that reaches `place` (constrained or not); `null` at `target_stage: "floorplan"`. Lets a caller verify abutment from the envelope without parsing the DEF. |
| `pin_abutment` (response) | array\<object\> \| null | Additive field (issue #4156). Facing-pin abutment check over `pins[]`; see "Pin placement". `[]` without opposite-edge `io.pin_constraints` entries; `null` at `target_stage: "floorplan"`. |
| `instance_groups` | array\<object\> \| omitted | Additive field (issue #4344). Names sets of instances whose final proximity the response reports. Each entry: `name` (unique non-empty string), `instances` (non-empty array of instance names or globs; `[`/`]` are literal), `max_extent_um` (optional number `> 0`), `region_um` (optional `[x0, y0, x1, y1]`, finite, `x0 < x1`, `y0 < y1`), `order` (optional `{axis: "x"\|"y", pitch_um?: number > 0, fixed_origin_um?: [x, y]}`; requires exact instance names, no globs, listed in the expected order). Groups measure final placement by default. Supplying `fixed_origin_um` and `pitch_um` fixes the listed standard cells before global placement. See [Fixed instance groups](#fixed-instance-groups). Set `enforce_region: true` with `region_um` to apply an OpenROAD placement region to the listed instances, named exactly or by glob; `region_type` (optional, `"fence"` or `"guide"`, default `"fence"`; requires `enforce_region: true`) selects a hard fence or an advisory guide -- see [Placement regions](#placement-regions). Globs match the instance names in the written DEF: the post-synthesis (yosys/ABC-renamed) names visible in `verilog_path`, or `<child instance>/<cell>` (`u_child_0/_01_`) for a netlist that keeps its module hierarchy. Omitted or `[]`, the request and response are unchanged apart from `instance_groups: []`. |
| `dont_touch` | object \| omitted | Additive field (issue #11745). `{"instances": [...], "nets": [...]}`, either array optional, of exact names in the linked netlist that the resizer and clock-tree synthesis must leave as they are. A name the linked design does not have fails the run. Echoed in `applied.dont_touch`. Refused by `--eco`. See [Protecting instances and nets](#protecting-instances-and-nets-dont_touch-issue-11745). |
| `utilization_search` | object \| omitted | Additive field (issue #11291). Opt-in density-frontier search: inclusive requested-utilization bounds (`min_pct`/`max_pct`, `0 < min <= max <= 100`), a `step_pct > 0`, an optional `tolerance_pct <= step_pct` cliff refinement, optional positive `aspect_ratios`, an optional `max_trials` budget and configurable route-DRC / overflow / setup / hold / max-transition / max-capacitance gate limits (defaults: zero violations and overflow, `0` ns slack). Each grid point runs the whole flow into its own `trials/<name>/` directory; the report lists every trial, each aspect ratio's highest observed passing utilization and the winner (smallest measured core area), whose DEF, GDS and Verilog are published under the stage root. Requires `floorplan.method: "utilization"` and `target_stage: "route"`; exclusive with `pdk.rebuild_corners`; not supported with `--backend batch`, `--resume` or `--rerun`. Malformed values are a `PlaceAndRouteError` before OpenROAD starts. See [Density-frontier search](#density-frontier-search-utilization_search-issue-11291) below. |
| `instance_groups` (response) | array\<object\> \| null | Additive field (issue #4344). One entry per request group, read from the DEF `COMPONENTS` section: `name`, `matched` (instances matching any glob; for a hard fence, the members recorded when the fence was installed, never a cell a repair inserted later whose name happens to match -- issue #11303), `bbox` (`x_min_um`/`x_max_um`/`y_min_um`/`y_max_um` over the matched instances' placed **origins** (COMPONENTS carries no master size, so this is not a cell-extent box); `null` when nothing matched, never a fabricated box), `max_extent_um` (echo, or `null`), `within_extent` (`max(x-span, y-span) <= max_extent_um`; `null` without a bound or without a `bbox`). With `region_um`: echo plus `within_region` (every placed origin inside the closed rectangle; for measurement-only groups, `null` if no member is placed, any matched member is unplaced, or a listed instance pattern matches nothing; with `enforce_region: true`, every requested member must match and satisfy `within_region: true` or the run fails). With `order`: `order` block `{axis, members, ordered, pitch_um_measured, pitch_ok}` where `ordered` is strictly monotonic along the axis (either direction), `pitch_um_measured` the successive deltas and `pitch_ok` whether each `abs(delta)` matches `pitch_um` within 0.01 um; `ordered`/`pitch_ok` are `null` (and the deltas `[]`) when a member is unplaced. All additive. An infeasible fixed placement fails the place stage. Measurement-only checks never fail the run on a violated extent, region or order (assert on them from the envelope); `enforce_region: true` fence groups fail the run (`PlaceAndRouteError`, exit 1) when fence installation, placement, or final-DEF verification (`within_region: true` with every unique requested member matched, or for a glob every matched member inside) is not satisfied (issue #7034, #11289, #11303). A `region_type: "guide"` group instead echoes `region_type` and adds `inside_fraction` -- the share of its matched, placed instances whose origin lies inside `region_um`, `null` when none is placed -- and never fails the run for an outside cell (issue #11289). `[]` when no groups were requested; `null` at `target_stage: "floorplan"`. |
| `fence_audit` (response) | array\<object\> \| omitted | Additive field (issue #11303), present only with a hard fence (`enforce_region: true`, `region_type` `"fence"`). One entry per fence: `name` and `stages[]`, one per completed `place`/`cts`/`route` stage with `stage` and `escaped[]` -- the inserted repeaters the fence qualified for whose placed origin ended the stage outside `region_um`: `name`, `master`, `x_um`/`y_um` (the origin), `group` (the OpenDB group it ended in, `null` for none), `qualified_by` (`["driver"]`, `["loads"]` or both: whether an upstream member driver or a nonempty set of downstream member loads qualified it, traced through inserted repeaters), `driver` (that traced driver, `null` for a top-level port) and `loads` (the traced loads). `escaped: []` is a checked, clean stage; stages beyond `target_stage` are omitted. Before each legalization klt binds every qualifying repeater to the fence's group so the legalizer keeps it inside, so `[]` is the normal result. Measurement only: it never fails the run. See [Inserted repeaters](#inserted-repeaters). |
| `macros` | array\<object\> \| omitted | Hard-macro instances to fix at a caller-given location — see "Hard-macro placement" above. `[]`/omitted when the design has none. |
| `power` | object \| omitted | Power delivery (tapcell/PDN/fillers) — see "Power delivery" below. Omitted (the default) preserves prior behavior exactly for this full PDN: no tapcells/fillers. `sky130_fd_sc_hd` runs still emit a small, separate row-rail obstruction regardless (issue #1442) — see "Row-rail fallback" below. |
| `power.power_net` / `.ground_net` | string \| omitted | Power/ground net names. Default `"VDD"`/`"VSS"`. Must differ from each other. |
| `power.preset` | string \| omitted | Additive field (issue #2123). Names a shipped, per-platform PDN recipe — `"gf180mcu_7t_6M"`, `"gf180mcu_9t_6M"`, `"sg13g2"` (issue #2447), `"sky130hd"`, `"asap7sc7p5t"` (issue #4494) — supplying `power.straps`/`power.connects` in place of hand-transcribed ones. **Mutually exclusive with explicit `power.straps`** (supplying both is a validation error, not a per-field override). An explicit `power.connects` (issue #4348) is allowed and *replaces* the preset's connect entries wholesale (`[]` = no via tuning); the response then sets `power.connects_overridden: true`. The preset's own standard-cell library must match `pdk.cell_library` (the `asap7sc7p5t` recipe accepts the ORFS key `asap7sc7p5t_28` plus the RVT keys `asap7sc7p5t_rvt` and `asap7sc7p5t_28_R`; both RVT keys also support post-route SPEF/SDF). An unknown name is a validation error listing the supported set. Resolved before any other validation runs, so the recipe is checked and emitted exactly as an equivalent hand-written block would be — and echoed back in `power.straps[]`/`power.connects[]`, plus `power.preset`. See "Platform PDN presets" below for each recipe's upstream provenance and exact geometry. |
| `power.straps` | array\<object\> | Required when `power` is given **unless** `power.preset` supplies it (issue #2123), non-empty. Each entry: `layer` (string, required), `width_um`/`pitch_um` (positive numbers, required), `offset_um` (number, default `0`), `spacing_um` (positive number, omitted by default — issue #1133), `followpins` (boolean, default `false`), `extend_to_boundary` (boolean, default `false` — issue #9946). Listed bottom-to-top; each consecutive pair is connected by an `add_pdn_connect` call. |
| `power.tapcell` | object \| omitted | Set `distance_um` to a positive finite number (µm) to override the `tapcell -distance` pitch (issue #3051). Omitting `power.tapcell` uses `library.tapcell.distance_um` when declared, otherwise the built-in library pitch. For both 5 V gf180mcu libraries, the built-in pitch changed from 100 µm to 15 µm in #9238. An effective pitch above 15 µm adds a `warnings[]` entry for these libraries (#7311). The response echoes the placement pitch as `power.tapcell_distance_um`. Measure diffusion-to-tap distance on the resulting stream. See “Tapcell pitch” below for the deck limits and measurements. A pitch whose gap is narrower than instantiated or selectable masters adds a `warnings[]` entry before any stage runs (#10883, #11917, see "Masters wider than the tap-cell gap" below). Validation rejects a non-object, an unknown key, an invalid distance, or a pitch override for a library that places no tapcells. |
| `power.straps[].spacing_um` | number \| omitted | Additive field (issue #1133) → `add_pdn_stripe -spacing`. The paired power/ground stripe spacing on this strap's own layer (used when a grid draws power and ground as an adjacent pair on one layer rather than on a single pitch). Omitted (the default) emits no `-spacing` flag, byte-identical to before this field existed. Not tied to having a second strap — describes this stripe alone. |
| `power.straps[].extend_to_boundary` | boolean \| omitted | Additive field (issue #9946) → `add_pdn_stripe -extend_to_boundary`, appended as that strap's own last token. Draws the strap out to the **die** bounds instead of stopping at the core, so identical copies of a block abutted on a grid share one supply with no stitching step. Per strap, opt-in: omitted or `false` emits no flag and leaves the Tcl and the preset geometry byte-identical. A non-boolean is a request error naming `request.power.straps[i].extend_to_boundary`. Measured on the two top-metal straps of the `sg13g2` recipe, not on a `followpins` rail. See "Reaching the die boundary" below. |
| `power.connects` | array\<object\> \| omitted | Additive field (issue #1133). With `power.preset` (issue #4348) it replaces the preset's connect entries entirely (no per-entry merge). Per-pair `add_pdn_connect` via-stack tuning. Omitted (the default, `[]`) preserves this command's prior plain `add_pdn_connect -grid {grid} -layers {lower upper}` call for every consecutive `power.straps` pair. A pair with no matching entry here still gets that plain call — only pairs named in `power.connects` get the extra flags below. |
| `power.connects[].layers` | array\<string\> | Required, exactly 2 entries: `[lower_layer, upper_layer]`. Must name one of `power.straps`'s own consecutive pairs, in that pair's own order — an unmatched or duplicated pair is a validation error. |
| `power.connects[].max_columns` | integer \| omitted | → `add_pdn_connect -max_columns`. Positive integer when given. |
| `power.connects[].ongrid` | array\<string\> \| omitted | → `add_pdn_connect -ongrid`. Non-empty list of layer names when given. |
| `power.connects[].split_cuts` | object \| omitted | → `add_pdn_connect -split_cuts`, passed to OpenROAD verbatim. `{ layer: string, width_um: positive number }`, both required together when given. On `pdngen` the named layer's two adjacent via stacks become single-cut vias on a `width_um` pitch (issue #9239), so the effective value — a preset's `connects` override included — is checked against the loaded tech LEF before any stage runs, and `warnings[]` names: each adjacent stack whose `VIARULE ... GENERATE` cut is wider than the pitch (overlapping cuts); a pitch that is not a multiple of `MANUFACTURINGGRID` (exact decimal comparison); and every check that could not be made (no generate rule or cut `RECT` for a stack, disagreeing candidate rules, a split layer no via stack of that connect touches, no declared grid). A split that passes every check adds nothing; nothing is refused and the tuning is still applied. On the gf180mcu 7T/9T 5 V libraries a completed route additionally reports `power.split_cuts_drc` — see "Split-cut pitch and deck checks" below. On the measured `{Metal3 0.128}` tuning the deck is known to trip the seven rules listed there (issues #7311, #4301). |
| `power.global_connections` | array\<object\> \| omitted | Additive field (issue #10923). Extra `add_global_connection` rules for supply pins no library pin table names — a hard macro whose pins are `VDDMAC`/`VSSMAC`, for instance. Each entry: `net_role` (`"power"` or `"ground"`, required), `net` (string, optional, issue #12386: the net this rule binds to, for a secondary supply domain; `net_role` is that net's role; omitted, the request's `power_net`/`ground_net`), `pin_pattern` (non-empty string, required; an OpenROAD regular expression matched against LEF pin names), `inst_pattern` (non-empty string, default `.*`, matched against instance names). Emitted after the preset or `library` pin table's own rules and before `global_connect`, with a preset, with hand-written `straps`, and alongside a `library.power_pins` override — so a rule is added without restating the table. A role-only rule is additive and follows the table, with no `-power`/`-ground` flag; a rule naming a `net` is emitted ahead of the table with that flag, so it wins over the table for the pins it matches. `[]`/omitted leaves every connection rule as before. An unknown key, a bad `net_role`, a `net` that is empty, not a string or not a plain identifier (letters, digits, `_`, not starting with a digit), one `net` declared in both roles (`power_net` and `ground_net` count), an empty or non-string pattern, or a pattern Tcl braces could not pass verbatim (an unmatched brace, a trailing backslash, a control character) is a request error naming the entry. Echoed as `power.global_connections`. A rule ties a pin to a net — it does not strap the macro: `macros[].halo` and straps above the pin's own layer are still needed. See "Hard-macro supply pins" below. |
| `power.require_connected_supplies` | boolean \| omitted | Additive field (issue #10923), default `false`. `true` fails the `"floorplan"` stage with `PlaceAndRouteError` (exit 1) naming the pins when `power.unconnected_supplies.count` or `power.crossed_supplies.count` is nonzero — or unmeasured, since the gate cannot vouch for a count the probe did not produce. Omitted, an unconnected or crossed supply pin is a `warnings[]` entry only and the run succeeds as before. See "Hard-macro supply pins" below. |
| `constraints.clocks` | array of objects, optional | Real root clocks in order. Each entry requires a unique linked port name and a positive, finite scalar `period_ns`, and may carry a `duty_pct` (issue #11014, see [Clock duty cycle](#clock-duty-cycle-clock_duty_pct-duty_pct-issue-11014)). The list must contain at least one clock and is mutually exclusive with both scalar clock fields and with `clock_duty_pct`. |
| `constraints.clock_groups` | array of arrays, optional | At least two non-empty groups of port names from `constraints.clocks`. Paths between different groups are asynchronous. |
| `constraints.generated_clocks` | array of objects, optional | Derived clocks (issue #10034) in `klt sta`'s shape: each entry names a declared root clock port in `source`, one literal linked pin in `pin` (numeric bus indices allowed, e.g. `divider[2]/Q`; the `port` target of issue #10193 is `klt sta`'s alone), an optional clock `name`, and exactly one of `divide_by` (an integer of at least one) or `edges` (three increasing positive integers). Validation, error messages and the generated `klt_gen_clk_<i>` names are `klt sta`'s; a malformed entry is a request error naming its index. Every session that re-emits the root clocks emits `create_generated_clock` after them (each stage, the corner sweep, the `post_route_spef` pass), the generated clock's pin is a CTS root, and its domain is timed by `repair_timing` and the corner sweep. Omitted or `[]` emits nothing. See [Generated clocks](#generated-clocks). |
| `constraints.clock_port` / `.clock_period_ns` | string / number | Clock port name + target period (ns). Optional at every stage. **Unconstrained run** (issue #5672, additive): with all clock fields omitted, `place`/`cts`/`route` still run — global placement keeps its routability optimization and omits `-timing_driven`, no `create_clock` is emitted, and the timing-driven passes `repair_design` and `repair_timing` (`place`) and `clock_tree_synthesis` and `repair_timing -hold` (`cts`) are skipped, any clock net is routed as an ordinary signal net, `timing_status` is `"unconstrained"`, and `warnings` names every skipped pass. This lets a timing-free (structural) standard-cell Liberty reach routing; a caller who merely *forgot* the period gets the same unoptimised result, hence the warning. **Virtual clock** (issue #4913, additive): `clock_period_ns` *without* `clock_port` defines a port-less clock (`create_clock -name klt_virtual_clk -period P`) for purely combinational blocks; `input_delay_ns`/`output_delay_ns` then apply to every input/output, so slack is the real input-to-output budget (`period - in - out`) and `timing_status` is `constrained`. CTS is skipped (no registers). `clock_port` without `clock_period_ns`, or a non-positive period, is still an error. |
| `constraints.clock_duty_pct` | number \| omitted | Additive field (issue #11014). The single-clock shorthand's duty cycle: the primary clock's high time as a percentage of its period, a finite number strictly between 0 and 100 (a boolean, a string, a bare `NaN` / `Infinity`, an integer too large for a float, `0` and `100` are request errors naming the field, raised before the engine runs; a per-corner map is refused too). Emits `create_clock -name <port> -period <P> -waveform {0 <P * duty / 100>} $klt_root` in every session that declares the clock — the four stages, the corner sweep and the `post_route_spef` pass — and qualifies the period-only virtual clock the same way. Requires `clock_period_ns`, and conflicts with `constraints.clocks` (declare `duty_pct` on that list's entry instead). Omitted or `null`, the clock keeps OpenSTA's 50 % default and the generated Tcl and response are unchanged. See [Clock duty cycle](#clock-duty-cycle-clock_duty_pct-duty_pct-issue-11014). |
| `constraints.multicycle_paths` | array of objects, optional | Paired setup and hold exceptions for clocked paths. See [Multicycle paths](#multicycle-paths). |
| `constraints.max_transition_ns` | number \| omitted | Additive field (issue #1709) → `set_max_transition <ns> [current_design]`. Positive number when given. Emitted right after the clock constraint (`create_clock`), before `repair_design`/`repair_timing`, aiming that already-generated optimiser at a caller-given max-slew target instead of only whatever limit the resolved liberty deck declares. This and the two limits below are not repaired toward by passes turned off with `resizer_repair`/`timing_driven_placement`. Omitted (the default) emits no `set_max_transition` line, byte-identical to this command's behavior before this field existed. |
| `constraints.max_capacitance_pf` | number \| omitted | Additive field (issue #1709) → `set_max_capacitance <pf> [current_design]`. Positive number when given; same emission point and omitted-default behavior as `max_transition_ns` above. |
| `constraints.max_fanout` | number \| omitted | Additive field (issue #1709) → `set_max_fanout <n> [current_design]`. Positive number when given; same emission point and omitted-default behavior as `max_transition_ns` above. Useful for standard-cell libraries that declare no fanout limit of their own (`default_max_fanout`/per-pin `max_fanout` absent from the liberty), where `repair_design` would otherwise have nothing to aim at for fanout. Note the response reports **no** fanout violation count to go with it — see "Design-rule-check verdict" for the `sta::max_fanout_violation_count` SIGSEGV that rules one out. |
| `constraints.power_activity` | object \| omitted | Additive field (issue #4914). `{"activity"?: number >= 0, "duty"?: number in [0, 1]}`, at least one key; validation, errors and semantics are `klt sta`'s (issue #3744). Emitted as `set_power_activity -global ...` before the power report in each stage that reports power, so `estimated_power_mw` is computed under it; echoed in `power_basis`. Global activity/duty only (no VCD/SAIF, and no `klt sta`-style `constraints.power_activity_pins` per-pin form, issue #9590). Omitted, the generated Tcl and every number are unchanged. |
| `constraints.input_delay_ns` | number \| omitted | Additive field (issue #1865) → `set_input_delay <ns> -clock <clock_port>` on every **non-clock** input port. Non-negative number when given (`0` is valid and meaningful — "the port is valid exactly at the clock edge"); **requires** a real or virtual clock, since `set_input_delay` is defined relative to a named clock. Omitted (the default) emits no `set_input_delay` line, byte-identical to this command's behavior before this field existed. Without it, a design whose only timing paths run *input port → register* has no constrained startpoint and every slack field degrades to the unconstrained sentinel — see "I/O timing constraints" below. |
| `constraints.output_delay_ns` | number \| omitted | Additive field (issue #1865) → `set_output_delay <ns> -clock <clock_port> [all_outputs]`. Same validation, same clock requirement, and same omitted-default behavior as `input_delay_ns` above; the two are independently optional (either alone is valid). Covers the *register → output port* half of the same gap. |
| `constraints.input_delays` / `.output_delays` | object \| omitted | Additive fields (issue #10678), per-port I/O delays in `klt sta`'s shape and through its validator: `{"<port>": {"min_ns": n, "max_ns": n, "clock": "<declared clock>"}}` → `set_input_delay -min/-max` / `set_output_delay -min/-max` on exactly that port. Each bound is independently optional (at least one per entry) and a bound an entry omits stays unconstrained; values are finite numbers and may be negative, with `min_ns <= max_ns` when both are given. A bound is a number here: the per-corner `{corner: ns}` map `klt sta` accepts with `pdk.corners` (issue #11280) is a request error on this verb, which has no `pdk.corners`. Keys are literal names of one scalar port or one bus bit (`data[3]`), never a wildcard, a whole bus or Tcl. `clock` may name any `constraints.clocks` port or `constraints.generated_clocks` name; without it the entry uses the clock the scalars use, the first clock or `klt_virtual_clk` on a port-less run. The scalars become the default for the ports absent from the map, and every declared clock port still stays out of the scalar input default. Omitted or `{}` emits nothing, byte-identical to before the fields existed. Requires a clock, as the scalars do. Echoed as `input_delays` / `output_delays`, only when given. See [Per-port delays](#per-port-delays-input_delays--output_delays-issue-10678). |
| `constraints.input_transition_ns` / `.input_transitions` | number / object \| omitted | Additive fields (issue #11785), `klt sta`'s fields through its validator. The scalar (ns) → `set_input_transition` on every data input the map leaves out; `{"<port>": ns}` sets one port or bus bit. Values are finite numbers `>= 0`. No clock is required. See [Boundary data constraints](#boundary-data-constraints-input-transition-driving-cell-output-load-issue-11785). |
| `constraints.driving_cell` / `.driving_cells` | object \| omitted | Additive fields (issue #11785): `{"cell": "<lib cell>", "pin": "<out pin>", "input_pin"?: "<pin>"}` → `set_driving_cell -lib_cell -pin [-from_pin]` on every data input that `driving_cells` and `input_transitions` leave out; the `driving_cells` map sets one port each. Cannot be combined with the scalar `input_transition_ns`. |
| `constraints.output_load_pf` / `.output_loads` | number / object \| omitted | Additive fields (issue #11785). The scalar (pF, `>= 0`) → `set_load` on every output the map leaves out; `{"<port>": pF}` sets one port or bus bit. |
| `constraints.clock_uncertainty_ns` | number / object \| omitted | Additive field (issue #12204), `klt sta`'s field through its validator: a number `>= 0`, or `{setup_ns, hold_ns}`. `set_clock_uncertainty` on every declared clock in every timing session; written timing models carry none. Needs a clock. See [Clock uncertainty](#clock-uncertainty-clock_uncertainty_ns-issue-12204). |
| `constraints.setup_margin_ns` / `.hold_margin_ns` | number \| omitted | Additive field (issue #8464) → `repair_timing -setup_margin <ns>` / `-hold_margin <ns>`, appended to the `place` stage's `repair_timing` and to both `cts` repairs (`repair_timing`, then `repair_timing -hold`; issue #10098). Each is independently optional; a finite number `>= 0` when given (`0` is valid and explicit — the flag is still emitted). Booleans, negative numbers, NaN/infinity and non-numbers are request errors naming the field. **Requires** a real or virtual clock and `resizer_repair` on: on an unconstrained run, or with `resizer_repair: false`, `repair_timing` is skipped, so a margin there is an error. The margin is the slack `repair_timing` *targets* at the repair corner (`pdk.corner`), against that stage's `estimate_parasitics -placement` basis — the lever for the in-flow → extracted-SPEF slack gap, without distorting `clock_period_ns` (which shifts every reported slack, `fmax_mhz`, `corners[]` and `spef_sta`). Reported slack is unchanged by it: the corner sweep and `post_route_spef` STA still measure true slack against `clock_period_ns`. Omitted, the generated Tcl is byte-identical to before this field existed. Echoed in `timing_repair`. See [Timing-repair margins](#timing-repair-margins). |
| `seed` | integer | Placement/routing seed. **Required** — P&R is genuinely stochastic; a stored result must be reproducible. Echoed unchanged in the response. |
| `target_stage` | string | One of `"floorplan"`, `"place"`, `"cts"`, `"route"` (default) — how far this run is asked to go. See "Partial completion" below. |
| `stage_timeout_s` | number, optional | Wall-clock limit in seconds for each floorplan, place, CTS and route OpenROAD invocation. Use a positive finite number, such as `600`. Omit it for unlimited stage time. |
| `pin_audit_timeout_s` | number, optional | Wall-clock limit in seconds for the post-route [pin connectivity audit](#pin-audit-time-limit) (issue #11743), default `3600`. A positive finite number. An audit that reaches it is `unchecked`. Changing it does not invalidate `--resume` records. |
| `route_critical_nets_percentage` | integer \| omitted | 0–100, default `0` (no flag emitted). Percentage of worst-slack nets `global_route` treats as timing-critical during congestion-removal iterations (`-critical_nets_percentage`, issue #939). `0` reproduces this command's prior behaviour exactly — the A/B disable path. Not evaluated with a real OpenROAD A/B run as of this field's introduction; see "Timing-driven/repair-iteration routing flags" for the audit methodology and its limitations. |
| `placement_density` | number \| omitted | `0 < x <= 1`, default `0.6`. Target density for `global_placement -density` (issue #4716). Omitted reproduces the prior fixed `0.6` exactly. Lower values spread cells and can relieve localized congestion; not evaluated against any specific failing design. |
| `timing_driven_placement` | boolean \| omitted | Additive field (issue #11833). Default `true`. `false` emits `global_placement` without `-timing_driven` on a constrained run. A non-boolean is a request error naming the field. Echoed in `applied`. See [Turning off timing-driven placement and repair](#turning-off-timing-driven-placement-and-repair). |
| `resizer_repair` | boolean \| omitted | Additive field (issue #11833). Default `true`. `false` skips `repair_design`/`repair_timing` in `place` and `repair_timing`/`repair_timing -hold` in `cts`, so `max_transition_ns`/`max_capacitance_pf`/`max_fanout` are not repaired toward by them (timing-driven placement still runs its own `repair_design`); it refuses `constraints.setup_margin_ns`/`hold_margin_ns`. A non-boolean is a request error naming the field. Echoed in `applied`. |
| `route_layer_adjustments` | object \| omitted | Map a layer or inclusive layer range to a fractional reduction in global routing capacity. For example, `{"met1-met5": 0.2}` reserves 20% of the capacity on each layer from `met1` through `met5`. See [Global routing layers](#global-routing-layers). |
| `route_clock_layers` | string \| omitted | Inclusive clock-net routing range in `"low-high"` form, for example `"met3-met5"`. The signal range still comes from `library.route_layers` or the platform default. |
| `route_congestion_iterations` | integer \| omitted | `>= 1`; omitted emits no flag. Passed as `global_route -congestion_iterations <n>` (issue #4716). Accepted but unused when `target_stage` stops before `route`. |
| `route_allow_congestion` | boolean \| omitted | Default `false` (no flag). `true` emits `global_route -allow_congestion` so the route stage continues past residual global-routing overflow (issue #4716); the final congestion report is still scraped into the response. A segment through a fully blocked GCell triggers a checked detour. An unresolved crossing fails with `route_blocked_gcell_overflow` (issue #10002, see "Fully blocked GCells"). |
| `fail_on_skipped_lef_rule` | boolean \| omitted | Additive field (issue #10982). Default `false`: a technology-LEF rule OpenROAD discloses skipping (`[WARNING`/`[INFO ODB-NNNN] unsupported LEF58_* property for layer …` or `parse mismatch in layer property LEF58_* …`) is reported in `lef_rule_coverage.skipped_rules`, `warnings` and `status: "ok_partial"`, exit `0`. `true` makes it an error instead: the run stops after the first stage that discloses one with exit `1` and the standard error envelope, `error.code: "lef_rule_skipped"`, naming each rule. See "Technology-LEF rules OpenROAD skips" above. |
| `max_antenna_repair_iterations` | integer \| omitted | Maximum number of antenna repair/reroute pairs, 0–8, default `1`. Zero disables repair. A confirmed zero antenna count at zero margin skips the remaining pairs and adds `antenna_repair_early_exit` to the route stage entry. A positive ratio margin keeps every remaining pair. Initial routing and the final ordinary antenna check still run on a fresh route. |
| `antenna_repair_ratio_margin` | integer \| omitted | Additive field (issue #11366). `0..99`, default `0` (no flag, Tcl unchanged). Passed to every `repair_antennas` pass as `-ratio_margin <m>`: the percentage by which the pass lowers each LEF antenna ratio limit before choosing nets to protect, so it acts on nets a signoff deck with a lower diffusion weight fails but the LEF's `ANTENNAGATEPLUSDIFF` credit spares (`100 * (1 - 2 / 15)` rounds up to `87` for gf180mcu's 15-vs-2 gap). One global value: nets without diffusion are tightened equally. `check_antennas` has no margin, so `antenna_violation_count` and `antenna_violations` stay judged at the unmargined LEF limit, and router-model clean is not deck clean. Refused with `max_antenna_repair_iterations: 0` or `library.antenna_diode: null`. Echoed in `applied.antenna_repair_ratio_margin`. See [Antenna repair's ratio margin](#antenna-repairs-ratio-margin-antenna_repair_ratio_margin-issue-11366). |
| `route_pin_access` | object \| omitted | Additive field (issue #10349). Opt-in OpenROAD `detailed_route` pin-access arguments, passed to the initial pass and every antenna-repair reroute: `via_access_layer`, `via_in_pin_bottom_layer`, `via_in_pin_top_layer` (routing-layer names), `min_access_points` (integer `1..2147483647`) and `no_pin_access` (boolean). Unknown keys, a malformed value, a layer outside the routing stack or a one-sided via-in-pin range are request errors naming the field. Omitted, the Tcl is unchanged. These controls steer the router only; packaged-deck clearance still depends on the exported geometry. See [Detailed-route pin-access controls](#detailed-route-pin-access-controls-route_pin_access-issue-10349). |
| `route_detailed_iterations` | integer \| omitted | Additive field (issue #11677). `0..64`; omitted emits no flag (the engine's own default, every pass). Passed as `detailed_route -droute_end_iter <n>` on every `detailed_route` call: the initial pass, each antenna-repair reroute and the `--eco` route. The last repair iteration the router runs -- iteration 0 is the initial route -- so `4` is the initial pass plus four optimization iterations and `0` is the initial pass alone. A bounded run that still has violations is `status: "ok"` with `route_drc_violation_count` nonzero and `congestion.detailed_route.converged: false`. A non-integer (a boolean included) or a value outside `0..64` is a request error naming the field. Echoed in `applied`. See [Bounding detailed-route iterations](#bounding-detailed-route-iterations-route_detailed_iterations-route_disable_via_gen-issue-11677). |
| `route_disable_via_gen` | boolean \| omitted | Additive field (issue #11677). Default `false` (no flag). `true` adds `detailed_route -disable_via_gen` to the same calls, turning off on-the-fly via generation. A non-boolean is a request error naming the field. Echoed in `applied`. |
| `library` | object \| omitted | Additive field (issue #4086): per-library inputs for a standard-cell library with no built-in table, or an override of a built-in entry. Unknown keys are rejected. All keys optional: `cts_buffer` (non-empty string, the `clock_tree_synthesis` buffer cell); `power_pins` (list of `{"net_role": "power"\|"ground", "pattern": str, "primary": bool}`, exactly one primary per role, emitted as the `add_global_connection` lines a table entry would produce); `wire_rc` (`{"resistance_ohm_per_um": >0, "capacitance_pf_per_um": >0}`, emitted as `set_wire_rc -signal`/`-clock -resistance … -capacitance …` in place of `set_wire_rc -layer <io.layer_v>` in the `place`, `cts` and post-route STA scripts; values are passed to OpenROAD verbatim. Capacitance is always pF/um: the scripts emit `set_cmd_units -time ns -capacitance pF` before `set_wire_rc`, independent of the Liberty `capacitive_load_unit`, so convert from fF first, e.g. ASAP7's 0.16579 fF/um is `0.00016579`. The resistance unit is not pinned: OpenROAD reads it in the first Liberty file's resistance unit (ASAP7 `report_units` prints `resistance 1kohm`), so convert if that is not what you supply). It changes the placement estimate only, not the global-routing one (see [Wire RC models](#wire-rc-models-appliedwire_rc-issue-12167), which also covers the `sg13g2_stdcell` default). For `asap7sc7p5t_rvt` and `asap7sc7p5t_28_R`, omitted keys inherit the seven [ASAP7 RVT defaults and pinned sources](#pdk--lef--liberty-resolution) above. A powered route can omit the entire `library` object. Routing and power inputs (issue #4127): `route_layers` (`{"low": str, "high": str}`, emitted as `set_routing_layers`'s `low-high` range at `route`; it also **caps the signal routing layers** (issue #4802), e.g. `{"low": "Metal2", "high": "Metal4"}` for `gf180mcu_fd_sc_mcu7t5v0` to reserve the top metal for power/clock, and a cap that excludes `io.layer_h`/`io.layer_v` is rejected at request time naming the cap and the layer; the resolved range is echoed in `applied.signal_layers`. A cap that starts two or more layers above the cells' pin layer is warned about before any stage runs -- see "Standard-cell pin access below the signal range" (#10010); it is not rejected. A range that includes a layer below the platform's minimum, e.g. `li1` on sky130hd, is applied and warned about -- see "Signal range below the platform minimum" (#10008)); `antenna_diode` (`{"cell": str, "pin": str}`, the `repair_antennas` diode, or JSON `null` (issue #4274) to state the library has no antenna diode and no antenna rules, e.g. ASAP7: the `route` stage then emits no `repair_antennas` call and no reroute pass, exactly like `max_antenna_repair_iterations: 0`, while the initial `detailed_route`, `check_antennas` and routing-completeness still run, and the response `warnings` states that antenna repair did not run; distinct from omitting the key, i.e. "unverified", which is still rejected at `route` for a library with no built-in entry); `tapcell` (`{"master": str, "endcap": str\|null, "distance_um": >0}` for the `request.power` `tapcell` call, or JSON `null` to state the library has no tap/endcap cells, which is distinct from omitting it, i.e. "unverified"; issue #10203 adds one optional key, `row_cut_halo` (`{"x_um": >=0, "y_um": >=0}`, either axis omittable, in µm) — the distance `tapcell` keeps between a hard macro's outline and the rows it cuts, passed as `-halo_width_x`/`-halo_width_y`; an explicit object replaces the per-library default whole, `endcap: null` still disables end caps and `null` still declares the library tapless. Validation rejects a non-object, an unknown key, an empty object, or a value that is not a finite nonnegative number. See "Row cut around a hard macro" below); `filler` (non-empty list of filler master names for `filler_placement` and the power audit). Together with `cts_buffer`, `power_pins` and `wire_rc` these let a library with no built-in table reach `route` with a `power` block. A supplied key overrides a built-in entry (`extract_deck` excepted, next rows). A request missing several per-library inputs is rejected up front with **one** error listing all of them, each naming the `library` field that supplies it (`[supply request.library.<key>]`). For a library with no built-in CTS/power table, a tech-LEF `io.layer_v` without `RESISTANCE RPERSQ` is also reported (it otherwise fails at `place` with OpenROAD `RSZ-0089`). |
| `library.dont_use` | non-empty array of strings | Additional case-sensitive Liberty cell patterns to exclude in OpenROAD. See “Library cell exclusions” below. |
| `library.extract_deck` | `"asap7"` \| `"gf180mcu"` \| `"sg13cmos5l"` \| `"sg13g2"` \| `"sky130"` \| omitted | Additive field (issue #11834). The `klt extract` deck for a library with no built-in one, used by `post_route_spef` and the routed pin-connectivity audit. A built-in library accepts only its own deck here. The deck must match the resolved PDK's process family. See [Naming the extract deck for a custom library](#naming-the-extract-deck-for-a-custom-library-libraryextract_deck-issue-11834). |
| `post_route_spef` | boolean \| omitted | Default `false`. Opts in to the real-parasitics A/B pass described in "Post-route SPEF STA" above — populates the response's `spef_sta` field. Off by default (real added wall-clock cost); has no effect unless `target_stage` reaches `"route"` (issue #948). With `request.macros`, that pass abstracts every macro whose pins resolve in its own extraction (issue #9312), and it abstracts the platform's standard cells (issue #9324) — see "Hard macros are abstracted" above; on a FinFET deck (`asap7`) `klt extract` refuses both abstractions and the pass extracts flat (issue #10309). Changing this field preserves the [`--resume` stage hashes](#skipping-the-post_route_spef-pass-on-resume-issue-11401) (issue #11401). |
| `post_route_spef_engine` | `"klt"` \| `"openrcx"` \| omitted | Additive field (issue #12654). Default `"klt"`: `klt extract --parasitics` on the merged GDS. `"openrcx"` extracts the SPEF from the routed DEF with OpenRCX and the PDK's rules file, and never falls back to the default engine. Has no effect without `post_route_spef: true`. See [Extracting with OpenRCX](#extracting-with-openrcx-post_route_spef_engine-issue-12654). |
| `post_route_spef_rules` | string \| omitted | Additive field (issue #12654). **Requires `post_route_spef_engine: "openrcx"`** (exit 1 otherwise). The OpenRCX rules file: an absolute path, one relative to the request file, or one under `$PDK_ROOT`. Omitted, the PDK's own file for the variant and `pdk.interconnect_corner` is used. |
| `post_route_sdf` | boolean \| omitted | Default `false`. **Requires `post_route_spef: true`** (exit 1 otherwise). Adds one `write_sdf` call to that same post-`read_spef` OpenSTA session and reports the written file as `spef_sta.sdf_path` — see "SDF export" above (issue #1002). Take it out together with `post_route_spef` when [resuming past a killed pass](#skipping-the-post_route_spef-pass-on-resume-issue-11401). |
| `macro_views` | boolean \| omitted | Additive field (issue #11141). Default `false`. At stage `route`, also writes an abstract LEF and a Liberty timing model of the routed block, plus one model per corner `pdk.sweep_corners` covers (issue #11290) — see [Abstract LEF and timing model of the routed block](#abstract-lef-and-timing-model-of-the-routed-block-macro_views-issue-11141). |
| `post_route_sdf_preset_clear_arcs` | boolean \| omitted | Additive (issue #12089). **Requires `post_route_sdf: true`** for `true` (exit 1 otherwise, and for a non-boolean). `true` writes the characterised delays of asynchronous set/reset arcs, which are otherwise `0.000`, without changing `spef_sta`'s timing values. Omitted or `false` (the default) leaves the generated Tcl and the SDF as before. See "SDF export" above. Take it out together with `post_route_spef` when [resuming past a killed pass](#skipping-the-post_route_spef-pass-on-resume-issue-11401). |
| `post_route_sdf_time_unit` | `"1ps"` \| `"1ns"` \| `"1us"` \| omitted | Additive (issue #8332). **Requires `post_route_sdf: true`** (exit 1 otherwise, and for any other value). Rewrites the written SDF exactly into this unit and adds `spef_sta.sdf_time_unit`, `sdf_converted_from` and `sdf_content_hash`. Omitted (the default) leaves the SDF in the Liberty `time_unit` and the report unchanged. See "SDF time unit" above. Take it out together with `post_route_spef` when [resuming past a killed pass](#skipping-the-post_route_spef-pass-on-resume-issue-11401). |
| `outputs` | object \| omitted | Additive field (issue #4231), mirroring `klt synthesize`'s `outputs.dir`. `{"dir": "<path>"}` replaces `.klt/place-and-route/` as the directory every artifact (DEF/GDS/Verilog/SPEF, Tcl, ODB, metrics) is written to; relative paths resolve against the request file's directory. Multi-corner requests write `<dir>/<corner>/` and `corner_runs[].output_dir` names it. Response paths are produced from this directory, so they name the committed location and `portable_paths` rewrites them as usual. Unknown keys and a non-string/empty `dir` are rejected, as is a `dir` that already exists and is non-empty (prior evidence is retained); an existing empty directory is accepted. The output-dir lock is held on this directory. `--check --rerun` reuses the directory in place (overwriting its own artifacts), so the non-empty refusal does not apply to a re-run. Not supported with `--backend batch` (rejected with an error). Omitting `outputs` leaves behaviour and JSON unchanged. |
| `output_dbu_um` | number \| omitted | Additive field (issue #4482; default changed in issue #11211). The dbu (um) the merged `gds_path` is written at. Default unset: the family's **required stream dbu** when it declares one -- `0.001` for gf180mcu, whose native DRC runset marks any other dbu with a whole-cell `DBU` violation; `0.00025` for asap7 (issue #12081), whose packaged FinFET extraction deck refuses its tech LEF's `0.001` with `finfet_dbu_mismatch` -- and otherwise the tech LEF's `DATABASE MICRONS` dbu (sky130: byte-identical to before). The DEF is still read and every repair pass still runs at the tech LEF's own dbu; only the finished stream is rescaled, just before it is written, the same way `klt gen` and `klt gen-compose` write it. **Library geometry** is preserved only where the written dbu can hold it; when a finer written dbu recovers cells the LEF grid rounded, the repair passes run on them at that dbu, and `gds_view_rounding` reports what stays rounded (issue #12174, [Library geometry finer than the LEF grid](#defgds-merge)). A positive value (um) overrides that default: finer than the native dbu (`0.001` → `0.00025`, the asap7 default since #12081 -- before it, the request that made the packaged ASAP7 deck accept a route stream) is a lossless integer refinement, refused with a `PlaceAndRouteError` naming the cell and the coordinate or size, and no GDS written, when a scaled value would leave the signed 32-bit coordinate range or a single scaled shape (or path centerline) would be wider or taller than `2147483647` dbu; coarser (`0.001` from gf180mcu's native `0.0005`) is an exact rescale, accepted only when every stored value is a whole multiple of the ratio -- otherwise a `PlaceAndRouteError` names the cell, layer and offending coordinate and writes no GDS. This is also how to keep a gf180mcu stream at `0.0005`: request it explicitly. A ratio that is non-integer at stream precision or outside KLayout's database-unit range raises `PlaceAndRouteError` before any repair pass runs. Not a positive number → `PlaceAndRouteError`. The effective dbu is reported as `gds_dbu_um`. No `schema_version` bump. |
| `via_pad_max_placements` | integer \| `null` \| omitted | Additive field (issue #11779). Positive; default `100000`. The top-level via placement bound of the ASAP7 `via_pad_trim` pass, ignored on other PDK families. Above it the trim and M1 repairs are skipped and `tip_check` still runs; raising it runs them, at the cost in [ASAP7 via-pad trim on large blocks](#asap7-via-pad-trim-on-large-blocks-via_pad_max_placements-issue-11779). `null` is the same as omitting it; any other value that is not a positive integer → `PlaceAndRouteError`. No `schema_version` bump. |
| `portable_paths` | boolean \| omitted | Additive field (issue #3820). Default `false`: the response is byte-identical to before this field existed (absolute paths, which `klt extract --def-pins` and `klt signoff` chain on). `true` rewrites every absolute host path in the response — `def_path`, `unrouted_def_path`, `gds_path`, `verilog_path`, `stages[].def_path`, `power.placed.def_path`, `spef_sta.*_path`, `layer_map.path`, and paths embedded in messages — so it can be committed as evidence and passes `klt env-provenance lint-envelope`: inside the repo → `{"path": "<repo-relative>", "scope": "repo"}`; outside it (or no git root) → `{"path": null, "scope": "external"}`; under the PDK root → a `"$PDK_ROOT/<relative>"` string. Fields that are `null` stay `null`. An `external` path cannot be chained into `--def-pins`; keep `output_dir` inside the repo if you need both. No `schema_version` bump. |

### Library cell exclusions

To keep OpenROAD from selecting a standard cell during placement, CTS or routing,
pass its name or a glob in `library.dont_use`. For example,
`{"library": {"dont_use": ["sky130_fd_sc_hd__a21oi_*"]}}` excludes that family.
The same list can be passed to `klt synthesize` as `constraints.dont_use`.
Supply it in each request to apply it to both tools.
Hold repair can use `__dly*` cells on both gf180mcu track variants and
`dlygate*`, `dlymetal*` and `clkdlybuf*` on `sky130_fd_sc_hd` by default.
Synthesis reserves these delay cells for PnR timing. See the
[synthesis exclusions](synthesize.md#abc-constraints-delay-target-and-cell-exclusions).

Patterns match case-sensitively and can contain letters, digits, underscores,
periods, hyphens, and the glob characters `*`, `?`, `[`, `]`, and `!`.
When klt can read cell names from the resolved standard-cell Liberty, each
requested pattern must match a cell. Patterns covering the active CTS buffer or
antenna diode are rejected. An explicit `library.antenna_diode: null` disables
the diode check.

Every post-floorplan stage applies the built-in library patterns first, then the
requested patterns, keeping the first occurrence of each. For the
[ASAP7 library names](#asap7-hold-buffers-are-for-hold-repair-only-issue-11927),
a pattern containing `[...]`, `?` or `**` is matched against the loaded Liberty
cells before being applied. For other libraries each pattern is passed to
`set_dont_use` as written, and OpenROAD's own matcher does not support `[...]`
classes, so a pattern such as `inv_[12]` excludes nothing there.
With this field set, the response records the original deduplicated list in
`cell_exclusions.requested`, the built-ins in `library_defaults`, the pattern
order in `effective`, and
whether the zero-match check actually ran in `cell_exclusions.validated`
(issue #7388): `true` when each requested pattern was matched against the
resolved Liberty's own cell names, `null` when that cell list could not be
established and the check was skipped — never passing off an unchecked list as
a checked one, the same disclosure `klt synthesize`'s always-present
`cell_exclusions` makes. Unlike synthesize's block, this one is present only
when `library.dont_use` is supplied (omitted otherwise); that presence
divergence is deliberate and recorded in
[`docs/json-contract.md`](../json-contract.md).
Existing instances in the input netlist can still appear in the output.

#### ASAP7 hold buffers are for hold repair only (issue #11927)

For `asap7sc7p5t_rvt`, `asap7sc7p5t_28_R` and `asap7sc7p5t_28` the built-in
list is `HB*xp*_ASAP7*`, the dedicated delay cells (`HB1xp67` to `HB4xp67` in
the RVT library). No request field is needed. Unlike every other exclusion, it
is lifted while hold is repaired:

| Step | `HB*` cells |
|---|---|
| `global_placement`, `repair_design`, `clock_tree_synthesis`, setup repair | excluded (see `library.cts_buffer` below) |
| Hold repair in `place` and `cts` | allowed |
| `route`, and both `--eco` sessions | excluded |

A bare `repair_timing` repairs setup and then hold, so for these libraries the
stage scripts run the two phases as separate calls, with the same margin flags:

```tcl
# When the stage opens
set_dont_use {HB*xp*_ASAP7*}
repair_timing -setup
unset_dont_use {HB*xp*_ASAP7*}
repair_timing -hold
set_dont_use {HB*xp*_ASAP7*}
```

`cts` lifts it the same way around its following `repair_timing -hold`. A run
with no clock, or with `resizer_repair: false`, repairs no timing, so nothing is
lifted there.

- **`library.cts_buffer` overrides the default.** Clock-tree synthesis uses
  the buffer you name even though it is excluded, so
  `"cts_buffer": "HB4xp67_ASAP7_75t_R"` puts that cell on the clock tree. The
  request is accepted and `effective` still lists the default. If your own
  `library.dont_use` covers the buffer, the request is rejected.
- **Your patterns stay in force.** `library.dont_use` is applied again inside
  the lift, so `["HB*"]` or `["HB1xp67_ASAP7_75t_R"]` keeps those cells out of
  hold repair too. Listing the default's own pattern, `HB*xp*_ASAP7*`, turns
  the lift off and the scripts keep the bare `repair_timing`.
- **`--eco`** runs no automatic repair. An edit that names an `HB*` cell is
  still applied.
- **`klt synthesize`** has no such default. List the pattern in
  `constraints.dont_use` to keep these cells out of technology mapping.

In `cell_exclusions`, the default appears in `library_defaults` and
`effective`, and `lifted_for_hold_repair` (present for these three libraries
only) lists the lifted defaults that match at least one Liberty cell your
patterns do not. It is `[]` when there is no such cell. If klt cannot establish
the Liberty cell list, the field is `[]` only when one of your patterns, made of
literal text and `*`, covers the whole default, as with `["HB*"]` or
`["HB*xp*"]`. Otherwise it is `null`, including for a `?` or `[...]` pattern
that does cover it. A cell matching one of your patterns stays excluded even
when a default listed there also matches it. The field describes the library's
policy, so it reads the same on a run that repairs no timing.

The field compares klt's pattern lists with cell names only. It does not read
the Liberty's own `dont_use` attribute: a cell the library marks
`dont_use : true` stays unavailable to the resizer even when the default that
matches it is listed.

For ASAP7 RVT, [`lvs.md`](lvs.md#keeping-the-lvs-limited-masters-out-of-a-routed-block-issue-8080)
derives the list from the LVS known-limitation table, so a block avoids the
masters whose drawn layout cannot compare against the library CDL. The same
array goes into `constraints.dont_use` for synthesis and `library.dont_use`
here, and the worked example records a routed block that reaches `klt lvs`
`status: match` with it.

### Protecting instances and nets (`dont_touch`, issue #11745)

Some netlist structures matter for their *form* and not only their function: a
chain of delay cells, a hand-placed synchronizer, a glitch-free clock or delay
multiplexer. Timing repair may resize, buffer, replace or remove them, and a
logical equivalence check does not see the difference. `library.dont_use` does
not help: it limits which cells may be inserted. `dont_touch` keeps the listed
objects as they are:

```json
{
  "dont_touch": {
    "instances": ["u_delay/d0", "u_delay/d1", "sel_reg[3]"],
    "nets": ["tap[2]"]
  }
}
```

**Names** are those of the linked netlist, matched exactly: `*`, `?`, `[` and
`]` are ordinary characters, so no pattern selects anything. A bus bit is
`data[3]`; an escaped identifier is written without its leading backslash and
trailing space; an instance inside a module hierarchy is `child/instance`.
OpenDB keeps some of these names escaped (`reg\[3\]`), and either spelling is
accepted. When two objects share an unescaped spelling (a real hierarchical
path and an escaped identifier containing `/`, say), the database's own
spelling wins; if the name is not one and still matches both, the run fails.
A net fed by an input or `inout` port is looked up by the name the link gave it
(`bus[0]`, say), even though the DEF and `verilog_path` call it by the port's
name; see [input-port net names](#as-built-netlist-verilog_path-issue-996).

**A name that does not exist fails the run**, during `floorplan`, with one
error naming every unresolved entry. `instances` and `nets` are looked up
separately, so a net listed as an instance (or the reverse) is unresolved.
OpenROAD's own `set_dont_touch` only warns about an unknown name, which is why
`klt` does not use it.

**When it applies.** The flow resolves the names and sets the OpenDB
do-not-touch flags immediately after `link_design`, before tap-cell insertion
can clean up instances with tap or endcap name prefixes. Stage checkpoints
carry those flags into `place`, `cts` and `route`. During `global_connect`,
the flow temporarily lifts instance flags to wire their supply pins. If a
global connection rule targets a protected net, the run fails with the rail's
name. This applies to both an explicit power grid and the route-stage row-rail
fallback. Remove the named rail from `dont_touch.nets` to allow supply wiring.
Protected instances are still placed, moved by legalization and routed. The
response echoes the lists with repeats removed as `applied.dont_touch`.

**What protection can stop.** The engine does not work around a protected
object: a step that would have to change one fails the run. Its error names
the object, and `klt` adds a clause pointing here. Reproduced on OpenROAD
`26Q3-1510-g6cb3f2b704` with sky130A:

| Protected | Failing stage | Engine error |
|---|---|---|
| an instance targeted by tap-cell cleanup | `floorplan` (`tapcell`) | `ODB-0362` |
| a load on a net that needs buffering (high fanout) | `place` (`repair_design`) | `RSZ-3006`, after `ODB-1211` names the load pin |
| a flip-flop, or any instance, clocked by a tree `cts` builds | `cts` | `ODB-0370` |
| a clock net `cts` builds a tree on | `cts` | `ODB-0372` |
| a net with an antenna violation | `route` (`repair_antennas`) | `ODB-0373` |

The `cts` rows matter for synchronizers: clock-tree synthesis moves each
register's clock pin onto a leaf buffer's net, so a protected flip-flop cannot
be taken through `cts` alongside other registers. Protect the data nets
between the stages instead (that keeps the connection, not the cell masters),
stop at `target_stage: "place"`, or leave the flip-flops unprotected. For
`ODB-0373`, protect the instances instead of the net, or set
`max_antenna_repair_iterations: 0` and check the antenna count yourself.

### Unknown request keys are errors (issue #4230)

An unrecognised **top-level** request key is rejected with an error naming it
and the request file (exit 1, nothing written), instead of being dropped in
silence — a misspelt `post_route_spef` can no longer pass for a deliberate
default. Recognised keys: `schema`, `engine`, `netlist`, `hdl_toplevel`, `pdk`,
`floorplan`, `io`, `macros`, `power`, `constraints`, `seed`, `target_stage`,
`route_critical_nets_percentage`, `placement_density`, `timing_driven_placement`, `resizer_repair`, `route_congestion_iterations`, `route_allow_congestion`, `fail_on_skipped_lef_rule`, `route_layer_adjustments`, `route_clock_layers`, `route_pin_access`, `route_detailed_iterations`, `route_disable_via_gen`, `max_antenna_repair_iterations`, `antenna_repair_ratio_margin`, `library`,
`post_route_spef`, `post_route_spef_engine`, `post_route_spef_rules`, `post_route_sdf`, `post_route_sdf_time_unit`, `post_route_sdf_preset_clear_arcs`, `portable_paths`, `output_dbu_um`, `via_pad_max_placements`, `backend`, `batch`, `outputs`,
`instance_groups`, `macro_views`, `utilization_search`, `dont_touch`; the `_comment` annotation is also accepted (its contents are never read). The same
check applies to `--check` and `pdk.rebuild_corners`. Nested objects (`pdk`,
`floorplan`, …) are not yet checked for unknown keys.

### Global routing layers

To apply the sky130hd platform’s 20% capacity reduction and route clock nets on
`met3` through `met5`, include these top-level fields in the request.

```json
{
  "route_layer_adjustments": {"met1-met5": 0.2},
  "route_clock_layers": "met3-met5"
}
```

The route stage issues these commands before its first `global_route` call.

```tcl
set_routing_layers -signal met1-met5 -clock met3-met5
set_global_routing_layer_adjustment met1-met5 0.2
```

Both settings are optional. Omitting the clock range leaves clock routing to
OpenROAD’s default. Omitting the adjustment map or supplying `{}` emits no
adjustments. To set different reductions on different layers, use disjoint
entries such as `{"met1": 0.25, "met3-met5": 0.1}`. Each value must be a finite
JSON number from `0` (no reduction) through `1` (100% reduction), inclusive.
The fraction applies to the routing capacity the global router assumes.
[OpenROAD global routing documentation](https://openroad.readthedocs.io/en/latest/src/grt/README.html#set-global-routing-layer-adjustment)

Layer names are case-sensitive. Use ASCII letters, digits, underscores or dots,
with a letter, digit or underscore first. A dash separates the lower and upper
endpoints, in bottom-to-top stack order. Overlapping adjustment ranges are a
request error, including ranges that share an endpoint.

GF180 and custom libraries use the selected technology LEF’s `TYPE ROUTING`
layers in declaration order. For example,
`Metal5` is valid on `gf180mcuC` and `gf180mcuD`. The stacks on `gf180mcuA`
and `gf180mcuB` end at `Metal3` and `Metal4`, respectively. Other known cell
libraries use their built-in routing stacks.

Batch submission checks syntax, numeric bounds and available stacks before
upload. If the submitter lacks a GF180 technology LEF, it can still check
the standard cell library’s stack when `--pdk` selects an A–D variant.
When only the worker can determine the stack, it performs the layer check
before starting OpenROAD. A missing or unreadable routing stack on the
execution host is a request error when either setting needs it.

### IO pin layers must be inside the signal-routing range (#2473)

`io.layer_h`/`io.layer_v` are rejected at **request time** — before any
OpenROAD stage runs — when they name a layer that is part of the
`cell_library`'s own routing stack but sits **outside** the signal-routing
range this command opens with `set_routing_layers -signal` (see "Routing
layers" / `_ROUTING_LAYER_RANGE`):

| `cell_library` | Signal range | Usable `io.layer_*` | Rejected |
|---|---|---|---|
| `sky130_fd_sc_hd` | `met1-met5` | `met1`…`met5` | `li1` |
| `gf180mcu_fd_sc_mcu9t5v0` / `…mcu7t5v0` | `Metal2-Metal5` | `Metal2`…`Metal5` | `Metal1` |
| `sg13g2_stdcell` | `Metal2-TopMetal2` | `Metal2`…`TopMetal2` | `Metal1` |

Each rejected layer is a real routing layer the *library's own cells pin out
on* — which is exactly why it is reserved for pin access rather than opened
up to free signal routing. A top-level pin placed there is only
*geometrically* placed: OpenROAD writes the DEF `PINS` port rectangle to
that layer's LEF `PIN`/`LEFPIN` purpose (for sky130's `li1`, GDS `67/16` via
open_pdks' own `li1 LEFPIN,PIN 67 16` layer-map row — **not** the `67/20`
`NET` row an extraction deck reads as li1 conductor) and reaches the cell pin
from *above* through `mcon`, leaving no conductor of that layer under the
port. The run still succeeds, the merged GDS is DRC-clean, and `klt lvs`
still reports `"match"` — but `klt extract` promotes no top-level pin for
that port, because its pin-name text on `67/5` sits over nothing the
connectivity graph reads. The reported case (#2473) reached `pin_count: 2`
for a DEF declaring 48 pins, with no error anywhere in the chain.

The check is deliberately narrow:

- A layer name the library's routing stack does not declare at all (a typo, a
  layer from another PDK) is **not** rejected here — OpenROAD's own error for
  an unknown layer is already loud and specific.
- A `cell_library` absent from this module's routing-stack/range reference
  tables skips the check entirely, so an unverified library behaves exactly
  as it did before this validation existed.

For a layout that *already* exists in this state, `klt extract --def-pins`
reports it as an `error`-severity `def_pin_promotion` finding naming the
offending layer/datatype — see
[`docs/cli/extract.md`](extract.md)'s "DEF-derived declared pins" section.

### Standard-cell pin access below the signal range (#10010)

`library.route_layers` can start the signal range above the layer the cells
pin out on. One layer is each platform's default -- `met1`-`met5` over
`li1` pins for `sky130_fd_sc_hd`, `Metal2`-… over `Metal1` for gf180mcu and
sg13g2, `M2`-`M7` for ASAP7 -- and is never flagged. A range that starts
**two or more** layers above a signal pin's highest shape requires the
router to stack vias to reach the range from that pin. Global-route guides
can miss such pins. On the ~124k-instance sky130hd block in #10008,
`detailed_route` reported 59 `DRT-0218` errors (“Guide is not connected
to design for net”) under `met2`-`met5`. The narrowed range may have
contributed to that failure. Both smaller probes below routed successfully.

Before the first OpenROAD stage runs, `klt place-and-route` reads the
resolved cell LEF when `target_stage` is `route`. It checks signal pins
(`USE` other than `POWER`, `GROUND` or `NC`) across all their `PORT` blocks.
It uses `RECT` and `POLYGON` shapes, including masked shapes. It skips a pin
if it cannot read every `PORT` block or classify every shape on a known layer.

| Pin shapes under range `met2`-`met5` (`sky130_fd_sc_hd`) | Verdict |
|---|---|
| `li1` only (e.g. `sky130_fd_sc_hd__buf_1`'s `A`/`X`) | **at risk** -- `met1`, the only layer between the pin and the range, is closed |
| `met1` only | reachable -- one layer below the range, the default pin-access arrangement |
| `li1` **and** `met2` (a multilayer pin) | reachable -- a shape inside the range |
| `li1` or `met1`, `USE POWER`/`GROUND` (the `VPWR`/`VGND` rails) | not a signal pin -- the PDN reaches it |
| a layer the routing stack does not declare | no opinion -- OpenROAD's own diagnostics apply |
| no parsed shapes, or a `PATH` or `VIA` alongside a `li1` rectangle | no opinion for this pin |

When any cell has an at-risk pin the run **warns** and proceeds -- it is
never refused, because the engine can still route such pins (below) and the
LEF shows only where the shapes are:

```
klt place-and-route: warning: standard-cell pin access at risk (issue
#10010): signal routing range met2-met5 for cell_library 'sky130_fd_sc_hd'
excludes met1. Affected cells (417) have signal pins confined to li1
(e.g. sky130_fd_sc_hd__a2bb2o_1 A1_N). Reaching those pins requires stacking
vias through excluded routing layers. If global-route guides miss those pins,
the narrowed range may contribute to DRT-0218 during detailed_route (guide
is not connected to design for net). Widen the range, e.g.
request.library.route_layers {"low": "met1", "high": "met5"}
```

The string is written to **stderr before any stage runs**, so it is visible
even when `detailed_route` later aborts and no report is assembled; it is
repeated in the response's `warnings` array; and when the `route` stage
does fail with `DRT-0218`, the same diagnosis is appended to
`error.message` as a `-- possible DRT-0218 cause, flagged at pre-flight: …`
clause. That clause is the form a `--format json` caller receives on
failure (the stderr line is deferred and dropped in favour of the error
envelope, issue #6935), and it is attached only when **both** pieces of
evidence are present -- an at-risk pin shape alone does not prove a net
fails, and `DRT-0218` has other causes.

The warning keeps `library.route_layers.high`. To choose `low`, it finds
each affected pin's highest shape. It takes the lowest of those layers
and moves up one layer. This is the narrowest adjustment that leaves
every affected pin within one via of the range. For example, with a
`li1`-only pin and a separate `met1`-only pin below `met3`-`met4`, the
suggested range is `met1`-`met4`. The generated Tcl applies that range with
`set_routing_layers -signal`, and OpenROAD handles via stacking. The top-level
`io.layer_h`/`io.layer_v` check above (#2473) is independent and
unchanged -- widening the range can only make an `io` layer legal.

**Characterization** (OpenROAD `26Q3-1510-g6cb3f2b704`, sky130A
`f6eeac7dad08`, `sky130_fd_sc_hd`, `set_routing_layers -signal` as shown):

| Probe | Range | `detailed_route` | Wire on `li1`/`met1` | Up-vias from `li1`/`met1` | `EST-0026 Missing route to pin` |
|---|---|---|---|---|---|
| 18 cells, 38 % util. | `met2-met5` | 0 violations, 20/20 nets | 0 / 0 um | 37 / 37 | 3 |
| 18 cells, 38 % util. | `met1-met5` (default) | 0 violations, 20/20 nets | 0 / 0 um | 37 / 37 | 0 |
| 1,056 cells, 70 % util. | `met2-met5` | 0 violations, 1,058/1,058 nets (557 → 0 in 5 iterations) | 0 / 0 um | 2,160 / 2,160 | 175 |

`DRT-0218` does **not** reproduce on these small probes: the router
reaches `li1` pins by stacking `mcon` + `via` through `met1` with zero
wire on it, as in the default-range control. Under the narrowed range,
`estimate_parasitics -global_routing` reported missing guide connections
to inverter and buffer outputs (`EST-0026`). The default-range control
recorded none. These measurements leave the cause of the large-block abort open.
On the real library LEF the pre-flight flags 417 of 437 macros under
`met2`-`met5` (1,707 signal pins sit on `li1`, 56 on `met1`) and none under
the default; `gf180mcu_fd_sc_mcu9t5v0` behaves the same way (215 cells
under `Metal3`-`Metal5`, none under its `Metal2`-`Metal5` default).

### Signal range below the platform minimum (#10008)

Each platform's default signal range starts one layer above the bottom of its
routing stack: `met1` for `sky130_fd_sc_hd`, `Metal2` for gf180mcu, sg13g2 and
sg13cmos5l, and `M2` for ASAP7. The layer below is left to cell pins and pin access. A
`library.route_layers` range that includes a layer below that minimum is
accepted and applied as requested, with a warning:

```
klt place-and-route: warning: signal routing below the platform minimum
(issue #10008): effective range li1-met5 for cell_library 'sky130_fd_sc_hd'
includes li1, below the platform minimum met1. The router may draw signal
wires on li1, which the platform's default range leaves to cell pins and pin
access. To keep signals on met1 and above, set request.library.route_layers
{"low": "met1", "high": "met5"}
```

The warning is written to stderr before the first stage runs, for every
`target_stage`, and repeated in the response's `warnings` array. The suggested
range keeps your `high`, or uses the platform's top layer when your whole range
is below the minimum. A range at or above the minimum adds nothing. Neither
does a library with no built-in layer table, nor a range that names a layer
the table does not have.

OpenROAD does route on the lower layer. A 12-stage sky130hd probe with
`library.route_layers` as shown gave these results:

| OpenROAD | Range | `Min routing layer` | `li1` global-route resources | Final `li1` wire |
|---|---|---|---|---|
| `26Q3-1278-g4421880472` | `met1`-`met5` | `met1` | 0 | 0 um |
| `26Q3-1278-g4421880472` | `li1`-`met5` | `li1` | 2,737 | 6 um |
| `26Q3-2056-g41a28926b9` | `met1`-`met5` | `met1` | 0 | 0 um |
| `26Q3-2056-g41a28926b9` | `li1`-`met5` | `li1` | 2,721 | 6 um |

A transcript that reports `Min routing layer: met1` after a request for `li1`
therefore points to something outside the request, such as a flow hook, that
changed the range.

### Detailed-route pin-access controls (`route_pin_access`, issue #10349)

OpenROAD's `detailed_route` takes five pin-access arguments. An optional
top-level object passes them through; nothing else in the route stage changes.

```json
{
  "route_pin_access": {
    "via_access_layer": "M1",
    "via_in_pin_bottom_layer": "M1",
    "via_in_pin_top_layer": "M2",
    "min_access_points": 3,
    "no_pin_access": false
  }
}
```

| Key | Type | `detailed_route` argument | What it does |
|---|---|---|---|
| `via_access_layer` | routing-layer name | `-via_access_layer` | Access points of standard-cell pins on this routing layer and every routing layer below it become via-only: each needs an up-via and none gets planar access (`pa/FlexPA_acc_point.cpp`). The same bound feeds the global-route guide processing: no GCell-to-GCell adjacency is added between two non-pin GCells on a layer at or below it (`io/GuideProcessor.cpp`). |
| `via_in_pin_bottom_layer` | routing-layer name | `-via_in_pin_bottom_layer` | With `via_in_pin_top_layer`, the inclusive range of routing layers on which OpenROAD applies its via-in-pin enclosure check (`FlexPA::filterViaAccess`). The range restricts candidates: a via is discarded when its enclosure on the pin's layer extends past the pin's own shape (on `M1`, a 9 nm lateral overhang is enough). For an access point within three layer widths of the cell's left or right edge, only the overhang in x counts. Standard-cell pins also get no planar access on these layers. Outside the range, the check still applies to enclosure-optimized (`EncOpt`) candidates. |
| `via_in_pin_top_layer` | routing-layer name | `-via_in_pin_top_layer` | The top of that range. Both bounds are required together: OpenROAD leaves an ungiven bound at its own default, which makes a lone bottom layer an unbounded range and a lone top layer an empty one. |
| `min_access_points` | integer `1..2147483647` | `-min_access_points` | A search target: the number of mutually non-overlapping access points pin access looks for on each standard-cell and macro pin (`FlexPA::EnoughSparsePoints`). It is not a guaranteed minimum. The search stops once the target is met; if the candidates run out first, OpenROAD keeps the points it found and logs the shortfall only at debug level. `DRT-0073` fails the run only for a terminal with no access point, so a successful route can have fewer than requested (for example, two when four were requested). OpenROAD's default is `3` when omitted. Its Tcl wrapper requires a positive integer, and the C++ argument is a signed 32-bit integer. |
| `no_pin_access` | boolean | `-no_pin_access` | Bare switch. `true` adds `-no_pin_access`, so the call runs no pin access; `false` or omitted adds nothing. |

Every key is optional and `null` means not set. The initial `detailed_route`
pass and each antenna-repair reroute pass get the same arguments, appended
after the seed so the report paths keep their positions:

```tcl
detailed_route -output_drc <output_dir>/<top>_route_pass_0_drc.rpt -output_maze <output_dir>/<top>_route_pass_0_maze.log -or_seed <seed> -via_access_layer M1 -via_in_pin_bottom_layer M1 -via_in_pin_top_layer M2 -min_access_points 3
```

An omitted object emits the Tcl this command emitted before the field existed.

**Errors, before OpenROAD runs.** Each is a `PlaceAndRouteError` naming
`request.route_pin_access`. For `--backend batch` the submitter raises it
before any upload, except a layer check for a library with no built-in
routing stack whose tech LEF the submitter cannot read: the worker raises
that one before starting OpenROAD, as for `route_clock_layers`.

- The value is not a JSON object, or has an unknown key.
- A layer is not a single layer name (a range such as `"M1-M3"` is not
  accepted) or is not a routing layer of the library's stack; the error lists
  the stack. OpenROAD itself only warns (`DRT-0606`, `DRT-0607`, `DRT-0609`)
  about a layer it cannot find and routes as if the option were omitted,
  which a request that steers pin access must not do silently.
- One via-in-pin bound is given without the other, or the range is reversed.
- `min_access_points` is outside the integer range `1..2147483647`, or
  `no_pin_access` is not a boolean.

**`no_pin_access` in this flow.** OpenROAD-flow-scripts' own flow runs a
standalone `pin_access` before `global_route` and then passes `-no_pin_access`
to `detailed_route`. This command runs no standalone `pin_access`, so
`no_pin_access: true` asks detailed routing for a design with no access
points. Measured 2026-12-22 (OpenROAD `26Q3-1510-g6cb3f2b704`, sky130A, the
12-stage feedback fixture): the route stage fails with `[ERROR DRT-0218]
Guide is not connected to design for net clk`. Leave it `false` unless a
later flow adds its own `pin_access` step.

**What the controls cannot promise.** They steer OpenROAD's pin access, which
judges a candidate landing against the tech LEF alone. The packaged DRC deck
grades the exported GDS, and nothing in the route stage checks a landing
against that deck. Packaged-deck clearance therefore still depends on the
exported geometry: grade `gds_path` with `klt drc` exactly as without these
options.

**One source of `via_pad_trim` residuals: a cut-flush landing.**
`via_pad_trim.m1_v1_enclosures_remaining` counts the eligible landings still
short after repair -- top-level placements of a `VIA_*` master whose one
rectangular V1 cut sits in one rectangular M1 pad -- and does not say why each
stayed short (see [ASAP7: deck violations that remain after a successful
route](#asap7-deck-violations-that-remain-after-a-successful-route-issue-9122)).
One documented source is a landing the router's own pin access chose,
[reported in #10349](https://github.com/2AMLogic/klayout-tools/issues/10349)
on a standard-cell block in `asap7sc7p5t_rvt` (klayout-tools 0.10.0, OpenROAD
`26Q3-1510-g6cb3f2b704`) and not re-measured here:

- After the merge's `via_pad_trim` (`m1_v1_enclosures_repaired` 6,857,
  `remaining` 266), the packaged deck reported `V1.M1.EN.1` 266, `M1.S.4`
  105, `M1.S.3` 34 and `M1.S.2` 1 on the merged GDS. 102 of the `V1.M1.EN.1`
  markers are cuts abutted by an `M1.S.4` marker.
- Cell M1 pin bars are 18 nm wide. The site grid is 54 nm and the M1 track
  pitch 36 nm, so a bar's edge, not its centre, sits on a track. The on-track
  V1 cut (18 × 18 nm) lands flush with one bar edge, and the `VIA12` M1 pad
  the merge draws (`VIA_VIA12`) protrudes 9 nm past the bar. The next net's
  M1 is 31 nm away: 31 - 9 = 22 nm is the `M1.S.4` marker.
- On the open side the pad's 2 nm wings leave no complete 5 nm side, and the
  flush side has 0 nm, so the cut fails `V1.M1.EN.1` too.
- Pin access accepts that pad against the tech LEF, whose M1 `SPACING 0.018`
  is met; the deck's length-conditioned `M1.S.2`-`M1.S.5` want 25-31 nm
  against the pad's 22 nm edge. The pad cannot grow toward the neighbour
  (17 nm left against 31 nm), so `via_pad_trim` leaves it.

The reporter's synthetic reproducer -- only the site's M1, V1 and M2 boxes,
graded with the packaged deck and reproduced by the Curator on KLayout
0.30.12 -- shows that a legal landing exists on the same pin one M2 pitch
(36 nm) along the bar:

| Variant | Pad (nm) | `V1.M1.EN.1` | Spacing |
|---|---|---|---|
| committed landing | 18 × 22, flush west | flagged | `M1.S.4` (22 nm) |
| wider east/west in place | 28 × 22 | clear | `M1.S.4` (17 nm) |
| 5 nm north/south in place | 18 × 28 | clear | `M1.S.5` (22 nm) |
| moved +36 nm north along the bar | 18 × 28 | clear | none |
| moved +36 nm, LEF pad + 2 nm west | 20 × 22 | clear | none |
| moved +36 nm | 28 × 22 | clear | none |

The router did not pick that landing because nothing tells it to. **A staged
tech LEF is not a substitute.** The reporter's measurements, same seed and
request:

| Tech-LEF edit (scratch) | Outcome |
|---|---|
| `VIA12` M1 rect `-0.014 -0.011 0.014 0.011` | detailed routing does not converge (25 violations at iteration 16; the unedited flow converges in 7) |
| same pad + `LAYER M1 SPACING 0.031` | route stage fails: `[ERROR DRT-0073] No access point` for 35 pins of 11 masters (`AND2x2/A`, `OR3x1/C`, `XOR2xp5/B`, `DFFHQNx1/D`, ...) |
| `LAYER M1 SPACING 0.031`, pad unchanged | pin access passes; detailed routing does not converge (767 violations at iteration 17) |
| `VIA12` M1 rect `-0.009 -0.014 0.009 0.014` (5 nm north/south, still flush) | routes and converges; deck: `V1.M1.EN.1` 266 -> **0**, but `M1.S.6` 0 -> 1,464, `M1.S.5` 0 -> 149, `M1.S.2` 1 -> 166 (`M1.S.4` 105 -> 4): 406 -> 1,819 |

An access point is validated against its own instance; the route worker then
measures the placed neighbourhood (adjacent cells, followpin rails) at the
same spacing and is left with violations no access point can remove. No value
of the five controls was shown to remove that block's 266 residuals, and none
was evaluated against it for this change. Deck-aware access-point selection
and targeted rerouting remain future work. A cut-flush landing can also
shorten a library flange edge beside a neighbouring pin, or leave its pad
facing an arm of its own pin. The resulting `M1.S.2`/`M1.S.4` markers can
survive even when the enclosure is repaired. See the pin-flange tip class in
[ASAP7: deck violations that remain after a successful route](#asap7-deck-violations-that-remain-after-a-successful-route-issue-9122).

**Verification of the spellings** (OpenROAD `26Q3-1510-g6cb3f2b704`, the
`openroad/orfs` image installed at the time, 2026-12-22): `help detailed_route`
lists all five arguments, and `src/drt/src/TritonRoute.tcl` at commit `6cb3f2b704`
parses them. OpenROAD-flow-scripts' own `gcd` ran the generated arguments on
`asap7` (`-via_access_layer M1 -via_in_pin_bottom_layer M1
-via_in_pin_top_layer M2 -min_access_points 3`), with pin access started and
completed in its log. A `klt place-and-route` route on `sky130_fd_sc_hd` with
`li1`, `li1`-`met1` and `1` reached `status: ok`, both passes carried the
flags and the log held no `DRT-0606`/`DRT-0607`/`DRT-0609` warning. The same
ORFS flow given `-via_access_layer bogus` printed `[WARNING DRT-0609] via
access layer bogus not found.` and routed on. The ASAP7 residual counts are
the reporter's.

### Bounding detailed-route iterations (`route_detailed_iterations`, `route_disable_via_gen`, issue #11677)

`detailed_route` ends when its violation count reaches 0 or its repair
iterations run out, and the engine's own table holds 64 of them after the
initial pass. On a design whose route plateaus, every `detailed_route` call
ran all 64, and each antenna-repair reroute ran them again: a gf180mcuC block
of about 1.2k cells spent more than two hours in one call and still ended
with about 29 Metal1 `Short` violations. Two optional top-level fields bound
the call instead, so a non-converging route returns a report of what remains:

```json
{
  "route_detailed_iterations": 4,
  "route_disable_via_gen": false
}
```

| Key | Type | `detailed_route` argument | What it does |
|---|---|---|---|
| `route_detailed_iterations` | integer `0..64` \| omitted | `-droute_end_iter` | The last repair iteration the router runs. Iteration 0 is the initial route and iterations 1..64 its optimization passes, so `4` is the initial pass plus four optimization iterations and `0` is the initial pass alone. A pass still ends early when its violations reach 0; the bound only shortens a route that would otherwise run on. Omitted emits no flag, which is the engine's own default: every pass. |
| `route_disable_via_gen` | boolean \| omitted | `-disable_via_gen` | Bare switch. `true` turns off on-the-fly via generation for the call, so the router uses only the tech LEF's via definitions; `false` or omitted adds nothing. |

Every `detailed_route` call the flow emits gets the same arguments, after
the seed and after any [pin-access flag](#detailed-route-pin-access-controls-route_pin_access-issue-10349):
the initial pass, each `max_antenna_repair_iterations` reroute, and the
`--eco` repair's route.

```tcl
detailed_route -output_drc <output_dir>/<top>_route_pass_0_drc.rpt -output_maze <output_dir>/<top>_route_pass_0_maze.log -or_seed <seed> -droute_end_iter 4 -disable_via_gen
```

With both fields omitted the Tcl is byte-identical to the one the command
emitted before they existed. The response's `applied` block echoes both
(`null` and `false` when omitted).

**Errors, before OpenROAD runs.** Each is a `PlaceAndRouteError` naming the
field. For `--backend batch` the submitter raises it before any upload, and
the two fields reach each worker's request document verbatim.

- `route_detailed_iterations` is not an integer (a boolean, a float such as
  `1.5`, a string) or is outside `0..64`. The engine's wrapper accepts `0`
  and rejects a negative or non-integer with `[ERROR STA-0574]`, but it
  clamps anything above 64 to 64 with `[WARNING DRT-0518]` rather than
  failing; the request range stops at 64 so a value is never silently clamped.
- `route_disable_via_gen` is not a boolean.

**What a bounded run reports.** The bound changes how long the router runs,
not what the report means. A route that still has violations at its last
iteration is `status: "ok"` with a nonzero `route_drc_violation_count` and
`congestion.detailed_route.converged: false` -- `drc_violations_per_iteration`
is the first `detailed_route` pass's series and `iteration_count` its length
-- exactly as an unbounded route that plateaued reports itself. It is not an
engine error. A run that would converge inside the bound converges as before.

Measured 2026-12-28 (OpenROAD `26Q3-1510-g6cb3f2b704`, sky130A, the 12-stage
feedback fixture in a 100 µm square, `max_antenna_repair_iterations: 0`;
wall clock for the floorplan-to-route run on this host):

| Request | `drc_violations_per_iteration` | `converged` | Whole run |
|---|---|---|---|
| both omitted | `[3, 0]` | `true` | 27 s |
| `route_detailed_iterations: 0` | `[3]` | `false`, `route_drc_violation_count: 3` | 14 s |
| `route_detailed_iterations: 2`, `route_disable_via_gen: true` | `[3, 0]` | `true` | 15 s |

The transcript of the bounded run holds one `DRT-0199` violation count and
no `DRT-0518`, `STA-0574` or `STA-0564`. The gf180mcuC block was not
reproduced here: whether a bound, a seed or a pin-access change yields a
clean route on that 7-track library remains open.

**Relation to the other bounds.** Three fields bound different things and
compose:

- `route_detailed_iterations` bounds the work inside one `detailed_route`
  call. It is the only one that shortens the router's own optimization.
- `max_antenna_repair_iterations` bounds how many
  `repair_antennas`/`detailed_route` pairs follow the initial route (default
  `1`; `0` none). Each reroute is a full `detailed_route` call under the same
  `route_detailed_iterations`, so a stage runs at most
  `(1 + max_antenna_repair_iterations) × (route_detailed_iterations + 1)`
  router iterations -- `65` per call when the bound is omitted.
- `stage_timeout_s` bounds the wall clock of a whole stage invocation. It is
  a backstop for a run that is still too long, not a way to learn what
  remains: an expired stage is a CLI error with partial logs, not a report,
  and it says nothing about the violations left behind.

**Engine semantics, read at the pinned commit.** `src/drt/src/TritonRoute.tcl`
(`6cb3f2b704`) checks `-droute_end_iter` with `sta::check_positive_integer`
(`string is integer` and `>= 0`), clamps a larger value to 64 with `DRT 518`,
and passes `-1` when the flag is absent, which leaves the engine's own
`END_ITERATION = 80` (`src/drt/src/drt-global.h`). `FlexDR::main`
(`src/drt/src/dr/FlexDR.cpp`) walks the 65-entry `strategy()` table under
`if (iter_ > END_ITERATION) break`: entry 0 is the initial route and entries
1..64 the optimization passes, so the default reaches the table's end and
`-droute_end_iter 64` is the same work. `-disable_via_gen` is parsed as a
flag with no value (`detailed_route -disable_via_gen true` is `STA-0564`).
Neither option detects a plateau: the engine has no "stop when the violation
count stalls" argument.

### `io.layer_h`/`io.layer_v` and downstream `klt extract`/`klt lvs` (#1385)

`io.layer_h`/`io.layer_v` are otherwise passed straight through to OpenROAD's
`place_pins -hor_layers`/`-ver_layers` (and to `set_wire_rc -layer`): beyond
the signal-routing-range check above (#2473) and "non-empty string", this
command does not validate them, and there is no cross-check here against
which GDS layers a
downstream `klt extract --deck <name>` run will actually scan for pin-name
text. Choosing a layer the target deck does not treat as a label layer (e.g.
sky130's own `metal_labels` covers `li1`–`met5`; see
[`decks/sky130.py`](../../src/klayout_tools/decks/sky130.py)) produces a
merged GDS with **zero** usable top-level pin labels for `klt extract`/`klt
lvs` to work with — this command does not currently warn about that
up front. `klt extract` itself now surfaces the failure once it actually
happens (a `warnings[]` entry naming the deck's label layers when zero
pin-name text is found anywhere in the merged layout, and a second,
cause-agnostic entry whenever zero top-level pins end up promoted for any
reason) — see [`docs/cli/extract.md`](extract.md)'s "DEF→GDS-merged (`klt
place-and-route`) layouts" section for the full writeup, including why
`--top-cell-pins` cannot fix a DEF-merged layout's promoted-pin set on its
own. Beyond the signal-routing-range rejection above, choose a layer known to
be within the target `--deck`'s own label-layer coverage (cross-check with
`klt layers` against the merged GDS after the fact if unsure).

## Response

> **Committing a report as evidence?** The default response carries
> absolute host paths (`odb_path`, `def_path`, `unrouted_def_path`,
> `gds_path`, `verilog_path`, `power.placed.def_path`, `layer_map.path`, ...) because
> `klt extract --def-pins` and `klt signoff` chain on those strings, so a
> committed default report fails `klt env-provenance lint-envelope`. Set
> `"portable_paths": true` in the request (issue #3820, see the
> [Request](#request) table) to get a host-independent report that passes
> the lint with an empty allow-list. The default stays absolute; there is
> no `schema_version` bump either way.

```json
{
  "schema_version": 1,
  "engine": "openroad",
  "engine_version": "26Q3-771-g7cfb2105c9",
  "hdl_toplevel": "gcd",
  "status": "ok",
  "stage_reached": "route",
  "clock_mode": "propagated",
  "seed": 1,
  "applied": {
    "placement_density": 0.6,
    "route_congestion_iterations": null,
    "route_allow_congestion": false,
    "route_detailed_iterations": null,
    "route_disable_via_gen": false,
    "antenna_repair_ratio_margin": 0,
    "signal_layers": "met1-met5"
  },
  "interconnect_corner": "nom",
  "die_area_um2": 8487.94,
  "core_area_um2": 7607.3,
  "utilization_pct": 44.6546,
  "wirelength_um": 9616.0,
  "worst_slack_ns": -2.18828,
  "total_negative_slack_ns": -82.8171,
  "timing_status": "constrained",
  "fmax_mhz": 304.11,
  "setup_violation_count": 3,
  "hold_violation_count": 1,
  "nominal_hold_slack_ns": 0.22011,
  "antenna_violation_count": 0,
  "antenna_violations": [],
  "antenna_violation_entry_count": 0,
  "antenna_report_path": "/abs/path/.klt/place-and-route/gcd_route_antenna.rpt",
  "route_drc_violation_count": 0,
  "worst_setup_slack_ns": -4.02163,
  "worst_hold_slack_ns": 0.08421,
  "max_transition_violation_count": 2,
  "max_capacitance_violation_count": 0,
  "max_transition_violation_count_vs_library": 2,
  "max_capacitance_violation_count_vs_library": 0,
  "corners": [
    { "name": "tt_025C_1v80", "setup_slack_ns": -2.18828, "hold_slack_ns": 0.42011, "total_negative_setup_slack_ns": -12.4103, "total_negative_hold_slack_ns": 0.0, "timing_status": "constrained", "max_transition_violation_count": 0, "max_capacitance_violation_count": 0, "max_transition_violation_count_vs_library": 0, "max_capacitance_violation_count_vs_library": 0 },
    { "name": "ss_100C_1v60", "setup_slack_ns": -4.02163, "hold_slack_ns": 0.51882, "total_negative_setup_slack_ns": -82.8171, "total_negative_hold_slack_ns": 0.0, "timing_status": "constrained", "max_transition_violation_count": 2, "max_capacitance_violation_count": 0, "max_transition_violation_count_vs_library": 2, "max_capacitance_violation_count_vs_library": 0 },
    { "name": "ff_n40C_1v95", "setup_slack_ns": -3.10442, "hold_slack_ns": 0.08421, "total_negative_setup_slack_ns": -35.2841, "total_negative_hold_slack_ns": 0.0, "timing_status": "constrained", "max_transition_violation_count": 0, "max_capacitance_violation_count": 0, "max_transition_violation_count_vs_library": 0, "max_capacitance_violation_count_vs_library": 0 }
  ],
  "estimated_power_mw": 11.6,
  "clock_skew_ns": 0.0421,
  "stages": [
    { "name": "floorplan", "clock_mode": "ideal", "die_area_um2": 8487.94, "core_area_um2": 7607.3, "utilization_pct": 38.7993, "worst_slack_ns": -3.71641, "total_negative_slack_ns": -143.072 },
    { "name": "place", "clock_mode": "ideal", "...": "..." },
    { "name": "cts", "clock_mode": "propagated", "...": "..." },
    { "name": "route", "clock_mode": "propagated", "...": "..." }
  ],
  "macros": [
    {
      "instance": "u_analog",
      "lef": "/abs/path/analog_block.lef",
      "x_um": 12.5,
      "y_um": 3.0,
      "orientation": "R0",
      "cell": "analog_block",
      "lib": null,
      "halo": null,
      "keepout": null
    }
  ],
  "odb_path": "/abs/path/.klt/place-and-route/gcd_route.odb",
  "odb_content_hash": "sha256:9f86d081884c7d659a2feaa0c55ad015a3bf4f1b2b0b822cd15d6c15b0f00a08",
  "def_path": "/abs/path/.klt/place-and-route/gcd.def",
  "unrouted_def_path": null,
  "gds_path": "/abs/path/.klt/place-and-route/gcd.gds",
  "layer_map": {
    "path": "/abs/path/pdk/sky130A/libs.tech/klayout/tech/sky130A.map",
    "resolution": "exact"
  },
  "def_net_names": {
    "single_pin_markers": 4,
    "unresolved_single_pin_nets": []
  },
  "min_area_repair": {
    "status": "clean",
    "reason": null,
    "patches": 99,
    "repaired": 99,
    "remaining": 0,
    "rules": [
      { "rule": "met1.area.1", "layer": [68, 20], "threshold_um2": 0.083, "violations_before": 81, "violations_after": 0, "patches": 81 },
      { "rule": "met5.area.1", "layer": [72, 20], "threshold_um2": 4.0, "violations_before": 18, "violations_after": 0, "patches": 18 }
    ],
    "unrepaired": []
  },
  "via_pad_trim": {
    "status": "skipped",
    "reason": "PDK family of 'sky130A' is not ASAP7; no-op",
    "cells_touched": 0,
    "pads_trimmed": 0,
    "pads_left": 0,
    "layers": [],
    "tip_check": {
      "status": "skipped",
      "reason": "PDK family of 'sky130A' is not ASAP7; no-op",
      "violations": 0,
      "via_pad_violations": 0,
      "router_fill_violations": 0,
      "router_fill_scan": null,
      "rules": []
    }
  },
  "verilog_path": "/abs/path/.klt/place-and-route/gcd.v",
  "spef_sta": {
    "spef_path": "/abs/path/.klt/place-and-route/gcd_route.spef",
    "sdf_path": "/abs/path/.klt/place-and-route/gcd_route.sdf",
    "sdf_interconnect_delays": { "total": 1392, "non_zero": 0, "unclassified": 0 },
    "worst_slack_ns": -1.72532,
    "total_negative_slack_ns": -63.8855,
    "timing_status": "constrained",
    "clock_mode": "propagated",
    "setup_violation_count": 50,
    "hold_violation_count": 0,
    "nets_annotated": 537,
    "nets_total": 1356,
    "design_nets_annotated": 537,
    "design_nets_total": 537,
    "annotation_complete": true,
    "annotation_warning": null
  },
  "power": {
    "preset": null,
    "pdn": true,
    "global_connect": true,
    "power_net": "VDD",
    "ground_net": "VSS",
    "tapcell_master": "sky130_fd_sc_hd__tapvpwrvgnd_1",
    "endcap_master": null,
    "tapcell_distance_um": 14,
    "filler_masters": [
      "sky130_fd_sc_hd__fill_1",
      "sky130_fd_sc_hd__fill_2",
      "sky130_fd_sc_hd__fill_4",
      "sky130_fd_sc_hd__fill_8"
    ],
    "straps": [
      { "layer": "met1", "width_um": 0.48, "pitch_um": 5.44, "offset_um": 0.0, "spacing_um": null, "followpins": true, "extend_to_boundary": false },
      { "layer": "met4", "width_um": 4.48, "pitch_um": 44.8, "offset_um": 22.4, "spacing_um": 0.56, "followpins": false, "extend_to_boundary": false },
      { "layer": "met5", "width_um": 1.6, "pitch_um": 27.2, "offset_um": 13.6, "spacing_um": null, "followpins": false, "extend_to_boundary": false }
    ],
    "connects": [
      {
        "layers": ["met1", "met4"],
        "max_columns": 5,
        "ongrid": ["met2", "met3", "met4"],
        "split_cuts": { "layer": "met3", "width_um": 0.128 }
      },
      {
        "layers": ["met4", "met5"],
        "max_columns": null,
        "ongrid": null,
        "split_cuts": null
      }
    ],
    "split_cuts_drc": null,
    "placed": {
      "evidence": "def",
      "def_path": "/abs/path/.klt/place-and-route/gcd.def",
      "unavailable_reason": null,
      "status": "complete",
      "missing": [],
      "components": 15705,
      "tapcells": 244,
      "endcaps": 240,
      "fillers": 9789,
      "tapcells_in_blockage": 0,
      "endcaps_in_blockage": 0,
      "special_nets": [
        {
          "name": "VDD",
          "use": "POWER",
          "followpin_segments": 226,
          "stripe_segments": 48,
          "other_segments": 0,
          "stripe_layers": ["met4", "met5"],
          "vias": 312
        },
        {
          "name": "VSS",
          "use": "GROUND",
          "followpin_segments": 227,
          "stripe_segments": 48,
          "other_segments": 0,
          "stripe_layers": ["met4", "met5"],
          "vias": 314
        }
      ]
    }
  },
  "warnings": [],
  "provenance": {
    "klt_version": "0.1.0",
    "klt_git_commit": null,
    "klt_reinstall_spec": null,
    "klayout_version": "0.30.10",
    "pdk": { "name": "sky130A", "source": "PDK_ROOT environment variable", "version": "<stamp>" },
    "deck": { "name": "sky130_fd_sc_hd__tt_025C_1v80", "content_hash": "sha256:<hex>", "path": { "path": null, "scope": "external" } },
    "input": { "content_hash": "sha256:<hex>", "role": "netlist" }
  }
}
```

**Liberty location (issue #3785).** `provenance.deck.path` is the
`{path, scope}` envelope for the resolved Liberty file `deck.content_hash`
pins (`{"path": null, "scope": "external"}` for an out-of-repo file, never an
absolute host path). Additive; `content_hash` remains authoritative.

**Path field shape (issue #2073).** `odb_path`/`def_path`/`unrouted_def_path`/
`gds_path`/`verilog_path` below (and the nested `spef_sta.{spef_path,sdf_path}`)
are plain absolute-path strings, not the `{path, scope}` envelope
`klt synthesize`/`klt pex`/`klt sim`/`klt size` report their own output
paths as. This is a deliberate, documented split, not an oversight —
see `docs/json-contract.md`'s "Path fields: envelope vs.
plain string" for the full enumeration and rationale.

**Tip-check markers (issue #7405).** The sample above is a sky130A run,
whose `tip_check` is skipped with `rules: []`; an ASAP7 run with residual
tip violations reports the per-hit marker boxes inside each `rules[]`
entry (the sample shows one entry trimmed to one marker — a 186-hit rule
carries 186). Additive; no `schema_version` bump:

```json
"tip_check": {
  "status": "violations",
  "reason": null,
  "violations": 293,
  "via_pad_violations": 287,
  "router_fill_violations": 0,
  "router_fill_scan": null,
  "rules": [
    {
      "rule": "M1.S.2",
      "layer": [19, 0],
      "threshold_nm": 25.0,
      "violations": 186,
      "via_pads": 180,
      "router_fill": 0,
      "markers": [
        { "box_um": [-0.009, 0.02, 0.009, 0.04], "via_pad": true, "router_fill": false }
      ],
      "markers_truncated": false
    }
  ]
}
```

`box_um` is in microns in top-cell coordinates (the 0.02→0.04 span above
is the issue's 20 nm pad-tip-to-wire-side gap), sorted by box, and capped
at 200 per rule entry — `markers_truncated` says when the cap cut the
list, while `violations` and the attribution subsets stay full and
uncapped.

| Field | Type | Description |
| --- | --- | --- |
| `schema_version` | integer | Per-command version, per `docs/json-contract.md`. |
| `engine` / `engine_version` | string | Echo of the request's engine, plus the OpenROAD build string that produced this report. It is read from the run's own evidence first: every stage invocation opens its retained `openroad-logs/<invocation_id>/stdout.log` with the engine's `OpenROAD <version>` splash (the same token `openroad -version` prints), so that line names the build that actually ran the script — live and `--resume`d stages alike. Every retained log is read, and the opening line must be exactly the banner with a real build string: a tag (an optional `v` then a digit, e.g. `26Q3` or `v2.0`), optionally followed by `git describe`'s `-<commits>-g<hash>` and `-dirty` (`26Q3-2056-g41a28926b9`, `v2.0-17598-ga008522d8`). A line that is not newline-terminated, carries anything after the build, or does not decode as UTF-8 names nothing, so an `OpenROAD <token>` echoed further down a transcript, a message such as `OpenROAD could not open …`, a path or a cut-off build string is never mistaken for it. When every banner names the same build, that build is `engine_version`. When the banners name **more than one** build — a `--resume` whose earlier, interrupted run used another engine build, as `openroad/orfs:latest` can after an upgrade — no single build is true of the run: `engine_version` is `null`, and a `warnings` entry beginning `engine version mixed:` names each build and the stage scripts whose logs it opened. Only when no stage log opens with a banner is the one-shot `openroad -version` probe run (a fixed 5 s budget, not configurable). Behind a container wrapper every invocation pays `docker run` startup, so on a loaded host the probe alone could exceed its budget while every stage, with its own larger one, completed — the stage banner is why such a run still names its engine (issue #10155). `null` when neither resolves, or when the stage logs name more than one build, which the `warnings` entry below says. |
| `hdl_toplevel` | string | Echo of the request. |
| `status` | string | `"failed"` when OpenROAD reports a wholly unrouted multi-terminal signal net or the final GDS shows a split routed net. Both outcomes retain the full report. Other completed runs report `"ok"`, or `"ok_partial"` (additive, issue #10982) when OpenROAD skipped a technology-LEF rule the run's LEF states — `lef_rule_coverage.skipped_rules` names each. Both exit `0`. Signoff item 11 passes `"ok"`, and `"ok_partial"` only when every skipped rule is resolved by cited evidence ([`signoff.md`](signoff.md#resolving-a-routes-skipped-lef-rules-issue-11758)). See "Technology-LEF rules OpenROAD skips" above. |
| `lef_rule_coverage` | object | Additive field (issue #10982); always present, never `null`. A version 1 checked-work block for the `lef_rule_skips` scope beside the metal-density `coverage` declaration: `checked` one `lef_rule_skip_scan` identity per stage whose engine output was scanned, `skipped` one `lef_rule:[layer, property, code]` record per rule OpenROAD disclosed skipping, and `skipped_rules[]` the same rules in the same order as `{layer, property, code, kind, level, message}`. Reads `partial` with a skipped rule and `full` without one; `full` means *no rule was disclosed as skipped*, never that every LEF rule was enforced. See "Technology-LEF rules OpenROAD skips" above. |
| `clock_mode` | string | Additive field (issue #10681); no `schema_version` bump. `"ideal"` or `"propagated"`: how the clocks reached the registers for this entry's slacks. On every `stages[]` entry, restated from the last stage at top level, and inside `spef_sta`; `corners[]` share the `route` entry's. See "[Clock mode](#clock-mode-clock_mode-issue-10681)". |
| `clock_roots` | array of objects | OpenSTA's real root clocks at the last completed stage, in request order. Each entry gives the linked `port`, measured `period_ns`, and number of sequential cells clocked by it (`clocked_registers`), plus the declared `duty_pct` when that clock declared one (issue #11014; the key is absent otherwise). Each `stages[]` entry carries its own inventory. Virtual and unconstrained runs report an empty array. |
| `virtual_clock` | object | Additive field (issue #11014), present only when the period-only virtual clock declared `constraints.clock_duty_pct`: `{name, period_ns, duty_pct}`, the port-less clock (`klt_virtual_clk`) as declared. It has no `clock_roots` row, so this is where its duty is read; absent for every other request. See [Clock duty cycle](#clock-duty-cycle-clock_duty_pct-duty_pct-issue-11014). |
| `clock_uncertainty` | object | Additive field (issue #12204), present only when the request gave `constraints.clock_uncertainty_ns`: `{applied, setup_ns, hold_ns, clocks}`, `klt sta`'s block. A side not given is `null`. See [Clock uncertainty](#clock-uncertainty-clock_uncertainty_ns-issue-12204). |
| `generated_clocks` | array of objects | Additive field (issue #10034). The request's `constraints.generated_clocks` at the last completed stage, each with its `index`, generated `name`, `source`, `pin`, `divide_by` or `edges`, measured `period_ns` and number of sequential cells clocked by it (`clocked_registers`) — the same evidence `klt sta` reports for a generated clock. Each `stages[]` entry carries its own inventory; `[]` when none were declared. |
| `timing_coverage` | object | Additive field (issue #10034). `{unclocked_registers, corner_sweep_excludes_unclocked_registers}`: how many sequential cells have no in-flow clock reaching their clock pin at the last completed stage (also on each `stages[]` entry), and whether the post-route sweep therefore leaves them out. When no clocks are declared the count includes all linked registers. Both fields are `null` when the engine omits the measurement. See [Timing coverage](#timing-coverage-timing_coverage-issue-10034). |
| `input_delays` | object | Additive field (issue #10678), present only when the request gave `constraints.input_delays`: the applied map in the request's shape, each port with the bounds and `clock` its entry gave and an omitted bound still omitted. Absent for a request without the map or with `{}`, which then also generates the previous Tcl byte for byte. See [Per-port delays](#per-port-delays-input_delays--output_delays-issue-10678). |
| `output_delays` | object | Additive field (issue #10678): the same echo of `constraints.output_delays`, under the same rule. |
| `input_transition_ns` / `input_transitions` | number / object | Additive fields (issue #11785), each present only when the request gave it: the applied value in the request's shape. See [Boundary data constraints](#boundary-data-constraints-input-transition-driving-cell-output-load-issue-11785). |
| `driving_cell` / `driving_cells` | object | Additive fields (issue #11785): the same echo of the driving cells. |
| `output_load_pf` / `output_loads` | number / object | Additive fields (issue #11785): the same echo of the output loads. |
| `stage_reached` | string | The last stage this run actually completed. Always equal to or beyond the request's own `target_stage` in a successful response. A `--from-def` merge-only response reports `"merge"`: no flow stage ran (issue #11569). |
| `seed` | integer | Echo of the request. |
| `netlist` | `{path, scope}` | Additive field (issue #3751). The gate-level netlist the run placed — the file `request.netlist` names — as the `{path, scope}` envelope (`docs/json-contract.md`): `{"path": "<repo-relative POSIX path>", "scope": "repo"}`, or `{"path": null, "scope": "external"}` when it lies outside the repo (an absolute path is never emitted). `provenance.input.content_hash` is the `sha256:` digest of the **raw bytes of this file**, with no transform, concatenation or temp copy, so `sha256sum <path>` reproduces it offline. In a `--backend batch` report each `corner_runs[]` entry carries the field as the runner emitted it (that unit's own netlist). |
| `engine_netlist` | object \| omitted | Additive field (issue #11854), present only when `request.netlist` carries instance parameter overrides and OpenROAD therefore read a derived copy: `{path, scope, content_hash, removed_parameter_overrides}`. See "Parameter overrides" under "Netlist pre-flight". |
| `interconnect_corner` | string | Additive field (issue #1100). The tech-LEF parasitic-extraction corner actually resolved (`"min"`/`"nom"`/`"max"`) — echo of `request.pdk.interconnect_corner`, or `"nom"` when omitted. Distinct from the liberty (device) corner, which `provenance.deck.name` encodes; the two can differ in the same response (e.g. `interconnect_corner: "max"` alongside a `deck.name` ending in `__ss_125C_3v00`). |
| `applied` | object | Additive field (issue #4716). The resolved global-placement / global-route knobs actually applied, defaults included: `placement_density` (number), `timing_driven_placement` and `resizer_repair` (booleans, additive issue #11833: whether the run's `-timing_driven` flag and repair calls are on; both `false` on an unconstrained run), `route_congestion_iterations` (integer or `null` when no flag was emitted), `route_allow_congestion` (boolean), `route_detailed_iterations` (integer or `null` when no flag was emitted) and `route_disable_via_gen` (boolean), both additive issue #11677: the request's detailed-route bound, `null`/`false` when omitted, `antenna_repair_ratio_margin` (integer, additive issue #11366: the request's margin, `0` when omitted), `signal_layers` (string `"<low>-<high>"`, additive, issue #4802: the range passed to `set_routing_layers -signal`, i.e. `library.route_layers` if supplied, else the built-in per-library range; `null` only for a library with neither). When specified, `route_clock_layers` and nonempty `route_layer_adjustments` echo the validated settings. When the request has `dont_touch` (issue #11745), `dont_touch` echoes `{"instances": [...], "nets": [...]}`; absent otherwise. For `sg13g2_stdcell` (additive, issue #12167), `wire_rc` names the RC model behind each parasitic estimate; absent otherwise. See [Wire RC models](#wire-rc-models-appliedwire_rc-issue-12167). |
| `timing_repair` | object | Additive field (issue #8464); no `schema_version` bump. `{"setup_margin_ns": number\|null, "hold_margin_ns": number\|null, "parasitic_basis": "placement"\|null}` — the `constraints.setup_margin_ns`/`hold_margin_ns` actually passed to `repair_timing` (`null` when omitted), next to the parasitic basis that repair decision was made against. `parasitic_basis` is `"placement"` whenever `repair_timing` ran — a constrained run whose `stage_reached` is `place` or later, where every repair pass runs right after `estimate_parasitics -placement` — and `null` when no repair ran (`target_stage: "floorplan"`, an unconstrained run, or `resizer_repair: false`). It names the basis, never a different one: no repair runs at `route` or against the `post_route_spef` SPEF, so `corners[]` and `spef_sta` slacks can read worse than this basis by the estimate's own optimism. Each rebuilt corner carries its own block. When the request gave `pdk.repair_corners` the block also has `corners`: the loaded corner names, `pdk.corner` first, or `null` when the run stopped before `place` ([Multi-corner timing repair](#multi-corner-timing-repair-pdkrepair_corners-issue-12204)). See [Timing-repair margins](#timing-repair-margins). |
| `die_area_um2` / `core_area_um2` / `utilization_pct` | number | From `initialize_floorplan`/`report_design_area_metrics`, at `stage_reached`. |
| `wirelength_um` | number \| null | HPWL at `stage_reached`; `null` before placement. |
| `worst_slack_ns` / `total_negative_slack_ns` | number | WNS/TNS at `stage_reached`, over every setup-side check: data setup, asynchronous **recovery** and clock-gating setup (issue #2741), so a reset released too close to the clock edge can be the check that sets both. Negative values are expected, not an error — a caller wanting a pass/fail gate on timing composes this contract into `klt eval`. A `target_stage: "floorplan"` request with no `constraints` (a clock is not required until `"place"`, see below) reports OpenROAD's own unconstrained-design sentinel (`1e+39`/`0`) rather than a real number — a `constraints`-less floorplan-only run has no clock to measure slack against, and this field is never fabricated to hide that. **That sentinel is not the only way to reach it** — a fully-constrained, fully-routed run of a design with no register-to-register path reports the identical `1e+39`/`0`. Check `timing_status` below before treating this number as a measurement. |
| `timing_status` | string \| null | Additive field (issue #1865). `"constrained"` \| `"unconstrained"` \| `null` — whether the slack fields in this response are *measurements* at all, or OpenSTA's unconstrained-design sentinel (`1e+39`) restated. `"unconstrained"` whenever **any** slack field in scope carries the sentinel; `null` when the stage reported no slack metric at all (nothing to classify — not a claim either way). **A pass/fail gate on timing must require `timing_status == "constrained"` before reading any slack number**: `1e+39` is a positive value, so `worst_slack_ns >= 0` on its own reports "timing closed with maximum confidence" on a design that was never timed. The sentinel values themselves are reported verbatim and unchanged — this field is additive and retypes nothing. Restated per stage in `stages[]` and per corner in `corners[]` (and inside `spef_sta`), each computed from that entry's own slack values. See "I/O timing constraints" below for the most common way to *fix* an `"unconstrained"` result rather than merely detect it. |
| `fmax_mhz` | number \| null | `null` before placement (floorplan-stage ideal-clock STA reports no `fmax`). Also `null` (issue #4914) wherever the same entry's `timing_status` is `"unconstrained"` (top level and each `stages[]` entry): with no timed path it is not an achievable clock. Check `timing_status` first; `"constrained"` and `null` statuses leave the number as reported. The number is the same OpenROAD `timing__fmax` metric `klt sta` reports, whose eligible clock paths exclude opposite-edge (rise-to-fall / fall-to-rise) paths — it can therefore overstate achievable frequency; see [`docs/cli/sta.md`](sta.md)'s `fmax_mhz` row and "Frequency estimate" note for the full basis (issue #7522; the `--format text` output carries the same qualification). |
| `setup_violation_count` / `hold_violation_count` | integer \| null | `null` at the floorplan stage (no placement-aware timing yet), and `null` (absent from the `stages[]` entry) when that stage's captured stdout does not carry the violator report between both of its markers: a report a truncated capture lost is never read as a clean `0` (issue #11363). Counts **violating endpoints** (one `report_check_types -violators -format end` row per failing endpoint per path group). At `place` and `cts` with `pdk.repair_corners`, different endpoints can contribute from different loaded corners and the count can exceed every individual corner's count. Otherwise the count covers `pdk.corner`. The check families match the setup/hold WNS/TNS: setup = data setup + asynchronous **recovery** + clock-gating setup (`-max_delay -recovery -clock_gating_setup`); hold = data hold + asynchronous **removal** + clock-gating hold (`-min_delay -removal -clock_gating_hold`) (issue #2741). The separate post-route sweep reports `worst_setup_slack_ns`/`worst_hold_slack_ns` without a count counterpart. See [`docs/cli/sta.md`](sta.md)'s "Violation counts: check families" for the engine evidence and the gating caveats. |
| `nominal_hold_slack_ns` | number \| null | Additive field (issue #1826). The stage's hold WNS (`report_worst_slack_metric -hold`), across the loaded repair corners at `place` and `cts` when `pdk.repair_corners` is set and at `pdk.corner` otherwise, mirroring `worst_slack_ns` above's setup-side value — a real slack-in-ns margin, not just the pass/fail count `hold_violation_count` already provides. Like that value it covers every check on its side: data hold, asynchronous **removal** and clock-gating hold, the same population `hold_violation_count` counts (issue #2741). Removal compares the release of an asynchronous reset with the clock edge as it reaches that register, so with [propagated clocks](#clock-mode-clock_mode-issue-10681) the tree's delay counts against it, and the check can be the worst hold check in a design whose data paths all have margin (issue #10910; see "A reset port" under "Clock mode"). `null` at the floorplan stage, matching `hold_violation_count`'s own gating. Named `nominal_hold_slack_ns` (not `worst_hold_slack_ns`) specifically to avoid colliding with the corner-swept `worst_hold_slack_ns` aggregate below — the two are independent fields that never replace one another, the same way `worst_slack_ns` and `worst_setup_slack_ns` already coexist (issue #949). |
| `antenna_violation_count` | integer \| null | The post-repair antenna-*violating-net* count from `check_antennas`, run right after `repair_antennas`'s own reroute pass and judged at the tech LEF's own limits -- `check_antennas` has no margin, so `antenna_repair_ratio_margin` never lowers it (issue #11366). `null` before the `"route"` stage — this is a DRC-signoff concern (`klt drc` on the merged GDS is the gate this metric tracks), not a connectivity one; `klt lvs` is unaffected by antenna repair. |
| `antenna_violations` | array\<object\> \| null | Additive field (issue #11119). The violating pins behind `antenna_violation_count`, worst first, at most 100: `{net, instance, pin, layer, check, ratio, limit}`. `[]` on a clean route; `null` before the `"route"` stage and whenever the list cannot be trusted. See "Which pins violate" above. |
| `antenna_violation_entry_count` | integer \| null | Additive field (issue #11119). Total entries in the report; larger than the length of `antenna_violations` when that list was truncated. `null` exactly when the list is. |
| `antenna_report_path` | string \| null | Additive field (issue #11119). The full post-repair `check_antennas` report, in the output directory. `null` before the `"route"` stage, or if no report was written. |
| `route_checkpoints` | array\<object\> | Additive field (issue #11979), on the `route` entry of `stages[]` only and absent from the earlier entries: one `{pass_index, odb_path, drc_report_path, drc_violation_count}` per completed `detailed_route` pass, in pass order -- the per-pass checkpoints the stage keeps, each written before the next routing operation starts. Replayed by a `--resume` that reuses the stage; the error of a failed route stage carries the same list as `error.route_checkpoints`. See [Checkpoints inside the route stage](#checkpoints-inside-the-route-stage-issue-11979). |
| `route_drc_violation_count` | integer \| null | The violation count from `detailed_route -output_drc <rpt>`'s own report (TritonRoute's routing-legality check — short/spacing/via/etc. violations, distinct from the antenna check above), counting distinct complete `(type, sources, bbox, layer)` records from the **final** routing pass. Identical repeated records count once; incomplete records count individually. `0` for a DRC-clean route (a real `-output_drc` report is a 0-byte file in that case, not absent). `null` before the `"route"` stage — no `detailed_route` call has run yet (issue #938). |
| `worst_setup_slack_ns` / `worst_hold_slack_ns` | number \| null | The corner-swept worst-case setup/hold slack, the lowest `setup_slack_ns`/`hold_slack_ns` in `corners` — see "Multi-corner setup/hold sweep" below. Each covers every check on its side, as do the per-corner values it is the lowest of: `worst_setup_slack_ns` includes asynchronous **recovery** and `worst_hold_slack_ns` includes asynchronous **removal** (issue #10910). `null` before the `"route"` stage, or when a swept corner did not report the value; distinct from (and does not replace) `worst_slack_ns`, which stays the single nominal-corner value it has always been (issue #949). |
| `max_transition_violation_count` / `max_capacitance_violation_count` | integer \| null | Additive fields (issue #1709). The **effective design-rule-check verdict** at the same swept corners as `worst_setup_slack_ns`/`worst_hold_slack_ns` above — how many pins violate whichever of the max-transition (OpenSTA `-max_slew`)/max-capacitance limit ends up tighter at those decks: the caller's own `constraints.max_transition_ns`/`.max_capacitance_pf` when given, or the loaded liberty deck's own per-pin limit otherwise — from `report_check_types ... -violators` run inside the sweep's own already-paid-for invocation. `0` on a design-rule-clean run (present-but-zero, like `route_drc_violation_count`); `null` before the `"route"` stage, `null` when `pdk.sweep_corners` explicitly sweeps zero corners, and `null` when the sweep output has no such report section (issue #11291: a report that never ran is not a measured zero). Reported whether or not `constraints.max_transition_ns`/`.max_capacitance_pf` were given. There is deliberately **no** `max_fanout_violation_count` — see "Design-rule-check verdict" below. |
| `library_limit_report_path` | string \| null | Per-pin slew and capacitance rows from the combined library-only route sweep. Also available on the route stage and for each swept corner. The path is null before route, with no library violations, or if report retention failed. |
| `max_transition_violation_count_vs_library` / `max_capacitance_violation_count_vs_library` | integer \| null | Additive fields (issue #2357). The **library-only** counterpart of the pair above — the same check, run a second time in the same invocation *before* any caller-stated `constraints.max_transition_ns`/`.max_capacitance_pf` override is applied, so it reflects only what the loaded liberty decks themselves declare. Same `null`-before-`"route"`/present-but-zero-when-clean gating as the pair above. Lets a caller tell a guard-band overrun (this pair `0`, the effective pair above nonzero) apart from a genuine library violation (both pairs nonzero) directly from the report — see "Library-only counterpart" below. Identical to the pair above whenever the caller sets neither constraint field. |
| `congestion` | object \| null | Additive field (issue #2994). Route-stage routability figures, restated at top level; `null` before the `"route"` stage. Sections: `global_route` (`total_overflow`, `max_horizontal_overflow`, `max_vertical_overflow`, `usage_pct`, `max_layer_usage_pct`, `overflow_per_layer`, `routed_net_count`, `max_gcell_usage_pct`, `overflow_regions`, `overflow_by_region`, `blocked_gcell_segments` (issue #10002)), `detailed_route` (`first_iteration_drc_violation_count`, `iteration_count`, `drc_violations_per_iteration`, `converged`), `completeness` (`signal_net_count`, `unrouted_net_count`, `abutted_net_count`, `abutted_nets` (issue #10154), `partially_routed_net_count`, `pin_connectivity`) and `placement` (`total_routing_overflow`, `overflowed_tile_count`, `final_weighted_congestion`). A figure the engine could not produce is `null` and named, with the reason, in `null_reasons` (keyed `section.field`) — never omitted or `0`. See "Congestion and routability" below. |
| `corners` | array\<object\> \| null | Additive field (issue #1092). `library_limit_report_path` identifies the per-corner violating pins. Per-corner breakdown of the sweep behind `worst_setup_slack_ns`/`worst_hold_slack_ns` — one entry per corner actually swept (every shipped corner, or the `request.pdk.sweep_corners`-named subset when given), each `{"name": ..., "setup_slack_ns": ..., "hold_slack_ns": ..., "total_negative_setup_slack_ns": ..., "total_negative_hold_slack_ns": ..., "timing_status": ..., "max_transition_violation_count": ..., "max_capacitance_violation_count": ..., "max_transition_violation_count_vs_library": ..., "max_capacitance_violation_count_vs_library": ...}` (the two effective `max_*_violation_count` fields added by issue #1709 and their two library-only `..._vs_library` counterparts added by issue #2357; the two `total_negative_*_slack_ns` fields added by issue #1866; `timing_status` added by issue #1865 — computed from that corner's own two slack values, so a corner OpenSTA could not time is never mistaken for a clean one). Names which corner decided each aggregate: the entry with the lowest `setup_slack_ns` is the one `worst_setup_slack_ns` came from, and likewise the lowest `hold_slack_ns` for `worst_hold_slack_ns`, and the per-corner violation counts name which deck's limits a pin actually breaks. The two `total_negative_*_slack_ns` fields report that corner's own total negative slack (TNS) — how much of the design fails at that corner, distinct from the worst-single-path `setup_slack_ns`/`hold_slack_ns` — see "Per-corner total negative slack" below. `null` before the `"route"` stage (mirroring the two aggregates above); `[]` when `sweep_corners` explicitly names zero corners. See "Multi-corner setup/hold sweep" below. |
| `estimated_power_mw` | number \| null | `null` before placement. |
| `power_basis` | object | Additive field (issue #4914). What `estimated_power_mw` was computed under, same shape as `klt sta`'s (see [`sta.md`](sta.md)): `activity_source` (`"global"` when `constraints.power_activity` was given, else `"engine_default"`), `activity` and `duty` (`null` when not given), `parasitics` (`"estimate_only"`). |
| `clock_skew_ns` | number \| null | Worst setup-side clock skew (`report_clock_skew_metric -setup`) across the clock tree TritonCTS built. `null` before the `"cts"` stage — no clock tree exists yet, so there is nothing to measure skew across (issue #783). |
| `stages` | array\<object\> | One entry per completed stage through `stage_reached`, each with whatever subset of the top-level metric fields that stage's own OpenROAD reports populate. The top-level fields above are always the **last** entry in `stages`, restated at top level. Each entry also carries its own `clock_mode`, `clock_roots`, `generated_clocks` and `unclocked_registers`, and the `cts` entry alone carries `feedback_paths` (issue #10098, see "The divider's own feedback path"), which a `--resume`d stage keeps from its record. The `floorplan` entry alone carries `macro_pin_gaps` (issue #10486, additive, no `schema_version` bump): each macro pin edge's pins against the routing tracks of the gap it faces, `null` when no macro signal pin sits on a footprint edge. See "Macro pin gaps". It alone also carries `macro_pin_tracks` (issue #10922, additive, no `schema_version` bump): per macro the checked pins no routing track crosses and the nearest origin with every one of them on a track, `null` when the request has no `macros`. See "Macro pins on routing tracks". |
| `macros` | array\<object\> | Echo of the request's `macros[]` (`instance`/`lef`/`x_um`/`y_um`/`orientation`; `lef` resolved to an absolute path), plus the additive `cell`/`lib`/`halo` fields (issue #2635) and `keepout` (issue #5313, same shape as `halo`, `null` when omitted) — `cell` is the resolved master name (shared with `klt synthesize`/`klt sta`'s own `macros[].cell`), `lib` is the per-corner liberty map resolved to absolute paths (`null` when omitted), `halo` is `{left, bottom, right, top}` in micrometres as actually honored (`null` when omitted). `[]` when the request declared none. |
| `odb_path` | string \| null | Additive field (issue #11872); no `schema_version` bump. The routed database, `<hdl_toplevel>_route.odb`: the `route` stage's checkpoint, whether this run wrote it or [`--resume`](#resuming-an-interrupted-run---resume-issue-4411) reused it. It is the file [`--eco`](#incremental-post-route-repair---eco-issue-11364) takes as `odb`. `null` unless `stage_reached` is `"route"` — a `floorplan`, `place` or `cts` checkpoint is not a routed database. |
| `odb_content_hash` | string \| null | Additive field (issue #11872). `sha256:<lowercase hex>` over the exact bytes of the file at `odb_path`, the same form as `--eco`'s `eco.input.content_hash`, so the two reports alone show that a repair ran on this run's database (or a byte-identical copy). `portable_paths` rewrites `odb_path`, never the digest. `null` whenever `odb_path` is, and if no file is there to hash. |
| `def_path` | string \| null | Populated once `write_def` has run (i.e. `stage_reached` is `"route"`); `null` otherwise. |
| `unrouted_def_path` | string \| null | Additive field (issue #1826). A pre-route DEF, populated only when `target_stage` itself is `"place"` or `"cts"` — the deterministic `<hdl_toplevel>.place.def`/`<hdl_toplevel>.cts.def` path each of those stages' own Tcl already writes unconditionally (the `"place"`-stage one existed on disk since issue #785 but was previously internal-only; the `"cts"`-stage one is new). `null` at `"floorplan"` (no DEF exists yet) and at `"route"` (`def_path` above is the routed artifact to use there instead — the two fields are never populated together). Feed this path into `klt sta`'s own `def` field (with `request.geometry_source: "placement_estimate"`, see `docs/cli/sta.md`) to get a real, SDC-driven setup/hold slack number before a full route — this stage's own parasitics come from `estimate_parasitics -placement` (a placement/bounding-box estimate, not routing-derived RC), so treat the result as an estimate, not a signoff number. See also issue #1825, which proposes a different (netlist-input) shape for the same underlying gap. |
| `gds_path` | string \| null | Populated only once the DEF→GDS merge has also completed; `null` otherwise. |
| `layer_map` | object \| null | Additive field (issue #1029). `null` unless `stage_reached` is `"route"`, mirroring `gds_path`. `path` — the absolute path to the open_pdks KLayout LEF/DEF layer-map file actually applied to the DEF→GDS merge, or `null` if none was found. `resolution` — `"exact"` when a variant-named file (`<variant>.map`, e.g. `sky130A.map`) matched; `"family"` when no variant-named file existed and the family-level fallback (`<family>.map`, e.g. `gf180mcu.map` for `gf180mcuC`/`gf180mcuD`, whose open_pdks install ships only that shared file — see `_resolve_layer_map`) matched instead; `"none"` when neither existed, in which case the merge proceeded with KLayout's sequential default layer numbers for routing metals/vias, which can overlap the PDK's device layers and make DRC on the GDS unreliable (issue #4481: a `warnings` entry is emitted; see "Supplying a KLayout layer map" below). |
| `def_net_names` | object \| null | Additive field (issue #1488). `null` unless `stage_reached` is `"route"`, mirroring `layer_map`. Reports the DEF→GDS merge's own unrouted-single-pin net-name marker pass — see "Unrouted single-pin net names" above. `single_pin_markers` — how many marker shapes were synthesized (one per unrouted single-pin net whose pin geometry resolved); `0` is the normal value for a design with no tie-cell-style nets, and says nothing is missing. `unresolved_single_pin_nets` — every single-pin net the pass could **not** resolve, by DEF net name (sorted): no layer-map file to translate the LEF `PORT` layer name through, a macro or pin the LEF never declares, or no covered marker box at the pin centre on the applicable grid. Those nets keep extraction's synthesized `$<id>` name under `klt extract --def-net-names`, exactly as before this field existed — never a merge failure. `off_grid_markers` (issue #12379; **absent** when every marker is on the tech LEF's `MANUFACTURINGGRID`) — `[{"net", "layer", "bbox_um", "grid_um"}]`, the markers drawn off that grid because conductor covers no on-grid square at the pin centre; each also adds a `warnings` line, and `klt precheck --grid-um` reports it as `offgrid`. |
| `gds_dbu_um` | number \| null | Additive field (issue #4482). The dbu (um) of the merged `gds_path`: the family's required stream dbu (`0.001` on gf180mcu, issue #11211; `0.00025` on asap7, issue #12081), the tech LEF's native dbu where none is declared, and whatever `request.output_dbu_um` asks for when it is set. `null` unless `stage_reached` is `"route"`. |
| `gds_view_rounding` | object \| null | Additive field (issue #12174); no `schema_version` bump. `null` unless `stage_reached` is `"route"` (always present on a `--from-def` response). Whether `gds_path` holds the library views' geometry exactly -- see [Library geometry finer than the LEF grid](#defgds-merge). `status` is `"exact"` or `"rounded"`. `grid_um` is the dbu the views were held on. `views` is empty when `"exact"`, else one entry per affected GDS view: `gds` (its path), `gds_dbu_um`, `cell_count`, `cells` (up to 20 names of cells whose polygons, paths, label anchors or child placements were rounded; only cells the merged stream holds) and `preserving_output_dbu_um` -- the `request.output_dbu_um` that keeps this view's geometry, `null` when none does. Each entry also appears in `warnings`. |
| `min_area_repair` | object \| null | Additive field (issue #2139). `null` unless `stage_reached` is `"route"`, mirroring `layer_map`. Reports the DEF→GDS merge's own post-route minimum-**area** repair pass — see "Minimum-area repair" below. `status` — `"clean"` (no sub-minimum-area polygon remains on any checked layer), `"violations"` (at least one could not be repaired safely), or `"skipped"` (the pass could not run at all). `reason` — `null` unless `"skipped"`; a `"skipped"` pass is deliberately **not** reported as clean, so "never measured" stays distinguishable from "measured and clean". `patches` — repair patches drawn. `repaired`/`remaining` — violating polygons cleared / still violating, both re-measured against the layer's own post-repair geometry rather than inferred. `rules[]` — per-rule detail (`rule`, `layer`, `threshold_um2`, `violations_before`, `violations_after`, `patches`) for every checked layer that had at least one violation, sorted by rule id; `[]` when nothing violated. `unrepaired[]` — up to 20 still-violating polygons (`rule`, `layer`, `area_um2`, `threshold_um2`, `bbox_um`), so a caller can act on real residual geometry rather than on a bare count. |
| `via_pad_trim` | object \| null | Additive field (issue #4495). `null` unless `stage_reached` is `"route"`; no `schema_version` bump. Reports the DEF→GDS merge's **ASAP7-only** pass that trims the metal landing pads of OpenROAD's `VIA_*` cells, which otherwise break the packaged deck's length-conditioned tip rules (Table 3.12.1 `M<n>.S.2`–`M<n>.S.5`). Scope is **`M1`–`M3` over `V1`–`V3`** (issue #4495's follow-up report: the disagreement is not specific to the V1/M1 pad): the deck states that tip family for `M1` and applies it to `M2`/`M3`, and requires 5 nm of cut enclosure from every one of those metals, so one conservative enclosure is correct across the span. It stops below `M4`, where `V3.M4.EN.2` is 11 nm and the deck's spacing is unconditional — `M4`-and-above pads are never edited. A pad that protrudes past the wire is **shrunk** to the via cut(s) it lands plus 5 nm on every side, which is what changes the merged metal region; it is shrunk only if the shrunk pad still touches the wire wherever the original did, and is otherwise left alone (counted in `pads_left`). A shrink needs a cut layer in the layer map and a cut under the pad. `"trimmed"` means pads were dropped or shrunk, **not** that the deck result improved — see `tip_check` below for what the deck's tip rules say about the merged geometry, and the packaged ASAP7 deck (`klt drc <gds_path> --engine klayout --deck-file "$(klt deck path --deck asap7 --format json \| jq -r .path)"`, see [`drc.md`](drc.md#asap7-deck---engine-klayout-issues-2760-2810-2811)) for the signoff verdict. A pad polygon is dropped only when, in **every** placed instance of its via cell, it is fully covered by same-layer metal outside any `VIA_*` cell (routed wire, PDN, standard-cell metal); partly covered pads are left alone. `status` — `"trimmed"` (at least one pad dropped or shrunk), `"clean"` (ran, nothing to drop) or `"skipped"` (`reason` says why; every non-ASAP7 PDK reports `"skipped"` and its GDS is byte-identical to before; a block with more top-level via placements than [`via_pad_max_placements`](#asap7-via-pad-trim-on-large-blocks-via_pad_max_placements-issue-11779) reports `"skipped"` too, with `tip_check` still measured). `cells_touched` — via cells whose pad was edited, counted once however many of their layers were; `pads_trimmed` / `pads_shrunk` / `pads_left` — pad polygons dropped / shrunk to the cut enclosure (additive, issue #4508) / kept unchanged; `layers` — the same three counts per routing layer actually checked (`layer_name`, `layer`), so a layer checked with nothing to do is distinguishable from one never looked at. **`route_drc_violation_count: 0` does not imply deck-clean on ASAP7** — TritonRoute's rule set does not carry the deck's tip rules; run the packaged ASAP7 deck ([`drc.md`](drc.md#asap7-deck---engine-klayout-issues-2760-2810-2811)) on `gds_path` (using `gds_dbu_um`) for the deck verdict. |
| `via_pad_trim.m1_v1_enclosures_repaired` | integer | On ASAP7, number of placed single-cut V1 landings where top-level M1 was added to meet the 5 nm and 2 nm opposite-side requirements of `V1.M1.EN.1`. The pass checks attached cell or route metal, local M1 width and spacing, other cuts, pin labels and passive markers. A shared via master keeps its original geometry. |
| `via_pad_trim.m1_v1_enclosures_remaining` | integer | On ASAP7, number of inspected placements that still lack a complete 5 nm side and a 2 nm opposite side after repair. Both enclosure counts cover top-level placements of via masters with one rectangular V1 cut enclosed by one rectangular M1 pad. A refused landing stays a deck marker; see [ASAP7: deck violations that remain after a successful route](#asap7-deck-violations-that-remain-after-a-successful-route-issue-9122) for the v0.10.0 measurement and the guards that refuse an edit. A cut-flush landing the router's pin access chose is one documented source (issue #10349); see [Detailed-route pin-access controls](#detailed-route-pin-access-controls-route_pin_access-issue-10349). A tip marker already in the window no longer refuses an addition that creates no pair (issue #11085); see [ASAP7: deck violations that remain after a successful route](#asap7-deck-violations-that-remain-after-a-successful-route-issue-9122). |
| `via_pad_trim.m1_landing_pairs_extended` | integer | On ASAP7, the number of pairs of placed V1 landing pads extended along their facing M1 edges to resolve `M1.S.4`. The pass adds top-level metal only where the complete narrow edges belong to these pads and the edit preserves nearby conductor isolation and M1 spacing. Unresolved pairs remain in `tip_check`. |
| `via_pad_trim.m1_landing_pad_wire_pairs_extended` | integer | Counts repaired ASAP7 M1 spacing pairs between a placed V1 landing and a wire. For `M1.S.2`, the pass grows a cut-flush short landing face opposite a long wire. A via elsewhere along the wire is clear of the edit when it lies outside the facing span. For `M1.S.4` and `M1.S.5`, the pass tries growing a cut-flush landing and then both faces if needed. An `M1.S.5` notch in one conductor can also be repaired by extending the routed edge when it faces an exposed segment of a recessed pad side and the full 18 nm wire strip is already metal. Each edit adds only top-level M1, preserves conductor isolation, clears the local M1 width and spacing checks, and avoids V0/V1 cuts, passive markers and M1 labels. Unresolved pairs remain in `tip_check`. |
| `via_pad_trim.m1_landing_cut_edges_extended` | integer | Additive field (issue #12102); no `schema_version` bump. On ASAP7, the number of M1 edges a placed `VIA_*` pad had cut to a tip (`M1.S.3`) that the merge lengthened past 36 nm again, by adding top-level M1 at the edge's free end. An edit count; a pair it could not safely repair remains in `tip_check`. See [A landing that cuts a library pin edge to a tip](#asap7-cut-edge-tip-issue-12102). |
| `via_pad_trim.m1_landing_notches_filled` | integer | This additive field leaves `schema_version` unchanged (issue #12600). On ASAP7, it counts notches between a top-level `VIA_*` landing and its own conductor that the merge filled with M1. If no extension resolves a tip pair (`M1.S.2`–`M1.S.5`), the merge can fill the gap where the edges face each other. Both edges must bound the same M1 polygon, and part of a single-cut V1 pad side must lie along the gap. The fill must preserve conductor isolation and hole count, avoid passive markers, M1 labels and cuts outside that conductor, and leave the local `M1.W.1` and `M1.S.1`–`S.6` checks clear. Unresolved notches remain in `tip_check`. See [A landing pad that re-enters its own pin's notch](#asap7-same-pin-notch-issue-12600). |
| `via_pad_trim.m1_landing_wire_tips_retracted` | integer | Additive field (issue #9335); no `schema_version` bump. On ASAP7, the number of routed wire tips cut back to resolve a landing refused by both M1 repairs at once: a placed V1 landing whose `V1.M1.EN.1` addition the local spacing refused because a tip pair (`M1.S.2`–`M1.S.5`) sits in its window, and whose tip repair also refused because the landing's face cannot grow alone and the facing wire's end cannot widen. Once the two add-only repairs settle, the short end (36 nm or less) of a top-level wire facing such a landing is retracted by the smallest amount that leaves the local M1 width and spacing clear (from the deck's own threshold for the pair, in 1 nm steps, at most 36 nm further), and the enclosure repair then runs again. The end is cut only when the removed strip is a dangling tip: entirely within that one conductor, meeting no cut (V0 or V1), passive marker, M1 label, library-cell M1 or other conductor, and leaving one polygon above the deck's 504 nm² minimum M1 area, so every extracted net is unchanged. A long facing edge (a wire's side), via metal, a library-cell wire and a bare pad are never touched; such landings stay in `m1_v1_enclosures_remaining` and `tip_check` as before. Unlike the other `m1_*` counters' repairs it removes metal, never adding any. See [the paired case](#asap7-deck-violations-that-remain-after-a-successful-route-issue-9122). |
| `via_pad_trim.tip_check` | object | Additive sub-object (issue #4495), always present whenever `via_pad_trim` is. The **deck-vs-router disagreement, reported**: a count of the packaged ASAP7 deck's length-conditioned tip rules (`M1`–`M3` `S.2`–`S.5`, Table 3.12.1) in the merged GDS, and of how many of those hits touch router-inserted `VIA_*` landing geometry. `route_drc_violation_count` cannot report them — it is TritonRoute's own count, and TritonRoute's ASAP7 rule set does not carry those rules — so a routed block can read `route_drc_violation_count: 0` while the deck flags hundreds of tip violations against the geometry the router inserted. Measured inside `trim_via_pads` — **after** the trim, **before** `_refine_dbu` — i.e. on the in-memory layout at the tech LEF's dbu (or already at `gds_dbu_um`, when library cells the LEF grid rounded were recovered, issue #12174) rather than on the written `gds_path` (the dbu refinement is a lossless integer scale whose class bounds land in the same inter-multiple gaps, so no count changes), and it writes no geometry: the merged GDS is byte-identical whether this pass runs or not, on every PDK. `status` — `"violations"`, `"clean"` (ran, none) or `"skipped"` (`reason` says why; every non-ASAP7 PDK reports `"skipped"`). `violations` / `via_pad_violations` / `router_fill_violations` (issue #5740, additive) — totals over every rule: all hits, the `VIA_*`-attributed subset, and the subset attributable to the router's own `SHAPE DRCFILL` patch metal — the min-area patches OpenROAD's PDN builder inserts on via-stack intermediate layers (`pdn/src/via.cpp`), which KLayout's reader draws into the merged GDS without preserving the SHAPE annotation. The patch region is reconstructed from the routed DEF's own text (`place_and_route_def_drcfill.scan_def_drcfill`, the same targeted-text-scan convention as the die-area parse) whenever the merge runs on ASAP7; a pair touching both a landing pad and a patch counts in both subsets, and the total is unchanged by the attribution. A DEF whose router wrote no DRCFILL, a scan that could not run, and a run with no DEF at all all read `router_fill` 0 — `router_fill_scan` (issue #6100, additive; no `schema_version` bump) is what tells them apart: the DEF scan's own `status` (`"scanned"`, or `"skipped"` with `reason` saying why — unreadable file, no `UNITS DISTANCE MICRONS` statement), `reason` and `unresolved` (items the scan saw but could not reconstruct into geometry — e.g. a width-less `NETS`-section item, which this pass never supplies tech-LEF widths for) whenever the scan was attempted, and `null` when it was not — no DEF was handed in, or the PDK family is not ASAP7 (`status`/`reason` above then say so), so "measured, zero patches" stays distinguishable from "never measured" the way `min_area_repair` keeps a `"skipped"` pass from reading as clean. `rules` — one entry per deck rule id with a non-zero count: `rule`, `layer`, `threshold_nm`, `violations`, the `via_pads`/`router_fill` subsets, and `markers`/`markers_truncated` (issue #7405, additive; no `schema_version` bump, the same additive-field precedent as `router_fill`/`router_fill_scan`): one marker per hit — `box_um` (`[left, bottom, right, top]`: the edge pair's bounding box, clipped by the check's own projection metric to the fragments that face each other, in **microns** in top-cell coordinates and therefore independent of the layout dbu) plus that pair's own `via_pad`/`router_fill` flags, evaluated by the same interacting predicates as the subset counts so per-marker flags and counts cannot disagree — sorted by box for determinism and capped at 200 per rule entry, with `markers_truncated: true` when the cap cut the list; `violations` and the subset counts stay full and uncapped, so a hit-heavy report carries a bounded, attributable sample instead of a bare count. This is a **targeted measurement, not a deck run** (it loads no `.drc` script and needs no `klayout` binary): only `M1`–`M3` and only the tip family — not `S.1` (side-to-side), `S.6` (corner-to-corner), widths, areas or enclosures — and attribution is geometric, so it cannot tell a pad's own tip edge from a routed wire edge abutting that pad. The packaged ASAP7 deck ([`drc.md`](drc.md#asap7-deck---engine-klayout-issues-2760-2810-2811)) stays the signoff verdict; the two agree rule-for-rule on the tip family (`tests/test_place_and_route_via_tip.py` runs the real deck as the oracle). Cost is a few edge checks per layer: 2.1 s on the in-repo ASAP7 canary block (`blocks/asap7-ucie-phy`, 23 x 44 um, 52,747 instances), where it counts 142 tip violations, 135 of them on `VIA_*` landing pads — the same counts the real deck reports for those four rules on that layout. Because the rules are conditioned on a 36.25 nm edge length, a layout coarser than the deck's own 0.25 nm dbu cannot express the bound exactly — the asap7 default `gds_path` is written at that dbu (issue #12081); a request that overrides `output_dbu_um` coarser gets counts rounded to the coarser grid. |
| `pin_conductor` | object \| null | Additive field (issue #5700); no `schema_version` bump. `null` unless `stage_reached` is `"route"`. Reports whether the DEF→GDS merge drew each top-level DEF `PINS` rectangle on its routing layer's **conductor** `(layer, datatype)` as well as its pin purpose — see "Top-level pins on the conductor layer" below. `status` — `"staged"` (a derived layer map was applied; `layers[]` lists each affected layer as `layer_name`, `layer`, `datatype` — the conductor pair the pin is now also drawn on), `"unchanged"` (no layer declares `NET` and `PIN` purposes on separate lines, so the PDK map was applied as-is) or `"skipped"` (`reason` says why, e.g. no layer map resolved). The derived map is a throwaway file: `layer_map.path`/`resolution` keep naming the PDK's own map, byte-identical to before, and no host path is added to the response, so `--portable-paths` needs no rewriting for this field. |
| `power_stack_repair` | object \| null | Additive field (issue #6909); no `schema_version` bump. `null` unless `stage_reached` is `"route"`. Reports the merge's **ASAP7-only** post-pdngen repair of the `asap7sc7p5t` power stack's three deck-measured residual families — `V4.M4.EN.1` (the wide-V4 cut's zero-enclosure M4 landing), `V4.M5.EN.2` (the endmost cut of each M5 strap sitting flush with the strap end) and `M3.S.2` (the stack stub's ≤ 36 nm side edge making the adjacent 36 nm track's 18 nm gap a tip-to-side case) — none of which any `power.*` request field reaches. `status` — `"violations"` (one or more targets remain, including after a partial repair), `"repaired"` (patches drawn and no targets left), `"clean"` (ran and found no targets) or `"skipped"` (`reason` says why; every non-ASAP7 PDK reports `"skipped"` and its GDS is **byte-identical** to before — the pass touches nothing off ASAP7). `patches` — total rectangles drawn. Three count triples, one per family: `targets` (geometry in the deck rule's firing class), `repaired`, and `left` (not safely repairable — an M4/M5 patch's new metal or its family spacing ring contained another same-layer polygon, or no M3 stub strip was safe (see below) — reported, never forced; `left` is the honest remainder the packaged ASAP7 deck ([`drc.md`](drc.md#asap7-deck---engine-klayout-issues-2760-2810-2811)) still flags). `repaired` covers these three families and no other rule: a stack whose M4 pad is taller than its V3 cut still fails `V3.M4.AUX.2` with every family here repaired, and [`m4_grid_repair.v3_landing_check`](#asap7-track-alignment-residual-router-m4-stub-ends) is what counts it (issue #12601). The M4 landing extension is horizontal (12 nm each side), so every across-track M4 rule the landing already satisfied (width, `W.3`, `AUX.1`, `AUX.2`) is untouched; the M5 strap extension is 12 nm past the endmost cut along the grid-free strap direction; the M3 stub is lengthened to 44 nm, moving its side edges into the deck's long-edge class where the 18 nm adjacent-track gap is legal without moving any edge in x. An M4/M5 patch is drawn only when the region it adds plus the spacing ring around it holds no other polygon of the same layer; an M3 stub strip only when the 32 nm band past its new end edge holds no other M3 polygon **and** re-running the deck's M1–M3 spacing rules (`S.1`–`S.6`, including the 20 nm corner-to-corner `S.6`) on the local M3 with and without the strip shows no violation the layout did not already have — it extends upward when downward would add one, and leaves the stub (counted in `left`) when neither direction is safe. So a patch can only merge with the conductor it repairs — no short, no open — and cannot trade one spacing violation for another (`tests/test_place_and_route_power_stack.py` runs the real deck as the oracle and the live before/after is recorded in "Platform PDN presets"). Runs after `min_area_repair` and before `via_pad_trim`, so that pass's `tip_check` measures the repaired geometry. |
| `m4_grid_repair` | object \| null | Additive field (issue #7817); no `schema_version` bump. `null` unless `stage_reached` is `"route"`. Reports the merge's **ASAP7-only** post-route M4 track-grid repair of the router's own off-grid M4 — the `M4.AUX.1` (horizontal edge off the 24 nm grid), `M4.AUX.2` (a 24 nm rectangle off the 48 nm routing-track grid) and `M4.W.3` (an across-track width that is an *even* integer multiple of 24 nm: 48, 96, … 480) markers no `request.*` field reaches (see the [residual subsection](#asap7-track-alignment-residual-router-m4-stub-ends)) — none of which any router option places or snaps (read 2026-11-18). `status` — `"violations"` (targets remain in `left`), `"repaired"` (patches drawn and no targets left), `"clean"` (ran and found no targets) or `"skipped"` (`reason` says why; every non-ASAP7 PDK reports `"skipped"` and its GDS is **byte-identical** to before — the pass touches nothing off ASAP7). `patches` — total polygons drawn. `targets` (merged M4 polygons a family rule flags) / `repaired` / `left` (not safely repairable — reported, never forced; `left` is the honest remainder the packaged ASAP7 deck ([`drc.md`](drc.md#asap7-deck---engine-klayout-issues-2760-2810-2811)) still flags); `targets` always equals `repaired` + `left`. `left_by_class` (object; additive, issue #12571, no `schema_version` bump) splits `left` into four integer counts, always all present and in this order — `v3_v4_stack`, `v3_only`, `neighbour_spacing`, `other` — that add up to `left` and are all 0 on a `clean`, `repaired` or `skipped` report; each unrepaired target is counted once, under the first class that fits (defined in the [residual subsection](#asap7-track-alignment-residual-router-m4-stub-ends)). **`repaired` means a band cleared that polygon's own `M4.AUX.1`/`AUX.2`/`W.3` markers — it is a statement about those three M4 families, not a deck verdict for what lands on the polygon** (issue #12601): a repaired pad can still fail `V3.M4.AUX.2`, which `v3_landing_check` (next row) counts separately. Each repair draws **one grow-only band per target polygon**: the polygon's own x-extent over the smallest containing y-band whose edges sit on the 24 nm grid and whose height is an odd multiple of it (≤ 456 nm, so `W.1`/`W.2` stay clear and `W.3`'s even-multiple classes are escaped; a 24 nm band must additionally sit on the 48 nm track grid so `AUX.2` clears) — metal is only added, never removed or moved in x, so no open and no shrunk via enclosure, and a notched or pad-merged polygon stops bending (`M4.AUX.3`) as a side effect. A band is drawn only when it plus the `M4.S.1`/`S.2` spacing ring around it holds no other M4 polygon (a patch can only merge with the conductor it repairs — never bridge two nets) **and** re-running the deck's whole M4 width/space/grid family (`W.1`-`W.3`, `W.5`, `S.1`, `S.2`, `AUX.1`, `AUX.2`) plus the `V3.M4.AUX.2` exact-width rule on the local M4 and V3 with and without the patch shows no violation the layout did not already have — the V3 mirror is what leaves an off-grid wire carrying its own V3 in `left`, because growing M4 past the cut's coincident edges would newly flag that rule, and repairing it needs via geometry this pass deliberately does not touch. Runs after `power_stack_repair` (so it measures the stack's own M4 patches too) and before `via_pad_trim`, keeping that pass's `tip_check` measuring the final geometry (`tests/test_place_and_route_m4_grid.py` runs the real deck as the oracle). Each candidate is judged from an index of the M4, V3, V4 and M4.pin near its band rather than from a boolean over the whole layer, so the pass no longer costs targets x layer size on a large block (issue #11644; the drawn geometry and the counts are the whole-layer implementation's, `tests/test_place_and_route_m4_grid_equivalence.py`), and it says its target count on the merge's log before the first repair ([progress lines](#passes-progress-lines-and-the-record-file-issue-10927)). |
| `m4_grid_repair.v3_landing_check` | object | Additive sub-object (issue #12601), always present whenever `m4_grid_repair` is; no `schema_version` bump. A count of the packaged ASAP7 deck's `V3.M4.AUX.2` (Table 3.13.1, "V3 must be exactly as wide as M4 across the M4 length": the horizontal edges of every V3 cut overlapping M4, less the horizontal edges of the merged M4) on the M4 and V3 the pass leaves — measured after its bands are drawn, which is the M4 and V3 geometry `gds_path` holds (`via_pad_trim` edits M1–M3 only, and the dbu refinement is a lossless integer scale). It exists because the repair counts cannot say this. The rule passes only where the M4 under a cut is exactly the cut's height, so an M3 → M5 stack whose M4 pad is taller than its 24 nm V3 cut fails it — and fails it identically with and without a grid band: the pass refuses a band that would *add* the violation, but a pad already past the cut is banded, counted in `repaired`, and still flagged by the deck; a pad already on the grid is not a target at all; and `power_stack_repair` reports `"repaired"` for the same stack's V4 enclosure and M3 stub without reading this rule. `status` — `"violations"`, `"clean"` (measured, none) or `"skipped"` (`reason` says why: whenever `m4_grid_repair` itself is skipped — a non-ASAP7 PDK, no M4 in the layer map — so an unmeasured layout never reads as clean). `rule` — always `"V3.M4.AUX.2"`. **Counting units:** `cuts` — merged V3 polygons with at least one failing horizontal edge, **each counted once** however many of its edges fail; `edges` — the failing edge fragments, i.e. the number of `V3.M4.AUX.2` markers the deck reports on the same stream (2 for a cut wholly inside taller M4, 1 for a cut that shares one edge with its pad). `markers` — `[{"box_um": [left, bottom, right, top]}]`, the bounding box of each affected cut in **microns** in top-cell coordinates, sorted and capped at 200, with `markers_truncated: true` when the cap cut the list; `cuts` and `edges` stay full counts. The check is independent of `targets`/`repaired`/`left`: a counted cut may sit on a repaired target, on one in `left`, or on M4 that was never a target. A non-zero `cuts` also adds one `warnings` entry naming the rule and both counts. This is a **targeted measurement, not a deck run and not a repair** — it loads no `.drc` script, needs no `klayout` binary and draws nothing, and the packaged deck stays the signoff verdict (`tests/test_place_and_route_v3_landing_from_def.py` runs the real deck on the written GDS as the oracle). Clearing the rule means taking M4 away from a via landing or generating the stack with a 24 nm landing, which the merge's grow-only passes do not do; see [the measured cases](#asap7-track-alignment-residual-router-m4-stub-ends). |
| `physical_only_well_overlap` | object \| null | Additive field (issue #10203); no `schema_version` bump. `null` unless `stage_reached` is `"route"`. What was measured, on the merged GF180 `gds_path` once the DEF→GDS merge wrote it, of the run's **physical-only cells** (the tap, end-cap and filler masters it inserted) against each `macros[]` footprint: every such instance's transformed N-well (21/0) intersected with the macro's placed outline (the `place_macro` location and LEF `SIZE`, whatever the macro's orientation), so a mirrored or rotated placement is measured as placed. `status` is `"overlap"` (at least one positive-area intersection), `"clear"` (measured, none) or `"skipped"` with a `reason` naming what was missing — another PDK family, no macro with a LEF `SIZE`, no physical-only cell inserted, no Nwell layer in the merged GDS, or a master that draws no well; a check that did not run never reads as clean. `layer` is `[21, 0]`, `count` the total, and `overlaps[]` up to 32 entries of `{macro, cell, master, overlap_um2, bbox_um}` — a GDS carries no instance names, so an overlap is located by its `bbox_um`. It is advisory: the GDS is not touched, `status` and `route_drc_violation_count` keep their meanings, and a well that merely merges with the macro's own is legal — `klt drc --deck gf180mcu` on `gds_path` is the verdict. See "Row cut around a hard macro" below. |
| `macro_views` | object \| null \| absent | Additive field (issue #11141), present only with `request.macro_views: true`; `null` unless `stage_reached` is `"route"`. `cell_name`, `lef` (`{path, content_hash}`), `lib` (`{path, content_hash, liberty_check}`), `liberty_corner`, `parasitics_source` and `timing_models[]` (one `{corner, lib, parasitics_source, liberty_check}` per swept corner, issue #11290) — see [Abstract LEF and timing model of the routed block](#abstract-lef-and-timing-model-of-the-routed-block-macro_views-issue-11141). |
| `verilog_path` | string \| null | Additive field (issue #996). The **as-built** gate-level Verilog netlist — OpenROAD's own `write_verilog` output, written from the same linked design `write_def` dumped, so it describes the exact design state `def_path`/`gds_path` implement (CTS buffers, `repair_design`/`repair_timing` resizes, and `repair_antennas` diodes all included). Populated once the `"route"` stage has run (i.e. `stage_reached` is `"route"`); `null` otherwise, exactly like `def_path`. See "As-built netlist (`verilog_path`)" below. |
| `spef_sta` | object \| null | Additive field (issue #948; `design_nets_*` added by #951). `null` unless `post_route_spef: true` **and** `stage_reached` is `"route"`. `spef_path` — the written SPEF file. `engine`/`rules_path`/`rules_content_hash`/`extraction_warnings` (issue #12654) — present only with `post_route_spef_engine: "openrcx"`; see "Extracting with OpenRCX". `sdf_path` (issue #1002) — the written IEEE-1497 SDF file, delivered with a fixed header `DATE` (issue #12499), or `null` unless `post_route_sdf: true`; see "SDF export". `sdf_time_unit`/`sdf_converted_from`/`sdf_content_hash` (issue #8332) — present only with `post_route_sdf_time_unit`: the delivered file's unit, the unit OpenSTA wrote, and the `sha256:` digest of the delivered bytes. `sdf_interconnect_delays` (issue #11383; additive, present whenever `sdf_path` is) — `{total, non_zero, unclassified}` over the written SDF's `INTERCONNECT` entries: how many there are, how many carry a non-zero delay at any corner, and how many could not be read, so an all-zero population — which makes a downstream `entries: "interconnect"` simulation apply no net delay — is visible as `0 of N` before that run is launched; see "SDF export". `worst_slack_ns`/`total_negative_slack_ns`/`setup_violation_count`/`hold_violation_count` — the `read_spef`-fed re-report, directly comparable to the top-level fields above (same design, same checkpoint, different parasitics source); the two counts are `null` when this session's stdout does not carry the violator report between both of its markers (issue #11363). `timing_status` (issue #1865) — the same constrained/unconstrained verdict the top-level field carries, computed from this block's own `worst_slack_ns`. `clock_mode` (issue #10681) — the clock mode of this session, always the `route` stage's. `nets_annotated`/`nets_total` — SPEF-side correlation (`get_nets -quiet` against every SPEF-declared net name, run before `read_spef`); the parasitics report also carries unlabelled kept-metal islands that an abstracted cell's pins land on (issue #9324), which the gate-level design never had, so this ratio is reported for completeness and is not a quality signal. `design_nets_annotated`/`design_nets_total` — design-side correlation: how many of the nets OpenSTA times the SPEF names at all, excluding supply nets (OpenDB type `POWER`/`GROUND`), confirmed empty internal nets, internal nets with just one output pin and no port, and loadless input ports — a single top-level input port on a net with no instance terminal and no other port (the same `klt sta` definition, #6970/#7267/#7367/#11618; connectivity, direction or supply type OpenSTA cannot establish keeps the net counted); this pair is a name-match count, not evidence that parasitics were applied. `annotation_complete` — `true` only when the design-side pair is equal and non-zero (name correlation only; `klt sta`'s `spef_annotation.annotation_complete` is the machine-checkable four-check signal). `annotation_warning` — `null` when complete, otherwise a sentence naming the shortfall and stating that the timing values are not a real-parasitics measurement to the extent annotation is missing. |
| `power` | object | Additive field (issue #1091). Always present (never `null`) so a caller can tell a signal-only "route" result from a power-complete one without parsing the DEF for a missing `SPECIALNETS` section — see "Power delivery" below. `connects_overridden` — additive (issue #4348): `true` only when the request supplied `power.connects` alongside `power.preset`, else `false`. `preset` — additive (issue #2123): the `request.power.preset` name this run's `straps`/`connects` were resolved from, or `null` for a hand-written block (and for a `request.power`-less run). Because a preset resolves into the *same* validated values an explicit request produces, `straps`/`connects` alone cannot say which of the two a response describes; this field can. `pdn`/`global_connect` — `false`/`false` unless `request.power` was given, in which case both are `true` (they always run together, at the end of the `"floorplan"` stage). `power_net`/`ground_net` — echo of the request (or its `"VDD"`/`"VSS"` defaults), `null` when `request.power` was omitted. `tapcell_master`/`endcap_master` — the per-library masters `tapcell` actually used, `null`/`null` when `request.power` was omitted. `tapless` — additive (issue #4199): `true` for a powered run whose effective tap master is null. An explicit `request.library.tapcell: null` declares the library tapless. A named override takes precedence over a built-in tapless default. With no `request.power`, `tapless` is `false`. Lets `klt signoff` tell "tapless by design" from "tap step never ran". `tapcell_distance_um` — additive (issue #3051): the effective `tapcell -distance` pitch in µm (`power.tapcell.distance_um`, then `library.tapcell.distance_um`, then the built-in library pitch, in order of precedence), `null` when `request.power` was omitted or the library places no tapcells. `row_cut_halo_um` — additive (issue #10203): the row-cut halo the `tapcell` call applied around `macros[]` — `request.library.tapcell.row_cut_halo` when declared, else the per-library default (gf180mcu 9-track: `{"x_um": 4.0, "y_um": null}` for the library's own end-cap master) — as `{x_um, y_um}` in µm, an axis left to OpenROAD's own default being `null`; `null` when `request.power` was omitted or no halo applies (no macro, another end-cap master, `endcap: null`). See "Row cut around a hard macro" below. `filler_masters` — the per-library masters the `"route"` stage's own `filler_placement` call used; `[]` unless `request.power` was given **and** `stage_reached` is `"route"` (`filler_placement` is a `"route"`-stage-only call). **Not** a live placed-instance count — see "Power delivery" below. `straps`/`connects` — additive (issue #1133); `[]`/`[]` when `request.power` was omitted. Each `straps[]` entry is the whole validated strap, in request or resolved-preset order (issue #10704): `layer`, `width_um`, `pitch_um`, `offset_um` (the default echoed as `0.0`), `spacing_um` (the applied `-spacing` value, `null` when not given), `followpins` and `extend_to_boundary` (each `false` unless applied), so a preset run's geometry is readable from the response alone. `connects[]` lists one entry per consecutive `power.straps` pair (regardless of whether the caller's own `request.power.connects[]` tuned it) with the `max_columns`/`ongrid`/`split_cuts` actually applied to that pair's `add_pdn_connect` call — `null` for any flag not applied. Lets a caller citing a real platform PDN config confirm whether its request reproduced that config's via-stack tuning or silently fell back to this command's plain defaults, without re-deriving it from the request document itself. `row_rail` — additive (issue #1442): the separate, `request.power`-*independent* row-rail obstruction fallback (`emitted`/`layer`/`power_net`/`ground_net`/`filler_masters`) — see "Row-rail fallback" below. `emitted` is `true` only once a run both omitted `request.power` *and* reached the `"route"` stage on a `cell_library` this defect affects (`sky130_fd_sc_hd` today). `filler_masters` mirrors `power.filler_masters`'s own shape: the per-library masters this fallback's own `filler_placement` call used, `[]` whenever `emitted` is `false`. `placed` — additive (issue #2086): what the run's own DEF says was actually *placed*, as opposed to every field above, which reports what it was *configured* with. `evidence` is `"def"` (the DEF was read and parsed — every count below is a measurement, and a `0` means zero) or `"unavailable"` (no DEF at this stage, unreadable, or no `COMPONENTS` section — every count is `null` and `unavailable_reason` says why; never a fabricated `0`). `def_path` names the DEF graded (the routed `def_path` at `"route"`, `unrouted_def_path` at `"place"`/`"cts"`, `null` at `"floorplan"`). `components`/`tapcells`/`endcaps`/`fillers` are instance counts by master. `tapcells_in_blockage`/`endcaps_in_blockage` — additive (issue #10925) — count the tap/endcap instances whose footprint (DEF placement point plus the master's LEF `SIZE`) has a positive-area overlap with a `macros[].halo`/`keepout` blockage rectangle, the one the floorplan Tcl's `create_blockage` drew; a cell that only abuts it is outside. Both are `0` only when measured as zero — a request with no blockage and a library with no such master read `0`, as `tapcells`/`endcaps` do — and `null` when they cannot be measured: no DEF at this stage, a DEF without `UNITS` or with an untrustworthy `COMPONENTS` section, or a cell LEF that cannot be read or declares an instanced master without `SIZE`. `special_nets` is one entry per DEF `SPECIALNETS` net — `{name, use, followpin_segments, stripe_segments, other_segments, stripe_layers, vias}` — i.e. the PDN's rails, straps and vias. `status` is `"complete"`/`"partial"`/`"absent"`/`"unknown"`, and `missing` names every failed check (`tapcells`, `endcaps`, `fillers`, `power_special_net`, `ground_special_net`, `special_nets`, `followpin_segments`, `stripe_segments`, `pdn_vias`) — a check that cannot apply (no endcap master in this library, a pre-`"route"` DEF that cannot yet carry fillers) is omitted, not failed. See "Measured power delivery" below. `global_connections` — additive (issue #10923): the caller's `request.power.global_connections[]` rules as applied — `{net_role, pin_pattern, inst_pattern}`, the instance pattern spelled out even at its default, plus `net` on a rule that named one (issue #12386) — in request order; `[]` when none were given or `request.power` was omitted. `unconnected_supplies` — additive (issue #10923): the `"floorplan"` stage's count of instance supply pins (signal type POWER/GROUND) with no net after `global_connect` and `pdngen`, as `{count, sample, reason}`; `sample` names at most 20 `<instance>/<pin>` of them. `count` is `null` with a `reason` when the probe failed inside the engine, and the whole field is `null` when `request.power` was omitted (nothing connects supplies at that stage, so there is nothing to measure) — never a fabricated `0`. The same block is on the floorplan stage entry. `crossed_supplies` — additive (issue #10923): the same probe's count of POWER terminals on `ground_net` or a rule-declared ground `net`, and GROUND terminals on `power_net` or a rule-declared power `net`, with the same shape, `null` cases and stage-entry copy. See "Hard-macro supply pins" below. `macro_pg_pins` — additive (issue #11122): the macro supply-pin contact check and stub outcomes, `null` without `request.power` or without macros — see "Macro supply pins" above. In a `--from-def` response the block is instead **measured** from the supplied DEF (`evidence: "def"`, `pdn`, the placed `tapcell_master`, `straps[]`, `placed`) — see "T1 item-11 evidence from a committed routed DEF" above (issue #11569). |
| `power.split_cuts_drc` | object \| null | Additive field (issue #9239). `null` unless `stage_reached` is `"route"`, the `cell_library` is `gf180mcu_fd_sc_mcu7t5v0` or `gf180mcu_fd_sc_mcu9t5v0`, and an effective `power.connects[].split_cuts` (a preset's `connects` override included) names `Metal3`. Otherwise the seven `klt drc --deck gf180mcu` rules the reported `-split_cuts {Metal3 0.128}` run trips — `via2.width.1`, `via3.width.1`, `metal2.ongrid.1`, `metal3.ongrid.1`, `metal4.ongrid.1`, `via2.ongrid.1`, `via3.ongrid.1` — are run on the final merged `gds_path` (routed top cell, counts only), across the whole routed top **including the PDN**: `deck` (`"gf180mcu"`), `rules_selected`, `rules_checked` (the subset that ran, same order), `rule_counts` (one entry per checked rule, zeros included), `violation_count` (their sum; `null` when no rule ran), `status` and `reason`. `status` is `"violations"` when any rule counted a hit (a `split_cuts deck warning (issue #9239)` entry carries the same counts), `"clean_partial"` when all seven ran and counted none — a selected-rule result, never `"clean"` — and otherwise `"not_checked"` with a `reason` saying what was not covered: a split on another layer, a rule whose layer the GDS does not draw, or a deck error. Whatever was measured is still disclosed. Counts are layout-level and equal a standalone `klt drc <gds_path> --deck gf180mcu --rules <those seven>` on the same GDS. `route_drc_violation_count` is unchanged: still TritonRoute's signal-routing count. See "Split-cut pitch and deck checks" below. |
| `warnings` | array\<string\> | Additive field (issue #2086). Non-fatal conditions a caller must see before trusting this run's numbers; `[]` when there are none, never `null`. Today's producers are the power-delivery audit, the layer-map caveat (issue #4481: `layer_map.resolution == "none"`), the physical-only well overlap (issue #10203: `physical_only_well_overlap.status == "overlap"`, one entry per macro and master naming the count and the first overlap's extent, and pointing at `library.tapcell.row_cut_halo`), the tap and end-cap cells inside a macro `halo`/`keepout` blockage (issue #10925: `power.placed.tapcells_in_blockage` or `endcaps_in_blockage` nonzero, one entry naming both counts, stating that the blockage does not bind `tapcell`, and pointing at `library.tapcell.row_cut_halo`), the row-rail fallback caveat (issue #1985), the supply pins the `"floorplan"` stage left without a net or on the opposite rail (issue #10923: `power.unconnected_supplies.count` or `power.crossed_supplies.count` nonzero, one entry each, naming the count and a bounded sample of `<instance>/<pin>`, or a count unmeasured, naming the reason; like the pin-access caveat it is also written to stderr as the floorplan stage ends, so it is visible when a later stage fails), the Liberty-model caveat (issue #7411), the skipped technology-LEF rules (issue #10982: one entry, when `lef_rule_coverage.skipped_rules` is non-empty, naming them and pointing to the coverage block), the unresolved engine version (issue #10155: `engine_version` is `null` either because no stage log opened with the `OpenROAD <version>` banner and the `openroad -version` probe failed, timed out or printed no version — `engine version unresolved: …` — or because the stage logs name more than one build — `engine version mixed: …`, naming each build and its stage scripts; one entry, appended last, so a driver can refuse a report that does not name a single engine. A `--check --rerun` excludes `engine_version` but not `warnings`, so a fresh run that cannot name its engine where the committed one could shows this entry as drift) and the pin-access caveat (issue #10010: the signal range closes every layer between itself and the cells' pin layer; unlike the others it is also written to stderr **before** the first stage runs, so it is visible when `detailed_route` aborts), the tap-cell gap caveat (issues #10883 and #11917: a `request.power` run whose tap pitch leaves a gap narrower than instantiated or selectable standard-cell masters; it is written to stderr before the first stage runs too, so it is visible when the `place` stage's legalizer aborts, and a `--format json` failure then carries it as `error.tap_gap_risk`, issue #11402 — see "Masters wider than the tap-cell gap"), the below-minimum signal range (issue #10008: `library.route_layers` includes a layer below the platform's minimum signal layer; also written to stderr before the first stage) and the clock findings — the skipped passes of an unconstrained run (issue #5672), the registers no declared clock reaches (issue #10034) and a generated clock's own feedback path, changed by its tree or still violated after repair (issue #10098) — and, on ASAP7, the V3 cuts that still fail `V3.M4.AUX.2` on their M4 landing (issue #12601: `m4_grid_repair.v3_landing_check.cuts` nonzero, one entry naming the rule, the cut count and the deck's marker count, for the `route` stage and `--from-def` alike): a run with no `request.power` (0 tapcells, 0 PDN, 0 fillers), a run whose *supplied* `request.power` produced an incomplete grid, a run whose `power.row_rail.emitted` is `true`, and a run where any stage's Liberty read discarded a timing model (`[WARNING STA-1253]`/`[WARNING STA-1311]`, deduplicated across stages) all warn here — the first two quoting the measured counts, the third stating that the row-rail fallback's horizontal rails are not a complete PDN, the fourth stating that timing groups without a delay model were discarded so the timing numbers may omit the paths launched through them (typically every register-launched path), and the fifth naming the closed layer, an example pin and the range that restores pin access. The macro pin gap warning (issue #10486) adds one entry per gap whose wired macro pins outnumber its routing tracks, naming the edges, the gap in whole GCell rows or columns and the track count; it is written to stderr when the floorplan stage finishes, so it is visible when the route later fails (see "Macro pin gaps"). This is a warning, not a refusal — `status` stays `"ok"` and the exit code stays `0`; the same strings are also written to **stderr** by the CLI in both `--format json` and `--format text`, so stdout stays a single parseable document. See "Measured power delivery" and "Row-rail fallback" below, and `sta.md`'s "Liberty model warnings" for the per-corner `liberty_warnings` block `klt sta` carries. |
| `provenance` | object | The shared envelope block (`docs/json-contract.md`). `deck` names the resolved liberty file (`<cell_library>__<corner>`); `pdk` is `find_pdk()`'s resolved triple; `input` is the content hash of `netlist`, with `input.role: "netlist"` (issue #2027 — this verb pins the gate-level netlist it placed, never a layout stream). |

For a run with an explicit PDN on `sky130_fd_sc_hd`, either gf180mcu 5 V
library, `sg13g2_stdcell`, `sg13cmos5l_stdcell` or an ASAP7 RVT library,
`power.library_rail_labels` (additive; issue #11813 extended it past
Sky130 HD) maps the library's own rail labels — `VPWR`/`VGND` on Sky130 HD,
`VDD`/`VSS` on the others — to the configured net names when the applied
global-connect pin rules establish both bindings unambiguously. An
inconclusive custom pattern yields `null`; other libraries omit the field.
This mapping lets
[`klt erc --pnr-response`](erc.md#generate-a-supply-spec-from-a-routed-block)
generate supply aliases from a saved response.

### ASAP7: deck violations that remain after a successful route (issue #9122)

An ASAP7 block can route successfully, report every post-merge repair, and
still carry real packaged-deck violations. The counts below are two
downstream blocks' measurements, each under the pin it names
(**klayout-tools v0.10.0** for the first, **v0.10.9** for the second):
records to cite for those pins, not a universal residual, a pass/fail
threshold, or a statement about other releases.

**The reported run ([#9122](https://github.com/2AMLogic/klayout-tools/issues/9122)).**
A standard-cell block on the public `asap7sc7p5t_rvt` library, routed with
OpenROAD `26Q3-1510-g6cb3f2b704`, graded with v0.10.0's packaged `asap7.drc`
(SHA-256 `82a03bffe81e6335038cf687333983dde090d4c262f72bc64d4dde7345dddd9f`,
272 rule categories):

- The 0.9.2-routed stream, graded on that deck: **7,972 hits across 8 rules**.
- Re-routed on v0.10.0 with the same seed: **422 hits across 5 rules**. The
  route stage reproduced the 0.9.2 routed DEF byte for byte, so the whole
  difference is the DEF→GDS merge's repair passes. Against the baseline,
  `power_stack_repair` cleared `V4.M4.EN.1`, `V4.M5.EN.2` and `M3.S.2`; the
  enclosure repair reports 6,798 repaired; and the landing-pair extensions
  (`m1_landing_pairs_extended` 5, `m1_landing_pad_wire_pairs_extended` 56)
  took the four tip rules from 214 hits to 153.

In the reported run the deck's residual matched the response rule for rule:

| Deck rule | Hits | `via_pad_trim` reports it as |
| --- | ---: | --- |
| `V1.M1.EN.1` | 269 | `m1_v1_enclosures_remaining` (269) |
| `M1.S.2` | 1 | `tip_check.rules[]` entry (1) |
| `M1.S.3` | 47 | `tip_check.rules[]` entry (47) |
| `M1.S.4` | 104 | `tip_check.rules[]` entry (104) |
| `M1.S.5` | 1 | `tip_check.rules[]` entry (1) |

So the deck's 269 `V1.M1.EN.1` hits are exactly
`via_pad_trim.m1_v1_enclosures_remaining`, and its 153 tip markers are
`via_pad_trim.tip_check`'s 1 / 47 / 104 / 1 in rule order (`M1.S.2` through
`M1.S.5`). Every `V1.M1.EN.1` marker is an 18 × 18 nm box on a placed
`VIA_VIA12` cut. All 104 `M1.S.4` hits are pad-attributed. The reporter
located the 47 `M1.S.3` hits on one tie-cell master, with zero pad-attributed
hits: the same master and count as on the 0.9.2 stream, so cell geometry
rather than a placed `VIA_*` landing, which the repairs here do not address.
(A landing can cause an `M1.S.3` hit on a tie cell whose marker touches no pad,
[issue #12102](#asap7-cut-edge-tip-issue-12102), so a zero pad-attributed count
does not rule one out. Those 47 hits were not re-measured.)

**A second data point: a `--from-def` re-merge at v0.10.9
([#11080](https://github.com/2AMLogic/klayout-tools/issues/11080), reported
2026-12-24).** A small ASAP7 standard-cell block (about 390 µm², roughly
7,500 placed instances, `output_dbu_um` 0.00025) produced by
`klt place-and-route` at klt 0.9.2 and re-merged from its committed routed
DEF on **klayout-tools v0.10.9** (`af426809`) with
[`--from-def`](#merging-a-committed-routed-def---from-def-issue-7721)
(KLayout binary 0.30.12, Python module 0.30.14), graded with that pin's
packaged `asap7.drc` (SHA-256 `82a03bff…`, the hash above). The reporter's
counts, not re-measured here (the block is private):

- The 0.9.2 stream, graded on that deck: `V1.M1.EN.1` 3,253, `M1.S.2` 31,
  `M1.S.4` 9.
- Re-merged on v0.10.9: `V1.M1.EN.1` 16 and 23 tip hits across two rules,
  with `via_pad_trim` reporting `m1_v1_enclosures_repaired` 3,202 and
  `m1_landing_wire_tips_retracted` 0.

For the two families this section tracks, the deck's residual again matched
the response, rule for rule:

| Deck rule | Hits | `via_pad_trim` reports it as |
| --- | ---: | --- |
| `V1.M1.EN.1` | 16 | `m1_v1_enclosures_remaining` (16) |
| `M1.S.2` | 21 | `tip_check.rules[]` entry (21) |
| `M1.S.4` | 2 | `tip_check.rules[]` entry (2) |

Every `V1.M1.EN.1` marker is again an 18 × 18 nm box on a placed
`VIA_VIA12` cut, and `tip_check` attributes 3 of the 23 tip hits to `VIA_*`
landing pads (`via_pad_violations` 3, `router_fill_violations` 0).

`m1_v1_enclosures_remaining` alone does not say which guard refused a
landing: it counts every refused landing, not only those the local M1
spacing check refused, and the response does not report that subset. For
these 16, the reporter replayed the guard on the same routed block
([follow-up on #11080](https://github.com/2AMLogic/klayout-tools/issues/11080#issuecomment-8043249858),
not re-run here) and found all of them refused by spacing. Each had an
enclosure addition that passed the other guards and added no spacing pair,
but a tip marker already in the stream sat in the guard's 75 nm window, with
no edge the wire-tip pass could retract.
[#11085](https://github.com/2AMLogic/klayout-tools/issues/11085) has the
cut-by-cut results and tracks that guard behaviour.

No `route_pin_access` value
([#10349](#detailed-route-pin-access-controls-route_pin_access-issue-10349))
has been measured to prevent either family. Those controls act at route time
only, and `--from-def` runs no OpenROAD, so they cannot change what a
re-merge reports.

<a id="asap7-cut-edge-tip-issue-12102"></a>
**A landing that cuts a library pin edge to a tip (`M1.S.3`, issue
[#12102](https://github.com/2AMLogic/klayout-tools/issues/12102)), repaired at
the merge.** On `TIEHIx1_ASAP7_75t_R` the output pin's lower edge passes 1 nm
over the end of the cell's own obstruction arm, 25 nm above it. That is legal
tip-to-side, because the pin edge is 77 nm long. A `VIA12` M1 pad at x
99–117 nm, y 61–83 nm (cell coordinates) sticks 9 nm past the edge and leaves
32 nm of it: a tip facing the arm's 32 nm tip, which needs 27 nm.
`TIELOx1_ASAP7_75t_R` mirrors it. The router does not see the pair, and the
marker touches no pad (`via_pads` 0, `via_pad: false`).

The merge lengthens the cut edge's free end past 36 nm with a 4.25 × 18 nm
top-level M1 stub, counted in `via_pad_trim.m1_landing_cut_edges_extended`. It
takes an `M1.S.3` pair only when a pad protrudes past one end of one of the two
edges, and adds the stub only when it meets no other conductor, V0/V1 cut,
passive marker or M1 label and leaves the local `M1.W.1` and `M1.S.1`–`S.6`
checks clear. Otherwise the hit stays in `tip_check`. No request field controls
it, and `--from-def` applies it to a committed routed DEF. A pad on the west
end of the same pin faces the obstruction itself (`M1.S.5`, `M1.S.6`); that is
a different shape, which this repair does not change.

Running the via-pad pass over the committed `blocks/asap7-riscv-core`
`cve2_top.gds`, before and after this change on the same input (2026-12-29):
`M1.S.3` went from 77 hits to 0 with `m1_landing_cut_edges_extended` 77, every
other `tip_check` rule count and repair counter was unchanged, only M1 differed
and no M1 polygon was joined or split. Packaged-deck runs on windows reaching
400 nm past each of the 77 stubs differed in `M1.S.3` alone.

<a id="asap7-same-pin-notch-issue-12600"></a>
**A landing pad that re-enters its own pin's notch (`M1.S.5`, issue
[#12600](https://github.com/2AMLogic/klayout-tools/issues/12600)), repaired at
the merge.** On `AO21x2_ASAP7_75t_R` the output pin's arm leaves its foot
31 nm above the foot's lower end, so the foot has a 31 nm edge at x = 294 nm
(cell coordinates) under the arm's underside at y = 69 nm. A `VIA12` M1 pad on
the arm, at x 315–333 nm, y 61–83 nm, hangs 8 nm below the arm and leaves an
8 nm edge facing that foot edge 21 nm away, where `M1.S.5` requires 31 nm.
Landings 9 nm and 18 nm further west give the same pair 12 nm and 3 nm apart.
The router does not see it, and the pad cannot give way: trimmed to the arm it
uncovers the V1 cut (`V1.AUX.1`), and trimmed to the cut it keeps the pair and
loses the cut's enclosure (`V1.M1.EN.1`).

Both edges bound the one pin, so the merge fills the gap between them, the
marker's own box, with top-level M1 and counts it in
`via_pad_trim.m1_landing_notches_filled`. When no extension resolves a tip
pair, the merge checks all four conditions before filling the gap.

- A rectangular pad on a top-level via encloses one V1 cut. Its side must
  overlap one of the two edges for a positive length where they face each
  other. A pad farther along the wire, a single point of contact, a nested
  via, a V0-only pad or a multi-cut pad cannot qualify the notch.
- Both edges belong to the same M1 polygon. The fill must meet no other
  conductor and enclose no hole.
- The fill meets no passive marker, M1 label or cut, except that it may abut
  a V0 or V1 already inside that polygon (here the V0 under the foot and the
  landing's own V1).
- The local `M1.W.1` and `M1.S.1`–`S.6` checks are clear afterwards.

Otherwise the hit stays in `tip_check`. No request field controls it, and
`--from-def` applies it to a committed routed DEF. On `AO21x2` the three
landings, upright and mirrored, each went from one `M1.S.5` marker to a
clean deck run. This held for the library cell with all its layers and for
the M1 fixture in `tests/test_place_and_route_via_tip_notch.py`. The
2027-01-02 runs used KLayout 0.30.12 and the packaged `asap7.drc`
(SHA-256 `8f7edc4d0b4926d1234bd3d39d54a37a9fddd58779f620707a187453b8b6095d`).

The rule is not specific to `M1.S.5`. A pad that faces its own conductor
across a notch is filled the same way when the pair is `M1.S.2` or `M1.S.4`,
which covers the `AOI21xp33` shape of the pin-flange class below and a routed
notch whose lip cannot be extended
(`tests/test_place_and_route_via_pad_neighbors.py`). A pair whose two edges
are on different conductors is never filled.

Running the via-pad pass over the committed `blocks/asap7-riscv-core`
`cve2_top.gds` with `via_pad_max_placements` raised, before and after this
change on the same input (2027-01-02): `m1_landing_notches_filled` 156, with
`M1.S.2` 572 → 448 (pad-attributed 124 → 0), `M1.S.4` 1,543 → 1,542 and
`M1.S.5` 31 → 0. No `tip_check` rule count rose and `M3.S.2` was unchanged.
M1 kept its 165,551 polygons and no holes, so nothing was joined, split or
enclosed, and V1 was unchanged. `m1_v1_enclosures_repaired` fell from 65,554 to
65,399 with `m1_v1_enclosures_remaining` unchanged at 1,383; in the fixtures
a fill is also its cut's missing enclosure. The other repair counters were
unchanged.

**A landing pad's overhang on a library pin: the pin-flange tip class (issue
[#11090](https://github.com/2AMLogic/klayout-tools/issues/11090)), an accepted
remainder where the overhang faces another pin.** The reporter of the second data point read its 23 tip markers
one by one in the merged GDS. Each lies inside one library cell instance,
with a placed `VIA_VIA12` within 60 nm, and at that pin none had a merge-time
repair. The class is recorded here as a remainder of the routed stream:
`tip_check` reports it, `via_pad_trim` leaves the pairs that face another pin,
and the place to prevent them is the router's choice of landing. The third
shape below faces its own pin, and since
[issue #12600](#asap7-same-pin-notch-issue-12600) the merge fills that notch.

*How the landing gets there.* An 18 nm cell pin bar has an edge, not its
centre, on an M1 track (site 54, M1 pitch 36). Pin access centres the V1 cut
on the track, and the tech LEF's `VIA12` M1 pad (18 × 22 nm) is as wide as
the cut across the bar, so it reaches 9 nm past it. On the public
`NAND2xp33`, `NOR2xp33` and `AOI21xp33` that overhang lands in one of two
ways (the reporter's reading, cell coordinates of the upright row; all
figures ASAP7):

| Markers | Cell, rule, marker box | The two facing edges |
| ---: | --- | --- |
| 20 | `NAND2xp33`, `M1.S.2`, 1 × 18 nm, touches no pad | the output pin's flange edge, which the overhang cuts from 37 nm to 28 nm, 18 nm from the input pin's 37 nm bottom edge (25 nm required) |
| 2 | `NAND2xp33`, `NOR2xp33`, `M1.S.4`, 27 × 2 nm, pad-touching | the output landing pad's 20 nm overhang edge and the 16 nm stub of the input pin's edge below its own landing pad, 27 nm apart (31 nm required) |
| 1 | `AOI21xp33`, `M1.S.2`, 9 × 24 nm, pad-touching | the A2 landing pad's overhang edge and the underside of the same pin's arm, 24 nm apart (25 nm required); filled at the merge since #12600 |

In the library the first row's two edges are 37 nm side edges 18 nm apart, a
legal `M1.S.1`; the landing is what turns the flange edge into a tip edge.
`NOR2xp33` draws a longer flange below its output bar, 77 nm after the cut,
so it shows only the second marker.

*Why the first two shapes survive the merge.* The 18 × 22 nm M1 pad around
the 18 × 18 nm cut leaves at most 2 nm per side, so the shrink pass has no
excess pad to remove. For `M1.S.2` and `M1.S.4`, the landing extension
requires a complete side of a placed pad, as drawn in its `VIA_*` master.
The pad-free pair consists of two library edges. In each pad-touching
pair, the pad has merged into its pin and only part of its side faces the
other edge. All three shapes also lack the top-level wire end that the
wire-tip pass could retract. The notch fill needs both edges on one
conductor: that holds for the `AOI21xp33` pair, which it fills, and not for
the other two, whose edges belong to two pins. The enclosure fallback can
still extend M1 beside a cut where the addition preserves those edge pairs.

*Why not a repair that moves or adds metal.* One M2 track further along the
bar the output landing leaves the flange edge whole and reports nothing; but
on the track where the input pin is landed the two overhangs face each other
18 nm apart, a new `M1.S.4` pair (18 × 22 nm). Moving a landing is a new
route for its net's M2 wire, chosen against the neighbour's landing: a
router's decision, not an edit a merge that reads a committed DEF can make.
Lengthening the flange would require extending the library conductor
towards other pins and cuts inside a placed cell. Adding the cut's missing
enclosure leaves that flange edge in place.

*Why not a route-time rule.* Keeping a landing off the track beside a flange
edge, and off a track that faces a neighbour's overhang, is where the fix
belongs. `detailed_route` takes only the five
[pin-access controls](#detailed-route-pin-access-controls-route_pin_access-issue-10349),
none of which judges an access point by the deck's length-conditioned rules,
and TritonRoute's rule set does not carry them (#4495). Deck-aware
access-point selection remains future work; until it exists, expect this
class in a routed ASAP7 block and read it from `tip_check`.

*Reading the markers.* The reporter's block had `via_pad_violations` 3
across 23 markers. On the other 20, `via_pad: false` means that neither
reported edge touches the M* pad of a `VIA_*` cell, although the landing
shortened the flange. Routed wire tips (#6992) and router-fill pairs can
also read `via_pad: false`. To identify the flange case, inspect merged M1
under `box_um`. In the reported examples the gap lies between two library
conductors. A `VIA_VIA12` within 60 nm lands on one of them, and its pad
shortens the flange edge that faces the other conductor.

*The fixture.* `tests/test_place_and_route_via_tip_pin_flange.py` carries
the public library's own M1 outlines for the four pins the markers sit on
-- `NAND2xp33`'s and `NOR2xp33`'s output pin, the input pin and
`AOI21xp33`'s A2 pin, in nm, traced at the library's commit `97f13d43`; the
library itself is not vendored -- and places the tech LEF's `VIA12` at the
issue's landings, as top-level instances. The pins alone report clean. With
the landings, `tip_check` reports the three marker shapes in the table,
in both upright and flipped rows. Two of the three `M1.S.2` pairs are
pad-free. The remaining `M1.S.2` pair, which is the `AOI21xp33` notch, and the
one `M1.S.4` pair touch pads.

Both rows were re-measured on 2027-01-02 before and after `trim_via_pads`
with the [#12600 notch fill](#asap7-same-pin-notch-issue-12600), KLayout
0.30.12 and the same packaged `asap7.drc` (SHA-256 `8f7edc4d…`). The second
row uses all six variants from #11090 with the public cells and top-level
via instances.

| Geometry | `M1.S.2` before → after | `M1.S.4` before → after | `V1.M1.EN.1` before → after |
| --- | ---: | ---: | ---: |
| Pin-outline fixture (each orientation) | 3 → 2 | 1 → 1 | 2 → 0 |
| Six public-cell variants | 4 → 3 | 3 → 3 | 4 → 0 |

The #11085 enclosure fallback adds 2 nm of M1 beside the B cut in the fixture, and
the fill of the `AOI21xp33` notch (`m1_landing_notches_filled` 1) is also the
A2 cut's missing enclosure. Together they clear both enclosure markers and
the A2 pin's `M1.S.2`. The other three tip boxes and their `via_pad` flags
survive, and the deck reports no other rule. The six-variant stream likewise
loses only the `AOI21xp33` box and keeps six tip boxes, three pad-touching
`M1.S.4` and three pad-free `M1.S.2`. The pad-shrink, landing-pair extension
and wire-tip retraction counters are zero on both geometries.

**Why a refused edit remains.** Both enclosure counters cover only eligible
placements: top-level instances of a `VIA_*` master whose one rectangular V1
cut is enclosed by one rectangular M1 pad. For each one
`place_and_route_via_enclosure.repair_m1_v1_enclosures` tries the four M1
additions that give a complete 5 nm side and the 2 nm opposite side along
either axis, and draws the first whose box meets exactly one M1 conductor (it
can only merge with the landing's own, never bridge two), meets no other cut
(V0 or V1), passive marker or M1 label, and leaves the local M1 width and
spacing clear. A landing with no attached cell or route metal beyond its own
pad is never extended. A refused landing is counted in
`m1_v1_enclosures_remaining` and stays a deck marker. The public fixture in
`tests/test_place_and_route_via_enclosure.py` shows both outcomes. A
`VIA_VIA12` whose 18 × 18 nm pad encloses an equal cut, with a wire on its
left, gains only the 2 nm right end (`m1_v1_enclosures_repaired` 1,
`m1_v1_enclosures_remaining` 1 for its bare sibling), and the packaged deck
drops exactly that landing's `V1.M1.EN.1` marker. With an M1 neighbour, a
V0, a V1, a resistor marker, a capacitor marker or an M1 label on each
candidate site, it gains nothing (`repaired` 0, `remaining` 2) and its M1 is
unchanged. The same guards apply to tip extensions. Extending a landing for
`M1.S.2` or `M1.S.4` requires a complete side of the landing.
`tests/test_place_and_route_via_tip_repair.py` leaves an `M1.S.4` pair in
`tip_check` with `m1_landing_pairs_extended: 0` when a V0 sits on each side
the landing could grow toward, and on the public UCIe slice all 24 `M1.S.4`
markers stayed, no candidate passing the guards (extending a landing alone
trades `M1.S.4` for `M1.S.2`; extending the facing cell edge would touch a
V0 cut), as reviewed in
[PR #7828](https://github.com/2AMLogic/klayout-tools/pull/7828). An `M1.S.5`
notch does not need a complete side: the routed lip can grow when it faces
just part of a recessed pad side. In
`test_routed_notch_opposite_exposed_part_of_via`
(`tests/test_place_and_route_via_pad_neighbors.py`), a lip opposite 9 nm of
exposed pad gains one extension (`m1_landing_pad_wire_pairs_extended` 1) and
loses its target `M1.S.5` marker. If a V0 cut, passive marker or M1 label
blocks the extension, or the pad's cut is inset, the merge instead fills
the notch (`m1_landing_notches_filled` 1). The fill clears both `M1.S.5`
and the cut's enclosure violation. With a nested via, M1 stays unchanged
and the marker remains. With a split wire, the edges belong to separate
conductors, so the marker remains even though the enclosure repair adds
a 3 nm strip above the cut (`m1_v1_enclosures_repaired` 1).

**The paired case (issue #9335): a tip marker that blocks the enclosure.**
The two refusals can be one failure. The enclosure check is "no local M1
violation", not "no new one", so a tip pair in its 75 nm window refuses
every enclosure addition, and in the measured case none of the four can
clear it: each adds at most 7 nm to an 18 or 22 nm face, which stays short
of the deck's long-edge class. The tip repair refuses the same pair when the
landing's face alone only trades `M1.S.4` for `M1.S.2` and the facing wire's
end cannot widen into occupied tracks. `V1.M1.EN.1` and `M1.S.4` then stay
together although each has a legal fix on its own. Once both add-only
repairs settle, `place_and_route_via_tip_repair.repair_m1_landing_wire_tips`
revisits a landing the enclosure pass left refused by spacing whose
unresolved pair's other edge is the short end (36 nm or less) of a top-level
wire: that end is retracted by the smallest amount that leaves the local M1
width and spacing clear, starting at the deck's own threshold for the pair
in 1 nm steps and at most 36 nm further, and the loop then lets the
enclosure pass extend the landing. The end is cut back only when the strip
removed is a dangling tip: it lies entirely in that one conductor, meets no
cut (V0 or V1), passive marker, M1 label, library-cell M1 or other
conductor, and what it leaves is one polygon still above the deck's 504 nm²
minimum M1 area, so no net changes (the cut keeps the wire's own net
property). A long facing edge is a wire's side, via metal is never a wire,
and a bare pad is refused for carrying no route rather than by the pair;
none of them is touched. The committed fixture in
`tests/test_place_and_route_via_tip_repair_paired.py` is the measured case: an
18 × 18 nm cut whose 22 nm cut-flush face looks at an 18 nm wire end across
22 nm, both neighbouring tracks occupied. The packaged deck reports exactly
`V1.M1.EN.1` and `M1.S.4` on it and both add-only repairs leave it unchanged
(`m1_landing_wire_tips_retracted` 0); the new pass gives the wire back 9 nm,
the 31 nm narrow-tip minimum, the enclosure pass then adds the landing's
missing 5 nm side, and the deck reports nothing
(`m1_landing_wire_tips_retracted` 1, `m1_v1_enclosures_repaired` 1,
`m1_v1_enclosures_remaining` 0), in every placement orientation, with every
extracted net unchanged. With a pin label, a V0 or a V1 on the tip, with the
wire inside a library cell, or with a long wire side facing the landing, M1
is unchanged and the refusal stays visible: the counter reads 0,
`m1_v1_enclosures_remaining` 1 and `tip_check` keeps the marker.

**A tip marker no pass can change (issue #11085).** The enclosure check
stays "no local M1 violation", not "no new one", because that is what gives
the retraction its turn: a landing the relaxed check repaired would leave
`blocked`, and the tip facing it would stay. The committed fixture
`tests/test_place_and_route_via_tip_repair_paired.py` pins that order: with a
wire end 22 nm above the landing, the tip is still cut back and the deck is
clean. But when the marker in the window is between two pins of one master,
or between a landing pad's edge and a different pin's edge, neither add-only
repair takes the pair and no top-level wire end faces the landing, so the
refusal never lifts although the enclosure addition is legal on its own
([reported in #11085](https://github.com/2AMLogic/klayout-tools/issues/11085)
on a routed block that is not shareable and was not re-measured here). So the
relaxed check runs as a fallback only: once the pair repair, the strict
enclosure repair and the tip pass all change nothing, the enclosure repair
runs once more refusing only the `M1.W.1` or `M1.S.1`–`S.6` pair an addition
creates or changes -- the pairs the window holds after the addition, less the
ones it held before -- and the loop then rechecks the strict repairs. A
marker already in the window no longer blocks. The conductor and
protected-site guards are unchanged, and an addition that creates or changes
a pair is still refused, check by check. The landing-pair and wire-tip
repairs keep the strict check, where it is also the only proof that their
target pair is gone. No report field changes meaning: such a repair counts in
`m1_v1_enclosures_repaired`, and the marker stays in `tip_check`. The
committed reproduction (`tests/test_place_and_route_via_enclosure.py`) is a
`VIA_VIA12` landing whose cut overhangs its pin by 5 nm above an `M1.S.2`
pair between two pins of one master. The strict repair refuses it
(`repaired` 0, `remaining` 1); through `trim_via_pads` the fallback adds the
2 nm its right side is short of (`m1_v1_enclosures_repaired` 1,
`m1_v1_enclosures_remaining` 0, `m1_landing_wire_tips_retracted` 0), and the
packaged deck reports `V1.M1.EN.1` and `M1.S.2` before and the same
`M1.S.2` after. In the split-wire case of
`test_routed_notch_opposite_exposed_part_of_via`, the pad likewise gains
its 5 nm enclosure while the lip keeps its `M1.S.5` marker. The deck
reports no new marker.

The reported block's geometry was not available here, so which guard left
each of its 269 remaining placements short is not attributed:
`m1_v1_enclosures_remaining` counts the eligible placements that remain short
after repair, not why. A landing the router's pin access placed cut-flush
against its pin bar is one documented source of such placements (#10349); see
[Detailed-route pin-access controls](#detailed-route-pin-access-controls-route_pin_access-issue-10349).
The 153 tip hits carry no refusal count at all; see
below.

**Read the three levels separately.** `m1_v1_enclosures_remaining` counts
eligible single-cut placements still short of the enclosure after repair; it
is the only one of the three that tracks refused edits.
`tip_check.rules[].violations` counts residual geometry: the tip hits still in
the merged GDS after every repair, not edits that were attempted and refused.
`m1_landing_wire_tips_retracted` (issue #9335) is an edit count like the two
extension counters -- wire tips actually cut back -- and says nothing about
the landings whose tip carried a connection and stayed as it was. A tip hit
can have no eligible repair at all. The public wire-only fixture
(`test_pad_free_wire_tips_stay_reported`, run through `trim_via_pads`) keeps
its one `M1.S.4` hit with `via_pads` 0 and `m1_landing_pairs_extended` 0,
because no placed `VIA_*` landing sits on it. In the pin-flange case above,
20 of the 23 reported markers read `via_pad: false` even though a placed
landing caused them. When those 47 `M1.S.3` hits were
reported the repair loop considered only `M1.S.2`, `M1.S.4` and `M1.S.5`, so
they were not rejected edit attempts either; it now also takes an `M1.S.3` pair
whose edge a pad cut ([issue #12102](#asap7-cut-edge-tip-issue-12102)). For
tips, report how many hits remain (`violations`) and how many touch pads
(`via_pads`, the per-rule subset that touches a placed `VIA_*` landing):
attribution, not a repair or refusal count. None of the three is a deck run. `tip_check` covers only the tip family on
`M1`–`M3` and the enclosure counters only eligible placements, so `klt drc` on
`gds_path` is the verdict.

**Grade your own routed GDS** with the DRC guide's packaged-deck invocation
([ASAP7 deck](drc.md#asap7-deck---engine-klayout-issues-2760-2810-2811)):

```bash
klt drc <routed>.gds --engine klayout \
    --deck-file "$(klt deck path --deck asap7 --format json | jq -r .path)" \
    --expect-rule-categories 272 --format json
```

`klt deck path --deck asap7` prints the installed deck's absolute path, so
this works from a wheel or `uv tool` install, not only a source checkout.
Exit `3` is `status: "violations"`: the deck ran to completion and found
violations, which is what both streams above returned. It is not an
application error (exit `1`), the exit `--expect-rule-categories 272` produces
if the deck silently drops a category. `rule_counts` gives the hits per rule;
`provenance.klt_version` and `provenance.deck.content_hash` record which
release and deck they belong to. Cite this note with those two values (for
v0.10.0, the hash above) to record the residual as a deck-versus-flow
disagreement for that pin.

## As-built netlist (`verilog_path`, issue #996)

The `"route"` stage writes an OpenROAD `write_verilog` netlist to
`<output_dir>/<hdl_toplevel>.v`, immediately after its `write_def`, from the
same linked design. `verilog_path` names it.

**Input-port net names.** `write_verilog` writes an `assign` for an output
port whose net has a different name, but not for an input port, so the loads
on such a net come out undriven. Linking a hierarchical netlist (or one with
`assign` aliases) can produce exactly that: a submodule that passes input
`in_i` through to the wire `bus` leaves the merged net named `bus`. The
`"floorplan"` stage therefore renames the net of each input or `inout` port to
the port's name, right after `link_design`. DEF, `verilog_path`, SPEF and
every later report then call that net `in_i[0]` rather than `bus[0]`, and an
output fed by it is written as `assign z_o[0] = in_i[0];` (issue #11804). The
request netlist is linked unchanged and instance names are untouched, so
`request.macros[]` and `instance_groups` references resolve as before. When
two input ports share one net only one can name it, and the audit below
refuses the other.

Before returning `verilog_path`, the command checks routed DEF pins whose
`+ NET` name differs from the pin name. For example, if the DEF connects
input `in_a[0]` to `bus_w[2]`, the Verilog must show that `in_a[0]` drives
`bus_w[2]`. For an output, the internal net must drive the port. This catches
connections OpenROAD can drop when flattening a feedthrough submodule.
The audit checks each port bit's declared direction and follows continuous
assignments through to the DEF net. A competing driver anywhere on that path
invalidates the binding. The audit counts supply nets and treats instance
pins as possible drivers unless the loaded cell or macro LEF identifies them
as inputs of an external cell. A one-way assignment cannot establish a
bidirectional binding. Names compare in the Verilog parser's spelling,
following OpenROAD's writers: a DEF name's trailing index is a vector bit
unless its closing bracket is escaped, and every other bracket or backslash is
part of the name. So the DEF net `io_addr[0]134` matches `\io_addr[0]134 `,
and `u1.w[3]` matches bit 3 of the vector `\u1.w `. A bus bit (`bus[0]`)
never matches the escaped identifier `\bus[0]`.
If the command cannot verify a renamed binding, it exits 1 with
`error.step` set to `verilog_port_bindings` and lists the affected pins and
their DEF nets in `error.message`. The audit also runs on resumed routes.
The exported Verilog is left as written by OpenROAD.

**Why it exists.** This command inserts and modifies cells: TritonCTS builds
a clock tree (`clock_tree_synthesis`), `repair_design`/`repair_timing` insert
buffers and swap gates for higher-drive-strength variants, and
`repair_antennas` inserts diodes. None of that is visible in `klt
synthesize`'s netlist, which is produced *before* place-and-route runs. So
using the synthesis netlist as the reference for a gate-level LVS against the
routed GDS produces mismatches that are not defects and that `klt lvs` cannot
attribute — in one real run, 40 of ~720 instances (35 CTS/timing-repair cells
plus 5 drive-strength resizes under unchanged instance names). `verilog_path`
is the netlist that actually corresponds to `def_path`/`gds_path`, and is
what a golden-reference LVS run should build its reference from.

Typical use:

```bash
klt place-and-route pnr_request.json --format json   # -> verilog_path, gds_path
klt extract "$gds_path" --deck sky130 --abstract-cells 'sky130_fd_sc_hd__*' \
  --def-net-names -o layout.spice                    # layout side
# reference side: klt lvs itself converts $verilog_path (reference.form:
# "gate-level-verilog"), not klt synthesize's pre-place-and-route netlist
klt lvs lvs_request.json
```

`klt lvs` compares SPICE netlists, and `klt extract --abstract-cells` emits
a hierarchical SPICE subcircuit netlist for the layout side.
`verilog_path`'s gate-level Verilog itself is not SPICE — set
`lvs_request.json`'s `reference.form` to `"gate-level-verilog"` (issue
#1336; see `docs/cli/lvs.md`'s "Digital gate-level LVS" section) to have
`klt lvs` convert it to the matching SPICE reference in-process before
comparing. `scripts/place-and-route-smoke.sh` runs exactly this sequence
per design, as a stage of the `workflow_dispatch` place-and-route smoke
job. Note the scope of that verdict: `verilog_path` carries no power
connectivity, so the compare proves *signal* connectivity only — see
`docs/cli/lvs.md`'s "No power/ground pins" note.

**Flags.** The command is written plain: `write_verilog <path>`.
`-include_pwr_gnd` is deliberately not passed, matching ORFS's own
`6_final.v` and keeping the artifact directly diffable against `klt
synthesize`'s netlist (which likewise carries no VPWR/VGND connections —
power comes from the LEF/DEF grid, not the netlist). `-remove_cells
[find_physical_only_masters]` is not passed either: this flow inserts no
fill/tap/endcap cells, so it would be a no-op that only risks dropping a real
cell. Antenna diodes are real instances present in the routed GDS and are
kept. `-sort` is ignored by OpenROAD itself (`utl::warn STA 2065`).

**`"route"` only, never `"cts"`.** The artifact exists to be the netlist
counterpart of a routed layout, and `"route"` is the only stage that produces
one. A `"cts"`-stage netlist would describe a state no shippable layout
corresponds to (it predates `repair_antennas`'s diode insertions) and would
need a second response field with no `def_path`/`gds_path` to pair with.
`verilog_path` therefore follows those two fields exactly.

## Abstract LEF and timing model of the routed block (`macro_views`, issue #11141)

A request carrying `"macro_views": true` also writes the views a larger
design needs to use the routed block as a hard macro, into the run's output
directory:

| File | Written by | Response key |
| --- | --- | --- |
| `<hdl_toplevel>.abstract.lef` | OpenROAD `write_abstract_lef` | `macro_views.lef` |
| `<hdl_toplevel>.timing.lib` | OpenROAD `write_timing_model` (`-library_name <hdl_toplevel>.timing`, the file stem; `-cell_name hdl_toplevel`), at `pdk.corner` | `macro_views.lib` |
| `<hdl_toplevel>.timing-estimate.lib` | the `route` session's `write_timing_model`: the global-routing estimate `timing.lib` is published from without `post_route_spef`, as OpenROAD wrote it | none (not for a parent) |
| `<hdl_toplevel>.timing_models/<hdl_toplevel>__<corner>.lib` | `write_timing_model` (`-library_name <hdl_toplevel>__<corner>`, `-cell_name hdl_toplevel`), once per corner `pdk.sweep_corners` covers (issue #11290) | `macro_views.timing_models[]` |

The LEF `MACRO` and every Liberty `cell` are named `hdl_toplevel`. The files
are what a parent request's [`macros[]`](#hard-macro-placement-requestmacros)
entry takes: `lef` is the LEF, `gds` is this run's `gds_path`, and `lib` is
the per-corner map `{"<corner>": "<timing_models[].lib.path>"}` built from
`timing_models[]` — `{"default": "<hdl_toplevel>.timing.lib"}` where the
sweep was not used.

```json
"macro_views": {
  "cell_name": "ctr",
  "lef": {"path": ".../ctr.abstract.lef", "content_hash": "sha256:..."},
  "lib": {
    "path": ".../ctr.timing.lib",
    "content_hash": "sha256:...",
    "liberty_check": {"status": "pass", "finding_count": 0, "findings": []}
  },
  "liberty_corner": "tt_025C_1v80",
  "parasitics_source": "post_route_spef",
  "timing_models": [
    {
      "corner": "ss_100C_1v60",
      "lib": {"path": ".../ctr.timing_models/ctr__ss_100C_1v60.lib", "content_hash": "sha256:..."},
      "parasitics_source": "post_route_spef",
      "liberty_check": {"status": "pass", "finding_count": 0, "findings": []}
    },
    {
      "corner": "tt_025C_1v80",
      "lib": {"path": ".../ctr.timing_models/ctr__tt_025C_1v80.lib", "content_hash": "sha256:..."},
      "parasitics_source": "post_route_spef",
      "liberty_check": {"status": "pass", "finding_count": 0, "findings": []}
    }
  ]
}
```

- The key is **absent** when the request does not set the field (the stage
  scripts are then unchanged too), and `null` when `stage_reached` is not
  `"route"`.
- `liberty_corner` names the Liberty corner the `lib` model was built at: the
  run's own `pdk.corner`. With `pdk.rebuild_corners`, each `corner_runs[]`
  entry writes and reports its own views under `<corner>/`.
- `parasitics_source` says what the model's wire delays come from. With
  [`post_route_spef: true`](#post-route-spef-sta-post_route_spef-issue-948)
  the model is written in the `read_spef` session (`"post_route_spef"`);
  incomplete net annotation there adds a `warnings[]` entry. Otherwise it is
  published from the `route` stage session's estimate and labelled
  `"global_routing_estimate"`: do not read it as a post-route measurement.
- With any [boundary data constraint](#boundary-data-constraints-input-transition-driving-cell-output-load-issue-11785)
  (issue #11785), neither stage session writes a timing model. After the
  stages, one more session without those constraints writes `lib` (from the
  SPEF with `post_route_spef`, else `timing-estimate.lib`, which `lib` is
  published from). `--resume` writes it again.
- The views describe the **routed OpenROAD database**. Repairs that
  the DEF-to-GDS merge applies to `gds_path` afterwards (minimum-area
  patches, via-pad trims and the like) are not in the LEF.
- Comment lines in the LEF, and `date`, `revision`, `comment` text and
  comment lines in a Liberty file, are blanked or removed as the files are
  written, so an unchanged block hashes the same on a re-run.
- The `route` stage removes earlier views before it runs, whether or not the
  new request asks for them, so old views never sit beside a new layout. When
  views are requested, its checkpoint includes the abstract LEF and
  `<hdl_toplevel>.timing-estimate.lib`, even if the SPEF pass is enabled.
  `--resume` can rebuild the published `<hdl_toplevel>.timing.lib` from the
  checkpoint or the SPEF pass without re-running `route`
  (see [Skipping the `post_route_spef` pass on resume](#skipping-the-post_route_spef-pass-on-resume-issue-11401)).
- Only this design's files are removed. Its per-corner models sit in a
  directory of their own, `<hdl_toplevel>.timing_models/`, so no other design
  writing to the same output directory can name them: a flat
  `<hdl_toplevel>__<corner>.lib` could be, for one, the `timing.lib` of a
  design called `<hdl_toplevel>__<name>`.
- `--backend batch` runs the request unchanged on the fleet and copies the
  views back; a runner too old to know the field rejects the request.
  `--from-def` rejects it (there is no routed database to write from).

[Cheap `--check`](#cheap-mode-default) re-hashes every file.

### Per-corner timing models (`timing_models`, issue #11290)

A parent that sweeps corners needs a model of the *same* routed block at
each of them. `timing_models[]` holds one entry per corner the sweep covers
— the same corners, in the same order, as the response's
[`corners[]`](#per-corner-breakdown-corners-and-request-scoped-sweeping-pdksweep_corners-issue-1092)
— and `[]` when nothing is swept (`pdk.sweep_corners: []`). Each entry's
`corner`, `lib` (`{path, content_hash}`), `parasitics_source` and
`liberty_check` describe one `<hdl_toplevel>__<corner>.lib` in
`<hdl_toplevel>.timing_models/`.

- **One session per corner, one layout.** After the stages (and after the
  `read_spef` session, where the SPEF comes from), one more OpenROAD session
  per swept corner reads the routed checkpoint with that corner's
  standard-cell and `macros[].lib` Liberty, the clock, and — with
  `post_route_spef` — the one SPEF every entry shares; otherwise a
  global-routing estimate as for `lib`, labelled the same way. So the files
  differ by the Liberty (PVT) each was built with, never by an interconnect
  RC corner: one extraction feeds them all, and the first run pays
  `len(sweep_corners)` extra engine launches (about two seconds each on the
  `gcd` worked example).
- **Only the swept corners.** A corner the sweep leaves out gets no model,
  `pdk.corner` included: `lib` is that corner's model. An omitted
  `pdk.sweep_corners` sweeps every shipped corner, so it models every
  shipped corner.
- **Finished, and checked against the LEF.** Every Liberty file this
  command writes is rewritten first: OpenROAD's `area` attribute gets the
  `;` it omits, and a `pg_pin` group is added for each power or ground pin
  the abstract LEF declares (`write_timing_model` writes the signal pins
  only). Each model, `lib` included, is then checked — `klt liberty check
  <file> --lef <abstract.lef>` ([`liberty.md`](liberty.md)) plus the
  output-transition-table check a parent runs on `macros[].lib` (issue
  #10204) — and the verdict is its `liberty_check`: `status`, `finding_count`
  and `findings[]` (`{code, message}`). A model that fails is reported, not
  refused: the run still succeeds, a `warnings[]` entry names the model and
  the findings, and the parent's own pre-flights still apply. Each file's stem
  is the `library` it declares, which is what `klt liberty check` requires, so
  `lib` declares `<hdl_toplevel>.timing`; its file name and `cell` are
  unchanged.
- **Stale and resumed runs.** Before `route` runs, this design's earlier
  per-corner models are removed whether or not the new request asks for them
  or sweeps the same corners. They are written after the stages, like the
  `read_spef` session's model, so `--resume` reuses `route` without them and
  regenerates them. Each invocation removes them again before the sessions
  run, so a session that writes nothing is an error, never a pass on an
  earlier file.
- **Corner names.** Any corner name that can be part of a file name is
  accepted, and writing, `--check` and search publication map it to the same
  file; one with a path separator is an error.
- **Two levels deep.** A parent that places the block twice takes the same
  `lef`, `gds` and `lib` in both `macros[]` entries. The merged GDS holds
  the block's master once with two instances, and the library masters the
  child's GDS carries alongside it are recognised as the copies the
  standard-cell view already merged
  — see [`macros[].gds`](#hard-macro-placement-requestmacros).
  `tests/test_place_and_route_macro_views_live.py` runs that composition on
  the real engine: a leaf, a child that places it, and a parent that places
  the child twice.

## Power delivery (`request.power`, issue #1091)

Before this field existed, this command's generated Tcl never called
`global_connect`/`pdngen` and never inserted tapcells or filler cells: the
routed DEF it wrote had no `SPECIALNETS` section at all, every standard
cell's `VDD`/`VSS` LEF pin belonged to no net, and cell rows were
discontinuous wherever placement left a gap. `target_stage: "route"`
returning `status: "ok"` therefore meant "signal routing completed," not
"this design has been placed and routed" in the sense a caller taking
`def_path`/`gds_path` onward would assume — DRC (well/substrate ties, rail
continuity), LVS (power nets in the reference netlist), and any real handoff
all need power delivery first.

The optional `request.power` block closes this gap. Net names for the
power/ground rails (`power_net`/`ground_net`, default `"VDD"`/`"VSS"`) plus
the PDN strap geometry (`straps[]` — `layer`/`width_um`/`pitch_um`, plus
optional `offset_um`/`spacing_um`/`followpins`/`extend_to_boundary`, listed
bottom-to-top) drive,
at the end of the `"floorplan"` stage (immediately after
`place_macro`/`make_tracks`, before that stage's own `write_db`):

1. `tapcell` — well/substrate ties, using the per-library master + distance
   this command already knows (sourced the same verified-not-guessed way as
   the CTS buffer/routing-layer-range/antenna-diode tables, each cited next to its definition in `place_and_route.py`). **Omitted entirely** for a
   standard-cell library that verifiably ships no tap or endcap cells at
   all (`_NO_TAPCELL_LIBRARIES`; `sg13g2_stdcell` and `sg13cmos5l_stdcell`
   are its members — see below) or when `library.tapcell` is `null`.
   With a tap master, `tapcell` also cuts the rows around hard macros and
   places any requested end caps. With macros and no tap master, `cut_rows`
   runs on its own (see "Row cut around a hard macro" below).
2. `add_global_connection` (one call per pin-pattern rule of the effective
   library table and one per `power.global_connections[]` entry, those naming
   a `net` ahead of the table and the rest behind it — see "Hard-macro supply
   pins" below) + `global_connect` — wiring every standard cell's PG pin to
   the named power/ground net.
3. `set_voltage_domain` + `define_pdn_grid` + `add_pdn_stripe` (one per
   requested strap, plus `-spacing` when that strap's own `spacing_um` was
   given and `-extend_to_boundary` when its `extend_to_boundary` is set) +
   `add_pdn_connect` (between each consecutive strap pair, plus
   `-max_columns`/`-ongrid`/`-split_cuts` for any pair named in
   `power.connects[]` — see "Strap spacing and via-stack tuning" below) +
   `pdngen` — the strap/rail grid itself.

...and, at the end of the `"route"` stage (immediately after the
antenna-repair loop, before `write_def`):

4. `filler_placement` — closing every row gap, using the per-library filler
   masters this command already knows.
5. A second `global_connect` — wiring the newly-placed filler instances'
   own PG pins, mirroring OpenROAD-flow-scripts' own
   `flow/scripts/final_connect.tcl`, whose own comment states exactly why:
   "Ensure all OR created (rsz/cts) instances are connected."

This insertion ordering mirrors OpenROAD-flow-scripts' own stage sequence
exactly (`flow/scripts/tapcell.tcl` → `pdn.tcl` → global placement;
`detail_route.tcl` → `fillcell.tcl` → `final_connect.tcl`).

`request.power` omitted (the default) preserves prior behavior for this
full, caller-configured PDN exactly — no tapcells/fillers, and the
response's `power` field reports that nothing here ran. It is **not**,
however, `SPECIALNETS`-free any more: see "Row-rail fallback" below for the
one deliberate exception (issue #1442).

**Strap spacing and via-stack tuning (issue #1133).** Sourcing strap geometry
from a real platform's own PDN config is only useful if the request can
actually reproduce that config — and two pieces of it previously had no
expressible field: the paired power/ground stripe spacing on a single layer,
and the via-stack tuning between two strap layers. Concretely, gf180's own
`flow/platforms/gf180/openROAD/pdn/pdn_grid_strategy_9t_6M.cfg` reads:

```tcl
add_pdn_stripe  -grid {block} -layer {Metal4} -width {4.480} -spacing {0.56} -pitch {44.8} -offset {22.4}
add_pdn_connect -grid {block} -layers {Metal1 Metal4} -max_columns {5} -ongrid {Metal2 Metal3 Metal4} -split_cuts {Metal3 0.128}
add_pdn_connect -grid {block} -layers {Metal4 Metal5}
```

`power.straps[].spacing_um` closes the first gap (→ `-spacing`), and
`power.connects[]` closes the second: each entry names one of `straps[]`'s
own consecutive pairs (`layers: [lower, upper]`) plus any of
`max_columns`/`ongrid`/`split_cuts` — the platform's own answer to a *DRC*
question (cut splitting, on-grid landing, column count) for that pair's via
stack. A pair with no matching `power.connects[]` entry keeps this command's
prior plain `add_pdn_connect -grid {grid} -layers {lower upper}` call — both
fields are additive; a request that omits them produces byte-identical Tcl
to before this field existed. The response's own `power.straps`/
`power.connects` echo exactly what was applied (see the response field table
above), so a caller citing a platform config can confirm its request
actually reproduced it, rather than silently falling back to this command's
plain defaults.

The `gf180mcu_7t_6M` preset deliberately does **not** reproduce that
`-split_cuts {Metal3 0.128}` (issue #4301): the generated via cells were
reported DRC-dirty under `klt drc --deck gf180mcu`, and neither does
`gf180mcu_9t_6M`. Measured on a routed `gcd` block (`gf180mcuD`, one run per
preset): with the ORFS `split_cuts` the 9t run had 2,624 hits on
`metal2/3/4.ongrid.1`, `via2/via3.ongrid.1` and `via2/via3.width.1`; without
it, the 7t run had no hits on those rules. Its remaining hits were on
`comp.tap_distance.{nwell,psub}.mv.1` at the old 100 µm tapcell pitch.
A separate deck run on the 9t `gcd` layout measured zero tap-distance
hits at the new 15 µm pitch (#9238, see "Tapcell pitch" below).
`split_cuts` remains a supported request field — a caller who wants
the ORFS tuning keeps it — but it is now checked twice: a pitch precheck
against the tech LEF before any stage runs, and on the gf180mcu 7T/9T
libraries a measured run of those seven deck rules on the routed GDS, both
described next. Nothing is refused and `status` stays `"ok"`.

### Hard-macro supply pins: `power.global_connections` and `unconnected_supplies` (issue #10923)

The `add_global_connection` rules come from the standard-cell library's
pin table (or `library.power_pins`, which replaces that table whole). They
name the platform's own pins — on `sky130hd`, `^VDD$`, `VPWR`, `VNB` and
their aliases — so a hard macro whose supply pins carry other names keeps
them:

```
[WARNING PDN-0189] Supply pin u0/VDDMAC is not connected to any net.
```

`global_connect` binds nothing for that pin and `pdngen` moves on: the run
succeeds and reports the preset as applied while the macro is unpowered.
`power.global_connections[]` adds a rule without restating the table:

```json
"power": {
  "preset": "sky130hd",
  "global_connections": [
    {"net_role": "power", "pin_pattern": "^VDDMAC$", "inst_pattern": "^u0$"},
    {"net_role": "ground", "pin_pattern": "^VSSMAC$"}
  ]
}
```

Each of these rules is emitted after the table's own, before
`global_connect`, as `add_global_connection -net {<net>} -inst_pattern
{<inst_pattern>} -pin_pattern {<pin_pattern>}`. It is additive: it carries no
`-power`/`-ground` flag and never takes a pin the table already claims.
`net_role` selects `power_net` or `ground_net`; `pin_pattern` matches LEF pin
names and `inst_pattern` (default `.*`) instance names, both as OpenROAD
regular expressions that must match the whole name, passed verbatim. The
response lists the rules as `power.global_connections`.

**A connection rule does not by itself strap a macro.** It ties the pin to a
net in the database; the pin still needs metal to reach the grid. That is
the `macros[].halo` half — which makes `pdngen` extend the grid over the
macro and connect the macro's own supply layers to it; see "Macro halos"
above — plus straps on layers above the pin's own. A rule on a macro that
has neither leaves the pin connected but unpowered, and nothing in the count
below objects.

**The count.** With `request.power` given, a probe behind `pdngen` in the
`"floorplan"` stage counts the instance terminals of signal type POWER or
GROUND that belong to no net — the pins `PDN-0189` names. The response
carries it as `power.unconnected_supplies`, and the same block sits on the
floorplan stage entry:

```json
"unconnected_supplies": {
  "count": 2,
  "sample": ["u0/VDDMAC", "u0/VSSMAC"],
  "reason": null
}
```

`sample` names at most 20 `<instance>/<pin>`. `count` is `null` with a
`reason` when the probe itself failed inside the engine, and the whole field
is `null` when `request.power` was omitted — never a fabricated `0`. A
nonzero count adds a `warnings[]` entry with the count and the sample; an
unmeasured one adds an entry with the reason. Both are also written to
stderr as the floorplan stage ends, so they stay visible when a later stage
fails. The probe sees only terminals of signal type POWER or GROUND: a macro
LEF that leaves `USE POWER`/`USE GROUND` off its supply pins counts `0` for
that reason, whatever they are connected to.

A pin can also have a net and it be the wrong one — a rule with the wrong
`net_role`, or a `pin_pattern` broad enough to claim both supplies. The same
probe compares each terminal's signal type with its net and reports, as
`power.crossed_supplies`, POWER terminals on `ground_net` or on a ground net
a rule names, and GROUND terminals on `power_net` or on a power net a rule
names. It has the same `{count, sample, reason}` shape and `null` cases, on
the floorplan stage entry too. A nonzero or unmeasured count adds its own
`warnings[]` entry. Any other net is in neither count: a terminal on the
wrong domain *of its own role* (an I/O supply on the core `power_net`, say)
is not detected, so check `power.global_connections` against the intended
domains.

`power.require_connected_supplies: true` turns a nonzero
`unconnected_supplies` or `crossed_supplies` count into a failure of the
floorplan stage (`PlaceAndRouteError`, exit 1) naming the pins. An
unmeasured count fails too: the gate cannot vouch for what it could not
measure. Omitted, an unconnected or crossed supply pin is the warning alone
and the run succeeds as before.

Measured on OpenROAD `26Q3-1510-g6cb3f2b704` with `sky130A`: a floorplan
holding one macro whose `VDDMAC`/`VSSMAC` pins no rule matched counted 2;
with `^VDD\w*MAC$` (limited to `^u0$`) and `^VSS[M]AC$` as the rules, 0.
With the two rules' `net_role`s swapped it counted 0 unconnected and 2
crossed.

#### Secondary supply pairs: a rule's `net` (issue #12386)

A macro or I/O cell with its own supply pair (`IOVDD`/`IOVSS` beside the core
`VDD`/`VSS`) needs those pins on their own nets. Give each rule a `net`:

```json
"power": {
  "preset": "sky130hd",
  "power_net": "VDD",
  "ground_net": "VSS",
  "require_connected_supplies": true,
  "global_connections": [
    {"net_role": "power", "net": "IOVDD", "pin_pattern": "^IOVDD$", "inst_pattern": "^u_io$"},
    {"net_role": "ground", "net": "IOVSS", "pin_pattern": "^IOVSS$", "inst_pattern": "^u_io$"}
  ]
}
```

`u_io`'s `VDD`/`VSS` pins stay on the core pair through the library table,
and its `IOVDD`/`IOVSS` pins go to the two named nets. Another instance with
the same pin names matches neither rule, so its I/O pins are reported open.

The first such rule, in the order below, creates the net. Its `net_role` is
the net's role: the rule is emitted with `-power` or `-ground`, which makes
the net a special POWER or GROUND net that the router does not route. An
existing net of that name takes the same type, so do not name a signal net.
A net has one role: declaring it in both, `power_net` and `ground_net`
included, is a request error before OpenROAD runs.

**Overlapping rules.** The first rule that matches a pin binds it; later
matches are ignored. Rules are emitted in this order:

1. rules that name a `net`, in request order;
2. the library pin table (or `library.power_pins`);
3. role-only rules, in request order.

So a rule naming a `net` also moves a pin the table would claim (`^VDD$` on
one instance, to put it on `IOVDD`). Scope such a rule with `inst_pattern`:
left at `.*`, it takes that pin name on every instance, standard cells
included. List an exception before the broader rule it carves out of. A rule
may name `power_net`/`ground_net` to use this precedence for the core pair.

**Response and gate.** `power.global_connections` echoes each rule, with
`net` where given; a rule without one targets `power_net`/`ground_net`.
`unconnected_supplies` and `crossed_supplies` cover the secondary pins as
described above: warnings by default, a floorplan failure under
`require_connected_supplies`. `power.library_rail_labels` is `null` when a
rule could move one of the library's rail pins to another net, a secondary
one of the same role included.

**Connection, not supply routing.** These rules set which net each instance
terminal belongs to, in the floorplan database and every later one. They draw
no metal: `pdngen` builds the grid for `power_net`/`ground_net` only, so a
secondary net reaches the DEF `SPECIALNETS` section with its connections and
no wiring, and its physical delivery is up to you. `power.placed` grades the
core pair only, and the exported Verilog carries no supply ports. A `halo`
asks `pdngen` for a macro grid, which needs at least one of that macro's pins
on the core pair (`PDN-0231`, then `PDN-0217`, otherwise): give a macro whose
supplies are all secondary no `halo`. A `pg_pin_stubs` request for a
secondary pin reports `failed`, there being no wiring of its net to start
from.

Measured on OpenROAD `26Q3-1510-g6cb3f2b704` with `sky130A`: one macro with
`VDD`/`VSS`/`IOVDD`/`IOVSS` pins and the first two rules above, run through
`route`, counted 0 unconnected and 0 crossed, with `IOVDD`/`IOVSS` unrouted.

### Split-cut pitch and deck checks (issue #9239)

`split_cuts` reaches OpenROAD verbatim, and what `pdngen` does with it is
easy to miss: on OpenROAD `26Q3-1510-g6cb3f2b704` the named layer's **two
adjacent via stacks become single-cut vias on a `width_um` pitch**. A route
of `gcd` on `gf180mcu_fd_sc_mcu9t5v0` with the `gf180mcu_9t_6M` preset and its
`connects` overridden to the ORFS tuning wrote this into the routed DEF (the
sibling `Via1` stack, not adjacent to `Metal3`, kept its ordinary array; DBU
at 2000/um):

```text
- via2_3_8960_1800_1_1_256_256 + VIARULE Via2_GEN_HH + CUTSIZE 520 520  + LAYERS Metal2 Via2 Metal3  + CUTSPACING -264 -264 ...
- via3_4_8960_1800_1_1_256_256 + VIARULE Via3_GEN_HH + CUTSIZE 520 520  + LAYERS Metal3 Via3 Metal4  + CUTSPACING -264 -264 ...
- via1_2_8960_1800_2_5_1040_1040 + VIARULE Via1_GEN_HH + CUTSIZE 520 520  + LAYERS Metal1 Via1 Metal2  + CUTSPACING 520 520 ... + ROWCOL 2 5
```

The cut stays the tech LEF's 0.26 x 0.26 um (`CUTSIZE 520`) while the pitch
is the requested 0.128 um, so the spacing goes negative (`-264` DBU) and the
cuts overlap; and 0.128 is not a multiple of the 0.005 um manufacturing
grid, so every enclosing shape lands off-grid. That run reported
`route_drc_violation_count: 0` and `antenna_violation_count: 0` —
TritonRoute's check covers signal routing only — while
`klt drc --deck gf180mcu` counted **2,624** hits on the seven rules below,
the same figure #4301 recorded for this tuning. Two things now say so.

**Pitch precheck (every PDK, before any stage runs).** From the effective
`connects[]` (explicit, or a preset's `connects` override) and the loaded
tech LEF, `klt` locates each via stack adjacent to the split layer inside
the connection's `layers` span, reads the cut `RECT` of every
`VIARULE ... GENERATE` that connects that stack, and compares `width_um`
with it and with `MANUFACTURINGGRID` — in exact decimal arithmetic, so an
off-grid pitch cannot round onto the grid. `warnings[]` carries up to three
`split_cuts pitch warning (issue #9239)` entries per tuned connect, each
naming the connect, the split layer and the requested pitch:

- **overlapping cuts** — the pitch is below a resolved cut on an adjacent
  stack, citing the stack, the cut size and the via rules it came from
  (`Metal2-Metal3: 0.26 x 0.26 um cut (Via2_GEN_HH, ...)`); a pitch exactly at
  the cut size is not flagged;
- **off-grid pitch** — not a multiple of the declared grid, naming the grid;
- **could not verify** — a check that could not be made, each named: no
  `VIARULE ... GENERATE` for a stack, a rule without a cut `RECT`, candidate
  rules that disagree on the cut size (which one `pdngen` generates depends
  on the strap geometry, so the pitch is not called clean), a split layer no
  via stack of that connect touches, no `MANUFACTURINGGRID`, an unreadable
  tech LEF. The grid is checked independently of the cut size.

A split that passes every check adds nothing. The precheck establishes the
*risk* in the request; the geometry is what the deck measures.

**Selected-rule deck result (`power.split_cuts_drc`, gf180mcu 7T/9T 5 V).**
For a completed `"route"` with a split on `Metal3`, the seven deck rules that
tuning is measured to trip run on the final merged `gds_path`:

| rule | what it catches |
|---|---|
| `via2.width.1`, `via3.width.1` | the fixed 0.26 x 0.26 um cut — overlapped cuts merge into a larger shape |
| `via2.ongrid.1`, `via3.ongrid.1` | cut vertices off the 0.005 um grid |
| `metal2.ongrid.1`, `metal3.ongrid.1`, `metal4.ongrid.1` | the via landing metal and strap ends off-grid |

`status` is `"violations"` with a per-rule count (and a
`split_cuts deck warning (issue #9239)` entry carrying the same counts),
`"clean_partial"` when all seven ran with zero hits, or `"not_checked"` with a
`reason` — a split on another layer, a rule whose layer the GDS does not
draw, or a deck error. A count is never fabricated: `violation_count` is
`null` when no rule ran. Measured on the `gcd` run above, against the same
request with only `split_cuts` removed:

| run | `via2.width.1` | `via3.width.1` | `via2.ongrid.1` | `via3.ongrid.1` | `metal2.ongrid.1` | `metal3.ongrid.1` | `metal4.ongrid.1` | total |
|---|---|---|---|---|---|---|---|---|
| `-split_cuts {Metal3 0.128}` | 144 | 144 | 576 | 576 | 576 | 576 | 32 | **2,624** |
| `split_cuts` omitted | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 |

Each count equals a standalone
`klt drc <gds_path> --deck gf180mcu --rules <those seven>` on the same GDS.
The block is layout-level and selected-rule: it says nothing about the rest
of the deck (the tap-distance rules above are unrelated to the PDN and still
need a full `klt drc`), and a split on any other layer is outside its scope.

**Workaround.** Omit `split_cuts`: `pdngen` then emits ordinary via arrays
that match the untouched sibling stack (the second row above) — which is
what the `gf180mcu_7t_6M`/`gf180mcu_9t_6M` presets do deliberately.

### `sg13g2_stdcell`: a supported PDN with no tapcell step (issues #1784, #2441)

`sg13g2_stdcell` ships **no tap or endcap cells at all** — IHP's own
LibreLane config says so explicitly (`sg13g2_stdcell/config.tcl`'s own
comment, `"There are no endcap and welltie cells in ihp-sg13g2"`, and the
sibling `config.tcl`'s `FP_TAPCELL_DIST 0`) — so `_TAPCELL_CELLS`
deliberately has no entry for it, and never will. Until #2441 that absence
also gated the whole feature: any `request.power` run against this library
raised the "no tapcell master known" error at step 1 above, before steps 2–5
ran.

That was the wrong answer, and the same `libs.tech/librelane/config.tcl`
that establishes `FP_TAPCELL_DIST 0` says why. It configures a full PDN grid
for this library *unconditionally*, independent of the no-tapcell posture:

```tcl
set ::env(PDN_RAIL_LAYER) Metal1          ;# + PDN_RAIL_OFFSET 0
set ::env(PDN_VERTICAL_LAYER) TopMetal1
set ::env(PDN_HORIZONTAL_LAYER) TopMetal2
set ::env(PDN_VWIDTH) 2.2   ;# PDN_VSPACING 4.0  PDN_VPITCH 75.6  PDN_VOFFSET 13.6
set ::env(PDN_HWIDTH) 2.2   ;# PDN_HSPACING 4.0  PDN_HPITCH 75.6  PDN_HOFFSET 13.6
```

Like IHP's reference flow, `request.power` builds a multi-layer PDN without
inserting well ties. With hard macros, it runs `cut_rows` before `pdngen`
so the `Metal1` followpin rails stop at the row ends beside each block
(#12517). Global connections, grid generation and the `"route"`-stage
`filler_placement` run as usual. The response reports
`power.tapcell_master`/`endcap_master` as `null` — never a fabricated master
name — alongside `power.pdn: true` and `power.tapless: true`, and `power.placed.tapcells`/`.endcaps`
are `0` by construction. Live-verified end to end; see the
`sg13g2_stdcell` entry under "Live verification" above for that run's
numbers and the request body it used.

**You do not have to retype that geometry** (issue #2447). The exact strap
block above ships as `"power": {"preset": "sg13g2"}` — see "Platform PDN
presets" below. The explicit form is still supported and still validated
identically; the preset is simply the same recipe with the transcription
step removed.

A powered run resolves `request.library.tapcell` before the built-in library
tables. Declare `null` for a library documented to ship no tap cells, or
supply a named master and distance to place them. Omitting the field uses
the built-in default, including SG13G2's tapless declaration. A powered
request for an unknown library must supply the declaration for preflight.

`sg13cmos5l_stdcell` (issue #11310) is the second member of
`_NO_TAPCELL_LIBRARIES`, on the same two citations at IHP-Open-PDK v.0.4.0:
its own `sg13cmos5l_stdcell/config.tcl` says *"There are no endcap and
welltie cells in ihp-sg13cmos5l"*, and the sibling `config.tcl` sets
`FP_TAPCELL_DIST 0`. Its PDN differs from `sg13g2_stdcell`'s because the
stack does — the config's own header reads `# CMOS5L: M1-M4-TM1 (no Metal5,
no TopMetal2)`:

```tcl
set ::env(FP_PDN_RAIL_LAYER) Metal1          ;# + FP_PDN_RAIL_OFFSET 0
set ::env(FP_PDN_VERTICAL_LAYER) Metal4
set ::env(FP_PDN_HORIZONTAL_LAYER) TopMetal1
set ::env(FP_PDN_VWIDTH) 1.0   ;# FP_PDN_VSPACING 2.0  FP_PDN_VPITCH 50.0  FP_PDN_VOFFSET 10.0
set ::env(FP_PDN_HWIDTH) 2.0   ;# FP_PDN_HSPACING 4.0  FP_PDN_HPITCH 50.0  FP_PDN_HOFFSET 10.0
set ::env(FP_PDN_RAIL_WIDTH) 0.44             ;# sg13cmos5l_stdcell/config.tcl
```

`Metal4` is `DIRECTION VERTICAL` and `TopMetal1` `DIRECTION HORIZONTAL` in
`sg13cmos5l_tech.lef`, matching those two roles, and neither layer leaves
the five routing layers the stack declares. The recipe ships as
`"power": {"preset": "sg13cmos5l"}` (see "Platform PDN presets" below) and
was driven through a real `openroad` run to a clean `klt drc` and a
`klt lvs` `match` — see the `sg13cmos5l_stdcell` entry under "Live
verification" above.

### Reaching the die boundary: `straps[].extend_to_boundary` (issue #9946)

Every strap above is laid out inside the **core**: a horizontal strap spans
the core's x-range and stops one core margin short of the east and west die
edges, and a vertical strap ends at its last same-net rail connection plus
a fixed overrun, short of the north and south core edges. That is right for
a block whose supplies arrive through its own pins, and wrong for a block
that has to abut copies of itself on a grid (a tile of a regular fabric):
neighbouring copies then share no supply shape, and `klt lvs` on the
assembly reports `power_connectivity.status: "mismatch"` with one
`power.inconsistent_pin_net` finding per supply pin.

A zero core margin is not a workaround (the reporting run's observation,
issue #9946): `place_pins` needs the die margin for its pin slots, and
`pdngen` trims each vertical strap to the rails of its own net, so at a
horizontal edge only the net of the edge rail ever reaches the boundary.
`straps[].extend_to_boundary` is: set `true` on a
strap to append `-extend_to_boundary` to its `add_pdn_stripe` call, which
makes `pdngen` draw that strap to the **die** bounds. The explicit `sg13g2`
recipe with the opt-in on the two top metals is:

```json
"power": {
  "power_net": "VDD",
  "ground_net": "VSS",
  "straps": [
    { "layer": "Metal1",    "width_um": 0.44, "pitch_um":  7.56, "offset_um": 0,    "followpins": true },
    { "layer": "TopMetal1", "width_um": 2.2,  "pitch_um": 75.6,  "offset_um": 13.6, "spacing_um": 4.0, "extend_to_boundary": true },
    { "layer": "TopMetal2", "width_um": 2.2,  "pitch_um": 75.6,  "offset_um": 13.6, "spacing_um": 4.0, "extend_to_boundary": true }
  ]
}
```

The rail keeps the row's extent (`-followpins` places it); only the two
straps change. The preset is unchanged: `"preset": "sg13g2"` still draws
core-bounded straps, because a request cannot combine a preset with
explicit straps and a tile is the less common case. A preset-driven block
that must abut copies therefore writes the recipe out as above. Omitting
the field, or setting it `false`, emits the same Tcl as before the field
existed.

**What `pdngen` does with the flag, measured.** OpenROAD selects the die
bounds for a boundary-mode stripe in a core grid, and its default trim pass
(`pdngen` without `-skip_trim`) keeps the length of shapes connected to a
pin layer but may shorten stripes on other layers. This command's grid names
only its topmost strap layer with `define_pdn_grid -pins`, so the vertical
strap below it is the one to check. Run 2026-12-16 with OpenROAD
`26Q3-1510-g6cb3f2b704` and a real IHP-Open-PDK v0.3.0 install
(`ihp-sg13g2`), on the GCD worked example (`klt synthesize`, `seed: 1`,
`utilization_pct: 38`, `aspect_ratio: 1.0`, `core_margin_um: 4.0`, `site:
"CoreSite"`, `io.layer_h`/`layer_v` `Metal3`/`Metal2`,
`clock_period_ns: 10.0`) with every signal port an edge pin:

```json
"io": {
  "layer_h": "Metal3",
  "layer_v": "Metal2",
  "pin_constraints": [
    { "pins": ["clk", "rst_n", "start", "a_in[*]", "b_in[*]"], "edge": "west" },
    { "pins": ["done", "result[*]"], "edge": "south" }
  ]
}
```

The die is `( 0 0 ) ( 127725 127725 )` at 1000 DBU/µm (127.725 µm square),
the core's lower-left corner snapped to (4.32, 7.56) µm (`[WARNING IFP-0028]`
on the requested 4.0 µm margin), and the 52 signal pins sit on the west and
south die edges. Both runs finished with `status: "ok"`, `stage_reached:
"route"`, `route_drc_violation_count: 0` and `antenna_violation_count: 0`.
The final geometry, read from each routed DEF's `SPECIALNETS` stripe wires
and confirmed on the merged GDS:

| straps | net | `TopMetal2` (horizontal), x-range | `TopMetal1` (vertical), y-range |
|---|---|---|---|
| `extend_to_boundary` on both | `VDD` | 0 → 127.725 (die west → east) | 0 → 127.725 (die south → north) |
| `extend_to_boundary` on both | `VSS` | 0 → 127.725 (die west → east) | 0 → 127.725 (die south → north) |
| omitted | `VDD` | 4.32 → 123.36 (the core's x-range) | 10.71 → 117.81 |
| omitted | `VSS` | 4.32 → 123.36 (the core's x-range) | 6.93 → 121.59 |

The DEF evidence for the opt-in run, one wire per net per layer (`VDD`
first, then `VSS`):

```text
+ ROUTED TopMetal2 2200 + SHAPE STRIPE ( 0 102960 ) ( 127725 102960 )
NEW TopMetal1 2200 + SHAPE STRIPE ( 99720 0 ) ( 99720 127725 )
+ ROUTED TopMetal2 2200 + SHAPE STRIPE ( 0 96760 ) ( 127725 96760 )
NEW TopMetal1 2200 + SHAPE STRIPE ( 93520 0 ) ( 93520 127725 )
```

So the trim pass left the vertical `TopMetal1` stripes, which are not on
the grid's pin layer, at the die bounds: this command needs no `-skip_trim`
and no second `-pins` layer for the opt-in to hold. Re-running the same
floorplan through `pdngen` with `-pins` omitted, with both top metals named
in `-pins`, and with `-skip_trim` gave the same stripe endpoints in all
three cases. KLayout's DEF reader draws each stripe rectangle over exactly
its centreline span, so an opted-in stripe ends flush with the die edge and
the identical stripe of an abutting copy, placed one die width away, meets
it edge to edge. On the merged 2 × 2 assembly described next, each of the
eight vertical stripes spans the full two-tile height and each of the eight
horizontal stripes the full two-tile width.

**Abutting copies.** Four identical copies of the opt-in tile were abutted
at a 127.725 µm pitch in both axes with KLayout (four cell instances of the
routed top cell, no stitching and no other edit). `klt extract
--abstract-cells 'sg13g2_*'` on that assembly puts all 1472 `VDD` pin
connections of its 10184 standard-cell instances on one net and all 10184
`VSS` pin connections on another. The assembly built the same way from the
run with the opt-in omitted has four nets per supply (`VDD`, `VDD$1`,
`VDD$2`, `VDD$3`, likewise `VSS`), one per copy.

```bash
klt extract tile2x2.gds --deck sg13g2 --pdk ihp-sg13g2 --abstract-cells 'sg13g2_*' \
  --top tile2x2 -o tile2x2.gate.spice --format json
klt lvs lvs_request.json --format json
klt drc gcd.gds --deck sg13g2 --pdk ihp-sg13g2 --format json
```

The LVS reference is the tile's own as-built `verilog_path` behind a
gate-level wrapper that instantiates `gcd` four times:

```json
{
  "layout": { "netlist": "tile2x2.gate.spice", "top": "tile2x2" },
  "reference": {
    "netlist": "tile2x2.v",
    "top": "tile2x2",
    "form": "gate-level-verilog",
    "library": "sg13g2_stdcell",
    "pdk": "ihp-sg13g2"
  }
}
```

| assembly | `power_connectivity.status` | findings |
|---|---|---|
| opt-in on both straps | `"match"` | none (`power_pins: ["VDD", "VSS"]`, 10184 instances) |
| opt-in omitted | `"mismatch"` | `power.inconsistent_pin_net` for `VDD` and for `VSS`, each "reaches 4 distinct nets across 10184 instance(s)" |

The compare's signal half is `"mismatch"` for both assemblies and is not
what this check grades: the wrapper reference connects the four copies'
signal ports to one another, while the assembly leaves each copy's edge
pins as separate boundary pins. `power_connectivity` is computed from the
layout netlist on its own.

**DRC.** `klt drc --deck sg13g2` reports `status: "clean"` with
`violation_count: 0` on the opt-in run's merged `gds_path`, on the run with
the opt-in omitted, and on the 2 × 2 assembly.

Automated as
`tests/test_place_and_route_pdn_boundary.py::test_integration_real_openroad_pdn_extend_to_boundary_sg13g2`,
behind the same `_find_real_ihp_pnr_variant()` gate as the other
`sg13g2_stdcell` integration runs (skipped where `openroad` or the PDK
install is absent): it runs the tile with the opt-in and without it and
reads the stripe endpoints out of each routed DEF. The assembly, the LVS
grade and the deck run above are manual; they are not automated.

Measured on `sg13g2_stdcell` only. The flag reaches OpenROAD verbatim for
every platform, and the other presets' strap layers were not run with it.

### Minimum core width for a PDN grid (issue #2170)

A `straps[]` entry has an **implicit minimum core dimension** —
`offset_um` plus that strap's power/ground stripe group width (`2 *
width_um` plus `spacing_um`, or `pdngen`'s own `pitch_um / 2 - width_um`
default when `spacing_um` is omitted) — and nothing in `power.straps[]`'s
own schema states it. Pairing a real platform PDN config (whose strap
geometry is fixed) with a small or `floorplan.method: "utilization"`-derived
core that happens to be narrower than that minimum is not individually
invalid in either `request.floorplan` or `request.power`, so without a
cross-check the run proceeds and fails deep inside the `"floorplan"` stage
with OpenROAD's own `pdngen`:

```
[ERROR PDN-0185] Insufficient width (55.44 um) to add straps on layer Metal5
in grid "grid" with total strap width 49.3 um and offset 44.8 um
```

— a message that names neither request field and arrives after
`initialize_floorplan`/`place_macro`/`make_tracks` have already run.

`klt place-and-route` now derives the same minimum `pdngen`'s own
`Straps::checkLayerOffsetSpecification` will check (verified against
`The-OpenROAD-Project/OpenROAD`'s `src/pdn/src/straps.cpp`) and rejects the
request up front, naming both fields:

```
request.power.straps[2] (layer Metal5) needs at least 94.08 um of core
height: offset_um 44.8 + 49.28 um for the power/ground stripe pair (2 x
width_um 4.48 + a 40.32 um spacing, pdngen's own pitch_um/2 - width_um
default). request.floorplan gives a core height of only 55.44 um (derived)
-- floorplan.method "utilization", ... pdngen would otherwise reject the
grid mid-'floorplan' stage with PDN-0185 "Insufficient width", naming
neither request field.
```

(`Metal5` is declared `HORIZONTAL` in the tech LEF, so `pdngen` measures it
against the core's height, not its width — a `VERTICAL` layer's straps are
measured against the core width instead; an undeclared layer direction
falls back to the larger of the two, which can only under-report a
problem, never invent one.)

**Scope: `floorplan.method: "explicit"` always; `"utilization"` only when
the core can be estimated; `"def"` never.** `"explicit"` states
`core_area_um` directly, so the check is exact. `"utilization"` has no core
size in Python — OpenROAD derives it internally inside
`initialize_floorplan` from the standard-cell area of the netlist being
placed — so this command re-derives that same formula (`core_area =
design_area / utilization_pct`, `core_width = sqrt(core_area /
aspect_ratio)`) from `request.netlist`'s own instantiated masters and their
resolved LEF `SIZE`s, and only checks when every instantiated master's size
is known (an unparseable netlist, an unresolvable toplevel, or any
unsized master skips the check entirely rather than guessing — the run then
still reaches OpenROAD's own `PDN-0185` exactly as it did before this
check existed). `"def"` is never checked: that core comes from an existing
DEF's own rows, which this pre-flight does not read. Every comparison here
is made against an *upper bound* of the core `pdngen` will actually see, so
a request OpenROAD would have accepted is never rejected by this check.
`followpins` straps (a row rail) are exempt — they follow the standard-cell
rows rather than sitting at `offset_um` from the core edge, and `pdngen`'s
own `FollowPins` check reflects that.

**Response `power` field: configured vs. placed.** `pdn`/`global_connect`/
`power_net`/`ground_net`/`tapcell_master`/`endcap_master` name what this run
was *configured* with. `filler_masters` is `[]` unless `stage_reached` is
`"route"` (`filler_placement` is a `"route"`-stage-only call) — it names the
masters passed to that call, not how many filler instances OpenROAD actually
placed. What was actually placed is reported separately, by `power.placed`
(issue #2086) — see "Measured power delivery" immediately below.

**Tapcell pitch (`power.tapcell.distance_um`, issue #3051).** On a powered run
that places tapcells, `power.tapcell.distance_um` takes precedence over
`library.tapcell.distance_um`. When neither is supplied, `tapcell -distance`
uses the built-in library pitch. The response echoes the selected value in
`power.tapcell_distance_um`. This pitch sets the spacing between tap columns.
Measure the resulting stream to check diffusion-to-tap distance, which depends
on the block.

The pitch is nevertheless a **DRC-relevant input on gf180mcu**, because the
deck that ships with the same `klt` enforces DRM `DF.13`/`DF.14` — the
maximum distance from a diffusion to a well/substrate tap — as two voltage
columns:

| Column | Rule ids | Reach | Applies to |
| ------ | -------- | ----- | ---------- |
| 5 V/6 V (`Dualgate` devices) | `comp.tap_distance.nwell.mv.1` (`DF.13_MV`), `comp.tap_distance.psub.mv.1` (`DF.14_MV`) | 15 µm | Every 5 V standard-cell library's devices carry `Dualgate`, so the deck selects this column for `gf180mcu_fd_sc_mcu9t5v0` and `gf180mcu_fd_sc_mcu7t5v0` |
| 3.3 V | `comp.tap_distance.nwell.lv.1` (`DF.13_LV`), `comp.tap_distance.psub.lv.1` (`DF.14_LV`) | 20 µm | Active touching neither `Dualgate` nor `v5_xtor`; on a 5 V library's placement the deck reports both `_lv_` rules `inapplicable` (`inapplicable_empty_checked_region`) |

So the built-in pitch for both gf180mcu libraries is **15 µm — the deck's
own 5 V/6 V reach** (issue #9238). Until then it was ORFS's own `tapcell.tcl`
value, 100 µm — #7311 added the `warnings[]` entry below but left the default
alone — and at that pitch a default `request.power` run reported `status:
"ok"` with `route_drc_violation_count: 0` and then failed `klt drc --deck
gf180mcu` on essentially every diffusion (the reporting ~12k-instance block:
~21k `comp.tap_distance.*.mv.1` hits). Measured on a
routed `gcd` (`WIDTH = 16`, `gf180mcuD`, `gf180mcu_9t_6M` preset,
2026-12-07; `klt drc --deck gf180mcu` on `gds_path`, and the worst
per-point diffusion-to-tap distance by [`klt tap-distance`](tap-distance.md)
at the `DF.13_MV`/`DF.14_MV` layer selection):

| `tapcell -distance` | `filltie` placed | `comp.tap_distance.*.mv.1` hits | Worst diffusion-to-tap distance |
| ------------------- | ---------------- | ------------------------------- | ------------------------------ |
| 100 µm (ORFS, the old default) | 18 | 603 (320 `nwell` + 283 `psub`) | 49.7 µm |
| 30 µm | 111 | 0 | 14.9 µm — within 0.2 µm of the limit |
| **15 µm (the default)** | **222** | **0** | **7.5 µm** |

The worst distance came out at about half the pitch at every point measured.
15 µm is the deck's own reach and the exact value at which the `warnings[]`
entry below goes silent, so the default and the warning agree by
construction; a `tests/test_place_and_route_deck_warnings.py` test pins each
gf180mcu table pitch `<=` the deck's limit, so a later deck or table edit
fails CI instead of re-opening the gap. **This is a behavior change to
placement output**: a gf180mcu `request.power` run now places several times
more `filltie` instances than before (222 vs 18 on that `gcd`). No response
field changed shape — `power.tapcell_distance_um` just echoes 15 — and
sky130's default (14 µm) is unchanged. (The 2026-08-22 "Live verification"
record above — "`klt drc --deck gf180mcu` clean, 0 violations" on a
`request.power` run at the then-100 µm pitch — predates the deck's
`comp.tap_distance.*.mv.1` rules, #3793.)

An effective pitch **above** 15 µm adds a `warnings[]` entry beginning
`gf180mcu deck warning (issue #7311)`. It names the pitch and both rule ids.
It calls the source a `request.power.tapcell.distance_um` override when that
field supplies the pitch, or “the per-library default” when the pitch comes
from `library.tapcell.distance_um`. A pitch at or below 15 µm clears this
warning. At 30 µm the measured 9t `gcd` had zero deck hits and a worst
distance within 0.2 µm of the limit. The deck's `tap_distance` check selects
whole polygons (its D1 approximation). Use `klt tap-distance` to check
the DRM limit at every point.

### Masters wider than the tap-cell gap (issue #10883)

`tapcell` fixes its cells in every row before anything is placed, and
`repair_design`, `repair_timing` and `clock_tree_synthesis` may still select
any master of the library. A master wider than the gap between two
neighbouring tap cells then does not fit between them. The legalizer can end
with `[WARNING DPL-0701] NegotiationLegalizer did not fully converge`, and
`check_placement` shows the cell overlapping a `TAPCELL_` instance. Since
#9782 that fails the run at the `place` stage.

On both 5 V gf180mcu libraries the built-in `tapcell -distance 15` leaves a
28 µm gap. `gf180mcu_fd_sc_mcu9t5v0` has eight masters wider than it:
`buf_20`, `bufz_16`, `clkbuf_20`, `invz_12`, `invz_16`, `oai222_4`,
`oai33_4` and `sdffrsnq_4`. `gf180mcu_fd_sc_mcu7t5v0` has the same set plus
`sdffsnq_4`. A mapped input netlist can already contain any of these masters.

Before the first OpenROAD stage runs, `klt place-and-route` now reads the
resolved cell and tech LEFs of a request that places tap cells. It derives
the gap with OpenROAD's own arithmetic (`Tapcell::placeTapcells`). In every
row that is not on the core's top or bottom edge, tap cells repeat every
`tap width × floor(2 × distance / tap width)`, counted in database units.
The clear gap is that pitch less the tap width. Rows on those edges use a
narrower pitch, `tap width × floor(distance / tap width)`, so the interior
pitch leaves the widest gap between two tap cells. For
`-distance 15` on a 1.12 µm `filltie` that is a 29.12 µm pitch and a 28 µm
gap. The pitch, the tap master and the exclusions are the ones the generated
Tcl uses: `power.tapcell.distance_um`, then `library.tapcell.distance_um`,
then the built-in pitch; a supplied `library.tapcell.master`; and
`library.dont_use` together with the library defaults.

The warning first lists each over-wide standard-cell master already in the
input netlist and its instance count. Counts start at `hdl_toplevel` and
include each use of a submodule. If a submodule contains two `buf_20` cells
and the top instantiates it twice, the reported count is four. Only module
headers and instance statements are read, so `assign` statements do not
affect the count. Instance arrays require prior elaboration. If the reader
encounters an array, cannot parse a header or an instance, or cannot resolve
the top, it omits the instance list.

Repair may remove or replace an existing instance before legalization. If
it remains, placement can fail with `DPL-0701`. To address existing
instances, re-synthesize without those masters or increase the tap
`distance_um` until they fit. A floorplan-only run can still complete.

The warning separately lists over-wide masters that repair or CTS may
select. These masters have a signal pin (a `PIN` whose `USE` is anything
other than `POWER`, `GROUND` or `NC`). Library defaults and
`library.dont_use` filter this list. The pre-flight counts
[ASAP7 hold buffers](#asap7-hold-buffers-are-for-hold-repair-only-issue-11927)
as candidates for hold repair only when the request has a clock, reaches
`place` or later and leaves `resizer_repair` enabled.
If `library.cts_buffer` names a hold buffer, the pre-flight also counts that
one master when a constrained run reaches `cts` or `route`, even with repair
disabled. CTS can use it if a clock has registered fanout. Choose a narrower
clock buffer or increase the tap distance to fit it.
Existing instances of excluded masters still count. A master exactly as wide
as the gap fits. A request with no tap insertion skips the check.

```
klt place-and-route: warning: tapcell gap warning (issue #10883):
request.power fixes tapcell master gf180mcu_fd_sc_mcu9t5v0__filltie in every
row every 29.12 um (distance_um 15, the built-in per-library pitch), which
leaves a 28 um gap between tap cells; 8 standard-cell masters of
'gf180mcu_fd_sc_mcu9t5v0' that repair_design, repair_timing and
clock_tree_synthesis may still select are wider than that gap, so they do
not fit between two tap cells: gf180mcu_fd_sc_mcu9t5v0__buf_20,
gf180mcu_fd_sc_mcu9t5v0__bufz_16, gf180mcu_fd_sc_mcu9t5v0__clkbuf_20,
gf180mcu_fd_sc_mcu9t5v0__invz_12, gf180mcu_fd_sc_mcu9t5v0__invz_16,
gf180mcu_fd_sc_mcu9t5v0__oai222_4, gf180mcu_fd_sc_mcu9t5v0__oai33_4,
gf180mcu_fd_sc_mcu9t5v0__sdffrsnq_4 (widest
gf180mcu_fd_sc_mcu9t5v0__invz_16, 36.96 um). Add them to
request.library.dont_use, e.g. ["gf180mcu_fd_sc_mcu9t5v0__buf_20", ...], so
no repair pass selects them, or raise request.power.tapcell.distance_um /
request.library.tapcell.distance_um until the gap covers the widest master;
otherwise the place stage can fail with DPL-0701 (NegotiationLegalizer did
not fully converge, cells overlapping the tap cells). The run proceeds after
this warning
```

The string is written to **stderr before any stage runs**, so it is visible
when the `place` stage later fails and no report is assembled. A completed
run repeats it in the response's `warnings` array. This is a warning, not a
refusal: it changes neither `status` nor the exit code.

Under `--format json` a failed run keeps stderr to the error envelope alone
(issue #6935), so the line itself is dropped; a `--format text` run has
already printed it ahead of the error line, and a library caller still
receives it on stderr. The envelope carries the advisory instead (issue
#11402): when the `place` or `cts` stage fails with `DPL-0701` and the
pre-flight flagged the request, `error.tap_gap_risk` is this object.

| Field | Type | Meaning |
|---|---|---|
| `message` | string | The `warnings[]` string above, the remedy included. |
| `cell_library` | string | The `pdk.cell_library` the masters belong to. |
| `tap_master` | string | Full name of the tap-cell master the pitch counts. |
| `distance_um` | number | The effective `tapcell -distance`, in µm. |
| `distance_source` | string | The request field that supplied it. |
| `pitch_um` | number | The interior-row tap-to-tap pitch, in µm. |
| `gap_um` | number | `pitch_um` less the tap master's width. |
| `masters` | array\<object\> | Every selectable over-wide master in LEF name order, each `{name, width_um}`. Empty if all are excluded. |
| `dont_use` | array\<string\> | Names from `masters` that can be appended to `request.library.dont_use` to prevent future selections. An ASAP7 hold buffer selected for CTS stays in `masters` and is omitted here because the request cannot exclude its clock buffer. |
| `instantiated_masters` | array\<object\>, optional | Over-wide masters already in the input design, in LEF name order. Each entry contains `name`, `width_um` and `instance_count`. Present only when the pre-flight finds at least one such instance. |

The key is absent when the pre-flight found no risk. `DPL-0701` alone does
not say which cell the legalizer could not place, so the object reports a
risk detected for the request, never the cause of the failure:
`error.stage`, `error.placement.remaining_violation_count` and the
`error.message` diagnosis with its invocation record are unchanged, and the
run still stops before the stage commits.

On the real LEFs (open_pdks `f6eeac7dad08`, `gf180mcuD`) the pre-flight
names exactly the eight and nine masters above. `sky130_fd_sc_hd` at its
built-in 14 µm pitch has a 27.14 µm gap and no master wider than it, so its
default runs stay silent. The pitch arithmetic was confirmed on OpenROAD
`26Q3-1510-g6cb3f2b704` by placing real tap cells and reading their
positions back (2026-12-24):

| Library | Tap width | `-distance` | Interior-row pitch | Edge-row pitch |
| ------- | --------- | ----------- | ------------------ | -------------- |
| gf180mcu 9t and 7t | 1.12 µm | 15 µm | 29.12 µm | 14.56 µm |
| gf180mcu 9t | 1.12 µm | 14.55 µm | 28 µm | 13.44 µm |
| gf180mcu 9t | 1.12 µm | 20 µm | 39.2 µm | 19.04 µm |
| gf180mcu 9t | 1.12 µm | 29.68 µm | 59.36 µm | 29.12 µm |
| gf180mcu 7t | 1.12 µm | 30 µm | 59.36 µm | 29.12 µm |
| sky130hd | 0.46 µm | 14 µm | 27.6 µm | 13.8 µm |
| sky130hd | 0.46 µm | 13.5 µm | 26.68 µm | 13.34 µm |

Each row equals the formula above. Interior rows are staggered by half the
pitch, so compare positions within one row. With an end-cap master (both
gf180mcu libraries) no row has a free span wider than the gap; sky130hd has
none, and every other row there starts with a span as wide as the pitch,
which can still take a master that much over the gap. Raising the pitch is the other lever, and
on the gf180mcu libraries it trades against the deck's 15 µm tap reach: a
pitch above 15 µm adds the `gf180mcu deck warning (issue #7311)` entry.
`library.dont_use` is the fix that keeps both.

### Row cut around a hard macro (`library.tapcell.row_cut_halo`, issue #10203)

`tapcell` cuts every standard-cell row that meets a `macros[]` instance and,
when an end-cap master is named, puts one end cap at each cut end. Without
`-halo_width_x`/`-halo_width_y` the cut sits at OpenROAD's own 2 µm default
(`Tapcell::defaultDistance`; verified on the pinned `26Q3-1510-g6cb3f2b704`),
snapped *outward* to the site grid — `odb::cutRows` floors the left cut and
ceils the right one, so a row never ends closer to the macro than the
requested halo, and in practice ends up to one site further out (2.24 µm on
a 0.56 µm site). `macros[].halo` and `macros[].keepout` do not reach this
cut (see "Macro keep-outs" above), and before #10203 no request field did.
The pieces the cut leaves beside the macro are filled to their last site by
the `"route"` stage's filler pass, wherever the blockage sits
(issue #10894, "The blockage and the filler pass" under "Macro keep-outs").

**Why 2 µm is not enough on gf180mcu 9-track.** `gf180mcu_fd_sc_mcu9t5v0__
endcap` draws its N-well (21/0) from x = -2.93 to 1.55 µm in its own frame —
its LEF says the same, `PIN VDD ... LAYER Nwell RECT -2.930 2.265 1.550
5.470` — so the well reaches 2.93 µm past the cell boundary on the side that
faces the macro an end cap at a cut end sits against. At the 2 µm default the
cut rows end 2.24 µm from an edge on the site grid and the end caps' wells
stand 0.69 µm *inside* the macro outline (the reporter's run, whose macro
edge was not on the site grid, measured 0.82 and 0.69 µm). Where the macro
has wells or diffusion there, `klt drc --deck gf180mcu` reports
`nwell.space.1` (0.60 µm, `NW.2a`) and `nwell.enclosing.comp.1` — while
`klt place-and-route` itself answers `status: "ok"` with
`route_drc_violation_count: 0`, because that count is TritonRoute's
signal-routing report.

**The request control.** `library.tapcell.row_cut_halo` is an object naming
either or both of `x_um` and `y_um`, in µm, each a finite nonnegative
number; each named axis is passed to `tapcell` as `-halo_width_x`/
`-halo_width_y` and an unnamed one keeps OpenROAD's default. An explicit
object replaces the per-library default whole — an axis it leaves out is
*not* filled from the default. It rides on the same `tapcell` call, so the
masters and pitch must be restated alongside it (`master`, `endcap`,
`distance_um`). Setting `endcap: null` disables end caps.
Validation rejects a non-object, an unknown key, an empty object, or a value
that is not a finite nonnegative number.

**Tapless libraries (#12517).** When `request.power` and hard macros are
present, a built-in tapless default or an explicit `library.tapcell: null`
uses OpenROAD's standalone `cut_rows` after macro placement and before
`pdngen`. Followpin rails then run along the remaining row segments,
including those between blocks. A placement blockage or a LEF obstruction
alone does not stop these rails.

The standalone cut uses OpenROAD's default clearance (2 µm on the pinned
build). Neither `macros[].halo` nor `macros[].keepout` sets it.
`library.tapcell.row_cut_halo` requires a tap master. For wider clearance,
use `floorplan.method: "def"` with rows already cut to the desired margin.
The cut leaves wider gaps intact. The response keeps `power.tapless: true`
and `null` for `tapcell_master`, `endcap_master` and `row_cut_halo_um`.
No tap or endcap cells are inserted. Macro-free runs skip `cut_rows`.

**The gf180mcu 9-track default.** A run on `gf180mcu_fd_sc_mcu9t5v0` that
declares no `row_cut_halo`, uses the library's own end-cap master and has at
least one `macros[]` entry applies `x_um` 4.0 and leaves `y_um` to OpenROAD.
4.0 µm is the end cap's 2.93 µm well overhang plus the deck's 0.60 µm
`nwell.space.1` (3.53 µm), rounded up; the outward snapping only adds to it.
`y_um` stays OpenROAD's because the vertical halo only decides how far above
and below a macro rows are cut, and no end-cap geometry depends on it. The
default is **not** applied to a macro-free request, to another end-cap
master, to `endcap: null` (nothing at the cut end has an overhang to clear),
to `gf180mcu_fd_sc_mcu7t5v0` (its end cap's overhang has not been measured),
or to any other library — those keep byte-identical Tcl. Nothing reads the
deck or the LEF at runtime; `tests/test_place_and_route_row_cut_halo.py`
pins the default `>=` the table's overhang plus the deck's `nwell.space.1`,
and the live regression pins the installed LEF's overhang against the table.
The tap pitch is untouched (#9238).

The response echoes what the run applied in `power.row_cut_halo_um`
(`{x_um, y_um}`, an axis left to OpenROAD's default being `null`; `null` when
`request.power` was omitted or no halo applies).

**Live verification (2026-12-21, `tests/test_place_and_route_row_cut_halo_
live.py`).** `openroad 26Q3-1510-g6cb3f2b704` against the host's real
`gf180mcuD` install: a 4-bit register (`tiny`) plus one 22.4 x 25.2 µm hard
macro whose LEF/GDS edges sit on the 0.56 µm site grid, placed site- and
row-aligned with standard-cell rows on both lateral sides, an explicit
110.32 x 101.2 µm core, the `gf180mcu_9t_6M` preset, seed 1, routed twice
with only `library.tapcell.row_cut_halo` differing. `klt drc --deck gf180mcu
--rules nwell.space.1 nwell.enclosing.comp.1` on each `gds_path`:

| Row cut | `tapcell` call | Cut rows end (left / right of the macro) | End caps' wells | Edge markers (`nwell.space.1` + `nwell.enclosing.comp.1`) | `physical_only_well_overlap` |
| ------- | -------------- | --------------------------------------- | --------------- | --------------------------------------------------------- | ---------------------------- |
| OpenROAD's 2 µm (`row_cut_halo: {"x_um": 2, "y_um": 2}`) | `... -endcap_master gf180mcu_fd_sc_mcu9t5v0__endcap -halo_width_x 2 -halo_width_y 2` | 2.24 µm / 2.24 µm | 0.69 µm inside the outline on both edges | 6 + 8, all at the two lateral edges | `overlap`, 12 end caps, one `warnings[]` entry |
| **The default (no `row_cut_halo`)** | `... -endcap_master gf180mcu_fd_sc_mcu9t5v0__endcap -halo_width_x 4.0` | 4.48 µm / 4.48 µm | 1.55 µm outside the outline | 0 + 0 | `clear`, no entry |

Both runs report `status: "ok"` and `route_drc_violation_count: 0`; the
first is the reporter's "green response, red deck" reproduced, now with the
overlap warning in `warnings[]`. One observation from the same day on a
larger design (the 16-bit `gcd`, ~620 cells, the same macro in a
199.56 x 146.16 µm core, `target_stage: "place"`, seeds 1-4): at the default
cut `detailed_placement` failed to legalize for three of the four seeds and
at the 2 µm cut for one (`DPL-0701`, a 124-site `clkbuf_20` that
`repair_design` inserted left overlapping a row-end end cap). That is a
legalizer fragility with very wide cells that the old cut hits too, and the
default's row pieces beside a macro are 4 sites narrower on each side, so
it is easier to reach; `library.tapcell.row_cut_halo` is a request field, so
a design that meets it can state its own cut. The regression uses the small
deterministic design above for that reason.

### Supplying a KLayout layer map (issue #4481)

The DEF→GDS merge reads a KLayout LEF/DEF layer map from the PDK's
`klt-pdk.json` `assets.klayout` directory: `<assets.klayout>/tech/<variant>.map`
(exact match, e.g. `sky130A.map`) or the family-level `<family>.map` fallback —
the same files `lef_abstract` / `extract_abstract` read. With neither,
`layer_map.resolution` is `"none"`, routing shapes get KLayout's sequential
layer numbers, and `warnings` says so (`status` stays `"ok"`, exit `0`).

### Measured power delivery: `power.placed` and `warnings` (issue #2086)

Omitting `request.power` is legal and supported, and the run **completes**:
exit 0, a routed DEF, a merged GDS, real area/wirelength/timing numbers — on
a layout with **no tapcells, no PDN and no fillers**. Until issue #2086 the
only thing in the response that said so was `power.pdn: false`, a statement
about configuration; nothing reported that zero tap/PDN/filler instances
existed in the produced design. A downstream area or timing number taken
from such a run is meaningless, and its output looked exactly like data.

Every response now carries two additive fields that close this:

- **`power.placed`** — measured from the DEF this run wrote:
  `components`/`tapcells`/`endcaps`/`fillers` instance counts, and one
  `special_nets[]` entry per DEF `SPECIALNETS` net with its `FOLLOWPIN`
  rail segments, `STRIPE` strap segments, `stripe_layers` and PDN `vias`.
  `status` grades those against the checks in `missing` (the same detector
  shape the issue's reporter uses out-of-band: a special net per power/
  ground rail, rails, straps, vias, tap/endcap/fill instances).
- **`warnings`** — a top-level `array<string>`, `[]` when there is nothing
  to say. The CLI additionally writes each entry to **stderr** (in both
  `--format json` and `--format text`), so an operator who never opens the
  JSON still sees it; `--format text` also prints the placed counts in its
  run summary unconditionally, problem or not.

Two conditions warn:

1. **`request.power` omitted.** Always warned — no power delivery was
   *requested*, so the run's numbers are not a signoff result whatever the
   DEF turns out to contain. The rest of the sentence is **derived from the
   measured counts**, never from a fixed template, because what an omitted
   block actually places is library- and stage-dependent:
   - on `gf180mcu_fd_sc_mcu9t5v0`/`gf180mcu_fd_sc_mcu7t5v0` (no row-rail
     fallback) the DEF really is empty of power delivery, and the warning
     says so: "…the produced DEF has no tapcell instances, endcap
     instances, filler-cell instances, a SPECIALNETS section, FOLLOWPIN
     rail segments, STRIPE strap segments, PDN vias (0 tapcell(s), 0
     endcap(s), 0 filler cell(s), …). The layout has no power delivery, no
     substrate/well taps and no fill…";
   - on `sky130_fd_sc_hd` at `target_stage: "route"` the row-rail fallback
     (issue #1442, below) draws real VPWR/VGND `FOLLOWPIN` rails and runs
     `filler_placement`, so the warning narrows to what is genuinely
     absent: "…the produced DEF has no tapcell instances, STRIPE strap
     segments, PDN vias (0 tapcell(s), 0 endcap(s), 5 filler cell(s), 2
     power special net(s), 12 FOLLOWPIN rail segment(s), 0 STRIPE strap
     segment(s), 0 PDN via(s)). What it does carry (the cell library's
     row-rail fallback, issue #1442) is not a power grid on its own…".
2. **`request.power` supplied but the DEF is missing part of it.** The
   transcription-error case: a strap layer/pitch/width that draws nothing
   produces the same structurally-empty grid as omitting the block, and is
   just as silent. The warning names exactly which checks failed.

A third producer appends to the same array (issue #1985): when the
row-rail fallback actually ran (`power.row_rail.emitted: true`, which
implies condition 1 above also fired — the fallback only runs when
`request.power` was omitted), `warnings` additionally carries an explicit
row-rail caveat stating that the grid is horizontal rails plus fillers
only — no vertical straps, no tapcells, no multi-layer PDN vias — and is
therefore **not PDN-complete**. Condition 1's warning is measured from the
DEF and correctly declines to claim "no rails" on this path; the caveat is
the structural statement that what *was* drawn (one follow-pin layer) is
not a power grid on its own, even when every measured count came back
nonzero. See "Row-rail fallback" below for why the response now says so in
its own artifact.

A fourth producer appends to the same array (issue #7411): when any
stage's own Liberty read made OpenSTA **discard a timing model** —
`[WARNING STA-1253]` (a timing table names a `lu_table_template` the
library does not define) followed by `[WARNING STA-1311]` (the timing
group left with no table models) — `warnings` carries one entry naming
the per-code counts and stating the consequence: timing groups without a
delay model were discarded, so this run's timing numbers (`timing_status`,
`worst_slack_ns`, `fmax_mhz`, …) may omit the paths launched through
them — for a sequential cell's CLK-to-Q group, typically every
register-launched path. Every stage script reads the same deck, so
identical lines are deduplicated across stages and a repeated warning is
counted once; a `--resume`d stage's warnings are recovered from its
retained `openroad-logs`. A clean deck adds no entry (`warnings` is
byte-identical to a pre-#7411 run), and the run is never refused or
downgraded — the counts alone cannot establish how many paths were
affected. The verbatim warning lines live in the retained openroad logs;
`klt sta`'s per-corner `liberty_warnings` block is the machine-readable
counterpart ([`sta.md`](sta.md), "Liberty model warnings").

A fifth producer reads the same block (issue #10925). A macro's
`create_blockage` does not bind `tapcell`, so tap and end-cap cells can sit
inside it (see "Macro keep-outs" above). `power.placed.tapcells_in_blockage`
and `endcaps_in_blockage` count them, and a nonzero count adds one entry
naming both. A measured zero adds nothing, `null` counts (no DEF at this
stage, no LEF `SIZE` for an instanced master) add nothing, and neither moves
`status` or `power.placed.status`: the audit grades the grid, and these
cells are documented behaviour, not a hole in it.

**Each supply is graded on its own.** The `followpin_segments`/
`stripe_segments`/`pdn_vias` checks require *every* expected net to carry
that structure, not the pair to sum to one: a DEF with a fully routed `VDD`
and a bare `- VSS + USE GROUND ;` entry is a grid on one supply and a name
on the other, and grades `partial`, with the warning naming the deficient
net ("… (on special net(s) VSS)").

**Evidence, not assumption.** `power.placed.evidence` is `"def"` only when a
DEF was read *and* parsed; then every count is a measurement and a `0` means
zero. Otherwise it is `"unavailable"`, every count is `null`, and
`unavailable_reason` says why — no DEF is written at the `"floorplan"`
stage, the file could not be read, it carries no `COMPONENTS` section, or
one of its sections is malformed. "Parsed" is deliberately strict, and
fails closed:

- the `COMPONENTS` section must contain exactly the number of records its
  own header declares (`END COMPONENTS` itself is optional once they are
  all present). A section cut short — or one whose records ran into the
  next section because its `END` line never arrived — would otherwise
  report the records nobody read as a measured `0 fillers`;
- a `SPECIALNETS` section that is present must likewise match its declared
  record count and terminate its last record's `;`. A file that stops
  mid-record is unknown evidence, not a smaller grid: an unfinished
  `NEW met4 10 + SHAPE STRIPE` carries a shape but no geometry, and is
  never counted as a placed strap (a statement only counts once it carries
  a routing-point group or a via). A DEF with **no** `SPECIALNETS` section
  at all stays a measured zero — DEF omits empty sections entirely.

A measured zero and unavailable evidence are different
answers and are never conflated; a supplied `request.power` whose result
cannot be verified warns too ("could not be verified"), rather than passing
by default.

**This warns, it does not refuse.** `request.power` stays optional — a
floorplan-exploration run has no reason to build a PDN — so `status` stays
`"ok"` and the exit code stays `0`. A caller that wants a hard gate composes
it: fail on a non-empty `warnings`, or on
`power.placed.status != "complete"`.

**Shipping a platform-default PDN recipe was deliberately not part of
#2086; it is now its own field.** See "Platform PDN presets" immediately
below (issue #2123).

### Platform PDN presets: `power.preset` (issue #2123)

The audit above *catches* a half-transcribed `power` block. Not having to
transcribe one is strictly better. Before `power.preset`, the only way to
build a real PDN was to copy a platform's `pdn_grid_strategy_*.cfg` /
`pdn.tcl` into `power.straps`/`power.connects` field for field — exactly the
kind of thing that half-works silently.

`power.preset` names a shipped recipe instead:

```json
"power": { "preset": "gf180mcu_7t_6M", "power_net": "VDD", "ground_net": "VSS" }
```

That request is **equivalent to**, not merely similar to, the hand-written
block: the preset is expanded into `straps`/`connects` *before* validation,
so it runs through the same checks, emits the same `add_pdn_stripe` /
`add_pdn_connect` Tcl, and is echoed back in the same
`power.straps[]`/`power.connects[]` response fields. The additive
`power.preset` response field names which recipe produced them (and is
`null` for a hand-written block), so a preset run is auditable rather than
opaque. The generated Tcl is kept under `.klt/place-and-route/` as usual, so
the fully-expanded grid is inspectable too.

**Supported presets.** The three ORFS-derived recipes were transcribed from
`The-OpenROAD-Project/OpenROAD-flow-scripts` @
`95ebc50a258390f4c7896e5f04db743f62279c2d` (2026-09-19); `"sg13g2"` (issue
#2447) and `"sg13cmos5l"` (issue #11310) come from IHP-Open-PDK instead —
v0.3.0 and v.0.4.0 (`266cbed6`) respectively — because IHP ships no ORFS
platform at all:

| `preset` | `pdk.cell_library` | Upstream source | Straps (bottom→top) | Via-stack tuning |
| --- | --- | --- | --- | --- |
| `"gf180mcu_7t_6M"` | `gf180mcu_fd_sc_mcu7t5v0` | ORFS `flow/platforms/gf180/openROAD/pdn/pdn_grid_strategy_7t_6M.cfg` | `Metal1` w 0.600 / p 3.92 / off 0, followpins · `Metal4` w 4.480 / sp 0.56 / p 44.8 / off 22.4 · `Metal5` w 4.480 / p 89.6 / off 44.8 | `Metal1↔Metal4`: `max_columns 5`, `ongrid {Metal2 Metal3 Metal4}`; **no** `split_cuts` — a deliberate deviation from the ORFS cfg (issue #4301: its `-split_cuts {Metal3 0.128}` produced DRC-dirty vias under `klt drc --deck gf180mcu`). `Metal4↔Metal5`: none. |
| `"gf180mcu_9t_6M"` | `gf180mcu_fd_sc_mcu9t5v0` | ORFS `flow/platforms/gf180/openROAD/pdn/pdn_grid_strategy_9t_6M.cfg` | `Metal1` w 0.900 / p 5.040 / off 0, followpins · `Metal4`/`Metal5` identical to the 7t row above | `Metal1↔Metal4`: `max_columns 5`, `ongrid {Metal2 Metal3 Metal4}`, **no** `split_cuts` — the same deliberate deviation from the ORFS cfg as the 7t row, measured DRC-dirty on this preset too (issue #4301). `Metal4↔Metal5`: none. |
| `"sg13g2"` | `sg13g2_stdcell` | IHP-Open-PDK v0.3.0 `libs.tech/librelane/config.tcl` (+ `libs.tech/librelane/sg13g2_stdcell/config.tcl` for `PDN_RAIL_WIDTH`) | `Metal1` w 0.44 / **p 7.56 (derived — see below)** / off 0, followpins · `TopMetal1` w 2.2 / sp 4.0 / p 75.6 / off 13.6 · `TopMetal2` w 2.2 / sp 4.0 / p 75.6 / off 13.6 | none — that config names no via-stack tuning |
| `"sg13cmos5l"` | `sg13cmos5l_stdcell` | IHP-Open-PDK v.0.4.0 `ihp-sg13cmos5l/libs.tech/librelane/config.tcl` (+ `.../sg13cmos5l_stdcell/config.tcl` for `FP_PDN_RAIL_WIDTH`); its header states the stack: `# CMOS5L: M1-M4-TM1 (no Metal5, no TopMetal2)` | `Metal1` w 0.44 / **p 7.56 (derived, as for `"sg13g2"`)** / off 0, followpins · `Metal4` w 1.0 / sp 2.0 / p 50.0 / off 10.0 · `TopMetal1` w 2.0 / sp 4.0 / p 50.0 / off 10.0 | none — that config names no via-stack tuning |
| `"asap7sc7p5t"` | `asap7sc7p5t_28`, `asap7sc7p5t_rvt`, `asap7sc7p5t_28_R` | ORFS `flow/platforms/asap7/openRoad/pdn/grid_strategy-M1-M2-M5-M6.tcl` (M1/M2 rails verbatim; M5/M6 deviate, see below) | `M1`/`M2` w 0.018 / p 0.54 / off 0, followpins · `M5` w 0.216 / sp 0.312 / p 5.4 / off 0.312 · `M6` w 0.288 / sp 0.096 / p 5.376 / off 0.344 | `M2↔M5`: `max_columns 1`, `ongrid {M3 M4}`. `M5↔M6`: `max_columns 1`. |
| `"sky130hd"` | `sky130_fd_sc_hd` | ORFS `flow/platforms/sky130hd/pdn.tcl` | `met1` w 0.48 / p 5.44 / off 0, followpins · `met4` w 1.600 / p 27.140 / off 13.570 · `met5` w 1.600 / p 27.200 / off 13.600 | none — that config's two `add_pdn_connect` lines carry no flags |

(The two gf180mcu configs differ in exactly one place: the taller 9-track
row's own `Metal1` rail width/pitch. `platforms/gf180/config.mk`'s
`PDN_TCL ?= …/pdn_grid_strategy_$(TRACK_OPTION)_6M.cfg` is what selects
between them per `TRACK_OPTION`.)

**Minimum core size per preset.** The pre-flight fit check ("Minimum core
width for a PDN grid", issue #2170, above) rejects a core smaller than
`offset_um + 2 × width_um + spacing_um` for any strap layer, where `spacing_um`
defaults to `pitch_um / 2 − width_um` snapped down to the tech LEF's
manufacturing grid. Each strap is measured against the core dimension
perpendicular to its routing direction (a `VERTICAL` layer against core
width, a `HORIZONTAL` one against core height), so the largest value per
dimension governs. The `followpins` rails (`Metal1`/`met1`) are not measured by
this check.

| `preset` | Strap layer (direction) | Minimum core dimension | Governs |
| --- | --- | --- | --- |
| `"gf180mcu_7t_6M"` | `Metal4` (vertical) | 31.92 µm (width) | |
| | `Metal5` (horizontal) | 94.08 µm (height) | height ≥ 94.08 µm |
| `"gf180mcu_9t_6M"` | `Metal4` (vertical) | 31.92 µm (width) | |
| | `Metal5` (horizontal) | 94.08 µm (height) | height ≥ 94.08 µm |
| `"sg13g2"` | `TopMetal1` (vertical) | 22.0 µm (width) | |
| | `TopMetal2` (horizontal) | 22.0 µm (height) | width and height ≥ 22.0 µm |
| `"sg13cmos5l"` | `Metal4` (vertical) | 14.0 µm (width) | |
| | `TopMetal1` (horizontal) | 18.0 µm (height) | width ≥ 14.0 µm, height ≥ 18.0 µm |
| `"asap7sc7p5t"` | `M5` (vertical) | 1.056 µm (width) | |
| | `M6` (horizontal) | 1.016 µm (height) | width ≥ 1.056 µm, height ≥ 1.016 µm |
| `"sky130hd"` | `met4` (vertical) | 28.74 µm (width) | |
| | `met5` (horizontal) | 28.8 µm (height) | width ≥ 28.74 µm, height ≥ 28.8 µm |

The `Metal5` row matches the `PDN-0185` example above (94.08 µm). A small
block should choose `floorplan.method: "explicit"` with a `core_area_um`
at least this large, rather than `"utilization"`, whose derived core can fall
below it and is then rejected up front. These values were produced by calling
`strap_min_core_um` over `_PDN_PRESETS` (manufacturing grid 0.005 µm for
`sky130hd` and both `gf180mcu_*` presets, read from the installed tech LEFs;
`sg13g2` and `sg13cmos5l` pin explicit `spacing_um` values (4.0 and 2.0/4.0
µm), so their values do not depend on the grid). Layer directions for
`sky130hd` and `gf180mcu_*` were read from the tech LEFs; `sg13g2`'s from
this document's `PDN_VERTICAL_LAYER TopMetal1` transcription, `TopMetal2`
being its horizontal partner; `sg13cmos5l`'s from its own
`sg13cmos5l_tech.lef` (`Metal4` `DIRECTION VERTICAL`, `TopMetal1`
`DIRECTION HORIZONTAL`), which match its `FP_PDN_VERTICAL_LAYER`/
`FP_PDN_HORIZONTAL_LAYER` roles.

**One number in each IHP row (`"sg13g2"`, `"sg13cmos5l"`) is derived, not
cited.** Every other value in the table above appears literally in the file
its row names. The `Metal1` rail's pitch, 7.56, does not: IHP's LibreLane
config states no rail pitch at all, because `-followpins` takes its placement
from the standard-cell
rows themselves. 7.56 is this repo's own derivation — 2× the 3.78 µm
`CoreSite` row height, i.e. one VDD/VSS rail pair. The preset entry's own
`source` string says so too, so a reader re-deriving the recipe from
`libs.tech/librelane/config.tcl` is not left hunting for a number that is not
in it. (This is the same geometry the `sg13g2_stdcell` PDN section above
documents as an explicit `power.straps` block under issue #2441; the preset
is that block, shipped so no caller has to retype it.)

**`"asap7sc7p5t"` deviates from the ORFS config on purpose (issue #4494).**
ORFS uses `M5` w 0.12 / p 5.4 / off 0.300 and `M6` w 0.288 / p 5.4 / off
0.513. Measured with the packaged `asap7.drc` (`klt drc --engine klayout`,
tiny routed block, `output_dbu_um` 0.00025, M4/M5 track offsets 0.012 and
M6/M7 0.016 per #4493): the ORFS-width `M5` strap lands a 24 nm `V4` cut in
a 120 nm strap, so `V4.M5.AUX.2` fired 1,332 times, with `M4.AUX.1`/`M4.AUX.2`
from the off-grid `M3`/`M4` stub and `M5.AUX.1`/`M6.AUX.1` from strap edges.
The shipped recipe uses a 0.216 µm `M5` strap, the only
width for which the tech LEF has a wide `V4` bar (`VIARULE
M5_M4widePWR0p864`). `ongrid {M3 M4}` snaps the stub onto the tracks and
`max_columns 1` clears the `V5.M5.EN.1`/`V5.M6.EN.2` hits. Both strap-edge
checks were clean on the original seven-inverter block (24 µm core, reported
origin 0.96 µm, PR #4499). The wide `V4` bar's zero `M4` enclosure left
369 `V4.M4.EN.1` and 13 `V4.M5.EN.2` markers. The request exposes no control
for that enclosure. That run also had two `M5.W.3` markers, from the
edge-pairing `W.3` check that #7339 has replaced. Its request and GDS were
never committed, so those two remain unattributed. Re-measured 2026-11-23
(issue #7526): a seven-inverter chain routed as above, with an explicit
24 µm core at a 0.96 µm origin (ASAP7 cells `f970bd3`, klayout-tools
`5634acd86`, OpenROAD `26Q3-1510-g6cb3f2b704`, KLayout 0.30.12), reported
**zero** `M5.W.3` from both the pre-#7339 deck and the current deck on the
same GDS, with 445 `V4.M4.EN.1` and 20 `V4.M5.EN.2` markers, so it is not
the original geometry. Its only minimum-width `M5` shapes are three pin
stubs. The two next to a strap sit 384 nm and 480 nm from its edge, the
distances the check pairs, but do not overlap it; the one strap a stub does
overlap has its edge 912 nm away. Lengthening that nearer strap to reach
the two stubs beside it (a hand edit of the routed GDS, not a route) made
the pre-#7339 deck report two cross-polygon markers (issue #7226), 384 and
480 nm from strap edge to stub edge, and the current deck none.
At block scale `M3.S.2` was a further known residual (issue #6030): ~15
markers per ~10^3 `M2`->`M5` crossings, measured at klayout-tools 0.9.2 (a
count that scales with block size, not a fixed number). They sit on
`pdngen`'s own `M2`->`M5` stub patches, not on router metal, where a stack
stub can land closer than the deck's 25 nm tip-to-side `M3` spacing
(`M3.S.2`, Table 3.12.1).
No `power.connects[]` field moves them: `max_columns` is already minimal and
is across-track, `ongrid {M3 M4}` is the recipe's purpose (dropping it
re-introduces the families above), `split_cuts` is measured DRC-dirty on
gf180mcu (issue #4301), and the stub patch shape comes from the tech LEF.
That is an upstream OpenROAD `pdngen` limitation; the preset itself is
unchanged here.

**These three families are repaired after the merge (issue #6909).** No
request-level geometry can express the fix — the `V4` cut row's `M4`
landing is the tech LEF's `ENCLOSURE 0 0 0 0` via metal, the endmost cut of
each strap sits flush with the strap end, and the stub's 34 nm side edge is
what makes the adjacent 36 nm track's 18 nm gap a tip-to-side case — so the
DEF -> GDS merge now runs an ASAP7-only `power_stack_repair` pass (the
response field above) that extends each failing `V4` cut's `M4` landing 12
nm left and right (the across-track geometry, and with it `M4.W.1`/`W.3`,
`AUX.1`, `AUX.2`, is untouched), extends the strap 12 nm past each endmost
cut, and lengthens every short stack stub to 44 nm, which moves its side
edges into the deck's long-edge class where the 18 nm adjacent-track gap is
legal. Every M4/M5 patch is drawn only when the metal it adds, plus the
spacing ring the deck's family asks for around it, contains no other
polygon of the same layer; an M3 stub strip must also leave the deck's
M1–M3 spacing rules (`S.1`–`S.6`) with no new violation, re-checked
locally before it is drawn (upward when downward would add one). So a
patch can only merge with the conductor it repairs, and a target that
cannot be repaired safely is reported in `left`, never forced. Measured before/after on the 97-inverter `place_and_route_drcfill`
block at `core_margin_um: 1.0` (klayout-tools `6bd18bbc8`, OpenROAD
`26Q3-1510-g6cb3f2b704`, KLayout 0.30.12, packaged deck, no waivers):
`V4.M4.EN.1` 17 -> 0, `V4.M5.EN.2` 4 -> 0, `M3.S.2` 1 -> 0, `M1.S.4` 7 ->
7 and `M5.AUX.1` 8 -> 8 — no other family rises, and the extraction of the
repaired stream is connectivity-identical to the unrepaired one (same net
and incidence structure; VDD/VSS stay distinct). What remains on a preset
block is `M1.S.4` (`VIA_*` pad tips, #4508) and the origin-dependent
strap-edge families of the next paragraph; every non-ASAP7 PDK reports
`power_stack_repair: {"status": "skipped", ...}` and its GDS is
byte-identical.

**Strap edges depend on the snapped core origin.** At `core_margin_um: 0.96`,
the 97-inverter chain using the `place_and_route_drcfill` request (20% utilization)
had zero `V4.M5.AUX.2`, `M4.AUX.1`, `M4.AUX.2`, `M4.W.3`, `M5.AUX.1` and
`M6.AUX.1`. The first routed DEF `ROW` started at (972, 1080) nm. The
following runs varied only the requested margin (2026-11-18, klayout-tools
`94950eeee`, OpenROAD `26Q3-1510-g6cb3f2b704`, KLayout 0.30.12, packaged
`asap7.drc`, lambdapdk v0.2.17).

| `core_margin_um` | First row x, y (nm) | `M5.AUX.1` | `M6.AUX.1` |
| ---: | ---: | ---: | ---: |
| 0.864 | 864, 1080 | 8 | 0 |
| 0.918 | 918, 1080 | 8 | 0 |
| 0.96 | 972, 1080 | 0 | 0 |
| 1.0 | 1026, 1080 | 8 | 0 |
| 1.188 | 1188, 1350 | 0 | 8 |

Among these origins, M5 was clean at x = 972 and 1188 nm, both 12 nm modulo
the deck's 24 nm grid. At x = 1026 nm the first strap's edges were at 1230
and 1446 nm, both 6 nm off grid. M6 checks the horizontal edges against a
32 nm grid. At the 1.0 µm margin, a 32-output fan-out also had eight
`M5.AUX.1` markers at both 20% and 40% utilization. Rerun the same request
with `power` omitted to isolate the PDN contribution. All three 1.0 µm runs
then had zero `M5.AUX.1` markers. To confirm attribution, compare the marker
coordinates with the strap edges in the routed DEF's `SPECIALNETS`. To move
a strap, expand the preset into explicit `power.straps` and `power.connects`
and adjust the affected layer's `power.straps[].offset_um` relative to the
snapped origin.

**`preset` and explicit `straps` are mutually exclusive.**
Supplying both is a validation error — deliberately, rather than a
per-field override. A partial override would recreate the very failure mode
presets exist to remove: a request that *looks* like it cites a platform
config while silently carrying one hand-edited value. To run a tweaked
variant, copy the geometry out of the table above and supply it explicitly;
the response's `power.preset: null` then records that the run is not the
platform recipe.

**A preset may only be used with the library it was transcribed for.** A
`gf180mcu_*` recipe against `sky130_fd_sc_hd` is rejected at validation
rather than handed to `pdngen`, where `Metal4` straps on a sky130 stack
would surface as an obscure engine error — or, worse, draw nothing and land
as a `"partial"` grade from the audit above. An unknown preset name is
likewise a validation error listing the supported set, matching the existing
`_TAPCELL_CELLS`/`_FILLER_CELLS` "supported: …" error shape.

**Not carried over from those configs**, because this command emits no
equivalent Tcl for *any* request, preset or explicit: their `global
connections` / `voltage domains` sections (built instead from the
per-library pin-pattern table, any `power.global_connections[]` rules
(issue #10923) and the caller's own `power_net`/`ground_net` — which default
to the same `VDD`/`VSS` all four configs use), and `define_pdn_grid`'s
`-pins {Metal5}`/`-pins {met5}` (see
the row-rail fallback below for why PG nets are deliberately never promoted
into the top-level DEF `PINS` / Verilog port list here). `pdn.tcl`'s own
`macro grids` section — the one piece of those four configs this command
*does* now have an equivalent for — is emitted per macro only when that
macro declares its own `macros[].halo`; see "Macro halos" above.

**Live verification.** The three ORFS presets were run end to end against a
real `openroad` (`26Q3-2056-g41a28926b9`, `openroad/orfs:latest`) and real
volare/ciel PDK installs on 2026-09-19 — the GCD worked example,
`klt synthesize` → `klt place-and-route` through a full detailed route, with
`"power": {"preset": …}` and no hand-written strap geometry at all. Each
reached `power.placed.status: "complete"`, `power.placed.missing: []` and
`warnings: []` under the measured audit above. `"sg13g2"`'s geometry was
verified the same way on 2026-09-24 against `openroad
26Q3-1278-g4421880472` + a real fetched IHP-Open-PDK v0.3.0 install, as the
explicit `power.straps` block issue #2441 landed (`route_drc_violation_count:
0`; see the `sg13g2_stdcell` section above for that run's full numbers) —
the preset table now holds exactly that block, so the preset path and the
explicit path resolve to the same geometry by construction. Automated as
`test_integration_real_openroad_preset_pdn_{sky130hd,gf180mcu_9t,gf180mcu_7t,sg13g2}`
in `tests/test_place_and_route.py`, gated (skipped, never failed) on a
machine without both halves of the toolchain, exactly like the existing
worked-example integration tests.

**Macro-specific PDN grids** were out of scope for this section's own v1 —
`pdngen` built only the flat standard-cell grid (`define_pdn_grid` with no
`-macro`). Issue #2635 closed that gap additively: `define_pdn_grid -macro`
Tcl is now emitted per macro that declares its own `macros[].halo` — see
"Macro halos" above.

**`write_verilog` strips the new physical-only cells.** When `request.power`
is set, the `"route"` stage's `write_verilog` call (see "As-built netlist"
above) additionally passes `-remove_cells` naming the tapcell/endcap/filler
masters this run used — keeping `verilog_path` diffable against `klt
synthesize`'s own netlist, which never contains them.

### Row-rail fallback: a real routing obstruction even with `request.power` omitted (issue #1442)

`request.power` omitted does **not** mean the `"route"` stage's generated
Tcl is silent about power geometry any more. `sky130_fd_sc_hd`'s own
`_ROUTING_LAYER_RANGE` entry (`met1`-`met5`) opens `met1` up to ordinary
signal routing — the exact same layer that library's standard-cell
`VPWR`/`VGND` row rail lives on. A real ORFS run is safe doing this only
because a real PDN (`pdngen`) always runs *before* `global_route` there,
drawing each row's rail as one continuous `-followpins` shape spanning the
row's full width — a real, pre-existing obstruction the router always
avoids, independent of which cells happen to occupy a given gap in that
row. `klt place-and-route` uniquely allows reaching the `"route"` stage
with no PDN at all; without *some* row-rail shape already drawn there,
every unfilled row gap was genuine free routing space on `met1`, and the
router could legally route a signal net straight across it — a real,
`klt drc`-invisible short once a filler cell's own PG strap later landed in
that same gap.

So, at the very start of the `"route"` stage (before
`set_routing_layers`/`global_route`), whenever `request.power` was **not**
given and `pdk.cell_library` is `sky130_fd_sc_hd` (the only library this
defect affects — `gf180mcu_fd_sc_mcu9t5v0`'s own routing range starts one
layer *above* where its row rail lives, so its router never shares a layer
with it in the first place), this command now unconditionally emits:

```tcl
add_global_connection -net {VPWR} -inst_pattern {.*} -pin_pattern {VPWR} -power
add_global_connection -net {VGND} -inst_pattern {.*} -pin_pattern {VGND} -ground
global_connect
set_voltage_domain -name {CORE} -power {VPWR} -ground {VGND}
define_pdn_grid -name {row_rail} -voltage_domains {CORE}
add_pdn_stripe -grid {row_rail} -layer {met1} -width {0.48} -pitch {5.44} -offset {0} -followpins
pdngen -dont_add_pins
```

`VPWR`/`VGND` are the library's own literal standard-cell pin names (not a
caller-chosen net — there is no `request.power.power_net`/`.ground_net` to
alias to here), and the strap geometry is the exact same `met1` stripe a
full `request.power` PDN run would draw for a `met1` strap (sourced from
the same real `platforms/sky130hd/pdn.tcl` this command's full PDN path
already cites). This is deliberately **not** a full PDN: no `tapcell`, no
vertical straps — it exists only to give the router a real obstruction, not
to make a `request.power`-less run electrically complete on its own.
`define_pdn_grid` deliberately omits `-pins` *and* `pdngen` carries
`-dont_add_pins`: two independent OpenROAD mechanisms that each promote
`VPWR`/`VGND` into a real top-level interface if left on. `-pins` (on
`define_pdn_grid`) would add them to the routed DEF's own top-level `PINS`
section (confirmed live: 52 → 54 promoted pins with `-pins {met1}` given);
`pdngen` *without* `-dont_add_pins` — even with `-pins` already
omitted — separately promotes them into this design's own top-level
**Verilog** port list (confirmed live: `module gcd (clk, ..., result);`
grows to `module gcd (clk, ..., result, VPWR, VGND);`), which broke this
issue's own equivalence-check regression suite (`tests/test_equiv.py`)
against `klt synthesize`'s netlist (which never declares those ports).
Both flags are needed; neither the DEF `PINS` section nor the as-built
Verilog module interface changes shape because of this fallback — only the
real `SPECIALNETS` row-rail shapes are new.

Once the row rail exists, this same `"route"` stage's `filler_placement`/
`global_connect` call (issue #1091's own call, previously gated on
`request.power` alone) now also runs — safely, because the row-rail
obstruction above already precedes `global_route`. This is what actually
closes every unfilled row gap (see "Design decision: the `klt power` `gcd`
fixture" below); the row-rail obstruction on its own only prevents the
router from crossing a gap, it does not fill one.

The response's own `power.row_rail` field
(`emitted`/`layer`/`power_net`/`ground_net`/`filler_masters`) reports
exactly what this fallback did — `emitted: false` whenever `request.power`
was given (a `request.power`-bearing run's real PDN already covers this, if
its own `straps[]` include the row-rail layer) or `cell_library` has no
verified row-rail entry.

**`warnings[]` says in the artifact what this section says in the docs
(issue #1985).** The "deliberately **not** a full PDN" statement above
lives only in this repository — and it has already been re-described
differently elsewhere: a driver in another repo cited this same
Metal1-only grid as "the standard treatment for a macro too small to host
a multi-layer chip-level grid", a claim one of the two readings does not
survive. So whenever `power.row_rail.emitted` is `true`, the response's
top-level `warnings[]` array (issue #2086's, extended by #1985) carries an
explicit caveat naming the fallback's layer and what it did *not* build:

> power.row_rail fallback (issue #1442) drew only single-layer met1
> follow-pin row rails (plus filler cells): no vertical straps, no
> tapcells and no multi-layer PDN vias exist, so this layout is not
> PDN-complete. Supply request.power (see docs/cli/place-and-route.md,
> 'Power delivery') before treating this run's numbers as a power
> signoff.

The same string goes to **stderr** like every other `warnings` entry, and
a caller that wants a hard gate composes it: fail on a `warnings` entry
naming the row-rail fallback, or on `power.row_rail.emitted == true`, in
addition to the `power.placed` gates above. It never fires alongside a
real PDN — `emitted` is `false` whenever `request.power` was given — so a
full-PDN run's `warnings` stays exactly what the measured audit alone
produces (`[]` when that audit came back `complete`, apart from the static
gf180mcu deck entries described next).

**Deck-known gf180mcu configurations also warn (issue #7311).** Every entry
above is *measured* — from the DEF, or from what the request omitted. Two
configurations on powered gf180mcu runs can produce violations under the
bundled deck. A run using these settings used to report `status: "ok"`
with `warnings: []`.

- `power.connects[].split_cuts` applied on `gf180mcu_fd_sc_mcu9t5v0` or
  `gf180mcu_fd_sc_mcu7t5v0` (explicitly, or by overriding a preset's
  `connects`) — see "Strap spacing and via-stack tuning" and "Split-cut pitch
  and deck checks" above;
- an effective `power.tapcell_distance_um` above 15 µm on either library.
  This can come from `power.tapcell.distance_um` or the library declaration
  (`library.tapcell.distance_um`). See "Tapcell pitch" above.

Each adds a `warnings[]` string beginning `gf180mcu deck warning (issue
#7311)`, derived from the request alone: the first names the applied
`-split_cuts`, the seven rule ids it is measured to trip and #4301; the
second names the two `comp.tap_distance.{nwell,psub}.mv.1` rules, the
effective pitch and whether it is the per-library default or a
`power.tapcell.distance_um` override. The 15 µm limit is read from the deck's
own rule table, so the two cannot drift. They go to stderr like every other
entry and change nothing else — `status`, the exit code and
`route_drc_violation_count` keep their meanings — which is the point: when
one of these shapes is present, `status: "ok"` must not read as "DRC-clean
under `klt drc --deck gf180mcu`". A default-pitch preset run carries neither
entry (its `warnings` is the measured audit's alone) since #9238 put the
table pitch at the deck's reach.

The split-cuts entry is the *fallback* (issue #9239): its "other `split_cuts`
values are unverified" claim holds only while no deck measurement exists. A
`"route"`-stage run on either gf180mcu library with a `Metal3` split also
reports `power.split_cuts_drc`, and then that block speaks instead —
`"violations"` replaces the static entry with the measured per-rule counts,
and `"clean_partial"` replaces it with silence. While the block is
`not_checked` (a deck error, an incomplete rule run, a split on another
layer) or `null` (an earlier stage, another PDK), the static entry stays.
For this tuning the old open question (#4348) is settled by measurement: the
overlapped cuts are not 0.26 um squares and the split vias' own vertices are
off the grid, so these are real hits rather than a deck misfire; ordinary
merged via arrays are a separate question this issue does not touch. Run
`klt drc` on `gds_path` for the full-deck verdict either way.

**Design decision: the `klt power` `gcd` fixture.** `tests/corpus/
place_and_route/gcd.gds.gz` is also `klt power`'s own "no PDN, fragmented
per-row islands" regression fixture (`docs/cli/power.md`'s worked example).
Regenerating it with this fallback in place measurably changes that island
topology — within each row, previously-separate per-cell `VPWR`/`VGND`
islands now bridge into one continuous per-row shape (still disconnected
*across* rows, since no vertical straps exist). This PR intentionally does
**not** regenerate the committed `gcd.gds.gz`/`mult8.gds.gz` fixtures or
re-pin every downstream test that depends on their exact contents (`klt
drc`/`klt extract`/`klt lvs`/`klt power`'s own pinned counts) — that is a
separate, independently-reviewable "fixture regeneration" change (see
`tests/corpus/place_and_route/regenerate.sh`'s own docstring: "a
deliberate, reviewed act ... never a CI step"), tracked as its own
follow-up issue. When that regeneration lands, `klt power`'s own "no PDN"
regression fixture should move to a dedicated, frozen copy (e.g.
`gcd_no_pdn.gds.gz`, a snapshot of today's fixture) rather than staying
implicitly coupled to whatever `tests/corpus/place_and_route/gcd.gds.gz`
happens to contain after each future regeneration.

**Resolved by issue #2079 — and not the way the paragraph above predicted.**
Rather than regenerating `gcd.gds.gz` *with* a PDN and freezing a
`gcd_no_pdn.gds.gz` snapshot of the old contents,
`tests/corpus/place_and_route/gcd-pdn.gds.gz` was added **beside** it: the
same design, the same pipeline, with a real `request.power` PDN (ORFS's own
`platforms/sky130hd/pdn.tcl` met1-followpins rail plus met4/met5 straps,
`power_net`/`ground_net` = `VPWR`/`VGND`). That inverts the freeze —
`gcd.gds.gz` *is* the frozen "no PDN" copy, left byte-identical, so every
pinned count cited against it (`klt drc`/`klt extract`/`klt lvs`/`klt
power`'s own) stays valid and nothing needed re-pinning. The two are paired
controls, chosen by what is under test: this design's supplies resolve to
**17 islands per net** on `gcd.gds.gz` and to exactly **one** on
`gcd-pdn.gds.gz`, where `klt lvs`'s `power_connectivity` block reports
`"match"` across 1349 instances. See `tests/corpus/README.md`'s "`gcd-pdn`"
section for the full provenance and the four checks `regenerate.sh` gates
that fixture on.

## Physical rebuild per corner (`pdk.rebuild_corners`, issue #3507)

`pdk.corner` selects the one liberty deck the repair passes see, so a caller
that needs a *physically rebuilt* result at several corners used to issue N
independent runs. `pdk.rebuild_corners` makes that one request:

```json
"pdk": {"cell_library": "sky130_fd_sc_hd",
        "rebuild_corners": ["tt_025C_1v80", "ss_100C_1v60"]}
```

Each corner is an independent unit — the full flow with that corner as
`pdk.corner` — written to its own `.klt/place-and-route/<corner>/` directory
(held under the same output-directory ownership as a single run). Units run
serially in-process by default, or on the Spot batch fleet with
`--backend batch` (see "Backend selection" below). A request without the field
behaves, and reports, exactly as before.

The report is a different shape from a single run's. `schema_version` stays
`1`: the field and the report it selects are additive, and nothing an
existing request returns changes.

| Field | Type | Meaning |
| --- | --- | --- |
| `status` | `"ok"` \| `"ok_partial"` \| `"failed"` | `"failed"` if any unit failed; otherwise `"ok_partial"` if any unit skipped a technology-LEF rule (issue #10982), else `"ok"`. |
| `rebuild_corners` | array\<string\> | The request's list, in order. |
| `failed_corners` | array\<string\> | Corners whose unit failed (`[]` when `status` is `"ok"` or `"ok_partial"`). |
| `corner_runs[]` | array\<object\> | One entry per corner, in request order. |
| `corner_runs[].corner` / `.output_dir` | string | The unit's corner and absolute output directory. |
| `corner_runs[].status` | `"ok"` \| `"ok_partial"` \| `"failed"` | The unit's own `status`, as the single-run report defines it. |
| `corner_runs[].input_content_hash` / `.deck_content_hash` | string | `sha256:` digests of the netlist and that corner's liberty deck — the per-unit provenance. Present on failed units too. |
| `corner_runs[].error` | string | The failure message for this unit. |
| `corner_runs[].error_code` / `.job_id` | string | Present on a failed unit when the error supplies a code or job ID, respectively. |
| `corner_runs[].congestion` | object | A failed local route includes its global-route table, ranked overflow regions, and raw report path under `global_route`. The fields match those on a successful route. `null_reasons` explains missing evidence. |
| *(other fields)* | | An `ok` unit carries every field of the single-run report (see "Response") flattened into its entry. |
| `engine_version` | string \| null | On a local run, the build string every unit that produced a report resolved for itself, so the `openroad -version` probe is not paid again on top of the units' runs. `null` when those units do not all name the same build — different builds, or a unit left `null` (unresolved, or itself mixed); no one corner's build stands in for the others. The probe is the fallback only when no unit produced a report (every unit failed before any stage ran). Additive contract (issue #10155). (The `--backend batch` aggregate still takes the first `ok` unit's value.) |
| `warnings` | array\<string\> | Present only when the local aggregate's own `engine_version` is `null`: one `engine version unresolved: …` entry naming each corner's build (`unresolved` for a `null` unit), or the probe's unresolved entry when no unit produced a report (issue #10155), unprefixed on stderr. A resolved aggregate omits the key, and each unit's own `warnings` is always present in its `corner_runs[]` entry. |

A request-level error fails the whole request before any unit starts (issue
#7538): the same validation a single run applies — netlist readability,
`hdl_toplevel`, the `pdk` shape, `floorplan`/`library`/`io`/`macros`/
`instance_groups`/`power`/`constraints`, `seed`, `target_stage`, the routing
and placement knobs, `post_route_spef` (its engine and a named rules file
included)/`post_route_sdf`, `portable_paths`,
`output_dbu_um` — runs once up front and raises a single `PlaceAndRouteError`
with the message the single-corner path gives, with no `corner_runs` and no
`.klt/place-and-route/<corner>/` directory written. Only a corner-dependent
failure — a liberty/LEF that cannot be resolved for that corner, or an engine
failure inside that unit — is recorded in that corner's `corner_runs[].error`.
`--backend batch` applies the same validation (issue #7583) before it packages
or uploads anything, and it takes precedence over a packaging or fleet-config
problem: a defective request is one `PlaceAndRouteError` with the same message
and no job submitted, instead of one remote failure per unit.

One failing unit does not stop the others. The command exits `1` when
`status` is `"failed"` — the aggregated report is still printed on stdout.

`--check <report>` on a multi-corner request verifies each unit: the recorded
`corner_runs[<corner>].input_content_hash`/`.deck_content_hash` against a fresh
re-hash, and `drifted` names which unit moved. `--rerun` re-runs every unit and
diffs the aggregated report.

### Backend selection (`--backend`, issue #3518)

The units of a `pdk.rebuild_corners` request run where the backend says:

| Source (highest wins) | Value |
| --- | --- |
| `--backend` flag | `local` \| `batch` |
| the request's `backend` field | `local` \| `batch` |
| `$KLT_SIM_BACKEND` (host default) | `local` \| `batch` |
| otherwise | `local` |

This is `klt sim`'s precedence (`sim.resolve_backend`). A host default of
`batch` is a *preference*: a single-unit request (no `rebuild_corners`, or a
one-element list) stays local. An **explicit** `--backend batch` (flag or
request field) on a single-unit request submits the **whole flow** — honoring
`target_stage` — as **one** fleet job (issue #5799; see "Single-unit batch run"
below). Any other value is an error.

With `batch`, each corner is submitted as one job on the same S3 job contract
as `klt sim --backend batch` (bucket, profile, provision script and runner
version gate resolve as there; `request.batch.*` is honored). All jobs are
submitted and launched first, then polled, so the fleet runs them
concurrently. Per job:

- The request's directory (minus `.klt/` and `.git/`) is uploaded as one tree,
  capped at 256 MiB, plus that unit's request (`pdk.rebuild_corners` replaced
  by `pdk.corner`). The netlist, macro LEF/GDS and a `floorplan.def_path` (method `def`) must be
  under the request directory; one outside it is refused before any upload
  (`batch_input_outside_tree`, `batch_input_too_large`). An absolute path to
  one of these inputs inside the tree is staged in the unit request as its
  archive-relative name, so the worker finds it in its own extracted copy;
  the request file and the caller's request are left unchanged. **The PDK
  deck comes from the fleet image, not the request** (issue #9421): the unit
  command forwards `--pdk` but not `--pdk-root`, so a `--pdk-root` given to
  the submitting `klt` is not forwarded, and the runner resolves the
  corner's Liberty/LEF from the image's own PDK. There is no flag to forward
  a deck; every input the request declares must live inside the request
  directory tree, and one outside it is refused rather than uploaded.
- The runner executes `klt place-and-route` on the unit request with
  `--backend local`. This flag overrides a worker's `KLT_SIM_BACKEND=batch`
  setting so the job cannot recursively submit another job. Its
  `.klt/place-and-route/` is collected into this
  host's `.klt/place-and-route/<corner>/`. Paths in the unit's report point
  there, so `--check` and `--rerun` work on a batch-produced report.
- A failed upload, launch, poll or worker run remains a batch failure. The
  submitting host never falls back to running OpenROAD locally. What a failed
  or timed-out job leaves on this host: see
  [What a failed job recovers](#what-a-failed-job-recovers-issue-11572) below.
- `request.batch.job_timeout_s` (default 14400) bounds the whole job. A worker also honors `stage_timeout_s` when it runs the individual stages locally.

#### Capacity wait (`--wait-for-capacity`, `request.batch.capacity_wait_s`, issue #9692)

The fleet is vCPU-budgeted, so a launch into a full fleet is refused with
`batch_no_capacity` (or `batch_concurrency_cap`). With a capacity wait the same
launch is retried for the same job id, after a jittered, capped exponential
backoff, until the budget runs out; the refusal is then raised with its
original code. It is the budget `klt sim`, `klt drc` and `klt pex` take, read
by the same resolver, and it applies to both batch shapes: each corner's
launch of a `pdk.rebuild_corners` request, and the one launch of a single-unit
run. The budget is **per launch**, so a many-corner request can wait up to
that many seconds for each corner in turn.

- `--wait-for-capacity SECONDS` sets it for this invocation and wins over the
  request's `batch.capacity_wait_s`. `0` means one attempt, the default.
- A negative, non-finite, boolean or non-numeric value is refused before any
  upload.
- A flag with nothing to wait for is refused rather than ignored: a run whose
  resolved backend is `local` (an explicit `--backend local`, or a host-default
  `batch` stepping back for a single unit), `--check` without `--rerun`,
  `--from-def`, and `--attach` or `--job-status` (they launch nothing).
  `--check --rerun` applies it to the re-run, and `--submit-only` to its one
  launch.

#### Fleet image profile (`request.batch.image_profile`, issue #9421)

Both supported profiles use the fleet's OpenROAD image. Each job's
`job.json` names the selected profile, which takes precedence over the
launcher's normal `pdk_variant` selection, including for `ihp-*` variants.

| `request.batch.image_profile` | 2am fleet instances | Whole-job ceiling |
| --- | --- | --- |
| Omitted or `"heavy"` | Includes 16-vCPU `.4xlarge` instances | 7200 s (2 h), `BATCH_HEAVY_MAX_JOB_SECONDS` |
| `"heavylong"` | 32-vCPU `.8xlarge` instances | 28800 s (8 h), `BATCH_HEAVYLONG_MAX_JOB_SECONDS` |

Set both fields in the request to allow the full eight hours.

```json
{"batch": {"image_profile": "heavylong", "job_timeout_s": 28800}}
```

`job_timeout_s` defaults to 14400 s (4 h), including on `heavylong`. The
worker applies the lower of the job timeout and the profile ceiling. The
client's default polling timeout allows for the job timeout plus provisioning.
Selecting `heavylong` requires `BATCH_HEAVYLONG_MAX_JOB_SECONDS` in the
`batch-fleet.env` beside the provision script. A missing or invalid ceiling, or an unsupported
profile name (including `sim`, `simlong`, `simxlong` and `stage`) raises
`batch_image_profile_invalid` before upload or launch.

The submit-side runner gates above read the **sim** image pointer. The
heavy image publishes no pointer, so the job's own runner-side preflight is
what checks the image the job actually runs on. The report records the
selection as `environment.remote.image_profile` (`fleet[]` for a
multi-corner run).

The aggregated report keeps the shape above and adds:

| Field | Type | Meaning |
| --- | --- | --- |
| `environment.backend` | `"batch"` | Present only for a batch run. |
| `environment.remote.fleet[]` | array\<object\> | One `klt sim`-style remote block per job (`job_id`, `instance_type`, `state`, `runner_klt_version`, ...), with the unit's `corner`. |
| `corner_runs[].job_id` | string | The unit's batch job. |
| `corner_runs[].error_code` | string | Failed batch units only, when the transport or the runner's klt set one (`batch_no_capacity`, `batch_poll_timeout`, `batch_job_timeout`, `batch_deck_mismatch`, ...). |

`corner_runs[].deck_content_hash` is the hash of the Liberty deck the runner
used. If the submitter can resolve the same corner's deck from the selected
PDK install, collection compares the submit-time hash with the runner's hash.
A difference fails the unit with `batch_deck_mismatch`.

#### OpenROAD threads

Set the top-level request field `"threads": 2`, or pass
`klt place-and-route request.json --threads 2` to override it. The default
is one thread. A positive integer requests that many threads per OpenROAD
process, including detailed routing, timing sweeps and the
[OpenRCX](#extracting-with-openrcx-post_route_spef_engine-issue-12654)
extraction. A shared engine launcher
passes `-threads N` before any stage Tcl runs. OpenROAD can clamp N to its
hardware limit. Every successful stage records the effective count from its
`ORD-0030` startup message in `stages[].threads`. The unit's
`environment.threads` is the count that produced its final stage.

With `"threads": "max"` or `--threads max`, local execution uses the CPUs
in the process affinity mask where available and falls back to the host CPU
count. Affinity can be wider than a CPU-time quota. Choose an integer to
bound load on a shared host. The supplied Docker wrapper adds no CPU cap.

Each batch worker resolves `max` using its own `nproc`. If an explicit
integer exceeds the worker's vCPUs, the job stops before OpenROAD and reports
`batch_threads_exceed_vcpus` with the requested count, worker capacity and
instance type. Provisioning still follows the fleet profile. Successful
rebuilt corners each report their own effective count.

On the synthesized 16-bit Sky130 GCD with pinned OpenROAD
`26Q3-1510-g6cb3f2b704`, detailed routing and the surrounding route-stage
steps took 67 s with one thread and 53 s with two. Both routed DEF and GDS
were byte-identical. The cheap `--check` therefore keeps comparing netlist and
Liberty digests. A full `--rerun` ignores thread metadata when comparing
reports, including corner units, and `--resume` reuses stages across changes
to the thread count. Older stage records imply one thread. The measured
result ruled out making the count part of artifact identity for this build.

#### Single-unit batch run (issue #5799)

A request with no `pdk.rebuild_corners` (or a one-element list) and an explicit
batch backend runs as one job — the way to move a long route off
the host. It uses the same upload, job contract, preflight and error codes as
above, with these differences:

- The request is shipped as written (`backend` dropped; a one-element
  `rebuild_corners` list becomes `pdk.corner`), so `target_stage` is honored.
- The runner's `.klt/place-and-route/` is collected into this host's
  `.klt/place-and-route/` (no `<corner>/` subdirectory).
- The report is the runner's single-run report plus `environment.backend:
  "batch"` and `environment.remote` (one remote block, `job_id` included) — not
  the `corner_runs` aggregate.
- A failed upload, launch, poll or job is an error (exit `1`) carrying the
  `batch_*` code in its error envelope; OpenROAD is never run on this host.
  A failed job's stage files are installed under
  `.klt/place-and-route/failed-<job_id>/`, and the error names that directory
  and the job's S3 `outputs/` ([below](#what-a-failed-job-recovers-issue-11572)).
- `--resume` and `request.outputs.dir` are refused with the batch backend: the
  fleet runs the whole flow and copies its artifacts back.
- The submitting `klt` polls until the job ends. To hand the run off instead,
  see "Submit now, collect later" below.

#### Submit now, collect later (`--submit-only`, `--attach`, `--job-status`, issue #9761)

A single-unit batch run moves the route off this host, but the submitting
`klt` still polls until the job ends (`request.batch.job_timeout_s`, default
4 h), so a session that ends first never collects the runner's
`.klt/place-and-route/`. Three flags split the run the way `klt sim` splits its
own ([`sim.md`](sim.md), "Asynchronous submit, status and cancel"):

```bash
# 1. Upload and launch, write the manifest, exit at once.
klt place-and-route request.json --backend batch --submit-only --format json

# 2. Any later session, any time: one status read by job id.
klt place-and-route request.json --job-status klt-par-21e626e21a04 --format json

# 3. Wait for the job, install its artifacts, report as a blocking run would.
klt place-and-route request.json --backend batch \
    --attach .klt/place-and-route/par-submit.json

# 3b. The same from another checkout or host, which has no manifest: the job
#     id and the `request_sha256` that step 1 printed.
klt place-and-route request.json --backend batch \
    --attach klt-par-21e626e21a04 --request-sha256 REQUEST_SHA256
```

| Flag | Does | Never |
| --- | --- | --- |
| `--submit-only` | The blocking run's preflight, upload and launch (and `--wait-for-capacity`), then writes `.klt/place-and-route/par-submit.json` and exits `0`. | Poll, collect or install anything. |
| `--job-status JOB_ID` | One status read, the one `klt sim --job-status` makes. The payload is `klt sim --job-status`'s (`state`, `terminal`, `instance`, `running_seconds`, `stale`, ...). Exit `0` whenever the read succeeded, whatever state the *job* is in. | Submit, launch or collect. |
| `--attach MANIFEST` | Waits for the manifest's job (bounded by `request.batch.poll_timeout_s`), installs its artifacts into `.klt/place-and-route/` — a failed job's partial stage tree into `failed-<job_id>/` there, see below — and emits the report a blocking run emits, `environment.remote` included; the exit code is the blocking run's (`0` ok, `1` failed or a confirmed open). | Launch a job, or run OpenROAD here. |
| `--attach JOB_ID --request-sha256 DIGEST` | The same collection where the manifest is not available: the job is named by its id, and the request must hash to the digest the submit printed (issue #12597; see "Collecting without the manifest" below). | Launch a job, run OpenROAD here, or write a manifest. |

`--submit-only` and `--attach` take the **same request** and `--backend batch`
(`--pdk` too, when the submit used it); `--job-status` takes the request for
the bucket, region and profile it resolves.

**`--submit-only` payload** (`--format json`, a new document at
`schema_version` 1):

| Field | Meaning |
| --- | --- |
| `status` | `"submitted"`. |
| `job_id`, `job_uri` | The fleet job; read it with `--job-status`. |
| `bucket`, `region`, `jobs_prefix` | Where it was submitted. |
| `launched_at` | UTC launch time. |
| `request_sha256` | Digest of the flow-defining request (below). Save it with `job_id` to collect from another checkout. |
| `manifest_path` | The `par-submit.json` to pass to `--attach`. |
| `target_stage` | The stage the job runs through. |

The text output prints the same `job_id` and `request_sha256`, and both
collect commands.

**The manifest** holds everything a later session in the same checkout needs
besides the request file. A session that cannot reach it collects with the job
id and the digest instead ("Collecting without the manifest" below). It holds `schema_version`, `job_id`,
`bucket`, `region`, `jobs_prefix`, `launched_at`, `request` (the request's file
name), `request_sha256`, `deck_content_hash`, `repair_deck_hashes`, `hdl_toplevel`, `target_stage`,
`image_profile` and the requested `job_timeout_s` (`null` for the default).
It lives under `.klt/place-and-route/`, which the upload excludes, and stays in
place after collection (attaching again re-collects the same job). A submit that cannot
write it fails with `par_manifest_write_failed`, naming the launched job id
(`--job-status` reads it; `klt sim --cancel JOB_ID` stops it).

`deck_content_hash` is the submitter's selected Liberty deck hash, or `null`
when the submitter could not resolve or hash the deck. `--attach` uses that
saved value even if PDK discovery on the attaching host would find another
install. For runs that reach `place`, `repair_deck_hashes` maps each
locally hashable requested repair corner to its digest, excluding an
explicit `pdk.corner`. If the nominal corner was implicit and appears in
this map, its digest is checked against the runner's nominal deck. The map
is empty when no repair deck could be hashed or the target is `floorplan`.
For an older manifest missing either digest field, attach resolves the
missing field using the supplied `--pdk-root` or normal PDK discovery.

`--attach` matches a job to the request that submitted it. To reproduce
`request_sha256`, start with the caller's request. Remove `backend`, `batch`
and `threads`, replace a one-entry `pdk.rebuild_corners` with `pdk.corner`,
and make absolute `netlist`, macro `lef` and `gds`, and floorplan `def_path`
values relative to the request directory using their real paths. Hash the
UTF-8 bytes of `json.dumps(unit, sort_keys=True)` with SHA-256. This uses the
original macro spellings before upload rewrites them to archive members.
Changing the thread count, capacity wait, poll interval or job timeout leaves
the digest unchanged. Attach uses the saved profile and job timeout when
the request omits them. Older manifests used `heavy`. An explicit profile,
the bucket, region and jobs prefix must match the submitted job.

| `error.code` | When |
| --- | --- |
| `par_async_unsupported` | Refused before anything is uploaded: `--submit-only` with `--attach`, `--job-status`, `--check`/`--rerun`, `--from-def` or `--resume`; `--request-sha256` without `--attach`, or with `--submit-only` or `--job-status`; either flag with a multi-corner `pdk.rebuild_corners`, `request.outputs.dir`, or a run that resolves to the local backend (an explicit `--backend local`, or a host-default `$KLT_SIM_BACKEND=batch` keeping a single unit local: pass `--backend batch`); `--attach` or `--job-status` with `--wait-for-capacity` (they launch nothing); `--job-status` with a local backend. |
| `par_manifest_invalid` | The manifest cannot be read, is not JSON, has another `schema_version`, lacks a required field, has an invalid `deck_content_hash`, `repair_deck_hashes`, `image_profile` or `job_timeout_s`, or names a job id outside `[A-Za-z0-9._-]`. Also a `--request-sha256` value that is not 64 lowercase hex digits. |
| `par_manifest_mismatch` | The request's `request_sha256` or the resolved fleet config differs from the manifest's. With `--request-sha256`: the request does not hash to the digest, it names another image profile than the job was submitted with, the digest the job recorded at submit is another one, or the job's own record is not a place-and-route submit of this request (or, for a job that recorded no digest, does not settle that). |
| `batch_job_id_invalid` | `--job-status`, or `--attach` with `--request-sha256`, was given an id outside `[A-Za-z0-9._-]` (a manifest path, for one). |
| `batch_unknown_job` | `--attach` with `--request-sha256`: the resolved bucket and jobs prefix hold no `job.json` for the id (never submitted, another bucket, profile or region, or expired). |
| `par_manifest_write_failed` | The job launched but its manifest could not be written. |
| `batch_poll_timeout` | `--attach` waited out `request.batch.poll_timeout_s`; the job may still finish and the manifest stays valid, so attach again later. |

Every other batch failure (`batch_job_failed`, `batch_deck_mismatch`,
`batch_no_capacity`, ...) carries its usual code, from `--submit-only` or
`--attach` alike, and nothing ever falls back to a local OpenROAD run.

##### Collecting without the manifest (`--attach JOB_ID --request-sha256 DIGEST`, issue #12597)

`par-submit.json` is written under the submitting checkout's
`.klt/place-and-route/`, which is neither uploaded nor committed. A job that
runs for hours is often collected somewhere else: on another host, or in a
fresh worktree that has the request and fleet access but not that file.
Collect it there with two values from the submit:

```bash
# Session 1, checkout A: submit, and save `job_id` and `request_sha256`.
klt place-and-route request.json --backend batch --submit-only --format json

# Session 2, checkout B: the same request and fleet settings, no `.klt/`.
klt place-and-route request.json --job-status klt-par-21e626e21a04
klt place-and-route request.json --backend batch --format json \
    --attach klt-par-21e626e21a04 --request-sha256 REQUEST_SHA256
```

**Save at submit:** `job_id` and `request_sha256`. Nothing else is needed: not
the bucket, region, jobs prefix or `job_uri`, and no hand-written manifest.

**Session 2 needs** the request document, the fleet settings the submit used
(`request.batch`, `KLT_BATCH_*` or `batch-fleet.env`, as for `--job-status`),
and `--pdk` when the submit passed it. The request's input files are not
read, but its paths are hashed. Absolute `netlist`, macro `lef` and `gds`, and
floorplan `def_path` values are hashed relative to the request file's
directory, so a byte-for-byte copy that names checkout A's absolute paths is
another request in checkout B and fails with `par_manifest_mismatch`. Write
them relative to the request file, or rebase them onto checkout B. Every other
path, a macro's `lib` or `liberty` included, is hashed as written: leave it
unchanged. Artifacts are installed under checkout B's `.klt/place-and-route/`, the
report, `environment.remote` and exit code are those of the manifest form,
and no manifest is written. Without `--request-sha256`, `--attach` still
takes a manifest path and nothing else; an id is not guessed at.

Every check below runs before the job is polled or anything is installed:

1. **The request against the digest.** The request's digest, computed as
   described above, must equal `DIGEST`. That value comes from the submitting
   session and is not recomputed from the job, so a changed `seed` or another
   submit's digest fails with `par_manifest_mismatch` before the fleet is
   read. `threads`, the poll interval and the other `batch` fields may differ.
2. **The job exists.** The bucket, region and jobs prefix resolve from the
   request and the environment. An id they do not hold fails at once with
   `batch_unknown_job`, instead of being polled until the budget runs out.
   The settings are resolved once: the job is polled and collected from where
   its record was read, even if `batch-fleet.env` changes meanwhile. Nothing is
   launched, so the published runner's klt version is not checked. An image
   published after the submit does not stop collection.
3. **Profile and timeout.** The digest leaves `batch` out, so the image
   profile and the job timeout are read from the job's own `job.json`
   (`image_profile`, `timeout_seconds`). They apply where the request omits
   them, as a manifest's saved values do: the report names the profile the
   job ran on, and the default poll budget covers the submitted timeout. A
   request that names another `batch.image_profile` fails with
   `par_manifest_mismatch`. A `batch.job_timeout_s` it names is used as
   given, as with a manifest.
4. **The job is this request's.** The submit records its `request_sha256` with
   the job, as `inputs/submit_identity.json`. It must equal `DIGEST`, so a job
   id paired with another submit's digest fails with `par_manifest_mismatch`,
   even when the two submits differ only in a macro file. So does an id that
   names another verb's job. A job submitted by a klt that did not record the
   digest is matched on its uploaded `inputs/request.json` instead: every
   flow-defining field must agree. The upload rewrites macro file paths
   (`./ram.lef` to `ram.lef`, for one), so if only `macros` differs the job is
   refused as undecided. Collect it with the manifest.
5. **Liberty decks.** There is no saved `deck_content_hash` or
   `repair_deck_hashes`, so both are resolved on the collecting host with
   `--pdk-root` or normal PDK discovery, as for a blocking run and for an
   older manifest without those fields. A host that cannot resolve a deck
   skips that comparison. A host whose PDK install differs from the fleet
   image's fails with `batch_deck_mismatch` after the job ends: point
   `--pdk-root` at the matching install, or collect with the manifest. The
   runner's confirmation of `pdk.repair_corners` is checked either way.

#### What a failed job recovers (issue #11572)

A job that ends `failed` or `timeout` is still an error — exit `1`, the same
`error.code` as before (`batch_job_timeout` for `timeout`; the runner's own
code when its klt error envelope was recovered, else `batch_job_failed`) —
but what the runner had written is no longer lost with the instance. A
blocking batch run and `--attach` recover the same files.

**On the job.** The generated job command copies the runner's
`.klt/place-and-route/` into `$EDA_OUTPUT_DIR/artifacts/` when `klt
place-and-route` returns, whether or not the route passed, and once more when
the harness ends the job at its ceiling: the harness runs the command under
`timeout`, whose `TERM` reaches the job's shell as well as `klt`, and the
shell copies the tree before it exits. A route that outlives the lower of the
[selected profile's ceiling](#fleet-image-profile-requestbatchimage_profile-issue-9421)
and `request.batch.job_timeout_s` therefore still uploads what it had written
so far:

- the stage records: every finished stage's `<top>_<stage>.commit.json` and
  `<top>_<stage>_metrics.json`, the generated scripts, and whatever else the
  runner wrote there;
- the engine transcripts: `openroad-logs/<invocation_id>/` with the
  `stdout.log`/`stderr.log` OpenROAD had flushed — the stage that was running
  included, cut where the job ended — and its `invocation.json`: `interrupted`
  where the runner stopped its engine in time, else the launch-time snapshot
  with `outcome` still `running`.

**On this host.** Those `outputs/artifacts/` are installed under
`.klt/place-and-route/failed-<job_id>/` (`.klt/place-and-route/<corner>/failed-<job_id>/`
for a multi-corner run's failed unit), and the error says where they are:
`error.message` ends with
`-- stage files written so far: <that directory> (collected from s3://<bucket>/<jobs-prefix>/<job_id>/outputs/)`
before the usual no-local-fallback clause — `corner_runs[].error` for a
multi-corner unit. With nothing collected the clause is
`-- the job's outputs: s3://<bucket>/<jobs-prefix>/<job_id>/outputs/` alone.
The bucket is elided in these messages as it is for `harness.log`; `job_uri`
in the `--submit-only` payload names it.

**Not a run.** `failed-<job_id>/` sits beside the artifacts of whatever run
the unit directory already held, and nothing of either is written into the
other: `--check`/`--rerun` and `--resume` read the unit directory alone, so
an earlier successful run's leftovers and the failed job's partial files
never read as one completed result, and that earlier run is left as it was.
The files are evidence to read, not a checkpoint to continue: `--resume`
does not look inside `failed-<job_id>/`. Attaching again re-collects the same
job into the same directory.

**What is still lost:**

- A runner that disappears before the upload. On a Spot reclamation notice
  the harness uploads what is in `outputs/` at that moment — for this job,
  nothing, since the stage tree is copied only when `klt` returns or the job
  is signalled — and the instance is reclaimed about two minutes later while
  the flow still runs; an instance that dies, or loses power, uploads
  nothing. The error then names the S3 prefix alone, and `status.json` on
  the fleet reads `interrupted`. Re-run the job.
- A job killed outright. The harness's `timeout -k 30` sends `SIGKILL` thirty
  seconds after `TERM`: a stage tree too large to copy in that window is cut
  short, and a `klt` that ignores `TERM` holds the copy back until it exits
  (the real runner does not — it stops its engine and re-raises the signal).
  Whatever reached `outputs/artifacts/` before that is still collected.
- A job that fails before its stage tree exists — a runner preflight
  rejection, a request the runner's klt refuses — has nothing to copy.
- A failed `outputs/` download on this host: `[output recovery: ...]` in the
  message names why, and the clause points at the S3 prefix.

Not covered: a checkpoint *inside* the route stage that `--resume` continues,
an upload root wider than the request directory (`batch_input_outside_tree`),
and the asynchronous form of a multi-corner `pdk.rebuild_corners` request.

#### Runner support for `--backend` (`batch_runner_lacks_place_and_route_backend`, issue #4124)

Every job ends in `klt place-and-route ... --backend local`, which a runner
`klt` older than `0.7.1.dev1091` (the build that added `--backend`, issue
#3518; `0.7.0` included) rejects as an argparse error on every corner. The
major.minor version gate cannot see this (`0.7.0` and `0.7.1.devN` share
`0.7`), so there is a capability gate, the same shape as `decks[]` for
`klt sim` ([`sim.md`](sim.md)):

- **Submit side.** If the AMI manifest publishes only images whose `klt`
  predates `--backend`, the request fails once with
  `batch_runner_lacks_place_and_route_backend` (a normal error envelope, exit
  `1`) before any upload or launch. An unreadable or legacy manifest entry, or
  a mix with a new-enough image, proceeds to the runner-side check.
- **Runner side.** The job's preflight reads the runner's `klt --version` and,
  below the floor, exits `87` with an error envelope carrying the same code,
  which lands in each corner's `corner_runs[].error_code`.

Neither side is relaxed by `request.batch.runner_version_check: "warn"`: the
job cannot succeed on such a runner. The fix is a rebuilt runner image.

**There is never a local fallback.** A unit whose upload, launch, poll or run
fails is a `failed` `corner_runs` entry with the error and job id, the other
units still complete, and the command exits `1` with the aggregated report on
stdout. A request-level problem (a request defect the local backend also
rejects, an unresolvable fleet config, input outside the tree) is a normal
error envelope (exit `1`, `error.code` when set) before any job is submitted.
OpenROAD is never started on this host on the batch path.

## Density-frontier search (`utilization_search`, issue #11291)

A utilization-floorplanned request names one `floorplan.utilization_pct`.
Finding the smallest core that still routes and closes timing then means
running the flow at several densities and comparing the reports by hand.
`request.utilization_search` makes that one declarative run over the same
flow — the netlist, PDK, constraints, seed and every other setting are held
fixed; only the floorplan's requested utilization (and, optionally, aspect
ratio) varies per trial.

```json
"utilization_search": {
  "min_pct": 35,
  "max_pct": 85,
  "step_pct": 2,
  "tolerance_pct": 0.5,
  "aspect_ratios": [1.0, 2.0],
  "max_trials": 30,
  "gates": {"max_route_drc_violations": 0, "max_global_route_overflow": 0,
            "min_setup_slack_ns": 0, "min_hold_slack_ns": 0,
            "max_transition_violations": 0, "max_capacitance_violations": 0}
}
```

Invoke it exactly as a single run: `klt place-and-route search_request.json
--format json`. There is no flag; the key opts the request in, and a request
without it follows the single-run contract byte for byte.

| Field | Type | Description |
| --- | --- | --- |
| `utilization_search` | object \| omitted | Additive field (issue #11291). Requires `floorplan.method: "utilization"` and `target_stage: "route"` (a candidate must complete detailed route and the corner sweep to pass). Mutually exclusive with `pdk.rebuild_corners`. Not supported with `--backend batch`, `--resume` or `--check --rerun` (each trial re-runs in full). Unknown keys, and every malformed value below, are a `PlaceAndRouteError` before any OpenROAD process starts. |
| `min_pct` / `max_pct` | number | Inclusive bounds on the **requested** utilization, `0 < min_pct <= max_pct <= 100`. Finite numbers; NaN/infinity, booleans and non-numbers are rejected. Utilizations resolve to 6 decimals: bounds are rounded to that, and every grid point, probe and trial name is distinct at it. |
| `step_pct` | number | Grid step in percentage points, `>= 0.000001`. Required. The grid may name at most 1000 points over all aspect ratios; a finer or wider one is rejected before it is built. |
| `tolerance_pct` | number \| omitted | Cliff-refinement resolution in percentage points, `0.000001 <= tolerance_pct <= step_pct`. Default: `step_pct`, i.e. the grid alone. |
| `aspect_ratios` | array\<number\> \| omitted | Positive aspect ratios to search, in request order; duplicates are rejected. Default: the floorplan's own `aspect_ratio` (OpenROAD's default `1.0` when that is omitted). |
| `max_trials` | integer \| omitted | Budget of evaluated trials across the whole search, `>= 1`. Default: unbounded (the grid is the bound). |
| `gates` | object \| omitted | Gate limits; every key is optional with the default shown. Violation and overflow limits are `>= 0`; slack minima may be negative (a relaxed margin). Each gate is always required — a limit is the only way to relax one. |

### What is searched, and what stops it

For each aspect ratio the grid is `min_pct, min_pct + step_pct, …, max_pct`
(`max_pct` itself is always a point when the span is not a whole number of
steps), scanned **ascending and in full**. A soft failure — a route that
fails, a gate a report does not meet — never stops the scan, so a failed
point followed by a nearby passing one is recovered rather than ending the
search; the frontier is the highest passing point actually *observed*.
Trials run in that order on this host, serially, one full flow each.

Two things end an aspect ratio's scan early; every grid point not run is
still reported, as `outcome: "skipped"` with its reason:

- **Hard stage failure** (`skip_reason: "hard_stage_failure"`): the trial
  raised before its `floorplan` or `place` ODB checkpoint existed — the
  floorplan/PDN fit or placement overflow evidence. A denser core is strictly
  smaller, so the same failure recurs at every denser point; nothing denser
  is launched. A failure at `cts`, `route` or after the route is **not** a
  cutoff: it is one failed trial and the scan continues. Only a trial whose
  flow was launched, or that the density-dependent PDN core-fit pre-flight
  refused, is a trial failure. Any other error (an unknown `sweep_corners`
  name, a constraint naming no port, an engine that cannot be launched) is the
  request's: it fails the whole search with its own message.
- **Budget** (`skip_reason: "budget_exhausted"`): `max_trials` evaluated
  trials have run, across all aspect ratios.

When `tolerance_pct < step_pct`, a passing grid point with an *evaluated*
failing one directly above it is refined by bisection inside that one-step
cliff until the bracket is within `tolerance_pct` (or no 6-decimal point is
left inside it) or the budget runs out. A
passing probe becomes the new lower end, a failing one the new upper end;
every probe is a recorded trial. The set searched is therefore exactly the
grid points (plus those probes), never anything inferred: a point that was
skipped, or a cliff that was never bracketed, is reported as such.

### Gates and the pass rule

A trial **passes** only when all of the following hold, evaluated in this
order (`failed_gates[0]` is the "first failed gate"):

| Gate | Reads | Passes when |
| --- | --- | --- |
| `route_completed` | the trial's report | it reached `stage_reached: "route"` with `status: "ok"` or `"ok_partial"`. |
| `timing_constrained` | `timing_status`, and every `corners[].timing_status` | `"constrained"` for the run and for **each swept corner**. An unconstrained design — no clock, or OpenSTA's `1e39` sentinel — never qualifies, however large its slack reads. |
| `route_drc` | `route_drc_violation_count` | `<= max_route_drc_violations` (default `0`). This is the **router's own detailed-route DRC report**, not a standalone layout DRC deck run on the GDS (`klt drc`). |
| `global_route_overflow` | `congestion.global_route.total_overflow` | `<= max_global_route_overflow` (default `0`). |
| `setup_slack` | `worst_setup_slack_ns` | `>= min_setup_slack_ns` (default `0`) — the corner-swept aggregate. |
| `hold_slack` | `worst_hold_slack_ns` | `>= min_hold_slack_ns` (default `0`). |
| `max_transition` | `max_transition_violation_count` (each swept corner must report its own) | `<= max_transition_violations` (default `0`). |
| `max_capacitance` | `max_capacitance_violation_count` (each swept corner must report its own) | `<= max_capacitance_violations` (default `0`). |

**A missing measurement cannot pass.** Any gate whose report field is `null`
fails and is named in `unavailable_measurements` — e.g. a request with
`pdk.sweep_corners: []` reports no corner-swept slack and so never passes the
slack gates. A violation report section that is absent from a sweep session's
output reads `null`, not `0`. A trial that raised keeps the measurements its
error carries (a failed global route's `total_overflow`); they are graded as
measured, and `route_completed` still fails. Requested and realized utilization are kept apart: a trial
carries `requested_utilization_pct` (what the floorplan was asked for) and
`utilization_pct` (what the run measured after placement and repair). With
`fail_on_skipped_lef_rule` enabled, a LEF rule skip stops the search with
the standard `lef_rule_skipped` error envelope.

### The report

The report is a different shape from a single run's; `schema_version` stays
`1` (the field and the report it selects are additive). With a winner, every
field of the single-run report (see "Response") is carried at top level for
the **winner** — `def_path`/`gds_path`/`verilog_path`, `layer_map`,
`provenance`, `warnings`, the metrics — so `klt extract`, `klt lvs` and
`klt signoff` chain on it unchanged.

| Field | Type | Meaning |
| --- | --- | --- |
| `status` | `"ok"` \| `"ok_partial"` \| `"failed"` | The winner's status (exit `0`), or `"failed"` (exit `1`) when there is no winner. |
| `stage_reached` | `"route"` \| `null` | The winner's, or `null` without one. |
| `def_path` / `gds_path` / `verilog_path` | string \| null | The winner's routed DEF, merged GDS and as-built Verilog, **published under the stage root** (`outputs.dir` or `.klt/place-and-route/`). `null` without a winner. |
| `odb_path` / `odb_content_hash` | string \| omitted | The winner's routed database and its digest. The ODB is not published: `odb_path` names it in the winner's `trials/<name>/` directory. Omitted without a winner. |
| `utilization_search` | object | The search block below. |
| `utilization_search.min_pct` / `.max_pct` / `.step_pct` / `.tolerance_pct` / `.aspect_ratios` / `.max_trials` / `.gates` | | The resolved request (defaults filled in). |
| `utilization_search.grid` | array\<number\> | The grid searched per aspect ratio. |
| `utilization_search.trial_count` / `.evaluated_trial_count` / `.skipped_trial_count` | integer | |
| `utilization_search.outcome` | `"winner"` \| `"no_winner"` | |
| `utilization_search.trials[]` | array\<object\> | **Every** trial in stable order: aspect ratio in request order, then ascending requested utilization (a refinement probe sits among its grid points). |
| `trials[].index` / `.trial` | integer / string | Position in the report and the stable directory name `ar<aspect index>_u<utilization>`. |
| `trials[].aspect_index` / `.aspect_ratio` | integer / number | |
| `trials[].requested_utilization_pct` | number | What was asked of the floorplan. |
| `trials[].utilization_pct` / `.core_area_um2` / `.die_area_um2` / `.wirelength_um` | number \| null | Measured; `null` when the trial produced no report. |
| `trials[].worst_setup_slack_ns` / `.worst_hold_slack_ns` | number \| null | Corner-swept aggregates. |
| `trials[].route_drc_violation_count` / `.global_route_overflow` | integer \| null | Router DRC count and `congestion.global_route.total_overflow`. |
| `trials[].max_transition_violation_count` / `.max_capacitance_violation_count` | integer \| null | |
| `trials[].timing_status` | string \| null | |
| `trials[].verdict` | `"pass"` \| `"fail"` \| null | `null` for a skipped trial. |
| `trials[].failed_gates` | array\<string\> \| null | In the gate order above. |
| `trials[].unavailable_measurements` | array\<string\> \| null | Report fields a failed gate needed and did not find. |
| `trials[].failure_reason` / `.error_code` | string \| null | The `PlaceAndRouteError` a trial raised, and its code. |
| `trials[].failed_stage` | string \| null | For a raised trial: the first stage whose ODB checkpoint is missing (`floorplan`/`place`/`cts`/`route`), or `post_route`. |
| `trials[].hard_stage_failure` | boolean | Whether that failure ended the scan (`floorplan` or `place`). |
| `trials[].outcome` | `"evaluated"` \| `"skipped"` | |
| `trials[].skip_reason` | `"hard_stage_failure"` \| `"budget_exhausted"` \| null | |
| `trials[].output_dir` | string \| null | The trial's own directory; `null` when skipped. |
| `utilization_search.frontiers[]` | array\<object\> | One entry per aspect ratio, in request order. |
| `frontiers[].frontier` | object \| null | The highest observed passing trial: `trial`, `requested_utilization_pct`, and `at_bound` (`true` when it is `max_pct` — nothing denser was searched). `null` when nothing passed. |
| `frontiers[].passing_trial_count` / `.evaluated_trial_count` / `.skipped_trial_count` | integer | |
| `frontiers[].stopped` | object | `reason` (`grid_exhausted` / `hard_stage_failure` / `budget_exhausted`), `at_trial` (the failing or first skipped trial, or `null`) and `failed_stage`. |
| `utilization_search.winner` | object \| null | The overall winner, or `null`. |
| `winner.trial` / `.aspect_index` / `.aspect_ratio` / `.requested_utilization_pct` | | |
| `winner.utilization_pct` / `.core_area_um2` / `.die_area_um2` / … | number \| null | The winner's own measurements, the same fields its `trials[]` entry carries (realized utilization, areas, wirelength, slacks, DRC and overflow counts, transition and capacitance counts, `timing_status`). |
| `winner.at_bound` | boolean | The winner sits at `max_pct` for its aspect ratio. |
| `winner.trial_output_dir` | string | Where the winner's full trial artifacts remain. |
| `winner.next_denser_grid_point` | object | The grid point one step denser than the winner: `requested_utilization_pct`, `status` (`"evaluated"` / `"skipped"` / `"not_evaluated"` / `"out_of_bounds"`), `first_failed_gate` (gate order; only for an evaluated failure) and `skip_reason`. |
| `utilization_search.report_dir` / `.report_path` | string | The stage root and the `density_search.json` written under it — a copy of this response. |
| `engine_version` | string \| null | As for `pdk.rebuild_corners`: the one build every evaluated trial resolved, else `null` with a `warnings` entry. |

**Winner selection.** The passing trial with the smallest **measured** core
area, then the smallest measured die area, then the lowest requested
utilization (the more conservative of two equal-area points), then the
earliest aspect ratio in request order — a total, stable order. The per
aspect ratio frontier is by requested utilization instead: the search's
"density" answer, kept apart from the area answer.

**Publication.** Each trial's artifacts are isolated under
`<stage root>/trials/<trial>/`; the winner's `def_path`, `gds_path` and
`verilog_path` are copied to the stage root beside `density_search.json`,
after the report is complete; if a copy or the report write fails, neither is
left. With `macro_views: true`, the winner's `.abstract.lef`, `.timing.lib` and
per-corner `<hdl_toplevel>.timing_models/` files are published the same way and
`macro_views.*.path` names the copies, which is where `--check` re-hashes
them. A search first removes what an earlier run left
under the stage root — `trials/`, `density_search.json` and
`<hdl_toplevel>.def`/`.gds`/`.v`/`.abstract.lef`/`.timing.lib`, plus the
per-corner models in `<hdl_toplevel>.timing_models/` — so no
checkpoint or artifact is inherited; it refuses, removing nothing, when a
request input (the netlist or a macro view) is one of those.
With **no winner**, `status` is `"failed"`, the exit code is `1`, the report
is still written and emitted (with `outcome: "no_winner"`, every trial and a
`warnings` entry), and **no candidate artifact is published** — `def_path`,
`gds_path` and `verilog_path` are `null`.

A request-level error fails the whole request with the message the single-run
path gives, and no report is written. Errors found by the pre-flights raise
before any trial and leave an earlier run's files in place. `--check <report>` on
a search request verifies the winner's recorded netlist and liberty digests
(`provenance`); without a winner there is no `provenance` and the check
reports `drifted`.

### Reading an example

```console
$ klt place-and-route search_request.json --format text
…
utilization_search: 35..85% step 2 (tolerance 2), aspect ratios 1
gates: max_route_drc_violations=0, max_global_route_overflow=0, min_setup_slack_ns=0, …
trials: 26 evaluated, 0 skipped

trials:
  [0] ar=1 35%: pass, utilization_pct=35.3434, core_area_um2=9108.74, die_area_um2=10037, …
  [1] ar=1 37%: fail (max_capacitance)
  …
frontiers:
  ar=1: passing through 85%; stopped: grid_exhausted

winner: ar0_u85 (aspect ratio 1, requested 85%, realized 88.5167%)
  next denser grid point: out_of_bounds
core_area_um2: 3661.01
die_area_um2: 4319.12
wirelength_um: 9154
worst_setup_slack_ns: 2.68866
worst_hold_slack_ns: 0.3235
def_path: …/search_out/gcd.def
gds_path: …/search_out/gcd.gds
verilog_path: …/search_out/gcd.v
```

A cliff instead reads `passing through 58%`, `next denser grid point:
evaluated at 60%, first failed gate: global_route_overflow`; a cutoff reads
`stopped: hard_stage_failure at ar0_74 (place stage)` with the denser trials
`skipped (hard_stage_failure)`. The run above is the one recorded under
"Live verification": the winner is the highest passing point of a
non-monotone grid, not the densest trial that completed.

## Partial completion (`target_stage`)

A request with `target_stage: "place"` asks only for floorplan through
detailed placement — a successful (`exit 0`) run of that request has
`stage_reached: "place"`, `def_path`/`gds_path`/`verilog_path` all `null`
**by design** (never requested), and every metric field populated through
placement. This is a normal, successful, partial-by-request outcome, not a
degraded one. Unlike those three, `unrouted_def_path` (issue #1826) *is*
populated for a `target_stage: "place"` (or `"cts"`) request — see that
field's own description above.

A request whose `target_stage` (default `"route"`) the engine fails to
reach — an internal OpenROAD/CTS/routing error, or a validation failure —
is a **failed run** (exit `1`, no envelope emitted). `stage_reached` in a
successful response always equals or exceeds the request's own
`target_stage`; a response where those differ is never emitted.

## Retained OpenROAD logs

Every script invocation retains separate `stdout.log`, `stderr.log`, and
`invocation.json` files under
`.klt/place-and-route/openroad-logs/<invocation_id>/`, beside the generated
scripts. This includes main stages, the macro pin gap probe (see "Macro pin
gaps"), the combined and individual corner sweeps, and the optional SPEF
timing session. Retries allocate new IDs and
never overwrite earlier transcripts. Other P&R artifacts keep their existing
names; log retention does not isolate all outputs between retries.

The transcripts are written **live**: the directory and both log files are
created before `openroad` launches and the engine streams into them, so
`tail -f .klt/place-and-route/openroad-logs/<invocation_id>/stdout.log` shows
progress during a long stage, and an interrupted run keeps whatever OpenROAD
had flushed. At launch, `klt` writes `invocation.json` with `"outcome":
"running"`. When the invocation finishes, `klt` atomically replaces that
snapshot with the final record.

Engine buffering, measured on OpenROAD 26Q3-1510-g6cb3f2b704 with stdout
redirected to a file: the engine's own `[INFO ...]` and `[ERROR ...]` lines
are block-buffered and can reach the file late, sometimes only at exit. A
line the script prints with Tcl's `puts` stays in the Tcl channel until a
`flush stdout`. The route script flushes each of its progress markers (see
"Routing progress markers"), so those land as they are emitted and the
engine's own output around them may follow later.

As a single anecdotal sizing hint (not a model): a ~44k-instance IHP SG13G2
design took roughly 2 h+ in the `route` stage versus about 3 min for the
other stages combined (klt 0.8.1.dev442, OpenROAD 26Q3-1510).

Use retained logs for local debugging and determine stage success from the
OpenROAD exit status and the stage's required outputs.

Successful JSON responses add `engine_logs`, an array in invocation order.
Each entry contains:

| Field | Meaning |
| --- | --- |
| `invocation_id` | Opaque identifier, fixed for this invocation and distinct on retry. |
| `script_name`, `script_sha256` | Invoked script filename and raw-byte SHA-256 captured before launch; hash is `null` if unreadable. |
| `script_path`, `metrics_path` | Normalized locations of the invoked script and requested metrics output; these files can be replaced by a later run. |
| `directory`, `stdout_path`, `stderr_path`, `metadata_path` | Normalized retained-log locations. |
| `argv` | The `openroad` command line launched, as a list of strings, so a rejected invocation (a flag or version mismatch between `klt` and the installed OpenROAD) can be told from bad input without reproducing the run. The script and metrics path arguments are normalized like the path fields: repo-relative, or `<external>` outside the repository, never an absolute host path. |
| `env_overrides` | A name → value map containing `KLT_OPENROAD_INVOCATION_ID` and, when a retained-log directory exists, `KLT_OPENROAD_CIDFILE` with its path normalized as for `argv`. `KLT_OPENROAD_INPUT_FILES` is available only in the launch environment because it can include local copies of artifact-backed inputs. The record also excludes inherited environment variables, which may hold secrets. |
| `outcome`, `returncode` | `exited` with the actual process code, or `launch_failed`, `timed_out`, or `interrupted` with a null code. |
| `container_id` | The 64-digit hexadecimal container ID from Docker's dedicated cidfile for this invocation, or `null` if no ID was recorded (for example, with native OpenROAD or an older wrapper). |
| `retention_errors` | Secondary write failures, each with `artifact` and `error`; empty when all logs were written. |

New path fields use the shared `{path, scope}` convention: `repo` paths are
relative to the repository containing the request file (#6764) — never the
invoking directory, so one request yields one committed report from any cwd;
`external` paths are withheld; `absent` means no successfully retained
artifact at that field. An `outputs.dir` outside the request's repository
(even one holding the invoking cwd) makes every log field `external`. For an
external request, locate the directory beside its generated script using
the invocation ID and the fixed `openroad-logs/<invocation_id>/` suffix.
The transcripts themselves contain the engine's unredacted captured text.

Engine and missing-metrics errors keep their existing diagnosis and append
` -- openroad invocation: <JSON entry>` to `error.message`, including the
log locations and any secondary retention failure. When OpenROAD exits
non-zero and prints no `[ERROR` or `Error:` diagnostic (for example, it
rejected its command line and printed only its usage text), the message also
gains ` -- first stderr lines: <up to 5 lines, joined with " | ">` (omitted when
the existing last-three-lines tail already shows all of stderr) and
` -- openroad -version: <version>` (omitted when the version cannot be
resolved). A run that died on a signal (a negative exit code, such as `-11`
for a segmentation fault) is read by its stack trace instead: when its output
holds the numbered frames OpenROAD's crash handler prints
(`<n># <symbol> in <object>`), the message carries all of them in place of
the last-three-lines tail — which named only the outermost frames — and
leaves out the stderr head (issue #11572); a signal death that printed no
trace keeps the tail. An existing DEF, ODB,
or SPEF does not turn a nonzero engine exit into success. A log-write error
also does not replace the original engine error; a successful engine run
reports retention problems in its `engine_logs` entry.

The runner retains raw captured bytes after the process returns. Diagnostic
parsers decode UTF-8 with replacement for invalid bytes; the retained logs
keep those bytes and original line endings intact. Launch
failures retain empty streams and a `launch_failed` metadata record. That
includes a script path holding whitespace or a Tcl metacharacter (`;`, `$`,
`[`, `\`; issue #11679): OpenROAD splices its script argument into Tcl
source instead of opening it as a file, so rather than let the engine fail
on it with `wrong # args: should be "sta::include_file filename echo
verbose"`, `klt` refuses before launching anything, with `could not launch
openroad: the script path '<path>' contains ' ', which OpenROAD
re-evaluates as Tcl in its script argument; keep the run's files in a
directory whose path has no whitespace or Tcl metacharacters ...`. Keep
`.klt/place-and-route/` (or the request's `outputs.dir`) under a path free
of those characters; the request's own inputs may stay where they are. A
script `klt` names itself is never refused: a `hdl_toplevel` holding a
metacharacter (a Yosys `$paramod\...` escaped identifier) or `%` is
percent-encoded in `pnr_<top>_<stage>.tcl` and the route-SPEF, corner, ECO and
macro-model scripts (`$` as `%24`, `\` as `%5C`, `%` as `%25`). The corner,
ECO and macro-model sessions name their other per-session files after the same
encoded spelling; the stage netlists, checkpoints and DEF keep the caller's.
The
driver waits at most one second at a time so it can handle Ctrl-C, SIGTERM
or SIGHUP during a stage (#9715). When a configured `stage_timeout_s`
expires, the driver stops the engine process group and cleans up its recorded
container. Allow time after the deadline for this cleanup. The CLI error
names the stage script and limit. Its `timed_out` invocation record gives
the paths to the partial stdout and stderr.
Use `--resume` to retry that stage from its beginning. You can raise the
limit and reuse the preceding completed checkpoints. The limit applies to
the main stage scripts only. Separate STA passes have their own invocations.
If a timeout or interrupt supplies partial captured data, those bytes are
retained. An interrupt still propagates and may supply no captured data.
Abrupt process termination or power loss cannot guarantee retention.
The log records cover script invocations only and exclude `openroad -version` probes.
The first line of each retained `stdout.log` is the engine's `OpenROAD <version>` splash;
that is where the report's `engine_version` is read from before the probe is tried (issue
#10155). Every log's banner is read, and only each log's first 4096 bytes, never a large
transcript whole; logs that name different builds leave `engine_version` `null` with a warning.

#### Routing progress markers

The main route script, `pnr_<top>_route.tcl`, runs `global_route`, the
initial `detailed_route` and each `repair_antennas`/reroute pair in one
invocation. It prints a marker when it enters each of those operations and
when the operation returns, flushed to that invocation's `stdout.log` as it
is emitted. A run with one repair pass writes, in order:

```text
KLT_ROUTE_OP_BEGIN global_route t=1798415476
KLT_ROUTE_OP_END global_route t=1798415476
KLT_ROUTE_OP_BEGIN detailed_route:0 t=1798415476
KLT_ROUTE_OP_END detailed_route:0 t=1798415476
KLT_ROUTE_OP_BEGIN repair_antennas:1 t=1798415476
KLT_ROUTE_OP_END repair_antennas:1 t=1798415476
KLT_ROUTE_OP_BEGIN detailed_route:1 t=1798415476
KLT_ROUTE_OP_END detailed_route:1 t=1798415476
```

`t=` is the engine's wall-clock second, so the difference between an
operation's two markers is its duration. Each repair pass that runs adds a
`repair_antennas:<i>` and a `detailed_route:<i>` pair. A fresh run with no repair pass
(a confirmed clean initial route at zero margin, `max_antenna_repair_iterations: 0`,
or `library.antenna_diode: null`) writes only `global_route` and
`detailed_route:0`. The `--eco` repair script, which
reuses the same `detailed_route` emitter, writes only the `detailed_route:0`
pair. No other script writes markers.

To follow a long route stage, find the invocation whose `invocation.json`
names `script_name` `pnr_<top>_route.tcl`, then:

```sh
grep --line-buffered KLT_ROUTE_OP .klt/place-and-route/openroad-logs/<invocation_id>/stdout.log
```

After the caller kills `klt` before the route returned, there is no
response file; read that invocation's directory instead:

- `invocation.json` still reads `"outcome": "running"`. Its `invocation_id`
  names the run, and `container_id`, when set, names a container to reap.
- The last `KLT_ROUTE_OP_BEGIN` with no matching `KLT_ROUTE_OP_END` is the
  operation the engine was inside when killed, and its `t=` is when it was
  entered. Every operation before it has both markers and so returned. A
  later `END` appearing in the file means the engine outlived `klt` and
  finished that operation.
- Every operation ending with `KLT_ROUTE_OP_END`, and nothing after it, means
  the routing returned and the time went to a later step of the script:
  the antenna check, the unrouted-net count, filler insertion, the timing
  reports, `write_def` or `write_db`.
- No marker at all means the script had not reached `global_route`: it was
  still in `read_db`, `read_liberty` or the clock constraints.

The markers are transcript text only. The response does not carry them.

Keep the CLI's structured error alongside the full logs:

```sh
klt place-and-route request.json --format json >pnr.json 2>pnr.error.json
status=$?
# Inspect status and pnr.error.json before consuming pnr.json.
```

On application failure the JSON error goes to stderr, exit status is `1`,
and stdout is empty. The shell may create an empty `pnr.json` through the
redirection above; klt does not control caller-created output files.

## `--check` / `--rerun` (issue #2224)

A `klt place-and-route --format json` report is committed as evidence
alongside a design, but until issue #2224 nothing let a consumer verify that
a committed report still reproduces — the affordance
[`klt drc`](drc.md#--check----rerun) has had since issue #1106:

```
klt place-and-route request.json --check gcd.pnr.json            # cheap mode
klt place-and-route request.json --check gcd.pnr.json --rerun     # full mode
```

**The positional `request` stays required**, unlike `klt drc --check`. This
report echoes its *output* artifacts (`def_path`, `gds_path`,
`verilog_path`) and its provenance hashes, but never the request document or
the gate-level netlist path it resolved. The question `--check` answers is
therefore "does this committed record still reproduce **from this
request**". See [`docs/cli/synthesize.md`](synthesize.md)'s `--check` section
for the shared rationale — the two flow verbs behave identically.

### Cheap mode (default)

Re-resolves the request's gate-level netlist and standard-cell liberty
(through the same `_resolve_netlist()`/`_resolve_liberty()` a real run uses),
re-hashes both, and compares against
`provenance.input.content_hash`/`provenance.deck.content_hash` as recorded.
**No OpenROAD invocation.** Response shape is the shared `--check` payload
documented under [`klt drc`](drc.md#cheap-mode-default). A recorded hash that
is itself `null` always renders `match: false` — a missing baseline is never
a pass.

After `place` or later, `provenance.repair_decks` records each additional
standard-cell repair corner's digest by corner name. Cheap mode re-resolves
and hashes those decks even when the post-route sweep is disabled. A missing
or changed deck, a different set of additional decks, or a missing digest
is drift. A request that names both `pdk.repair_corners` and
`pdk.rebuild_corners` is a request error here, as it is for a run.

A report that records [`macro_views`](#abstract-lef-and-timing-model-of-the-routed-block-macro_views-issue-11141)
also has every view re-hashed: `macro_views.lef.content_hash`,
`macro_views.lib.content_hash` and one
`macro_views.timing_models[<corner>].lib.content_hash` per swept corner
(all prefixed `corner_runs[<name>].` for a multi-corner request), each entry
naming its `file`. A missing or edited file is drift. The files are looked for where the request writes them
(`.klt/place-and-route/` or `outputs.dir`, plus `<corner>/`), not at the
report's `path`, so a `portable_paths` or scrubbed report checks the same way.
`.klt/` is usually ignored by git: set `outputs.dir` to commit the views with
the report. A report without the views is checked as before.

### Full mode (`--rerun`)

Re-runs the flow from the request and diffs the fresh report against the
committed one, reporting `status: "drifted"` with a `drift[]` list of
`{field, committed, fresh}` entries — a moved `worst_slack_ns`,
`wirelength_um`, `setup_violation_count`, a `power.placed` count that stopped
being reported, a changed `provenance.input.content_hash`.

Excluded from the diff: `provenance.klt_version`/`klt_git_commit`/`klt_reinstall_spec`/`klayout_version`/
`pdk.version` and `engine_version` (an OpenROAD upgrade that leaves the result
untouched is tool churn, not evidence drift), `provenance.pdk.source` (*how*
the PDK was resolved — search roots vs `$PDK_ROOT` vs `--pdk-root`; the
identical install resolved through a different mechanism on another host is
not drift, issue #5863), plus the whole `engine_logs[]` block — every entry
is keyed by a fresh `uuid4` `invocation_id` with its retained log directory
named after it, so leaving it in would make `--rerun` report `"drifted"`
unconditionally. `odb_content_hash` is excluded as well (issue #11872): it is
the byte identity of the database one run wrote. The one output artifact
compared by content across runs is the SDF of an explicit-unit request:
`spef_sta.sdf_content_hash`, present only with `post_route_sdf_time_unit`, is
diffed like any other field, and the file's fixed `DATE` (issue #12499) keeps
the time of the run out of it — see
["SDF export"](#sdf-export-post_route_sdf-issue-1002). The output artifact paths (`odb_path`/
`def_path`/`gds_path`/`verilog_path` and the other path-bearing fields) are
**not** excluded — but
they are compared by **file name only**, on both sides (issue #5863): a
committed report is lint-clean, so a consumer has scrubbed its paths
repo-relative or to `~/`-form (`env-provenance lint-envelope` requires
exactly that), while the fresh side echoes absolute host paths; the directory
is host- and scrub-shape-specific and never verdict-bearing. The file name
keeps the identity check — this verb writes to a fixed `.klt/place-and-route/`
directory under names derived from the top module, so a renamed artifact, or
one going `null` ↔ path (missing or newly appearing), still reports
`"drifted"`. Message prose is not reduced, so it carries no host path: the
`power.placed.unavailable_reason` strings that name a DEF (and the
`warnings[]` that quote them) use its file name only (issue #6146), so a
lint-clean report is not made to drift by prose.

A [batch](#single-unit-batch-run-issue-5799) report also carries values that
differ from one fleet job to the next. These are excluded too (issue #11718):

- In `environment.remote`, and in each `environment.remote.fleet[]` entry of a
  multi-corner report: `job_id` and `elapsed_seconds` (the job itself);
  `region`, `instance_type`, `lifecycle` and `spot` (where the fleet placed
  it); `client_klt_version` (the submitting build, excluded like
  `provenance.klt_version`) and `runner_compatibility_warning` (prose that
  quotes it).
- `corner_runs[].job_id`.

Everything else in the block is compared, including `provider`,
`image_profile`, `runner_klt_version`, `runner_compatibility`, `concurrency`
and `physical_cores`. A re-run that lands on a different instance shape can
therefore still drift on the last two. A corner that failed as a batch unit
keeps its `error` message compared, job id included.

Re-run a single-unit batch report with `--backend batch` (or set
`request.backend`). A host-default `$KLT_SIM_BACKEND=batch` keeps one unit
[local](#single-unit-batch-run-issue-5799); a local re-run carries no
`environment.remote`, so it reports `drifted` on `environment`.

**`--rerun` overwrites this request's own artifacts.** Unlike `klt
synthesize`'s retained per-`run_id` directories, the output directory is
fixed, so a re-run rewrites the DEF/GDS/Verilog the committed report names —
the same thing invoking the verb again would do. Cheap mode touches nothing,
which is why it is the default.

### Cross-release reruns

`--rerun` proves a committed report reproduces. `provenance.klt_version` is
excluded from the diff, so a rerun under a different release returns `match`
when every compared field agrees — but a release that adds or changes
compared report fields exits `3`. That exit is not by itself a reproduction
failure: the fresh report may simply carry keys the release that wrote the
committed one never emitted. In the reported case — a 0.8.0 report rerun under
0.10.0 — `drift[]` listed new top-level keys, checks the older release
reported as unavailable and the newer one populates, and an added
`warnings[]` advisory. Read such a result this way:

- **`committed: null` is ambiguous.** It means the key is absent from the
  committed report *or* present there as an explicit JSON `null`; a key only
  the fresh report has, whose fresh value is also `null`, prints
  `committed: null, fresh: null`. Check the field in both reports before
  attributing an entry to schema evolution.
- **Read the whole `drift[]`.** A newer release can also surface a change
  that matters to the design: verdict-bearing fields (`status`, the stage
  reached, violation counts, die, utilization, timing corners) in `drift[]`
  are never release noise.
- **A fresh-only key drifts on purpose.** It may carry a failing value the
  committed report never vouched for (a populated
  `partially_routed_net_count`), so it is compared, not excused — the mirror
  of the provenance-only `not_compared` rule documented under
  [`klt drc` full mode](drc.md#full-mode---rerun).
- **Cheap `--check` still verifies across releases** when the re-resolved
  netlist and Liberty digests equal the ones the committed report records
  (`provenance.input.content_hash`/`provenance.deck.content_hash`, or each
  `corner_runs[]` entry's own for a multi-corner request). A changed netlist
  or Liberty fails it regardless of release.

To investigate, re-run under the release that produced the report
(`uvx --from "klayout-tools==X.Y.Z" klt ...`); to move on, regenerate the
report and re-commit it under the release now pinned.

### Exit codes for `--check` / `--rerun`

`0` when `status` is `"match"`, `3` when `"drifted"`, `1` for a missing or
unparseable report or an unresolvable request. `--rerun` without `--check` is
a clean exit `1`, not a usage error.

## Output-directory ownership

**Output-directory ownership (issue #2770).** `klt place-and-route` owns its
fixed `.klt/place-and-route/` directory next to the request (it has no
`--outdir` flag) for the whole run, including `--check <report> --rerun`. A
second cooperating run on the same directory (any relative or symlink alias
of it) -- or on an ancestor or descendant of it -- fails immediately with
error code `outdir_locked`: exit `1`, empty stdout, the standard error
envelope on stderr, and nothing under the directory modified. Two requests
in the same directory therefore cannot run at once; copy one elsewhere or
run them sequentially. A killed or crashed run releases ownership
automatically; a leftover owner record never blocks the next run.
`outdir_lock_unavailable` (same exit/streams) means locking itself is not
possible here. Full policy, library exceptions and platform scope:
[json-contract.md](../json-contract.md) "Output-directory ownership".

## Exit codes

| Code | Meaning |
| --- | --- |
| `0` | Place-and-route reached the requested `target_stage` with no wholly unrouted signal nets or confirmed splits on wired nets. `status` is `"ok_partial"` when OpenROAD disclosed a skipped technology-LEF rule (issue #10982), and `"ok"` otherwise. |
| `1` | A wholly unrouted signal net or a confirmed split on a wired net (full report emitted), or failed to run — bad request, unresolvable netlist/PDK/LEF, a floorplan spec with more than one method set, an OpenROAD engine error that stops the run before reaching the requested `target_stage`, or a [failure in a step after the route stage](#failures-after-the-route-stage-issue-9493). For a `pdk.rebuild_corners` request, also any corner's unit failing (the aggregated report is still emitted). For a [`utilization_search`](#density-frontier-search-utilization_search-issue-11291) request, no candidate passing every gate (the search report is still emitted, with `outcome: "no_winner"`). |
| `2` | Usage error (missing argument, bad `--format` value) — from argparse. |
| `3` | `--check` only: the committed report no longer reproduces (`status: "drifted"`). |

**A fresh run never exits `3`.** Timing slack and violation counts are data,
not a built-in pass/fail gate — a negative `worst_slack_ns` is an expected,
correctly-reported number, not a contract-level failure. Exit `3` belongs
exclusively to `--check`/`--rerun` above, where it means, and only means,
"the committed report no longer reproduces". A caller wanting
"did timing close" as a pass/fail gate composes this contract into `klt
eval`'s descriptor with an explicit threshold, the same mechanism
`docs/cli/eval.md`'s own example already uses for `layout-metrics`'s
`cell_count`.

Per [`docs/json-contract.md`](../json-contract.md#exit-codes)'s additive
contract, a future release may still add a code above `2`; a consumer
should gate on the payload's own fields rather than assume the codes above
are exhaustive forever.

### Failures after the route stage (issue #9493)

A large route costs about an hour, so a failure *after* it has to be
unmistakable and must not cost the route. Every step that runs once the
`route` stage has committed is named, and a failure in one is an error —
exit `1`, the error envelope on stderr, **nothing on stdout** — never a
report:

| `error.step` | What stopped |
| --- | --- |
| `verilog_port_bindings` | The as-built Verilog audit could not verify the routed DEF's renamed port bindings. |
| `def_to_gds_merge` | The DEF→GDS merge outside the passes below: reading the DEF/LEF/GDS views, the cell and `DIEAREA` checks, writing the stream. |
| `min_area_repair`, `power_stack_repair`, `m4_grid_repair`, `via_pad_trim` | That merge-time repair pass (the pass, not "the merge"). |
| `route_artifacts` | The merge reported success but the merged GDS is missing or empty. Checked before the pin connectivity audit, which would otherwise record the unreadable stream as `unchecked` and let the run succeed with a `gds_path` naming nothing. |
| `pin_connectivity_audit` | An *unexpected* failure of the audit, its child process ending without a result included (see below for the expected ones). |
| `well_overlap_check` | An unexpected failure of the physical-only well check. |
| `spef_extraction`, `spef_sta` | The `post_route_spef` extraction, or its timing session (`sdf_write` included). The cause keeps its own `request.post_route_spef:` or engine message. |
| `timing_models` | A `request.macro_views` timing-model session. |

```json
{
  "schema_version": 1,
  "error": {
    "command": "place-and-route",
    "message": "post-route step 'min_area_repair' failed: RuntimeError: …",
    "step": "min_area_repair"
  }
}
```

`error.message` is `post-route step '<step>' failed: <cause>`; a cause that is
not itself a flow error reads `<ExceptionType>: <text>`. `error.step` is an
additive field. A merge that fails inside one of its repair passes has
[already written that pass's lines to stderr](#passes-progress-lines-and-the-record-file-issue-10927),
ahead of the envelope; a failure in a pass that is only narrated (`def_read`,
`library_merge`, ...) keeps `error.step: "def_to_gds_merge"` and is named by
the record's `current_pass` instead. Under `pdk.rebuild_corners` the failing
unit is recorded as
`corner_runs[].error` and `corner_runs[].step`, and the aggregated report is
still emitted (exit `1`).

Three things are deliberately *not* failures of this kind:

* **`pin_connectivity.status: "unchecked"`.** The audit's own expected
  failures (an unreadable stream, a deck or DEF gap) end as an evidence gap
  with a `reason`; the run completes and says so in its report.
* **A pin audit ended by its time limit** is `unchecked` with a warning, as
  [above](#pin-audit-time-limit).
* **`--from-def`** keeps the messages of its input checks (a stray `;` in the
  DEF you passed, …); only the repair passes inside the merge are named there.

A report that carries no `status` string is refused before anything is
written to stdout: exit `1`, `error.code: "report_missing_status"`. So a
`klt place-and-route` run cannot exit `0` after printing `{}`, or after
leaving no merged GDS —
`tests/test_place_and_route_post_route_failure.py` injects each failure. A
caller that still sees exit `0`, `{}` and no DEF/GDS is looking at the layer
around `klt` (for example a wrapper that reports its own `{}` when the child
was killed or ran out of memory), not at `klt`'s own exit: check that
wrapper's status, and which `<top>_<stage>.commit.json` records exist in the
output directory to see how far the run got.

Every stage commit is written before any post-route step runs, so after one of
these failures `--resume` re-enters at the merge without re-routing; see
[Resuming an interrupted run](#resuming-an-interrupted-run---resume-issue-4411).
The same holds for a `post_route_spef` pass that failed or was killed; to
return without running it again, see [Skipping the `post_route_spef` pass on
resume](#skipping-the-post_route_spef-pass-on-resume-issue-11401)).

### Diagnosed engine errors: `DRT-0305` (constant-tie nets)

One OpenROAD error is translated rather than echoed. If the netlist handed
to this command still contains bare `1'b0`/`1'b1` constant drivers, OpenSTA's
Verilog reader materialises one net per constant value (conventionally
`zero_`/`one_`), OpenROAD types those nets `GROUND`/`POWER`, and TritonRoute
aborts the `route` stage with `DRT-0305`. OpenROAD prints the informative
line on stdout and an uninformative Tcl summary (`Error:
pnr_<top>_route.tcl, 6 DRT-0305`) on stderr, so the default surface was the
script line number and nothing else. The `error.message` now names the
offending net and the fix instead (issue #854):

```
openroad 'route' stage failed: [ERROR DRT-0305] Net zero_ of signal type GROUND is not routable by TritonRoute. -- net 'zero_' is a constant tie, not a real signal: … Re-synthesize the netlist so its constants are driven by real tie cells …
```

A route-stage `GRT-0116` failure (issue #5122) likewise appends a `-- global-route congestion: total overflow N (max H … / max V …); worst layer <layer> with overflow M` clause scraped from the `GRT-0096` table; if no table was captured the clause points at `route_allow_congestion: true` instead.

A failure inside an antenna-repair pass (issue #10015) appends `-- antenna
repair pass <i> of <n> failed in `repair_antennas <diode>`, … (candidates;
the engine reports the set, not which one failed): <nets>` and an
`error.antenna_repair` object — see [Antenna repair: candidate nets and a
failing pass](#antenna-repair-candidate-nets-and-a-failing-pass-issue-10015).

When the route's `global_route -congestion_report_file` holds GCells with no
capacity on any signal routing layer, the message also carries the
`route_blocked_gcell_overflow` clause naming the nets on them (issue #10002),
and the JSON error envelope's `code` is `route_blocked_gcell_overflow`. See
"Congestion on a failed route" and "Fully blocked GCells" above.

Netlists produced by `klt synthesize` no longer hit this: it maps constants
onto the resolved library's own tie cells via Yosys's `setundef -zero` +
`hilomap` passes — see [`docs/cli/synthesize.md`](synthesize.md)'s "Constant
ties" section. The diagnosis remains for netlists produced by anything else.

## Netlist pre-flight (issue #1973)

Before any OpenROAD subprocess runs, `request.netlist` is scanned for three
constructs that fail deterministically several stages in, each with a
diagnostic that points at a generated file the caller never wrote — and,
once the LEFs have resolved the pin directions, for the open inputs that
fail not at all but silently:

| Construct | Without the pre-flight | Pre-flight `error.message` names |
|---|---|---|
| A `signed` port/wire qualifier (`output signed [15:0] sample;`) | `[ERROR STA-0171] <netlist> line N, syntax error` — OpenSTA's Verilog reader rejects the keyword outright, at the **floorplan** stage | The qualifier, the 1-based netlist line, the offending line, and the `$signed(...)`-cast fix |
| A bare `x`-valued constant (`assign \foo$func$..o = 5'hxx;`) | `[ERROR DRT-0305] Net zero_ of signal type GROUND is not routable by TritonRoute` — after floorplan, placement **and** CTS have all already succeeded, so it costs a full route attempt to discover | The literal, the 1-based netlist line, the offending line, and the re-synthesize fix |
| A behavioural statement — `reg`, `always`, or the SystemVerilog `always_ff` / `always_comb` / `always_latch` / `initial` (issues #5792, #6274). The headline case is how `write_verilog` renders a latch that survived synthesis unmapped because the library has no latch cell | `[ERROR STA-0171] <netlist> line N, syntax error` — OpenSTA's structural reader cannot read behavioural statements, pointing at the offending line, at the **floorplan** stage | Always the construct, the 1-based netlist line and the offending line. The **cause** depends on the evidence: when the netlist carries Yosys's unmapped-latch rendering (an `always @*` block whose body is a bare `if (...)`, cited by line) it is the latch-has-no-library-cell cause (cross-referencing the synthesize response's `structural.unexpected_latches` / `instance_counts_by_type` `$_DLATCH_*_` counts) and its fix; otherwise it is the generic "behavioural Verilog, not a structural netlist — did you pass RTL instead of `klt synthesize`'s `netlist_path`?" |
| An open input (issue #11674) — an instance **input** pin no connection names (the instantiation omits it, or writes `.PORT()`), or an undriven bit that reaches a cell input or module output/inout directly or through assignments | Nothing fails: the pin has no net, so OpenROAD routes every other net and the report says `unrouted_net_count: 0` and `route_drc_violation_count: 0` while the pin floats. In a four-state gate simulation every reader of the net is `x`. | Every finding by module, instance, cell and port (or by net and its undriven bits), each with its 1-based netlist line, and the fix: connect the port in the RTL or tie it there on purpose, then re-run `klt synthesize` (for an undriven net, not an open pin, `synthesis.tie_undriven: "zero"` ties it without editing the RTL) |

The open-input scan runs where the first three do not: after the standard-cell
and macro LEFs have resolved, because it needs each cell's pin directions,
and still before any stage. Supply pins (LEF `USE POWER`/`GROUND`) are never
findings — every gate-level netlist leaves them to the power grid — nor are
unconnected outputs or `inout` pins. A cell no LEF describes is neither
checked nor trusted, and the run is not refused on its account. `klt
synthesize` reports the same findings on the netlist it writes
(`structural.open_inputs`, exit `3`), so this is the net for a netlist that
reached P&R without them. The scan is the shared `netlist_connectivity_scan`;
["Open inputs"](synthesize.md#open-inputs) in `docs/cli/synthesize.md` says
exactly what is and is not a finding. A control pin `klt synthesize`'s
`latch_map` tied on a latch cell (issue #11883) is connected — a tie cell
drives it — so it passes here like any other driven input.

The scan is comment-aware (a construct quoted inside Yosys's own `/* ... */`
header banner or a `//` comment is prose, not a construct), and the `signed`
pattern is anchored to a preceding declaration keyword so an
expression-level `$signed(...)` cast — valid everywhere downstream — is
never flagged; the behavioural pattern is anchored to the line start and
keyword-terminated so Yosys's own `_reg_0_` instance names, `regbank_out`-style
nets and `always_on_buf`-style module names are never flagged either. The
latch narrative is deliberately **not** attached to every flagged `reg`: a
flop `reg` in an RTL source handed over as the netlist is not a latch, and
the latch fixes cannot apply to it. Yosys writes each latch's `reg`
declaration in the declaration block, *not* next to its `always @*` block, so
the evidence is the netlist carrying an `always @*` whose next line is a bare
`if (...)` (flops render as `always @(posedge clk)`, combinational RTL as
`always @(*)` + `begin`), not adjacency. The first offending line in file order is reported; all
constructs are already fatal, so there is nothing to gain from enumerating
every occurrence.

This is a **safety net for netlists that did not come from `klt
synthesize`** (hand-written, third-party, or post-edited). `klt synthesize`
prevents the first two at the source — see its own "Constant ties" and
"`signed` stripping" sections — and for the third it warns up front via its
`netlist_behavioural_latch` warning (the library having no latch cell is not
something synthesize can fix on its own) before P&R refuses the netlist, and
for the fourth it reports `structural.open_inputs` with exit `3` before P&R
refuses the netlist.
RTL-side, the constructs that produce them are covered by
[`docs/guides/digital-review/rtl-style-guide.md`](../guides/digital-review/rtl-style-guide.md)'s
"Flow compatibility" rules.

### Parameter overrides (`#(...)`, issue #11854)

OpenSTA's Verilog reader rejects instance parameter overrides, which `klt
synthesize` keeps on instances of a parameterised black box
(`ram #(.P(32'sd4)) u0 (...)`). This is not a pre-flight failure: the
`floorplan` stage reads a copy without the `#( ... )` blocks,
`<netlist stem>.engine.v` in the output directory. Your netlist is not
modified, and `netlist` and `provenance.input` still name and hash it.
`engine_netlist.removed_parameter_overrides` records each instance, its cell
and the removed `{name, value}` pairs; the fields and the limits of the
rewrite are those of
[`klt sta`](sta.md#parameter-overrides--issue-11854).

The as-built netlist (`verilog_path`) is written by OpenROAD from that copy, so
**it carries no overrides**. Before simulating it with a parameterised macro
model, apply the recorded values again; otherwise the model runs with its
default parameters.

## Out of scope

- **Metal fill (density fill).** The core-only flow has no density-fill stage.
  Fill the routed GDS afterwards with [`klt fill`](fill.md); IHP sg13g2 and
  sg13cmos5l have [built-in presets](fill.md#ihp-presets).
- **Macro-specific PDN grids** were scoped out here too — closed by issue
  #2635's `macros[].halo`; see "Macro halos" above and "Power delivery"
  below.
- **IO-ring/footprint floorplanning.** Out of scope for a core-only block,
  per the OpenROAD survey section 2.
- **A second P&R engine.** `request.engine` exists from day one so a later
  backend (e.g. a Siemens tool) is an additive enum value and a new glue
  module, never a contract-shape change — but only `"openroad"` is
  implemented today.

## Fleet evaluation of digital candidates (Epic #391 Phase 6)

> **Experimental library, not a shipped fleet path.** `klayout_tools.digital_fleet` is an experimental library. No `klt` verb calls it and nothing in the shipped `klt synthesize` / `klt place-and-route` flow depends on it. Its planned consumer is live digital fleet validation, tracked in [#485](https://github.com/2AMLogic/klayout-tools/issues/485); until that lands, treat the API below as unstable and unvalidated against a live fleet.

`klt sim`'s `remote`/fleet-sharding backend (see [`docs/cli/sim.md`](sim.md)'s
"Remote backend"/"Fleet sharding" sections, Epic #375) provisions and
schedules a **corner-shaped** unit of work — many lightweight ngspice runs
packed several per host. A digital design-space-exploration run wants the
opposite shape: **one candidate evaluation** (one complete
synthesis→[functional-verification]→place-and-route pipeline run at one
design-space point — a synthesis-strategy / floorplan / P&R-seed
combination) wanting ~1 whole host, never several packed per host. Rather
than build a second scheduler, Epic #391 Phase 6
([#445](https://github.com/2AMLogic/klayout-tools/issues/445), decision
record
[`docs/design/digital-fleet-unit-abstraction-decision.md`](../design/digital-fleet-unit-abstraction-decision.md))
extends #375's own fleet scheduler (`remote_fleet.py`/`remote_launcher.py`/
`remote_transport.py`, all **unchanged**) with two new pieces, living beside
it in `src/klayout_tools/digital_fleet.py`:

- **Digital-specific instance sizing**
  (`digital_fleet.select_digital_instance_type`/`digital_fleet_sizing`) — a
  fixed/configurable instance tier per PDK (or an explicit design-size-proxy
  override), never the corner-shaped `unit_count * threads_per_corner`
  formula `klt sim`'s fleet uses. `digital_fleet_sizing(hosts=..., pdk=...)`
  returns a `(shard_unit_counts, threads_per_corner)` pair that plugs
  straight into `remote_fleet.FleetLauncher`/`run_fleet`'s own **unmodified**
  constructor arguments — `shard_unit_counts` is always `[1] * hosts` (`m ~=
  1`: each shard is sized for one candidate's own compute footprint, however
  many candidates it ends up evaluating serially).
- **A digital-specific `JobDescription` builder + candidate-ranking merge
  step** (`digital_fleet.build_digital_job_description`,
  `digital_fleet.merge_candidate_results`/`rank_candidates`) — the same role
  `sim_remote.py`'s `_build_remote_job_description` plays for `klt sim`'s own
  fleet use. One `DigitalCandidate` (RTL sources, `hdl_toplevel`, `pdk`,
  `floorplan`, `seed`, and an optional `DigitalVerification` step) becomes
  one `remote_transport.JobDescription` that uploads the RTL (+ testbench,
  when given) and runs `klt synthesize` → [`klt functional-verification`] →
  `klt place-and-route`, composed as a single `klt eval` descriptor (see
  [`docs/cli/eval.md`](eval.md), issue #387) so the pipeline's
  gate/objective/metrics envelope is produced by the existing `eval.py`
  orchestration rather than reimplemented here. `merge_candidate_results`
  flattens every shard's `ShardOutcome` into one `CandidateResult` per
  candidate (an errored/lost shard reports every candidate it was assigned
  as `status="error"`, mirroring `klt sim`'s own lost-shard convention), and
  `rank_candidates` orders the scoreable ones best-first by their declared
  `objective.polarity` — unscoreable candidates sort last, never dropped.

`digital_fleet.make_digital_shard_runner` builds a concrete
`remote_fleet.ShardRunner` (`(shard_index, launcher, public_ip) -> Any`)
from a list of candidates per shard, using the same push/run/pull/cleanup
transport `sim.py`'s single-host `_run_remote` uses — proving the sizing
function and the `JobDescription` builder genuinely compose with
`remote_fleet.run_fleet`'s existing contract, not just in theory:

```python
from klayout_tools import digital_fleet as df
from klayout_tools import remote_fleet as rf

candidates_by_shard = [[candidate_a], [candidate_b], [candidate_c]]
shard_unit_counts, threads_per_corner = df.digital_fleet_sizing(
    hosts=len(candidates_by_shard), pdk="sky130A"
)
shard_runner = df.make_digital_shard_runner(
    candidates_by_shard, ssh_user="ubuntu", ssh_key_path="~/.ssh/my-key.pem"
)

fleet_result = rf.run_fleet(
    region="us-east-1",
    pdk="sky130A",
    shard_unit_counts=shard_unit_counts,
    threads_per_corner=threads_per_corner,
    shard_runner=shard_runner,
    launcher_cidr="203.0.113.4/32",
    key_name="my-ec2-keypair",
)

results = df.merge_candidate_results(fleet_result, candidates_by_shard)
ranked = df.rank_candidates(results)  # best candidate first
```

**No `klt` CLI verb yet.** This is a library-level extension of the fleet
scheduler, not a new `--backend remote`/`--hosts` flag on `klt synthesize`/
`klt place-and-route` (neither accepts one today) — an orchestrator (a
design-space-exploration loop, or a future CLI verb) drives `digital_fleet`
directly, the way the snippet above does.

## Pin placement

By default, OpenROAD chooses each pin's edge and position. To make a block tile, constrain the ports to facing edges:

```json
"io": {
  "layer_h": "met3",
  "layer_v": "met2",
  "pin_constraints": [
    {"pins": ["west_in[*]"], "edge": "west", "ordered": true},
    {"pins": ["east_out[*]"], "edge": "east", "ordered": true},
    {"pins": ["clk"], "edge": "south", "range_um": [10, 20]}
  ]
}
```

Check the result in the response's `pins[]` (for example, every `west_in[*]` entry should report `"edge": "west"`). Two blocks abut only if the facing `y_um`/`x_um` values coincide. The response's `pin_abutment[]` (issue #4156) checks this for you: for each pair of `pin_constraints` entries on opposite edges, the k-th matched port (netlist order) of one is compared with the k-th of the other (north/south share `x_um`, east/west share `y_um`). Each record has `entries`, `shared`, `tolerance_um` (0.01), `pairs[]` (`a`, `b`, `a_um`, `b_um`, `delta_um`, `aligned`), `aligned` and `reason`. `aligned` is `null` (with a `reason`) when the entries match different port counts or a pin is not placed. Measurement only: a mismatch never fails the run.

Notes when sizing ranges (issue #4155):

- **Slot pitch** follows the pin layer's track pitch: observed ~0.96 um on a vertical-layer edge and ~0.84 um on a horizontal-layer edge on sg13g2 (single observation, re-measure for your PDK). A group of N pins needs a `range_um` at least N x pitch wide.
- **A range does not fix a position.** A `range_um` wider than the pins need leaves OpenROAD free to choose the offset, so two entries with the same range on opposite edges can land ~2.5 um apart. Facing edges only line up when each range equals its group's slot span.
- **`VDD`/`VSS` in `pins[]`** report `edge` as the nearest die edge although they sit mid-die (TopMetal2); consumers filtering by edge should special-case them.

### Ports on hard macro pins

Use `io.macro_pins` when a parent block should reach a signal directly at a
hard macro. For example, this request places `probe` on the mirrored
`u_sensor/A` terminal and assigns `y` to the west edge. The mapped netlist
`top.v` declares `probe` as an input and connects it with
`sensor u_sensor (.A(probe));`.

```json
{
  "netlist": "top.v",
  "hdl_toplevel": "top",
  "seed": 1,
  "pdk": {"cell_library": "sky130_fd_sc_hd", "corner": "tt_025C_1v80"},
  "floorplan": {
    "method": "explicit", "site": "unithd",
    "die_area_um": [0, 0, 100.28, 100.64],
    "core_area_um": [5.06, 5.44, 95.22, 95.2]
  },
  "macros": [{
    "instance": "u_sensor", "lef": "sensor.lef", "gds": "sensor.gds",
    "x_um": 40.48, "y_um": 40.8, "orientation": "MY"
  }],
  "io": {
    "layer_h": "met3", "layer_v": "met2",
    "macro_pins": [{"port": "probe", "instance": "u_sensor", "pin": "A"}],
    "pin_constraints": [{"pins": ["y"], "edge": "west"}]
  }
}
```

Each declaration requires a linked signal net containing exactly one top-level
port and one signal pin of a logical hard macro in `macros[]`. The floorplan
stage fixes the port to the first positive-area routing rectangle OpenDB
reports for that pin, including its placed orientation and translation.
It marks the net do-not-touch so timing repair preserves the connection.
Use the exact linked OpenDB name for `port`. In JSON, `"probe[0]"` names a
vector bit, and `"probe\\[0\\]"` names the Verilog escaped scalar `\probe[0]`.
Extra terminals, missing geometry, duplicate port assignments, overlapping
edge constraints, and a supplied floorplan DEF are errors. Edge patterns use
the same port selection in this check as they do for edge placement.

On the ordinary route path the shared rectangle connects the two terminals.
The DEF records the fixed pin, the GDS carries the port label on the mapped
label layer, and `congestion.completeness.abutted_nets` reports nets connected
by contact (up to its reporting limit). The `pins[]` entry gives the DEF
rectangle centre in micrometres and its routing layer, with `edge: null` for
the macro assignment.

### Checking instance proximity

To assert that a delay chain stayed together, name it and bound its footprint:

```json
"instance_groups": [
  { "name": "delay_chain", "instances": ["dly*"], "max_extent_um": 40 }
  // optional measurement: "region_um": [0, 0, 40, 40]; "order": {"axis": "x", "pitch_um": 2.76} (exact names only)
]
```

The response's `instance_groups[0]` then reports `matched`, the origin `bbox` and `within_extent`. A `matched` of `0` means the glob names no instance in the DEF. Yosys renames instances, so glob against the post-synthesis names in `verilog_path`; a netlist that keeps its module hierarchy names each child cell `<child instance>/<cell>` once OpenROAD links it (`u_child_0/_01_`, see [`synthesize.md`](synthesize.md#child-instance-names-after-linking)), and `[`/`]` in a pattern are literal. Without `enforce_region: true`, this example reports proximity only and does not steer placement.

To measure cells against a rectangle without steering placement, give the group `region_um` alone. The coordinates are in micrometres.

```json
{"instance_groups": [{"name": "clock_side", "instances": ["_31_", "_32_"], "region_um": [2.7, 1.35, 3.618, 2.16]}]}
```

The response then echoes `region_um` and reports `within_region` (every placed origin inside the closed rectangle). A successful measurement-only run can report `within_region: false`.

### Placement regions

Add `enforce_region: true` to a group with `region_um` to steer placement.

```json
{"instance_groups": [{"name": "clock_side", "instances": ["_31_", "_32_"], "region_um": [2.7, 1.35, 3.618, 2.16], "enforce_region": true}]}
```

OpenROAD clamps the requested rectangle to the floorplan core (failing if no
positive core area remains), applies the region to the linked instances before
placement, and chooses their legal sites. `region_um` and `within_region` are
echoed and evaluated against the requested coordinates, without a separate
clamping signal. An unresolved name, an incompatible placement constraint or a
region that cannot hold its cells fails the floorplan stage with a
`PlaceAndRouteError` naming the group. A fence also fails the run when the
final DEF does not place every member inside `region_um`.

**Fence or guide.** `region_type` selects what the region is (issue #11289):

- `"fence"` (the default): an OpenDB `EXCLUSIVE` region, written to the DEF as
  `+ TYPE FENCE`. The placers keep the members inside, and the run fails
  (`final DEF does not satisfy placement fence ...`) when one ends up outside.
- `"guide"`: an OpenDB `SUGGESTED` region, written as `+ TYPE GUIDE`. The
  members are pulled toward the rectangle, but an outside cell is reported,
  never fatal. The group's response echoes `region_type: "guide"` and adds
  `inside_fraction`, the share of its matched, placed instances whose origin
  lies inside `region_um` (`null` when none is placed), next to
  `within_region`.

Measured on OpenROAD `26Q3-1510-g6cb3f2b704`: global placement pulled a
guide's members in like a fence's. On a two-child `sky130_fd_sc_hd` fixture
(24 cells each) the guide run placed both groups at the sites the fence run
chose (`inside_fraction: 1.0` each), where the same request without regions
intermixed them across the core. That is an observation, not a contract:
nothing promises a guide keeps every member inside under every netlist and
legalization, which is why klt only reports. Use a fence when an outside cell
must stop the run.

```json
{"instance_groups": [{"name": "clock_side", "instances": ["_31_", "_32_"], "region_um": [2.7, 1.35, 3.618, 2.16], "enforce_region": true, "region_type": "guide"}]}
```

**Globs.** An enforced group's `instances` may name cells exactly or by glob,
so one module instance's cells are one entry:

```json
{"instance_groups": [
  {"name": "left",  "instances": ["u_child_0/*"], "region_um": [5, 5, 45, 55],   "enforce_region": true},
  {"name": "right", "instances": ["u_child_1/*"], "region_um": [75, 5, 115, 55], "enforce_region": true}
]}
```

Globs expand against the linked instances before anything is placed, with the
matching the response uses. A pattern that matches nothing, or a cell matched
by two fence groups, fails the floorplan stage:
`placement fence 'left' pattern 'u_child_9/*' matches no instance`, or
`placement fence 'right': instance 'u_child_0/_01_' is already in fence
'left'`. A guide's messages say `guide`. `order` still requires exact names.

An instance belongs to one OpenDB group. Fences are installed before guides
whatever the request order, so a cell a fence claims is left out of a guide
that also names it, and a cell two guides name stays with the first. A
guide's `matched`, `within_region` and `inside_fraction` still count every
cell its patterns match.

A request with neither a glob nor a guide emits the script it did before
issue #11289.

#### Inserted repeaters

`repair_design`, `repair_timing` and `clock_tree_synthesis` run after the
fences are installed (issue #11303), and on OpenROAD
`26Q3-1510-g6cb3f2b704` none of them adds its new buffers to a fence's group,
even when the buffered net runs between two of the fence's cells. A buffer
the timing-driven global placement inserts on a child's own net is even
named under the child (`u_child_0/place125`), so it matches the child's glob.
Such a buffer is legalized like any other cell and can end up beside a full
fence. For a request with a hard fence, every stage from `place` on
therefore does two things; a request with none (guides included) emits the
Tcl it did before and gets no `fence_audit` field.

Which cells the netlist linked, and which of them are members, is recorded at
`floorplan`, right after the fences are installed, in
`<hdl_toplevel>_fence_members.txt`. A cell's DEF `+ SOURCE` does not decide
it: a `floorplan.method: "def"` input can tag a linked cell `USER` or
`TIMING`, OpenROAD keeps the tag, and that cell is still a member.

1. Before `detailed_placement`, `klt_fence_bind` adds each inserted repeater
   the fence qualifies for to the fence's OpenDB group, so the legalizer keeps
   it inside `region_um` (measured on the same build: bound repeaters that sat
   outside the fence move in). A repeater qualifies when its upstream driver,
   traced through inserted repeaters, is a cell the fence's patterns resolved
   to at install time, or when its downstream loads, traced the same way, are
   nonempty and all such cells. A bidirectional (`INOUT`) pin, such as a
   macro's, is a load. A top-level port is an external endpoint: a buffer
   that also drives an output or `inout` port, directly or through further
   repeaters, does not qualify by its loads (the port is not listed in
   `loads`). A name inserted later that happens to match a glob is not a
   member, and repeaters the netlist already had, antenna diodes, taps and
   fill are not audited. The hard check (`within_region`) stays about the
   members alone.
   A fence with no site left for its repeaters would leave the legalizer
   unconverged (`DPL-0701`); when that happens the stage runs once more
   without the binder, the response says so in `warnings[]`, and
   `fence_audit` reports the repeaters instead. Measured: with the left fence
   shrunk to 13 x 50 um for 40 cells plus 38 repeaters, the `place` and `cts`
   stages each ran twice and the run completed with the escapes reported.
2. After placement, `klt_fence_dump` writes the stage's connectivity model to
   `<hdl_toplevel>_<stage>_fence_audit.txt`, which the response reads into
   `fence_audit`: per fence, one entry per completed `place`/`cts`/`route`
   stage listing the qualifying repeaters whose placed origin ended up
   outside `region_um`.

```json
"fence_audit": [
  {"name": "left", "stages": [
    {"stage": "place", "escaped": [
      {"name": "u_child_0/place125", "master": "sky130_fd_sc_hd__buf_4",
       "x_um": 60.72, "y_um": 27.2, "group": null,
       "qualified_by": ["driver", "loads"],
       "driver": "u_child_0/_57_", "loads": ["u_child_0/_35_"]}
    ]},
    {"stage": "cts", "escaped": []},
    {"stage": "route", "escaped": []}
  ]}
]
```

`escaped: []` means the stage was checked and found clean, never that it was
skipped. `qualified_by` says whether the member `driver`, the member `loads`
or both qualified, and `group` is the OpenDB group the repeater ended in
(`null` when it is in none). Stages beyond `target_stage` are omitted, and
at `target_stage: "floorplan"` the list is empty. A surviving repeater
appears under every stage it is still outside, and `--resume` reports the
same findings as a fresh run: the installation record and each stage's model
are artifacts a resumed stage must keep. The `warnings[]` entry for a stage that ran again
without the binder comes only from the run that executed it, so a `--resume`
that reuses the stage does not repeat it. `fence_audit` reports and never
fails the run; a member itself outside its fence still does.

### Fixed instance groups

Add `order.fixed_origin_um` to place the first listed standard cell at a
specified DEF coordinate in micrometres. Each subsequent member advances by
`pitch_um` in positive x for a row or positive y for a column. Use literal
linked instance names, including any bus brackets. A member may belong to one
fixed group and any number of measurement groups. Placement begins at the
`place` stage. A fixed origin requires `target_stage` to be `place`, `cts`,
or `route` (the default).

```json
{
  "instance_groups": [{
    "name": "delay_chain",
    "instances": ["dly[2]", "_298_", "_299_"],
    "order": {"axis": "x", "pitch_um": 9.2, "fixed_origin_um": [16.1, 5.44]}
  }]
}
```

Choose coordinates from the floorplan's DEF `ROW` and `UNITS DISTANCE MICRONS`
records. For example, a horizontal row starting at (2300, 5440) DBU with site
step 460 and 1000 DBU/µm admits x = 16.1 µm and y = 5.44 µm. A 9.2 µm pitch
advances 20 sites. Leave room for each cell's complete footprint. For a column,
each y must land on a compatible row at the chosen x.

The place stage uses the receiving row's orientation and fixes each cell
before global placement. Each subsequent stage verifies the fixed status,
coordinates and footprint after placement or timing repair. An unknown member,
overlapping placement, or unrepresentable or illegal site produces an error naming the group and member.
Duplicate fixed assignments fail request validation. Inspect the routed DEF
`COMPONENTS` for each member's `FIXED` status and both coordinates.
The response's `order` and pitch measurements are independently read from that DEF.
