---
name: "all"
description: "The whole hygiene pass in order — audit, scrub, docs, tidy, update-tools, reset — safe fixes by default, destructive steps gated"
domain: repo
type: command
user-invocable: true
---

# /repo:all — The Whole Hygiene Pass

Orchestrate the hygiene commands in a deliberate order: scan, public-surface scrub, docs, tidy, tool/dependency currency, and reset. Safe reversible fixes apply by default; destructive steps keep their normal gates. `--ask` confirms before acting at every stage. Never runs machine-provisioning commands ([[browser]], [[sudo]], [[host-optimize]]) and only runs [[deps]]' read-only `--check` half.

## Usage

```
/repo:all                      # Full repo — apply safe fixes across stages, report as you go
/repo:all --ask                # Confirm findings before applying at every stage
/repo:all packages/core        # Scope the read-only scans to one subtree
/repo:all --prune              # Also delete confirmed-safe branches/worktrees (passed to reset, after loss check)
/repo:all --caches             # Also clear regenerable caches in the Tidy stage (passed to tidy; off by default)
```

Optional path argument scopes scanning stages ([[audit]]); global stages ([[tidy]], [[reset]]) act on the whole repo.

## Stages

Run in order. If the user declines a stage, note it and continue. Deep rationale and edge-case notes live in `.claude/skills/repo/references/all-reference.md` (or `.agents/skills/repo/references/all-reference.md`).

### 1. Audit (see [[audit]])

Run the read-only health sweep (README, orphans, broken links, gitignore, branches/worktrees). Offer to fix gitignore findings here; leave README/link/doc fixes for Stage 4.

**Orphaned files are actioned here too, and nowhere else.** Every other finding class has a later home — docs and links to Docs (stage 4), branch and worktree hygiene to Reset (stage 7) — but an orphan has none. Tidy (stage 5) is the stage it looks like it belongs to and deliberately is not: Tidy inventories *filesystem clutter*, and its SAFE tier is safe precisely because those files are regenerable or were never committed. A tracked file is neither, so without an owner here an orphan finding would fall out of the run entirely. Split the findings by tracked-ness:

```bash
git ls-files --error-unmatch -- "$path" >/dev/null 2>&1 && echo tracked || echo untracked
```

- **Untracked orphans** — leave them for Tidy in stage 5 (acting here puts one file behind two different gates in one run).
- **Tracked orphans** — offer removal **one file at a time, each behind its own explicit yes**, including under the default (non-`--ask`) form. This is never folded into Tidy's auto-applied SAFE tier: deleting a tracked file is recoverable only from history, and "nothing references it" is evidence rather than proof (a standalone script, fixture opened by path at runtime, and dead file look identical). Show the finding's own evidence (what was grepped for, how many references were found) and remove with `git rm`. This does not loosen [[audit]]'s read-only posture: `/repo:all`'s stage acts only after the user says yes to that specific file.

**Anything not removed is deferred, not dropped.** Carry every declined or never offered tracked orphan into the final summary as a deferred item, the same way stage 3's scrub findings are.

### 2. Sync early, if and only if nothing can be lost (see [[reset]])

[[reset]] has two halves: **Sync-and-switch** (reversible): `git fetch`, checkout default, `git pull --ff-only`; and **Pruning** (gated): stash/branch/worktree deletion, stays in stage 7. Check branch state before Docs runs:

```bash
current=$(git symbolic-ref --short HEAD 2>/dev/null) || current=""
# Fetch BEFORE resolving origin/HEAD so a stale ref doesn't no-op early sync.
git fetch origin --quiet
default=$(git symbolic-ref --short refs/remotes/origin/HEAD 2>/dev/null | sed 's|^origin/||')

rc=0; wt_status=$(git status --porcelain 2>/dev/null) || rc=$?
if [ "$rc" -ne 0 ]; then wt_clean=unknown
elif [ -z "$wt_status" ]; then wt_clean=yes
else wt_clean=no; fi

eligible=no
if [ -n "$current" ] && [ -n "$default" ] && [ "$current" != "$default" ] \
   && [ "$wt_clean" = yes ]; then
  if git rev-parse --abbrev-ref --symbolic-full-name '@{u}' >/dev/null 2>&1; then
    ahead_of_upstream=$(git rev-list --count '@{u}..HEAD')
  else
    ahead_of_upstream=""   # no upstream at all => never pushed, not eligible
  fi
  behind_default=$(git rev-list --count "HEAD..origin/$default" 2>/dev/null || echo 0)
  if [ "$ahead_of_upstream" = "0" ] && [ "$behind_default" -gt 0 ]; then
    eligible=yes
  fi
fi

# A second, independent detection for already-on-default diverged trees.
diverged_on_default=no
if [ -n "$current" ] && [ -n "$default" ] && [ "$current" = "$default" ] \
   && [ "$wt_clean" = yes ]; then
  ahead_of_origin_default=$(git rev-list --count "origin/$default..HEAD")
  behind_origin_default=$(git rev-list --count "HEAD..origin/$default")
  if [ "$ahead_of_origin_default" -gt 0 ] && [ "$behind_origin_default" -gt 0 ]; then
    diverged_on_default=yes
  fi
fi
```

| Condition | Why it is required |
|---|---|
| On a branch (not detached), and it isn't already the default | Nothing to switch to; detached HEAD has no upstream |
| `origin/HEAD` resolves to a default branch | Needs a target (one-off `git remote set-head origin --auto` if missing) |
| Working tree clean (`git status --porcelain` exits 0 **and** is empty) | No safe point to pop a stash. A `git status` that exits non-zero is `unknown`, not clean: fail closed |
| Branch **has an upstream** and is **0 commits ahead of it** | A branch **never pushed** has no upstream and is **not** eligible |
| Branch is behind `origin/<default>` by at least one commit | Otherwise already current |
| **Already on the default branch, and diverged from `origin/<default>`** | Handled separately as `diverged_on_default`, below |

Being ahead of the *default branch* is **not** disqualifying as long as everything is pushed to upstream.

- **If `eligible=yes`**, run only the sync-and-switch half now (`git fetch --all --prune`, `git checkout "$default"`, `git pull --ff-only`) and report one line (`Reset: synced early — feature/x was fully pushed and 6 commits behind main; switched before Docs`). Under `--ask`, report the finding and get a yes before switching.
  - **Checkout fails** (e.g. `fatal: '<default>' is already used by worktree at '<path>'`): change nothing, report why, and continue with the stage order unchanged.
  - **Checkout succeeds and `--ff-only` pull fails**: the run is now sitting on that diverged local default branch, and Scrub, Docs, Tidy, and Update tools will read that copy — state that explicitly.
- **If `eligible=no`** and `diverged_on_default=no`, this stage is a no-op: say nothing.
  - One narrow exception to "say nothing": a dirty tree in a Loom-managed repo (it is a tree other processes actively rewrite via `check-main-clean.sh --quarantine`, and it changes nothing about eligibility): print `Reset: not eligible for early switch — tree dirty; Loom-managed repo, so uncommitted work here can be quarantined by a sweep mid-run`.
- **If `diverged_on_default=yes`**: Report it before Docs runs, even under the default (non-`--ask`) form (`Reset: main has diverged from origin/main — … later stages won't see; resolve first or continue`). Under `--ask`, report the divergence (`git log --oneline @{u}..HEAD` and `HEAD..@{u}`) and ask how to proceed. Do not rebase or force anything on your own.

### 3. Scrub (see [[scrub]])

Run the **default form only** (never `--deep`, `--owner`, or `--forks`). Report credentials and live-at-HEAD findings; collapse history-only/topology counts (`Scrub: 1 finding at HEAD (…); 63 history-only, 18 topology — /repo:scrub --deep`). **Findings never fail the run.** Carry them as deferred items. If exit `2` (`gh` missing/unauthenticated), report it as inconclusive, not clean, and continue.

### 4. Docs (see [[docs]])

Apply approved README, doc, and link fixes. **Report where those fixes landed, not only that they were applied**, using [[docs]]' canonical Loom destination ladder (including when stage 1 applied gitignore rule fixes): dedicated worktree, hygiene branch + PR, current branch commit, or `uncommitted, at risk`.

### 5. Tidy (see [[tidy]])

Inventory filesystem clutter and delete SAFE junk (OS droppings, merge leftovers, empty dirs outside tool-scaffolding/worktree roots). Keep regenerable caches unless `--caches` was passed; never auto-remove ASK items (`node_modules/`, virtualenvs).

### 6. Update tools, and check dependency currency (see [[update-tools]], [[deps]])

1. **Installed tool packages** ([[update-tools]]): check installed tools against sources; offer updates.
2. **Third-party dependencies** (`[[deps]] --check`, always report-only): report policy/provider, config/app status, alerts, **open Dependabot alerts by severity**, security PR ownership, cooldown/automerge, and open PRs (base-manifest and lockfile comparison).
   - `alerts ON` means detection is enabled, not that nothing is detected: [[deps]] step 1 reads `dependabot/alerts?state=open` separately and reports `UNKNOWN` (never `0 open`) when unreadable, carrying severity counts and any **no open fix PR** count into the summary.
   - **A repo with no workflows gets a `no CI` clause on the line, not a bare PR count** ([[deps]] step 8 reports `none` and runs local checks, preventing `3 open PRs (0 majors)` from reading as passed checks the repo does not have).
   - Non-GitHub origin → `Deps: check skipped (not a GitHub remote)`.

### 7. Reset (see [[reset]])

The **pruning half always runs here** with its existing gates (forward `--prune` and `--ask` to [[reset]] only if the caller supplied each, independently — a plain `/repo:all` never prunes). If stage 2 already synced and switched, run [[reset]] unchanged anyway to pick up remote updates and prune, but **don't report the switch twice**.

## Final Summary

```
REPO:ALL COMPLETE
=================
Audit:        3 findings surfaced (gitignore rule fixed, 1 tracked orphan removed), 2 tracked orphans deferred: vite.config.d.ts, vitest.config.d.ts
Scrub:        1 at HEAD deferred (identity: docs/runbook.md:41); 63 history-only, 18 topology (--deep)
Docs:         2 fixed (README table, CHANGELOG entry), 1 deferred: docs/analysis/ missing README
Tidy:         freed 240 MB (build/, .cache/, 3 empty dirs)
Tools:        Anvil updated 1.4.0 → 1.5.1; Loom current
Deps:         Dependabot, org policy current, alerts ON, 2 open alerts (1 high, 1 medium — 1 with no open fix PR), security PRs: Dependabot, cooldown 14d, automerge OFF, 3 open PRs (0 majors, 2 stale)
Reset:        on main (up to date), tree clean, 4 branches deleted, 1 stash kept
Skipped:      browser/sudo/host-optimize (never part of /repo:all); deps install/review (confirm-first — run /repo:deps); scrub --deep/--owner/--forks (run /repo:scrub)
```

Name deferred items — tracked orphans left in place, kept stashes, UNKNOWN branches — individually rather than counting: a bare `2 orphans deferred` forces the user to re-run the audit to find out which. Carry an **open-alert clause** in every `Deps:` line (an absent clause is indistinguishable from clean; `UNKNOWN` is never rendered as `0`):

```
Deps:         …, alerts ON, 0 open alerts, security PRs: …
Deps:         …, alerts ON, 2 open alerts (1 high, 1 medium — 1 with no open fix PR), security PRs: …
Deps:         …, alerts ON, open alerts UNKNOWN (needs security_events read), security PRs: …
Deps:         …, alerts OFF, open alerts n/a (alerts disabled), security PRs: …
Deps:         …, 3 open PRs (2 majors, no CI — local checks substituted; add a workflow)
```

When stage 2 ran, the `Reset:` line still carries the pruning half and notes the early switch once:
`Reset:        synced early (feature/x → main, was 6 behind), tree clean, 4 branches deleted, 1 stash kept`

### Where the fixes live (Loom-managed repos)

See [[docs]]' "Loom-managed repo: land fixes where a sweep cannot take them", the canonical copy [[gitignore]] and [[links]] point at. The same applies to `Audit:` when stage 1 applied gitignore fixes: name where those landed too, on the same four shapes:

| Where the fixes landed | Summary line |
|---|---|
| Committed in a dedicated issue worktree | `Docs: 2 fixed on feature/issue-448 (worktree .loom/worktrees/issue-448, a1b2c3d)` |
| Committed on a hygiene branch (PR-protected default) | `Docs: 2 fixed on chore/repo-hygiene-2026-09-30 (worktree .loom/worktrees/repo-hygiene-2026-09-30, a1b2c3d) — main protected; push + PR offered` |
| Committed on the current branch | `Docs: 2 fixed, committed on main (a1b2c3d)` |
| Left uncommitted in the primary checkout | `Docs: 2 fixed — uncommitted, at risk` |
| Not a Loom-managed repo | `Docs: 2 fixed (README table, CHANGELOG entry)` — unchanged |

If `uncommitted, at risk`, print once below the summary:
`Loom-managed repo: uncommitted doc fixes in the primary checkout can be quarantined by a sweep — commit or stash them now.`

### Re-verify before printing

So immediately before printing the consolidated summary, each stage re-verifies that the edits it applied are still present on disk (see [[docs]], [[readme]], [[gitignore]], [[links]]). Any reverted edit is never folded into that stage's fixed count and gets its own line:
`Docs:         1 fixed (README table), 1 reverted after apply — needs re-run: CHANGELOG entry`
Only the affected stage's line changes. In a repo with no concurrent writer the re-verification always finds every edit still applied.

## Safety Rules

1. **Each stage keeps its own gates** — reversible fixes apply by default (`--ask` to confirm first); irreversible removals always require explicit opt-in and pass the permanent-loss check.
2. **Never fold tracked orphans into Tidy SAFE** — confirm one file at a time and stage via `git rm`.
3. **Never write under `--deps` stage 6 or `--scrub` stage 3** — `deps` runs `--check` only; `scrub` is read-only.
4. **Never auto-resolve diverged branches or quarantine** — report and ask on divergence.
