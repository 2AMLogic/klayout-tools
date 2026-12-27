---
name: "optimize-ci"
description: "Audit GitHub Actions for wasted CI minutes — change-relevance path filtering (required-check safe), cache keys, superseded runs, default-branch queueing and heavy main suites; ranked by measured savings, report-only unless --apply"
domain: repo
type: command
user-invocable: true
---

# /repo:optimize-ci — Stop CI Doing Work That Cannot Matter

Find the four ways CI routinely wastes runner minutes, prove how much each one
costs from real run history, and propose the fix:

1. **No change-relevance filtering** — full suites on documentation-only PRs,
   heavy jobs on changes that cannot affect them. And the opposite hazard: an
   existing `paths:` filter that omits a real input (a lockfile, the workflow
   file itself, a local action), which lets a breaking change merge green.
2. **Weak or missing caching** — no toolchain cache at all, or a cache keyed so
   it never hits (`github.sha` in the key) or never invalidates (no lockfile
   hash in the key).
3. **Superseded runs** — no `concurrency:` / `cancel-in-progress`, so every push
   to a PR leaves the previous run burning minutes; or duplicate `push` +
   `pull_request` triggers running the same commit twice.
4. **Default-branch cost** — push-only workflows (deploys, main-only suites)
   with no ref-scoped group or an unconditional `cancel-in-progress: true`, and
   heavy suites that re-run on every merge although the PR already ran them.

Modeled on [[deps]]: a report-first audit of repo configuration that proposes
changes and gates writes. The default mode and `--check` never write. `--apply`
writes proposed workflow edits on a branch and opens a PR, under the same
authorization convention as [[deps]] and [[release]]: apply existing
authorization when it covers the concrete edits, otherwise show the diff and
confirm first. Never push to the default branch.

The deterministic half — workflow parsing, trigger/paths/cache/concurrency
extraction, required-check lookup, run-timing aggregation — is
`scripts/repo/repo-optimize-ci.py` in the source checkout, installed to
`.claude/skills/repo/scripts/repo-optimize-ci.py`. Every GitHub call it makes is
a GET. This file is the judgment half: verifying what the helper inferred,
choosing the right fix shape, and writing it.

## Usage

```
/repo:optimize-ci                 # Report findings for this repo, ranked by estimated savings
/repo:optimize-ci --check         # Report only — never writes (same as the default)
/repo:optimize-ci --apply         # Write proposed workflow edits on a branch and open a PR — confirm first
/repo:optimize-ci --all-repos [--owner OWNER]   # Read-only org survey, repos ranked by wasted CI minutes
```

`--all-repos` surveys many repos instead of the invoking one and is **always**
report-only — see "Fan-out survey" below.

## Prerequisites

GitHub Actions only (v1). Confirm before doing anything else, and if either
check fails say so and stop — GitLab CI, Gitea Actions, and CircleCI are out of
scope:

```bash
git config --get remote.origin.url    # → OWNER/REPO; must be a GitHub host
ls .github/workflows/*.y*ml           # at least one workflow file
gh auth status
```

`python3` (3.9+) is required for the helper; it needs nothing outside the
standard library.

## 1. Gather the evidence

```bash
python3 .claude/skills/repo/scripts/repo-optimize-ci.py report --json
```

`report` reads the local checkout's workflows, then (read-only):

- **Required status checks** for the default branch — the union of classic
  branch protection and every ruleset that applies to the branch
  (`repos/O/R/rules/branches/<default>`, which includes org-level rulesets).
  Classic checks come from `repos/O/R/branches/<default>`, whose `protected`
  flag and `protection.required_status_checks` are visible with read access.
  The dedicated `.../protection/required_status_checks` endpoint is only a
  fallback: it answers **404 to every non-admin token even when checks are
  required**, so its 404 means "none" only when the branch reports
  `protected: false`; on a protected (or unreadable) branch it is `unknown`.
  With no readable source, `requiredChecks.state` is `unknown` — never report an
  unreadable source as "no required checks". When one source returned checks
  but another was unreadable, `requiredChecks.partial` is `true`: any workflow
  matching none of the known checks is still treated as possibly required
  (job-level filter only), and an existing workflow-level PR `paths:` filter
  gets an `unverified-required-check-paths` warning to verify by hand.
- **Run history** over the last 30 days (`--days`, `--runs` to widen): runner
  minutes per workflow and per job (sampled from the jobs API), which PR runs
  changed only documentation files (from each PR's file list), which PR runs
  kept running after a newer push to the same PR, and which `push` runs
  duplicated a `pull_request` run of the same commit. If Actions history is
  unreadable or empty, `history.state` is `not measured` and every finding
  still appears, just unranked by minutes — this never fails the command.

  A PR run counts as documentation-only on the PR's whole changed-file list,
  not its first page. The helper follows the list's pages (100 files each)
  until a short page ends it, and stops sooner at a page holding a
  non-documentation file, which settles the answer. A renamed file counts at
  both its previous and its current path. Both must match the documentation
  patterns for the rename to count as documentation-only. A PR whose list cannot
  be read to its end — a page is unreadable, or the list reaches the API's
  3000-file limit with only documentation files so far — is left
  unclassified: out of the `N/M classified PR runs` evidence line and out of
  the header's `PR file lists for X/Y PRs`. When a workflow has PR runs and
  none could be classified, its `unfiltered-pr-workflow` estimate is
  `not measured` (`estMinutesSaved: null`) with the reason on the evidence
  line, never `0`.

  A PR run is tied to its PR by a single attached PR number. Multiple
  distinct attached numbers leave the run ambiguous. GitHub can empty the
  array once a PR merges and its branch is deleted, so the helper then reads
  every page of PRs for the run's head (filtering by head owner and branch
  when available). The helper excludes PRs opened after the run was created.
  PRs already closed or merged before the run are also excluded unless the
  audited workflow explicitly enables the `closed` activity for the run's PR
  event, since closure itself can trigger a run. The head repositories must
  match, and the run's head commit must be the PR's head or one of its commits
  (read from `pulls/N/commits`). Exactly one PR must fit. An incomplete PR listing
  or a candidate that cannot be ruled out leaves the run untied. Several forks
  can share a branch name. Untied or ambiguous runs are left out of both
  estimates, and the `missing-concurrency` evidence line says how many were
  left out. When every PR run of a workflow is left out, both PR estimates are
  `not measured`.

Default-branch evidence (`history.defaultBranchRuns`, per workflow) and the
`heavy-default-branch-suite` threshold are defined in "Default-branch
measurement" in `.claude/skills/repo/references/optimize-ci-fixes.md` (or
`.agents/skills/repo/references/optimize-ci-fixes.md`).
`--heavy-main-minutes-per-day N` overrides the threshold
(default 300 runner-minutes/day); `--runs` raises the sample cap.

Human-readable output (drop `--json`) is the report skeleton in step 4. Use
`scan --root . [--required CONTEXT]... [--required-unknown]` for a fully
offline run.

## 2. Verify what the helper inferred — before recommending anything

The helper's heuristics are deliberately conservative, but they are heuristics.
Check each finding against the repo before it goes in the report:

- **Documentation-only filtering.** The helper's doc-only set is `docs/**`,
  `README*`, `CHANGELOG*`, `CONTRIBUTING*`, `LICENSE*`, issue/PR templates — not
  `**/*.md`, because in a prompt or skill repo markdown *is* the product. Before
  proposing any `paths-ignore:`, grep the jobs' scripts and test suites for the
  candidate files: a README-layout test, a doc linter, a link checker, or a
  generated-docs check means that file is an input and must not be ignored.
  Drop the finding (and say why) if the evidence line shows ~0 docs-only runs —
  a filter that never fires is complexity with no payoff. An estimate of
  `not measured` is not that zero: no PR run could be classified, so keep the
  finding and report it as unmeasured.
- **Inferred inputs** (for under-filtering). The helper counts the workflow file
  itself, root-level manifests/lockfiles for each toolchain it detects in the
  steps (node, python, rust, go, docker), and any `./` local action or reusable
  workflow the jobs call. It does not see monorepo sub-package lockfiles or
  shared directories like `lib/` that the build reads implicitly — read the
  job's commands and add those yourself.
- **Cache false positives.** `cache-key-no-lockfile-hash` is suppressed when
  the key embeds a resolved tool version (`steps.*.outputs.*version*` or a
  literal like `1.2.3`); if it still fires, confirm the key really tracks the
  inputs. `cache-matrix-key-collision` is `medium` only when other steps in the
  job reference `matrix.*` (so cached content can differ per leg); otherwise it
  is `info` — check whether the legs truly install identical content before
  recommending a per-leg key.
- **Required-check matching.** A job's check context is its `name:` (or job id),
  with ` (matrix values)` appended for matrix legs and `caller / callee` for
  reusable workflows. A `${{ matrix.<key> }}` in a name is rendered for each
  leg of the job's matrix, read from its literal values the way GitHub expands
  them: the product of the matrix's own keys, less the `exclude`d legs, with
  each `include` entry extending the original legs it does not contradict (or
  running as a leg of its own), and a key a leg lacks printing empty. So
  `${{ matrix.os }} tests` matches the required check `ubuntu-latest tests`.
  A job is *possibly* required — proven neither way — when a required check
  fits its name but the file does not settle that the job reports it:
  - the name holds an expression that cannot be resolved from the file (a
    matrix built by `fromJSON`, an object value, `inputs.*`, a function call
    such as `format(...)`), and the check fits around its literal text;
  - a value the name needs uses a YAML spelling the helper cannot interpret
    exactly (an anchor or alias, a YAML-only quoted escape, a block or
    multiline scalar, or a numeric form it cannot render reliably);
  - the name renders to the check only for a combination of matrix values that
    is not a leg the helper read (an `exclude`d leg, or values that no single
    leg pairs).

  Its workflow gets the job-level recommendation, and an existing
  workflow-level PR filter gets `unverified-required-check-paths` naming the
  job and the check. Try to settle it before reporting, from the check names
  real PRs show (`gh pr checks <PR>`). **Only a positive observation settles
  it:** a job that reports a required check on any PR is a required check, and
  its workflow-level filter is the critical case. A PR where the job did not
  report that name settles nothing — a dynamic matrix can pick macOS on one PR
  and Ubuntu on the next — so the job stays possibly required and keeps the
  job-level advice. Call it a nonmatch only once every name it can report is
  known (the full set of values its expression takes, from the workflow's
  inputs, variables or the script that builds the matrix) and none of them is
  a required check; say what you compared. A name with literal text before
  its first expression still matches on that prefix alone — confirm those by
  eye as well.
- **Unreadable triggers.** The helper cannot resolve a YAML anchor, alias or
  tag in `on:` — `pull_request: &p {paths-ignore: [...]}`, `on: &o
  {pull_request: {...}}`, an alias standing for either, or an anchored event
  or filter key such as `&f paths-ignore:` — so it cannot see
  whether a workflow-level PR filter is there. Such a workflow gets
  `unverified-required-check-paths` saying the trigger configuration could not
  be read. A readable PR event in a mixed list can still be reported as
  unfiltered. Its recommendation stays at job level until the unread event
  names are verified. Settle this one from the file, not from
  `gh pr checks` (a PR cannot show a filter that did not run): read the `on:`
  block yourself, and if a PR trigger carries a `paths:`/`paths-ignore:` filter
  and a job is a required check, report the critical case. A workflow the
  helper cannot parse at all (`unparseable-workflow`, as with an anchor on its
  own line before the filter's block) asks for the same check by hand. The
  `duplicate-push-pr` finding is withheld the same way: a `push` trigger whose
  configuration the helper could not read (`push: &p {branches: [...]}`, an
  alias to one) is never reported as running on every branch, so read its
  filter by hand before recommending `on.push.branches`; a readable `push:`
  with no filter beside a PR trigger is still reported.

## 3. Choose the fix shape

### Path filtering — the required-check rule is absolute

When a workflow-level `on.pull_request.paths` / `paths-ignore` filter skips the
**whole workflow**, it reports **no status**. Any required check that workflow
provides stays pending and blocks the PR.

So: **never recommend workflow-level `paths:` on a workflow that contains a
required check — or when required checks could not be (fully) read, or a job
there is possibly required (step 2) and you have not settled it.** Recommend the
job-level pattern instead:

```yaml
jobs:
  changes:
    runs-on: ubuntu-latest
    outputs:
      code: ${{ steps.filter.outputs.code }}
    steps:
      - uses: actions/checkout@v4
      - uses: dorny/paths-filter@v3
        id: filter
        with:
          filters: |
            code:
              - 'src/**'
              - 'package.json'
              - 'package-lock.json'
              - '.github/workflows/ci.yml'
  test:
    needs: changes
    if: needs.changes.outputs.code == 'true'
    # ...unchanged...
  ci-gate:                       # ← make THIS the required check
    if: always()
    needs: [changes, test]
    runs-on: ubuntu-latest
    steps:
      - run: |
          [[ "${{ contains(needs.*.result, 'failure') || contains(needs.*.result, 'cancelled') }}" == "false" ]]
```

A skipped *job* reports success, so the gate passes on docs-only PRs and fails
on a real failure. When migrating, the required-check list must switch from
the old job names to the gate in the same change window — say so in the PR.

A workflow with **no** required check — every job a proven nonmatch, none
possibly required — may take a plain workflow-level
`paths-ignore:` instead; that is simpler and is the right recommendation there.
This repo's own `.github/workflows/ci.yml` (the comment above its `test` job,
issue #73) is prior art for choosing visible-but-not-required checks — note the
tradeoff when proposing to make a gate required.

For **under-filtered** workflows, the fix is always additive: put the missing
inputs into `paths:` (or drop them from `paths-ignore:`).

**Read before running this step:** `.claude/skills/repo/references/optimize-ci-fixes.md` (or `.agents/skills/repo/references/optimize-ci-fixes.md`) — the fix shapes for everything except path filtering: the per-toolchain caching table and the hand-rolled `actions/cache` key, the concurrency stanza for wasted runs, the default-branch concurrency findings, the heavy default-branch suite decision (report-only, never an `--apply` edit) and how default-branch minutes are measured and ranked.

## 4. Report

Findings ranked by estimated minutes saved over the sampled window, critical
required-check hazards always first:

```
CI OPTIMIZATION REPORT — OWNER/REPO (3 workflows, default branch main)
======================================================================
Required checks: `ci-gate`, `lint`
Run history: 100 completed runs since 2026-08-30; PR file lists for 25/25 PRs

 1. [critical] ci.yml — required-check-workflow-paths (not measured)
    workflow-level `pull_request` path filter on a workflow whose job(s) `lint` are REQUIRED ...
    fix: Remove the workflow-level `paths:`... job-level filter + aggregator gate
 2. [medium] e2e.yml — unfiltered-pr-workflow (~412 min saved)
    evidence: 14/40 classified PR runs touched only documentation files
 3. [medium] e2e.yml — missing-concurrency (~96 min saved)
    evidence: 9 PR run(s) kept running after a newer push to the same PR
 4. [high] build.yml / test — cache-key-never-hits (not measured)
Verified and dropped: ci.yml unfiltered-pr-workflow — tests/readme.sh reads README.md
```

Say which findings you verified and dropped in step 2, and why, so the report
is not mistaken for the helper's raw output. Under `--check` (and by default)
stop here; name `/repo:optimize-ci --apply` as the next step if anything is
worth fixing.

## 5. `--apply` — write the edits on a branch and open a PR (confirm first)

1. Pick the findings to fix (default: every verified finding with a concrete
   YAML fix). **Never include `heavy-default-branch-suite`** (adding `schedule:`
   or removing/narrowing a `push` or required PR trigger) unless the operator
   explicitly asked for that decision in this invocation; `--apply` never does it
   by default, and never weakens a required PR check. Make one branch off the up-to-date default branch
   (`ci/optimize-<short-topic>`), never the default branch itself. In a
   Loom-managed repo, use a worktree rather than switching the main checkout.
2. Edit the workflow files — minimal, surgical YAML edits that preserve
   comments and ordering. Show the concrete diff and confirm before
   committing, unless existing authorization already covers these edits.
3. Re-run `repo-optimize-ci.py scan --root .` on the branch (with the same
   `--required` contexts) and confirm the fixed findings are gone and nothing
   new appeared.
4. Commit, push the branch, and open a PR whose body lists each finding, its
   evidence line, and — for any path-filter change — the exact required-check
   migration the operator must perform (old check names out, `ci-gate` in).
   Never merge it yourself; CI on the PR is itself the first test of the new
   filters.

Never change branch protection or rulesets from this command. Switching the
required check to a gate job is an operator action, named in the PR body.

## Fan-out survey (`--all-repos`)

A **read-only** survey answering "where is CI wasting the most minutes across
the org?" It never writes, edits, or opens a PR in any repo it enumerates —
`--all-repos` is report-only regardless of `--check`. To act on a row, run
`/repo:optimize-ci --apply` in that repo.

**Read before running the survey:** `.claude/skills/repo/references/optimize-ci-survey.md` (or `.agents/skills/repo/references/optimize-ci-survey.md`) — how the repos are enumerated, the per-repo helper call, the `no CI` and `could not check` rows, the survey table and the figure it ranks on.

## Safety Rules

1. **Never recommend workflow-level `paths:` / `paths-ignore:` on a workflow
   containing a required status check, or when required checks are unknown.**
   A possibly required job (step 2) counts as unknown until it is seen
   reporting a required check, or every name it can report is known and none
   is one. One PR on which it reported another name does not settle it.
   Job-level filter + always-running gate, every time.
2. **Never recommend cancelling default-branch runs.** Cancellation is always
   `${{ github.event_name == 'pull_request' }}` (or `false` on push-only workflows).
   Scheduling a heavy default-branch suite is an operator decision, never an
   automatic edit, and never replaces required PR checks.
3. **Never narrow a filter past a real input.** Lockfiles, manifests, the
   workflow file, local actions/reusable workflows, and shared directories the
   job reads are inputs.
4. **Default and `--check` never write**; `--all-repos` never writes anywhere.
5. **`--apply` writes only on a branch, only after the diff is shown and
   authorized**, and opens a PR — never pushes to or merges into the default
   branch, and never edits branch protection or rulesets.
6. **Quantify, don't opine.** A finding's rank comes from measured minutes; when
   history is unavailable, say `not measured` rather than inventing a number.
