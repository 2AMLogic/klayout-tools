"""`fixed_basis_jobs`: jobs the CI wall-clock gate always holds to their
committed ceiling (issue #11924).

`Native engines (Rust)` is skipped on most merge groups, so its sample count,
and with it the limit applied to it, moved between a stale 240 s ceiling and a
rolling figure. These tests run the real script against the repo's own budget
file, with synthetic `/jobs` and history payloads.
"""

from __future__ import annotations

import datetime
import json
import os
import subprocess
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).parent.parent
SCRIPT = REPO_ROOT / "scripts" / "check_ci_wall_clock.py"
BUDGET_FILE = REPO_ROOT / ".github" / "ci-wall-clock-budget.json"

JOB = "Native engines (Rust)"
SLOWEST_OBSERVED = 316  # PR #11809 attempt 1, the failure in #11924

# Baseline windows that each gave a different rolling allowance before the job
# was pinned. Each has at least `min_samples` entries, except the starved one.
WINDOWS = {
    "no history": [],
    "too few samples": [197, 266, 211, 131],
    # median 207, MAD 10 -> a rolling allowance of 311 s, under the 316 s run.
    "older fast runs": [197, 266, 211, 131, 207],
    # median 211, MAD 55 -> a rolling allowance of 651 s, over the 632 s run.
    "widely spread": [197, 266, 211, 131, 298],
}


def _verdict(
    tmp_path: Path, seconds: int, baseline: list[int], *, name: str = JOB
) -> tuple[int, dict]:
    start = datetime.datetime(2026, 12, 29, 7, 0, 0)
    end = start + datetime.timedelta(seconds=seconds)
    job = {
        "name": name,
        "started_at": start.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "completed_at": end.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "conclusion": "success",
    }
    jobs = tmp_path / "jobs.json"
    jobs.write_text(json.dumps({"jobs": [job]}))
    history = tmp_path / "history.json"
    runs = [
        {"run_id": 100 + i, "roles": ["baseline"], "jobs": {name: value}}
        for i, value in enumerate(baseline)
    ]
    history.write_text(json.dumps({"schema_version": 1, "runs": runs}))
    env = {k: v for k, v in os.environ.items() if k != "GITHUB_STEP_SUMMARY"}
    result = subprocess.run(
        [
            "python3",
            str(SCRIPT),
            "--jobs-json",
            str(jobs),
            "--history-json",
            str(history),
            "--budget",
            str(BUDGET_FILE),
            "--format",
            "json",
        ],
        capture_output=True,
        text=True,
        env=env,
    )
    assert result.returncode in (0, 1), result.stdout + result.stderr
    return result.returncode, json.loads(result.stdout)


@pytest.mark.parametrize("window", sorted(WINDOWS))
@pytest.mark.parametrize(
    ("seconds", "exit_code"),
    [(SLOWEST_OBSERVED, 0), (2 * SLOWEST_OBSERVED, 1)],
)
def test_native_rust_verdict_does_not_depend_on_the_history_window(
    tmp_path: Path, window: str, seconds: int, exit_code: int
) -> None:
    returncode, payload = _verdict(tmp_path, seconds, WINDOWS[window])
    assert returncode == exit_code
    (job,) = payload["jobs"]
    assert job["basis"] == "fixed"
    assert job["budget_seconds"] == json.loads(BUDGET_FILE.read_text())["jobs"][JOB]


def test_an_unlisted_job_with_history_is_still_judged_against_it(
    tmp_path: Path,
) -> None:
    name = "Native engines (Rust) — static timing"
    _, payload = _verdict(tmp_path, 70, [200] * 5, name=name)
    (job,) = payload["jobs"]
    assert (job["basis"], job["budget_seconds"]) == ("rolling", 300)


def test_every_fixed_basis_job_has_its_own_committed_row() -> None:
    """Without a row a listed job would be held to the default budget, and a
    misspelt name would pin nothing."""
    budget = json.loads(BUDGET_FILE.read_text())
    listed = budget["fixed_basis_jobs"]
    assert isinstance(listed, list) and listed
    assert set(listed) <= set(budget["jobs"])
