# Live run: gf180mcu single-pin net markers compose after #9197

Issue #9197 moved the 2 dbu marker `klt place-and-route` draws for an
unrouted single-pin DEF net onto even source-dbu edges, so that `klt
gen-compose` can coarsen a gf180mcu block from its DEF's `0.0005` um onto
the family's required `0.001` um stream dbu exactly. Its regression tests
run on a sky130-shaped fixture. Issue #9202 is the live half: the same
producer, on a real gf180mcu install, over the reported reproducer -- the
`ring` block of 2AMLogic/gf180-trng#1075, `layout/digital/trng_top`. This
record is that run. Nothing below is asserted from a synthetic fixture; the
in-repo regression test is `tests/test_place_and_route_single_pin_nets.py`.

All three acceptance boxes of #9202 hold, on both legs of the run, and the
control behaved as it had to:

| Box | `from-def` leg (the committed DEF, re-merged) | `route` leg (a fresh place-and-route) |
|---|---|---|
| 1. Every 2 x 2 dbu top-cell shape carrying the DEF net-name property has even edges, one per marker the merge reports | 6 markers, 6 reported, 0 unresolved, all even | 6 markers, 6 reported, 0 unresolved, all even |
| 2. `klt gen-compose` no longer refuses the block over a marker | exit 0, composed at `dbu_um` `0.001`, "exact integer ratio 2" | the same |
| 3. `klt extract --def-net-names` gives each single-pin net its DEF name | 1469 nets, all 6 names present | 1466 nets, all 6 names present |

The control, the **committed** stream, was refused by the same composer with
the message gf180-trng#1075 reported, verbatim down to the coordinate:

```
block 'ring': gds '...' cannot be composed at the required dbu=0.001: a shape
vertex on layer 34/0 in cell 'trng_top' carries coordinate (472089, 763279)
dbu, which is not on the ratio-2 (0.001um) grid -- composing would silently
round it, so the request is refused and no output is written
```

`(472089, 763279)` is the lower-left corner of the committed marker for
`u_interface/_0529_`. Without that refusal a pass over the re-merged stream
would prove nothing about the composer under test.

## 1. Inputs (cited by content hash)

Block repo `2AMLogic/gf180-trng` @
`ae55fe357ebe56fd953d96caf2a72e157bfbbc3c` (its `main` on 2026-12-07). Paths
are relative to it.

| Input | Path | sha256 | Bytes |
|---|---|---|---|
| The committed routed DEF (six unrouted tie-cell output nets) | `layout/digital/trng_top.def` | `1fcdf262ae772a6d36b615eafd970dd07e77277123ec68659b9aa9c15af3e208` | 2,016,481 |
| The committed stream gf180-trng#1075 was refused over (git blob `12011b159227c67b07152f5d0c98b116f0e71c6f`, the one that issue measured) | `layout/digital/trng_top.gds` | `338a16684ecd4381bb9ea898c9b98e234c4f5c33700b6eac106d80f157b711a6` | 2,587,714 |
| The synthesized netlist the committed route consumed | `design/trng_top/trng_top.synth.v` | `9acd58f5cf561df3c60d68d1031e633ebac27cb5807b92b62917c559449e7869` | 177,452 |

The third hash is the committed P&R report's own
`provenance.input.content_hash`, so the `route` leg consumed the same
netlist the committed route did. The job re-hashed all three against these
values before it installed anything, and read the expected net set from the
DEF itself: the `NETS` section's six nets with exactly one instance terminal
and no routing, `u_interface/_0529_` through `u_interface/_0534_`.

The place-and-route request is the committed run's own: gf180-trng's
`layout/digital/build.py` `_write_request` at that commit, which is the
`request` its `reports/place_and_route.json` echoes.

## 2. Tool identity

`klt` `0.10.1.dev958+gb7e01df9d279`, `git_commit`
`b7e01df9d2791c8f2543951057e14d31d2128eb9`, `dirty` false, no tag. The wheel
was built with `uv build --wheel` on the submitting host from a clean
checkout of that commit, sha256
`dce9c8899e53708a7d59921dbbbf710284412c48e6729dd4b86c690c030cb2c1`, and
installed in the job into a throwaway venv with `klayout==0.30.14`, the
engine the commit's `uv.lock` pins. `klt version --format json` in the job
agrees with the wheel's `_build_info` on every field, and
`klayout_version` equals `klayout_version_expected`. The driver refuses to
continue unless the running `klt` reports the submitted commit, so the
image's own baked `klt` (`0.10.0`, which predates the fix) was never run.

That commit is `main` @ `aa6c053a00f7` -- which already carries both
prerequisites, #9203 (merge `6fbd1761c`, the #9197 fix) and #9269 (merge
`4f778a59c`) -- plus only the new files under `scripts/` and `tests/` that
this PR adds. `src/`, `pyproject.toml`, `uv.lock` and `hatch_build.py` are
byte-identical to that `main`.

- Deck `gf180mcu_fd_sc_mcu9t5v0__ss_125C_3v00`,
  `sha256:d83917f827021eadb159f6011905bf20de632533b2953abba89266a88c2b24af`
  -- the committed reproducer report's own deck hash.
- PDK `gf180mcuD` at open_pdks
  `f6eeac7dad085ffcc829ccfd721f7b4ce39edcf7` (`open_pdks` layout, the
  `gf180mcu.map` layer map resolved at `family` scope) -- the committed
  reproducer report's own `pdk.version`. How it got there is §3.
- OpenROAD `26Q4-1310-g98c6045c72` (the heavy image's ORFS pin), for the
  `route` leg only. The committed route was OpenROAD `26Q3-1510-g6cb3f2b704`.

## 3. The PDK is carried by the job, not the image

The heavy batch image (`ami-08688417b66e0c74d`, baked 2026-11-11) ships no
PDK: the harness logged `PDK_ROOT unresolved`, and the first attempt at this
run (§7) stopped at `klt pdk find` with no install found in any search
root. The pin set that bakes `gf180mcuD` into the heavy image has not been
rebaked into an image yet (2am `infra/aws/repo-script-batch.md`, "The heavy
image carries no PDK, so the job carries one"). The issue's premise that the
image "carries PDKs" was therefore wrong, and the job provisions one exactly
as the reproducer's own nightly does (gf180-trng
`.github/workflows/pdk-nightly.yml`):

```
pip install ciel==2.6.1
ciel enable --pdk-family gf180mcu -l gf180mcu_fd_sc_mcu9t5v0 \
    f6eeac7dad085ffcc829ccfd721f7b4ce39edcf7
```

`ciel` is volare's maintained successor; the build is published as
`fossi-foundation/ciel-releases` tag
`gf180mcu-f6eeac7dad085ffcc829ccfd721f7b4ce39edcf7`. Only the standard-cell
library the block uses is enabled, beside the `common` tarball every enable
fetches (the tech LEF and the KLayout layer map); no step here reads a
primitive, IO or SRAM library. The install lands in ciel's default store,
which is a built-in `klt pdk` search root, and the driver exports it as
`PDK_ROOT` for its own `klt` calls. That is the "volare/open_pdks gf180mcu
install on `PDK_ROOT`" the issue asked for.

## 4. Run configuration

| | |
|---|---|
| Job | `repo-script` group `rs-klt9202-b7e01df9b`, one shard `rs-klt9202-b7e01df9b-s00`, `--wait-for-capacity 600` |
| Instance | `i-04845d85f93aa335e`, `m6i.4xlarge` (16 vCPU, 8 physical cores), `us-east-1f`, Spot, never reclaimed (`retry_count` 0) |
| Image | `ami-08688417b66e0c74d`, the heavy batch image, profile `heavy` |
| Window | 2026-12-07T15:20:19Z to 15:27:21Z (422 s). Driver 405.9 s, of which the `route` leg's place-and-route was 389.3 s. `exit_code` 0 |
| Source tarball | `sha256:9d1e8211ad4be7f79f4e14624e7e762c6e9cdd2648999ca286d31ea9f4ed8898`, 9,006,397 bytes |
| Python | 3.12.3 |

The tarball carries the driver's three modules as committed at
`b7e01df9d`, the wheel, and the three inputs of §1 under
`inputs/gf180-trng/` at their repository paths; the instance cloned nothing.

Two legs ran, in this order, and the control between them.

- **`from-def` leg -- the reproducer.** `klt place-and-route <the committed
  request> --from-def layout/digital/trng_top.def --pdk gf180mcuD`: only the
  DEF-to-GDS merge, the step #9197 changed, on the exact committed DEF.
  Deterministic: the only variable against the committed stream is the `klt`
  build. This leg decides the verdict.
- **Control.** The committed `trng_top.gds` composed with the same request
  shape (§5) -- refused, as it must be.
- **`route` leg -- supplementary.** The committed request with
  `target_stage: route` from `trng_top.synth.v`, a full place-and-route
  under the image's OpenROAD, bounded by a driver-enforced 3600 s. Placement
  is stochastic, so this is a *different* routing of the same netlist, not
  the reproducer; it is reported because the issue's step 1 says "to the
  `route` stage", and an odd-edged marker in its stream would have failed
  the run. It reached `route`: 0 route DRC violations, 0 antenna violations,
  0 setup and 0 hold violations at the 50 ns constraint, utilization
  46.4 %, wirelength 71,884 um.

## 5. Markers: committed against re-merged

Top-cell 2 x 2 dbu boxes carrying the DEF net-name property (property `1`),
all on `34/0` (Metal1). Source dbu is `0.0005` um, so +1 dbu is +0.5 nm.

| Net | Committed stream (odd edges) | Re-merged under #9197 (even edges) | After the composer's 2x coarsening |
|---|---|---|---|
| `u_interface/_0529_` | (472089, 763279, 472091, 763281) | (472090, 763280, 472092, 763282) | (236045, 381640, 236046, 381641) |
| `u_interface/_0530_` | (469849, 728559, 469851, 728561) | (469850, 728560, 469852, 728562) | (234925, 364280, 234926, 364281) |
| `u_interface/_0531_` | (541529, 748719, 541531, 748721) | (541530, 748720, 541532, 748722) | (270765, 374360, 270766, 374361) |
| `u_interface/_0532_` | (472089, 743119, 472091, 743121) | (472090, 743120, 472092, 743122) | (236045, 371560, 236046, 371561) |
| `u_interface/_0533_` | (469849, 748719, 469851, 748721) | (469850, 748720, 469852, 748722) | (234925, 374360, 234926, 374361) |
| `u_interface/_0534_` | (474329, 748719, 474331, 748721) | (474330, 748720, 474332, 748722) | (237165, 374360, 237166, 374361) |

Every marker moved by exactly +1 dbu on both axes: each pin centre sits on
an even source-dbu coordinate, so the 2 dbu square with even edges nearest
it is the centred square shifted +1 dbu -- the case #9197 named. Each of
the six is the even-edged box, never the centred fallback, so drawn
conductor covered it on the first try and the merge reported
`single_pin_markers` 6, `unresolved_single_pin_nets` `[]` -- the same counts
as the committed report, with no net lost to the stricter preference.

The composed stream was read back: each marker is a 1 x 1 box at the halved
coordinates above, on `34/0`, still carrying its net name. The re-merged
stream's other 15,434 named top-cell shapes (the routed wires) were not
touched, and the block composed whole -- so nothing else in the committed
routing is off the ratio-2 grid either. That is the exact conversion
gf180-trng#1075's "Verified corrections" predicted for these six boxes,
measured on the producer's own output.

**Compose request.** The `ring` block of gf180-trng#1075's refused ring-fit
request, in the `blocks[].cell` form `klt gen-compose` documents for a cell
no `klt gen` verb produced: block id `ring`, cell `trng_top`, `placement`
`strategy: "explicit"` at the origin, `pdk.variant` `gf180mcuD`. The refused
request wrapped the same stream in a generator report instead; both forms
feed the same dbu reconciliation against the same required stream dbu. No
other block is in the request -- the guard ring is not what the refusal was
about.

## 6. Extraction

`klt extract <gds> --deck gf180mcu --top trng_top --abstract-cells
'gf180mcu_fd_sc_mcu9t5v0__*' --def-net-names --pdk gf180mcuD`, the shape of
the reproducer's own `layout/digital/lvs.py`. Each envelope's `provenance`
names the job's `klt_git_commit`, KLayout `0.30.14` and the PDK build.

| | `from-def` leg | `route` leg |
|---|---|---|
| `status` / `device_count` | `extracted` / 0 (every standard cell abstracted) | the same |
| `net_count` | 1469 | 1466 |
| `u_interface/_0529_` … `_0534_` in `nets[].name` | all 6 | all 6 |
| The written SPICE | each name appears 3 times | the same |

Without the reproducer's `--pins` list (its 111 top-level names, 109 I/O
plus two supplies, which `lvs.py` passes to stop every DEF-named label from
promoting), 1447 and 1446 nets report as pins. That is the flag's documented effect and is not
graded here: box 3 asks only that each single-pin net carries its DEF name,
and each does, in `nets[]` and in the SPICE.

## 7. Artifacts

The driver's record and every stream, request and whole `klt` envelope are
in the fleet artifact store, bound by
[`gf180-single-pin-markers-live-run.artifacts.json`](gf180-single-pin-markers-live-run.artifacts.json)
beside this record (27 objects, `klt artifact verify` reports 0 of 27
failed). The manifest also names the source tarball and the job's
`run.json`, `group.json`, `harness.log` and submit log. Evidence bytes are
private: the broker admits fleet callers by network identity. Paths inside
the stored record are the instance's; the record is cited, not reproduced,
and this page identifies the environment without them.

| Artifact under `gf180-single-pin-markers-live-run/` | sha256 | Bytes |
|---|---|---|
| `source.tar.gz` | `9d1e8211ad4be7f79f4e14624e7e762c6e9cdd2648999ca286d31ea9f4ed8898` | 9,006,397 |
| `klt-…-9202/record.json` (the driver's whole record) | see the manifest | |
| `…/evidence/from_def/trng_top_from_def.gds` (the re-merged stream) | `0f5bc426b9ed8b4e…` | 2,587,714 |
| `…/evidence/from_def/composed.gds` | `87ad9c98aafe7fe9…` | 2,587,802 |
| `…/evidence/from_def/extract.json` | `05af72fa1cd37641…` | 1,268,272 |
| `…/evidence/route/trng_top.gds` | `18fa63ddd9f24e12…` | 2,644,060 |
| `…/evidence/route/place_and_route.json` (the whole P&R report) | `e8055fab80a6e6bd…` | 72,876 |

Retrieve and re-hash them from a host the broker admits:

```sh
M=docs/design/gf180-single-pin-markers-live-run.artifacts.json
klt artifact verify "$M"
klt artifact get --all "$M" -o .
```

To repeat the run, fetch the tarball from the manifest and submit it with
the same arguments (`infra/aws/repo-script-submit.py` is in `2AMLogic/2am`):

```sh
klt artifact get "$M#gf180-single-pin-markers-live-run/source.tar.gz" -o source.tar.gz
infra/aws/repo-script-submit.py --tarball "$PWD/source.tar.gz" \
  --commit b7e01df9d2791c8f2543951057e14d31d2128eb9 \
  --script scripts/gf180_single_pin_live_verify.py --shard="--with-route" \
  --output out --repo 2AMLogic/klayout-tools --issue 9202 --requirements '' \
  --image-profile heavy --timeout 7000 --wait-for-capacity 600 --out ./run
```

`--commit` is not optional. With `--tarball` the submitter resolves nothing
on the submit host, so without it the job sees an empty `RS_COMMIT` and has
no commit to hold the wheel's `klt` to. Pass the commit the wheel was built
from -- above, the run's own, the `git_commit` of §2. The driver refuses a
fleet job submitted without one, and refuses a `klt` that does not report it.

A rerun of a different tree needs a `dist/<wheel>` built from the commit it
is submitted with (`uv build --wheel`) and that commit as `--commit`. The
driver, its three companion modules, the wheel venv they share with the
sky130 SRAM SPEF benchmark and their offline tests are
`scripts/gf180_single_pin_live_verify.py`,
`scripts/_gf180_single_pin_checks.py`,
`scripts/_gf180_single_pin_verdict.py`,
`scripts/_gf180_single_pin_job.py`, `scripts/_klt_wheel_venv.py`,
`tests/test_gf180_single_pin_live_verify.py`,
`tests/test_gf180_single_pin_job_verdict.py` and
`tests/test_klt_wheel_venv.py`.

**What it took to run.** Four submits led to this run. `rs-klt9202-34c8495c`
stopped after 7 s at `klt pdk find` (the image has no PDK, §3) and is why
the job provisions one. `rs-klt9202-a9399624` passed every box of both legs
in 349 s before the driver collected evidence, and is not this record's run
only because it kept no streams. `rs-klt9202-b7e01df9` exhausted its
`--wait-for-capacity 600` against the shared Spot vCPU budget (288 of 224
running) and launched nothing, which is reported here rather than worked
around. `rs-klt9202-b7e01df9b` waited the same budget out and is the run
above.

## 8. What this record does not establish

- **A rerun under the driver as it now stands.** The job above executed the
  driver as committed at `b7e01df9d`. Review of this PR then tightened what
  makes it exit 0: a `--with-route` run must complete its route with all
  three boxes (a timeout, a skip or a failed box now fails the run); the
  control must be refused over `0.001` um at a corner of an odd-edged marker
  on its layer in `trng_top`, not merely over any off-grid shape; and the
  compose box requires the composed stream's `0.001` um dbu and one exact
  read-back per source marker. The facts this record states for those three
  steps meet the tightened conditions -- the control's refusal is at
  `(472089, 763279)` on `34/0` in `trng_top`, the lower-left corner of the
  committed `u_interface/_0529_` marker (§5); the six markers read back as
  1 x 1 boxes (§5) from a compose at `dbu_um` `0.001` (the table above); the
  `route` leg completed (§4, §6). Two further changes concern how a run is
  produced, not what it found: a step that fails no longer registers a file
  an earlier run left at its output path, and a fleet submit needs
  `--commit`. The Spot job was not repeated under the tightened driver, and
  its offline tests exercise the exit code, not a fleet run.
- **The #9269 min-area patch parity, on this PDK.** gf180mcuD's curated
  deck carries no plain minimum-area rule on any routed-net layer, so both
  merges report `min_area_repair` `skipped`. #9269 was a prerequisite of
  this issue only as a main both fixes share; this block never exercises it.
- **Anything about `gf180mcuC`.** The issue's text says gf180mcuC; the
  reproducer's committed route, its nightly and this run are all
  `gf180mcuD`, the variant its standard-cell library belongs to.
- **gf180-trng#1075's own deliverables.** The pin bump, the regenerated
  digital stream and the floorplan artefact comparison are that repository's
  work under its DR-0026; this record is the live evidence they were waiting
  on, not a substitute for them. In particular the `route` leg's routing is
  not the committed routing, so it cannot stand in for that stream.
- **A DRC or LVS verdict on the composed block.** Only composition and
  name recovery were run. The ring-fit check that originally refused
  (`klt drc` and `klt lvs` over the block inside its guard ring) belongs to
  gf180-trng's floorplan flow.
- **Other blocks, other pins.** One block, six markers, every one on the
  even-pinned first preference. The centred-marker fallback for a pin whose
  conductor covers no even-edged box has no live instance here; it rests on
  the in-repo test.
- **A tagged release.** The `klt` verified is a dev build of one commit, not
  a release; gf180-trng's pin bump waits for the next tag that carries
  `6fbd1761c`.
