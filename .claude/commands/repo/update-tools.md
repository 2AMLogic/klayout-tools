---
name: "update-tools"
description: "Check installed tool packages (Loom, Anvil, Repo Skills, …) against their source repos and offer to update"
domain: repo
type: command
user-invocable: true
---

# /repo:update-tools — Tool Package Updates

Find every tool package installed into this repo by an Anvil/Loom-style
installer, compare each against the latest version of its source, and offer
to update the stale ones.

Scope is *installer-managed tool packages* only. Third-party dependency
currency — npm/cargo/pip packages and GitHub Actions, i.e. Dependabot setup and
Dependabot PR triage — is [[deps]], not this command: there is no local source
clone to diff against, so it needs a different comparison model.

## Usage

```
/repo:update-tools               # Report, then offer updates (commit + land on the default branch)
/repo:update-tools --check       # Report only, never writes
/repo:update-tools loom          # Only check/update one tool
/repo:update-tools --no-commit   # Update the working tree but leave it uncommitted for review
/repo:update-tools --branch      # Force the tooling-branch + PR landing path, from any branch
```

An update runs the tool's own installer or updater (executing code from its
source repo and rewriting `.claude/`), so unlike the safe-fix hygiene commands
this one is **not** auto-applied — it reports and confirms before updating.
`--check` is the report-only form.

Once an update is confirmed, it is committed and landed on the default branch
(`main`) by default — it does **not** push, and it never folds a pre-existing
dirty working tree into the update commit. Pass `--no-commit` (alias
`--stage-only`) to restore the old behavior of leaving the changes uncommitted
for manual review. `<this-repo>`'s own default branch is sometimes PR-protected
(a ruleset or legacy branch protection requiring a pull request), in which case
landing on local `main` is a dead end — the commit cannot be pushed straight to
`main` — so step 4 selects a `tooling/…` branch in a worktree as the landing
checkout *before* anything is applied, and step 5 lands there instead, offering
to push it and open a PR. `--branch` forces that same path when detection
itself cannot run (a non-GitHub remote, or Gitea) — and it does so from
**any** branch: from a feature checkout too, the update lands on the
`tooling/…` branch, never on the feature branch. See steps 4–5 and the Safety
Rules for details.

## Steps

### 1. Discover installed tools

Tools in this family record their install in a metadata file. Sweep for it
rather than listing known paths — a fixed list structurally cannot find a
family member added after this doc was last updated, which is exactly how
`.kct/install-metadata.json` went undiscovered before (repo#165):

```bash
find . -maxdepth 4 -name "install-metadata.json" \
  -not -path "*/node_modules/*" -not -path "*/.venv/*" 2>/dev/null
```

**Linked Repo Skills.** From the consumer root, check its linked receipt before
copy or dev discovery. Read the active version from the recorded channel on
each run. The receipt's `min_version` is the consumer's compatibility floor.

```bash
receipt=.repo/install-metadata.json
if jq -e '.mode == "linked"' "$receipt" >/dev/null 2>&1; then
  channel=$(jq -r '.channel' "$receipt")
  minimum=$(jq -r '.min_version // "unspecified"' "$receipt")
  version_file=$(jq -er '.link_root + "/repo/" + .channel + "/VERSION"' "$receipt")
  if ! active=$(cat "$version_file" 2>/dev/null) || [ -z "$active" ]; then
    active="unavailable (${version_file//|/\\|})"
  fi
  printf '| repo-skills | %s | — | linked (channel %s, consumer minimum %s) — update on the channel host |\n' \
    "$active" "$channel" "$minimum"
fi
```

If the probe emits a row, include it once in step 3 and continue discovery
with the other tools. This completes the Repo Skills check even when the
channel is unavailable: the row then names the unreadable path with its pipes
escaped for the Markdown cell, while the lookup itself uses the literal path.
A linked receipt has no source clone or sidecar.

**Deduplicate `.agents/skills/<tool>/` mirrors — one install, one row.** The
sweep also returns `.agents/skills/<tool>/install-metadata.json` wherever a
dual-surface install (Repo Skills, squad) mirrors its receipt into `.agents/`.
Both files describe the *same* install — `.agents/` carries a
second C5 copy and deliberately **no** C6 sidecar — so evaluate the
`.claude/` copy as primary and report the tool once; ignore the `.agents/`
mirror. For a mirror-only receipt (an Antigravity/Codex-only install) read
`version` and `commit` from the mirror, and **never**
emit the repo#96 `sidecar missing — re-run installer?` row for it.

**The metadata layout and the source-resolution order are normative in the
[tool-package installer contract][contract]** — requirements **C5** and **C6**
(the sidecar → legacy inline → unknown order). Read C6 before implementing
this step; do not re-derive the rules from what a given tool happens to do.
Two things are *this command's* behavior rather than the contract's, so they
stay here: an unresolved source means **skip to the GitHub check in step 2**
(not an error), and the repo#96 signature gets its own distinct report row —
see step 3.

[contract]: https://github.com/2AMLogic/repo/blob/main/INSTALLER-CONTRACT.md

Then resolve each discovered tool by its own rule:

- **kicad-tools does not conform to C5/C6 — resolve its shape directly instead
  of via the sidecar ladder.**
- **Loom.** Look for a local clone in C6 order; with no clone, read
  `loom_source_remote` from the tracked `.loom/install-metadata.json` and
  verify the slug with `gh api repos/<owner>/<repo> --jq .full_name`.
- **squad installs from a release, not a source clone — the sidecar `source` can
  be a non-git directory.** Apply the **release-path rule** when the sidecar
  `source` resolves to a directory with no git remote or the only receipt is
  the `.agents/skills/squad/` mirror, provided the selected
  `install-metadata.json` names `package: @rjwalters/squad`.
- **A tool's top-level `version` can be a partial claim — read the per-component
  fields too where the tool records them.** Read those three fields directly
  out of the tracked manifest — that is the primary path, and it always works.
- **Detect dev installs before comparing versions.** Either signal is
  sufficient: the metadata `dev` flag, or a symlinked primary installed file
  (`[[ -L <path> ]]`).

A tool flagged dev by either check is **dev-mode** for the rest of this
command: it skips the STALE/current comparison in step 2, gets its own report
status in step 3, and is never offered an update in step 4.

**Read before running this step:** `.claude/skills/repo/references/update-tools-discovery.md` (or `.agents/skills/repo/references/update-tools-discovery.md`) — the mirror dedup rule in full, the metadata key-name variants, the per-tool rules and the dev-install detection.

### 2. Determine the latest version of each

**Dev-mode tools (step 1) skip this comparison entirely** — do not run the
stamped-version-vs-latest check below for them. Instead, check only whether
the **source clone itself** is behind its own remote. A non-zero count is
reported in step 3 as the *source clone* being behind (fixed with a plain
`git -C <source> pull` on that clone) — never as the
*install* being STALE, and never as grounds to offer step 4's update flow.

For each remaining non-dev tool, prefer the local source clone recorded in the
metadata: fetch it, read the version at `origin/HEAD` (`VERSION`,
`package.json`, or `pyproject.toml`), and count how far the installed commit
is behind `origin/HEAD`.

- **Verify the slug the remote gives you before using it — a repo move leaves
  the old URL redirecting, and nothing else in this step notices.** Ask the API
  what it resolves to (`gh api repos/<owner>/<repo> --jq .full_name`) and use
  the returned `full_name` when it differs, adding a report row naming the fix.
  Report only: this command does not rewrite the consumer's source-clone remote
  itself.
- **Record three numbers per non-dev tool, not one — version drift, commit
  drift, and (for a tool that records per-component versions) its
  frozen-component count (step 1).**
- **Commit drift is only computable when both inputs exist.** Record the
  distance as **unknown** — and report the tool on the version comparison
  alone — without a source clone, or without a recorded installed commit the
  clone can resolve. Never report an uncomputable distance as `0 commits
  behind`, and never drop the caveat silently.
- If the source clone no longer exists, fall back to the GitHub API — **read the
  version file on the default branch first, tags/releases only as a last
  resort.** **Commit drift stays unknown on this path.** **Frozen-component
  drift does not stay unknown on this path.**

**Read before running this step:** `.claude/skills/repo/references/update-tools-versions.md` (or `.agents/skills/repo/references/update-tools-versions.md`) — the comparison commands, the slug verification, the three drift numbers and the GitHub version-file fallback.

### 3. Report

Print the `TOOL PACKAGES` table (tool, installed, latest, status). Its template,
the status precedence table and the per-status wording are in the reference
below; the rules that shape every row:

- **For tools compared against a source in step 2**, version equality by
  itself is not "current" — resolve the status from *all three* numbers step 2
  recorded.
- **Never report a bare `current` for a tool with a non-zero frozen count.**
- **Release-path installs (squad).** For a local release directory, use
  `current (commit drift unknown — source is a release install, not a source clone)`
  when versions match.
- The last two rows are **different** failure modes, so report them distinctly:
  `source repo missing` (the recorded source clone path no longer exists on
  disk) vs `sidecar missing` (installed here once, but the machine-local
  pointer is gone — repo#96). The latter never applies to an
  `.agents/skills/<tool>/` receipt on its own: a mirror has no sidecar by
  design (step 1).
- **A dev-mode tool (step 1) always gets its own `dev (symlinked to <source>)`
  status row — never `current`, never `STALE`.** Leave `Latest` as `—`.

Where a changelog exists in the source repo, summarize what changed between the
installed and latest versions for non-dev tools.

**Read before running this step:** `.claude/skills/repo/references/update-tools-report.md` (or `.agents/skills/repo/references/update-tools-report.md`) — the report template, the status precedence table and the per-status wording.

### 4. Update (with confirmation)

Linked Repo Skills rows are report-only in the consumer. Direct updates or
repairs to the host that owns the channel. To select an already hosted release
there, use `install.sh --host --root <link_root> --activate <version> --channel <channel>`.

**Never offer a dev-mode tool (step 1/3) an update here — not even when its
source clone reports behind in step 3.** If the report showed the source clone
behind its remote, the fix is a plain `git -C <source> pull` on that clone, run
by the operator directly — outside this update flow, not through it.

**Commit drift is offered on exactly the same terms as version drift.** A tool
reported `current, but N commits behind source HEAD` (step 3) goes into the same
confirmation prompt as a `STALE` one, with its distance shown, and is updated
only if the user approves it — it is never auto-applied just because an
unchanged version number makes it look like a no-op (Safety Rule 1 applies
unchanged — it is a real code change), and a tool whose commit drift came back
**unknown** is never offered an update on that basis, because nothing was
actually compared.

**Frozen components are the one status an ordinary re-run does NOT fix, so
report the trade-off instead of quietly escalating.** Never add `--force` on
your own initiative, and never treat a frozen count as license to escalate.
Surface the choice explicitly, with the per-skill frozen versions from step 3
and the preview command, and let the operator decide which local edits they are
willing to lose. A frozen component the operator intends to keep edited is a
legitimate steady state, not a defect.

For each non-dev tool selected for update — whether it was reported `STALE`
(version drift) or `current, but N commits behind source HEAD` (commit drift) —
in this order:

1. **Select the landing checkout before anything is previewed, applied or
   staged.** The tool's updater, the footprint snapshot and the commit must all
   run in **one checkout**, `$LAND`, decided once **before the first
   `--dry-run`**. If the block stopped with an `ERROR:` line, report it and do
   not run the update: nothing has been applied or committed yet.
2. **Update the source clone first, then preview the update in `$LAND`.**
   If the source clone has local modifications or `--ff-only` fails, report it
   and skip that tool rather than resolving on your own. Prefer a tool's C7
   resync over its installer. A `layout_version` bump needs the installer
   re-run, not resync. Run the `--dry-run` where supported, report its output
   and stop at the preview. **The resync rows resolve their target from cwd,
   not from an argument**.
3. **Between the dry-run and the apply: flag repo-local modifications.** Report
   the flagged set as its own block **before** the confirmation prompt, naming
   what would be lost. **The confirmation prompt must list these files by name
   and offer three choices for the affected tool**, not a bare yes/no:
   **apply and re-patch**, **skip this tool** or **abort**. Never fold a flagged
   tool into a blanket "update all?" confirmation: the operator cannot consent
   to losing a patch they were never shown.
   Wait for the operator's choice. Skip this tool or abort the run as chosen.
   When no files are flagged, still obtain confirmation before applying.
   For **Loom specifically**, `--confirm-reinstall` is the **destructive
   fallback**, used only when resync cannot resolve the drift. Confirm that
   separately with the user; do not escalate to it just because a resync pass
   exited non-zero — see the re-run caveat first.
4. **Take the pre-update footprint snapshot before applying.** For the
   default commit flow, read item 1 of
   `.claude/skills/repo/references/update-tools-landing.md` (or
   `.agents/skills/repo/references/update-tools-landing.md`) now and run its
   pre-update snapshot command in `$LAND`.
5. **Apply the confirmed update.** Only now run the tool's own updater or
   installer in `$LAND`. Never hand-copy files. If the operator chose
   **apply and re-patch**, re-apply the local modification immediately.

After updating, re-read each metadata file to confirm the new version and show
a summary of what changed (`git status --short`). Unless `--no-commit` was
passed, complete step 5 for this tool before starting the next one so its
pre-update snapshot is still available.

**Read before running this step:** `.claude/skills/repo/references/update-tools-update.md` (or `.agents/skills/repo/references/update-tools-update.md`) — the landing-checkout selection blocks, the per-tool update commands, the `layout_version` rule, the repo-local modification check and Loom's destructive fallback.

### 5. Land the update (default)

A confirmed tool bump is a safe, reversible, version-controlled change (the
installer/updater is idempotent and re-runnable), so by default `update-tools`
**commits it and lands it on the default branch** rather than stopping at an
uncommitted diff. It **never** pushes the default branch — pushing is
outward-facing and stays a separate, explicit action (Safety Rule 5). The one
narrow exception is the `tooling/…` branch the `tooling` landing shape uses
when the default branch turns out to be PR-protected, or `--branch` was
passed: pushing *that* branch (never the default branch itself) to open a PR
is the only way to land anything there at all, and even then only on explicit
operator confirmation. Pass `--no-commit` (alias
`--stage-only`) to skip this step and leave the working-tree changes
uncommitted for manual review instead (the old behavior).

Land each tool's bump as its own commit, **in the landing checkout `$LAND`
that step 4 selected**:

1. **Isolate the installer's footprint.** Use the pre-update snapshot taken
   in step 4, then take the post-update snapshot and compare the two so a
   pre-existing dirty tree is never folded into the update commit. Stage
   **only** the paths the installer actually changed — never `git add -A`.
   (Loom's staged form on the `tooling` shape is the one exception: its
   staging checkout is fresh, so its own status is the footprint — the guide
   says why.)
2. **Cross-check the flagged set before committing.** **Any file from step 4's
   `LOCAL MODIFICATIONS` set whose net delta is negative must be called out by
   name in the landing summary** — never let it land silently. If the operator
   chose *apply and re-patch*, re-apply the patch **now**, before the commit,
   and re-run the cross-check until that file is no longer net-negative; if the
   patch will not re-apply cleanly, stop and report rather than committing the
   loss.
3. **Commit + land on the checkout step 4 selected — without ever committing
   straight to the default branch.** Exactly one of three blocks fires, keyed
   on `$LAND_SHAPE`: `default`, `feature` or `tooling`. **Loom's commit subject
   is not negotiable**: `chore(loom): resync installed Loom to v<new>`; every
   other tool uses `chore(tooling): update <tool> <old>→<new>`.

   **Pushing the `tooling/…` branch and opening the PR happens only on
   explicit operator confirmation — never automatically:**

   ```bash
   # $BRANCH here is the name re-derived from $WT in step 4 — the actual local
   # branch — so this pushes the right refspec on both worktree paths. Using
   # the requested `tooling/update-…` name on the worktree.sh path would fail
   # with `src refspec … does not match any`, since the branch there is
   # `feature/tooling/update-…`.
   git -C "$WT" push -u origin "$BRANCH"
   gh pr create --head "$BRANCH" --base "$DEFAULT" --title "$MSG" \
     --body "Automated tool bump via /repo:update-tools (Safety Rule 5 carve-out)."
   ```

   This is a **narrow carve-out of Safety Rule 5** ("never push"), scoped to
   the `tooling/…` branch alone, confirmed by the operator each time — not a
   repeal of the rule. Rule 5's prohibition on pushing `$DEFAULT` itself is
   unchanged: nothing in this path ever pushes `$DEFAULT`, protected or not.

4. **Report** the resulting commit (`git -C "$LAND" log --oneline -1`), the
   flagged-set outcome from item 2, which `$LAND_SHAPE` was taken and why
   (`default` / `feature` / `tooling`), and — for the two shapes that
   stop at a local commit (`default`, `feature`) — a reminder that it has
   **not** been pushed (run `git push` explicitly to share it). The `tooling`
   shape's PR, once opened, is already shared; report its URL instead of a
   push reminder.

**Read before running this step:** `.claude/skills/repo/references/update-tools-landing.md` (or `.agents/skills/repo/references/update-tools-landing.md`) — the footprint snapshot, the net-line cross-check and the three landing-shape commit blocks.

## Safety Rules

1. **Never update without confirmation** — show installed → latest per tool
   first, including commit-drift tools, whose prompt shows installed commit →
   source `origin/HEAD` rather than a version bump. The same prompt must name
   every repo-local modification the resync would overwrite (step 4's
   `LOCAL MODIFICATIONS` block) — an operator cannot consent to losing a patch
   they were never shown. **Never pass `install-anvil.sh --force` on your own
   initiative** to close a frozen-component row (step 4): it is global, not
   per-skill, and has no undo — report the trade-off and the `diff -ru` preview
   and let the operator choose
2. **Always use the tool's own installer or update mechanism** — where a tool
   ships a dedicated non-destructive updater (e.g. Loom's
   `.loom/scripts/resync-installed.sh`), prefer it over re-running the
   installer for ordinary content drift. A `layout_version` bump needs the
   installer re-run regardless (step 4) — that re-run is a safe, idempotent
   update for Repo Skills, Anvil, and kicad-tools; only Loom's
   `--confirm-reinstall` flag is the genuinely destructive fallback, so
   "installer re-run" and "destructive" are not synonyms across tools. Either
   way, never hand-copy files — the installer/updater owns the write
   footprint and marker blocks, and hand-copying breaks reinstall idempotency
3. **Never resolve source-repo git problems silently** (diverged clone, dirty
   tree) — report and skip
4. **Land the update, don't just stage it** — by default commit the installer's
   changes and land them on the default branch with a per-tool
   `chore(tooling): update <tool> <old>→<new>` message (Loom instead uses
   `chore(loom): resync installed Loom to v<new>`, the subject its resync guard
   recognizes — see step 5). Stage **only** the paths
   the installer actually changed — never fold a pre-existing dirty working tree
   into the update commit. `--no-commit` / `--stage-only` restores the old
   leave-it-uncommitted-for-review behavior.
5. **Never push** — landing on the local default branch is reversible; pushing is
   outward-facing and stays a separate, explicit action the user runs themselves.
   **This has one narrow, explicit carve-out**, not a repeal: when step 4's
   landing-checkout selection finds `<this-repo>`'s own default branch is
   PR-protected (or `--branch` forces that path, from any branch), landing on
   *local* `$DEFAULT` is not just
   "also outward-facing" — it is actively unpushable, because the operator
   would still have to push it and the ruleset would reject that push exactly
   as it would reject this command doing so. In that case, and only that case,
   the update is applied there and step 5 commits on a
   `tooling/update-<tool>-<new>` branch instead
   (`feature/tooling/update-<tool>-<new>` when `worktree.sh` created it — it
   prefixes custom branch names) and may
   push *that branch* (never `$DEFAULT`) to open a PR, still gated on explicit
   operator confirmation each time. Every other rule above, and this rule's
   prohibition on pushing `$DEFAULT` itself, are unchanged.
