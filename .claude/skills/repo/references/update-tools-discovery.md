# `/repo:update-tools` Reference — Discovery (step 1)

Moved verbatim from `commands/repo/update-tools.md` (step 1). Read this before running step 1 of the command. The metadata sweep and the linked-receipt probe stay inline in the command; the mirror dedup rule and the C5/C6 contract pointer are restated there in short form.

`-maxdepth 4` reaches every known tool root (`.loom/`, `.anvil/`, `.kct/` at
depth 2, and the two-levels-deeper `.claude/skills/*/` at depth 4) and any
future tool that follows the same shallow layout, without needing a doc edit
when one is added.

**Deduplicate `.agents/skills/<tool>/` mirrors — one install, one row.** The
sweep also returns `.agents/skills/<tool>/install-metadata.json` wherever a
dual-surface install (Repo Skills, squad) mirrors its receipt into `.agents/`.
Both files describe the *same* install: per the contract, `.agents/` carries a
second C5 copy from the same emitter and deliberately **no** C6
`.install-local.json` sidecar. So:

- Both `.claude/skills/<tool>/install-metadata.json` and
  `.agents/skills/<tool>/install-metadata.json` present → evaluate the
  `.claude/` copy as primary and report the tool once; ignore the `.agents/`
  mirror.
- Only `.agents/skills/<tool>/install-metadata.json` present (an
  Antigravity/Codex-only install) → treat it as the C5 mirror it is. Read
  `version` and `commit` from it, and **never** emit the repo#96 `sidecar
  missing — re-run installer?` row for it. The sidecar is absent by design.
  Apply any tool-specific target rule below, including the squad rule, then
  use the GitHub check in step 2 when a target is known.

Key names vary by tool (`version` vs `loom_version` / `anvil_version` /
`kct_version`, `source` vs `loom_source` / `anvil_source`) — read whichever
variant is present. Each file gives: installed version, installed commit,
install date, and (for the "prefer local source clone" fast path) the path of
the local source clone it was installed from — **except kicad-tools**, whose
shape differs; see below.

**The metadata layout and the source-resolution order are normative in the
[tool-package installer contract][contract]** — requirements **C5** (tracked
metadata: `version`, `commit`, `layout_version`, never a path or timestamp) and
**C6** (the gitignored `.install-local.json` sidecar, and the sidecar → legacy
inline → unknown resolution order, including the repo#96 "sidecar deleted by a
pull" signature and the exact suggestion to append). Read C6 before implementing
this step; do not re-derive the rules from what a given tool happens to do.

When running from a linked worktree (which never has the gitignored sidecar),
also check the primary checkout's sidecar — `git rev-parse --git-common-dir`
locates it — before treating the source as unknown.

Two things are *this command's* behavior rather than the contract's, so they
stay here: an unresolved source means **skip to the GitHub check in step 2**
(not an error), and the repo#96 signature gets its own distinct report row —
see step 3.

[contract]: https://github.com/2AMLogic/repo/blob/main/INSTALLER-CONTRACT.md

**kicad-tools does not conform to C5/C6 — resolve its shape directly instead
of via the sidecar ladder.** `.kct/install-metadata.json` carries `kct_version`
/ `kct_commit` (not `version` / `commit`), and it never writes a sidecar: it
always records `source_mode` (`"path"` or `"git"`) and `source_ref` inline in
the tracked file.

- `source_mode: "path"` — `source_ref` **is** the local source clone path; use
  it directly as `<source>` in step 2, no sidecar lookup needed.
- `source_mode: "git"` (kicad-tools' default) — there is no local clone at all;
  `source_ref` is a `<git-url>@<tag-or-rev>` string, not a path. This is the
  normal/default install shape, not a degraded case — treat it exactly like
  "source unknown" above and skip straight to the GitHub check in step 2. Never
  report it as a missing/broken source repo.

**Loom.** Look for a local clone in C6 order: read the single path in
`.loom/loom-source-path`, then try the legacy inline source, then the primary
checkout's `.loom/loom-source-path` in a linked worktree. Skip missing paths
and use the first usable clone for step 2. Keep track of any sidecar whose
recorded directory is missing for the report in step 3.

If these lookups yield no clone, read `loom_source_remote` from the tracked
`.loom/install-metadata.json`. Parse the GitHub remote (for example,
`https://github.com/<owner>/<repo>.git` or `git@github.com:<owner>/<repo>`).
Require the host to be `github.com` and the path to be a valid `owner/repo`
after stripping an optional trailing `.git`. Verify the
candidate with `gh api repos/<owner>/<repo> --jq .full_name`. Use the
returned `owner/repo` for step 2's GitHub version-file lookup and for
`/repo:followups` routing. If the field is absent, the URL is invalid or
non-GitHub, or verification fails to return a valid slug, leave the target
`UNKNOWN`. Commit drift stays unknown without a clone.

Known family members: Loom (`.loom/`), Anvil (`.anvil/`), Repo Skills
(`.claude/skills/repo/`), squad (`.claude/skills/squad/`), kicad-tools, and
anything else that follows the same metadata pattern. Report any metadata file
found even if the tool is unrecognized. An `.agents/skills/<tool>/` mirror of
a tool already reported is not a second tool (see the dedup rule above).

**squad installs from a release, not a source clone — the sidecar `source` can
be a non-git directory.** squad conforms to C5/C6 (tracked
`.claude/skills/squad/install-metadata.json` with `layout_version: 2`,
gitignored `.install-local.json` sidecar), but its sidecar `source` points at
the release install (`<SQUAD_HOME>/current`), which has no `.git` and no
`origin` remote. Apply the **release-path rule** when the sidecar `source`
resolves to a directory with no git remote or the only receipt is the
`.agents/skills/squad/` mirror, provided the selected `install-metadata.json`
names `package: @rjwalters/squad`.

- Use a valid recorded GitHub repository URL. If the `repository` key is
  absent, use the known-package map (`@rjwalters/squad` → `2AMLogic/squad`)
  and label that target as inferred. Keep the explicit mapping because a
  renamed package keeps its original npm scope.
- Take step 2's GitHub version-file fallback with the resolved slug. Report
  commit drift as unknown because there is no source clone.
- A present but invalid or non-GitHub URL, a missing package name, or an
  unrecognized package leaves the target `UNKNOWN`. Apply the `sidecar missing`
  row only to the Claude receipt when C6's signature applies.

**A tool's top-level `version` can be a partial claim — read the per-component
fields too where the tool records them.** `install-anvil.sh` deliberately
declines to overwrite consumer-modified skill bodies (its documented `--force`
skip) while still stamping the installer-run version into `anvil_version`. The
result is a tree at a mix of versions whose top-level field names only one of
them — reported as a clean `current` by a version-only comparison, over a tree
hundreds of files behind (anvil#1320: a 0.10.1 → 0.11.6 upgrade where 467 files
differed and the manifest read `0.11.6`).

For `.anvil/install-metadata.json` specifically, three more fields decide this:

- `skipped_overrides` — skills the last run declined to overwrite. Non-empty
  means the tree is **not** uniformly at `anvil_version`.
- `skill_versions` — per skill, the version of the run that last *actually*
  installed that skill's body (anvil#633). This is how far behind each frozen
  skill is. A pre-#633 manifest has no such block: record those skills as
  frozen at an **unknown** version, never as `anvil_version`. Borrowing the
  top-level number there would re-introduce the exact false `current` this
  check exists to remove.
- `skill_hashes` — the as-installed content hash per skill; the installer's own
  input for deciding modified-vs-unmodified. Not needed for the report, but it
  is what makes the skip decision above reproducible.

**Read those three fields directly out of the tracked manifest — that is the
primary path, and it always works.** The data is in the manifest, so the check
needs neither a source clone nor a remote fetch.

**Optional fast path, only when the script is actually present.** Anvil ships
an anvil-owned reader that performs the same parse (no jq, writes nothing), but
it postdates most installs — it landed in anvil#1324, so a clone or install
older than that will not have it. Gate on its existence; never assume it:

```bash
if [[ -x "<source>/scripts/check-install-staleness.sh" ]]; then
  <source>/scripts/check-install-staleness.sh <this-repo>          # human report
  <source>/scripts/check-install-staleness.sh <this-repo> --json   # machine-readable
  # exit 0 = uniformly current, 1 = N skill(s) frozen behind, 2 = could not evaluate
fi
```

Its absence — including when `<source>` itself never resolved (the
`source unknown` path above) — is **not** a "could not evaluate": fall back to
the direct manifest read, which is unconditional. Carry the frozen count and
the per-skill frozen versions into step 2 as a third drift dimension alongside
version drift and commit drift.

**Detect dev installs before comparing versions.** `install.sh --dev .`
**symlinks** a tool's files directly into `.claude/` instead of copying them —
the installed surface *is* the source clone, so stamped-version comparison is
meaningless by construction: it cannot be stale, and it cannot become stale by
the source moving ahead, because the "installed" files and the source files
are the same inode. Detect this per tool, checking both signals (either one is
sufficient — don't require both):

- **Flag**: read `dev` (or the tool's equivalent field) from the metadata
  file, e.g. Repo Skills' `install-metadata.json` carries `"dev": true`.
- **Structural fallback**, for metadata predating the flag: test whether the
  tool's primary installed file is a symlink, `[[ -L <path> ]]` — e.g. one of
  the paths in the metadata's own `commands`/`installed_files` list. This is
  the same check `resync-installed.sh` already uses to recognize a dev
  destination and skip overwriting it (`scripts/repo/resync-installed.sh:317`,
  `... symlinked (dev-mode install) ...`).

[contract]: https://github.com/2AMLogic/repo/blob/main/INSTALLER-CONTRACT.md
