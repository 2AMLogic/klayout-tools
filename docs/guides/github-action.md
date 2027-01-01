# `klt verify` — the reusable GitHub Action

`action.yml` at the repo root wraps `klt` for downstream block repos — a
composite GitHub Action that installs `klt`, runs a caller-configured list
of verbs against a caller-provided layout, and publishes the results the
way a human reviewer wants them: JSON artifacts, `klt render` PNG
artifacts, and a rendered [`klt report`](../cli/report.md) appended to
`$GITHUB_STEP_SUMMARY`. It is the CI distribution channel for `klt`:
any sky130/gf180mcu block repo can add a few lines of workflow YAML and get
DRC/metrics on every push, without hand-rolling an install + JSON-to-markdown
step (see issue #250's Tiny Tapeout `tt-gds-action` survey for the prior
art this mirrors).

## Why one `action.yml`, not a separate repo

The action lives at this repo's root (`action.yml`) rather than in a
separate `klayout-tools/klt-action` repository. Pinning a downstream
workflow to a tag of *this* repo (`uses: 2AMLogic/klayout-tools@v0.10.0`)
version-locks the action to the exact `klt` build it drives — there is no
second repository to keep in sync on every release, and the action's own
"install klt" step defaults to building from the exact source checkout the
action itself is pinned to (see "How klt gets installed" below). A separate
repo would only pay off if the action needed a release cadence independent
of the CLI's — it doesn't; they are the same artifact release-for-release.

## What it does

1. **Installs `klt`.** By default, from this action's own pinned source
   checkout (`github.action_path`) — so the action always runs the exact
   `klt` build it is version-locked to. Set `klt-version` to install a
   specific released version from PyPI instead.
2. **Optionally fetches a pinned PDK** (`fetch-pdk: true`) via this action's
   own `scripts/fetch-pdks.sh`, reusing that script's pinned-version +
   checksum-verified fetch as-is (no reimplementation) — see
   [`../../pdks/README.md`](../../pdks/README.md). Off by default: neither
   `drc` nor `precheck`'s built-in rule decks need it, and it's a
   multi-hundred-MB download (the action caches it via `actions/cache`
   keyed on the pinned lambdapdk version, so repeat runs are fast).
3. **Runs each requested verb** (`verbs`, comma-separated) against the local
   layout or a [verified public download](#verify-a-public-release-asset)
   — `klt drc <layout> --deck <deck> --format json`, etc. — exactly the
   invocation a local user would run. This action never reimplements verb
   logic; it only orchestrates the real CLI, so local and CI results can't
   diverge (the same design principle as Tiny Tapeout's `tt-gds-action`).
   For the `drc` verb alone, the optional `drc-*` inputs pass a PDK-native
   deck and its subprocess timeout through to `klt drc` — see "Large
   layouts" below.
4. **Renders a step summary.** The JSON outputs from any `drc`/`lvs`/
   `layout-metrics`-shaped verb are piped through
   `klt report --format github-summary` (issue #267) and appended to
   `$GITHUB_STEP_SUMMARY`, so every PR gets a reviewable violations/metrics
   table with zero local tooling.
5. **Uploads artifacts.** Every verb's raw JSON output (plus the rendered
   summary markdown) under one artifact (`json-artifact-name`, default
   `klt-json-outputs`); any `klt render` PNGs under another
   (`render-artifact-name`, default `klt-render`). The summary and both
   artifacts contain only files this run wrote. If a verb's report cannot be
   written, the run logs an error and counts the verb as failed. Files an
   earlier run left in `output-dir` are ignored.
6. **Fails clearly on findings.** The action's `status` output (and, unless
   `fail-on-findings: false`, the step's own exit code) reflects whether
   every requested verb ran clean — a DRC violation or a hard error is
   surfaced as a red step, not swallowed into a green one.
7. **Optionally publishes the render to a rolling release**
   (`publish-release-tag`, off by default) — the `render` verb's
   `overview.png` becomes the asset of one fixed-tag release in the caller's
   repo, replaced in place on every run, so a README can link a stable URL.
   See "Rolling release: a README-stable layout image" below.

## Inputs

| Input | Default | Description |
| ----- | ------- | ----------- |
| `layout` | *(empty)* | Local GDSII/OASIS path, absolute or relative to the checkout. Supply this or the pair below. |
| `layout-url` | *(empty)* | Public HTTP(S) layout URL. Requires `layout-sha256`. |
| `layout-sha256` | *(empty)* | SHA-256 of the uncompressed download, as 64 hex digits. Only for `layout-url`. |
| `block` | layout's directory | Block directory the `layout-metrics` verb operates on. An explicit value overrides discovery for both sources. |
| `verbs` | `drc,layout-metrics` | Comma-separated `klt` verbs to run: `drc`, `precheck`, `layers`, `cells`, `stats`, `render`, `layout-metrics`. |
| `deck` | `sky130` | Curated deck for DRC, precheck, and layout metrics (`sky130` or `gf180mcu`). Native-only DRC uses its deck file or PDK variant. |
| `drc-engine` | *(empty)* | `klt drc --engine` for the `drc` verb: `klayout` runs a PDK-native deck through the standalone KLayout application, `both` runs it beside the curated `deck`. Empty = the curated `deck`. See "Large layouts" below. |
| `drc-deck-file` | *(empty)* | `klt drc --deck-file`: an explicit KLayout DRC-DSL deck, overriding `drc-pdk`/`drc-pdk-root`. Empty = the CLI's own deck discovery. |
| `drc-pdk` | *(empty)* | `klt drc --pdk`: the PDK variant (e.g. `sky130A`) whose native deck the CLI resolves. |
| `drc-pdk-root` | *(empty)* | `klt drc --pdk-root`: the installed PDK root `drc-pdk` is resolved from, overriding `$PDK_ROOT`. |
| `drc-deck-vars` | *(empty)* | Extra deck globals for `drc`: one `NAME=VALUE` per nonempty line, each passed as its own `--deck-var`. |
| `drc-timeout-s` | *(empty)* | `klt drc --timeout-s`: wall-clock budget in seconds for the native DRC subprocess (`drc-engine: klayout`/`both`; never the curated deck). Empty = the CLI default, 300 s. |
| `fetch-pdk` | `false` | Fetch the pinned lambdapdk data set before running verbs. |
| `klt-version` | *(empty)* | Install a released PyPI version instead of this action's pinned source. |
| `python-version` | `3.12` | Python version to set up. |
| `output-dir` | `klt-action-output` | Where JSON outputs / renders are written, relative to the caller's workspace. |
| `json-artifact-name` | `klt-json-outputs` | Uploaded-artifact name for JSON outputs + the rendered summary. |
| `render-artifact-name` | `klt-render` | Uploaded-artifact name for `klt render` PNGs. |
| `fail-on-findings` | `true` | Fail the step when any verb reports findings or an error. Layout setup and verification failures always fail the step. |
| `render-labels` | `false` | Draw text labels in the `render` verb's images. Off by default: the action runs `klt render --no-labels --fit geometry`, so the overview shows the die rather than overprinted pad names, framed to the drawn geometry instead of the text anchors (#8729). `"true"` restores `klt render`'s own defaults (labels, whole-layout fit). A `klt-version` pin older than these flags renders with labels and a warning. |
| `publish-release-tag` | *(empty)* | Opt in to publishing `overview.png` as the `overview.png` asset of a rolling release with this tag (e.g. `layout-latest`), replaced in place on every run. Empty = off. |

Compare the GF180 eFuse die with
[labels on and whole-layout fit](images/gf180-efuse-otp-before.png) and with
[the action default of hidden labels and geometry fit](images/gf180-efuse-otp-after.png).

## Outputs

| Output | Description |
| ------ | ----------- |
| `status` | `"success"` if every requested verb ran clean, `"failure"` otherwise (regardless of `fail-on-findings`). |
| `summary-markdown-path` | Path to the rendered summary. Empty if layout setup or verification failed. |
| `lambdapdk-dir` | Absolute path to the fetched lambdapdk tree when `fetch-pdk: true` (empty otherwise). |

## Worked example — a downstream block repo

```yaml
# .github/workflows/klt.yml
name: klt checks
on: [push, pull_request]

jobs:
  klt:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v7

      - uses: 2AMLogic/klayout-tools@v0.10.0
        with:
          layout: layout/my_block.gds
          verbs: drc,layout-metrics,render
          deck: sky130
```

That's the whole workflow. Every push and PR now gets:

- A step summary with a DRC violation table (or "No violations found.") and
  a key-metrics table from `layout-metrics`.
- A `klt-json-outputs` artifact with the raw JSON for each verb (useful for
  a downstream tool, or for diffing metrics across commits).
- A `klt-render` artifact with per-layer PNGs from `klt render`.
- A red step (and therefore a red job/PR check) whenever a DRC violation is
  found or a verb errors — gate branch protection on this job the same way
  you would gate on a local `klt drc` invocation failing.

## Verify a public release asset

For a large layout stored outside Git, commit the URL and SHA-256 in the
workflow. No broker, checkout or download step is needed. Replace
`ACTION_RELEASE_SHA` with the full commit SHA of an Action release that
supports `layout-url`. Replace the example URL and digest with your own.

```yaml
name: Verify released layout
on: [push, pull_request]
jobs:
  verify:
    runs-on: ubuntu-latest
    steps:
      - uses: 2AMLogic/klayout-tools@ACTION_RELEASE_SHA
        with:
          layout-url: https://github.com/owner/chip/releases/download/v1.0/chip.gds.gz
          layout-sha256: "2c56401fc331ec0ad6b802e24d8c246edcea53a348c067eaed8af0ca5ee01d38"
          verbs: drc,layout-metrics,render
          deck: sky130
```

Take the digest from a trusted copy with `sha256sum chip.gds` before
compressing it, or copy the `sha256` field for the uncompressed file from
your [artifact manifest](../cli/artifact.md). The same pin works for
`chip.gds` and `chip.gds.gz`, including when the server gzips the response
again. A hash of the gzip container fails the check.
OASIS files such as `chip.oas.gz` work the same way.

Use a public, percent-encoded URL without credentials, a query string or
a fragment. The Action follows HTTP(S) redirects and records the original
URL and verified digest in the summary and any rolling release notes.
It stages the uncompressed file in a fresh temporary directory for all
file-based verbs. Leave `block` unset so `layout-metrics` reads that file too.

Supply exactly one source. Invalid inputs, HTTP errors, incomplete responses,
corrupt gzip data and digest mismatches stop the Action before any layout verb runs, even
with `fail-on-findings: false`. The Action skips the report, artifact
uploads and rolling release for that invocation.

## Rolling release: a README-stable layout image

Artifacts expire, and a README cannot link to one. A chip that changes
daily wants its *current* layout in the README, with a statement of which
commit the image shows and what DRC said. Set `publish-release-tag` and the
action publishes the `render` verb's `overview.png` as the `overview.png`
asset of a single release with that tag in the calling repo, replacing the
asset and rewriting the release notes on every run. For a release tagged
`layout-latest`, copy this section into the repository's root README.
Replace `<owner>`, `<repo>` and `layout/<chip>.gds` with your values.

```markdown
## Layout

Work in progress. The [layout release](https://github.com/<owner>/<repo>/releases/tag/layout-latest)
records the rendered commit, the layout digest and the DRC status.
To include a DRC result in the release notes, set `verbs: drc,render` in the publishing workflow.

![Latest layout overview](https://github.com/<owner>/<repo>/releases/download/layout-latest/overview.png)

[GDSII layout](layout/<chip>.gds)
```

The release notes are rewritten from what *this run* produced:

- the **commit** (`github.sha`, with the event name — on `pull_request` that
  is the merge commit), the **layout path or public URL**, and the layout's
  **SHA-256**. For a download, the commit identifies only the workflow run.
  For a local file, the publisher compares the digest with the ordinary
  Git blob or the object ID in a Git LFS pointer. It follows symlinks
  within the commit. The notes identify a changed layout and say when
  the committed content could not be verified.
- the **DRC verdict** read from `drc.json` — `clean`, `N violations`, or the
  raw `status` for anything else — followed in parentheses by the deck the
  report names, as in `**235 violations** (gf180mcu.drc)`. For the
  PDK-native deck the notes then name the **selection** beside the verdict:
  `decks=all,-cup` for the `decks` value passed in `drc-deck-vars`, or
  `PDK default selection` when the run passed none. A report without
  selection metadata ends at the deck name. Read the selection with the
  count: the same die gives 235, 3 and 3 violations under `decks=all`,
  `all,-cup` and `density` (#8727). The verdict is *not* read from the
  action's aggregate `status` output, which is `failure` whenever *any*
  verb failed, DRC clean or not. Without `drc` in `verbs` the notes say
  `not run`; a DRC run that produced no valid report says `failed to run` —
  never `clean`;
- **LVS: not run.** The action has no LVS input, so the notes never claim an
  LVS result.

What the caller has to provide:

- **`render` in `verbs`.** If setup fails and the verbs are skipped, the
  publisher skips the release. Otherwise the image is taken from this run's
  `render.json`, never from an `overview.png` that merely exists (a failed
  `klt render` leaves the previous run's PNG on disk). Without a fresh,
  valid render the step fails with a message rather than publishing
  nothing silently.
- **`permissions: contents: write`** on the job — `gh release` needs it.
  A fork's `pull_request` gets a read-only token, so there the step skips
  with a notice instead of failing; use this input on a `push`.
- **A `concurrency:` group** if runs can overlap. Concurrent runs are
  last-writer-wins; the group keeps the asset and the notes from one run
  landing together.

A violating run still publishes (the notes say `N violations`); the action
then fails afterwards through its normal "evaluate" step, exactly as with
the input off.

Replace `PUBLISHER_RELEASE_SHA` in this example with the full commit SHA of a
release that includes the `publish-release-tag` input.

```yaml
jobs:
  klt:
    runs-on: ubuntu-latest
    permissions:
      contents: write          # gh release create / upload / edit
    concurrency:
      group: layout-release    # one publisher at a time; last writer wins
    steps:
      - uses: actions/checkout@v7
      - uses: 2AMLogic/klayout-tools@PUBLISHER_RELEASE_SHA
        with:
          layout: layout/my_block.gds
          verbs: drc,render    # `render` is required for publishing
          publish-release-tag: layout-latest
```

## Large layouts: the PDK-native deck and its timeout

The curated deck checks every rule against the whole layout flattened, so
above roughly 50 k top-level placements it does not finish inside a CI job
([`docs/cli/drc.md` → "Large layouts"](../cli/drc.md#large-layouts)). `klt drc`
can instead run the PDK's own deck through the standalone KLayout
application (`--engine klayout`, hierarchical), bounded by a subprocess
timeout. The action forwards exactly those options for the `drc` verb:

| Input | Passed to `klt drc` as | Empty (default) |
| ----- | ---------------------- | --------------- |
| `drc-engine` | `--engine` (`klayout` or `both`) | the curated `deck` |
| `drc-deck-file` | `--deck-file` | no explicit deck; the CLI's own discovery |
| `drc-pdk` | `--pdk` | no PDK variant |
| `drc-pdk-root` | `--pdk-root` | the CLI's search order |
| `drc-deck-vars` | one `--deck-var` per nonempty `NAME=VALUE` line | no extra deck globals |
| `drc-timeout-s` | `--timeout-s` | the CLI default, 300 s |

An omitted input keeps its `klt` default, so with none set the `drc` verb
runs the curated `deck` exactly as before. The options go to `drc` alone —
`precheck` and `layout-metrics` always take `deck` — and the CLI does the
work: it resolves the deck, validates the variables and enforces the
timeout.

What the caller has to provide (the action installs none of it):

- **A standalone KLayout application** (`klayout`) on the runner's `PATH`.
  `pip install klayout-tools` ships only the `klayout` Python module, not
  the application. On `ubuntu-latest`, `sudo apt-get install -y klayout` is
  the simplest source; see [`docs/cli/drc.md` → "Pinning the KLayout
  application"](../cli/drc.md#pinning-the-klayout-application) for a pinned
  version.
- **A trusted deck or an installed PDK.** `drc-deck-file` runs the deck at
  that path as-is, so check out only a deck you trust. `drc-pdk` (plus
  `drc-pdk-root` when the install is not under `$PDK_ROOT`) resolves the
  variant's own deck from an install the workflow has already put on the
  runner. `fetch-pdk` is no substitute: it downloads lambdapdk data, which
  is not on that resolution path.
- **A job `timeout-minutes` with room after DRC** for the remaining verbs,
  the artifact uploads and the publisher. If a native-only run exceeds
  `drc-timeout-s`, the action continues with the later verbs and the
  publisher reports `DRC: failed to run`. With `drc-engine: both`, the
  cross-check report records the native failure and retains the curated
  result. The publisher uses the status in that report.
  A run that reaches the *job's* timeout instead cancels every remaining
  step, and nothing publishes.

**What a die-sized deck costs on a hosted runner** (measured 2026-12-06:
[hosted run 47625142219](https://github.com/2AMLogic/gf180-efuse-otp/actions/runs/47625142219),
[recorded inputs and timing](https://github.com/2AMLogic/klayout-tools/issues/8727#issuecomment-7454132255)).
An 18,466,594-byte GF180 die — `drc-engine: klayout`, `drc-pdk: gf180mcuC`,
and the deck variables `variant=gf180mcuC`, `decks=all`, `threads=1`,
`workers=2`, `run_mode=deep` — reported `# DRC Total Run time 197.136
seconds` on a GitHub-hosted `ubuntu-24.04` runner, against
`drc-timeout-s: "225"`. About 28 s were left, 12% of the cap. The job took
271 s in all, so setup, the render, the artifact uploads and publishing
added roughly 74 s beyond the deck. On December 2 the same selection had
taken 157.46 s for the producer and publisher steps together on another
host (#8727).

Size the two budgets from such a measurement, with more margin than 12%:

- **`drc-timeout-s`** bounds the deck alone. Leave comfortably more than
  12% over a measurement taken on a hosted runner: hosted runners vary, and
  this one needed at least a quarter longer for the deck alone than the
  other host needed for the deck and the publisher together. Measure again
  after a change to the deck, the PDK or the layout. A deck that overruns
  the budget leaves the notes saying `DRC: failed to run`.
- **`timeout-minutes`** bounds the whole job. Budget `drc-timeout-s`, not
  the deck's measured time, plus the setup, the remaining verbs such as
  `render`, the artifact uploads and the publisher — roughly 74 s in the
  run above. A job that reaches its timeout publishes nothing.

Replace `NATIVE_DRC_RELEASE_SHA` with the full commit SHA of a release that
includes the `drc-*` inputs.

```yaml
jobs:
  klt:
    runs-on: ubuntu-latest
    timeout-minutes: 30       # drc-timeout-s below, plus the render and publish
    permissions:
      contents: write
    concurrency:
      group: layout-release
    steps:
      - uses: actions/checkout@v7
      - name: Install the standalone KLayout application
        run: sudo apt-get install -y klayout
      - uses: 2AMLogic/klayout-tools@NATIVE_DRC_RELEASE_SHA
        with:
          layout: layout/my_block.gds
          verbs: drc,render
          deck: sky130
          publish-release-tag: layout-latest
          drc-engine: klayout
          # A deck the workflow trusts, here one kept in the checkout. With
          # the PDK installed on the runner, drc-pdk: sky130A (and
          # drc-pdk-root: when it is not under $PDK_ROOT) resolves the
          # PDK's own deck instead.
          drc-deck-file: drc/sky130A_mr.drc
          # sky130A_mr.drc defaults beol/feol/offgrid to false; beol=true
          # turns its metal rules on.
          drc-deck-vars: |
            beol=true
          drc-timeout-s: "900"
```

## Dogfooding

This repo's own `.github/workflows/ci.yml` runs an `action-smoke-test` job
that exercises `action.yml` (via `uses: ./`) against two fixtures on every
push and PR: a DRC-clean corpus cell (`tests/corpus/sky130/`, expecting
`status: success`) and a layout with seeded violations
(`examples/drc/example.gds`, expecting `status: failure` with the violation
surfaced in the step summary) — so a regression in the action breaks this
repo's own CI before it reaches a downstream consumer.
