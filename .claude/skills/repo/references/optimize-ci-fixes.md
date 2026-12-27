# `/repo:optimize-ci` Reference — Fix shapes (step 3)

Moved verbatim from `commands/repo/optimize-ci.md` (`## 3. Choose the fix shape`). Read this before choosing a fix shape for anything other than path filtering. The required-check rule for path filtering is a safety rule and stays inline in the command.

### Caching — per toolchain

| Toolchain | Preferred fix |
|---|---|
| node (npm/pnpm/yarn) | `actions/setup-node` with `cache: npm\|pnpm\|yarn` (keys on the lockfile) |
| python (pip/poetry/pipenv) | `actions/setup-python` with `cache:` + `cache-dependency-path:` the lockfile; or `astral-sh/setup-uv` (cache on by default — don't disable it) |
| rust | `Swatinem/rust-cache` after the toolchain step (keys on `Cargo.lock` + toolchain) |
| go | `actions/setup-go` default cache (keys on `go.sum`) — remove `cache: false` |
| docker | `docker/build-push-action` with `cache-from: type=gha` / `cache-to: type=gha,mode=max` (or a registry cache) |

For a hand-rolled `actions/cache`: key = `${{ runner.os }}-<tool>-${{ hashFiles('<lockfile>') }}`,
plus `restore-keys: ${{ runner.os }}-<tool>-`, plus `${{ matrix.* }}` in the
key for matrix jobs. The helper reports cache findings as `not measured`
(hit/miss rates need job logs); if the job-minutes context makes one worth
quantifying, fetch a recent job log with `gh run view --log --job <id>` and
count `Cache restored` / `Cache not found` lines.

### Wasted runs

Recommend exactly this, and nothing that cancels default-branch runs:

```yaml
concurrency:
  group: ${{ github.workflow }}-${{ github.event.pull_request.number || github.ref }}
  cancel-in-progress: ${{ github.event_name == 'pull_request' }}
```

An existing unconditional `cancel-in-progress: true` on a workflow that also
runs on default-branch pushes is itself a finding: a burst of merges cancels
intermediate default-branch runs, so some merged commits never get a completed
run. For duplicate `push` + `pull_request` triggers, restrict `on.push.branches`
to the default branch.

### Default-branch workflows

Push-only workflows are audited too, separately from the PR checks. A workflow
is "default-branch" when a push to the repo's resolved default branch can
trigger it: `on.push.branches` / `branches-ignore` patterns (negations
included) are evaluated against the default branch, tag-only, schedule-only,
dispatch-only and other-branch-only workflows are never asked to adopt
anything. Both workflow-level and job-level `concurrency:` (mapping or scalar)
are read.

- `missing-default-branch-concurrency` — a push-only workflow with no group
  queues one full run per merge. Offer `group: ${{ github.workflow }}-${{ github.ref }}`
  with `cancel-in-progress: false`: GitHub keeps one running and one pending
  run per group, and a newer arrival replaces the pending one. Nothing started
  is cancelled. (PR + push workflows get the standard stanza above.)
- `cancel-on-default-branch` — a literal `true` (or `'true'`, `${{ true }}`) is
  unconditional. A `cancelled` default-branch run is no verdict.
- `uncertain-default-branch-cancel` / `uncertain-default-branch-group` — an
  expression the helper cannot evaluate (`${{ inputs.x }}`) is reported as
  uncertain, never assumed to be PR-scoped or isolated. Only `github.event_name`
  and `github.ref` / `ref_name` comparisons against literals are evaluated.
- `unsafe-default-branch-group` — a group with a per-run value (`github.sha`,
  run id) never queues; a group that is only `${{ github.ref }}` is shared by
  every workflow on the ref. A ref-scoped group must also distinguish the
  workflow (`github.workflow` or a literal prefix).

### Heavy default-branch suites (a decision, never an `--apply` edit)

`heavy-default-branch-suite` is report-only. It fires when a workflow runs on
PRs AND on default-branch pushes and its default-branch job-minutes reach the
threshold. The stanza only saves work when a merge lands while the previous
main run is still going; on most repos that is rare, and the lever that saves
is running the suite on the newest default-branch commit on a schedule.

Offer it as an explicit operator decision: add `schedule:` +
`workflow_dispatch:`, skip when the newest default-branch commit already has a
success for THIS workflow and commit, keep the concurrency stanza, the PR
trigger and every required check. State the trade-offs: a post-merge break is
found up to one window later, the bisect range spans every merge in the window,
and PR and post-merge runs may not be equivalent (different trigger or path
filters). This is guidance, not a generated scheduling engine.

**Deploys.** A deploy that waited in the queue still carries the commit that
queued it, which can be older than the default branch. Distinguish the
triggering SHA from the newest verified candidate: the deploy should resolve
the newest verified commit when it starts and refuse a rollback. Candidate
selection and rollback prevention are deployment-specific — the operator
checks them; never advise deploying an unverified branch tip.

### Default-branch measurement

Population: `event == push`, `head_branch ==` the resolved default branch,
original attempt only (`run_attempt` 1/absent; reruns counted and excluded),
per normalized workflow path. Runs without `created_at`/`updated_at` are
excluded and counted (`missingTimestamps`). Cancelled runs stay in the arrival
timeline but not in the cost population.

- **Observed overlap** (diagnostic): runs whose start (`run_started_at`, else
  `created_at`) precedes the `updated_at` of an earlier run. Touching timestamps
  are not overlap. It is NOT runs avoided.
- **Replay estimate**: arrivals (`created_at`, ordered by time then id) are fed
  through GitHub's contract — one running, one pending per group, a newer
  arrival replaces the pending run — using each run's measured wall time. A lone
  arrival during an active run still executes later and saves nothing. Estimated
  minutes = superseded runs x per-run cost. Existing cancellations are reported
  separately (`cancelledRuns`).
- **Per-run cost**: mean job-minutes of up to 10 sampled eligible default-branch
  runs (not the all-event average). With no readable job data it falls back to
  wall time and is labeled `wall-time`, never relabeled job-minutes; with no
  eligible runs it is `not measured`.
- **Window**: a sample capped by `--runs` is flagged (`sampleCapped`) and daily
  figures use the span the sample actually covers, never the requested window.
- **Batching counterfactual** (`alternatives.hourly`, `alternatives.threeHourly`):
  fixed UTC buckets, occupied buckets x per-run cost vs. baseline eligible runs
  x per-run cost. A counterfactual estimate, not observed savings. Cancelled,
  skipped, rerun, and missing-timestamp runs are excluded.
- **Threshold**: `--heavy-main-minutes-per-day`, runner-minutes per day,
  default 300, inclusive.

**Ranking.** The hourly and three-hour alternatives are exclusive and are never
added. The canonical `estMinutesSaved` of a heavy finding is the hourly figure.
The queue replay and batching avoid the same default-branch runs, so each
workflow counts its single largest default-branch figure once
(`estDefaultBranchMinutes`); `summary.estMinutesSavedTotal` applies this and is
the number the fan-out survey ranks on. Critical findings always come first.
