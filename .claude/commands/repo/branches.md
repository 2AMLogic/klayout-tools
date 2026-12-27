---
name: "branches"
description: "Audit local branches and worktrees — find merged PRs, orphaned worktree branches, and stale worktrees"
domain: repo
type: command
user-invocable: true
disable-model-invocation: true
---

# /repo:branches — Branch & Worktree Hygiene

Find stale local branches and worktrees that can be safely removed. Reports
findings and waits for confirmation before deleting anything.

## Usage

```
/repo:branches                   # Full audit
/repo:branches --prune           # Delete confirmed-safe branches after reporting
```

## Steps

### 1. Inventory

Run the name inventory in Bash. It prints shell-quoted assignments for the
default and each local branch. If the default cannot be read, stop.

```bash
default_ref=$(git symbolic-ref refs/remotes/origin/HEAD) || exit 1
case "$default_ref" in
  refs/remotes/origin/?*) printf 'default=%q\n' "${default_ref#refs/remotes/origin/}" ;;
  *) exit 1 ;;
esac

# Strip refs/heads/ by component count. %(refname:short) can yield
# `heads/<name>` when a tag shares the branch's name.
git for-each-ref --shell --format='branch=%(refname:lstrip=2)' refs/heads/
```

Start **each fresh Bash call** that uses a name with its assignment lines copied
verbatim from this output (`branch='release/$VERSION'` keeps the literal dollar
sign), and use `"$branch"` and `"$default"` in the commands below.

```bash
# Count local branches
git branch --list | wc -l

# List worktrees
git worktree list

# Identify active worktree branches (these are PROTECTED)
git worktree list --porcelain | grep '^branch ' | sed 's|branch refs/heads/||'
```

### 2. Categorize branches

For PR lookups, read the repository owner once with
`gh api 'repos/{owner}/{repo}' --jq .owner.login` and set `owner` to it in each
shell making a head-name query (unreadable: the forge is unavailable). The raw
GET field lets `gh` URL-encode the literal branch name.

For every local branch, classify it into one of these buckets:

#### PROTECTED (never delete)
- The default branch (`main`/`master`) and the currently checked-out branch
- Any branch currently checked out by a worktree
- Any branch with an **open** PR:
  `gh api "repos/{owner}/{repo}/pulls" -X GET -f state=open -f "head=${owner:?}:${branch:?}" --jq length`
- Long-lived branches the repo's own docs (CLAUDE.md, CONTRIBUTING.md) name as
  release/project branches — if such a list exists, honor it

#### MERGED PR BRANCHES
- Branches matching common PR patterns: `feature/*`, `fix/*`, `feat/*`, `pr-*`
- Check whether a PR opened from the branch's name merged **at the commit the
  branch points to now** (the REST form below) — a count `>= 1` means the
  branch is safe to delete. A merged PR recorded at any other commit does not
  count: the branch is not at the commit that PR landed, so the PR says nothing
  about what the branch holds today
- Also safe: any branch fully merged into the default branch
  (`git branch --merged "refs/heads/$default"`). Reachability is **sufficient but not
  necessary** — a squash-merged branch is never `--merged`, so its absence from
  that list means nothing. Step 5 decides.

```bash
tip=$(git rev-parse --verify "refs/heads/$branch") || exit 1
gh api "repos/{owner}/{repo}/pulls" -X GET -f state=all -f "head=${owner:?}:${branch:?}" \
  --jq '[.[] | select(.merged_at != null and .head.sha == "'"$tip"'")] | length'
```

REST's `pulls` endpoint has no `state=merged` value — only `open`, `closed`, and
`all` — so merged-ness is a **client-side** filter on `.merged_at != null` over
`state=all`. An older closed-but-unmerged PR on the same head is correctly
excluded by it. `.head.sha == "$tip"` is the other half of that filter: the PR
must have merged at the branch's current tip, not merely under its name. Step
5b arm 4 says why, and runs the same call for the final verdict.

#### CLOSED ISSUE BRANCHES
- Branches whose names embed an issue number (e.g. `feature/issue-123`,
  `loom/issue-123`)
- Check the linked issue:
  `gh api repos/{owner}/{repo}/issues/<number> --jq .state`
- REST returns a **lowercase** state (`open`/`closed`); GraphQL's enum form was
  uppercase (`OPEN`/`CLOSED`), so compare against the lowercase string
- If the issue is `closed` and no open PR exists for the branch, it's safe to delete

#### ORPHANED AUTOMATION BRANCHES
- Ephemeral branches created by tooling and abandoned — e.g. `worktree-agent-*`,
  `sync/*`, `wt/*` (Loom and similar orchestrators create these)
- Safe to delete when no active worktree uses them

#### UNKNOWN
- Any branch that doesn't match the above patterns
- Report these for manual review, do NOT auto-delete

### 3. Check worktrees for active automation

If the repo uses Loom (a `.loom/` directory exists), check each worktree's
linked issue for active labels before treating it as stale:

```bash
issue=$(echo "$branch" | grep -oE 'issue-[0-9]+' | grep -oE '[0-9]+')
# REST, not a `gh issue`/`gh pr` subcommand with --json — see step 5b arm 4 for
# why. The state field is lowercase here (`open`/`closed`), not GraphQL's
# `OPEN`/`CLOSED`; the label names are unaffected.
gh api "repos/{owner}/{repo}/issues/$issue" --jq '[.state, (.labels[].name)] | join(",")'
```

Active labels (`loom:building`, `loom:review-requested`,
`loom:changes-requested`) mean a builder is mid-work — do NOT remove.

### 4. Present findings

Every branch line carries the **tag of the check that cleared (or failed to
clear) it** in step 5, so the operator can see which rule applied. "This work
landed as a squash commit" and "this branch never had unique commits" and "this
work exists nowhere else" are three different states, and a report that collapses
them to a bare `SAFE TO DELETE` hides the only distinction that matters. A SAFE
line with no tag is a bug — it means the branch was never run through the loss
check.

```
BRANCH AUDIT
============

Local branches: 53
Worktrees: 4

SAFE TO DELETE (32 branches):      [tag = which step-5 check cleared it]
  Merged PR branches: 15
    fix/123-parser-crash — landed (squash), merged PR #150 (2026-06-28)
    fix/88-null-deref — landed (squash), content-verified (merge-tree)
    ...
  Closed issue branches: 3
    feature/issue-77 — landed (squash), patch-id equivalent (git cherry)
  Orphaned automation branches: 14
    wt/agent-3 — no unique commits

PROTECTED (10 branches):
  main
  feature/issue-462 (worktree active)
  ...

UNKNOWN (11 branches):
  experiment-quantizer — unique work: 3 commits found nowhere else
  spike/cache — unverifiable: forge lookup failed (rate limited)
  ...

STALE WORKTREES (0):
  (none)
```

The tag vocabulary is fixed — exactly one per branch, naming the check that
fired:

| Tag | Meaning | Set by |
|-----|---------|--------|
| `no unique commits` | the branch adds nothing that isn't already reachable elsewhere | 5a (empty) |
| `landed (squash), content-verified (merge-tree)` | merging it into `<default>` would change nothing | 5b arm 1 |
| `landed, identical tree` | the branch's tree equals `<default>`'s | 5b arm 2 |
| `landed (squash), patch-id equivalent (git cherry)` | every commit's patch is already in `<default>` | 5b arm 3 |
| `landed (squash), merged PR #N (<date>)` | the forge says a PR from the branch's name merged at the branch's current tip | 5b arm 4 |
| `landed (squash), merged PR #N via <head-ref> (<date>)` | the branch's tip commit is in a merged PR that arm 4 could not match — one opened from a *different* head, or one whose recorded head is not this tip | 5b arm 4b |
| `unique work: N commits found nowhere else` | no arm could establish containment | 5b exhausted → KEEP |
| `unverifiable: <reason>` | a check errored or could not run | 5c → KEEP |

`no unique commits` and `landed` tags authorize pruning only at the commit that
earned them. The last two are UNKNOWN, never auto-removed, `--prune` or not.

### 5. If `--prune` flag is set

**Before deleting anything, run the permanent-loss check.** No branch or
worktree is removed until it passes — irreversible removal of work that exists
nowhere else is never acceptable, `--prune` or not.

The check resolves its two branches once, then runs in two stages, plus a fixed
failure direction.

**Resolve both refs before 5a.** Through the end of 5b, name the candidate and
the local default branch by the commit IDs of their full `refs/heads/…` refs,
never by a short name: Git resolves a short name against `refs/tags/<name>`
**before** `refs/heads/<name>`. A tag sharing the branch's name, left where a
squash-merge landed from, would pass 5a and arms 1–3 while `git branch -D`
deleted the branch's newer commits. Run this block once per candidate.

```bash
branch_sha=$(git show-ref --verify --hash "refs/heads/$branch") || {
  echo "unverifiable: cannot resolve refs/heads/$branch" >&2
  exit 1
}
default_sha=$(git show-ref --verify --hash "refs/heads/$default") || {
  echo "unverifiable: cannot resolve refs/heads/$default" >&2
  exit 1
}
printf '%s %s\n' "$branch_sha" "$default_sha"
```

`$branch` is the name after `refs/heads/`, as step 1 lists it; `$default` is the
**local** default branch named by `origin/HEAD`. In every later call, even in a
separate shell, replace `<branch-sha>` with the first printed ID and
`<default-sha>` with the second. For every SAFE result, keep the branch name,
its `<branch-sha>` and its tag together through the report and confirmation.
The tag clears only that commit.

If either lookup fails, stop checking this candidate. That is **5c**: tag it
`unverifiable: cannot resolve refs/heads/<name>` and KEEP it; 5a and every arm
stay unrun. An identically named tag is not a stand-in. The
short name survives only where no ref is resolved: arm 4's PR head-name filter,
the report and the deletion command.

#### 5a. Ancestry — does the branch carry commits that exist nowhere else?

For every branch about to be deleted, list commits that live *only* on that
branch — not reachable from the default branch and not present on any remote:

```bash
git log --oneline "<branch-sha>" --not "<default-sha>" --remotes
```

- **Exit 0, empty output** → the branch carries no commits of its own; safe to delete, tagged
  `no unique commits`.
- **Exit 0, non-empty output** → go to 5b.
- **Non-zero exit** → go to 5c and KEEP the branch.

`--not` is a **toggle**, not a per-argument negation: it flips the sense of every
ref that follows it, up to the next `--not`. Both exclusions must therefore sit
after a **single** `--not`. Writing it as
`"<branch-sha>" --not --remotes --not "<default-sha>"` folds all of
`<default>`'s own commits into the output, so the exclusion silently stops
working. **Never add a second `--not`.**

If only the origin default should be excluded alongside the local one, resolve
its exact remote-tracking ref in the same call (a local branch or tag named
`origin/<default>` can conceal unique commits). A failed lookup is 5c.

```bash
remote_sha=$(git show-ref --verify --hash "refs/remotes/origin/$default") || exit 1
git log --oneline "<branch-sha>" --not "<default-sha>" "$remote_sha"
```

#### 5b. Content and merge state — does `<default>` already have this work?

A non-empty 5a result does **not** mean the work would be lost. A squash-merge
replays the branch's changes as one brand-new commit whose parent is
`<default>`'s prior tip, so the branch's original commits never become ancestors
of `<default>` and *always* appear in 5a — even when every line of the work is
already merged. On a squash-merging repo that describes **every merged branch**,
so a reachability answer on its own would protect all of them and `--prune`
would never delete a single one.

Decide with **content containment and forge merge state**, not SHA ancestry. Try
the arms below in order and stop at the first that proves containment; the arm
that fired is the branch's report tag (step 4). Reaching the end without a proof
is not a failure of the check — it is the check working.

**Arm 1 — tree containment** → `landed (squash), content-verified (merge-tree)`

```bash
# Would merging the branch into <default> change anything at all?
# `--write-tree` requires git >= 2.38; on older git this errors and you take arm 2.
merged_tree=$(git merge-tree --write-tree "<default-sha>" "<branch-sha>") &&
  default_tree=$(git rev-parse "<default-sha>^{tree}") &&
  [ "$merged_tree" = "$default_tree" ]
```

Equal trees → `<default>` already holds the branch's content → safe to delete.

**Arm 2 — exact tree match** → `landed, identical tree`

If `git merge-tree` is unsupported (git < 2.38) or reports a conflict, fall back
to the exact-match check. Exit 0 (identical trees) is proof of containment.

```bash
git diff --quiet "<default-sha>" "<branch-sha>"
```

**Arm 3 — patch-id equivalence** → `landed (squash), patch-id equivalent (git cherry)`

The forge-independent squash detector, and the arm that rescues the common case
arms 1 and 2 cannot: a branch that landed *and* whose files `<default>` has since
edited, so the trees no longer agree at all.

```bash
git cherry "<default-sha>" "<branch-sha>"     # '-' = this patch is already in <default>, '+' = it is not
```

Containment is proven only when the output is non-empty and **every** line starts
with `-`. A single `+` means at least one commit's patch is not in `<default>` —
fall through to arm 4, do not delete. Know the limit: patch-ids are per commit,
so a branch of *several* commits squashed into one lands as a single patch that
matches none of them individually and correctly reports `+`. `git cherry` clears
the single-commit squash (much the commonest case) and stays quiet otherwise; it
is never a reason to delete on its own.

**Arm 4 — forge merge state** → `landed (squash), merged PR #N (<date>)`

Ask the forge whether a PR opened from the branch's name merged **at the commit
the branch points to now**. This is the only arm that can clear a branch whose
content `<default>` has moved past entirely. **One** REST call answers the
containment question and supplies the number and merge date the report tag
needs — do not put a separate count query in front of it:

```bash
gh api "repos/{owner}/{repo}/pulls" -X GET -f state=all -f "head=${owner:?}:${branch:?}" \
  --jq '[.[] | select(.merged_at != null and .head.sha == "<branch-sha>")] | "\(length) \(.[0].number // "") \((.[0].merged_at // "")[0:10])"'
```

`gh` substitutes `{owner}` and `{repo}` from the current repository; the forge
matches `$branch` against PR head refs as a string. Substitute `<branch-sha>`
directly inside the jq string. A leading count `>= 1` means the work landed
through that PR, and the line supplies the number and date for its report tag.
Empty output or a non-zero exit is 5c.

**A merged PR proves only the head it recorded.** `.head.sha` is the commit the
PR's branch pointed to when it merged, and the forge does not move it
afterwards. The local branch can move: a commit added after the merge and never
pushed sits on a branch whose *name* still has a merged PR, and a
name-and-date match would clear that branch and let the `git branch -D` below
delete the only copy of the commit. Both conditions sit on the same PR, in one
`select` — merged, and recorded at `<branch-sha>`. A merged PR at any other commit
counts for nothing in this arm, whether the branch is ahead of that head or
behind it, and neither does a PR recorded at `<branch-sha>` that was closed without
merging. Do not loosen the filter to "find" a PR the report seems to be
missing: a count of `0` here is not a verdict, it sends the branch on to arm
4b, which is asked about `<branch-sha>` itself.

Use `gh api` for this and for any **new** forge call added here. Every `gh
pr`/`gh issue` subcommand invoked with `--json` is GraphQL-backed and spends the
much smaller GraphQL rate-limit budget, which on a busy multi-agent host is
routinely exhausted while the REST `core` bucket sits nearly unused — and a
rate-limited forge lookup here costs a branch its verdict (5c: KEEP), so the
cheaper bucket is the one to spend. REST's `pulls` endpoint has no
`state=merged` value — only `open`, `closed`, and `all` — so merged-ness is the
client-side `.merged_at != null` filter above, which correctly ignores an older
closed-but-unmerged PR on the same head.

**Arm 4b — commit containment via forge** → `landed (squash), merged PR #N via <head-ref> (<date>)`

Only run when arm 4 finds nothing: no merged PR was opened from the branch's
name, or none recorded at the branch's tip.

**Read before running this lookup:** `.claude/skills/repo/references/branches-commit-lookup.md` (or `.agents/skills/repo/references/branches-commit-lookup.md`). Run the documented block against `<branch-sha>`, the tip resolved at the start of this step. Only a validated positive result proves containment.

Same failure direction as every other arm: a non-zero exit or unparseable
output is 5c (`unverifiable: ...`), never SAFE. A tip that did not resolve is
5c as well — at the start of this step, before any arm ran.

If no arm establishes containment, the 5a commits would be **permanently
lost**. Do NOT auto-delete even under `--prune`. Reclassify the branch as
UNKNOWN, tag it `unique work: N commits found nowhere else`, show the commit
subjects, and require an explicit per-branch confirmation. No PR and no
patch-id match is precisely the case the protective default exists for.

**Do NOT "simplify" 5b to `git branch --merged <default>`.** That lists only
branches whose commits are literal ancestors of `<default>`, which is never true
after a squash-merge — every squash-merged branch would be classified unsafe and
`--prune` would silently stop pruning anything, defeating the feature with no
error to notice. `--merged` answers "are these exact commits on `<default>`";
pruning needs "does `<default>` already have this work". Different questions.

#### 5c. Failure direction — ambiguity and errors always mean KEEP

If any command in 5a or 5b exits non-zero unexpectedly, emits output that cannot
be parsed, or cannot run at all — `gh` missing, unauthenticated, or rate-limited;
no network; a `refs/heads/<branch>` or `refs/heads/<default>` that does not
resolve at the start of this step; any other unknown or ambiguous ref; no
containment arm able to run — the branch is classified **UNKNOWN / KEEP** and
tagged `unverifiable: <reason>`.
**Never SAFE.** (`git merge-tree` being unsupported is not by itself an error:
that is what arms 2 and 3 are for, and both run offline on any git. It becomes
5c only when no arm can answer.) Ambiguity is never resolved in favour of deletion, and this holds
under `--prune` exactly as it does without it. A branch wrongly kept costs one
line of report noise; a branch wrongly deleted costs the work. Arm 4b's
missing-commit answer is the one non-zero exit that is expected: its block has
already turned it into a zero count, which is not 5c.

For each worktree about to be removed, refuse if it has uncommitted changes —
that work exists nowhere else. A `git status` that **exits non-zero** (a broken
submodule gitfile, a corrupt index, a locked repo) prints nothing, which is not
"clean": it is the same 5c failure as every other arm, so the worktree is
UNKNOWN / KEEP and is never removed:

```bash
rc=0; wt_status=$(git -C <path> status --porcelain 2>&1) || rc=$?
if [ "$rc" -ne 0 ]; then
  echo "KEEP <path>: unverifiable: git status failed ($wt_status)"   # UNKNOWN
elif [ -n "$wt_status" ]; then
  echo "SKIP <path>: uncommitted changes — resolve before removing"
else
  git worktree remove <path>          # no --force; only remove clean worktrees
fi
```

If the operator wants to retry past a submodule problem, `git status
--porcelain --ignore-submodules=all` may be offered in the report as an
explicit, operator-chosen retry — named as a fallback that hides submodule
state. Never apply it implicitly.

Then delete the branches that passed the loss check. After confirmation, run
this block in one call per SAFE record, with its step 1 branch assignment, its
original `<branch-sha>`, and the `<delete-flag>` for its tag (`-d` for
`no unique commits`, `-D` for a `landed` tag).

```bash
if ! current_tip=$(git show-ref --verify --hash "refs/heads/$branch") ||
   [ "$current_tip" != "<branch-sha>" ]; then
  echo "KEEP $branch: unverifiable: branch tip changed or could not be read" >&2
  exit 1
fi
git branch <delete-flag> -- "$branch"
```

A changed or missing ref invalidates the verdict: report KEEP, and rerun the
loss check from the resolver before any later attempt. The final read and
`git branch` are separate Git operations. If another writer is active on
the ref during deletion, KEEP it until that writer is finished.

> **`git branch -d` is not the classifier — and `-D` is not the fix.**
> On a squash-merging repo `-d` refuses *every* landed branch, because squashing
> makes the branch's original commits unreachable from `<default>` forever. Git's
> hint text on that refusal literally suggests re-running with `-D`, and taking
> the hint is the inverse failure: `-D` ignores merge state entirely and deletes
> genuinely unmerged work just as happily. One refuses everything, the other
> refuses nothing; **neither can tell "landed" from "lost"** — that is what step 5
> is for. Escalate to `-D` only for a branch step 5 tagged `landed (...)`. If the
> tag is `unique work` or `unverifiable`, the `-d` refusal is correct: leave the
> branch alone and let a human look at it.

Report what was deleted **with each branch's tag**, what was skipped for
potential data loss, and what remains.

### 6. If no `--prune` flag

End with:
```
To delete safe branches, run: /repo:branches --prune
To investigate an unknown branch, use its inventory assignment and run: git log --oneline -5 "refs/heads/$branch"
```

## Safety Rules

1. **NEVER delete a branch that has an active worktree** — `git worktree remove` first
2. **NEVER delete branches with open PRs** — even if the issue is closed
3. **NEVER delete branches named as long-lived by the repo's own docs**
4. **Always report before deleting** — the user must see the full list before `--prune` acts
5. **When in doubt, classify as UNKNOWN** — let the user decide
6. **Never destroy unique work** — run the permanent-loss check (step 5) before
   any deletion; a branch whose *content* is found nowhere else, or a worktree
   with uncommitted changes, is never removed automatically, regardless of flags.
   "Found nowhere else" means content, not reachability: a squash-merge always
   breaks reachability, so `git branch -d`'s refusal (or the absence of a branch
   from `git branch --merged`) is not evidence of unique work. Nor is a merged
   PR evidence that a branch is spent: it covers the commit it merged at, and a
   branch that has moved since is judged by the commit it holds now

## Notes

- PR/issue lookups need the `gh` CLI and GitHub auth; without them, arms 1–3 of
  the loss check (`merge-tree`, `diff --quiet`, `git cherry`) still work fully
  offline — fall back to those, and say so in the report. Do **not** fall back to
  `git branch --merged`: it answers a different question and calls every
  squash-merged branch unsafe
- Rate limiting: if there are hundreds of branches, batch `gh` calls
- Remote branch pruning is NOT done by this command; to prune stale remote
  tracking refs: `git fetch --prune` (safe, only removes local refs to deleted
  remote branches)
