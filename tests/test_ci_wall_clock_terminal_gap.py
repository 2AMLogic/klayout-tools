"""Replay the static-timing job from run 47185290689, attempt 1 (#8853)."""

import json
from datetime import datetime, timezone
from pathlib import Path

import pytest

from test_ci_wall_clock_checkout import (
    BUDGET_FILE,
    EXIT_BREACH,
    EXIT_OK,
    _args,
    _run,
    job_durations,
)

FIXTURE = (
    Path(__file__).parent / "fixtures/ci_wall_clock/static_timing_144535927672.json"
)
JOB_END = datetime(2026, 12, 3, 19, 31, 36, tzinfo=timezone.utc)


@pytest.fixture
def job() -> dict:
    return json.loads(FIXTURE.read_text())


def _report(tmp_path: Path, job: dict, expected_exit: int) -> dict:
    result = _run(*_args(tmp_path, job, "--format", "json", budget=BUDGET_FILE))
    assert result.returncode == expected_exit, result.stdout + result.stderr
    return json.loads(result.stdout)


def test_recorded_job_excludes_only_its_terminal_gap_and_checkout(tmp_path, job):
    report = _report(tmp_path, job, EXIT_OK)
    (row,) = report["jobs"]
    assert row["budget_seconds"] == 150
    assert row["seconds"] == report["total_job_seconds"] == 79
    assert row["total_seconds"] == report["run_wall_clock_seconds"] == 172
    assert row["terminal_gap_seconds"] == report["total_terminal_gap_seconds"] == 90
    assert row["checkout_seconds"] == 3
    assert report["breaches"] == []
    assert job_durations({"jobs": [job]}, now=JOB_END) == ({job["name"]: 79}, [], [])


def test_timed_post_job_work_still_breaches(tmp_path, job):
    post_step = job["steps"][-4]  # Post Set up uv
    post_step["completed_at"] = job["completed_at"]
    for step in job["steps"][-3:]:
        step.update(started_at=job["completed_at"], completed_at=job["completed_at"])
    report = _report(tmp_path, job, EXIT_BREACH)
    assert report["total_job_seconds"] == 169
    (breach,) = report["breaches"]
    assert (breach["kind"], breach["actual_seconds"], breach["budget_seconds"]) == (
        "compute",
        169,
        150,
    )
    assert job_durations({"jobs": [job]}, now=JOB_END) == ({job["name"]: 169}, [], [])


@pytest.mark.parametrize(
    "change",
    [
        {"name": "Post Set up uv"},  # The payload ends before the terminal marker.
        {"status": "in_progress"},
        {"completed_at": None},
        {"completed_at": "invalid"},
        {"completed_at": "2026-12-03T19:30:06"},  # Missing timezone.
        {"completed_at": "2026-12-03T19:28:43Z"},  # Before the job.
        {"completed_at": "2026-12-03T19:31:37Z"},  # After the job.
        {"started_at": "2026-12-03T19:29:00Z", "completed_at": "2026-12-03T19:29:00Z"},
    ],
)
def test_uncertain_terminal_marker_keeps_time_chargeable(tmp_path, job, change):
    # Even an in-bounds marker is ambiguous if another recorded step ends later.
    job["steps"][-1].update(change)
    report = _report(tmp_path, job, EXIT_BREACH)
    assert report["total_job_seconds"] == 169
    assert job_durations({"jobs": [job]}, now=JOB_END) == ({job["name"]: 169}, [], [])


def test_running_peer_keeps_elapsed_lower_bound_even_with_terminal_step(job):
    job.update(completed_at=None, status="in_progress", conclusion=None)
    assert job_durations({"jobs": [job]}, now=JOB_END) == (
        {job["name"]: 169},
        [job["name"]],
        [],
    )


def test_unfinished_post_step_makes_terminal_marker_ambiguous(tmp_path, job):
    job["steps"][-2].update(status="in_progress", completed_at=None)
    assert _report(tmp_path, job, EXIT_BREACH)["total_job_seconds"] == 169
    assert job_durations({"jobs": [job]}, now=JOB_END) == ({job["name"]: 169}, [], [])


def test_inter_step_gap_stays_in_compute(tmp_path, job):
    clippy = job["steps"][5]
    clippy["completed_at"] = clippy["started_at"]  # 24 s until the next step
    assert _report(tmp_path, job, EXIT_OK)["total_job_seconds"] == 79
    assert job_durations({"jobs": [job]}, now=JOB_END) == ({job["name"]: 79}, [], [])


@pytest.mark.parametrize(("rebuild_count", "expected"), [(1, 48), (4, 0)])
def test_terminal_gap_with_cache_miss_and_checkout(
    tmp_path, job, rebuild_count, expected
):
    # A cache miss excludes 7 s restore + 24 s rebuild. Duplicated rebuilds
    # simulate overlapping timestamps that would overrun the job envelope.
    rebuild = job["steps"][5]
    rebuild["name"] = "Rebuild tool (cache miss only)"
    job["steps"][5:6] = [rebuild] * rebuild_count
    report = _report(tmp_path, job, EXIT_OK)
    (row,) = report["jobs"]
    assert row["seconds"] == expected
    excluded = (
        row["cache_miss_seconds"]
        + row["checkout_seconds"]
        + row["terminal_gap_seconds"]
    )
    assert excluded + row["seconds"] == row["total_seconds"] == 172
    assert job_durations({"jobs": [job]}, now=JOB_END) == (
        {job["name"]: expected},
        [],
        [],
    )
