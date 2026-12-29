# Branch audit — deletion (step 5c)

`/repo:branches --prune` and `/repo:reset --prune` use this block to delete
branches that passed the permanent-loss check.

## Establish exclusive worktree access

A switch can release its index lock, run `post-index-change`, and only then
publish its new `HEAD`. During the hook an idle and a switching worktree can
have identical refs, index and files. Git has no checkout lock that prune can
take for this whole interval.

Establish who can change **any** worktree of this clone as part of the existing
prune confirmation. In a private checkout, the owner must have drained worktree
writers and keep them stopped through pruning. A shared runner can instead
serialize its writers. Each takes the directory lock
`$common/repo-worktree-write.lock` with `mkdir` **before starting Git**, and
removes it with `rmdir` after Git exits. This includes checkout, rebase, bisect,
adding or removing worktrees, and changing a branch's upstream or a remote's
fetch refspecs. An existing maintenance lease covering all
such writers for the whole prune also suffices.

Only inside that window or runner, supply `REPO_PRUNE_WORKTREE_SCOPE` as the
physical, absolute Git common directory of this clone to the deletion call.
Resolve it with `git rev-parse --git-common-dir` followed by `pwd -P` from
that directory. Keep the assignment local to the invocation. An ordinary Git client ignores the directory
lock. If an editor, shell, agent or another host can still start an
uncoordinated writer, leave the scope unset and report KEEP. A branch-deletion
confirmation, a worktree listing or an idle process snapshot alone cannot
establish this scope.

## The block

Run this in one call per SAFE record, with its step 1 branch assignment, its
original `<branch-sha>`, the `<delete-flag>` for its tag (`-d` for
`no unique commits`, `-D` for a `landed` tag), and `<common-dir>` filled with
the physical common Git directory that `REPO_PRUNE_WORKTREE_SCOPE` carries.

```bash
(
  keep_branch() {
    printf 'KEEP %s: %s\n' "$branch" "$1" >&2
    exit 1
  }

  can_inspect_dir() {
    [ -d "$1" ] && [ -r "$1" ] && [ -x "$1" ]
  }

  has_line() {
    [[ $'\n'"$1"$'\n' == *$'\n'"$2"$'\n'* ]]
  }

  # Fill each placeholder here, once. Everything below reads the variables.
  delete_flag='<delete-flag>'
  branch_sha='<branch-sha>'
  case $delete_flag in
    -d|-D) ;;
    *) keep_branch 'unverifiable: the delete mode must be -d or -D' ;;
  esac
  # The command guard cannot follow a variable to an rm target and denies the
  # whole call (repo#1622), so every lock is removed under the common Git
  # directory spelled out as a literal below: the physical path that
  # REPO_PRUNE_WORKTREE_SCOPE carries.
  release_lock() {
    rm -f -- '<common-dir>'/"$1"
  }
  ref="refs/heads/$branch"
  if ! current_tip=$(git show-ref --verify --hash "$ref") ||
     [ "$current_tip" != "$branch_sha" ]; then
    keep_branch 'unverifiable: branch tip changed or could not be read'
  fi
  # git worktree list reports a symbolic HEAD by its final target only.
  symref_status=0
  git symbolic-ref -q "$ref" >/dev/null || symref_status=$?
  [ "$symref_status" -eq 1 ] ||
    keep_branch 'unverifiable: a symbolic ref, or could not tell whether it is one'
  if ! common=$(git rev-parse --git-common-dir) || [ -z "$common" ] ||
     ! common=$(CDPATH= cd "$common" && pwd -P); then
    keep_branch 'unverifiable: cannot locate the common git dir'
  fi
  # Prove the literal names the directory git just answered with, before any
  # lock depends on it: a file written through the variable must vanish through
  # the literal. A stray lock would outlive the run.
  probe="repo-branch-prune.probe.$$"
  : > "$common/$probe" || keep_branch 'unverifiable: cannot write the common git dir'
  release_lock "$probe"
  if [ -e "$common/$probe" ]; then
    printf 'The probe file %s is left in place; remove it by its literal path.\n' "$common/$probe" >&2
    keep_branch 'unverifiable: the literal in release_lock does not name the common git dir'
  fi
  [ "${REPO_PRUNE_WORKTREE_SCOPE:-}" = "$common" ] ||
    keep_branch 'unverifiable: exclusive access to all worktrees is not established'
  # Each lock file holds this token; a lock is released only while it still
  # does. The token also names the ref lock's fifo, under the common dir.
  lock_token="$$-$RANDOM"
  ref_lock="repo-branch-prune.$lock_token"
  writer_lock="$common/repo-worktree-write.lock"
  owns_writer_lock=false
  held_locks=()
  release_prune_locks() {
    for held in ${held_locks[@]+"${held_locks[@]}"}; do
      lock="$common/$held"
      if [ -f "$lock" ] && [ ! -L "$lock" ] &&
         IFS= read -r lock_owner < "$lock" && [ "$lock_owner" = "$lock_token" ]; then
        release_lock "$held"
      fi
    done
    if [ "$owns_writer_lock" = true ]; then rmdir "$writer_lock"; fi
    release_lock "$ref_lock"
  }
  trap release_prune_locks EXIT
  trap 'exit 1' HUP INT TERM

  mkdir "$writer_lock" 2>/dev/null ||
    keep_branch 'unverifiable: worktree writer active or writer lock unavailable'
  owns_writer_lock=true

  # git worktree list can exit 0 while omitting what it cannot read.
  shopt -s nullglob dotglob
  gitdirs=("$common")
  if [ -e "$common/worktrees" ] || [ -L "$common/worktrees" ]; then
    can_inspect_dir "$common/worktrees" ||
      keep_branch 'unverifiable: cannot read the linked worktree directory'
    gitdirs+=("$common"/worktrees/*)
  fi
  for gitdir in "${gitdirs[@]}"; do
    can_inspect_dir "$gitdir" ||
      keep_branch 'unverifiable: cannot inspect a worktree git dir'
    head=$(cat "$gitdir/HEAD") || keep_branch 'unverifiable: cannot read a worktree HEAD'
    [[ $head == 'ref: refs/'* || $head =~ ^[0-9a-f]{40,}$ ]] ||
      keep_branch 'unverifiable: unrecognized worktree HEAD'
    for state in rebase-merge rebase-apply; do
      dir="$gitdir/$state"
      [ -e "$dir" ] || [ -L "$dir" ] || continue
      can_inspect_dir "$dir" ||
        keep_branch "unverifiable: cannot inspect worktree state ($state)"
    done
  done

  # A switch can hold the index lock before it publishes the new HEAD.
  for gitdir in "${gitdirs[@]}"; do
    [ -d "$gitdir" ] || continue
    lock="$gitdir/index.lock"
    if [ -e "$lock" ] || [ -L "$lock" ] ||
       ! (set -o noclobber; printf '%s\n' "$lock_token" > "$lock") 2>/dev/null; then
      keep_branch 'unverifiable: a worktree index is locked or could not be locked'
    fi
    held_locks+=("${lock#"$common"/}")
  done
  worktrees=$(git worktree list --porcelain) ||
    keep_branch 'unverifiable: git worktree list failed'
  if has_line "$worktrees" "branch $ref"; then keep_branch 'checked out in a worktree'; fi
  listed=0
  described=0
  while IFS= read -r line; do
    case "$line" in
      'worktree '*) listed=$((listed + 1)) ;;
      'branch '*|detached|bare) described=$((described + 1)) ;;
    esac
  done <<< "$worktrees"
  [ "$listed" -eq "${#gitdirs[@]}" ] && [ "$described" -eq "$listed" ] ||
    keep_branch 'unverifiable: incomplete worktree inventory (see git worktree prune)'
  for gitdir in "${gitdirs[@]}"; do
    for state in rebase-merge/head-name rebase-apply/head-name rebase-merge/update-refs BISECT_START; do
      file="$gitdir/$state"
      [ -e "$file" ] || [ -L "$file" ] || continue
      contents=$(cat "$file") || keep_branch "unverifiable: cannot read worktree state ($state)"
      case "$state" in
        rebase-merge/update-refs)
          if has_line "$contents" "$ref"; then
            keep_branch 'a rebase will update it in a worktree'
          fi ;;
        BISECT_START)
          if [ "$contents" = "$branch" ] || [ "$contents" = "$ref" ]; then
            keep_branch 'a bisect on it is in progress in a worktree'
          fi ;;
        *)
          [ "$contents" != "$ref" ] || keep_branch 'a rebase on it is in progress in a worktree' ;;
      esac
    done
  done

  # Absent means no loose ref file, seen through directories we can inspect.
  ref_file_is_absent() {
    local path=$common rest=$1
    while [[ $rest == */* ]]; do
      can_inspect_dir "$path" || return 1
      path=$path/${rest%%/*}
      rest=${rest#*/}
      [ -e "$path" ] || [ -L "$path" ] || return 0
    done
    can_inspect_dir "$path" || return 1
    path=$path/$rest
    [ ! -L "$path" ] && { [ ! -e "$path" ] || [ -d "$path" ]; }
  }

  merge_check=
  config_lock=
  if [ "$delete_flag" = -d ]; then
    # git branch --set-upstream-to and git config honor this lock, so the
    # upstream setting cannot change between this read and the delete.
    if [ -L "$common/config" ] ||
       ! (set -o noclobber; printf '%s\n' "$lock_token" > "$common/config.lock") 2>/dev/null; then
      keep_branch 'unverifiable: the repository config is locked or could not be locked'
    fi
    config_lock=config.lock
    held_locks+=("$config_lock")

    rows=$(git for-each-ref --format='%(refname)%09%(upstream)' -- "$ref") ||
      keep_branch 'unverifiable: upstream lookup failed'
    listed_candidate=false
    upstream=
    while IFS=$'\t' read -r name target; do
      if [ "$name" = "$ref" ]; then
        listed_candidate=true
        upstream=$target
      fi
    done <<< "$rows"
    [ "$listed_candidate" = true ] ||
      keep_branch 'unverifiable: upstream lookup did not list the branch'
    merge_ref=HEAD
    if [ -n "$upstream" ]; then
      upstream_status=0
      git show-ref --verify --quiet -- "$upstream" || upstream_status=$?
      case $upstream_status in
        0) merge_ref=$upstream ;;
        1)
          ref_file_is_absent "$upstream" ||
            keep_branch 'unverifiable: cannot tell whether the upstream exists'
          # With no old value, verify requires that the ref still not exist.
          merge_check="verify $upstream"$'\n' ;;
        *) keep_branch 'unverifiable: upstream lookup failed' ;;
      esac
    fi
    merged_into=$(git show-ref --head --verify --hash -- "$merge_ref") ||
      keep_branch 'unverifiable: cannot resolve the exact merge target'
    git merge-base --is-ancestor "$branch_sha" "$merged_into" || {
      [ "$?" -eq 1 ] || keep_branch 'unverifiable: merge check failed'
      keep_branch "not merged into $merge_ref, which -d requires"
    }
    merge_check+="verify $merge_ref $merged_into"$'\n'
  fi
  # One transaction: the delete happens only if the merge target is unmoved
  # and a missing upstream is still missing.
  if ! delete_error=$(printf '%soption no-deref\ndelete %s %s\n' "$merge_check" "$ref" "$branch_sha" |
       git update-ref -m 'repo: prune branch' --stdin 2>&1); then
    keep_branch "unverifiable: could not delete the reviewed tip, or the merge target changed ($delete_error)"
  fi
  # Config cleanup below needs git to take this lock itself.
  [ -z "$config_lock" ] || release_lock "$config_lock"

  remove_and_check_branch_config() {
    config_keys=$(git config --local --no-includes --name-only --list) || return 1
    while IFS= read -r key; do
      if [ "${key%.*}" = "branch.$branch" ]; then
        git config --local --remove-section "branch.$branch" || return 1
        break
      fi
    done <<< "$config_keys"

    # A later branch of the same name would inherit repository settings from
    # includes and config.worktree files, even in other linked worktrees.
    for gitdir in "${gitdirs[@]}"; do
      [ -d "$gitdir" ] || continue
      config_keys=$(git --git-dir="$gitdir" config --includes --show-scope --name-only --list) || return 1
      while IFS=$'\t' read -r scope key; do
        case "$scope" in
          local|worktree)
            if [ "${key%.*}" = "branch.$branch" ]; then
              printf 'Branch settings remain in %s (%s scope).\n' "$gitdir" "$scope" >&2
              return 1
            fi ;;
        esac
      done <<< "$config_keys"
    done
  }

  clean_deleted_branch_config() (
    # Keep the name locked with a prepared verification of an absent ref.
    mkfifo "$common/$ref_lock" || return 1
    exec 4< <(git update-ref --stdin < "$common/$ref_lock")
    exec 3> "$common/$ref_lock" || return 1
    printf 'start\noption no-deref\nverify %s\nprepare\n' "$ref" >&3 || return 1
    IFS= read -r response <&4 && [ "$response" = 'start: ok' ] &&
      IFS= read -r response <&4 && [ "$response" = 'prepare: ok' ] || return 1

    cleanup_status=0
    remove_and_check_branch_config || cleanup_status=$?
    printf 'abort\n' >&3 && IFS= read -r response <&4 && [ "$response" = 'abort: ok' ] || return 1
    return "$cleanup_status"
  )

  if ! clean_deleted_branch_config; then
    printf 'PARTIAL %s: deleted reviewed ref (was %s). Branch config cleanup could not finish safely.\n' \
      "$branch" "$branch_sha" >&2
    exit 2
  fi
  printf 'DELETED %s (was %s)\n' "$branch" "$branch_sha"
)
```

A changed or missing ref invalidates the verdict. Report KEEP and rerun the
loss check from the resolver before any later attempt. The `git update-ref
--stdin` transaction compares the ref with `<branch-sha>` under the same lock it
uses to delete it. A move to a different commit before deletion leaves that
commit and its ref in place.

## Worktree, merge and config checks

- The repository-wide writer lock covers the occupancy checks, ref deletion and
  config cleanup. A busy or stale lock returns KEEP. Only its owner releases it.
  The block also holds the existing worktrees' index locks through the scan
  and ref deletion. A busy index keeps the branch, including when `git switch`
  is paused in a checkout filter and has yet to update `HEAD`.
- The inventory must be complete. Every Git directory and rebase state
  directory must be readable, each `HEAD` must be readable and recognizable,
  and `git worktree list` must describe exactly one worktree per Git directory,
  each with a branch, `detached` or `bare`. Anything else returns KEEP.
- A symbolic branch ref is always kept: the listing names only the final target
  of a worktree's `HEAD`, so a checkout through that ref is not visible.
- The worktree inventory identifies checked-out branches. Each worktree's Git
  directory records its rebase branch (`rebase-merge/head-name` or
  `rebase-apply/head-name`), pending `rebase --update-refs` targets
  (`rebase-merge/update-refs`), and bisect branch (`BISECT_START`). All of these
  reserve their branches.
- For `-d`, the tip must be reachable from the configured upstream, or from
  `HEAD` when the upstream is established to be absent. A failed query, a
  listing without the candidate, or a ref path that cannot be inspected keeps
  the branch. The deleting transaction verifies the target at the commit just
  judged, and on the `HEAD` fallback that the upstream still does not exist, so
  a fetch or other ref update in between keeps the branch.
- For `-d`, the block holds the repository's `config.lock` from the upstream
  query through deletion. `git branch --set-upstream-to` is refused meanwhile;
  an existing lock keeps the branch. Settings in included or worktree config
  files are not covered by that lock, only by the writer exclusion above.
- The index locks are released through `release_lock` — under `<common-dir>`
  spelled out as a literal — and only while each still holds this run's token.
  The prepared verification's fifo, `repo-branch-prune.<token>`, is created
  under the common dir and removed the same way. A run that is killed leaves
  whatever it held, as it always did a lock file; remove the leftovers by
  their literal paths.
- A delete mode other than `-d` or `-D`, including an unfilled placeholder,
  keeps the branch.
- After deletion, a prepared `git update-ref` verification locks the ref name
  while it is absent. The block removes local `branch.<name>.*` settings under
  that lock. If the name has been reused or cleanup fails, report `PARTIAL`
  (exit 2) so the operator sees that the reviewed ref was deleted and cleanup
  could not finish safely.

Cleanup checks effective repository-local and worktree settings in the main
and linked worktrees, including active config includes. Settings left in those
scopes produce `PARTIAL` and remain available for inspection.

## Guard note

> **Guard note.** The destructive-command guard (default `guards.rmScope=repo`)
> denies an `rm` whose target it cannot resolve to a path
> (`rm-scope-unresolved-var`) and fails the whole Bash call closed, so a lock
> released through a variable (`rm -f -- "$lock"`) never ran at all: nothing
> was deleted, and `/repo:branches --prune` stopped at every record
> (repo#1622). `release_lock` therefore spells `<common-dir>` out as a
> literal, which the guard judges like any other path: inside the repository it
> is allowed, outside it is denied (`rm-scope-outside-repo`), and the block
> itself keeps the branch unless the literal names the directory git answers
> with. Do not fold the literal back into a variable.
>
> A repository that holds a Loom-managed worktree is denied as well, whatever
> `<common-dir>` says: the Bash write-confinement guard treats the common Git
> directory as the main checkout and refuses the block's lock writes
> (`worktree-write-confinement-unresolved-var`). The block cannot run from a
> builder's issue worktree. Run it from a session with
> `guards.worktreeIsolation` off, or when no managed worktree exists.

## Reading a `-d` refusal

> **`git branch -d` is not the classifier — and `-D` is not the fix.**
> On a squash-merging repo `-d` refuses *every* landed branch, because squashing
> makes the branch's original commits unreachable from `<default>` forever. Git's
> hint text on that refusal literally suggests re-running with `-D`, and taking
> the hint is the inverse failure: `-D` ignores merge state entirely and deletes
> genuinely unmerged work just as happily. One refuses everything, the other
> refuses nothing; **neither can tell "landed" from "lost"** — that is what step 5
> is for. Escalate to `-D` only for a branch step 5 tagged `landed (...)`. If the
> tag is `unique work` or `unverifiable`, the `-d` refusal is correct: leave the
> branch alone and let a human look at it. The block gives a `no unique commits`
> branch the same refusal when its tip is reachable from neither its upstream
> nor `HEAD` — that is `git branch -d`'s own answer, the branch stays, and `-D`
> is not the answer for it either.
