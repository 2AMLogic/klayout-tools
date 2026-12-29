#!/usr/bin/env python3
"""Which of a prior run's job rows the CI wall-clock gate reads as measurements.

Split out of `fetch_ci_wall_clock_history.py` and `check_ci_wall_clock.py`
(#10454), which both sit at their size-ratchet ceilings, because the fetcher
that writes a history entry and the checker that reads it must agree on one
rule:

    Only a job that ran to completion and passed measured what the job costs.

Two kinds of row did not. Neither is thrown away; both are kept as a *lower
bound*:

* **Still running** (`partial_jobs`). A peer is usually in flight when the
  check runs, so its unfinished jobs carry their elapsed-so-far seconds.
* **Failed** (`failed_jobs`). A job that failed stopped where it failed. On
  2026-12-22 fourteen of the fifteen newest `merge_group` runs failed
  `ASAP7 DRC deck fixtures (klayout binary)` at pytest collection after
  26-46 s. Read as duration samples, those set the job's rolling median to
  26 s and its allowance to the 180 s floor times the pool factor, and
  healthy 249 s and 308 s runs of it then failed the gate on two unrelated
  PRs.

A lower bound can show that the pool was slow, never that a job was fast. So
such a row is never a baseline sample and never proof that a same-commit
sibling was clean, and a run that has one has no comparable *total* either:
the sum of the rows that did finish is not what the run cost.

Standard library only, like the gate this serves.
"""

from __future__ import annotations

from datetime import datetime

from ci_wall_clock_steps import (
    UNMEASURABLE_CONCLUSIONS,
    _parse_iso,
    measure_cache_miss,
    measure_checkout,
    measure_terminal_gap,
)

# Conclusions of a job that ran but stopped short of its work. (`cancelled`
# is dropped outright, with the other `UNMEASURABLE_CONCLUSIONS`.)
FAILED_CONCLUSIONS = frozenset({"failure", "timed_out"})


def job_durations(
    payload: object, *, now: datetime
) -> tuple[dict[str, int], list[str], list[str]]:
    """Job name -> seconds, plus the names still running and the names that
    failed. Both lists name jobs whose seconds are only a lower bound."""
    jobs = payload.get("jobs", []) if isinstance(payload, dict) else []
    durations: dict[str, int] = {}
    partial: list[str] = []
    concluded: dict[str, object] = {}
    for job in jobs if isinstance(jobs, list) else []:
        if not isinstance(job, dict):
            continue
        name, started = job.get("name"), job.get("started_at")
        if not isinstance(name, str) or not isinstance(started, str) or not started:
            continue
        if job.get("conclusion") in UNMEASURABLE_CONCLUSIONS:
            continue
        completed = job.get("completed_at")
        try:
            start = _parse_iso(started)
            end = (
                _parse_iso(completed)
                if isinstance(completed, str) and completed
                else None
            )
            seconds = int(((end or now) - start).total_seconds())
        except (ValueError, TypeError):
            continue
        if seconds < 0:
            continue
        excluded = measure_cache_miss(job)[0] + measure_checkout(job)[0]
        if end is not None:
            excluded += measure_terminal_gap(job, start, end)
        seconds -= min(excluded, seconds)
        # A matrix leg can appear twice across re-run attempts; keep the last.
        durations[name] = seconds
        concluded[name] = job.get("conclusion")
        if end is None:
            partial.append(name)
        elif name in partial:
            partial.remove(name)
    failed = sorted(n for n, c in concluded.items() if c in FAILED_CONCLUSIONS)
    return durations, partial, failed


def clean_jobs(run, exclude: frozenset[str]) -> tuple[dict[str, int], bool]:
    """A history run's complete measurements, and whether they are the whole
    run.

    `run` is the checker's `HistoryRun`; only `.jobs` and `.partial_jobs` (its
    lower-bound names: still running, or failed) are read. The flag is False
    when a counted job was only a lower bound, so that the sum of the returned
    seconds is not the run's total compute.
    """
    lower_bound = run.partial_jobs - exclude
    measured = {
        name: seconds
        for name, seconds in run.jobs.items()
        if name not in exclude and name not in lower_bound
    }
    return measured, not lower_bound


def budget_jobs_problem(budget: dict) -> str | None:
    """Why the budget's `jobs` / `fixed_basis_jobs` are unusable, or `None`.

    `fixed_basis_jobs` is optional. When present it must be an array of names
    that each have a `jobs` row: a bare string would be read as a set of
    characters and pin nothing, and a name without a row would be held to the
    default budget.
    """
    jobs = budget.get("jobs", {})
    if not isinstance(jobs, dict):
        return "has a non-object 'jobs' map"
    fixed = budget.get("fixed_basis_jobs", [])
    if not isinstance(fixed, list) or not all(isinstance(n, str) for n in fixed):
        return "has a 'fixed_basis_jobs' that is not an array of job names"
    if unknown := [name for name in fixed if name not in jobs]:
        return f"has 'fixed_basis_jobs' entries with no 'jobs' row: {unknown}"
    return None


def drop_fixed_basis(baselines: dict, budget: dict) -> dict:
    """`baselines` minus the budget's `fixed_basis_jobs` (#11924).

    Those jobs are always judged against their committed ceiling. The native
    jobs are skipped in most merge groups, so how many samples one has, and
    with it which limit applied, moved with the window. Call this after the
    pool-contention estimate, in which these jobs still vote.
    """
    fixed = frozenset(budget.get("fixed_basis_jobs", []))
    return {name: base for name, base in baselines.items() if name not in fixed}
