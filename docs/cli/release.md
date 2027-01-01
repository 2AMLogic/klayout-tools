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
  has a release fails the publish step and leaves the release untouched; set
  `replace-existing: true` to replace its assets and notes.
- A block that does not pass T1 is published with GitHub's **pre-release**
  flag, and its notes open by saying so.
- The other inputs are the `pack` options below: `tag` (default: the pushed
  tag), `netlist`, `extract-reports`, `top`, `pdk`, `pdk-revision`,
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
| `render-overview.png` | Overview: dummy fill removed, in the `showcase` palette when `--render-pdk` is given. The image the notes show. |
| `render-full.png` | The full physical stream, every cell and datatype, in KLayout's default styles. |
| `render-no-fill.png` | The same with the dummy fill (`--fill-cells`, `--fill-datatypes`) removed. |
| `signoff-manifest.json` | The block's signoff manifest, byte for byte. |
| `signoff-report.json` | The `klt signoff --manifest --reproducible` report graded from it. |
| `drc.json`, `lvs.json` | The DRC and LVS reports T1 items 3 and 4 cite, byte for byte (`drc-2.json`, … for a second one; `.json.gz` kept). |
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
to the geometry. A block with no dummy fill gives the same image for the full
and no-fill views.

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
  the cited LVS report names, resolved in the checkout.
- `--extract-report <file>` — a `klt extract` report that wrote the netlist a
  cited LVS report compared. Needed when LVS ran on a pre-extracted
  `layout.netlist`, so the package can show that netlist came from this
  stream. Repeatable.
- `--top <cell>` — the top cell. Default: the stream's only top cell.
- `--pdk <name>`, `--pdk-revision <rev>` — the PDK identity to record.
  Default: the `provenance.pdk` `name` and `version` of the cited DRC report.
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
- `--tiers-doc <file>` — as [`klt signoff --tiers-doc`](signoff.md).

### Release or pre-release

A block that does not pass T1 **can still be packed**. The package is then a
pre-release: `release_status` is `"prerelease"` in the report and in
`provenance.json`, and the notes are titled *pre-release*, open with a
notice saying so and list every T1 item not met with its reason. A package
is a `"release"` only when both hold:

1. the signoff report grades the block at a tier (`tier` is not `null`), and
2. it was built from the commit it names: a git checkout with no uncommitted
   change to a tracked file, and every packaged input a tracked file.

### Same commit, same bytes

Packing the same commit twice — in different directories, on different
hosts — with the same options and tool versions gives the same bytes in
every file, the notes and `SHA256SUMS` included. No file records a path
outside the package, a time or a host: gzip headers carry no name or
timestamp, converted streams are written without timestamps, and the signoff
report is the `--reproducible` rendering, which records no comparison against
the packing host's decks.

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
(`--source-commit`); with `"declared"`, `dirty` and `untracked_inputs` are
`null`.

## `klt release check`

Give a package directory, or `--repo` with `--tag` for a published release.
**Supply the block and PDK you expect** with `--expect-block` and
`--expect-pdk`: they are the block name the manifest declares and the PDK
name `provenance.json` records, and a package for another block or PDK
fails. Both apply to a directory and to a published release.

A check reads what the files say about each other, not only `SHA256SUMS` —
a file replaced and its checksum recomputed is still caught. Each failure
has a `code`:

| `code` | The check fails when |
| --- | --- |
| `file_missing` | A required file, or a file `SHA256SUMS` lists, is absent. |
| `hash_mismatch` | A file does not hash to its `SHA256SUMS` entry. |
| `checksum_entry_missing` | A file in the package has no `SHA256SUMS` entry. |
| `checksums_invalid` | `SHA256SUMS` is not `<sha256>  <name>` lines. |
| `document_invalid`, `provenance_invalid` | A packaged JSON document cannot be read, or `provenance.json` is not a `klt.release.provenance/1` document. |
| `block_mismatch` | The block differs from `--expect-block`, or the provenance, signoff report and manifest name different blocks. |
| `pdk_mismatch` | The PDK differs from `--expect-pdk`, or is said to come from a DRC report that records another. |
| `layout_hash_mismatch` | The packaged source stream does not hash to the checked-stream digest the provenance records. A stream packaged gzip-compressed is decompressed first. |
| `layout_conversion_mismatch` | The two packaged streams do not hold the same geometry under the recorded top cell (the [`klt diff --flattened`](diff.md#flattened-mode---flattened) comparison). |
| `layout_evidence_mismatch` | A cited DRC or LVS report, the extract report behind an LVS report, or the item 2 attestation describes another stream. |
| `netlist_evidence_mismatch` | The packaged netlist is not the reference an LVS report compared (`environment.reference_sha256`). |
| `signoff_citation_mismatch` | A packaged report is not the one the signoff report graded: its input digest or status differs from the citation's. |
| `evidence_missing` | The signoff report cites a file that is not in the package. |
| `binding_unverifiable` | A link cannot be verified. See below. |
| `release_status_mismatch` | The provenance says `release` where the packaged signoff report and source support only `prerelease`, or the reverse. |
| `release_draft` | *(published)* The release is a draft. |
| `tag_unresolved`, `tag_commit_mismatch` | *(published)* The tag does not resolve to a commit, or resolves — through an annotated tag, if it is one — to a commit other than the provenance's. |
| `prerelease_flag_missing` | *(published)* The package is not a passing release but the GitHub release is not flagged as a pre-release. |

### How the stream is bound to the evidence

The packaged source stream's bytes are hashed again, and that digest — not
the one written in the provenance — is compared with the evidence:

- **DRC reports** and **LVS reports that hashed the layout**: the report's
  layout-role `provenance.input.content_hash` must be the stream's digest.
- **LVS reports that compared a pre-extracted netlist** hash that netlist
  instead (`provenance.input.role: "netlist"`). The link then runs through a
  packaged `klt extract` report whose `netlist_sha256` is that netlist and
  whose own layout digest is the stream's.
- **T1 item 2**, when met, must attest the stream: the attestation's single
  layout digest, or one of the individual `role: "stream"` members of its
  `provenance.input.paths` set — never the set's aggregate digest. These are
  the digests `klt signoff` itself reads.
- **The netlist** must be the reference each LVS report compared.

**An unverifiable binding fails.** `binding_unverifiable` covers an item
graded met on a command-backed citation (no file to package), a report that
records no layout digest, an extracted-netlist LVS report with no extract
report, an LVS report with no `environment.reference_sha256` or no packaged
netlist, and a met item 2 whose attestation names no stream.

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
the package is a passing release. What was created is read back and compared
with what was asked for; a difference is an error.

Nothing on the forge is changed, and `status` is `"refused"`, when:

| `reason` | |
| --- | --- |
| `package_check_failed` | The package fails `klt release check`; `failures` lists why. |
| `release_exists` | A release for the tag exists and `--replace-existing` was not given. `existing_assets` lists what is there. |
| `tag_commit_mismatch` | The tag already resolves to a commit other than the package's. |

With `--replace-existing`, an existing release's assets are made exactly the
package's (stale ones deleted) and its notes, title and flags rewritten.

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
| `1` | No package was written: an unreadable input, a manifest that cannot be graded, a layout that is not one GDSII or OASIS stream with the top cell asked for, an LVS reference that cannot be found, no source commit, a non-empty output directory. | The directory is not one, there is no release for the tag, or `gh` failed. | `gh` failed, or the published release is not what was asked for. |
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
| `pdk` | `{name, revision, source}`; `source` is `"declared"` (`--pdk`), `"drc_report"` or `null` when unknown. |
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
signoff report quotes them from the cited report's `coverage` block, and the
file table with each file's SHA-256.
