# klayout-tools.org site

This directory holds the Vite + React project that builds and deploys
klayout-tools.org (Epic #13; migrated from Astro to Vite + React + Tailwind +
shadcn/ui in issue #92, part of Epic #90's Phase 1). It is a **like-for-like
replatform**: same URLs, same content, same dark theme, same static-deploy
story — the stack underneath changed so later Epic #90 phases (a waveform
viewer, an in-browser SPICE playground) have a React-based UI to build on.

## Build and deploy

[`../scripts/deploy-site.sh`](../scripts/deploy-site.sh) builds this project
(`npm --prefix site ci && npm --prefix site run build`, producing
`site/dist/`) and deploys `site/dist/` to Cloudflare Pages (project
`klayout-tools`, custom domain klayout-tools.org). Auth uses a scoped API
token, not wrangler OAuth — see [`scripts/README.md`](../scripts/README.md)
for the auth flow.

```
source ~/.cloudflare/rjwalters/pages-rjwalters.env
scripts/deploy-site.sh
```

Pass `--no-deploy` to run the build only (verify `site/dist/` locally
without touching Cloudflare):

```
scripts/deploy-site.sh --no-deploy
```

`deploy-site.sh` builds and deploys whatever is already checked into
`blocks/` and `site/` — regenerating `blocks/*/output/layout.json` or
renders is the content pipeline (#62), out of scope for this script.

### Automated deploy (deploy trigger)

The chosen deploy trigger is a **GitHub Actions workflow on push to `main`**
([`../.github/workflows/deploy-site.yml`](../.github/workflows/deploy-site.yml),
issue #166). It is path-filtered to `site/**` and `blocks/**` (plus the deploy
script and the workflow itself), so a merge that changes the site or the
gallery data runs `scripts/deploy-site.sh` automatically — a merge that touches
neither skips it. This closes the gap where content merged to `main` but never
reached the live site until someone ran the deploy by hand.

Deploys are serialized by a `concurrency` group with `cancel-in-progress:
false`: two merges in quick succession **queue** rather than clobber each other
(the "last-writer-wins" failure mode), so the live site always ends on fresh
`main`.

**Operator setup required.** The workflow deploys with the same
`CLOUDFLARE_API_TOKEN` / `CLOUDFLARE_ACCOUNT_ID` credentials the script expects,
read from repository secrets. Those secrets must be added by an operator (they
live only on the operator's machine today, in
`~/.cloudflare/rjwalters/pages-rjwalters.env`); until they exist, the workflow
runs but its deploy step fails fast on the script's own
`: "${CLOUDFLARE_API_TOKEN:?...}"` guard — it never deploys to the wrong account
or silently no-ops. Add them with:

```
gh secret set CLOUDFLARE_API_TOKEN
gh secret set CLOUDFLARE_ACCOUNT_ID
```

Until the workflow is live and green, `main` and the deployed site can drift;
run one manual `scripts/deploy-site.sh` (with the env file sourced) to catch the
live site up to `main`.

### Generated landing-page data

The landing page's release badge, verb list, MCP tool count and deck list
come from `src/data/cli.generated.json`, never from hand-written copy.
[`../scripts/gen_site_cli_data.py`](../scripts/gen_site_cli_data.py)
builds it from the `klt` CLI registry, the MCP bridge, the deck registry and
the newest release heading in `CHANGELOG.md`. Since issue #5005 the file is
**generated at build time and never committed** (the release bump commits
exactly `pyproject.toml` and `CHANGELOG.md`): `scripts/deploy-site.sh`
regenerates it before the npm build, the local npm entry points (`dev`,
`build`, `check`, `test`) automatically generate it via `npm run
ensure-cli-data` whenever it is absent, and a `CHANGELOG.md` or
`pyproject.toml` change triggers the deploy so the badge tracks the newest
release. To force-refresh the file after CLI or `CHANGELOG.md` edits, run
`npm --prefix site run gen-cli-data` or run the generator directly from the
repo root:

```
uv run --frozen python scripts/gen_site_cli_data.py
```

On a machine without `uv`, copy a pre-generated `site/src/data/cli.generated.json`
into place first (when the file is already on disk, `ensure-cli-data` is a
no-op and `scripts/deploy-site.sh --no-regen-data` skips `uv`).

[`../tests/test_site_cli_data.py`](../tests/test_site_cli_data.py) keeps the
generator's output honest.

## Vite + React gallery project

Independent npm project with its own `package.json` (no root `package.json`).
On a fresh checkout, `src/data/cli.generated.json` is not committed, so the
first `dev`, `build`, `check`, or `test` run uses the repository's `uv`
Python environment (`scripts/gen_site_cli_data.py` via `npm run
ensure-cli-data`) to generate it before TypeScript or Vite runs.

### Quick start

Requires Node 22+ and `uv` (to generate `src/data/cli.generated.json` on a
fresh checkout):

```bash
cd site
npm install           # installs React/Vite/Tailwind/shadcn deps into site/node_modules
npm run dev           # generates cli.generated.json if absent, then serves http://localhost:5173/
npm run build         # generates cli.generated.json if absent, type-checks, prerenders site/dist/
npm run preview       # serves the built site/dist/ locally
npm run check         # generates cli.generated.json if absent, then runs TypeScript check (tsc -b)
npm test              # generates cli.generated.json if absent, then runs unit tests (vitest)
npm run gen-cli-data  # force-regenerates src/data/cli.generated.json via uv
```

`npm run build` succeeds even on a fresh checkout with **zero**
`layout.json` files present — every block without data renders as a
`status: no_artifacts` card with a placeholder thumbnail.

### Static output, no server runtime

The site is a **fully static** deploy: nothing in `site/dist/` requires a
server process at runtime. This is implemented without Astro's built-in
static-output mode — instead:

- `vite build` produces the hydratable client bundle (`src/entry-client.tsx`
  + hashed assets) under `dist/`.
- A second, throwaway Vite SSR build compiles `src/entry-server.tsx`
  (`renderToString` + the data loaders) to `dist-ssr/` (deleted after use,
  never deployed).
- [`scripts/prerender.mjs`](scripts/prerender.mjs) imports that SSR bundle
  directly in Node, enumerates every route the same way Astro's
  `getStaticPaths()` used to (`/` plus one `/<slug>/` per block from
  `loadLayouts()`), renders each to an HTML string, and writes
  `dist/index.html` / `dist/<slug>/index.html` — the same directory +
  `index.html`-per-route shape the previous Astro build produced.

`npm run dev` reuses the same `src/entry-server.tsx` render functions via a
small SSR middleware in [`vite.config.ts`](vite.config.ts) (`server.
ssrLoadModule`), so the dev server shows real content (with HMR) rather than
an empty shell — it is not a plain client-side-only preview.

### Gallery index

The landing page (`src/pages/IndexPage.tsx`) renders one `LayoutCard`
(`src/components/LayoutCard.tsx`) per block returned by `loadLayouts()`, in
a responsive card grid. Each card shows:

- A thumbnail — the first entry in the block's `renders` map (per-layer
  PNGs from `klt render`, #60), or `public/placeholder-layout.svg` when
  `renders` is absent.
- The block's `name` and `description` (when present).
- Metric badges for `layer_count`, `cell_count`, `instance_count`, and
  `drc.status`/`drc.violation_count` — each omitted when its backing field
  is absent, never rendered as `null`.
- A status chip reflecting `status` (`ok` / `partial` / `no_artifacts`).

Cards link to `/<slug>/` (the per-block detail route).

`renders` values in `layout.json` are paths relative to the block's
`output/` directory (e.g. `"renders/1_0.png"`). Because the static build can
only serve assets under `site/public/`, a `predev`/`prebuild` step (`npm run
copy-renders`, `scripts/copy-renders.mjs` — unchanged by the Astro -> Vite
migration) stages `blocks/<slug>/output/renders/*.png` into
`site/public/blocks/<slug>/renders/` before every `dev`/`build` run. The
staged tree is git-ignored and regenerated each run; a fresh checkout with
no renders is a no-op.

### Layout data

The build-time loader (`src/data/loadLayouts.ts`) discovers block
directories under the repository's `blocks/` tree and reads each block's
`blocks/<slug>/output/layout.json`. Ported unchanged (behavior and tests)
from the pre-migration Astro site — this is the contract with the block
pipeline (#62) and must not change here.

The loader is resilient to missing data:

- **No `layout.json`** → a stub record with `status: "no_artifacts"`.
- **Unknown `schema_version`** → skipped with a warning (a stub is emitted),
  so the build still completes with the remaining blocks.
- **Valid `layout.json`** → parsed into a typed `Layout` (see
  `src/data/types.ts`).

Blocks are discovered as immediate subdirectories of `blocks/`, skipping
hidden / `_`-prefixed entries.

### Block detail pages

`src/pages/DetailPage.tsx` generates a static `/<slug>/` route for every
block `loadLayouts()` discovers, showing its renders, metrics,
name/description, and (once #62's public-repo gate sets `downloadable:
true`) a download link — `no_artifacts` blocks render a clear "not built"
state instead of a broken page. Like the pre-migration `[slug].astro`, this
page does not render the shared `Header`/`Footer` chrome (only the index
page does) — preserved as-is rather than "fixed" as part of a like-for-like
platform migration.

Render images (and, once downloadable, the source layout file) live outside
`site/` under `blocks/<slug>/output/...`; the static build cannot reference
files outside its project root, so the `predev`/`prebuild` npm hooks run
`scripts/copy-renders.mjs` first, which stages them into
`site/public/blocks/<slug>/...` (git-ignored, regenerated every run) so they
are served from `/blocks/<slug>/...`.

### Embedded GDS viewer (Renders section + Downloads)

Clicking any render thumbnail — or the Downloads section's "View in browser"
button — opens `src/components/layout/GdsViewer.tsx`, a full-screen overlay
that renders that block's **actual GDS**, in the browser, from
klayout-tools.org itself (issues #943/#1284). The entry points are gated on
the same condition as the raw download link (`downloadable === true &&
layout_file`), so a block with no staged layout file has no click affordance
at all.

Nothing external is involved: no hosted viewer service, no WASM blob, no
precomputed glTF/mesh artifact per block. The overlay lazily imports
`GdsCanvas.tsx`, which `fetch`es the file `copy-renders.mjs` already stages
at `/blocks/<slug>/<layout_file>` and draws it with `src/lib/gds/`:

- `parseGds.ts` — dependency-free GDSII stream reader (BOUNDARY, PATH, BOX,
  SREF, AREF, TEXT).
- `flattenGds.ts` — resolves the SREF/AREF hierarchy into flat per-layer
  shapes, bounded by explicit shape/depth caps.
- `viewTransform.ts` — fit / zoom-about-cursor / drag-pan math.
- `layerStyle.ts` + `layerStyles.generated.ts` — per-PDK layer colors and
  names, extracted from each open PDK's **own** KLayout `.lyp` file by
  `scripts/gen-gds-layer-styles.mjs`, so the in-browser view is styled the
  way KLayout styles the same block when the Python pipeline renders its
  per-layer PNGs. Regenerate after a PDK bump with
  `node scripts/gen-gds-layer-styles.mjs` (needs a local PDK install; the
  generated table is committed so site builds never depend on one).

The PDK family is inferred from the block's slug prefix (`inferPdkFamily()`
in `DetailPage.tsx`); an unrecognised prefix styles layers with a
deterministic fallback hue rather than another PDK's palette. Issue #1285
tracks carrying an explicit `pdk` field in `layout.json` instead of guessing.

`GdsCanvas` is loaded through `React.lazy()`, so it (parser, flattener, and
the ~27 KB of generated PDK tables) ships as its own chunk that a detail page
only downloads when a visitor actually opens the viewer — verified by
`dist/assets/GdsCanvas-*.js` being a separate chunk from the entry bundle.

### Inline workbench stream-size gate (issue #11073)

The same `GdsCanvas` is also mounted inline at the top of every detail page
(the "Live GDSII Workbench"). Because `GdsCanvas` fetches and parses its
stream on mount, the page gates that mount on stream size:
`loadLayouts.ts` measures `blocks/<slug>/output/<layout_file>` at build time
and records it as `Layout.layout_file_bytes` (a build-time addition like
`em_export_file`, not part of the `klt layout-metrics` contract). A stream at
or under `INLINE_WORKBENCH_AUTO_LOAD_MAX_BYTES` (2 MiB, exported from
`DetailPage.tsx`) loads on arrival; a larger stream, or one whose size is
unknown, renders a "Load <N> MiB stream" button and is not downloaded until
the visitor clicks it. The decision depends only on `layout`, so the
prerendered HTML and the hydrated client agree on it. The fullscreen viewer
entries and both download links are unaffected.

### Waveform viewer (Signals section)

When a block's `layout.json` has a `signals` field (see `LayoutSignals` in
`src/data/types.ts`), `DetailPage.tsx` renders a "Signals" section between
Metrics and Downloads, using `src/components/waveform/WaveformViewer.tsx`.
It supports zooming the time axis, placing a click cursor with a
nearest-sample readout, toggling per-node visibility, and selecting/
overlaying multiple PVT corners. Blocks with no `signals` field render
exactly as before (the section is omitted, not shown empty).

Per-corner waveform sample data is never inlined into `layout.json` — each
`signals.corners[]` entry references a `waveform` JSON artifact path
(relative to the block's `output/` directory, matching the same convention
`renders` values use), staged by `copy-renders.mjs` alongside renders and
fetched client-side by the viewer. This mirrors `klt sim`'s own
`artifacts.waveform` contract (`docs/cli/sim.md`) — see the field docs on
`Layout.signals` in `types.ts` for the full shape and its provisional
status pending issue #99 (the signals pipeline that will produce this data
for real).

### Schematic section (issue #1121)

When a block's `layout.json` sets a `schematic` field (see `LayoutSchematic`
in `src/data/types.ts`), `DetailPage.tsx` renders a "Schematic" section
above the Renders section — it is the explainer for the layer renders below
it, bridging "colored polygons" to "the circuit those polygons implement"
for a viewer who isn't an IC designer. Blocks with no `schematic` field
render exactly as before (the section is omitted, not shown empty) — the
same omit-absent convention as `renders`/`downloadable`/`signals`/
`spec_summary`.

**Staging convention**: an optional `blocks/<slug>/output/schematic.svg`
(the same `output/`-relative-path convention as `renders`/`layout_file`/
`signals.corners[].waveform` — see `blockAssetUrl()` in
`src/lib/blockAssets.ts`), referenced from `layout.json` as
`schematic.path`. `scripts/copy-renders.mjs` stages it into
`site/public/blocks/<slug>/...` alongside renders/downloads/signals,
served at `/blocks/<slug>/<schematic path>`. `layout.json`'s `schematic`
also carries a required `provenance` string, rendered as a caption line
under the diagram — either "source repo + commit" (for a diagram exported
from an external tool/repo) or "drawn from `<PDK>` netlist `<file>@<hash>`"
(for one hand-derived from a netlist/GDS), per the two documented formats.

**Theme rule**: a staged `schematic.svg` is loaded via a plain `<img>` tag,
so **`currentColor` in the SVG does NOT inherit the host page's text
color** — an `<img>`-loaded SVG renders as its own document, not inlined
into the page DOM, so page CSS custom properties/`currentColor` never reach
it. `prefers-color-scheme` is **not** a substitute: it tracks the visitor's
OS/browser setting, not this site's own theme, and this site is always dark
with no `prefers-color-scheme`/`color-scheme` switching of its own — a
diagram that keys its palette to that media query goes invisible for any
visitor whose OS is set to light (or has no preference), which is the
common case, not an edge case. Diagrams MUST therefore paint their own
**self-contained background `<rect>`** covering the full `viewBox`, rather
than relying on a single flat palette to clear contrast against whatever
backdrop the host happens to provide. This isn't a style preference: WCAG
AA text contrast (4.5:1) against both `#0b0e13` (this site) and white
(GitHub's raw SVG viewer) simultaneously requires a relative luminance
that is at once `>= 0.1944` and `<= 0.1833` — no color satisfies both, so
the best any single flat foreground color can achieve across both
backdrops is a 4.40:1 ceiling, under the AA text threshold. A
self-contained background rect removes the "clears both backdrops"
requirement entirely — once the diagram paints its own backdrop, contrast
is fixed and no longer depends on the host page, identically on this site,
in GitHub's raw viewer, or in any future embed. Diagrams MUST therefore use
a background `<rect>` plus a small self-contained palette (no media query,
no light/dark pairing) picked to clear WCAG AA against *that rect*: >= 4.5:1
for text, >= 3:1 for wires/bodies/other non-text strokes. See
`blocks/sky130_fd_sc_hd__inv_1/output/schematic.svg` for a worked example
(the seed diagram, an inverter's 2-transistor CMOS topology): a `#0b0e13`
background rect (this site's own night background, relative luminance
0.00432), `#8d97a5` label text (relative luminance 0.30513, 6.537:1 against
the rect — clears the 4.5:1 AA text threshold), and `#6b7280` wires/bodies/
dots (relative luminance 0.16719, 3.998:1 against the rect — clears the 3:1
AA non-text threshold). See that file's in-file comment for the full
convention and the computed contrast ratios.

### SPICE model decks (playground, phase A)

For the in-browser SPICE playground (Epic #90, issue #149 / parent #148), the
`predev`/`prebuild` hooks also run `scripts/stage-models.mjs` (after
`copy-renders.mjs`), which stages self-contained sky130 primitive-device model
decks — one per `tt`/`ss`/`ff` process corner — for the four sky130 gallery
standard cells, at `/blocks/<slug>/models/<corner>.spice`. Each deck is the
same device-corner text `scripts/gallery_signals.py`'s `_sky130_models_lib`
assembles for build-time `klt sim` runs (`nfet_01v8` + `pfet_01v8_hvt`), with
the corner files' relative `.include` of their `*.pm3.spice` binned models
resolved inline so each deck is one portable file a browser SPICE engine can
`fetch()` directly. A `models/checksums.json` publishes each deck's SHA-256
plus the SHA-256 of every `pdks/cell-netlists/` source file it was built from
(the `docs/cli/sim.md` `environment` hashing convention), and a `models/NOTICE`
carries the Apache-2.0 attribution for the SkyWater PDK model text. Source
lives in `pdks/cell-netlists/` (git-ignored, populated by
`scripts/fetch-cell-netlists.sh`); a fresh checkout with no fetched netlists is
a no-op. gf180mcu is out of scope for this phase — sky130 only.

### SPICE playground engine wrapper (phase B)

`src/lib/playground/` is the client-side SPICE engine wrapper (Epic #90, issue
#150 / parent #148) that the shipped playground UI (#151,
`src/components/playground/`'s `StimulusPlayground`) builds on. It wraps
[`eecircuit-engine`](https://www.npmjs.com/package/eecircuit-engine) — a
MIT-licensed WASM build of ngspice (BSD-3 core) recommended by the spike
(`docs/design/wasm-spice-playground-spike.md`) — with three concerns:

- **`netlist.ts`** (pure, no engine): turns editable stimulus parameters
  (`StimulusParams`: supply, pulse slew/timing, load cap, temperature, transient
  window) plus a phase-A vendored model deck into one self-contained SPICE deck
  via `{{name}}`-placeholder substitution (`assembleNetlist`). The default
  testbench is a transistor-level inverter built from the two vendored sky130
  primitives (`nfet_01v8` / `pfet_01v8_hvt`) — the same netlist the spike
  benchmarked. The model text is **spliced in from the checksummed phase-A deck**
  (`/blocks/<slug>/models/<corner>.spice`), never the engine's bundled model
  blobs. Being engine-free, the parameter → netlist substitution is fully
  unit-tested (`netlist.test.ts`).
- **`engine.ts`**: lazy-loads the ~19 MB (5.75 MB gzip) engine only via a dynamic
  `import("eecircuit-engine")` inside `loadSimulation()` — nothing imports it at
  page load (`DetailPage` does not reference it), so a visitor who never triggers
  the playground never fetches it. `loadSimulation()` memoizes the started
  instance so `sim.start()` (the one-time ~600 ms WASM init) runs **once per page
  visit**, reused across every re-run. `runPlayground()` orchestrates fetch →
  assemble → `setNetList` → `runSim` and returns the result in the site's shared
  `WaveformData` shape.

**Engine version pinning** (spike open question): `eecircuit-engine` is pinned to
an **exact** version in `package.json`, the single source of truth — the wrapper
exports no mirrored version constant, and `engine.test.ts` asserts the pin is
exact. `EMBEDDED_NGSPICE_VERSION` records the embedded ngspice version
(`ngspice-45.2`). Each run reports its version through `extractNgspiceVersion()`
from the result header, just as `klt sim` records the server-side engine in
`environment.engine_version`. `EMBEDDED_NGSPICE_BUILD` records the build
timestamp at pin time (`Sat Oct 24 23:49:49 UTC 2026`).

On the next engine bump, run `npm run playground-perf -- --json` from `site/`.
Use the timestamp after `, Build ` in the report's `ngspice` field to update
`EMBEDDED_NGSPICE_BUILD` and the date in this README. Copy the full `Command:`
line into the header example in `engine.ts` and `FAKE_HEADER` in `engine.test.ts`.

**Perf validation** (spike open question, "Real-browser perf validation"):
`npm run playground-perf` reproduces the spike's Node methodology (one cold
`start()`, then two `runSim()` calls on the same instance). Measured on this
build: `start()` ~580–630 ms, re-runs well under the ~1 s budget — matching the
spike's numbers. To validate in a **real browser tab** rather than Node, run the
equivalent `perfProbe()` (exported from `engine.ts`) from the Vite dev server's
DevTools console; the engine's Emscripten build targets `"web,worker"`, so a
future phase may move it to a dedicated Web Worker (a phase-C UX call) without a
rebuild.

### Bootstrap data

The `layout.json` schema is the contract emitted by `klt layout-metrics`
(issue #61, "Gallery: per-layout metrics extractor") — see
[`../docs/cli/layout-metrics.md`](../docs/cli/layout-metrics.md) and
`src/klayout_tools/layout_metrics.py` for the authoritative shape (the
always-present fields are `schema_version`, `generated_at`, `slug`, `name`,
`status`). The checked-in `blocks/` tree is bootstrapped against the [#4
test corpus](../tests/corpus/README.md):
[`../scripts/bootstrap-gallery-blocks.py`](../scripts/bootstrap-gallery-blocks.py)
runs `klt layers` / `klt cells` against each corpus GDS file and writes
`blocks/<slug>/output/layout.json` in that same shape. See
[`../blocks/README.md`](../blocks/README.md) for what is checked in and why
one block is intentionally left without a `layout.json` (to demonstrate the
`no_artifacts` path on the real placeholder page below).

### Tailwind + shadcn/ui

Dark-theme colors live as Tailwind v4 `@theme` tokens in `src/index.css`
(`--color-night`, `--color-panel`, `--color-orange`, `--color-cyan`, etc.) —
the same hex values the pre-migration Astro CSS custom properties used, so
the theme carries over pixel-for-pixel. `src/components/ui/` holds
shadcn/ui-style primitives (`badge.tsx`, `card.tsx`, `table.tsx`) built on
`class-variance-authority` + `tailwind-merge` (`src/lib/utils.ts`'s `cn`
helper); `components.json` documents the shadcn CLI configuration so a
future `npx shadcn add <component>` (e.g. for Phase 2's waveform viewer)
drops new components into `src/components/ui/` following the same pattern.

### Layout

```
site/
  README.md            # this file
  index.html            # Vite app-shell entry (dev CSR fallback + prerender template)
  package.json          # React/Vite/Tailwind/shadcn dependencies (isolated from repo root)
  package-lock.json     # pinned install for `npm ci` (CI, deploy-site.sh)
  .gitignore            # site-local ignores: dist/, node_modules/, staged public/blocks/
  vite.config.ts        # Vite config: React + Tailwind plugins, dev-time SSR middleware
  components.json       # shadcn/ui CLI configuration
  tsconfig.json / tsconfig.app.json / tsconfig.node.json
  dist/                  # build output (git-ignored, deploy target)
  scripts/
    ensure-cli-data.mjs  # predev/prebuild/precheck/pretest: generates src/data/cli.generated.json via uv if absent
    ensure-cli-data.test.mjs  # tests for the cli.generated.json bootstrap script
    copy-renders.mjs    # prebuild: stages blocks/*/output/... into public/blocks/
    stage-models.mjs    # prebuild: stages checksummed sky130 SPICE model decks (issue #149)
    stage-models.test.mjs  # tests for the model-deck staging script
    sky130-models.NOTICE.txt  # Apache-2.0 attribution staged alongside model decks
    playground-perf.mjs  # perf harness: reproduces the spike's engine timing (issue #150)
    gen-gds-layer-styles.mjs  # dev: regenerates src/lib/gds/layerStyles.generated.ts from PDK .lyp files
    prerender.mjs        # build: client + SSR Vite builds -> static dist/<route>/index.html
    html-template.mjs    # shared HTML injection helper (prerender.mjs + vite.config.ts's dev SSR)
  public/
    placeholder-layout.svg  # thumbnail fallback for no_artifacts/no-renders blocks
  src/
    entry-client.tsx     # browser hydration entry
    entry-server.tsx     # Node-only render entry (SSR build + dev middleware)
    App.tsx               # picks IndexPage vs DetailPage from injected route data
    index.css             # Tailwind import + dark-theme @theme tokens
    components/
      Header.tsx          # site header — GitHub repo link
      Footer.tsx           # site footer — build SHA, copyright, scope link
      LayoutCard.tsx        # one gallery card per block
      LayoutCard.test.tsx
      layout/               # embedded GDS viewer overlay (#943/#1284)
        GdsViewer.tsx         # full-screen overlay chrome; lazily loads the renderer
        GdsViewer.test.tsx
        GdsCanvas.tsx         # fetch + parse + canvas render, pan/zoom/layer toggles
        GdsCanvas.test.tsx
        index.ts               # public re-exports
      field/                # reusable 3D mesh + scalar/vector field viewer (#841)
        FieldViewer.tsx
        fieldMath.ts          # pure helpers (mesh bounds, field ranges) + tests
        types.ts / index.ts
      playground/
        StimulusPlayground.tsx      # interactive SPICE playground UI (#151)
        StimulusPlayground.test.tsx
        types.ts                     # playground UI prop/state shapes
        types.test.ts
        index.ts                     # public re-exports
      ui/
        badge.tsx           # shadcn/ui-style Badge primitive
        card.tsx             # shadcn/ui-style Card primitives
        table.tsx            # shadcn/ui-style Table primitives
      waveform/
        WaveformViewer.tsx    # interactive Signals-section viewer (#100)
        WaveformViewer.test.tsx
        waveformMath.ts        # pure zoom/cursor/format helpers
        waveformMath.test.ts
        types.ts                # WaveformData artifact shape (mirrors klt sim)
        index.ts                 # public re-exports
    data/
      types.ts             # Layout type (schema v1, mirrors klt layout-metrics)
      loadLayouts.ts        # build-time layout data loader
      loadLayouts.test.ts
      buildInfo.ts          # build-time git SHA lookup for the footer
      buildInfo.test.ts
    lib/
      utils.ts             # shadcn's `cn` class-merging helper
      blockAssets.ts        # block-relative asset URL helper (renders/signals)
      gds/                  # client-side GDSII reading + styling (#943/#1284)
        parseGds.ts           # GDSII stream -> structures/elements
        flattenGds.ts         # SREF/AREF hierarchy -> flat per-layer shapes
        viewTransform.ts      # fit / zoom-about-cursor / pan math
        layerStyle.ts         # (layer, datatype) -> PDK color + name, with fallback
        layerStyles.generated.ts  # GENERATED from PDK .lyp files (see scripts/)
        layerNames.ts         # PdkFamily + renders-map -> layer-name derivation
        gdsFixture.ts         # test-only GDSII writer used by the suites below
        *.test.ts              # incl. realBlocks.test.ts (KLayout-derived expectations)
      playground/           # client-side SPICE playground engine wrapper (#150)
        netlist.ts          # pure stimulus-params -> netlist assembly
        netlist.test.ts
        engine.ts            # lazy-load / cache / run eecircuit-engine (WASM ngspice)
        engine.test.ts
        index.ts             # public re-exports
    pages/
      IndexPage.tsx         # landing page (closed-loop vision statement) + gallery card grid
      DetailPage.tsx         # per-block detail page
      DetailPage.test.tsx
    setupTests.ts           # vitest global setup (@testing-library/jest-dom matchers)
```

### Scope

Issue #59 shipped the scaffold, the layout data loader, and a landing page
that folds in #11's closed-loop vision statement plus a placeholder block
list proving the loader end-to-end. The gallery index (#63) replaced that
placeholder list with the polished card grid described above. The per-block
detail page (#64) added renders, full metrics, name/description, and a
downloads section gated on #62. The deploy pipeline itself
(`scripts/deploy-site.sh` building this project and publishing `site/dist/`)
is #65. Issue #92 (Epic #90 Phase 1) replatformed all of the above from
Astro to Vite + React + Tailwind + shadcn/ui without changing URLs, content,
the data contract, or the deploy story — laying the groundwork for Epic
#90's interactive phases. Issue #100 (Epic #90 Phase 2) added the Signals
section and its waveform viewer — originally built against a hand-written
fixture; the signals pipeline (#99) has since merged and produces this data
for real from `klt sim` runs (see `blocks/README.md`'s "Signals (issue
#99)" section).
