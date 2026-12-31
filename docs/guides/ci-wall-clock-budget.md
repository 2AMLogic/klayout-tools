# CI wall-clock budget

`ci.yml` carries a **wall-clock budget**: a final `CI wall-clock budget` job
that measures the run it belongs to and fails if a job or the total compute has
regressed past what recent runs say is normal. Since issue #2615 the comparison
is **cross-run** — a rolling baseline plus a measured pool-contention factor —
rather than a hand-committed constant. This page records the model, the
measurements behind it, and what to do when it fires.

- Budgets / tuning: [`.github/ci-wall-clock-budget.json`](../../.github/ci-wall-clock-budget.json)
- Check: [`scripts/check_ci_wall_clock.py`](../../scripts/check_ci_wall_clock.py)
- History fetcher: [`scripts/fetch_ci_wall_clock_history.py`](../../scripts/fetch_ci_wall_clock_history.py)
- Tests: `tests/test_ci_wall_clock.py`
- Measured replay data: `tests/fixtures/ci_wall_clock/actions_timings.json`

> **Runner pool today: GitHub-hosted.** Since #2624 merged
> (2026-09-30T15:06:07Z) every `ci.yml` job runs on GitHub-hosted
> `ubuntu-24.04`, same-repo and fork PRs alike. The Blacksmith autoscaled pool
> the heavy jobs used from 2026-09-24 is retired. The measurements on this page
> were taken on Blacksmith and are kept as the record of how the model was
> derived; where this page says "the autoscaled pool" it means that pool, in
> the past tense. **The fixed fallback ceilings are owed a re-measure on hosted
> runners** — see [Re-measuring](#re-measuring).
>
> Two jobs, `Tests` and the native extraction cross-checks, can overflow to a
> self-hosted pool when hosted runners are saturated. This is off unless the
> repository variable `CI_OVERFLOW` is set; the comment on `ci.yml`'s `test` job
> has the rules. Merge groups, which the rolling window reads, stay hosted.

## If this check just failed your build

Read the `basis` column in the job's step summary first, then:

1. **`rolling`** — the job took longer than the median of recent `merge_group`
   runs allows, *and* no concurrent run was measurably slow at the same time. If the
   slowdown is real, shrink it. If the new cost is justified, say so in the PR
   and merge: the rolling baseline absorbs it by itself within a few
   `merge_group` runs. **Do not hand-edit `.github/ci-wall-clock-budget.json` — for a job on
   the rolling basis, nothing in its `jobs` map is consulted.**
2. **Believe the pool was busy?** — **re-run the whole run** (or push a fresh
   head); re-running only this job (`--failed`) re-reads the same timings. This is a real answer,
   not a shrug: the check reads other runs of the *same commit*, and a clean
   one downgrades the breach to `UNCONFIRMED`, which exits 0. If it breaches
   again on identical code, the slowness is in the code and the build stays
   red. (Pool contention caused by workloads *outside* this repo's Actions
   history is invisible to the pool factor — this is the case that path
   exists for.)
3. **`fixed ceiling`** — the job is listed in `fixed_basis_jobs` (see
   [Jobs gated on their committed ceiling](#jobs-gated-on-their-committed-ceiling)),
   or it has fewer than `min_samples` runs of history (it is new, was renamed,
   or is usually skipped) and is on the committed fallback. Those numbers
   *are* editable, and a first estimate for a new job belongs there. A job
   that has been *failing* in the merge queue can land here too, because a
   run it failed in is not a sample of it (see
   [A rolling baseline](#1-a-rolling-baseline)). That one is not fixed by
   editing a number: the job is back on its rolling basis as soon as
   `min_samples` runs in which it passed are in the window.
4. **`queue` breach** — never fails the build. It is runner-pool contention,
   not the code (issue #1971); see "Compute breaches vs. queue breaches" below.

## Why this exists

A multi-repo survey of CI wall clock (issue #1971) found that for most 2AM
Logic repos wall clock is dominated by **self-hosted runner queue time, not
compute**. Measured against actual job seconds:

| Repo | worst-run wall | sum(job seconds) | gap |
|---|---:|---:|---|
| `sky130-pll` | 23,350 s | 24 s | ~6.5 h waiting |
| `sky130-ldo` | 2,134 s | 12 s | ~35 min waiting |
| `klayout-tools` | 782 s | 980 s | negative — jobs parallelise |

`klayout-tools` is the exception, and the only one of the surveyed repos whose
CI is genuinely **compute**-bound: its jobs do roughly 1,000 s of real work and
already overlap down to ~400-780 s of wall clock. Getting faster here means
shrinking the work, which is an engineering problem rather than a scheduling
one — and therefore worth a regression gate. Fixing the queue starvation in the
other repos is separate work in *those* repos; nothing on this page addresses
it.

The `test` job's `timeout-minutes` in `ci.yml` allows for cold setup, the
pytest deadline and final validation. Sharded jobs get 100 minutes (#12288)
and unsharded push and schedule jobs get 160 minutes (#11928). A slowdown can
finish inside either limit. The wall-clock budget checks for regressions
against each job's timing history, or against a committed ceiling where a job
has none ([Test legs outside the merge queue](#test-legs-outside-the-merge-queue)).

## Measured baseline (2026-09-17, historical)

This is the profiling that produced the last hand-derived ceilings. It is kept
because the *shape* it describes still holds and because the `baseline` block
in the budget file is still asserted against the fallback ceilings — but the
`budget` columns below are the **fallback** values, not what CI evaluates
today. The live model is described under "The model" above. (The `Tests` rows
were later raised 360 → 420 by PR #2392 and the total 1,500 → 2,100; the table
records the numbers as first derived.)

Measured **2026-09-29** (issue #2612), replacing the 2026-09-17 baseline and
the interim bumps stacked on it. Two runner-pool changes had landed without the
re-measure this page makes mandatory: the 2026-09-24 migration of the heavy
jobs to **Blacksmith autoscaled runners** (`c66f18fd`, #2214) and the
2026-09-28 move of the short and scheduled jobs back to **GitHub-hosted**
(`6da0c9a4`, #2598).

Sample: **273 `ci.yml` runs from 2026-09-24 to 2026-09-29** — main pushes *and*
same-repo PR runs, and deliberately **not** filtered to `--status=success`
runs (see [Re-measuring](#re-measuring) for why, and for the recipe). Each
observation is still a job that itself concluded `success`; each job's numbers
come only from runs where it executed on the runner label `ci.yml` assigns it
*today*, so the two pool migrations cannot blend into one distribution. Run
`36003284901` (2026-09-24) is excluded as a bad-node incident: all four `Tests`
legs spiked together to 724-816 s on a 3,401 s total.

Per job, in seconds (`n` = observations on the job's current runner):

| Job | runner | n | median | p90 | max | budget |
|---|---|---:|---:|---:|---:|---:|
| Tests (Python 3.10) | blacksmith-4vcpu | 188 | 265 | 368 | 996 | 700 |
| Tests (Python 3.11) | blacksmith-4vcpu | 188 | 252 | 366 | 923 | 700 |
| Tests (Python 3.12) | blacksmith-4vcpu | 189 | 256 | 365 | 627 | 700 |
| Tests (Python 3.13) | blacksmith-4vcpu | 190 | 244 | 349 | 824 | 700 |
| Native engines (Rust) | blacksmith-4vcpu | 206 | 62 | 91 | 136 | 240 |
| Native engines (Rust) — static timing | ubuntu-24.04 | 45 | 52 | 64 | 89 | 150 |
| Native engines (Rust) — yield statistics | blacksmith-4vcpu | 205 | 24 | 36 | 84 | 120 |
| Native engines (Rust) — waveform build/query | ubuntu-24.04 | 45 | 22 | 35 | 62 | 120 |
| Native engines (Rust) — technology mapping | ubuntu-24.04 | 45 | 19 | 30 | 36 | 120 |
| klt verify Action smoke test | ubuntu-24.04 | 45 | 25 | 27 | 31 | 120 |
| Tests (numpy cross-check) | ubuntu-latest | 272 | 17 | 20 | 32 | 120 |
| Golden artifacts (hash seed + path varied) | ubuntu-latest | 272 | 16 | 19 | 54 | 120 |
| examples/signoff round-trip | ubuntu-24.04 | 45 | 12 | 16 | 21 | 120 |
| Lint (ruff) | ubuntu-24.04 | 44 | 12 | 16 | 26 | 120 |
| site/ (tsc + vitest) | ubuntu-24.04 | 45 | 9 | 10 | 34 | 120 |

Every row above is now derived from real timings. The two jobs the previous
baseline could only estimate at 300 s — `Golden artifacts (hash seed + path
varied)` (#2225) and `Tests (numpy cross-check)` (#2276) — measure p90 19 s and
20 s, so both drop to the 120 s floor. `examples/signoff round-trip` (#2163)
gains its first row; it had been silently inheriting the 600 s
`default_job_budget_seconds`.

Aggregates, in seconds, over the **35 runs carrying exactly today's job set on
today's runner labels** (the composition changed on 2026-09-28, so older runs
are not comparable totals):

| Aggregate | min | median | p90 | max | budget |
|---|---:|---:|---:|---:|---:|
| total job-seconds (compute) | 1,276 | 1,684 | 2,316 | 2,833 | 3,000 |
| run wall clock (incl. queue) | 260 | 477 | 820 | 1,006 | 1,800 |

### What the profile says

**The four `test` matrix legs are still the whole story.** At a ~253 s median
each they are ~1,010 s of the 1,684 s median total — 60% of all compute — and
each is individually the longest job in the run. Everything else put together
is under 700 s. Any future attempt to make this repo's CI faster starts and
very nearly ends with the Python test matrix: either it gets faster, or it gets
split so the four Python versions stop each paying the full suite's cost.

**The autoscaled (Blacksmith) pool was far noisier than the fixed pool it
replaced.** On the 2026-09-17 baseline a `Tests` leg ran 172-200 s — a 16%
spread from median to max. On Blacksmith the same suite ran a 253 s median
with a 361 s p90, a 412 s p95, and a 996 s max: the max is ~3.9x the median. The median itself grew by
~40%, but that is dwarfed by the tail, and the tail is what the gate kept
firing on — 8 of 72 sampled main-push runs had at least one leg over the old
420 s budget on diffs that touch nothing about test runtime.

**Spikes are single-leg; regressions are not.** The worst sampled runs read
439/442/459/**996** and 314/317/394/**923** — one leg stalls while its three
siblings, running the identical suite on the same pool at the same moment, stay
normal. The excluded 2026-09-24 incident is the opposite shape
(724/741/810/816: all four together), and so is a genuine code regression. This
asymmetry is the basis of the pool-contention factor described under "The
model" below.

**The run is not queue-starved, but it queues deeper under burst.** 1,684 s of
compute finishing in 477 s of wall clock is ~3.5x overlap. The tail is worse
than before: one sampled PR run waited 33 minutes for two Blacksmith legs to
get a machine (2,255 s wall on 1,633 s of compute). That is a queue breach, not
a compute breach — report-only by design, and exactly the signal the wall-clock
threshold exists to surface.

**Short jobs are noisy in relative terms.** `Lint (ruff)` has a 12 s median
and a 55 s max — a 4.5x spread from runner cold-start variance alone. That is
why short jobs get a flat floor rather than a proportional budget: a tight
threshold on a 9-second job measures the runner, not the code. (The floor was
120 s in the fixed-ceiling generation; the rolling model's
`job_floor_seconds` is 180 s.)

## Why the fixed ceilings had to go (issue #2615)

The original model compared **one run's** absolute durations against constants
committed in the budget file. On the shared autoscaled Blacksmith pool of
2026-09-24 → 2026-09-30 that model could no longer tell *"this code got slower"* apart from *"our own dispatch fleet
saturated the pool while this run was on it"*. Measured over 274 `ci.yml` runs,
2026-09-24 → 2026-09-29:

| Situation | The four `Tests (Python 3.1x)` legs |
|---|---|
| Quiet pool | median 253 s, p90 361 s |
| 2026-09-29 **19:39-20:03**, four concurrent runs on four unrelated branches | **every leg of every run** at 849-1247 s |
| 2026-09-29 **17:09-17:12**, four concurrent runs | worst legs 996 / 824 / 664 / 537 s |
| 2026-09-24 run `36003284901` (a genuine whole-matrix slowdown, nothing else on the pool) | 724-816 s |

Two things follow, and they are structural rather than a tuning problem:

1. **Contention inflates every leg of every concurrent run together** — the
   same shape a genuine regression has. No *within-run* statistic separates
   the second row from the fourth, including "take the median of the four
   legs" (which does handle an isolated single-leg spike such as
   `439/442/459/996`, but not this).
2. To stay quiet through row two, a fixed per-leg ceiling would have to sit
   around **1400 s — ~5.5x the median**. At that setting the gate is a
   gross-failure backstop, not a regression detector: the class of regression
   it was built for (#2359/#2392, a 2x constant-factor slowdown) passes
   silently. Re-deriving the constant after every pool change was itself the
   other recurring failure mode (#2406, #2612).

The only thing that distinguishes a slow *run* from slow *code* is **state
from other runs**.

## The model

Three inputs, applied in this order, per job and for total compute.

### 1. A rolling baseline

Each job is compared against the **median** of that same job's duration over
the last `baseline_runs` completed **`merge_group`** runs (listed by event,
never by branch, since #8483: a push to `main` whose commit already passed its
merge group skips the measured jobs, so a `branch=main` listing would hold
skipped runs and the one daily scheduled run; the fetcher also re-checks each
run's `event`, so a listing that ignored the filter cannot admit one). The
allowance is

```
sensitivity = max(job_ratio x median,  median + job_mad_multiplier x MAD,  job_floor_seconds)
```

- **Median and MAD, not mean and standard deviation.** Both survive a minority
  of arbitrarily bad samples, which is exactly the shape of the data — the
  253 s median above comes from a sample whose max is 1247 s. A single
  contended run inside the window cannot drag the gate open.
- **`job_ratio` (1.5)** is the regression band. **`job_mad_multiplier` (8)**
  widens it only for jobs that genuinely are that noisy, instead of loosening
  every job to accommodate the worst one. **`job_floor_seconds` (180)** is the
  successor to the old 120 s floor: a tight threshold on a 12-second job
  measures the runner, not the code.
- **Fewer than `min_samples` (5) observations, or a job listed in
  `fixed_basis_jobs`, ⇒ the committed fixed ceiling.**
  That is what the `jobs` map in the budget file is now *for*: covering a job
  on the day it lands, and covering every job when no history could be
  fetched at all.

**Cancelled-run starvation (#3575).** Merge bursts cancel most `main` runs, and a
cancelled run's jobs are cut short, so they are never used as baselines. A
plain "latest `baseline_runs + 5` completed runs" listing therefore can hold
fewer than `min_samples` usable runs (on 2026-10-16, 15 of the latest 20 were
cancelled), the model never goes active and the check silently falls back to the
fixed ceilings below ("no usable run history supplied"). The fetcher now also
lists `merge_group` runs with `status=success` and `status=failure` directly, merges
them newest-first, and applies the same recency bounds, so the window is filled
from usable runs however many cancelled ones sit between them. A failed extra
listing only costs those samples. If a red run still reports `committed fixed
ceilings`, there genuinely are fewer than `min_samples` usable runs inside
`max_age_days` / `history_not_before`.

The fixed ceilings were not re-derived in that change: no post-2026-09-30
hosted-runner re-measure was taken, and the file's own comment forbids
hand-tuning them to turn a run green.

**Only a job that passed is a sample (#10454).** The window is chosen by
*run*, and a run that concluded `failure` is in it on purpose: keeping only
green runs would drop every run this check itself reddened. A sample is taken
by *job*. Within a baseline run, a job that concluded `failure` (or
`timed_out`) is not a sample of that job, because its duration is how long it
took to fail. The same run is still a sample of every job that passed in it.
It has no *total*, though: the sum of the jobs that did finish is not what
the run cost. This is the job-level filter the [re-measuring](#re-measuring)
recipe applies by hand (`select(.conclusion == "success")`).

The incident behind the rule: on 2026-12-22, 14 of the 15 newest
`merge_group` runs failed `ASAP7 DRC deck fixtures (klayout binary)` at
pytest collection after 26-46 s. Counted as samples, they put that job's
median at 26 s and its allowance at 254 s (the 180 s floor × a 1.41 pool
factor), and a healthy 308 s run of it failed the gate on an unrelated PR.

Dropping those samples must not leave the job with no baseline, so two more
rules go with it:

- **`min_samples` places in the window are kept for the newest *successful*
  runs**, however far behind a streak of failures they sit. The window is
  still `baseline_runs` runs; the oldest failed runs in it give up their
  places. A job that failed all through the streak is then judged against the
  last `min_samples` runs in which it passed. Replayed against the 2026-12-22
  run, that is a 255 s median and a 580 s allowance for the ASAP7 job.
- **With fewer than `min_samples` successful runs** inside `max_age_days` /
  `history_not_before`, a job that failed in the others is short of samples
  and is on its committed fixed ceiling, like a new job. The total is on
  `total_job_budget_seconds` in the same case.

The first rule is what makes the second one rare, and it has to be: the fixed
ceilings are still owed their hosted re-measure. The same replay without the
kept places leaves all five `Tests` legs (1807-2482 s) on their 700 s
ceilings and the 11651 s total on 3700 s, which is six breaches instead of
one.

A failed job's seconds are kept in the history payload and named in its
`failed_jobs`. The check reads them as a **lower bound**, the way it reads a
still-running job's elapsed time: they can show that the pool was slow, never
that the job was fast. [`scripts/ci_wall_clock_samples.py`](../../scripts/ci_wall_clock_samples.py)
holds that rule for the fetcher and the check alike.

### 2. A pool-contention factor

Runs whose window **overlapped this one's** by at least
`min_peer_overlap_seconds` (120 s), on a **different commit**, are direct
evidence of what the pool was doing to everybody at that moment. For each such
peer, its ratios against the same rolling baselines are reduced to their
`peer_quantile` (p90); across peers the **maximum** is taken and clamped into
`[1.0, max_pool_factor]`. Every threshold is then multiplied by it.

- **p90 within a peer, not its median**: contention is heavy-tailed and hits
  the longest jobs hardest, so the median across a peer's ~15 jobs badly
  understates what the pool did to its four test legs.
- **Maximum across peers**: one peer demonstrably suffering is sufficient
  evidence that the pool was bad. This is deliberately the conservative
  direction — the failure this whole issue is about is a gate that cried wolf,
  not one that was too forgiving.
- Only jobs with a baseline of at least `min_baseline_seconds` (30 s) vote,
  and a peer needs `min_peer_jobs` (3) of them to count at all.
- Peers are usually still *in flight* when this check runs. Their unfinished
  jobs contribute elapsed-so-far, which is a **lower bound** — such a job can
  prove the pool was slow, never that it was fast, so one that has not yet
  passed its own baseline is ignored.
- A peer job that *failed* is a lower bound in the same way (#10454): it
  votes only if it had already run past its baseline when it failed.

On the 19:39-20:03 episode this measures a **4.1x** factor; on the 17:09
episode, **2.6-3.2x**; on run `36003284901`, which had nothing else on the
pool, **1.0x**.

### 3. Same-commit corroboration

A compute breach is marked **`UNCONFIRMED`** — reported, annotated as a
warning, exit 0 — when another run of the *same commit* measured the same
subject inside a **quiet-pool** threshold (the same allowance with the pool
factor forced to 1.0). Same code, two verdicts, means the slow one measured
the pool.

A job that failed on that other run, or is still running there, is not such a
measurement (#10454): it stopped, or has not finished. Nor does a run with
one corroborate the *total*, whose sum would be missing that job.

This is the "require the breach to repeat" half of #2615, kept as a filter
rather than as the whole model: it costs a run of latency, so it is not used
to gate the *first* observation (run `36003284901` is a single `main` push and
must still fail), only to absorb the residual false positives the pool factor
cannot see. It is also what makes "re-run the run" a real instruction.

Only the run's *current attempt* is measured (#4751). GitHub's `/jobs`
default `filter=latest` keeps earlier attempts' rows next to the fresh ones,
so rows whose `run_attempt` differs from the run's own are dropped (the report
says how many), as are rows a `--failed` rerun carried over with their old
timestamps. A `--failed` rerun of the budget job alone therefore measures
nothing new: the report says so (`NOTHING NEW WAS MEASURED`) and the earlier
timings are re-read. A full rerun, or a fresh head, is what clears a
pool-contention breach.

### What stays fixed

**`run_wall_clock_budget_seconds` is untouched by the rolling model.** It is
the one number that includes pre-run queue time, it is classified `queue`
rather than `compute`, and a queue breach never fails the build — so there is
nothing for a rolling baseline to protect against there.

### Test legs outside the merge queue

The rolling baseline reads `merge_group` runs, and the test matrix has a
different shape per event (#9369, #11405). Two kinds of leg therefore have no
rolling history and stay on their committed ceilings: `Tests (Python 3.12,
shard k/2)`, which only pull requests run (the merge group splits 3.12 in
four), and the unsharded `Tests (Python 3.1x)` legs of the daily run. Those
rows *are* the gate for those legs, so re-derive them when the suite's cost
changes materially. The rolling *total* compares a pull request with a merge
group, which does about twice the work, so it is loose on pull requests.

The unsharded rows are 8100 s (#11928): the 7500 s `CI_PYTEST_DEADLINE` plus
600 s for warm setup and the steps after pytest, below the job's 9600 s timeout
so that a breach can still be reported. A slower suite meets pytest's deadline
before these rows, so they give no early warning of a slowdown; the rolling rows
of the merge-group shards do. `tests/test_ci_pytest_deadline.py` ties the rows
to the deadline and the timeout.

The two `Tests (Python 3.12, shard k/2)` rows follow the same rule for the
sharded legs (#12288): 4200 s is the 3600 s deadline plus 600 s, below the
job's 6000 s timeout. The other sharded rows are fallbacks, used only when a
job has no rolling history.

### Jobs gated on their committed ceiling

`ci.yml` skips the five `Native engines (Rust)` jobs unless a path they depend
on changed, so most `merge_group` runs hold no sample of them. The window can
then hold fewer than `min_samples` of one however long the job has existed,
and it is on its fixed ceiling. So for these jobs that ceiling is a
**standing gate**, not only a new job's stopgap. On 2026-12-29, at about
06:31Z, only 4 of 15 baseline runs held `Native engines (Rust)` (and 4 held
`— static timing`).

For `Native engines (Rust)` that moved the limit between the 240 s ceiling,
which the job had outgrown, and a rolling figure (#11924). It is therefore
listed in the budget file's `fixed_basis_jobs`: its `jobs` row is the limit
whatever the history says, with no pool factor and no `UNCONFIRMED` downgrade.
It still votes in the pool-contention estimate for the other jobs. A listed job
does not absorb a justified cost increase by itself; re-measure it and edit the
row. The field is optional. When present it must be an array of job names that
each have a `jobs` row; anything else is a hard error (exit 2), so a typo cannot
quietly unpin a job.

| Measured 2026-12-29, `ubuntu-24.04`, successful runs | n | median | p90 | max | ceiling |
|---|---:|---:|---:|---:|---:|
| Native engines (Rust) | 17 | 210 | 300 | 316 | 480 |
| Native engines (Rust) — yield statistics | 17 | 60 | 72 | 95 | 120 |
| Native engines (Rust) — static timing | 17 | 67 | 71 | 74 | 150 |
| Native engines (Rust) — technology mapping | 16 | 14.5 | 18 | 19 | 120 |
| Native engines (Rust) — waveform build/query | 17 | 20 | 25 | 30 | 120 |

Seconds are what the check compares (checkout and cache-miss time excluded), in
`merge_group` and `pull_request` runs together. 480 s is about 1.5x the slowest
run, so a run at twice the slowest (632 s) still fails. The old 240 s came from
a 136 s maximum on Blacksmith. Since then the job has moved to hosted runners
and gained tests, most recently `tests/test_mom_winding_two_port.py` (about
90 s of a 132 s pytest step in run 52445960464). The other four jobs are not
listed: their ceilings hold the measured runs, and when the window has enough
samples they get the usual rolling threshold.

### Where the history comes from

**Live `gh api` reads at check time** — this was #2615's main open design
question, and the alternative (a committed or cached rolling artifact) was
rejected:

- The **concurrency evidence only exists live**. Peers are minutes old and
  frequently still running; no artifact written by an earlier run can contain
  them.
- A committed artifact would be **rewritten by, and conflict between, every
  PR**, and would need a bot push on every `main` run to stay fresh —
  re-introducing "somebody has to maintain the number" in a new shape.
- The **permission already exists**: the `CI wall-clock budget` job grants
  `actions: read` and already calls `gh api` for its own run.
- The cost is bounded: two list calls plus one `/jobs` call per selected run,
  capped by `--max-api-calls`, on a job that deliberately runs on
  `ubuntu-latest` so it is never queued behind the pool it measures.

**Only runs from the current pool are used.** A run's timings describe the
pool it ran on, so the fetcher drops every run *created* before the later of
`max_age_days` (14) before the run being checked and `history_not_before` (the
instant of the last runner-pool change, currently #2624's merge) — once as a
`created=>=` filter on the API listing and again on each returned run, because
the listing's order is not a guarantee. This is not hypothetical: a
`?branch=main&status=completed` listing was observed returning eleven
2026-09-15 runs from two pools ago, which set `Tests` medians of ~210 s against
hosted legs of 284-501 s and falsely reddened a green `main` run. Filtering is
on `created_at`, not `run_started_at`: a re-run executes its original commit's
`ci.yml`, and so its original runner labels. The history payload records the
`cutoff` it applied and how many listed runs it dropped (`dropped_stale_runs`).

**History durations are compute, too.** The fetcher and the checker use
`scripts/ci_wall_clock_steps.py` to measure checkout, cache-miss recovery and
the gap after a completed job's final step. A running peer contributes its
elapsed compute so far as a lower bound.

The trade-off accepted is a dependency on the Actions API, which is why
[`scripts/fetch_ci_wall_clock_history.py`](../../scripts/fetch_ci_wall_clock_history.py)
**never fails**: any error writes a valid, empty history and exits 0, and the
check falls back to the committed ceilings — its pre-#2615 behaviour, not a
broken build. Transient API failures — an HTTP 5xx, a timeout, a dropped
connection — are retried a bounded three times with short backoff first
(#6214, in [`scripts/ci_wall_clock_gh.py`](../../scripts/ci_wall_clock_gh.py));
only a failure that survives them falls back.

### What this model does *not* catch

- **A regression smaller than ~1.5x of the job's median.** On a quiet pool the
  four test legs already spread 255-495 s across ordinary green `main` runs; a
  20% slowdown is below that noise floor and no threshold tuned against it can
  see one without reddening green runs. The 2026-09-29 measurements are the
  evidence, and a dedicated benchmark — not a CI wall-clock gate — is the
  right instrument for that band.
- **A genuine regression that happens to land during a contention episode.**
  The pool factor widens the gate for everyone on the pool, including the one
  PR that really did get slower. It is caught on the next quiet run of the
  same code, typically the `main` run after merge.
- **Contention from workloads outside this repo's Actions history** (other
  repos sharing the pool). No peer run is visible, so the factor stays 1.0.
  Run `36611724105` — a Loom-surfaces resync commit with literally no compute
  change, whose legs ran 422-809 s with no overlapping `ci.yml` run — is the
  measured example, and re-running it is the documented answer.

### Tuning

Everything above is in the budget file's `rolling_window` block; an unknown key
there is a hard error (exit 2) rather than a silent fallback to defaults, so a
typo cannot quietly disable the tuning it claims to apply. Set
`"enabled": false` to fall back entirely to the committed ceilings.
`max_age_days` and `history_not_before` (along with `baseline_runs`,
`peer_window_runs` and `min_peer_overlap_seconds`) are read by
the fetcher, which decides *which* runs are history; the check accepts them in
the block without using them.

## Historical: the last hand-derived generation

The `jobs` numbers still in the budget file are the final fixed-ceiling
generation, kept as the fallback described above. They were derived as:

- **Per job**: roughly `2x p90` of the 2026-09-17 baseline, rounded, with a
  **120 s floor**.
- **Unbudgeted job**: `default_job_budget_seconds` (600 s).
- **Total job-seconds**: 1,500 s, ~37% above the observed 1,094 s max, later
  raised to 1,560 (#2276's numpy cross-check job), 1,800 (PR #1869's multi-box
  PEEC tests) and 2,100 (PR #2392), with the four test legs going 360 → 420 at
  the same time. That compounding of headroom-on-headroom, each step
  individually justified, is what the rolling window replaces.
- **Run wall clock**: 1,800 s, ~2.3x the observed 782 s max — and still the
  live value, since wall clock is out of the rolling model's scope.

## Compute breaches vs. queue breaches

The check **classifies** every breach, because the distinction is the entire
finding of issue #1971 — telling a reader to optimise jobs that are fine is how
six hours of queue time gets misread as slow tests.

- A per-job or total-compute overrun is a **compute** breach: the work grew.
  Shrink it, or let the rolling baseline absorb a justified increase.
- A wall-clock overrun *while compute is within budget* is a **queue** breach:
  runner-pool contention. Optimising the jobs would achieve nothing.

**Only a *confirmed* compute breach fails the build.** A queue-only breach — and
since #2615, an `UNCONFIRMED` compute breach, one another run of the same commit
contradicts — prints its report, annotates as a `::warning::` and lands in the
step summary, then exits 0. Failing a build for contention no PR author can fix
is how a red check earns the reflex of being ignored (a hard queue gate, if ever
wanted, belongs behind an opt-in flag).

A slowdown is never reported as both — when compute is over, the wall-clock
line is suppressed so the actionable breach is not buried.

## Cache-miss rebuilds are not compute

Each `Tests` leg restores pinned **Yosys**, **SymbiYosys + Bitwuzla**,
**Icarus Verilog** and **Verilator** builds from `actions/cache`, and rebuilds
them **from source only when that restore misses** — up to ~570 s per leg, and
in the worst sampled case ~1,780 s. That time is a property of the cache
service, not of the code under test.

Issue #2617: on 2026-09-29/30 the Actions cache service degraded (restores
returning `(500) Internal Server Error`, then reporting "Cache not found" for
entries that existed), every leg rebuilt from source, the check counted that as
compute, and `main` plus every open PR went red. Eleven Judge-approved PRs were
each analysed by hand and all eleven were environmental. A cache outage looked
exactly like a code regression — so the check now tells them apart.

**How the split is made.** The `/jobs` payload the check already reads carries
each job's `steps[]`, so no extra API call and no workflow change is needed.
Per job, the check excludes:

- every step whose name ends with **`" (cache miss only)"`** *and that actually
  ran* — on a cache hit these steps are reported `skipped`, so a rebuild step
  with any other conclusion is an unambiguous miss signal;
- that job's own **`Cache …` / `Post Cache …`** restore and save steps, but
  **only in a job where a rebuild ran**. These are ~1 s each on a healthy run;
  the retry loop of a degraded cache service is exactly when they stop being
  ~1 s, and a freshly built cache also has to be uploaded.

`pytest`, the techmap build and apt installs still count toward compute,
so a slowdown in those steps can breach the budget during a cache miss.
`tests/test_ci_wall_clock.py` pins both halves of that:
`test_cache_miss_rebuild_time_does_not_breach_the_budget` and
`test_a_real_slowdown_alongside_a_cache_miss_still_fails`.

**What you see.** The per-job row shows the compute figure with the excluded
time called out (`(+202s cache miss, excluded)`), a `CACHE MISS:` block names
the affected jobs and the exact rebuild steps, and `--annotate` emits one
`::notice::` per affected job — a notice, not an error, because a missed cache
is neither the author's doing nor the author's to fix. `--format json` keeps it
auditable: per job `cache_miss_seconds`, `cache_miss_steps` and `total_seconds`
(what the GitHub UI shows) alongside the budget-compared `seconds`, plus a
run-level `total_cache_miss_seconds`.

**Run wall clock is *not* adjusted.** It measures the run as it really elapsed,
and its breach is report-only anyway; when a cache miss is present the queue
guidance says so rather than pointing only at runner contention.

**This is a step-name convention, and it is load-bearing.** Renaming those
steps in `ci.yml` without updating `CACHE_MISS_STEP_SUFFIX` /
`CACHE_STEP_PREFIXES` in `scripts/ci_wall_clock_steps.py` would silently fold
rebuild time back into compute and re-create the false-red.
`test_cache_miss_step_naming_convention_still_holds_in_ci_yml` (in
`tests/test_ci_wall_clock_checkout.py`, where the #5964 tests live) guards the
link.

**Raising the budgets is not the alternative.** #2582's 420 → 480 s bump did
not turn its run green, and a budget loose enough to absorb a 1,780 s rebuild
would no longer catch anything real.

## Checkout is fixed setup, not compute (issue #5964)

A job's wall time also includes its `actions/checkout` step(s), and on
2026-11-16 (PR #5942, attempt 1) one stalled at 313 s on a single runner
while the five sibling jobs of the same run checked out in 4-6 s -- so a job
with ~29 s of entirely normal cargo work was classified as a `compute`
breach, and the guidance pointed at shrinking a job that was already fast.

Like the cache miss, that time is measured (`measure_checkout` in
`scripts/ci_wall_clock_steps.py`) and excluded from every job's compute
figure **always** -- not only when it stalls -- because checkout is fixed
git/setup time by construction: the same commit, action pin and repo size on
every job of a run. The history fetcher applies the same subtraction, so the
rolling baseline stays comparable. A slower pytest or cargo step can still breach.

**What you see.** A checkout figure of 60 s or more (`CHECKOUT_STALL_SECONDS`)
gets a per-row `(+Ns checkout, excluded)` flag, a `CHECKOUT STALL:` block
naming the affected jobs, and one `::notice::` per affected job under
`--annotate` -- a notice, not an error, because a stalled checkout is neither
the author's doing nor the author's to fix. `--format json` keeps it
auditable: per job `checkout_seconds` alongside the budget-compared
`seconds`, plus a run-level `total_checkout_seconds`; `total_seconds` still
reconciles with what the GitHub UI shows. Run wall clock is *not* adjusted --
it measures the run as it really elapsed, and its breach is report-only
anyway.

**This is a step-name convention, and it is load-bearing.** The module
matches GitHub's auto-generated names for a bare
`- uses: actions/checkout@<sha>` step (`Run actions/checkout@<sha>` plus its
`Post Run actions/checkout@<sha>` cleanup), confirmed against a recorded
`/jobs` payload (run 43967976263, 2026-11-17). A checkout step given an
explicit `name:` is reported under that name (its cleanup half as `Post ` +
that name), so those are matched too: `ci.yml`'s two double-checkout jobs --
`Tests (numpy cross-check)` and `Golden artifacts (hash seed + path varied)`,
each budgeted 120 s -- name theirs `Check out the primary copy` /
`Check out a second copy at a different filesystem path`, and the
`Check out ` / `Post Check out ` prefixes cover them and their cleanup
halves.
`test_checkout_step_naming_convention_still_holds_in_ci_yml` guards the
link: it fails on any `actions/checkout` step in `ci.yml`, named or bare,
that no prefix matches (unless its job is in `exclude_jobs`), and on any
`name: Check out` step that is not a checkout.

## Time after the final recorded step

When a completed job's step list ends with a completed `Complete job` entry,
the checker deducts the interval from that step's `completed_at` to the job's
`completed_at` from compute. A missing marker, an invalid timestamp or a
timestamp that conflicts with the job or step timings yields no deduction.
Startup, gaps between steps and timed post-job steps still count under the
usual checkout and cache-miss rules.

The JSON report records the deduction in `terminal_gap_seconds` per job and
`total_terminal_gap_seconds` across jobs. The job's `total_seconds` and the
run's wall clock include the full interval. For example, the static-timing
job took 172 s from start to finish. Its 3 s checkout and 90 s after
`Complete job` left 79 s against its 150 s compute budget. [Recorded job](https://github.com/2AMLogic/klayout-tools/actions/runs/47185290689/job/144535927672)

## Fork PRs are report-only

The workflow passes `--report-only` for fork PRs: breaches print as
`::warning::` annotations and the job still exits 0. Same-repo pushes and PRs
gate for real.

The original reason no longer holds. Until 2026-09-30 `ci.yml` routed
same-repo runs to Blacksmith and fork PRs to GitHub-hosted, so a threshold
tuned on Blacksmith numbers would have reddened every fork PR. Since #2624
both run on the same hosted `ubuntu-24.04` runners. `ci.yml` keeps the
carve-out until the fallback ceilings are re-measured on hosted (below); after
that it has no remaining reason to exist.

## Re-measuring

**A pool change no longer requires re-deriving the *rolling* thresholds.**
That was the second failure mode #2615 closed: every per-job and
total-compute threshold on the rolling basis is derived from recent
`merge_group` runs, so moving jobs to another runner pool, or resizing the one
they are on, is absorbed within `min_samples` `merge_group` runs with nothing
to hand-tune. The same goes for a deliberate, justified increase in a job's cost.

**It does still require two edits, and one of them is owed now.**

- **Bump `rolling_window.history_not_before`** to the instant the pool change
  merges, in the same PR. Otherwise the window blends two pools until the old
  pool's runs age out of it, and a listing that happens to return old runs
  compares hosted runs against the old pool (the false red described under
  [Where the history comes from](#where-the-history-comes-from)). For #2624 it
  is `2026-09-30T15:06:07Z`. Until `min_samples` usable `merge_group` runs exist
  after the cutoff, jobs are judged on their fixed ceilings.
- **Re-measure the fixed fallback.** The `jobs` ceilings (other than
  `Native engines (Rust)`, measured on hosted runners for #11924),
  `total_job_budget_seconds` and the `baseline` block describe the pool they
  were measured on. The rolling window does not replace them: they are what
  every job is judged against while the new pool has too little history, and
  whenever the history cannot be fetched at all. **#2624 moved every job from
  Blacksmith to GitHub-hosted runners and owes this re-measure.** The current
  numbers are the 2026-09-29 Blacksmith derivation. Hosted public-repo runners
  are the same 4-vCPU size, so they are a reasonable interim fallback, but
  they are not a hosted measurement. Once the re-measure lands, the fork-PR
  `--report-only` carve-out above can go too.

Beyond a pool change, three things still need a human:

1. **A new or renamed job** — it has no history, so it runs on
   `default_job_budget_seconds` (600 s) or on a row you add to `jobs`. Give it
   a deliberately conservative first estimate and delete nothing; once it has
   `min_samples` runs the rolling window takes over and the row becomes inert,
   unless the job is listed in `fixed_basis_jobs`.
2. **The `baseline` block** in the budget file, which records the 2026-09-29
   profiling and is asserted against the fallback ceilings by
   `tests/test_ci_wall_clock.py::test_repo_budgets_leave_headroom_over_the_measured_baseline`
   so a transcription slip cannot ship a fallback that is already breached.
3. **Re-tuning `rolling_window`** if the model itself starts misfiring. To
   re-derive the raw numbers the way #2615 did:

```bash
REPO=2AMLogic/klayout-tools
# NOTE: no --status=success. Sample runs of BOTH conclusions and filter at the
# JOB level instead -- see "sample failures too" below.
for id in $(gh run list --workflow=ci.yml --limit=50 \
              --json databaseId,conclusion \
              --jq '.[] | select(.conclusion=="success" or .conclusion=="failure")
                    | .databaseId'); do
  gh api "repos/$REPO/actions/runs/$id/jobs?per_page=100" \
    --jq '.jobs[] | select(.conclusion=="success")
          | [.name, ((.labels // []) | join(",")),
             ((.completed_at|fromdateiso8601) - (.started_at|fromdateiso8601))]
          | @tsv'
done
```

Three rules make the resulting numbers trustworthy (all three learned the hard
way in issue #2612):

1. **Sample failures too.** Filtering runs to `--status=success` drops every
   run the budget check itself reddened — i.e. precisely the tail that decides
   whether the budget holds. Filter at the *job* level (`select(.conclusion ==
   "success")`, as above) so a job's own timing is still a clean measurement,
   but let the run's overall conclusion be anything.
2. **Group by runner label, not just by job name.** The `.labels` field above
   records which pool actually served the job. A job that moved pools has two
   distributions in the same name; only the observations on the label `ci.yml`
   assigns it *today* describe the budget you are about to write.
3. **Take aggregates only from runs with today's job set.** `total
   job-seconds` and run wall clock are properties of the whole run, so a run
   from before a job was added (or from a branch that adds one) is not a
   comparable total. Per-job rows have no such constraint and can use the
   wider sample.
4. **Sample the *compute* figure, not the raw job duration.** The one-liner
   above measures `completed_at - started_at`, which still includes any
   cache-miss rebuild the check now excludes (see
   [Cache-miss rebuilds are not compute](#cache-miss-rebuilds-are-not-compute)).
   A cache-outage window therefore inflates the sample exactly where the gate
   no longer looks. The simplest way to get the number the check compares is to
   run the check itself over each sampled run and read `--format json`:

   ```bash
   gh api "repos/$REPO/actions/runs/$id/jobs?per_page=100" > /tmp/jobs.json
   python3 scripts/check_ci_wall_clock.py --jobs-json /tmp/jobs.json \
     --format json --report-only \
     | jq -r '.jobs[] | [.name, .seconds, .cache_miss_seconds] | @tsv'
   ```

   The budgets recorded above predate this split and were derived from raw
   durations, which makes them mildly *conservative* (a touch looser than a
   compute-only derivation would give) — noted rather than corrected here,
   since only the next full re-measure should move those numbers.

Exclude a run only when it is a *distinguishable incident* rather than the
noise the budget exists to tolerate — e.g. `36003284901`, whose four `Tests`
legs spiked together to 724-816 s. Say so in the `baseline.sample` string, and
sanity-check that the excluded run would still breach the budget you derived.

`tests/test_ci_wall_clock.py::test_repo_budgets_leave_headroom_over_the_measured_baseline`
asserts the recorded baseline sits below the budgets, so a transcription slip
cannot ship a budget that is already breached on a green run.

Any re-tuning should be validated by replaying the captured episodes in
`tests/fixtures/ci_wall_clock/actions_timings.json` — the contention runs must
stay green, run `36003284901` must stay red, and the leave-one-out replay over
the fifteen measured `main` runs must stay green.

## Running the check locally

```bash
RUN_ID=<a ci.yml run id>
REPO=2AMLogic/klayout-tools
gh api "repos/$REPO/actions/runs/$RUN_ID/jobs?per_page=100" > /tmp/ci-jobs.json
gh api "repos/$REPO/actions/runs/$RUN_ID"                   > /tmp/ci-run.json

# Optional but recommended -- without it every job falls back to its committed
# fixed ceiling, which is NOT what CI evaluates.
python3 scripts/fetch_ci_wall_clock_history.py \
  --repo "$REPO" --run-id "$RUN_ID" --out /tmp/ci-history.json

python3 scripts/check_ci_wall_clock.py \
  --jobs-json /tmp/ci-jobs.json --run-json /tmp/ci-run.json \
  --history-json /tmp/ci-history.json
```

Exit codes: `0` within budget, a queue-only breach, an `UNCONFIRMED` compute
breach, or `--report-only`; `1` a confirmed compute budget breach; `2` the
check could not run — a malformed budget or history file, or a payload with
nothing measurable in it, never reports a vacuous pass.
