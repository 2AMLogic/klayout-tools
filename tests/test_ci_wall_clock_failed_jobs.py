"""A failed job is not a duration sample in the CI wall-clock gate (issue #10454).

On 2026-12-22 a pytest collection error failed `ASAP7 DRC deck fixtures
(klayout binary)` after 26-46 s in fourteen of the fifteen newest
`merge_group` runs. The history fetcher recorded each time-to-failure as that
job's duration, so its rolling median fell to 26 s and its allowance to the
180 s floor x a 1.41 pool factor = 254 s, and a healthy 308 s run of it failed
the gate on an unrelated PR (#10437; #10436 two minutes earlier, 249 s against
248 s).

The first section replays that shape through both scripts; the rest pin the
rule one consumer at a time. Split from `test_ci_wall_clock.py`, which is at
its file-size-ratchet ceiling, and built on its helpers, as
`test_ci_wall_clock_attempt.py` is.
"""

from __future__ import annotations

import json
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import quote

import pytest

from test_ci_wall_clock import (
    EXIT_BREACH,
    EXIT_CANNOT_RUN,
    EXIT_OK,
    REPO_ROOT,
    _baseline_runs,
    _budget,
    _fetch_budget,
    _history,
    _history_run,
    _jobs,
    _listing_paths,
    _rolling_case,
    _run,
    _run_fetcher,
    _wf_run,
)

sys.path.insert(0, str(REPO_ROOT / "scripts"))
import fetch_ci_wall_clock_history as fetcher
from ci_wall_clock_samples import job_durations

REPO = "owner/name"
ASAP7 = "ASAP7 DRC deck fixtures (klayout binary)"
# Jobs that passed in every run, so the failed runs still baseline them.
SIBLINGS = {"Sibling A": 100, "Sibling B": 200, "Sibling C": 300}
# Fifteen times-to-failure in the measured 20-37 s range (median 28 s).
FAILED_AFTER = [26, 31, 20, 37, 24, 28, 33, 22, 35, 27, 30, 21, 36, 25, 29]
# `max_age_days` (14) before the current run was created.
CUTOFF = ">=2026-12-08T15:19:00Z"


def _api_job(name: str, seconds: int, conclusion: str | None = "success") -> dict:
    """A completed `/jobs` row that ran for `seconds`."""
    start = datetime(2026, 12, 22, 13, 0, tzinfo=timezone.utc)
    return {
        "name": name,
        "started_at": start.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "completed_at": (start + timedelta(seconds=seconds)).strftime(
            "%Y-%m-%dT%H:%M:%SZ"
        ),
        "conclusion": conclusion,
    }


def _run_jobs(asap7: dict | None, scale: float = 1.0) -> dict:
    rows = [_api_job(name, round(s * scale)) for name, s in SIBLINGS.items()]
    return {"jobs": rows + ([asap7] if asap7 else [])}


def _merge_group_run(run_id: int, minute: int, conclusion: str) -> dict:
    """A finished `merge_group` run from before the current run's window."""
    stamp = f"2026-12-22T13:{minute:02d}"
    run = _wf_run(run_id, f"sha{run_id}", "queue", f"{stamp}:00Z", f"{stamp}:59Z")
    run["conclusion"] = conclusion
    return run


def _replay(
    tmp_path: Path, *, green: list[int], asap7_seconds: int = 308
) -> tuple[subprocess.CompletedProcess, dict, dict]:
    """Fetch, then check, a run that follows fifteen failed `merge_group` runs.

    `green` is the ASAP7 duration in each *successful* `merge_group` run that
    sits behind the streak, oldest first. One concurrent PR run measured the
    pool at 1.41x. Returns the check's result and report, and the history.
    """
    current = _wf_run(
        900, "current", "feature/x", "2026-12-22T15:19:00Z", "2026-12-22T15:59:00Z"
    )
    peer = _wf_run(
        700, "other", "feature/y", "2026-12-22T15:25:00Z", "2026-12-22T15:55:00Z"
    )
    current["event"] = peer["event"] = "pull_request"
    failed = [_merge_group_run(800 + i, 30 + i, "failure") for i in range(15)]
    passed = [_merge_group_run(600 + i, 10 + i, "success") for i in range(len(green))]
    newest_first = (passed + failed)[::-1]

    def jobs_path(run: dict) -> str:
        return f"repos/{REPO}/actions/runs/{run['id']}/jobs?per_page=100"

    baseline_path, peer_path = _listing_paths(REPO, CUTOFF)
    listing = f"repos/{REPO}/actions/workflows/ci.yml/runs?event=merge_group"
    responses: dict = {
        f"repos/{REPO}/actions/runs/900": current,
        # The newest-20 `completed` page is filled by the streak first.
        baseline_path: {"workflow_runs": newest_first[:20]},
        peer_path: {"workflow_runs": [peer]},
        f"{listing}&status=success&per_page=20&created={quote(CUTOFF)}": {
            "workflow_runs": passed[::-1]
        },
        jobs_path(peer): _run_jobs(None, scale=1.41),
    }
    for run, seconds in zip(failed, FAILED_AFTER, strict=True):
        responses[jobs_path(run)] = _run_jobs(_api_job(ASAP7, seconds, "failure"))
    for run, seconds in zip(passed, green, strict=True):
        responses[jobs_path(run)] = _run_jobs(_api_job(ASAP7, seconds))

    _, history = _run_fetcher(
        tmp_path, responses, _fetch_budget(tmp_path), "--baseline-runs", "15"
    )
    result = _run(
        "--jobs-json",
        str(_jobs(tmp_path, _run_jobs(_api_job(ASAP7, asap7_seconds))["jobs"])),
        "--budget",
        str(_budget(tmp_path)),
        "--history-json",
        str(tmp_path / "history.json"),
        "--format",
        "json",
    )
    return result, json.loads(result.stdout), history


def _rows(report: dict) -> dict[str, dict]:
    return {row["name"]: row for row in report["jobs"]}


def _baselines(history: dict) -> list[dict]:
    return [entry for entry in history["runs"] if "baseline" in entry["roles"]]


# --------------------------------------------------------------------------
# Replaying the 2026-12-22 shape
# --------------------------------------------------------------------------


def test_replay_fifteen_failed_asap7_runs_do_not_set_its_baseline(
    tmp_path: Path,
) -> None:
    """The reported shape: every baseline run failed the job after 20-37 s,
    the pool factor is 1.41, and the run being judged took a healthy 308 s.

    Before #10454 the job's baseline was the 28 s median of those failures
    and its allowance 254 s (the 180 s floor x 1.41), so this run was a
    confirmed compute breach by 54 s. With no successful sample of the job
    anywhere, it is on its committed ceiling instead -- 600 s here, as in the
    repo's budget file, where the job has no row of its own.
    """
    result, report, history = _replay(tmp_path, green=[])

    baselines = _baselines(history)
    assert len(baselines) == 15
    assert all(entry["failed_jobs"] == [ASAP7] for entry in baselines)
    assert sorted(entry["jobs"][ASAP7] for entry in baselines) == sorted(FAILED_AFTER)

    assert report["model"]["pool_factor"] == 1.41
    rows = _rows(report)
    assert rows[ASAP7]["seconds"] == 308
    assert rows[ASAP7]["basis"] == "fixed"
    assert rows[ASAP7]["budget_seconds"] == 600
    assert rows[ASAP7]["baseline_samples"] is None
    # A failed run still baselines every job that passed in it.
    assert rows["Sibling C"]["basis"] == "rolling"
    assert rows["Sibling C"]["baseline_samples"] == 15
    # No run in the window finished all of its jobs, so none has a total.
    assert report["total_job_budget_basis"] == "fixed"
    assert report["breaches"] == []
    assert result.returncode == EXIT_OK, result.stdout + result.stderr


def test_replay_green_runs_behind_the_streak_keep_the_job_on_its_baseline(
    tmp_path: Path,
) -> None:
    """What 2026-12-22 actually looked like: successful `merge_group` runs sat
    just behind the failures. `min_samples` places in the window are theirs,
    so the job is judged against its healthy runs, not left without history.
    """
    green = [999, 250, 255, 260, 255, 250]  # oldest first; five places kept
    result, report, history = _replay(tmp_path, green=green)

    baselines = _baselines(history)
    clean = [entry["run_id"] for entry in baselines if not entry["failed_jobs"]]
    assert sorted(clean) == [601, 602, 603, 604, 605]
    # The window is still fifteen runs: the five oldest failures made room.
    assert sorted(e["run_id"] for e in baselines if e["failed_jobs"]) == list(
        range(805, 815)
    )

    rows = _rows(report)
    assert rows[ASAP7]["basis"] == "rolling"
    assert rows[ASAP7]["baseline_seconds"] == 255.0
    assert rows[ASAP7]["baseline_samples"] == 5
    assert rows[ASAP7]["budget_seconds"] == 540  # ceil(1.41 x 1.5 x 255)
    assert rows["Sibling C"]["baseline_samples"] == 15
    # Only the five green runs measured every job, so only they have a total.
    assert report["total_job_budget_basis"] == "rolling"
    assert report["breaches"] == []
    assert result.returncode == EXIT_OK, result.stdout + result.stderr


def test_replay_a_real_slowdown_of_the_job_still_fails(tmp_path: Path) -> None:
    """Dropping the failed samples must not stop the gate gating: against the
    same healthy 255 s baseline, a 900 s run is a confirmed compute breach."""
    result, report, _ = _replay(
        tmp_path, green=[250, 255, 260, 255, 250], asap7_seconds=900
    )
    breach = next(b for b in report["breaches"] if b["subject"] == ASAP7)
    assert (breach["kind"], breach["basis"], breach["confirmed"]) == (
        "compute",
        "rolling",
        True,
    )
    assert result.returncode == EXIT_BREACH, result.stdout + result.stderr


# --------------------------------------------------------------------------
# The fetcher: which rows are failed
# --------------------------------------------------------------------------


def test_job_durations_names_the_jobs_that_failed() -> None:
    """Time-to-failure is kept (a peer that failed late is still evidence of a
    slow pool) and named. Across re-run attempts the last row decides."""
    rows = [
        _api_job("Failed", 26, "failure"),
        _api_job("Timed out", 5400, "timed_out"),
        _api_job("Passed", 300),
        _api_job("Retried", 26, "failure"),
        _api_job("Retried", 280),
        _api_job("Cancelled", 5, "cancelled"),
    ]
    now = datetime(2026, 12, 22, 16, 0, tzinfo=timezone.utc)
    durations, partial, failed = job_durations({"jobs": rows}, now=now)
    assert durations == {"Failed": 26, "Timed out": 5400, "Passed": 300, "Retried": 280}
    assert partial == []
    assert failed == ["Failed", "Timed out"]


@pytest.mark.parametrize(
    ("listing", "limit", "expected"),
    [
        # Enough green runs among the newest fifteen: the newest fifteen.
        ("fsfsfsfsfs" + "fffff" + "sssss", 15, list(range(100, 115))),
        # A streak: the five newest green runs replace the five oldest failed.
        ("f" * 15 + "s" * 6, 15, [*range(100, 110), *range(115, 120)]),
        # Fewer green runs than places kept for them: every one is in.
        ("f" * 17 + "ss", 15, [*range(100, 113), 117, 118]),
        # No green run at all: the newest fifteen.
        ("f" * 18, 15, list(range(100, 115))),
        # A window smaller than `min_samples` cannot keep more than it holds.
        ("fffsss", 2, [103, 104]),
    ],
)
def test_the_baseline_window_keeps_places_for_successful_runs(
    listing: str, limit: int, expected: list[int]
) -> None:
    """`listing` is the newest-first `merge_group` listing, one letter per run
    (`s`uccess, `f`ailure), ids counting up from 100; `min_samples` is 5."""
    conclusion = {"s": "success", "f": "failure"}
    runs = [
        _merge_group_run(100 + i, 59 - i, conclusion[letter])
        for i, letter in enumerate(listing)
    ]
    current = _wf_run(
        900, "current", "feature/x", "2026-12-22T15:19:00Z", "2026-12-22T15:59:00Z"
    )
    selected = fetcher.select_runs(
        current,
        runs,
        [],
        {**fetcher.DEFAULTS, "baseline_runs": limit},
        now=datetime(2026, 12, 22, 16, 0, tzinfo=timezone.utc),
    )
    assert [run["id"] for run, roles in selected if "baseline" in roles] == expected


# --------------------------------------------------------------------------
# The check: what a failed row may and may not be evidence of
# --------------------------------------------------------------------------


def _with_failed(run: dict, *names: str, key: str = "failed_jobs") -> dict:
    return {**run, key: list(names)}


def test_a_run_with_a_failed_job_has_no_comparable_total(tmp_path: Path) -> None:
    """The total is the sum of a run's jobs, so a run in which one of them
    failed has none: its other jobs alone are not what the run cost. Ten such
    runs here would otherwise set the total's baseline to their 400 s (and the
    job's own to its 25 s time-to-failure) and fail this healthy 1600 s run."""
    healthy = {"Slow job": 1200, "Other job": 400}
    history = _baseline_runs(healthy, count=5) + [
        _with_failed(
            _history_run(1100 + i, ["baseline"], {**healthy, "Slow job": 25}),
            "Slow job",
        )
        for i in range(10)
    ]
    rows = [_api_job(name, seconds) for name, seconds in healthy.items()]
    result = _run(
        "--jobs-json",
        str(_jobs(tmp_path, rows)),
        "--budget",
        str(_budget(tmp_path)),
        "--history-json",
        str(_history(tmp_path, history)),
        "--format",
        "json",
    )
    report = json.loads(result.stdout)
    by_name = _rows(report)
    assert by_name["Slow job"]["baseline_seconds"] == 1200.0
    assert by_name["Slow job"]["baseline_samples"] == 5
    assert by_name["Other job"]["baseline_samples"] == 15
    assert report["total_job_budget_basis"] == "rolling"
    assert report["total_job_budget_seconds"] == 2160  # 1.35 x the 1600 s median
    assert result.returncode == EXIT_OK, result.stdout + result.stderr


def test_a_job_that_failed_on_a_run_of_this_commit_is_not_a_clean_measurement(
    tmp_path: Path,
) -> None:
    """Same-commit corroboration asks whether identical code was *fast*
    elsewhere. A job that failed there after 26 s was not fast; it stopped."""
    history = _baseline_runs({"Slow job": 300}) + [
        _with_failed(_history_run(3001, ["same-tree"], {"Slow job": 26}), "Slow job"),
    ]
    result, payload = _rolling_case(tmp_path, 600, history)
    breach = next(b for b in payload["breaches"] if b["scope"] == "job")
    assert breach["confirmed"] is True
    assert result.returncode == EXIT_BREACH, result.stdout + result.stderr


@pytest.mark.parametrize("key", ["failed_jobs", "partial_jobs"])
def test_a_run_of_this_commit_with_an_unfinished_job_has_no_clean_total(
    tmp_path: Path, key: str
) -> None:
    """Nor does such a run prove the *total* was within budget: the sum of the
    jobs that did finish is a lower bound, whether the missing one failed or
    is still running."""
    history = _baseline_runs({"Slow job": 300, "Other job": 100}) + [
        _with_failed(
            _history_run(3001, ["same-tree"], {"Slow job": 300, "Extra job": 20}),
            "Extra job",
            key=key,
        ),
    ]
    # Each job is inside its own allowance; only the 650 s total is over the
    # 600 s that a 400 s baseline total allows.
    rows = [_api_job("Slow job", 400), _api_job("Extra job", 250)]
    result = _run(
        "--jobs-json",
        str(_jobs(tmp_path, rows)),
        "--budget",
        str(_budget(tmp_path)),
        "--history-json",
        str(_history(tmp_path, history)),
        "--format",
        "json",
    )
    (breach,) = json.loads(result.stdout)["breaches"]
    assert (breach["scope"], breach["confirmed"]) == ("total", True)
    assert result.returncode == EXIT_BREACH, result.stdout + result.stderr


@pytest.mark.parametrize(
    ("failed_after", "expected"),
    [
        # It ran three times its baseline before failing: the pool was slow.
        (900, (1, 3.0)),
        # It failed at once: that says nothing about the pool, and the two
        # rows left are too few (`min_peer_jobs`) for this peer to vote.
        (26, (0, 1.0)),
    ],
)
def test_a_failed_peer_job_can_only_raise_the_pool_factor(
    tmp_path: Path, failed_after: int, expected: tuple[int, float]
) -> None:
    peer = _history_run(
        2001,
        ["peer"],
        {"Slow job": failed_after, "Other job": 300, "Third job": 300},
    )
    history = _baseline_runs({"Slow job": 300, "Other job": 100, "Third job": 100}) + [
        _with_failed(peer, "Slow job")
    ]
    _, payload = _rolling_case(tmp_path, 400, history)
    model = payload["model"]
    assert (model["peer_runs"], model["pool_factor"]) == expected


def test_a_malformed_failed_jobs_list_cannot_run(tmp_path: Path) -> None:
    history = [
        {**_history_run(1000, ["baseline"], {"Slow job": 300}), "failed_jobs": 1}
    ]
    result, _ = _rolling_case(tmp_path, 300, history)
    assert result.returncode == EXIT_CANNOT_RUN, result.stdout + result.stderr
    assert "'failed_jobs'" in result.stderr
