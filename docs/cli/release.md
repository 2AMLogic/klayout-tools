# `klt release`

Pack a block's tagged release from its committed files, check a package or
a published release, and publish a package as a GitHub release.

```
klt release pack --manifest <file> --layout <file> -o <dir> [options] [--format text|json]
klt release check <dir> [--expect-block <name>] [--expect-pdk <name>] [--format text|json]
klt release check --repo <owner/name> --tag <tag> [--expect-block <name>] [--expect-pdk <name>]
klt release publish <dir> --repo <owner/name> --tag <tag> [--replace-existing]
```

A block repo publishes one release per tag: the layout, the netlist, renders
and the signoff evidence, as the assets of a GitHub release whose notes say
what the block is and which T1 items it meets (issue #12407). `pack` builds
that set of files, `check` verifies it — on disk, or as published — and
`publish` creates the release. A block repo does not script any of this
itself: it calls the [reusable workflow](#publishing-from-a-block-repo).

```bash
klt release pack --manifest manifests/my-block.json \
    --layout layout/my_block.gds -o /tmp/my-block-v1.0.0
klt release check /tmp/my-block-v1.0.0 --expect-block my-block --expect-pdk gf180mcuD
klt release publish /tmp/my-block-v1.0.0 --repo my-org/my-block --tag v1.0.0
klt release check --repo my-org/my-block --tag v1.0.0 --expect-block my-block
```

## Publishing from a block repo

The workflow a block repo copies. It runs on a pushed tag and calls the
reusable workflow
[`.github/workflows/block-release.yml`](../../.github/workflows/block-release.yml),
which installs the pinned `klt`, runs `pack`, `check`, `publish` and the
published-copy `check` in that order, and uploads the package as a workflow
artifact:

```yaml
name: release
on:
  push:
    tags: ["v*"]
jobs:
  release:
    permissions:
      contents: write
    uses: 2AMLogic/klayout-tools/.github/workflows/block-release.yml@<full commit sha>
    with:
      klt-requirement: klayout-tools @ git+https://github.com/2AMLogic/klayout-tools@<full commit sha>
      manifest: manifests/my-block.json
      layout: layout/my_block.gds
      expect-block: my-block
      expect-pdk: gf180mcuD
```

- Pin both references to one commit of this repo (or, once a release carries
  `klt release`, a `v*` tag and `klayout-tools==X.Y.Z`), so the workflow and
  the `klt` it runs are the same build.
- `permissions: contents: write` is what lets the job create the release. The
  workflow runs only where a caller asks for it.
- **An existing release is never replaced by default.** A tag that already
  has a release fails the publish step and leaves the release untouched.
  Set `replace-existing: true` to replace its assets and notes. The workflow
  runs one job at a time for each repository and release tag.
- A block that does not pass T1 is published with GitHub's **pre-release**
  flag, and its notes open by saying so.
- The workflow uses the caller's tag by default. For a branch run,
  set the `tag` input explicitly. The workflow checks the tag before checkout
  and uses it for the asset links, publication and remote check.
- The other inputs include `netlist`, `extract-reports`, `top`, `pdk`, `pdk-revision`,
  `render-pdk`, `fill-cells`, `fill-datatypes` (the three lists are
  space-separated), `lfs` for a layout in Git LFS, `publish: false` to pack
  and check without publishing, and `python-version`.

The `klt verify` action's opt-in `publish-release-tag` is a different thing
and is unchanged: it keeps one rolling `overview.png` fresh on a fixed tag
(see the [action guide](../guides/github-action.md#rolling-release-a-readme-stable-layout-image)).
A tagged release is a fixed, versioned package.

## The package

`pack` writes one flat directory; each file becomes a release asset.

| File | What it is |
| --- | --- |
| `layout.gds.gz` | The layout as gzip-compressed GDSII. |
| `layout.oas` | The layout as OASIS. |
| `netlist<.ext>` | The netlist the LVS reports compared the layout against. Present when the block cites an LVS report or `--netlist` is given. |
| `render-overview.png` | The overview in the notes, with any selected fill excluded. Uses the `showcase` palette when given `--render-pdk`. |
| `render-full.png` | The full physical stream, every cell and datatype, in KLayout's default styles. |
| `render-no-fill.png` | The full view with any cells and datatypes selected by `--fill-cells` and `--fill-datatypes` excluded. |
| `signoff-manifest.json` | The block's signoff manifest, byte for byte. |
| `signoff-report.json` | The `klt signoff --manifest --reproducible` grade with portable diagnostic paths, a portable name for any alternate checklist and the resolved DRC and LVS parts of unmet item 11 groups. |
| `drc.json`, `lvs.json` | Every DRC and LVS report T1 items 3, 4 and 11 were graded from, byte for byte: each member of a list, and a report whose check failed (`drc-2.json`, … after the first; `.json.gz` kept). A report two items share is packaged once. |
| `layout-attestation.json` | The evidence T1 item 2 cites, when it cites a file. |
| `extract.json` | A `klt extract` report given with `--extract-report`. |
| `provenance.json` | Block, PDK and revision, source commit, tool versions, the layout hash, and what each file is. See [Provenance](#provenance). |
| `RELEASE_NOTES.md` | The release notes. See [Release notes](#release-notes). |
| `SHA256SUMS` | The SHA-256 of every other file, in `sha256sum` format. |

**One stream, two encodings.** One of the two layout files carries the
*source* bytes — the stream the cited checks ran on — and the other is a
conversion `klt` wrote from it. Plain GDSII is gzip-compressed into
`layout.gds.gz` (decompressing it gives the source bytes back); a
gzip-compressed GDSII input is copied as it is; an OASIS input is copied to
`layout.oas` and `layout.gds.gz` is the conversion. `provenance.json` records
which is which, so a converted file's digest is never read as the checked
stream's.

**The renders** are `klt render`'s, with labels hidden and the frame fitted
to the geometry. The notes say when no fill selectors were supplied or when
the filtered and full images are identical. A selector can match nothing or
have no visible effect at the chosen resolution.

## `klt release pack`

Run it from the directory `klt signoff --manifest` is run from (normally the
repo root): the manifest's evidence paths resolve against the working
directory.

- `--manifest <file>` — **required.** The block's signoff manifest.
- `--layout <file>` — **required.** The checked layout: GDSII, gzip-compressed
  GDSII or OASIS.
- `-o`/`--output <dir>` — **required.** The package directory. It must be new
  or empty, so a package never mixes two runs.
- `--netlist <file>` — the LVS reference netlist. Default: the `reference`
  the first cited LVS report names (at the citation's `pointer`, if it has
  one), resolved in the checkout.
- `--extract-report <file>` — a `klt extract` report that wrote the netlist a
  cited LVS report compared. Needed when LVS ran on a pre-extracted
  `layout.netlist`, so the package can show that netlist came from this
  stream. Repeatable.
- `--top <cell>` — the top cell. Default: the stream's only top cell.
- `--pdk <name>`, `--pdk-revision <rev>` — supply any PDK fields missing
  from the packaged DRC reports. Each report's `provenance.pdk.name` and
  `provenance.pdk.version` must agree with the other reports and any
  supplied values. A conflict stops packing before any files are written.
- `--render-pdk sky130|gf180mcu|ihp-sg13g2` — style the overview with
  [`klt render --preset showcase --pdk`](render.md).
- `--fill-cells <glob>`, `--fill-datatypes <n>` — the dummy fill, as
  [`klt render --exclude-cells` / `--exclude-datatypes`](render.md). Repeatable.
- `--width`, `--height` — render size in pixels (default 2048 each).
- `--asset-base-url <url>` — prefix for the overview image in the notes, e.g.
  `https://github.com/OWNER/REPO/releases/download/TAG`, so the image shows
  in the release body. Without it the link is relative to the package.
- `--source-commit <sha>` — the commit the files come from, for a tree that
  is not a git checkout. Such a package is always a pre-release.
- `--repo-root <dir>` — the block checkout. Default: the git work tree
  holding `--manifest`.
- `--tiers-doc <file>` — select an alternate checklist as in
  [`klt signoff`](signoff.md). This takes precedence over `KLT_TIERS_DOC`.
  The notes name the alternate document. The packaged report keeps its
  content hash and records `source_doc` as a path starting with `./` inside
  the checkout, or just the file name for an external document.

### Release or pre-release

A block that does not pass T1 **can still be packed**. The package is then a
pre-release: `release_status` is `"prerelease"` in the report and in
`provenance.json`, and the notes are titled *pre-release*, open with a
notice saying so and list every T1 item not met with its reason. A package
is a `"release"` only when all three hold:

1. The signoff report grades the block at a tier on the build's full T1
   checklist. The number of distinct T1 rows (one per item and partition)
   must match both `t1_item_count` and `build_t1_item_count`. A shorter
   checklist can earn a tier from `klt signoff` but supports only a
   pre-release. A missing or unknown build count also limits the package
   to a pre-release.
2. The checkout has no uncommitted changes to tracked files. The named
   commit supplies the manifest, layout, extract reports, netlist, alternate
   checklist and every file the grader opened for the block. This includes
   the characterization report for item 8 and the spec an ERC report names.
   An external PDK installation under `PDK_ROOT` is excluded.
   `pack` compares each path and its raw bytes with the commit tree even
   when the index marks it `skip-worktree` or `assume-unchanged`. A path
   through a symbolic link or bytes transformed by a checkout filter
   (including an expanded LFS pointer) support only a pre-release.
3. No T1 row rests on a command (`{"command": [...]}` evidence). Nothing
   shows which files a command read, so its result cannot be tied to the
   commit. Commit the report the command writes and cite that file.

Every T1 row must be `met` or, for item 6, `not_applicable`. The notes
list the latter separately. These rows count toward T1 completion and are
excluded from both `t1_met_count` and `unmet_items`. A `met_by_composition`
row remains in `unmet_items`.

### Private coverage names

`pack` refuses a manifest that sets
[`redact_coverage_names`](signoff.md), including a malformed value, which
`klt signoff` also treats as set. The signoff report would hide the names,
but the DRC report the package must carry lists them. Nothing is written.
`check` fails such a package with `evidence_private`, so `publish` refuses
it too.

### Same commit, same bytes

Packing the same commit with identical inputs, options and tool versions
gives the same bytes in every file, including the notes and `SHA256SUMS`.
The gzip headers `pack` writes carry no file name or timestamp. Converted
streams omit timestamps, and the `--reproducible` signoff report omits
comparisons against the packing host's decks. For an unreadable file,
`pack` records the diagnostic path relative to the grading directory
and writes `.` for the diagnostic working directory. Use repo-relative paths in
the manifest and evidence reports. The package preserves those files
byte for byte, including any paths they already contain.

Everything is read before anything is written. If `HEAD` moves, or a file
`pack` used changes before it has finished reading, it exits `1` and writes
nothing. Run it again.

### Pack report

```json
{
  "schema_version": 1,
  "status": "packed",
  "release_status": "prerelease",
  "block": "my-block",
  "kind": "analog",
  "pdk": {"name": "gf180mcuD", "revision": "open_pdks f6eeac7", "source": "drc_report"},
  "output_dir": "/tmp/my-block-v1.0.0",
  "source": {"commit": "<sha>", "origin": "git", "dirty": false, "untracked_inputs": []},
  "layout_content_hash": "sha256:<hex>",
  "top_cell": "my_block",
  "tier": null,
  "t1_met_count": 8,
  "t1_item_count": 11,
  "unmet_items": [{"id": 6, "title": "...", "partition": null, "reason": "no_evidence"}],
  "files": [{"file": "layout.gds.gz", "role": "layout_gds", "sha256": "<hex>"}],
  "check": {"status": "pass", "failures": []}
}
```

`schema_version` is `1`. `check` is [`klt release check`](#klt-release-check)
run on the directory just written, so a package that would not verify is
known before it is published. `source.origin` is `"git"` or `"declared"`
(`--source-commit`). With `"declared"`, `dirty` and `untracked_inputs` are
`null`. For a checkout, `untracked_inputs` uses repo-relative paths for
files inside the checkout and only the file name for external inputs.

## `klt release check`

Give a package directory, or `--repo` with `--tag` for a published release.
**Supply the block and PDK you expect** with `--expect-block` and
`--expect-pdk`: they are the block name the manifest declares and the PDK
name `provenance.json` records, and a package for another block or PDK
fails. Both apply to a directory and to a published release.

The checks below compare the streams, evidence and release status even
when someone recomputes `SHA256SUMS`. The notes and renders are checked
by checksum. Each failure has a `code`.

| `code` | The check fails when |
| --- | --- |
| `file_missing` | A required file, or a file `SHA256SUMS` lists, is absent. |
| `hash_mismatch` | A file does not hash to its `SHA256SUMS` entry. |
| `checksum_entry_missing` | A file in the package has no `SHA256SUMS` entry. |
| `checksums_invalid` | `SHA256SUMS` is not `<sha256>  <name>` lines. |
| `document_invalid`, `provenance_invalid` | A packaged JSON document cannot be read; the signoff report has no T1 checklist, a row's `reason` is not text, or its rows contradict its tier, its counts or the provenance's summary of it; or the provenance lacks the expected schema or a full source commit, or has a missing or mistyped field. |
| `inventory_mismatch` | The provenance's `files[]`, `evidence[]` and `netlist` do not account for what is in the package, or it packages a report the signoff report does not cite. |
| `block_mismatch` | The block differs from `--expect-block`, or the provenance, signoff report and manifest name different blocks. |
| `pdk_mismatch` | The PDK differs from `--expect-pdk`, or its name, revision or source conflicts with any packaged DRC report. |
| `layout_hash_mismatch` | The packaged source stream does not hash to the checked-stream digest the provenance records. A stream packaged gzip-compressed is decompressed first. |
| `layout_format_mismatch` | `layout.gds.gz` is not gzip-compressed GDSII, or `layout.oas` is not OASIS. |
| `layout_conversion_mismatch` | The streams differ in top cell names or in geometry under any top cell or the selected cell. Each cell is compared separately with [`klt diff --flattened`](diff.md#flattened-mode---flattened). |
| `layout_evidence_mismatch` | A packaged DRC or LVS report, either engine of a two-engine DRC report, an extract report, or the item 2 attestation describes another stream. |
| `netlist_evidence_mismatch` | The packaged netlist is not the reference an LVS report compared (`environment.reference_sha256`), or not the one the provenance records. |
| `signoff_citation_mismatch` | A met row's manifest pin disagrees with its citation, or the packaged report contradicts the graded input digest, status, deck, coverage disclosure or LVS reference. Also covers a met row whose LVS report fails the signoff rule, or an LVS report whose `environment.layout_sha256` and `provenance.input.content_hash` differ. |
| `evidence_missing` | A file required by the bindings below is missing or unreadable. |
| `evidence_private` | The manifest or the signoff report redacts coverage names. See [Private coverage names](#private-coverage-names). |
| `binding_unverifiable` | A link cannot be verified. See below. |
| `release_status_mismatch` | The provenance says `release` where the packaged signoff report, its evidence and the source support only `prerelease`, or the reverse. |
| `release_draft` | *(published)* The release is a draft. |
| `tag_unresolved`, `tag_commit_mismatch` | *(published)* The tag does not resolve to a commit, or resolves — through an annotated tag, if it is one — to a commit other than the provenance's. |
| `prerelease_flag_missing` | *(published)* The package is not a passing release but the GitHub release is not flagged as a pre-release. |

### How the stream is bound to the evidence

The checker hashes the packaged source stream again and compares that digest
with every DRC and LVS report cited for T1 items 3, 4 and 11 (power
delivery). This includes each member of a list in any order, failed checks
and reports with stale manifest pins. Other kinds of report, such as the
ERC report of item 11, count as grading inputs for Git tracking and are
outside this stream comparison. A report can record a failing verdict.
Evidence for another stream fails `check` even on a pre-release.
Evidence the signoff could not read as a report of the item's kind
(`unreadable_evidence`, `wrong_kind`, …) is not packaged or checked.

The checker compares each met row's manifest `content_hash` with the
graded citation at the same file or command and JSON pointer. It reads
the recorded deck digests and DRC coverage directly from the packaged
reports, including both sides of a cross-check. It runs no manifest
commands and needs no installed copy of the cited deck.

For an unmet item 11, `detail.cited_evidence.parts` preserves the resolved
physical reports even if a single group failed or another part could
not be read. Each distinct LVS comparison needs its own link to the
packaged stream.

- **DRC reports** and **LVS reports that hashed the layout**: the report's
  layout-role `provenance.input.content_hash` must be the stream's digest.
  In a two-engine DRC report (`klt drc --engine both`) that holds for each
  engine's own report.
- **LVS reports that compared a pre-extracted netlist** hash that netlist
  instead (`provenance.input.role: "netlist"`). The link then runs through a
  packaged `klt extract` report whose `netlist_sha256` is the digest the
  signoff report graded and whose own layout digest is the stream's. Every
  packaged extract report must describe the stream, linked or not.
- **T1 item 2**, when met, must attest the stream: the attestation's single
  layout digest, or one of the individual `role: "stream"` members of its
  `provenance.input.paths` set — never the set's aggregate digest. These are
  the digests `klt signoff` itself reads. Its `status` must be the one the
  signoff report quotes.
- **The netlist** must be the reference each LVS report compared, and all of
  it. A package holds one netlist file, so a reference that reads others
  (`.include`, or a composite reference's Verilog sources) fails: its digest
  covers only the top-level file. Run `klt lvs` on a netlist with its
  includes expanded.

**An unverifiable binding fails.** `binding_unverifiable` covers an item
graded on a command-backed citation (no file to package), a report that
records no layout digest, an extracted-netlist LVS report with no extract
report, an LVS report with no `environment.reference_sha256`, no packaged
netlist or a netlist with includes, and a met item 2 whose attestation names
no stream, and a met item 11 that cites no LVS report. The signoff report must include items 2, 3 and 4 for each
partition, whatever its tier.

A release holds **one stream and one netlist**. A block whose items 3 and 4
cite a list of per-cell reports on other streams fails `check`, although
`klt signoff` accepts such a list.

### A published release

`klt release check --repo OWNER/NAME --tag TAG` uses the `gh` CLI (so
authentication is `gh`'s: `GH_TOKEN` in CI). It downloads the release's
assets into a scratch directory, runs the checks above on them, and adds the
three only the forge can answer: the release is not a draft, the tag
resolves to the provenance commit, and a package that is not a passing
release carries the pre-release flag. A tag with no release, or a failed
`gh` call, is an error (exit `1`) whose message quotes `gh`'s own.

### Check report

```json
{
  "schema_version": 1,
  "status": "fail",
  "package": "my-org/my-block@v1.0.0",
  "block": "my-block",
  "pdk": {"name": "gf180mcuD", "revision": "open_pdks f6eeac7", "source": "drc_report"},
  "release_status": "prerelease",
  "source_commit": "<sha>",
  "layout_content_hash": "sha256:<hex>",
  "verified_file_count": 12,
  "failure_count": 1,
  "failures": [
    {"code": "tag_commit_mismatch", "message": "...", "file": null}
  ],
  "remote": {
    "repo": "my-org/my-block", "tag": "v1.0.0", "url": "https://...",
    "draft": false, "prerelease": true, "tag_commit": "<sha>",
    "assets": ["RELEASE_NOTES.md", "..."], "gh_version": "2.63.0"
  }
}
```

`status` is `"pass"` or `"fail"`. `package` is the directory, or
`OWNER/NAME@TAG`. `remote` is `null` for a directory. `failures[].file` is
the package file a failure is about, or `null`. `remote.gh_version` is what
`gh --version` printed, `null` when it could not be parsed.

## `klt release publish`

Creates the GitHub release for `--tag` in `--repo` with `gh`: every packaged
file as an asset, `RELEASE_NOTES.md` as the body, the tag created at the
provenance commit if it does not exist, and the pre-release flag set unless
the package is a passing release. `publish` copies the package once, then
checks and uploads that copy, so editing the directory meanwhile has no
effect. What was created is read back and compared with what was asked for,
including the bytes of every asset; a difference is an error.

Nothing on the forge is changed, and `status` is `"refused"`, when:

| `reason` | |
| --- | --- |
| `package_check_failed` | The package fails `klt release check`; `failures` lists why. |
| `release_exists` | A release for the tag exists and `--replace-existing` was not given. `existing_assets` lists what is there. |
| `tag_commit_mismatch` | The tag already resolves to a commit other than the package's. |
| `tag_unresolved` | The tag already exists but does not lead to a commit, so it cannot be compared with the package's. |

After those checks, `publish` creates a temporary Git ref at
`refs/klt-release-locks/<SHA-256 of the tag name>` pointing at the source
commit. Only one publisher can create the ref. A second writer exits `1`
before modifying the release. This also protects CLI runs outside the
workflow. The publisher deletes its ref on success or failure. If the
process is killed or cleanup fails, the next attempt reports the lock
path. Confirm that the writer has stopped before removing a leftover ref.

With `--replace-existing`, the release becomes a draft pre-release before
the first asset changes. The publisher removes stale assets, uploads the
new ones and verifies the draft bytes before publishing again with the new
notes, title and flags. If a step fails in between, the release stays a draft
and the command exits `1`. Running it again finishes the replacement.
Publishing a draft without a tag uses the package's source commit as the
target. After creation or replacement, `publish` checks the public notes,
flags and tag commit, then downloads the public assets and compares every
file with the checked copy before releasing the lock.

```json
{
  "schema_version": 1,
  "status": "published",
  "reason": null,
  "repo": "my-org/my-block",
  "tag": "v1.0.0",
  "block": "my-block",
  "release_status": "prerelease",
  "source_commit": "<sha>",
  "gh_version": "2.63.0",
  "prerelease": true,
  "replaced": false,
  "url": "https://...",
  "assets": ["RELEASE_NOTES.md", "..."]
}
```

A refusal carries `reason`, `message`, `existing_assets` and `failures` in
place of `prerelease`, `replaced`, `url` and `assets`.

## Exit codes

| Code | `pack` | `check` | `publish` |
| --- | --- | --- | --- |
| `0` | The package was written and passes its own check — release or pre-release. | The package passes. | The release was published. |
| `1` | No package was written: an unreadable input, a manifest that cannot be graded, a layout that is not one GDSII or OASIS stream with the top cell asked for, an LVS reference that cannot be found, no source commit, a manifest that redacts coverage names, a checkout or input that changed meanwhile, a non-empty output directory. | The directory is not one, there is no release for the tag, or `gh` failed. | `gh` failed, or the published release is not what was asked for. |
| `2` | Usage error. | Usage error, including a directory together with `--repo`/`--tag`, or neither. | Usage error. |
| `3` | The package was written but fails its own check (`check.status: "fail"`). | The package fails (`status: "fail"`). | Refused (`status: "refused"`). |

As for every verb, `3` means a report is on stdout; `1` and `2` mean there
is none and the [error envelope](../json-contract.md#error-shape) is on
stderr.

## Provenance

`provenance.json` (`"schema": "klt.release.provenance/1"`):

| Field | |
| --- | --- |
| `block`, `kind` | As the signoff manifest declares them. |
| `pdk` | `{name, revision, source}` with `source` set to `"declared"` if either PDK option was supplied, `"drc_report"` for fields taken solely from DRC, or `null` when unknown. |
| `source` | `{commit, origin, dirty, untracked_inputs}` — see [Release or pre-release](#release-or-pre-release). |
| `tools` | `{klt_version, klt_git_commit, klayout_version}`. |
| `release_status` | `"release"` or `"prerelease"`. |
| `signoff` | `{tier, t1_met_count, t1_item_count}` of the packaged report. |
| `layout` | `top_cell`; `source` — `{file, format, packaged_encoding, content_hash}`, where `content_hash` is the checked stream's digest and `packaged_encoding` is `"gzip"` or `"identity"`; `conversions[]` — `{file, format, from, writer}`. |
| `netlist` | `{file, content_hash}` or `null`. |
| `renders[]` | `{view, file, width, height, preset, pdk, exclude_cells, exclude_datatypes}`. |
| `evidence[]` | `{role, file}`, with `item` and `cited_as` (the path the signoff report cites) for a cited file. |
| `files[]` | `{file, role}` for every file but the notes and `SHA256SUMS`. |

## Release notes

`RELEASE_NOTES.md` is generated from the package's own documents and nothing
else: what the block is (block, PDK and revision, top cell, source commit,
layout digest, tool versions), the overview image, the T1 items met and not
met with each unmet item's reason, the DRC coverage gaps exactly as the
signoff report quotes them from each cited report's `coverage` block (with
each report's status, a failed one included, and separately for each engine
of a two-engine report), and the file table with each
file's SHA-256.
