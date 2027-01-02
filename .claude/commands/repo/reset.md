---
name: "reset"
description: "Return the repo to a clean baseline — review stale worktrees/branches/stashes, sync with remote, land back on the default branch"
domain: repo
type: command
user-invocable: true
---

# /repo:reset — Back to Baseline

The end-of-task ritual: review and prune stale git state, sync with the
remote, and land back on the default branch with a clean working tree. The
reversible steps (fetch, land on the default branch) run by default; nothing
irreversible — dropping a stash, deleting a branch or worktree — ever happens
without an explicit opt-in and the permanent-loss check.

## Usage

```
/repo:reset                    # Run the reversible baseline steps; keep all stashes, land on default
/repo:reset --ask              # Confirm each step before acting
/repo:reset --prune            # Also delete confirmed-safe branches/worktrees (after the loss check)
```

## Two halves

The steps below split cleanly in two, and naming the split matters because
callers can schedule the halves separately:

- **Sync-and-switch** (reversible — steps 1 and 4): the working-tree safety
  check, `git fetch --all --prune`, and landing on an up-to-date default
  branch. Nothing is removed.
- **Pruning** (gated — steps 2 and 3): stash review and branch/worktree
  review. These can permanently remove work, so they keep the explicit opt-in
  and the [[branches]] permanent-loss check.

Run standalone, `/repo:reset` always runs all four steps in order, exactly as
documented — this split changes nothing here. It exists because [[all]] may run
the **sync-and-switch half early** (before its Docs stage) when the current
branch is fully pushed and behind the default branch, so that its doc stages
don't edit a stale checkout; the pruning half still runs last there, with its
gates intact.

## Steps

### 1. Working tree safety check

Refresh the remote-tracking refs **before** looking at the tree, so the one
judgment call this command asks for is made against the current remote rather
than a picture up to three steps stale:

```bash
git fetch --all --prune
git status --porcelain --untracked-files=all
```

The fetch is read-only: it updates remote-tracking refs and drops the ones that
no longer exist on the remote. It moves no local branch, touches no index, and
rewrites no working-tree file, so it is safe ahead of the safety check and
changes none of this command's ordering guarantees. `--prune` now runs once,
here, instead of at step 4 — which also means the branch & worktree review in
step 3 sees already-pruned remote-tracking refs rather than pruning them
afterwards.

Use the explicit untracked mode even when local Git settings hide new files.
If `git status --porcelain --untracked-files=all` **exits non-zero**, stop and
report the error. A failed status prints nothing, which is neither clean nor
dirty — do not go on to step 2 on the strength of empty output. Check the exit
code, not just the text.

If the tree is clean (exit 0, empty output), this step is a no-op — go on to
step 2.

If the tree is dirty, stop and resolve it **first** — everything after this
step assumes no work can be lost. Before presenting the choice, gather what the
remote already knows about the dirty paths:

```bash
# The full dirty set — unstaged, staged, and untracked. `git diff --name-only`
# alone would miss the staged and untracked files that `git status --porcelain`
# reports as dirty, so an overlap check built on it under-reports silently.
dirty=$( { git diff --name-only
           git diff --cached --name-only
           git ls-files --others --exclude-standard; } | sort -u )

# Upstream context — only if the branch has one. A branch that was never
# pushed has no @{u}; skip these lines rather than erroring on it.
if git rev-parse --abbrev-ref --symbolic-full-name '@{u}' >/dev/null 2>&1; then
  ahead=$(git rev-list --count '@{u}..HEAD')
  behind=$(git rev-list --count 'HEAD..@{u}')
  # Incoming commits that touch one of those paths. Feed the pathspecs via
  # NUL-delimited xargs rather than an unquoted `-- $dirty`: bare word
  # splitting doesn't happen at all in zsh (the whole list becomes one
  # pathspec, matching nothing — a silent "no overlap") and breaks on any
  # path containing a space in every shell.
  overlap=""
  [ -n "$dirty" ] && overlap=$(printf '%s\n' "$dirty" | tr '\n' '\0' \
    | xargs -0 git log --oneline 'HEAD..@{u}' --)
fi
```

Show the changes **and** that upstream context, then ask:
- **Commit** them (offer to draft the commit)
- **Stash** them with a descriptive message — the recipe below, which covers
  the whole dirty set
- **Abort** the reset and leave everything as is

Report it like this, so the state that should drive the choice is on screen
when the choice is made:

```
Dirty tree: 1 file (mcp-loom/package-lock.json)
Upstream:   ahead 0, behind 7 (origin/main)
Incoming commits touching your dirty paths:
  880a4de  fix(version): sync mcp-loom/package-lock.json in version.sh bump/check
```

- **If `overlap` is non-empty**, say so explicitly and **steer to abort or
  inspect, not commit** — the remote may already carry this change, and
  committing it locally lands a redundant commit that then blocks the
  `--ff-only` pull at step 4. Offer to show the incoming commit
  (`git show <sha>`) so the two can be compared before deciding.
- **If `behind` is 0 or `overlap` is empty**, say that too — "no incoming
  commit touches your dirty paths" is exactly what makes commit or stash the
  safe answer.
- **If the branch has no upstream**, report that the fetch and prune ran but
  that there is nothing to compare against, and omit the ahead/behind and
  overlap lines entirely.

**If the operator chose Stash**, the stash has to hold the whole dirty set the
inventory reported — staged, unstaged **and** untracked — and the reset goes on
only once that is proven. A plain `git stash push` does neither. It leaves
untracked files where they are, and on a tree whose only changes are untracked
it prints `No local changes to save`, **exits 0 and creates no stash**, so the
command's exit code alone cannot tell a saved tree from an untouched one:

```bash
# Stash restores paths from HEAD and the index. Before the push, inspect
# paths removed from HEAD, on-disk obstructions, and assume-unchanged flags.
if ! (
  root=$(git rev-parse --show-toplevel) || exit 1
  cd -- "$root" || exit 1
  set -o pipefail
  path_match=literal
  ignore_case=$(git config --bool --default false core.ignoreCase) || exit 1
  if [[ $ignore_case == true ]]; then path_match=literal,icase; fi
  { git diff --cached --no-renames --name-only --diff-filter=DT -z HEAD -- &&
    git ls-files --killed --directory -z; } |
  while IFS= read -r -d '' tracked_path; do
    # A file or symlink can also be in the way of a tracked descendant.
    obstruction=${tracked_path%/}
    parent=$obstruction
    while [[ $parent == */* ]]; do
      parent=${parent%/*}
      if [[ ! -d $parent || -L $parent ]]; then obstruction=$parent; fi
    done
    [[ -e $obstruction || -L $obstruction ]] || continue
    ignored=$(git --no-literal-pathspecs ls-files --others --ignored --exclude-standard \
      -- ":($path_match)$obstruction") || exit 1
    if [[ -n $ignored ]]; then
      printf 'ERROR: stash could overwrite ignored work:\n%s\n' "$ignored" >&2
      exit 1
    fi
    # Git does not enumerate the contents of an embedded repository.
    if [[ -d $obstruction && ! -L $obstruction ]]; then
      nested=$(find "./$obstruction" -name .git -prune -print) || exit 1
      if [[ -n $nested ]]; then
        printf 'ERROR: stash could replace a directory containing a repository:\n%s\n' "$nested" >&2
        exit 1
      fi
    fi
  done || exit 1

  # Lowercase tags from ls-files -v indicate assume-unchanged. Git can
  # restore these files from HEAD without recording their local contents.
  git ls-files -v -z |
  while IFS= read -r -d '' index_entry; do
    case "$index_entry" in
      [abcdefghijklmnopqrstuvwxyz]\ *)
        printf 'ERROR: cannot verify stash safety for assumed-unchanged path:\n%s\n' "${index_entry:2}" >&2
        exit 1
        ;;
    esac
  done
); then
  echo "ERROR: cannot safely stash this tree; stopping before the stash push." >&2
  exit 1
fi

# --include-untracked adds the untracked files to the stash. Never -a / --all:
# ignored files are not in the dirty inventory and stay where they are.
if ! git stash push --include-untracked -m "<descriptive message>"; then
  echo "ERROR: git stash push failed — the dirty set may not be saved; stopping before steps 2-4." >&2
  exit 1
fi

# Prove the tree is clean before going on. Check the exit code, not just the
# text: a failed status prints nothing, which is neither clean nor dirty.
rc=0; wt_status=$(git status --porcelain --untracked-files=all 2>/dev/null) || rc=$?
if [ "$rc" -ne 0 ]; then
  echo "ERROR: git status exited $rc after the stash — tree state unknown; stopping before steps 2-4." >&2
  exit 1
fi
if [ -n "$wt_status" ]; then
  echo "ERROR: stash incomplete — still dirty, stopping before steps 2-4:" >&2
  printf '%s\n' "$wt_status" >&2
  exit 1
fi
```

An `ERROR:` line from this block **stops the reset here**: no stash review, no
branch or worktree pruning, no branch switch. Report the message along with the
paths it names, leave the tree exactly as it is, and hand the choice back to
the operator — commit the changes, resolve what git would not stash (an
untracked nested repository, say), or abort. Never work around it with
`git stash -a`, `git clean`, `git checkout --` or `git reset --hard`. No
`ERROR:` line is the proof: every path in the inventory is now in the new
`stash@{0}`, which step 2 reviews like any other, and the ignored files are
still on disk. If a tracked path would overwrite ignored work, the preflight
reports the collision before creating a stash. It also refuses to stash when
a tracked path has the assume-unchanged flag: Git's status and stash may omit
local edits to that path, and restoring HEAD can overwrite those edits.
Ask the operator to inspect the named path and decide how to proceed.

NEVER discard changes. `git checkout --`, `git reset --hard`, and `git clean`
on tracked modifications are off the table unless the user explicitly asks.

### 2. Stash review

```bash
git stash list --format='%gd %cr %gs' || exit 1
```

For each stash, report its age and run the preview below with its listed
reference in place of `<ref>`. The first two parents hold the original HEAD and
the saved index. The stash commit records the working tree. A third parent,
when present, holds the untracked files. Show each part separately so a path
can appear in more than one part.

```bash
parents=$(git rev-list --parents --no-walk '<ref>' --) || exit 1
read -r stash base index untracked <<< "$parents" || exit 1

printf '%s\n' 'Saved index:'
git diff --stat --no-relative "$base" "$index" -- || exit 1
printf '%s\n' 'Working-tree changes since staging:'
git diff --stat --no-relative "$index" "$stash" -- || exit 1
if [ -n "$untracked" ]; then
  printf '%s\n' 'Untracked files:'
  git ls-tree -r --full-tree --name-only "$untracked" || exit 1
fi
```

If listing or inspecting a stash fails, keep the stash, report the error,
and stop the reset before offering Drop or proceeding to pruning.

A stash is unique work and dropping it is irreversible, so **keep every stash
by default** — just report them (flagging any older than 30 days as likely
droppable). Only under `--ask` ask per stash whether to **apply**, **drop**,
or **keep**. Never auto-drop, regardless of flags.

### 3. Branch & worktree review

Run the full [[branches]] classification (PROTECTED / merged-PR / closed-issue
/ orphaned-automation / UNKNOWN, plus stale worktrees). With `--prune`, delete
the SAFE TO DELETE category after presenting it; otherwise ask. Either way,
[[branches]]' **permanent-loss check** applies — a branch whose *content* is
found nowhere else, or a worktree with uncommitted changes, is never removed
automatically, so nothing here can permanently destroy work.

Carry [[branches]]' per-branch **tag** through into the report below: it names
which check cleared each branch, so "landed (squash)" stays visibly distinct
from "no unique commits" and from work kept because it exists nowhere else. Two
consequences worth stating plainly, both from [[branches]] step 5:

- On a squash-merging repo `git branch -d` refuses every landed branch, so the
  deletion of a `landed (...)` branch legitimately uses `-D`.
- Never reach for `-D` to work around a refusal that step 5 did **not** already
  clear — `-D` deletes unmerged work just as readily, and a `unique work` or
  `unverifiable` tag means the refusal was right.

### 4. Sync with remote

Remote-tracking refs were already refreshed and pruned in step 1, and `git pull
--ff-only` fetches again on its own, so no standalone `git fetch --all --prune`
runs here. Return to the default branch and fast-forward it:

```bash
default=$(git symbolic-ref --short refs/remotes/origin/HEAD | sed 's|origin/||')
git checkout "$default"
git pull --ff-only
```

If `git checkout` fails with `fatal: '<default>' is already used by worktree at
'<path>'`, the default branch is checked out in another worktree (exit 128, HEAD
unchanged) — the ordinary case in a Loom-managed repo, which keeps a worktree
per issue. Nothing moved and nothing is at risk: name that cause and the
worktree holding the branch, and finish the run from where you are rather than
reporting a generic failure.

If `--ff-only` fails, the checkout already landed, so the run is now *on* the
local default branch and it has diverged from the remote — say so, report the
divergence (`git log --oneline @{u}..HEAD` and `HEAD..@{u}`) and ask how to
proceed. Do not rebase or force anything on your own.

### 5. Final state report

```
RESET COMPLETE
==============
Branch:    main (up to date with origin/main)
Tree:      clean
Stashes:   1 kept (stash@{0}: "wip: quantizer experiment", 3 days old)
Branches:  4 deleted, 2 UNKNOWN kept
             fix/123-parser-crash — landed (squash), merged PR #150 (2026-06-28)
             fix/88-null-deref — landed (squash), content-verified (merge-tree)
             feature/issue-77 — landed (squash), patch-id equivalent (git cherry)
             wt/agent-3 — no unique commits
             experiment-a — KEPT: unique work: 3 commits found nowhere else
             spike/cache — KEPT: unverifiable: forge lookup failed (rate limited)
Worktrees: 1 removed (../repo-wt-fix123)
```

List anything intentionally left behind so nothing is silently forgotten. A
deleted branch with no tag, or a bare `N deleted` count, is a reporting bug: the
tag is how an operator confirms after the fact that squash-landed work — not
unique work — is what went away.

## Related

- Filesystem clutter (build artifacts, caches, temp files) is [[tidy]]'s job —
  offer to run it after the reset if the inventory looked messy
- Deep branch analysis and its safety rules live in [[branches]]
