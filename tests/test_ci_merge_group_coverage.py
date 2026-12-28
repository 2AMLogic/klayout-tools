"""A push to main skips the heavy jobs only when its commit already passed
the merge queue for the same workflow (issue #8483).

The probe is fail-closed: the only way to a skip is a `completed`/`success`
`merge_group` run of the push's own SHA, named in a `::notice::`.
"""

import json
import os
import subprocess
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
WORKFLOWS = ROOT / ".github/workflows"
PROBE = ROOT / "scripts/ci-merge-group-coverage.sh"
SHA = "d63a4b73e02803007298d6858c82ddf2ea93a9c0"
RUN_URL = "https://github.com/owner/name/actions/runs/46669116451"
COVERED = "needs.main-coverage.outputs.covered != 'true'"

FAKE_GH = """\
#!/usr/bin/env python3
import os, sys
open(os.environ["CALL_LOG"], "a").write(sys.argv[-1] + "\\n")
mode = os.environ.get("FAKE_GH_MODE", "ok")
if mode == "error":
    sys.stderr.write("gh: error (HTTP 502): Bad Gateway\\n")
    sys.exit(1)
if mode == "garbage":
    print("<html>not json</html>")
    sys.exit(0)
sys.stdout.write(open(os.environ["FAKE_GH_RESPONSE"]).read())
"""


def _run(
    run_id, status="completed", conclusion="success", event="merge_group", **extra
):
    return {
        "id": run_id,
        "event": event,
        "status": status,
        "conclusion": conclusion,
        "head_sha": SHA,
        "head_branch": "gh-readonly-queue/main/pr-8389-abc",
        "html_url": f"https://github.com/owner/name/actions/runs/{run_id}",
        **extra,
    }


@pytest.fixture
def probe(tmp_path):
    """Runs the real probe under a stubbed `gh`, and hands back what it said."""
    calls = tmp_path / "calls"
    gh = tmp_path / "gh"
    gh.write_text(FAKE_GH)
    gh.chmod(0o755)
    response = tmp_path / "response.json"

    def run(*, event="push", payload=None, mode="ok", workflow="ci.yml"):
        response.write_text(json.dumps(payload if payload is not None else {}))
        env = dict(
            os.environ,
            PATH=f"{tmp_path}{os.pathsep}{os.environ['PATH']}",
            CALL_LOG=str(calls),
            FAKE_GH_MODE=mode,
            FAKE_GH_RESPONSE=str(response),
            GITHUB_EVENT_NAME=event,
            GITHUB_SHA=SHA,
            GITHUB_REPOSITORY="owner/name",
            GITHUB_OUTPUT=str(tmp_path / "out"),
        )
        if event is None:
            env.pop("GITHUB_EVENT_NAME")
        out = tmp_path / "out"
        if out.exists():
            out.unlink()
        result = subprocess.run(
            ["bash", str(PROBE), workflow],
            env=env,
            capture_output=True,
            text=True,
        )
        assert result.returncode == 0, result.stdout + result.stderr
        covered = out.read_text().splitlines()
        paths = calls.read_text().splitlines() if calls.exists() else []
        return covered, result.stdout, paths

    return run


def test_a_covered_push_names_the_covering_run(probe):
    covered, log, paths = probe(
        payload={"total_count": 1, "workflow_runs": [_run(46669116451)]}
    )
    assert covered == ["covered=true"]
    notice = next(line for line in log.splitlines() if line.startswith("::notice::"))
    assert RUN_URL in notice
    assert "46669116451" in notice
    assert SHA in notice
    assert paths == [
        f"repos/owner/name/actions/workflows/ci.yml/runs"
        f"?event=merge_group&status=success&head_sha={SHA}&per_page=5"
    ]


def test_the_probe_targets_the_named_workflow(probe):
    _, _, paths = probe(payload={"workflow_runs": []}, workflow="tt-corpus-sample.yml")
    assert paths == [
        f"repos/owner/name/actions/workflows/tt-corpus-sample.yml/runs"
        f"?event=merge_group&status=success&head_sha={SHA}&per_page=5"
    ]


def test_a_successful_rerun_of_the_merge_group_run_covers(probe):
    covered, log, _ = probe(payload={"workflow_runs": [_run(7, run_attempt=2)]})
    assert covered == ["covered=true"]
    assert "actions/runs/7" in log


@pytest.mark.parametrize(
    "payload",
    [
        pytest.param({"total_count": 0, "workflow_runs": []}, id="no-runs"),
        pytest.param({"workflow_runs": [_run(1, conclusion="failure")]}, id="failed"),
        pytest.param(
            {"workflow_runs": [_run(1, conclusion="cancelled")]}, id="cancelled"
        ),
        pytest.param({"workflow_runs": [_run(1, conclusion="skipped")]}, id="skipped"),
        pytest.param(
            {"workflow_runs": [_run(1, conclusion="timed_out")]}, id="timed-out"
        ),
        pytest.param(
            {"workflow_runs": [_run(1, status="in_progress", conclusion=None)]},
            id="still-running",
        ),
        pytest.param(
            {
                "workflow_runs": [
                    _run(1, status="in_progress", conclusion=None, run_attempt=2)
                ]
            },
            id="rerun-still-running",
        ),
        pytest.param(
            {"workflow_runs": [_run(1, status="queued", conclusion=None)]}, id="queued"
        ),
        pytest.param(
            {"workflow_runs": [_run(1, event="push", head_branch="main")]},
            id="a-push-run-is-not-a-merge-group-run",
        ),
        pytest.param(
            {"workflow_runs": [_run(1, head_sha="a" * 40)]},
            id="a-merge-group-run-for-another-commit",
        ),
        pytest.param(
            {"workflow_runs": [{"status": "completed", "conclusion": "success"}]},
            id="entry-without-event-id-or-url",
        ),
        pytest.param({"workflow_runs": ["garbage"]}, id="non-object-entry"),
    ],
)
def test_no_covering_run_means_the_full_suite(probe, payload):
    covered, log, paths = probe(payload=payload)
    assert covered == ["covered=false"]
    assert len(paths) == 1  # one listing, no retries or second opinions
    assert "::warning::" not in log
    assert f"::notice::No successful merge_group run of ci.yml for {SHA}" in log


@pytest.mark.parametrize(
    ("mode", "payload"),
    [
        pytest.param("error", None, id="api-error"),
        pytest.param("garbage", None, id="not-json"),
        pytest.param("ok", {}, id="no-workflow_runs-key"),
        pytest.param("ok", {"workflow_runs": None}, id="null-list"),
        pytest.param("ok", {"workflow_runs": {}}, id="object-instead-of-list"),
    ],
)
def test_an_unreadable_listing_fails_closed_with_a_warning(probe, mode, payload):
    covered, log, paths = probe(mode=mode, payload=payload)
    assert covered == ["covered=false"]
    assert len(paths) == 1
    assert "::warning::" in log
    assert "::notice::" not in log


@pytest.mark.parametrize(
    "event", ["schedule", "workflow_dispatch", "pull_request", "merge_group"]
)
def test_only_a_push_can_be_covered(probe, event):
    covered, log, paths = probe(event=event, payload={"workflow_runs": [_run(1)]})
    assert covered == ["covered=false"]
    assert paths == []  # the forge is not even asked
    assert "::notice::" not in log


def test_a_missing_event_name_fails_closed(probe):
    covered, _, paths = probe(event=None, payload={"workflow_runs": [_run(1)]})
    assert covered == ["covered=false"]
    assert paths == []


@pytest.mark.parametrize("argument", [[], ["../ci.yml"], ["a?b"], ["ci.yml/../../x"]])
def test_the_probe_takes_a_bare_workflow_file_name(tmp_path, argument):
    out = tmp_path / "out"
    env = dict(os.environ, GITHUB_OUTPUT=str(out))
    env.pop("GH_TOKEN", None)
    result = subprocess.run(
        ["bash", str(PROBE), *argument], env=env, capture_output=True, text=True
    )
    assert result.returncode != 0
    assert "usage" in result.stderr
    assert not out.exists()


# --------------------------------------------------------------------------
# Workflow wiring
# --------------------------------------------------------------------------


def _workflow(name):
    return yaml.safe_load((WORKFLOWS / name).read_text(encoding="utf-8"))


def _needs(job):
    needs = job.get("needs", [])
    return [needs] if isinstance(needs, str) else list(needs)


def _probe_step(workflow):
    (job,) = [workflow["jobs"]["main-coverage"]]
    (step,) = [
        s for s in job["steps"] if "ci-merge-group-coverage.sh" in s.get("run", "")
    ]
    return job, step


@pytest.mark.parametrize(
    ("filename", "unconditional"),
    [("ci.yml", {"lint"}), ("tt-corpus-sample.yml", set())],
)
def test_every_job_except_the_unconditional_ones_skips_through_the_probe(
    filename, unconditional
):
    workflow = _workflow(filename)
    exempt = unconditional | {"main-coverage"}
    assert set(workflow["jobs"]) - exempt  # the wiring below is not vacuous
    for name, job in workflow["jobs"].items():
        if name in exempt:
            assert "main-coverage" not in _needs(job), name
            assert COVERED not in job.get("if", ""), name
            continue
        assert "main-coverage" in _needs(job), name
        if name == "test-gate":
            # Needs the probe but reports on a covered push instead of
            # skipping; the rest of its wiring is pinned in test_ci_test_gate.py.
            assert job["if"].strip() == "always()", name
        elif name == "test-coverage":
            # A PR run collects no coverage (#8489).
            assert job["if"] == (
                f"!cancelled() && {COVERED} && github.event_name != 'pull_request'"
            ), name
        elif name in {"native", "native-statime", "native-techmap", "native-wave"}:
            assert job["if"] == (
                f"!cancelled() && {COVERED} "
                "&& needs.native-changes.outputs.changed != 'false'"
            ), name
        else:
            assert job["if"].strip() in (
                f"!cancelled() && {COVERED}",
                f"always() && {COVERED}",
            ), name


def test_the_coverage_probe_runs_on_every_event_and_only_reads():
    for filename in ("ci.yml", "tt-corpus-sample.yml"):
        job, step = _probe_step(_workflow(filename))
        assert "if" not in job, filename
        assert job["permissions"] == {"contents": "read", "actions": "read"}, filename
        assert job["outputs"] == {"covered": "${{ steps.probe.outputs.covered }}"}, (
            filename
        )
        assert step["id"] == "probe", filename
        assert step["env"] == {"GH_TOKEN": "${{ github.token }}"}, filename
        assert step["run"].strip() == f"scripts/ci-merge-group-coverage.sh {filename}"


def test_lint_runs_on_every_push_including_the_live_canary_read():
    workflow = _workflow("ci.yml")
    lint = workflow["jobs"]["lint"]
    assert "needs" not in lint
    assert "if" not in lint
    (canary,) = [
        s for s in lint["steps"] if s.get("name") == "Canary manifest matches the forge"
    ]
    assert "if" not in canary
    assert "ci-canary-manifest.sh" in canary["run"]
    budget = workflow["jobs"]["wall-clock-budget"]
    assert "main-coverage" in _needs(budget)
    assert budget["if"].strip() == f"always() && {COVERED}"


def test_the_daily_schedule_always_runs_the_full_suite():
    workflow = _workflow("ci.yml")
    # PyYAML reads the Actions key "on" as True.
    schedule = workflow[True]["schedule"]
    assert len(schedule) == 1
    (cron,) = schedule
    assert set(cron) == {"cron"}
    minute, hour, dom, month, dow = cron["cron"].split()
    assert dom == month == dow == "*"
    assert minute.isdigit() and hour.isdigit()
    assert int(minute) != 0  # off the hour: the shared scheduler is congested on it
    # The schedule is what keeps main's caches warm and pays CI principles
    # rule 10; the probe treats it like every other non-push event (never covered).


def test_tt_corpus_sample_needs_no_schedule_of_its_own():
    workflow = _workflow("tt-corpus-sample.yml")
    assert "schedule" not in workflow[True]
    # It saves only the uv cache, whose setup-uv key carries no workflow,
    # ref or event component, so ci.yml's daily run re-saves the same entry.


def test_the_exception_is_recorded_in_the_ci_header():
    text = (WORKFLOWS / "ci.yml").read_text(encoding="utf-8")
    header = text[: text.index("jobs:")]
    assert "#8483" in header
    assert "operator-approved" in header
