"""Tests for scripts/release_ci.py's failure reporter and for how
.github/workflows/release.yml wires it (issues #6911, #5005).

The release workflow has three jobs (``bump``, ``publish-bump``, ``tag``). A red
``bump`` or ``publish-bump`` is reported by the ``report-failure`` job through
``release_ci.py``; the ``tag`` job reports itself (it alone knows whether the
tag was already pushed), tested in ``test_release_workflow_tag_report.py``. Both
file the same single "Automated release blocked" tracker.

The forge is a stub (``tests/_release_ci_stub.py``).
"""

from __future__ import annotations

import re
import subprocess
import sys

import yaml

from _release_ci_stub import REPO_ROOT, SCRIPTS, ForgeError, StubForge, rc

WORKFLOW_TEXT = (REPO_ROOT / ".github/workflows/release.yml").read_text()
WORKFLOW = yaml.safe_load(WORKFLOW_TEXT)
JOBS = WORKFLOW["jobs"]

BUMP_JOB = "Compute the version bump (at most once per release interval)"
PUBLISH_JOB = "Publish the bump through fleet-publish (never a direct push)"
GATE_STEP = "Release cadence gate"
PUBLISH_STEP = "Publish version bump (re-checks the gate on the current tip)"
TAG_REPORT_STEP = "Report a failed tag job (single tracking issue)"


def _steps(job: str) -> list[dict]:
    """Steps of a job given its key (``bump``) or its display name."""
    if job in JOBS:
        return JOBS[job]["steps"]
    return next(j for j in JOBS.values() if j.get("name") == job)["steps"]


def _step(job: str, name: str) -> dict:
    return next(s for s in _steps(job) if s.get("name") == name)


# --------------------------------------------------------------------------
# Shared failure reporter
# --------------------------------------------------------------------------

# What a refused publish looks like in the job log: the step's command and env
# sit in a ##[group] (and must never reach the issue), the publisher's answer is
# the output just before the runner's own error line.
PUBLISH_REFUSED_LOG = "\n".join(
    [
        "2026-11-30T10:00:01.1000000Z ##[group]Run set -euo pipefail",
        "2026-11-30T10:00:01.1000001Z set -euo pipefail",
        "2026-11-30T10:00:01.1000002Z env:",
        "2026-11-30T10:00:01.1000003Z   ACTIONS_ID_TOKEN_REQUEST_TOKEN: ***",
        "2026-11-30T10:00:01.1000004Z ##[endgroup]",
        "2026-11-30T10:00:03.2000000Z Attempt 1/5: HTTP 409 head_moved "
        "-- re-reading main",
        "2026-11-30T10:00:09.3000000Z ERROR: the publisher refused the bump: "
        "HTTP 403 wrong_ref (the ref is not refs/heads/main) request_id=r-42",
        "2026-11-30T10:00:09.3100000Z ##[error]Process completed with exit code 1.",
    ]
)


def _failed_job(job_id: int, name: str, failed_step: str, run: int) -> dict:
    return {
        "id": job_id,
        "name": name,
        "conclusion": "failure",
        "html_url": f"https://github.com/acme/widgets/actions/runs/{run}/job/{job_id}",
        "steps": [
            {"name": "Set up job", "conclusion": "success"},
            {"name": failed_step, "conclusion": "failure"},
            {"name": "Post Run actions/checkout", "conclusion": "success"},
        ],
    }


def _log(*lines: str) -> str:
    stamped = [f"2026-11-20T10:00:0{i}.0000000Z {t}" for i, t in enumerate(lines)]
    return "\n".join([*stamped, "2026-11-20T10:00:09.0000000Z ##[error]exit code 1"])


def _report(forge: StubForge, run: int) -> int:
    return rc.main(
        ["report-failure", "--repo", "acme/widgets", "--run-id", str(run)],
        forge_factory=lambda _r: forge,
    )


def _tag_job_tracker_title() -> str:
    """The title the tag job's own reporter files, read from the workflow."""
    run = _step("tag", TAG_REPORT_STEP)["run"]
    prefix = re.search(r'^\s*prefix="([^"]+)"', run, re.M).group(1)
    title = re.search(r'^\s*title="\$prefix ([^"]+)"', run, re.M).group(1)
    return f"{prefix} {title}"


def test_a_bump_path_failure_files_one_tracker_with_step_diagnostic_and_link(
    capsys,
) -> None:
    """The reproduced defect (#5005): a red bump left no issue behind."""
    forge = StubForge()
    run_url = "https://github.com/acme/widgets/actions/runs/{}"

    # 1. bump: the cadence gate refuses (a bad RELEASE_MIN_INTERVAL).
    forge.jobs = [_failed_job(11, BUMP_JOB, GATE_STEP, 100)]
    forge.logs[11] = _log(
        "ERROR: RELEASE_MIN_INTERVAL 'abc' is not a non-negative integer "
        "number of seconds"
    )
    assert _report(forge, 100) == 0
    [tracker] = forge.open_trackers()
    assert tracker["title"] == f'{rc.BLOCKED}: "{GATE_STEP}" failed'
    assert GATE_STEP in tracker["body"] and BUMP_JOB in tracker["body"]
    assert "RELEASE_MIN_INTERVAL 'abc' is not a non-negative integer" in tracker["body"]
    assert run_url.format(100) in tracker["body"]
    assert "Nothing was published" in tracker["body"]
    first = tracker["number"]

    # 2. publish-bump: the publisher refuses. Same issue, now the newest failure.
    forge.jobs = [_failed_job(12, PUBLISH_JOB, PUBLISH_STEP, 101)]
    forge.logs[12] = PUBLISH_REFUSED_LOG
    assert _report(forge, 101) == 0
    [tracker] = forge.open_trackers()
    assert tracker["number"] == first
    assert PUBLISH_STEP in tracker["title"] and PUBLISH_STEP in tracker["body"]
    assert "HTTP 403 wrong_ref" in tracker["body"]
    assert "request_id=r-42" in tracker["body"]
    assert "ACTIONS_ID_TOKEN_REQUEST_TOKEN" not in tracker["body"]  # env text dropped
    assert run_url.format(101) in tracker["body"]
    assert run_url.format(100) not in tracker["body"]
    assert "no fallback by design" in tracker["body"]

    # 3. The tag job's own reporter refreshed the same issue (shared prefix);
    #    the next bump failure refreshes it again rather than filing a second.
    forge.issues[0]["title"] = _tag_job_tracker_title()
    forge.jobs = [_failed_job(13, BUMP_JOB, GATE_STEP, 102)]
    forge.logs[13] = _log("ERROR: shallow clone: the last bump cannot be found")
    assert _report(forge, 102) == 0
    [tracker] = forge.open_trackers()
    assert tracker["number"] == first
    assert "shallow clone" in tracker["body"] and run_url.format(102) in tracker["body"]
    assert len(forge.issues) == 1  # one tracker across all three failures
    assert capsys.readouterr().out.splitlines()[-1].startswith("Updated issue")


def test_an_existing_native_pin_tracker_is_reused() -> None:
    forge = StubForge()
    forge.issues = [
        {"number": 3, "title": "Unrelated bug", "body": "", "state": "open"},
        {"number": 9, "title": rc.BLOCKED + ": old note", "body": "", "state": "open"},
        {"number": 7, "title": rc.NATIVE_TITLE, "body": "old", "state": "open"},
    ]
    forge.jobs = [_failed_job(11, PUBLISH_JOB, PUBLISH_STEP, 100)]
    forge.logs[11] = PUBLISH_REFUSED_LOG
    assert _report(forge, 100) == 0
    assert "update_issue:7" in forge.calls and "create_issue" not in forge.calls
    assert forge.issues[0]["body"] == ""  # unrelated issue untouched


def test_a_closed_tracker_is_not_reopened_or_reused() -> None:
    forge = StubForge()
    forge.issues = [
        {"number": 5, "title": rc.NATIVE_TITLE, "body": "old", "state": "closed"}
    ]
    forge.jobs = [_failed_job(11, PUBLISH_JOB, PUBLISH_STEP, 100)]
    forge.logs[11] = PUBLISH_REFUSED_LOG
    assert _report(forge, 100) == 0
    assert forge.issues[0]["body"] == "old"
    assert len(forge.open_trackers()) == 1


def test_unreadable_log_or_jobs_still_report_with_the_run_link() -> None:
    forge = StubForge()
    forge.jobs = [_failed_job(11, BUMP_JOB, GATE_STEP, 100)]
    forge.log_error = ForgeError("HTTP 403", status=403)
    assert _report(forge, 100) == 0
    [tracker] = forge.open_trackers()
    assert GATE_STEP in tracker["body"] and "could not be read" in tracker["body"]

    forge = StubForge()
    forge.jobs = ForgeError("HTTP 502", status=502)
    assert _report(forge, 100) == 0
    [tracker] = forge.open_trackers()
    assert "actions/runs/100" in tracker["body"]


def test_a_failing_issue_write_fails_the_reporting_step(capsys) -> None:
    forge = StubForge()
    forge.jobs = [_failed_job(11, PUBLISH_JOB, PUBLISH_STEP, 100)]
    forge.logs[11] = PUBLISH_REFUSED_LOG
    forge.issue_write_error = ForgeError("HTTP 403", status=403)
    assert _report(forge, 100) == 1
    assert capsys.readouterr().out.startswith("::error::")


def test_the_cli_entry_point_runs_under_isolated_mode() -> None:
    """The workflow runs ``python3 -I scripts/release_ci.py``: -I drops the script
    directory from sys.path, so the helper's own import of release_forge must work.
    No ``gh`` on PATH makes every forge call fail, which must be reported as the
    step's own failure (exit 1, an error annotation), not a traceback."""
    done = subprocess.run(
        [
            sys.executable,
            "-I",
            str(SCRIPTS / "release_ci.py"),
            "report-failure",
            "--repo",
            "acme/widgets",
            "--run-id",
            "1",
        ],
        env={"PATH": "/nonexistent"},
        capture_output=True,
        text=True,
        check=False,
    )
    assert done.returncode == 1, done.stderr
    assert done.stdout.startswith(
        "::error::Could not file or refresh the blocked-release issue"
    )
    assert "Traceback" not in done.stderr


def test_extract_diagnostic_strips_noise_and_neutralizes_fences() -> None:
    log = (
        "﻿2026-11-20T10:00:00.0000000Z ##[group]Run secret-looking command\n"
        "2026-11-20T10:00:00.0000001Z script text inside the group\n"
        "2026-11-20T10:00:00.0000002Z ##[endgroup]\n"
        "2026-11-20T10:00:01.0000000Z \x1b[31mboom\x1b[0m ``` fenced\n"
        "2026-11-20T10:00:02.0000000Z ##[error]first\n"
        "2026-11-20T10:00:03.0000000Z ##[error]second\n"
    )
    text = rc.extract_diagnostic(log)
    assert "script text inside the group" not in text
    assert "\x1b" not in text and "```" not in text
    assert text.splitlines() == ["boom ''' fenced", "error: first", "error: second"]


# --------------------------------------------------------------------------
# Workflow wiring
# --------------------------------------------------------------------------


def test_reporter_job_names_match_the_workflow() -> None:
    assert JOBS["bump"]["name"] == BUMP_JOB
    assert JOBS["publish-bump"]["name"] == PUBLISH_JOB
    assert rc.JOB_KINDS == {BUMP_JOB: "bump", PUBLISH_JOB: "publish-bump"}
    assert set(rc.JOB_KINDS.values()) <= set(rc.GUIDANCE)
    # The step names the fixtures use are the workflow's real ones.
    assert _step("bump", GATE_STEP)
    assert _step("publish-bump", PUBLISH_STEP)


def test_reporter_job_runs_on_failure_with_the_workflow_issues_token() -> None:
    report = JOBS["report-failure"]
    assert report["needs"] == ["bump", "publish-bump"]
    assert "always()" in report["if"]
    assert "needs.bump.result == 'failure'" in report["if"]
    assert "needs.publish-bump.result == 'failure'" in report["if"]
    assert report["permissions"] == {
        "contents": "read",
        "actions": "read",
        "issues": "write",
    }
    # The workflow token, never a credential that may be the thing that failed.
    assert report["env"]["GH_TOKEN"] == "${{ github.token }}"
    assert "secrets." not in yaml.safe_dump(report)
    assert "release_ci.py report-failure" in yaml.safe_dump(report)


def test_every_job_but_tag_is_covered_by_the_reporter() -> None:
    """A failure in any bump-path job must reach the tracker (#5005 finding):
    a job added later without being listed here would leave the run red and
    silent, so the set of covered jobs is pinned to the workflow's own."""
    covered = set(JOBS["report-failure"]["needs"])
    assert set(JOBS) - {"tag", "report-failure"} == covered
    for job in covered:
        assert f"needs.{job}.result == 'failure'" in JOBS["report-failure"]["if"]


def test_the_tag_job_reports_itself_and_is_not_reported_twice() -> None:
    assert "tag" not in JOBS["report-failure"]["needs"]
    assert "needs.tag" not in JOBS["report-failure"]["if"]
    report = _steps("tag")[-1]
    assert report["name"] == TAG_REPORT_STEP
    assert "failure()" in report["if"]
    # Both reporters find the open issue by the same title prefix, so whichever
    # fails second refreshes the first one's issue.
    assert _tag_job_tracker_title().startswith(rc.BLOCKED + ":")
    assert rc.NATIVE_TITLE.startswith(rc.BLOCKED + ":")


def test_the_reporter_job_mints_no_oidc_token_and_keeps_no_git_credential() -> None:
    report = JOBS["report-failure"]
    assert "id-token" not in report["permissions"]
    checkouts = [s for s in report["steps"] if "actions/checkout@" in s.get("uses", "")]
    assert len(checkouts) == 1
    assert checkouts[0]["with"]["persist-credentials"] is False
    # Every run: script of this job starts strict, like the rest of the workflow.
    for step in report["steps"]:
        if "run" in step:
            assert step["run"].lstrip().startswith("set -euo pipefail")
