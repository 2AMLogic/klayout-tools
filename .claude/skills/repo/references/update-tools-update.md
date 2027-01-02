# `/repo:update-tools` Reference — Update (step 4)

Companion to `commands/repo/update-tools.md` (step 4). Read this before running step 4 of the command, before the first `--dry-run`. Follow the inline order, including the confirmation gates and pre-update footprint snapshot, before applying.

**Never offer a dev-mode tool (step 1/3) an update here — not even when its
source clone reports behind in step 3.** There is nothing to update: the
installed files already are the source clone. Running an installer/updater
over a dev install anyway would replace its symlinks with rendered copies,
silently ending the live-editing setup `--dev` exists to provide, with no
signal to the operator that it happened — exactly the harm this whole check
exists to prevent. If the report showed the source clone behind its remote,
the fix is a plain `git -C <source> pull` on that clone, run by the operator
directly — outside this update flow, not through it.

**Commit drift is offered on exactly the same terms as version drift.** A tool
reported `current, but N commits behind source HEAD` (step 3) goes into the same
confirmation prompt as a `STALE` one, with its distance shown, and is updated
only if the user approves it. The update mechanism does not care which signal
triggered it: the resync/installer paths below are idempotent and re-runnable
(Safety Rule 2) and they install whatever is at the source clone's
`origin/HEAD` — which *is* the unreleased work the commit-drift row is
reporting. Two things do not change: it is never auto-applied just because an
unchanged version number makes it look like a no-op (Safety Rule 1 applies
unchanged — it is a real code change), and a tool whose commit drift came back
**unknown** is never offered an update on that basis, because nothing was
actually compared.

**Frozen components are the one status an ordinary re-run does NOT fix, so
report the trade-off instead of quietly escalating.** A skill lands in
`skipped_overrides` precisely because the consumer edited it; the installer's
default is to preserve that edit, and re-running the installer without
`--force` skips it again and reports the identical status next pass. Only
`<source>/scripts/install-anvil.sh --force <this-repo>` overwrites it — and `--force` is
**global, not per-skill**: it overwrites *every* consumer-modified skill body
plus the lib override assets, with no undo. So for a tool reported
`current, but N skill(s) frozen behind`:

- Offer the plain (non-`--force`) re-run only if the status line also
  reports commit drift (`; also M commits behind source HEAD`) — that still upgrades the unmodified components, and leaves the
  frozen ones exactly where they were.
- Never add `--force` on your own initiative, and never treat a frozen count as
  license to escalate. Surface the choice explicitly, with the per-skill frozen
  versions from step 3 and the preview command, and let the operator decide
  which local edits they are willing to lose:

  ```bash
  # Preview exactly what --force would overwrite, per frozen skill:
  diff -ru <source>/anvil/skills/<name> <this-repo>/.anvil/skills/<name>
  ```

- A frozen component the operator intends to keep edited is a legitimate steady
  state, not a defect. Say so rather than re-reporting it as an action item
  every pass: the value of the row is that the gap is *visible*, not that it
  must be closed. It belongs in the report unconditionally, but in the
  confirmation prompt only as information unless the operator asks for
  `--force`.

#### Select the landing checkout before anything is previewed, applied or staged

The tool's updater, the footprint snapshot and the commit must all run in
**one checkout**, and which checkout that is depends on the branch
`<this-repo>` is on, on push protection and on `--branch`. Decide it here,
once, **before the first `--dry-run`**, and run the rest of step 4 and all of
step 5 against the result — `$LAND`. Deciding after the update had run is
what let an explicit `--branch` from a feature checkout commit on the
feature branch (the flag only fed the protection detector, and the detector
was consulted only when the current branch *was* the default), and what
stranded the updater's changes in `<this-repo>` while the commit went to a
worktree (repo#1404).

Detect whether `<this-repo>`'s own default branch is push-protected,
mirroring `.loom/scripts/land-resync-commit.sh`'s
`default_branch_requires_pr()` exactly — same fail-closed-on-error /
fail-open-when-undetectable split, same `PROTECTION_SOURCE` side effect
(lines 598–625 as of commit `082176e`). Reuse the *pattern* here; this
command does not source that script:

```bash
DEFAULT=$(git -C <this-repo> symbolic-ref --quiet --short refs/remotes/origin/HEAD | sed 's#^origin/##')
DEFAULT=${DEFAULT:-main}
CUR=$(git -C <this-repo> symbolic-ref --short HEAD)

# Try the rulesets API, fall back to legacy branch protection, and treat
# ANY API failure or unparseable answer as protected — never assume
# unprotected on ambiguity. {owner}/{repo} here is gh's own placeholder for
# *this* repo's `origin` remote (the consumer being updated) — resolved
# from cwd, exactly like step 1's tool discovery. Do NOT substitute the
# tool-source-repo slug step 2's version check reads; that is a different
# repo answering a different question.
#
# Records WHY in PROTECTION_SOURCE at each protected return, so step 5's
# report can name the reason instead of just "protected" (same side effect,
# same strings as the mirrored function).
PROTECTION_SOURCE=""
default_branch_requires_pr() {
  if [ "$FORCE_BRANCH" = "1" ]; then
    PROTECTION_SOURCE="--branch forced the branch + PR path (detection skipped)"
    return 0
  fi
  # Fail OPEN in the two cases where detection cannot run *at all*, exactly
  # as the mirrored function does — a Gitea forge, or no `gh` on PATH.
  # This is deliberate, not an oversight: these are the scenarios `--branch`
  # exists for, and failing closed here would both diverge silently from
  # land-resync-commit.sh and make the flag redundant (every non-GitHub repo
  # would take the branch + PR path whether or not it needed one).
  case "$(printf '%s' "${LOOM_FORGE_TYPE:-}" | tr '[:upper:]' '[:lower:]')" in
    gitea) return 1 ;;                         # fail open — pass --branch if it does need a PR
  esac
  command -v gh >/dev/null 2>&1 || return 1    # fail open — same reason
  # From here on the forge *was* asked, so an unhelpful answer fails CLOSED.
  local rule_types
  if ! rule_types="$(cd <this-repo> && gh api "repos/{owner}/{repo}/rules/branches/$DEFAULT" --jq '.[].type' 2>/dev/null)"; then
    PROTECTION_SOURCE="rules API call failed — assumed protected (fail closed)"
    return 0
  fi
  if grep -qvE '^[A-Za-z0-9_]*$' <<< "$rule_types"; then
    PROTECTION_SOURCE="rules API answer unparseable — assumed protected (fail closed)"
    return 0
  fi
  if grep -qxE 'pull_request|required_status_checks' <<< "$rule_types"; then
    PROTECTION_SOURCE="ruleset rule(s): $(grep -xE 'pull_request|required_status_checks' <<< "$rule_types" | tr '\n' ' ' | sed 's/ $//')"
    return 0
  fi
  local legacy
  legacy="$(cd <this-repo> && gh api "repos/{owner}/{repo}/branches/$DEFAULT/protection" \
    --jq '[.required_pull_request_reviews, .required_status_checks] | map(select(. != null)) | length' 2>/dev/null || true)"
  if [[ "$legacy" =~ ^[0-9]+$ && "$legacy" -gt 0 ]]; then
    PROTECTION_SOURCE="legacy branch protection (PR reviews / status checks required)"
    return 0
  fi
  return 1   # the forge definitively answered "no rules"
}
```

`FORCE_BRANCH=1` is what `--branch` sets — the escape hatch for exactly the
two fail-open cases above, where the detection cannot run at all (a
non-GitHub remote with no `gh api` to answer it, or a Gitea forge). On
those remotes the detector reports "unprotected" because it has no evidence
either way, so `--branch` is how the operator supplies that evidence by
hand and forces the branch + PR path.

Now choose the checkout, in this priority order: `--branch` wins from
**either** branch; a feature checkout keeps its ordinary path only when the
flag is absent; an ordinary default-branch call still gets the protection
check; and `--no-commit` / `--stage-only` (`NO_COMMIT=1`) lands nothing, so
it selects nothing:

```bash
# The one checkout the preview, apply, staging and commit ALL run in.
LAND="<this-repo>"
if [ "${NO_COMMIT:-0}" = "1" ]; then
  LAND_SHAPE="uncommitted"        # --no-commit / --stage-only: nothing is landed
elif [ "${FORCE_BRANCH:-0}" = "1" ]; then
  default_branch_requires_pr      # FORCE_BRANCH short-circuits it: "protected", with PROTECTION_SOURCE set
  LAND_SHAPE="tooling"            # --branch wins from EITHER branch
elif [ "$CUR" != "$DEFAULT" ]; then
  LAND_SHAPE="feature"            # on a feature branch, no --branch: commit right here
elif default_branch_requires_pr; then
  LAND_SHAPE="tooling"            # on the default branch, and it is protected
else
  LAND_SHAPE="default"            # on the default branch, unprotected: land on it
fi

if [ "$LAND_SHAPE" = "tooling" ]; then
  WANT_BRANCH="tooling/update-<tool>-<new>"   # requested name; may be rewritten below
  git -C <this-repo> fetch origin "$DEFAULT" --quiet
  if [ -x <this-repo>/.loom/scripts/worktree.sh ] && [ -n "${ISSUE_NUMBER:-}" ]; then
    # A Loom-managed repo, and this run is already attached to a real issue
    # number: use the repo's own worktree helper — never a bare
    # `git worktree add` — it is what writes the `.loom-managed` sentinel
    # that authorizes later cleanup. Do not invent an issue number to
    # unlock this arm; the ordinary ad hoc invocation has none.
    #
    # Ask for JSON and take the path the helper REPORTS. Its directory is
    # not always `.loom/worktrees/issue-$ISSUE_NUMBER`: under an external
    # worktree root (`worktree.root`, LOOM_WORKTREE_ROOT) it is namespaced
    # as `.loom/worktrees/<repo-basename>/issue-$ISSUE_NUMBER`, and a path
    # reconstructed from the number does not exist (repo#1404).
    #
    # NOTE: worktree.sh ALWAYS rewrites a custom branch argument to
    # `feature/<arg>` (BRANCH_NAME="feature/$CUSTOM_BRANCH", and it prints
    # "Custom branch '…' resolved to '…' (feature/ prefix applied)"), so the
    # branch this creates is `feature/tooling/update-<tool>-<new>`, NOT the
    # name passed in — read the real one below, never $WANT_BRANCH.
    if ! WT_JSON="$(<this-repo>/.loom/scripts/worktree.sh --json "$ISSUE_NUMBER" "$WANT_BRANCH")"; then
      echo "ERROR: worktree.sh could not prepare the tooling worktree for issue $ISSUE_NUMBER — stopping before any update." >&2
      exit 1
    fi
    WT="$(printf '%s\n' "$WT_JSON" | jq -r '.worktreePath // empty' 2>/dev/null)"
  else
    # No issue number in scope (the normal case for an ad hoc
    # /repo:update-tools run): a plain worktree following the same
    # conventions the helper would use — off origin/$DEFAULT, not off
    # local $DEFAULT, under .loom/worktrees/ when this is a Loom-managed
    # repo, otherwise a sibling scratch directory. `git worktree add -b`
    # takes the name literally — no prefix is applied on this path.
    WT_ROOT="<this-repo>/.loom/worktrees"; [ -d "<this-repo>/.loom" ] || WT_ROOT="/tmp"
    WT="$WT_ROOT/tooling-update-<tool>-<new>"
    git -C <this-repo> worktree add -b "$WANT_BRANCH" "$WT" "origin/$DEFAULT" \
      || { echo "ERROR: could not create the tooling worktree $WT — stopping before any update." >&2; exit 1; }
  fi
  # Either arm: $WT must be an existing checkout that is its own repo root.
  # `git -C` on any other existing directory under <this-repo> walks UP into
  # <this-repo>, and the commit would land on whatever branch it is on — the
  # very thing the tooling shape exists to avoid.
  if [ ! -d "$WT" ] || [ "$(cd "$WT" && pwd -P)" != "$(git -C "$WT" rev-parse --show-toplevel 2>/dev/null)" ]; then
    echo "ERROR: no usable tooling worktree at '$WT' — stopping before any update." >&2
    exit 1
  fi
  # The two paths above end up with differently-shaped branch names
  # (`feature/tooling/update-…` vs. `tooling/update-…`). Never reuse
  # $WANT_BRANCH for the push or the PR — ask the worktree what it is
  # actually on, which also covers worktree.sh's "directory already exists"
  # fast path (it reuses that worktree's current branch, typically
  # `feature/issue-$ISSUE_NUMBER`, and creates nothing new):
  BRANCH="$(git -C "$WT" symbolic-ref --short HEAD)"
  # …and because of that fast path the answer must be CHECKED, not just read
  # (repo#1611). When `.loom/worktrees/issue-$ISSUE_NUMBER` already exists,
  # worktree.sh hands it back as is — on whatever branch it is on,
  # `feature/issue-$ISSUE_NUMBER` typically — while its JSON still reports
  # the REQUESTED name under `branchName`, so neither that field nor
  # $WANT_BRANCH says where a commit would land. The only tooling branches
  # are the two names the arms above create; anything else, or a detached
  # HEAD (which prints nothing), is some other work's branch.
  if [ "$BRANCH" != "$WANT_BRANCH" ] && [ "$BRANCH" != "feature/$WANT_BRANCH" ]; then
    echo "ERROR: the worktree at '$WT' is on '${BRANCH:-a detached HEAD}', not a tooling branch — worktree.sh reused the existing issue-$ISSUE_NUMBER worktree instead of creating one. Re-run with no issue number in scope, so the plain arm creates a separate tooling worktree — stopping before any update." >&2
    exit 1
  fi
  LAND="$WT"
fi
# $APPLY is the checkout the updater writes into, which step 5's snapshots,
# staging and commit follow: $LAND for every tool but Loom's on the tooling
# shape (the resync block below rebinds it there). Bound here, once, so no
# later block meets it unset.
APPLY="$LAND"
```

The four shapes, and what each means for the rest of the run:

- **`uncommitted`** — `--no-commit` / `--stage-only`. Nothing is landed, so
  there is nothing to select: the update is applied in `<this-repo>` and step 5
  is skipped, exactly as before.
- **`feature`** — on a feature branch, and no `--branch`. The update is applied
  and committed right there, on the current branch.
- **`tooling`** — the default branch is protected, or `--branch` was passed from
  any checkout. The update is applied and committed on a `tooling/…` branch in
  a fresh worktree off `origin/$DEFAULT`; `$CUR` and local `$DEFAULT` are never
  touched. On the managed arm `$WT` is whatever `worktreePath` the helper
  **reports**, and a failed or unusable answer — a path that is not its own
  checkout root, or a checkout on anything but the tooling branch (the helper
  reuses an existing `issue-N` worktree as is) — stops the run *before* any
  update is applied. `$LAND` is a linked worktree on this shape by
  construction, which is why Loom's resync stages through `--output` here
  (see its row below).
- **`default`** — on the default branch, unprotected, and no `--branch`. The
  update is applied and committed in `<this-repo>` and landed on `$DEFAULT` by
  fast-forward.

If the block stopped with an `ERROR:` line, report it and do not run the
update: nothing has been applied or committed yet.

For each non-dev tool selected for update — whether it was reported `STALE`
(version drift) or `current, but N commits behind source HEAD` (commit drift) —
update the source clone first and preview the drift **in the landing checkout
`$LAND`**. Check the `layout_version` rule below to choose the update
mechanism. For every tool, even one without a resync, decide first where its
updater's writes land, and for a C7 resync tool which form of the resync
command all three of its runs (preview, local-modification check, apply)
share:

```bash
# One resync invocation per tool, bound here once, so the preview, the
# local-modification check and the apply below all run the same command.
# $APPLY is the checkout the updater writes into, which step 5's snapshots,
# staging and commit follow: $LAND for every tool but the one rebound here.
RESYNC=("$LAND/<tool-root>/scripts/resync-installed.sh")
if [ "$LAND_SHAPE" = "tooling" ] && [ "<tool-root>" = .loom ]; then
  # Loom on the tooling shape (repo#1611). $LAND is a linked worktree here —
  # both arms of the selection block create one — and Loom's resync resolves
  # its target against the PRIMARY checkout, so from a linked worktree it
  # exits 1 ("Refusing to run: invoked from a linked git worktree") rather
  # than write either checkout. --allow-worktree is NOT the remedy: it writes
  # the primary checkout. --output <dir> stages the resync in a disposable
  # detached worktree based on $LAND's HEAD instead and leaves the primary
  # untouched; <dir> must not exist (a --dry-run creates and removes it, so
  # a preview leaves nothing behind), and step 5 fast-forwards the commit
  # made there onto the tooling branch.
  #
  # A private parent per invocation (repo#1614): the resync refuses an
  # --output path that already exists, and a fixed one made a second run
  # fail against — or, by the old recovery advice, force-remove — a first
  # run's pending staging worktree. mktemp -d reserves a unique directory
  # and leaves <dir> itself absent for --output; step 5 removes the parent
  # together with the worktree.
  STAGING_ROOT="$(mktemp -d /tmp/update-tools-loom-XXXXXXXX)" \
    || { echo "ERROR: could not reserve a Loom staging directory under /tmp — stopping before any update." >&2; exit 1; }
  APPLY="$STAGING_ROOT/worktree"
  RESYNC+=("--output" "$APPLY")
fi
```

Stop at the preview for C7 resync tools:

```bash
git -C <source> pull --ff-only
# The resync rows resolve their target from cwd (see below), so enter the
# landing checkout first.
cd "$LAND"
# C7 resync tools — Loom (<tool-root> = .loom) and Repo Skills (<tool-root> =
# .claude/skills/repo); $RESYNC is the same command for either, staged or not.
# Exit 2 = drift found. Any other status is not an answer — in particular
# Loom's exit 1 "Refusing to run: invoked from a linked git worktree" means
# $LAND is a linked worktree on a shape the block above does not stage
# (<this-repo> itself is one, on the feature / default / uncommitted shape):
# report it and land the update through the tooling shape instead (--branch).
"${RESYNC[@]}" --dry-run    # preview drift (exit 2 = drift found)
```

Report the preview (where supported), check for repo-local modifications
using the procedure below, and obtain the operator's choice. For the default
commit flow, read the landing guide and take its pre-update snapshot in
`$LAND` before running any of the apply commands (it applies to a direct
update; Loom's staged form is read from its staging checkout instead). Never
hand-copy files.

```bash
if [ "$APPLY" != "$LAND" ]; then
  # Loom's staged apply (repo#1614): its exit status decides whether step 5
  # may stage anything. 0 applied — 75 too: the sync succeeded and only a
  # non-essential check did not run, which the script names. 3 means the
  # local-divergence protection held files back; 1 is an error or a refusal.
  # Either stops the run here, before anything is staged, and the staging
  # worktree stays where it is for inspection.
  rc=0; "${RESYNC[@]}" || rc=$?
  case "$rc" in
    0|75) ;;
    *)
      echo "ERROR: the staged resync exited $rc — the update is incomplete, so nothing will be staged or landed. Review its output above and the staging worktree at $APPLY, which is left in place. If the error says the --output directory already exists, that checkout is another run's: leave it intact and start a fresh invocation." >&2
      exit 1 ;;
  esac
else
  "${RESYNC[@]}"              # apply after the confirmation and snapshot gates
fi
# (Loom's --output staging form was selected once, in the resync block above —
# never --allow-worktree, which writes the primary checkout.)
# Installer-only tools — the landing checkout is the positional target:
# Anvil:       <source>/scripts/install-anvil.sh "$LAND"
# kicad-tools: <source>/scripts/install-kct.sh "$LAND"
# squad:       <source>/scripts/release-install.sh                      # in the source clone, builds the release
#              bash <SQUAD_HOME>/current/install.sh [--no-codex] [--no-link] "$LAND"
#              (squad ships no C7 resync-installed.sh)
# Unknown tools: look for <tool-root>/scripts/resync-installed.sh first (contract
#                C7); failing that, install.sh / scripts/install-*.sh in the source
```

**squad's update is two commands, and its source is a release install.** Run
`scripts/release-install.sh` in the squad source clone first (do not `git pull`
`<SQUAD_HOME>/current`, which is not a clone), then the installer from
`<SQUAD_HOME>/current`. If the installer exits `1` with `differs from its
installed copy`, report the tool as a **legacy (pre-receipt) install needing
manual adoption** — squad's installer cannot upgrade a pre-receipt install
(e.g. v0.1.0) until it is adopted — and point the operator at the upstream
migration issue in `2AMLogic/squad`. Do not report it as a generic failure,
and do not retry or force it.

**Prefer a tool's C7 resync over its installer.** [Contract][contract] C7 gives
every conforming tool the same consumer-side entry point —
`<tool-root>/scripts/resync-installed.sh`, with `--dry-run` / `--quiet` and the
same exit codes (`0` in sync, `2` drift found, `1` error) — so the same two
commands drive any tool that ships one. Run `--dry-run` first, report it, check
local modifications, obtain confirmation and take the pre-update footprint
snapshot for the default commit flow before applying. Loom and Repo Skills
ship one today; Anvil and kicad-tools do not, so
their rows re-run the installer (see the verified note below).

**The resync rows resolve their target from cwd, not from an argument.** Note
the path: a resync script lives in the **target** repo's tool root, not in the
source clone, unlike every other row above. That `<this-repo>/` prefix documents
**which copy of the script to run**, not a target argument the script consumes —
the asymmetry with the sibling rows is deliberate. In every other row the
trailing `<this-repo>` is a positional argument that **selects** the repo the
installer acts on. So do **not** "fix" a resync row to look like its siblings by
appending a bare target path: Loom's script rejects a positional with exit `1`
(its arg loop matches only `--dry-run`/`-n`, `--quiet`/`-q`, `--allow-worktree`,
`--output <dir>`, `--base <ref>`, `--help`/`-h`), and so does Repo Skills' (which takes an explicit `--target
<path>` instead) — in both cases with an error that does not obviously point back
to the cause.

What guarantees cwd is the **landing checkout** at this point is the
`cd "$LAND"` at the top of the update block: `/repo:update-tools` starts in
`<this-repo>`'s working directory, the selection block may hand it a worktree
instead, and nothing later in step 4 changes cwd again — the source clone is
only ever reached through `git -C <source> …`, never a `cd`. Any future
refactor that moves these lines must preserve that invariant, or they will
silently resync whichever repo cwd happens to be — on the `tooling` shape,
`<this-repo>` instead of the worktree, so the update never reaches the
checkout that will be committed.

- **Loom** resolves its target via `git rev-parse --git-common-dir`, which points
  at the **primary** checkout even from a linked worktree — so running it from a
  worktree writes to the main checkout. It re-stamps `loom_version` /
  `loom_commit` / `last_resync` into `.loom/install-metadata.json` on a
  successful non-dry-run. `<source>/install.sh --quick -y <this-repo>` is **not**
  an update command for it: Loom's installer refuses a non-interactive reinstall
  over an existing `.loom/` and exits with an error, which is the only situation
  this step ever runs in.

  **Prefer `--output <dir>`** whenever the update is landing on a branch or
  worktree, or the host runs a Loom daemon. It creates a disposable detached
  worktree at `<dir>` (which must not exist yet), resyncs into that, and never
  touches the primary checkout — safe mid-sweep, from the primary or any linked
  worktree. The staged commit is based on the **invoking checkout's HEAD**
  (`--base <ref>` overrides) — on the `tooling` shape, invoke it from `$LAND`,
  which makes that base `$BRANCH`. In this recipe the resync block above
  selects that form on the `tooling` shape (where the bare form cannot run at
  all), into a staging path private to the invocation, and step 5 lands it:
  the staging checkout's own status is staged there, the commit is made with
  the subject above, and it fast-forwards onto `$LAND`'s branch because `<dir>`
  was based on `$LAND`'s HEAD; the tooling block then removes the worktree and
  its parent directory. Run by hand, the script prints the `git add` /
  `git commit` / `git push` sequence from `<dir>` instead; with `--base`, it
  points at `git cherry-pick <sha>`.
  **Each invocation gets its own staging parent** (`mktemp -d`; the resync
  refuses an `--output` path that already exists, and the fixed path this
  recipe used to name made a second run fail against — or force-remove — a
  first run's pending worktree, repo#1614). So if the resync ever stops with
  `--output directory already exists`, that checkout belongs to another run
  that may still hold an uncommitted update: **leave it intact, report it, and
  start a fresh invocation**, which binds a fresh path. Never force-remove a
  staging worktree this run did not create.
  **The apply's exit status is a gate** (the apply block above): only `0`
  proceeds to step 5 — and `75`, where the sync succeeded and one non-essential
  check did not run. `3` means the local-divergence protection held files
  back and `1` an error or a refusal; the run stops on either before anything
  is staged, and the staging worktree stays at `$APPLY`. On `3`, show the
  `blocked` lines and let the operator choose: land the partial update by hand
  from `$APPLY` (stage the paths the resync reported `updated` or `created`,
  commit with `$MSG`, fast-forward `$LAND` as the tooling block does), or —
  only on explicit confirmation, since the held-back files' local lines go
  away — bind a fresh staging path by re-running the staging block, re-run the
  apply there with `--force`, and repeat step 5; deal with the superseded
  `$APPLY` only after the update has landed.
  `--allow-worktree` is the **fallback** for when you deliberately mean to write
  the primary checkout from a linked worktree; it is unsafe while the fleet is
  live, and it writes `.loom/install-metadata.json` there too, not on your
  branch. This recipe never uses it: on the shapes where the bare form refuses,
  the run stops and reports (the local-modification check below names the
  exit), and the update lands through the `tooling` shape instead.
- **Repo Skills** resolves its target via `git rev-parse --show-toplevel`, so
  writes land in the worktree you are standing in; there is no `--allow-worktree`
  because there is nothing to escape. Its row therefore takes the bare `$RESYNC`
  form on every shape: on the `tooling` shape the update lands in `$LAND`
  itself and `$APPLY` stays `$LAND`. It re-stamps `version` / `commit` into the
  tracked `install-metadata.json` and `last_resync` into the gitignored sidecar
  (the C5/C6 split), and resolves its source clone with the same sidecar → legacy
  inline order documented in step 1.

#### A `layout_version` bump needs the installer re-run, not resync

**Resync only refreshes file contents at their existing destinations — it
cannot move a file to a new destination or rewire a new hook.** C5's tracked
metadata carries `layout_version` alongside `version`/`commit` for exactly
this reason: content and placement/wiring drift independently, and only the
former is resync's job. `resync-installed.sh` says so itself when it hits
this case: "only refreshes file contents. Re-run install.sh to pick up moved
destinations or changed wiring." So before trusting a `0`/`2` resync exit
code as sufficient, compare the installed `layout_version` against the
source's: if the source has bumped it, resync alone is not enough — the
installer has to run so it can move files, add new surfaces, and rewire
hooks. This is a separate trigger from "resync cannot resolve the drift"
below; check `layout_version` first.

**That installer re-run is not automatically the destructive path — its
safety differs per tool, and "fallback" should not be read as "destructive"
across the board:**

- **Repo Skills**: safe/idempotent. Verified going 0.10.0 → 0.11.2 across a
  `layout_version` bump (1 → 2) — the re-run added the new
  `.agents/skills/repo/` surface and respected existing hook wiring, with no
  uninstall step and no confirmation flag needed.
- **Anvil** and **kicad-tools**: already verified safe/idempotent (issue
  #135, below), independent of `layout_version` — a second installer run
  succeeds cleanly with no duplication.
- **Loom**: the one tool here where the installer re-run is *not* the plain
  path — its installer refuses a non-interactive reinstall over an existing
  `.loom/` and exits with an error instead, so a Loom `layout_version` bump
  falls back to resync (which will warn it cannot fully resolve the drift)
  rather than to a bare installer re-run. `--confirm-reinstall` (below) is
  Loom's genuinely destructive path — it is a different action from "the
  installer re-run" that Repo Skills, Anvil, and kicad-tools all perform
  safely, and the two must not be conflated under one "fallback" label.

#### Between the dry-run and the apply: flag repo-local modifications

**A path the dry-run would overwrite — `would update <rel>` (Loom) or
`would sync <path>` (Repo Skills) — that upstream never touched is a
repo-local modification about to be destroyed — diff the dry-run against
upstream before applying.** A resync rewrites managed files wholesale, so any
repo-local patch to one of them is silently reverted. That has already eaten
the same `.loom/roles/guide.md` patch three times in this repo, and the third
time the only thing that caught it was a session memory note — nothing in this
flow (repo#405). The signal was in the dry-run output every time, and reading
it costs one `git diff --name-only` per candidate file:

1. **Capture the dry-run's overwrite set.** Exit `2` means drift was found,
   and each tool spells its per-file records its own way (repo#1619):

   | record | Loom | Repo Skills |
   |---|---|---|
   | overwrite | `would update <rel>` | `would sync <path>` |
   | new file | `would create <rel>` | `would add <path>` |
   | retirement | `would remove <rel>` | `would drop <path>` |

   Only an overwrite can destroy local content — a new file has nothing to
   overwrite yet, and a retirement is the blind spot named below. A record may
   carry a parenthesised detail after the path (`would sync <path>  (execute
   bit missing)`); the path is the record's first whitespace-delimited field.
   The pointer blocks' version-token restamp (`would sync CLAUDE.md` or
   `AGENTS.md`) is dropped rather than captured: it rewrites one token inside
   the REPO-SKILLS marker block and preserves everything else in the file, and
   it has no source file for step 2 to map, so step 3 would read an ordinary
   version bump as a local modification. Run the same `$RESYNC` the preview
   ran — on the `tooling` shape that is Loom's staged form, without which its
   dry-run refuses — and read the dry-run's own exit status before filtering:
   in a pipeline it is `sed`'s `0` that survives, so a refused or failed
   dry-run reads as an **empty** flagged set, i.e. "no local modifications"
   (repo#1611). Anything but `0` (in sync) or `2` (drift) is no answer at
   all: report it and stop.

   ```bash
   ( cd "$LAND" && "${RESYNC[@]}" --dry-run ) > /tmp/update-tools-dryrun.txt 2>&1; rc=$?
   # 0 = in sync, 2 = drift found — both are answers. Anything else leaves the
   # flagged set UNKNOWN (not empty): stop, and show what the dry-run said.
   case "$rc" in
     0|2) ;;
     *)
       echo "ERROR: the resync --dry-run exited $rc — the local-modification set is unknown, not empty — stopping before the apply:" >&2
       sed 's/^/  /' /tmp/update-tools-dryrun.txt >&2
       exit 1 ;;
   esac
   sed -nE \
     -e '/^[[:space:]]*would sync[[:space:]]+(CLAUDE|AGENTS)\.md([[:space:]]|$)/d' \
     -e 's/^[[:space:]]*would (update|sync)[[:space:]]+([^[:space:]]+).*/\2/p' \
     /tmp/update-tools-dryrun.txt > /tmp/update-tools-would-update.txt
   ```

   Both streams are captured — Loom's refusal explains itself on stderr — and
   redirecting to a file already disables the script's ANSI colors, so the
   captured lines are plain paths; strip escapes yourself if you teed the run
   through a TTY.

2. **Map each `<rel>` back to a path in the source clone.** The two trees
   mirror each other, but the prefix is per tool and is documented in that
   tool's own resync script header — do not guess it:
   - **Loom** — `<rel>` is relative to `defaults/`: installed `roles/guide.md`
     <- `defaults/roles/guide.md`, installed `scripts/x.sh` <-
     `defaults/scripts/x.sh`.
   - **Repo Skills** — the header comment table in
     `scripts/repo/resync-installed.sh` gives the mapping, e.g. installed
     `.claude/commands/repo/<cmd>.md` <- `commands/repo/<cmd>.md`.

3. **Ask whether upstream actually changed that file** across the
   installed→HEAD range. `<installed-commit>` is the metadata `commit` field
   from step 1 (`loom_commit` for Loom's legacy inline shape), and the source
   clone was already brought to `origin/HEAD` by the `git -C <source> pull
   --ff-only` at the top of this step:

   ```bash
   git -C <source> diff --name-only <installed-commit>..origin/HEAD -- <source-path>
   ```

4. **Empty output means LOCAL MODIFICATION.** Upstream has not touched that
   file since the installed commit, yet the resync still wants to rewrite it —
   the only way both can be true is that the *installed* copy diverged
   locally. **Non-empty output is an ordinary upstream update**: leave it in
   the normal update list (the dry-run's `would update` / `would sync`
   records) and do not flag it. This is the distinction the whole check turns
   on; a genuine upstream change must never be reported as a local
   modification, or the flag becomes noise the operator learns to click
   through.

**A large `blocked` count right after an update-tools commit is usually a
subject mismatch, not real local edits.** If the dry-run reports most Loom files
as blocked (local-divergence guard, needs `--force`) and the last Loom update in
this repo was committed as `chore(tooling): update loom …` (the subject earlier
versions of this command prescribed), the guard failed to recognize that commit
as a resync, so it read every file in it as a local fix. The upstream-diff check
above tells the two apart: a genuinely modified file has no upstream change.
Future Loom updates use the recognized subject (step 5); see
rjwalters/loom#12618 for the content-based guard.

Report the flagged set as its own block **before** the confirmation prompt,
naming what would be lost:

```
LOCAL MODIFICATIONS — will be overwritten by resync
===================================================
  roles/guide.md   (upstream unchanged since <installed-commit>)
```

```bash
# Per flagged file, show exactly what the resync would destroy — the source
# copy that would be written vs the installed copy that would go away. The
# installed path is the resync's own destination for that <rel> (for Loom,
# $LAND/.loom/<rel>; for Repo Skills, the header table's destination):
git diff --no-index -- <source>/<source-path> "$LAND/<installed-path>"
```

**The confirmation prompt must list these files by name and offer three
choices for the affected tool**, not a bare yes/no:

- **apply and re-patch** — run the resync, then re-apply the local
  modification immediately (recipe below) and confirm in step 5 that it
  survived;
- **skip this tool** — leave it stale for this run and keep the local patch;
- **abort** — stop the whole update run.

Never fold a flagged tool into a blanket "update all?" confirmation: the
operator cannot consent to losing a patch they were never shown.

**Former recurring case in this repo — `.loom/roles/guide.md` (resolved).**
Through Loom 0.18.121 this file carried a repo-local
`preflight_refresh_docs_pr_exclude()` block (repo#280, restored by repo#391 and
again at the 0.18.121 resync) that upstream's `defaults/roles/guide.md` lacked,
and every resync stripped it. loom#6627 landed in Loom 0.18.130: upstream now
ships the equivalent `refresh_docs_pr_exclude_from_origin()` (same behavior,
different contract — it reads and rewrites `GUIDE_DOCS_PR_EXCLUDE` in place
instead of taking a positional argument), and
`commands/repo/tests/test-work-log-docs-pr-self-loop.sh` targets that name.
**Do not re-apply the old patch from history** — it would duplicate upstream's
logic. A flagged `roles/guide.md` from this point on means a *new* local
divergence and should be investigated, not re-patched. The recipe it replaces
is kept here only as the shape to use for any future genuine local patch:

```bash
git log --oneline -- .loom/roles/guide.md          # find <last-restoring-commit>
git show <last-restoring-commit> -- .loom/roles/guide.md | git apply
bash commands/repo/tests/test-work-log-docs-pr-self-loop.sh   # must pass again
```

**Two blind spots, so an empty flagged set is not proof nothing will be lost:**

- A file that upstream changed **and** carries a repo-local patch has a
  non-empty diff, so it is reported as an ordinary update. Step 5's
  net-negative-lines cross-check is the backstop for that case.
- Retirement lines — `would remove` (Loom) and `would drop` (Repo Skills), for
  a payload file retired upstream — delete the installed copy outright rather
  than rewriting it, so the filter in step 1 leaves them out: they are not
  overwrites, and there is no upstream copy to diff. If such a file holds
  repo-local content, save it before applying — the diff check above says
  nothing about it.

For **Loom specifically**, `--confirm-reinstall` is the **destructive
fallback**, used only when resync cannot resolve the drift (including a
`layout_version` bump — see above, since Loom's plain installer re-run is not
available as a middle option the way it is for the other three tools):

```bash
# Destructive — uninstalls the existing Loom payload before writing the new version.
# Inventory and back up project-owned Loom hooks, scripts, and agent configuration first.
<source>/install.sh --quick -y --confirm-reinstall <this-repo>
```

Confirm that separately with the user; do not escalate to it just because a
resync pass exited non-zero — see the re-run caveat first. This flag, and the
uninstall-then-reinstall it performs, is what "destructive" refers to
throughout this doc — it is **not** a description of the plain installer
re-run that Repo Skills, Anvil, and kicad-tools perform for a `layout_version`
bump (above), which is a normal, non-destructive, idempotent update for those
three.

**Anvil and kicad-tools rows verified correct as written (issue #135) — do not
re-investigate.** Unlike Loom, neither installer refuses a non-interactive
reinstall over an existing install, so `<source>/scripts/install-anvil.sh
<this-repo>` and `<source>/scripts/install-kct.sh <this-repo>` both succeed on
a second run and need no resync-equivalent or destructive-fallback split:

- **Anvil** (`2AMLogic/anvil` `scripts/install-anvil.sh`, checked at `8302890`):
  Stage 3's "active-install guard" only sets `UPGRADE=true` when `.anvil/`
  already exists and proceeds — no exit, no confirmation gate bypassed by
  `-y`. The installer's own `--help` text tells consumers to "re-run
  `install-anvil.sh .` from the anvil checkout" to upgrade.
- **kicad-tools** (`2AMLogic/kicad-tools` `scripts/install-kct.sh`, checked at
  `87561cf`): the header comment states outright "Re-running the installer is
  the upgrade/idempotency path: a second run with the same args adds no
  duplicate CLAUDE.md block and no duplicate dependency" — Stage 5 explicitly
  no-ops when the dependency is already present and up to date.

**Re-run caveat: `resync-installed.sh` syncs itself.** The script is part of the
`.loom/scripts/` payload it updates, so the copy that starts the run is the
*old* one. A stale copy carrying a bug can die partway through (observed going
0.16.0 → 0.18.0: `line 509: verb_past: unbound variable`) after it has already
written the newer script to disk. Re-running it once is expected to pick up the
freshly-synced copy and complete cleanly (in that case, 70 further files
updated). Treat a single failed pass as "retry once", not as a broken update or
a reason to reach for `--confirm-reinstall`.

If the source clone has local modifications or `--ff-only` fails, report it
and skip that tool rather than resolving on your own.

After updating, re-read each metadata file to confirm the new version and show
a summary of what changed (`git status --short`).

[contract]: https://github.com/2AMLogic/repo/blob/main/INSTALLER-CONTRACT.md
