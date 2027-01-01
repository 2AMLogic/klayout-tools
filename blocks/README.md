# Gallery blocks

Per-block data for the klayout-tools.org gallery (Epic #13). Each immediate
subdirectory is a "block" (a layout the gallery shows); the site's data
loader (`site/src/data/loadLayouts.ts`) discovers blocks here and reads each
one's `<slug>/output/layout.json`.

## Bootstrap data

`layout.json`'s schema is the contract emitted by `klt layout-metrics`
(issue #61, "Gallery: per-layout metrics extractor") — see
[`../docs/cli/layout-metrics.md`](../docs/cli/layout-metrics.md) and
`src/klayout_tools/layout_metrics.py` for the authoritative shape (the
always-present fields are `schema_version`, `generated_at`, `slug`, `name`,
`status`). This directory is bootstrapped from the [#4 test
corpus](../tests/corpus/README.md) —
[`../scripts/bootstrap-gallery-blocks.py`](../scripts/bootstrap-gallery-blocks.py)
runs `klt layers` / `klt cells` against each corpus GDS file and writes
`<slug>/output/layout.json` in that same shape (it omits the optional
`layout_file`/`drc` fields, which require running the full extractor against
a materialized block directory).

Follow-ups for a future pass (owned by #61's extractor):

1. Regenerate this directory with `klt layout-metrics` directly (which also
   populates `layout_file` and, with `--deck`, `drc`).
2. Retire `scripts/bootstrap-gallery-blocks.py` once that regeneration path
   is wired up.
3. Revisit whether `layout.json` should stay checked in (as it does today)
   or move to a gitignored, locally-generated artifact.

## Contents

Seven blocks, one per GDS file in the #4 test corpus:

| Slug | PDK | Source |
| --- | --- | --- |
| `sky130_fd_sc_hd__inv_1` | sky130 | `tests/corpus/sky130/sky130_fd_sc_hd__inv_1.gds` |
| `sky130_fd_sc_hd__nand2_2` | sky130 | `tests/corpus/sky130/sky130_fd_sc_hd__nand2_2.gds` |
| `sky130_fd_sc_hd__buf_4` | sky130 | `tests/corpus/sky130/sky130_fd_sc_hd__buf_4.gds` |
| `sky130_fd_sc_hd__dfxtp_2` | sky130 | `tests/corpus/sky130/sky130_fd_sc_hd__dfxtp_2.gds` |
| `gf180mcu_fd_sc_mcu9t5v0__and2_1` | gf180mcu | `tests/corpus/gf180mcu/gf180mcu_fd_sc_mcu9t5v0__and2_1.gds` |
| `gf180mcu_fd_sc_mcu9t5v0__dffnq_1` | gf180mcu | `tests/corpus/gf180mcu/gf180mcu_fd_sc_mcu9t5v0__dffnq_1.gds` |
| `gf180mcu_fd_sc_mcu9t5v0__clkinv_1` | gf180mcu | `tests/corpus/gf180mcu/gf180mcu_fd_sc_mcu9t5v0__clkinv_1.gds` |

`gf180mcu_fd_sc_mcu9t5v0__clkinv_1` is **intentionally** left without an
`output/layout.json` (the directory exists, the file does not) — it
demonstrates the loader's `no_artifacts` handling on a real, non-synthetic
block directory rather than only in unit tests. This predates and is
unrelated to the `signals` field below — `clkinv_1` still gets a real,
checksum-verified vendored netlist and a real `klt sim` sweep (its
`output/sim/signals.json` exists on disk and is exercised by
`tests/test_gallery_signals.py`), it is just never attached to a
`layout.json` that doesn't exist.

## Signals (issue #99)

All 6 blocks with a `layout.json` (every block above except
`clkinv_1`) carry a `signals` field — real, transistor-level `klt sim` PVT
sweep results against vendored standard-cell netlists (checksum-verified,
[`../scripts/fetch-cell-netlists.sh`](../scripts/fetch-cell-netlists.sh)),
not a synthetic placeholder. See
[`../docs/cli/layout-metrics.md`](../docs/cli/layout-metrics.md#signals-object)
for the field's schema and
[`../scripts/gallery_signals.py`](../scripts/gallery_signals.py)'s module
docstring for the full pipeline, including the one documented device
substitution the 3 gf180mcu cells require (their vendored `nfet_05v0`/
`pfet_05v0` device references have no matching bin in the currently
published open gf180mcu primitive-model repo).

Each block's `output/signals/<corner_id>.json` files are the waveform
artifacts issue #100's detail-page viewer fetches — real ngspice transient
output for that block's 3 nominal corners (nominal supply, 27 °C, one per
process corner), referenced from `layout.json` as
`signals.corners[].waveform` (a path relative to `output/`, staged into the
built site by `site/scripts/copy-renders.mjs`). They supersede the
hand-built `sky130_fd_sc_hd__inv_1` fixture #100 shipped as a placeholder
while this pipeline was in flight; every value in them is now simulator
output. Only the nominal corners are staged — the remaining 12 PVT corners
keep their measurements in `layout.json` but their multi-megabyte rawfiles
are not committed.

## Renders (issue #651/#942, epic #650 "gallery visuals")

All 6 corpus blocks with a `layout.json` (plus the two canary blocks below)
carry a `renders` field: the gallery-thumbnail `"overview"` composite `klt
render` produces (`src/klayout_tools/render.py`), one entry per non-empty
layer, and — for the canary blocks only — a zoomed `"center_crop"`
composite, all attached by `scripts/_gallery_common.py`'s shared
`attach_overview_render` helper. Per-layer keys are labeled with that PDK's
curated `(layer, datatype) -> name` table
(`klayout_tools.decks.get_layer_names`, e.g. `"poly.drawing"`,
`"Metal2"`) when known, else a `"layer_<n>_<n>"` fallback — never a bare
`"67_20"`-style filename stem (issue #942; previously only the fixed
`{"overview": ...}` entry was recorded, "Option A" from #651, discarding
the per-layer PNGs `klt render` always wrote alongside it). `.gitignore`
now un-ignores those per-layer PNGs and each block's `renders/center_crop/
overview.png`, not just the composite — still only a handful of
~23-47 KB PNGs per block. `clkinv_1` has no `renders` field for the same
reason it has no `layout.json` at all (see above).

## Schematic diagrams (issue #1121)

A block may optionally carry a `schematic` field (staged the same
`output/`-relative-path way as `renders`/`layout_file`/
`signals.corners[].waveform`): `output/schematic.svg` plus a required
`provenance` caption, referenced from `layout.json` as
`schematic.{path,provenance}`. `site/scripts/copy-renders.mjs` stages it
alongside every other artifact; `DetailPage.tsx` renders it in a
"Schematic" section above the layer renders when present (omitted entirely
otherwise). See [`../site/README.md`](../site/README.md#schematic-section-issue-1121)
for the full staging convention, including the theme rule diagrams must
follow (a self-contained background `<rect>` plus a small palette clearing
WCAG AA against it, no `prefers-color-scheme` — the file is loaded via
`<img>`, so it cannot inherit the host page's CSS, and the OS-tracked media
query doesn't match this always-dark site's own theme; a flat palette with
no background rect cannot clear AA text contrast against both this site
and a light backdrop like GitHub's raw SVG viewer at once — the best any
single flat color can do across both is a 4.40:1 ceiling, under the 4.5:1
AA text threshold). `sky130_fd_sc_hd__inv_1` carries
the seed diagram — a hand-drawn 2-transistor CMOS inverter topology; the
content-production issues for analog (xschem export, #1122) and
standard-cell (PDK-netlist-derived, #1123) diagrams stage into this same
convention.

## Design-pipeline worked example (Epic #105 Phase 3)

`sky130-ota-5t` is an eighth block, added by issue #130: a sky130 5T OTA
driven through the staged agent design pipeline
([`docs/design/design-pipeline.md`](../docs/design/design-pipeline.md)) from
proposal through schematic-level simulation. It is outside the #4 test
corpus (it has no source GDS at all — layout generation, S7, has no `klt`
verb yet, #104), so like `clkinv_1` above it has no layout data
(`layer_count`/`cell_count`/`renders`/etc.) — `status: "no_artifacts"`,
explained in its own [`sky130-ota-5t/NOTE.md`](sky130-ota-5t/NOTE.md). As
of issue #1122 it does carry a minimal `output/layout.json` (still
`status: "no_artifacts"`, no fabricated layout data) solely to attach a
hand-drawn `schematic` diagram — see that NOTE.md's "`schematic.svg`"
section. The full run — every pipeline artifact, the stage-by-stage
status, and a provisional pre-layout signoff comparison — lives at
[`../examples/design-pipeline/README.md`](../examples/design-pipeline/README.md).

## Canary blocks (issue #62)

Two more blocks — `gf180-bandgap` and `sky130-bandgap` — are ingested from
real, public canary block repos (2AM Logic's own bandgap voltage-reference
designs, built end to end by AI agents against the open gf180mcu/sky130
PDKs), not the #4 demo corpus and not the design-pipeline worked example
above. Per operator decision 2026-07-31, these real blocks are first-class
gallery content, not just purpose-built demos; simple demo blocks remain a
welcome supplement, not the focus.

[`../scripts/ingest-canary.py`](../scripts/ingest-canary.py) does the work:

```
python scripts/ingest-canary.py --repo 2AMLogic/gf180-bandgap
python scripts/ingest-canary.py --repo 2AMLogic/sky130-bandgap
```

It clones (or fetches+checks out, if already cached under the gitignored
`.cache/canary-repos/`) the given repo at its default branch's current
`HEAD`, resolves and pins the exact commit sha as `layout.json`'s
`source.ref`, and writes `blocks/<slug>/output/layout.json`.

**Public-repo gate (fail-closed).** Before touching the filesystem, the
script calls `gh api repos/<repo> --jq .visibility` and refuses to proceed
unless the answer is exactly `"public"` — a private repo, an inaccessible
repo, an API error, or `gh` not being installed/authenticated are all
treated identically (refuse, write nothing). There is no allowlist to keep
in sync with the still-private canaries (`gf180-trng`, `gf180-sar-adc`,
`gf180-pll`, `gf180-temp-por`, `gf180-ldo`) — the API call is the source of
truth at ingest time, every run, so a repo that flips to public later just
starts working the next time this script runs against it.

**Both wave-1 canaries now have a real, committed layout** (issue #896):
`sky130-bandgap`'s routed core (`layout/bandgap-core/reports/LATEST` →
`bandgap_core_routed.gds`, LVS-clean as of DR-007) and `gf180-bandgap`'s
DRC-clean/LVS-matching top block (`layout/bandgap_top/bandgap_top.gds`).
`ingest-canary.py` finds each repo's own layout GDS (see "GDS detection"
below), stages it into `blocks/<slug>/output/`, and derives
`layer_count`/`cell_count`/`instance_count` via the same `klt
layers`/`klt cells` library calls `klt layout-metrics` uses — `status`
becomes `"ok"` (or `"partial"` if either extractor call fails) instead of
the pre-layout status below, and `renders` (overview + per-layer + a zoomed
`center_crop`, issue #942) is attached the same way the #4 corpus blocks
get theirs, plus the crop (see "Renders" above). Layer labels come from
`infer_layer_names()`'s slug-prefix PDK guess (`gf180-bandgap` ->
gf180mcu, `sky130-bandgap` -> sky130), since a canary *repo* carries no
PDK declaration of its own. Both blocks are `downloadable: true`.

**`layout.json`'s `pdk` field** (issue #1285) records that PDK family
explicitly, so the gallery site never has to re-derive it from the slug.
`ingest-canary.py --pdk <name>` is authoritative when supplied; otherwise
the same `infer_pdk()` slug guess above fills it in, and the field is
omitted entirely when that guess fails — no field rather than a wrong one,
which leaves the site's own fallback heuristic in charge for that block.
The #4 corpus blocks always carry it: `bootstrap-gallery-blocks.py` knows
each block's PDK exactly from the `tests/corpus/<pdk>/` directory it walks.
See [`../docs/cli/layout-metrics.md`](../docs/cli/layout-metrics.md)'s
`pdk` field section for the full contract.

**GDS detection.** `find_layout_gds()` checks `layout/`, `gds/`, then the
repository root. It accepts `.gds`, `.gds.gz`, and `.oas` streams and
excludes the exact test-artifact stems `layout_smoke` and `negative-control`.
Other streams in the same `records/` directory remain eligible.

At each location the selector first follows `reports/LATEST` pointers: the
location's own, then its direct children's in sorted order. A pointer counts
only when it names a run directory that resolves inside the checkout; an
empty, missing, or escaping pointer is skipped. **The first pointer that
counts is final.** The selector prefers a routed stream and can use a lone
stream, subject to the existing `_inner` exclusion. If several exports remain
ambiguous, the run's `build.json` can designate one by naming it in
`top.gds_path`. The file must resolve directly inside that run in the
checkout. For example, `sky130-pll` designates its placed assembly,
`pll_top.gds`. A run with no usable stream leaves the block `in design`
rather than borrowing a sibling block's run or a flat layout.

"First" is sorted order on a first ingest. A **refresh** follows the recorded
component's pointer before searching any other directory. On cards with a
stream, the component comes from the part of `source.path` before
`reports/`. When the run has no usable stream, `source.path` is `"."` and the
card keeps the component's repo-relative directory in `source.component` for
the next refresh. This keeps the SAR sequencer selected even when CDAC sorts
first. If the recorded pointer is stale or missing, the usual search resumes.

If no pointer counts, a search bounded to three levels covers flatter layouts
such as `gf180-bandgap`'s `layout/<block>/<block>.gds`. It skips `reports/`,
`fixtures/`, `drc/`, `lvs/`, `erc/`, `controls/`, `renders/`, and `output/`,
plus the check directories `lvs-device-coverage/`, `lvs-recheck/`, `lvs-records/`,
`erc-reports/`, and `erc-records/`. The search matches whole directory names,
so layouts under `output-stage/` and `lvs-clean/` remain eligible.

If all three locations miss, the selector reads `manifests/evidence/layout-gds.json`.
With `status` equal to `pass` and `provenance.input.path.scope` equal to
`repo`, it checks the file named by `provenance.input.path.path` inside the
checkout. Its bytes must match the `sha256:<digest>` in
`provenance.input.content_hash`. The gallery records that exact path even
when another archive contains identical bytes. **Refreshing a canary's render
as its layout advances is just re-running the same command** — no separate
refresh mechanism exists or is needed. The live integration test exercises
both the pointed and flat layouts with public canaries.
[Ingest tests](../tests/test_ingest_canary.py),
[pointer tests](../tests/test_ingest_canary_latest_pointer.py)

**Staging limit and release assets (issue #12446).** A stream the checkout
holds is copied into `blocks/<slug>/output/` only while it is at most
5,000,000 bytes as produced; a larger one is measured and rendered where it
lies and the card names no `layout_file`. Gzip is detected by content, not by
filename, and the inflated layout has to fit too, so a gzip that does not
inflate is not staged either. The four copies already committed above that
limit (`asap7-riscv-core`, `gf180-efuse-otp`, `sky130-sigma-delta-adc`,
`asap7-ucie-phy`) stay in place: a refresh keeps naming such a copy while it
is byte-identical to upstream and never replaces it, so a newer upstream
revision with the same filename, whatever its size, leaves the file untouched
and the card stops naming it. `downloadable` is `true` only when a named copy
also fits the 25 MiB Pages limit.

When a committed `*.manifest.json` — a
[`klt artifact` manifest](../docs/cli/artifact.md#manifest) — stores a layout
the checkout has no file for, the refresh takes the stream from the canary's
published release:

1. **The entry.** Every `*.manifest.json` of the pinned commit, outside hidden
   directories, is read for entries whose `name` is a repo-relative stream
   (`.gds`, `.gds.gz`, `.oas`, outside the check directories above) that the
   commit does not hold. Local edits and untracked files in a cached clone do
   not count. An entry without a valid `sha256` still names a stored stream,
   so a release asset for it fails the block unless another entry pins it. The
   refresh skips invalid filesystem names and treats `./layout/top.gds`,
   `layout//top.gds` and `layout/top.gds` as one stream. The card records the
   normalized path `layout/top.gds`. When a `reports/LATEST` pointer resolves
   to a run, only entries inside that run count.
2. **The asset.** A release declares the layout when one of its assets is
   named the entry's basename or that basename plus `.gz`. Drafts do not
   count. When the card's `source.path` matches a stored entry, that stream
   comes first. Unless the checkout holds a routed stream, the next to count
   are the stored stream the current run's `build.json` names, the one a
   passing `manifests/evidence/layout-gds.json` names with the entry's
   `sha256`, and the one entry pinned to the digest on a release card, which
   finds a renamed stream again. If only other stored streams have release
   assets, the block fails. A card that previously used a release also fails
   if its stored stream loses its asset, even when the checkout holds another
   layout.

   Otherwise a routed stream, or a checkout stream that the run's
   `build.json` or the layout evidence names, takes priority. Between equals
   the refresh selects the release unless the card already names the checkout
   stream. On first ingest, a passing `manifests/evidence/layout-gds.json`
   can identify an unrouted checkout layout as the top when a release also
   carries a sub-block. Two equally ranked released streams fail the block,
   even two routed ones, because path order does not say which is the top. So
   do multiple digests for the selected path.

   When no release declares a stored layout, the refresh normally keeps the
   checkout's layout or an in-design card and prints a note. A release card is
   not replaced that way: while a manifest still lists a stream that could
   take its place (for example, a renamed one awaiting publication), the
   refresh fails that block and preserves its previous output, whether or not
   the checkout holds another layout. A checkout stream that takes priority as
   above, or that the card names, still replaces it.
3. **The check.** Assets are tried newest release first, the one whose forge
   digest matches first. Only the **uncompressed** GDS is verified: a `.gz`
   asset is inflated and its content must hash to the entry's `sha256`. A pin
   on the gzip wrapper — what batch DRC hashes — fails like any other
   mismatch, and so does a damaged archive. Earlier releases carrying the same
   asset name are skipped this way, so one entry and several revisions resolve
   by digest.

A verified stream is downloaded into a scratch directory, never staged; the
card records `source.url` and `source.sha256` (the uncompressed digest)
alongside `repo`, `ref` and the entry's `name` as `path`, with counts and
renders from those bytes, no `layout_file` and `downloadable: false`. An
unavailable asset, a digest mismatch or an ambiguous entry raises before a
byte of the block is written, so the previous output stays intact; in a
`--manifest` run the other blocks still refresh and the command exits
non-zero. The gallery needs no broker access: the `artifact:` URI is never
resolved, and only `klt artifact verify` establishes store custody.
[Release tests](../tests/test_ingest_canary_release_asset.py),
[precedence tests](../tests/test_ingest_canary_release_precedence.py),
[pin tests](../tests/test_ingest_canary_release_pins.py)

`ingest-canary.py --check-manifest` prints `with layout: N, without layout: M`
over the manifest slugs. It counts layouts from each block's
`output/layout.json` -- the recorded stream, staged or not, or the staged
`layout_file` of older metadata -- using the recorded source path to exclude
control streams and check fixtures. A source under `reports/<run>/` can count
as a pointed layout. Entries awaiting their first ingest count as without
layout.

**Sim-evidence cards for pre-layout blocks.** A canary with no GDS
findable this way (or a future wave-1+ canary that hasn't reached layout
yet) gets `layout.json` with `status: "in design — simulation evidence"`
(the honest status chip — see issue #140) instead of `"ok"`/`"partial"`/
`"no_artifacts"`. Two extra fields, not part of `klt layout-metrics`'s own
contract, are populated either way (pre- or post-layout — both current
canaries' `layout.json` still carries both alongside their real
`layer_count`/`renders`):

- `spec_summary` — the source repo's `README.md` "Target specification"
  table, parsed verbatim (`{status_note, rows: [{parameter, target,
  stretch?, corner_binding?}, ...]}`). `gf180-bandgap`'s table is ratified;
  `sky130-bandgap`'s is still draft — `status_note` carries that state
  through to the detail page.
- `signals` — reuses `layout.json`'s `signals` object shape (issue #99),
  but populated from the *source repo's own* `sim/` evidence trail (its
  append-only `records/*.md`, and `suite/summaries/*.md` when the repo has
  full-loop testbenches for its ratified spec rows) rather than from a
  fresh `klt sim` run this repo performs — these are the canary repo's own
  simulation results. An experiment whose latest record has no extractable
  `**Overall: PASS/FAIL/ERROR**` verdict (pure device-characterization
  "recorded, not claimed" data) is excluded, since there is no honest
  pass/fail/error value for it.

Every canary block also carries `source: {repo, ref, path}` provenance and
`downloadable` (the public-repo gate having just confirmed the repo is
public; `true` for a staged copy within the Pages limit and for a pre-layout
card, `false` for an oversized stream and for a release-sourced one, whose
`source` adds `url` and `sha256`) — see `site/src/data/types.ts`'s `LayoutSource`/
`LayoutSpecSummary` for the field-level TypeScript contract, and
`scripts/ingest-canary.py`'s module docstring for the full derivation
(including the markdown-parsing helpers for the two different `sim/`
evidence record shapes the two current canaries happen to use).

When a canary's layout advances further (a new routed run, a design
change), re-running the same command re-resolves `find_layout_gds()`
against the repo's current `HEAD`, restages the GDS, re-renders the
overview thumbnail, and rewrites `layout.json` in place — same slug, same
card, no hand-editing required.

## Known DRC findings on mirrored layouts (issue #10427)

A mirrored layout is staged byte for byte, and this repo does not edit it:
whatever draws the block lives upstream, so a true positive under the curated
deck is fixed there and re-ingested — neither patched here nor waived here
([`../docs/cli/drc.md`](../docs/cli/drc.md#verifying-zero-new-findings-for-a-require_containment-opt-in-issue-6174);
no gate requires a mirrored layout to be clean). Until that lands, a block
whose findings are known and stay documents them in its own `NOTE.md`, in a
`## Known DRC findings` section:

- the staged GDS's sha256, on one line of its own —
  ``- Staged GDS sha256: `sha256:<64 hex>` `` — a `klt drc` report's
  `provenance.input.content_hash` for that exact file;
- the deck it was measured with: content hash, KLayout version, klt commit
  and the command, so the run is repeatable;
- one table row per rule, ``| `<rule id>` … | <count> | `` — the count the
  *full* deck reports for that rule on that file (`coverage.rules_checked`
  must list the rule; no `rule_counts` entry means zero), with what is short
  and where;
- why the findings are accepted for that block, including what the upstream
  default branch carries, so a reader can tell whether a refresh would clear
  them.

The three sky130 layouts that fail the li.5 / licon.7 / m1.5 rules #10413
added carry such a section:
[`sky130-process-monitor`](sky130-process-monitor/NOTE.md),
[`sky130-usb2-phy`](sky130-usb2-phy/NOTE.md) and
[`sky130-bandgap`](sky130-bandgap/NOTE.md).

`tests/test_gallery_block_drc_findings.py` discovers every such section,
re-hashes the staged GDS against the recorded sha256 and re-runs the listed
rules on it. A canary refresh (`scripts/ingest-canary.py`, by hand or through
the "Refresh canary blocks" workflow) or a deck change that moves a count
fails that test until the NOTE is re-measured, so a record cannot quietly
outlive the layout it describes — the guarantee `tests/test_em_block_exports.py`
gives the EM exports below. The record lives in `NOTE.md`, not in
`layout.json`: the ingest rewrites `layout.json` from scratch on every run
and would drop a hand-added field (the caveat `sky130-bandgap/NOTE.md` already
carries for `schematic`).

## Field data (issue #958, Epic #840 Phase 3a)

A block that has a committed layout can also carry
`<slug>/output/<slug>.em-export.json` — real
[geode-fem](https://github.com/rjwalters/geode-fem) electrostatic field and
coupling-capacitance results **for that block's own geometry**, conforming to
[`../docs/schemas/em-site-export.schema.json`](../docs/schemas/em-site-export.schema.json).
Unlike the standalone benchmark exports under `../examples/em/`, these are an
artifact of the gallery project itself, a sibling of its `layout.json` and its
`signals/` waveforms. Two blocks ship one today:

| Slug | Structure solved |
| --- | --- |
| `sky130-bandgap` | The bandgap core's differential branch bundle — `TAIL`, two unlabeled neighbours, `D2`, `D1` — running 182.5 µm in parallel on `met1` |
| `gf180-bandgap` | The reference-output net `vref` packed against five unlabeled `Metal1` neighbours at drawn minimum spacing, running 94.5 µm |

Everything in the artifact traces back to the committed GDS: conductor widths
and spacings are the drawn ones, the parallel-run length is measured from the
layout, the conductor names are the GDS's own label texts, and
`provenance.geometry` pins the exact file, its sha256 and the commit that
introduced it (`tests/test_em_block_exports.py` re-checks that hash against the
file on disk, so an export cannot quietly outlive the layout it describes).

Generation is reproducible from a committed script,
[`../examples/em/block_coupling/generate.py`](../examples/em/block_coupling/generate.py) —
**that directory's [`README.md`](../examples/em/block_coupling/README.md) is the
recipe for adding the next block**, including the `--dry-run` bundle search
that needs no solver checkout. These exports are solver fixtures and
evidence; klayout-tools.org does not render or stage them (the solver's
validation story belongs with the solver, issue #4641).

## Canary manifest derivation (issue #4642)

`canaries.json` lists every public canary block repo of the `2AMLogic` org.
It is derived from the forge, not typed by hand:

```bash
# public repos named <pdk>-<name>, PDK in {asap7, gf180, sg13cmos5l, sg13g2, sky130}
gh repo list 2AMLogic --visibility public --limit 1000 --json name --jq '.[].name'
python scripts/ingest-canary.py --sync-manifest     # rewrite canaries.json (pins kept)
python scripts/ingest-canary.py --check-manifest    # drift check, also run in CI
```

The rule is the repo **name** prefix, not a description prefix: most canary
repos describe themselves "... — 2AM Logic canary block", and only 9 start
with `Canary —`, so a description match would silently drop the rest.
CI checks the live inventory on pushes to `main`, daily at 05:43 UTC, and on
PRs or merge groups that change the manifest or its checker. Every PR runs the
manifest tests against a fixed inventory. `--check-manifest` exits 1 when a
public canary repo is missing from the manifest or a listed repo is no longer public. Private repos are never listed
(the ingest's public-repo gate stays the enforcement). `pdk` is the
`layout.json` family (`sky130`, `gf180mcu`, `sg13g2`); `asap7` and
`sg13cmos5l` have no `klt` deck, so they are `null` and the site derives the
family from the slug. `sky130-ota-5t` is an in-repo worked example, not a
canary repo, so it is not in the manifest.

When the daily check fails, it opens or updates **Daily canary inventory check
failed** with the latest run link and any missing or no-longer-public
repositories the check identified. A later failure reopens the same issue.
For manifest drift, run `--sync-manifest` as shown above and submit the diff
for review. Close the tracker once the inventory check passes.

The site publishes whatever it finds under `blocks/`: both discovery paths
list the directory tree, and neither reads `canaries.json`. A repo that went
private therefore stays served until its directory goes, so `--sync-manifest`
also removes `blocks/<slug>/` for every slug that was in the manifest it
rewrote and is not in the new one. Expect **the manifest edit and those
directory deletions in one PR**: merging it is what takes the block off the
site. Only slugs the previous manifest listed are candidates, so the
`sky130-ota-5t` worked example and the corpus standard cells are never
touched, and a dropped slug with no directory is skipped. Before removing
anything the sync checks every target: a dropped slug that is not a plain
directory name, is hidden or reserved, or names a symlink or a non-directory
aborts the run with nothing changed, and a failed removal leaves the manifest
as it was so a retry still lists the dropped slugs. `--sync-manifest
--dry-run` prints the removals and the manifest write without doing either.
[Prune tests](../tests/test_ingest_canary_manifest_prune.py)

## Adding a canary / what the site shows

[`canaries.json`](canaries.json) is the single source of truth for which
canary repos the gallery presents: a list of `{repo, slug, pdk, ref}` entries
(`ref` is `null` for default-branch HEAD, or a pinned sha). To add a canary,
open a PR adding one entry; do not auto-discover repos.

```bash
python scripts/ingest-canary.py --manifest blocks/canaries.json [--dry-run]
```

A failing entry (including the public-repo gate refusing a non-public repo)
is reported, the remaining entries still run, and the exit status is non-zero.
Re-running over unchanged upstream content leaves no `blocks/` diff.
[`refresh-canaries.yml`](../.github/workflows/refresh-canaries.yml) runs this
on manual trigger only (Actions → "Refresh canary blocks" → Run workflow;
no schedule) and opens a PR (never a direct push) when `blocks/` changes;
`deploy-site.yml` redeploys when it merges.

Content rules:

- Only content already public in the source repo. The ingest gate enforces
  repo visibility at run time.
- Show what the repo itself records: layout renders, the ratified spec table,
  sim-evidence `signals`, and the honest status (`in_design` until a layout
  exists). No claims beyond what the repo's own evidence says.
- Disclosure: site copy and ingested content follow the "Disclosure tiers"
  section of `POSITIONING.md` in the marketing repo (`marketing/POSITIONING.md`);
  that file is authoritative and is deliberately not restated here. Anything
  it classes as Tier 2 or Tier 3 never appears on the site.

## License note

`layout.json` metrics here are derived from the #4 corpus GDS files, which
are redistributed under the upstream repositories' Apache License 2.0 terms
(see [`../tests/corpus/README.md`](../tests/corpus/README.md) for full
provenance). The generated `layout.json` files themselves are original
output of this repository's tooling and carry this repository's MIT
license.

The two canary blocks' `layout.json` content is derived from
`2AMLogic/gf180-bandgap` and `2AMLogic/sky130-bandgap`, both Apache License
2.0 (see each repo's own `LICENSE`) — the same public-repo gate that
ingests them also confirms, at ingest time, that they are public.
