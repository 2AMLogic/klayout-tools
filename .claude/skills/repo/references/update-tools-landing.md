# `/repo:update-tools` Reference — Landing (step 5)

Companion to `commands/repo/update-tools.md` (steps 4–5). Read item 1 in step 4, before applying the update, then finish the remaining landing procedure in step 5. The default landing behavior and explicit confirmation for pushing the `tooling/…` branch stay inline in the command.

1. **Isolate the installer's footprint.** Snapshot `$LAND`'s working tree
   *before* running the installer so a pre-existing dirty tree is never folded
   into the update commit (a direct update's rule; Loom's staged form needs no
   snapshot — see below). **Use a literal, spelled-out scratch path — never a
   `$(mktemp)`-assigned shell variable — as the `>` redirect target.** In a
   Loom-managed repo the destructive-write guard denies a write whose target
   is an unexpanded shell variable outright, because it cannot statically
   resolve where the write lands (fail-closed, #4921/#4178); a literal path
   sidesteps that ambiguity entirely, so do not "clean this back up" into
   `$pre`/`$post`/`$changed` variables for readability. Prefer the session's
   own scratchpad directory when the agent has one; otherwise spell out a
   `/tmp/...` path directly:

   In step 4, after confirmation and before applying each tool's update, run:

   ```bash
   if [ "$APPLY" = "$LAND" ]; then
     git -C "$LAND" status --porcelain --untracked-files=all | sed 's/^...//' | sort > /tmp/update-tools-pre.txt
   fi
   ```

   After the updater runs, continue in step 5 with the saved pre-update list.
   `$APPLY` is the checkout the updater **wrote into** — `$LAND` itself for
   every tool except Loom's on the `tooling` shape, where the resync was
   staged through `--output` into a disposable worktree (step 4's resync
   block). The footprint is read from that checkout and from nowhere else:

   - **A direct update in `$LAND`** keeps `post − pre`, exactly as before.
   - **Loom's staged update** needs no subtraction. `$APPLY` is a fresh
     detached checkout of `$LAND`'s HEAD, so everything dirty in it *is* this
     apply's output — its own status is the footprint, complete. A path that
     `$LAND` also has dirty is exactly where a local edit and the upstream
     change overlap: the old `post − pre` dropped it from the commit and
     discarded the upstream change while reporting success (repo#1614). The
     local edit stays in `$LAND`, untouched, and it is the fast-forward below
     that refuses the overlap.

   Each snapshot spells out `--untracked-files=all`: a bare `status
   --porcelain` obeys the operator's `status.showUntrackedFiles`, and set to
   `no` it hides every file the installer just created — the commit landed
   without it and the run reported success (repo#1616).

   ```bash
   if [ "$APPLY" != "$LAND" ]; then
     # Staged Loom: a fresh checkout, so its own status is the whole footprint.
     # But a checkout hook may have STAGED content when that checkout was
     # created, and Loom withholds its own commit recipe when the index
     # differs from HEAD (repo#1622). `git add` would stage the update on top
     # of it — replacing a staged version of any path the update touches —
     # and `git commit` carries whatever is staged. So the index must still
     # be HEAD's before anything is staged.
     index_state=0
     git -C "$APPLY" diff --cached --quiet --no-ext-diff --ignore-submodules=none HEAD -- || index_state=$?
     if [ "$index_state" -eq 1 ]; then
       echo "ERROR: the staging worktree $APPLY already holds STAGED changes that are not this update's — a checkout hook left them. Nothing was staged or committed, and $APPLY is kept. Inspect its index (git -C $APPLY diff --cached) and working tree (git -C $APPLY diff); commit the update there by hand, or unstage the hook's paths and re-run step 5 from this block." >&2; exit 1
     elif [ "$index_state" -ne 0 ]; then
       echo "ERROR: the index of the staging worktree $APPLY could not be compared with HEAD (git diff --cached exited $index_state). Nothing was staged or committed, and $APPLY is kept — inspect it (git -C $APPLY status --untracked-files=all)." >&2; exit 1
     fi
     git -C "$APPLY" status --porcelain --untracked-files=all | sed 's/^...//' | sort > /tmp/update-tools-changed.txt
   else
     git -C "$APPLY" status --porcelain --untracked-files=all | sed 's/^...//' | sort > /tmp/update-tools-post.txt
     # Paths the installer actually changed = post minus pre:
     comm -13 /tmp/update-tools-pre.txt /tmp/update-tools-post.txt > /tmp/update-tools-changed.txt
   fi
   # Stage ONLY those paths — never `git add -A`:
   git -C "$APPLY" add -- $(cat /tmp/update-tools-changed.txt) \
     || { echo "ERROR: could not stage the updater's footprint in $APPLY — nothing was committed; inspect it." >&2; exit 1; }
   ```

   Stage **only** those paths — the block's last line — never
   `git add -A`. If `/tmp/update-tools-changed.txt` is empty the installer was
   a no-op: report "already current" and skip the commit for that tool — the
   tooling block below does both itself, and on Loom's staged path also drops
   the now-idle staging worktree with a plain `worktree remove`, which
   refuses one that is not clean instead of discarding it.

   On the staged path the block first requires the staging index to still be
   `HEAD`'s (repo#1622). A checkout hook may have staged content when the
   staging worktree was created, and Loom withholds its own commit recipe for
   exactly that index. `git add` used to stage the update on top of it and
   `git commit` carried whatever was staged: the hook's content rode along in
   the update commit, and a staged version of a path the update touches was
   replaced. The block now stops instead: nothing staged, nothing committed,
   the staging worktree kept and named. Inspect its index
   (`git -C "$APPLY" diff --cached`) against its working tree
   (`git -C "$APPLY" diff`), then commit the update there by hand, or unstage
   the hook's paths and re-run the block.

   **For a direct update this recipe is unchanged whether step 4 ran a resync
   or a full installer re-run for a `layout_version` bump** — `post − pre`
   captures whatever the installer actually touched either way, moved/new/
   rewired files included; a real Repo Skills `layout_version` re-run staged
   39 files this way with no change to the recipe itself.

2. **Cross-check the flagged set before committing.** Staging is the last point
   at which a dropped repo-local patch is still cheap to recover, so show the
   per-file diffstat and the net line delta of everything the installer
   touched:

   ```bash
   git -C "$APPLY" diff --stat --cached -- $(cat /tmp/update-tools-changed.txt)
   # Net line delta per changed file (added - removed), most-negative first —
   # a resync that dropped a local patch shows up as a large negative number:
   git -C "$APPLY" diff --numstat --cached -- $(cat /tmp/update-tools-changed.txt) \
     | awk '{printf "%+d\t%s\n", $(1) - $(2), $(3)}' | sort -n
   ```

   **Any file from step 4's `LOCAL MODIFICATIONS` set whose net delta is
   negative must be called out by name in the landing summary** — e.g.
   `roles/guide.md: -81 lines — flagged local modification was overwritten;
   re-apply before committing`. Never let it land silently. If the operator
   chose *apply and re-patch*, re-apply the patch **now**, before the commit,
   and re-run the two commands above until that file is no longer
   net-negative; if the patch will not re-apply cleanly, stop and report
   rather than committing the loss.

   A net-negative file that was **not** in the flagged set is normally a
   genuine upstream trim — mention it in the summary, but it needs no action.
   If step 4 flagged nothing, say so explicitly ("no repo-local modifications
   flagged") so the absence is a reported result rather than an unasked
   question.

   On Loom's staged path the staged set is the staging checkout's whole
   status, so this is also where a path that is *not* the update's would show
   — one a checkout hook left behind when the staging worktree was created
   (the resync warns when it sees such paths, and its own printed `git add`
   leaves them out). Unstage it before the commit (`git -C "$APPLY"
   restore --staged -- <path>`); never let it ride along in the update commit,
   and never widen the staging to `git add -A`.

3. **Commit + land on the checkout step 4 selected — without ever committing
   straight to the default branch.**

   A confirmed bump is safe to fast-forward-merge into *local* `$DEFAULT` on an
   unprotected repo (the `default` shape, unchanged below). But when
   `<this-repo>`'s default branch carries a PR-required ruleset or legacy
   branch protection, that local merge is a dead end: the resulting commit
   cannot be pushed straight to `$DEFAULT`, and the only way out by hand is to
   cherry-pick it onto a fresh branch off `origin/$DEFAULT`, open a PR, and
   reset local `$DEFAULT` afterwards (repo#530). That is why step 4 selected
   the checkout *before* the update ran: on the `tooling` shape the updater,
   the footprint snapshot and the commit all happen in the worktree — for
   Loom, in the `--output` staging worktree its resync wrote into, whose
   commit the block below fast-forwards onto the tooling branch — so neither
   local `$DEFAULT` nor the feature branch the run started on is ever written
   to, and for Loom nor is the primary checkout. Exactly one of the three
   blocks below fires, keyed on `$LAND_SHAPE`:

   ```bash
   MSG="chore(tooling): update <tool> <old>→<new>"
   # Commit-drift update (version identical on both sides): <old>→<new> would
   # read "0.9.0→0.9.0" and say nothing. Use the installed commits instead:
   #   chore(tooling): update <tool> 0.9.0 (abc1234→def5678)
   #
   # Loom is the exception — use its own recognized subject (see below):
   #   MSG="chore(loom): resync installed Loom to v<new>"
   ```

   **Loom's commit subject is not negotiable.** Loom's
   `resync-installed.sh` local-divergence guard trusts an installed file only
   when its last commit subject matches `RESYNC_COMMIT_SUBJECT_RE`, and the
   generic `chore(tooling): update …` subject does not match. Commit a Loom
   update with a subject that does, and every other tool keeps the generic one:

   | Tool | `$MSG` |
   |------|--------|
   | Loom | `chore(loom): resync installed Loom to v<new>` |
   | Repo Skills, Anvil, kicad-tools | `chore(tooling): update <tool> <old>→<new>` |

   `<new>` must be a plain `X.Y.Z` — the regex is end-anchored, so nothing but
   an optional ` (#N)` may follow it. This also covers the commit-drift case:
   if Loom's version is identical on both sides, still emit the `v<new>` form,
   because the regex has no sha form. (Companion issue proposing a
   content-based guard: rjwalters/loom#12618.)

   **Shape `default` — unprotected, and on the default branch — the original
   flow, unchanged:**

   ```bash
   if [ "$LAND_SHAPE" = "default" ]; then
     # On the default branch, and it takes a plain push: commit on a
     # short-lived branch, then fast-forward merge it in — lands on the
     # default branch without a straight-to-main commit.
     tmp="tooling/update-<tool>-<new>"
     git -C "$LAND" checkout -b "$tmp"
     git -C "$LAND" commit -m "$MSG"
     git -C "$LAND" checkout "$DEFAULT"
     git -C "$LAND" merge --ff-only "$tmp"
     git -C "$LAND" branch -d "$tmp"
   fi
   ```

   **Shape `feature` — on a feature branch, and no `--branch` was passed:**

   ```bash
   if [ "$LAND_SHAPE" = "feature" ]; then
     # Commit here and report where it landed — do NOT switch branches
     # mid-session and disturb the user's working state.
     git -C "$LAND" commit -m "$MSG"
     echo "Landed the update on '$CUR' (not '$DEFAULT') — you are on a feature branch."
   fi
   ```

   An explicit `--branch` never reaches this block: step 4 routed it to the
   `tooling` shape whatever the current branch is (repo#1404).

   **Shape `tooling` — the default branch is protected, or `--branch` forced
   it from either branch:**

   ```bash
   if [ "$LAND_SHAPE" = "tooling" ]; then
     # $LAND must still be on $BRANCH, the branch step 4 selected (repo#1622).
     # A switch in that checkout since then would take the commit — for a staged
     # Loom run, the fast-forward — onto whatever branch it finds, and report
     # "Landed on '$BRANCH'". Nothing is committed until that is verified.
     land_branch=$(git -C "$LAND" symbolic-ref --quiet --short HEAD 2>/dev/null) || land_branch=
     if [ -z "${BRANCH:-}" ] || [ "$land_branch" != "$BRANCH" ]; then
       if [ "$APPLY" != "$LAND" ]; then
         echo "ERROR: '$LAND' is on '${land_branch:-a detached HEAD}', not '${BRANCH:-no branch}' — the branch step 4 selected. Nothing was committed or landed; the update is intact in the staging worktree at $APPLY (working tree and index), and nothing was removed. Put '$LAND' back on '$BRANCH' and re-run step 5 from this block." >&2; exit 1
       fi
       echo "ERROR: '$LAND' is on '${land_branch:-a detached HEAD}', not '${BRANCH:-no branch}' — the branch step 4 selected. Nothing was committed or landed; the update is intact in $LAND's working tree and index. Put '$LAND' back on '$BRANCH' and re-run step 5 from this block." >&2; exit 1
     fi
     # An empty changed list = the updater was a no-op (repo#1614): land nothing,
     # and on Loom's staged path drop the idle staging worktree — a PLAIN remove,
     # which refuses one that still holds changes instead of discarding them.
     # `-c status.showUntrackedFiles=normal` keeps that refusal honest: the
     # remove's own clean check honours the operator's `no` setting, and would
     # delete an untracked file it no longer lists (repo#1616).
     if [ ! -s /tmp/update-tools-changed.txt ]; then
       if [ "$APPLY" != "$LAND" ]; then
         git -C "$LAND" -c status.showUntrackedFiles=normal worktree remove "$APPLY" \
           || { echo "ERROR: nothing to commit, but the staging worktree at $APPLY is not clean and was kept — inspect it (git -C $APPLY status --untracked-files=all) before removing it." >&2; exit 1; }
         rmdir "$(dirname "$APPLY")" 2>/dev/null || true
       fi
       echo "already current — the updater changed nothing in $APPLY; nothing to commit."
     else
       # $APPLY, not $LAND: Loom's update was written into its --output staging
       # worktree; every other tool's into $LAND itself ($APPLY = $LAND there).
       # A refused commit STOPS the run (repo#1614): the update is intact in
       # $APPLY's index, and nothing below may remove that checkout.
       git -C "$APPLY" commit -m "$MSG" \
         || { echo "ERROR: the commit was refused. The update is staged, intact, in $APPLY — fix the cause, then re-run this block; the paths are still staged there. Nothing was removed." >&2; exit 1; }
       # A staged Loom run committed in $APPLY — a detached worktree based on
       # $LAND's HEAD — so bring that commit onto the tooling branch by a
       # fast-forward, then drop the staging worktree.
       # --no-autostash: under merge.autoStash git would stash $LAND's edit,
       # land the commit and exit 0 with the re-application left as an index
       # conflict. --no-overwrite-ignore: by default git silently replaces an
       # ignored local file with the update's (repo#1616).
       if [ "$APPLY" != "$LAND" ]; then
         git -C "$LAND" merge --ff-only --no-autostash --no-overwrite-ignore "$(git -C "$APPLY" rev-parse HEAD)" \
           || { echo "ERROR: '$BRANCH' refused the fast-forward. Nothing was lost: $LAND keeps its own uncommitted changes — an ignored file too — and the complete update commit is in $APPLY (git -C $APPLY show --stat HEAD). Inspect it (git -C $APPLY status --untracked-files=all), resolve $LAND's edits (commit or stash them, or move an ignored file aside), then retry the merge (keep --no-autostash --no-overwrite-ignore) or cherry-pick that commit by sha. Do not remove $APPLY until the update has landed." >&2; exit 1; }
       fi
       # $BRANCH must hold the update commit before the landing is claimed or
       # $APPLY is removed (repo#1622): a switch of $LAND between the check at
       # the top of this block and the merge lands it on another branch.
       update_commit=$(git -C "$APPLY" rev-parse HEAD)
       if ! git -C "$LAND" merge-base --is-ancestor "$update_commit" "refs/heads/$BRANCH" 2>/dev/null; then
         now_branch=$(git -C "$LAND" symbolic-ref --quiet --short HEAD 2>/dev/null) || now_branch=
         kept=""
         if [ "$APPLY" != "$LAND" ]; then kept=" The staging worktree at $APPLY is kept."; fi
         echo "ERROR: '$BRANCH' does not hold the update commit $update_commit, so nothing is reported as landed: $LAND is on '${now_branch:-a detached HEAD}', and the commit went there. Switch '$LAND' back to '$BRANCH' and cherry-pick $update_commit onto it, or fast-forward it from wherever it sits.$kept" >&2; exit 1
       fi
       if [ "$APPLY" != "$LAND" ]; then
         # A PLAIN remove: the worktree is clean once its commit is on the branch.
         # Never --force here — that is what discarded a refused commit.
         # -c status.showUntrackedFiles=normal: the remove's clean check must
         # see a hook's untracked leftover that an operator's `no` setting hides.
         git -C "$LAND" -c status.showUntrackedFiles=normal worktree remove "$APPLY" \
           || { echo "ERROR: the update landed on '$BRANCH', but the staging worktree at $APPLY could not be removed — it holds uncommitted changes. Look at what it holds (git -C $APPLY status --untracked-files=all) before removing it by hand: a plain worktree remove succeeds once it is clean, and --force would discard whatever is there." >&2; exit 1; }
         rmdir "$(dirname "$APPLY")" 2>/dev/null || true
       fi
       echo "Landed on '$BRANCH' in $LAND instead of '$CUR' ($PROTECTION_SOURCE)."
     fi
   fi
   ```

   The fast-forward is refused when `$LAND` moved after the resync was staged
   against its HEAD, or when `$LAND` carries an uncommitted edit — or an
   untracked file, an *ignored* one included — on a path the update also
   changes (repo#1614, repo#1616). The two flags are what make that hold
   under an operator's git config: under `merge.autoStash` git would stash the
   edit, land the commit and exit 0 with the re-application left as an index
   conflict, and by default it silently replaces an ignored file. Nothing is
   lost either way: `$LAND` keeps its own changes, and the complete update
   commit exists in the staging worktree, which is kept. Inspect it first
   (`git -C "$APPLY" status --untracked-files=all` to see what it holds,
   `git -C "$APPLY" show --stat HEAD` for the update), then commit or stash
   `$LAND`'s edits — or move the ignored file aside — and retry the
   `merge --ff-only --no-autostash --no-overwrite-ignore`, or cherry-pick that
   commit onto `$BRANCH` by sha; remove `$APPLY` — with a plain
   `worktree remove`, never `--force` — only after the update has landed.

   The tooling block first verifies that `$LAND` is still on `$BRANCH`, the
   branch step 4 selected (repo#1622). A switch in that checkout since then
   would take the commit — for a staged Loom run, the fast-forward — onto
   whatever branch it finds, and still report `Landed on '$BRANCH'`. Off the
   branch nothing is committed or landed: the update stays intact in
   `$APPLY`'s working tree and index, and the stop names the branch it found.
   Put `$LAND` back on `$BRANCH` and re-run the block. After the fast-forward
   the block verifies that `$BRANCH` holds the update commit before it
   reports the landing or removes `$APPLY`: a switch of `$LAND` in between
   lands the commit on another branch, and the stop names that branch and the
   commit to cherry-pick onto `$BRANCH`.

   Fast-forward-merging into local `$DEFAULT` here would be worse than useless
   — the commit would exist only where the operator cannot push it, and
   recovering means exactly the manual cherry-pick-and-reset repo#530
   describes. Skipping straight to a branch avoids ever creating that
   unpushable commit.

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
   (`default` / `feature` / `tooling` — on `tooling`, quote
   `$PROTECTION_SOURCE` as the detector set it, e.g. "ruleset rule(s):
   pull_request", and name `$BRANCH`, the branch actually landed on, which
   the `worktree.sh` path `feature/`-prefixes; for Loom, that it was staged
   through `--output` and the primary checkout was not written), and — for
   the two shapes that
   stop at a local commit (`default`, `feature`) — a reminder that it has
   **not** been pushed (run `git push` explicitly to share it). The `tooling`
   shape's PR, once opened, is already shared; report its URL instead of a
   push reminder.
