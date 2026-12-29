"""`Tests (gate)` is the single check the `main` ruleset requires for the test
suite (issue #9367), so the `test` matrix can change shape (#9369, #11405)
without leaving PRs pending on a check name that no longer exists.

The verdict is the `run:` script of the job's one step in ci.yml, computed
from the results of the jobs it `needs:`. It is an allow-list: every test leg
and the coverage job `success` (a PR run has no coverage job), or both skipped
because a probe that itself succeeded found the commit already verified by
its merge group (#8483). Everything else fails -- CI principles rules 6 and 7:
a check that did not run must not read as a check that passed.

The job checks out nothing (issue #11671): the verdict reads only its five
inputs, so a fetch that stalls can no longer stand between green legs and
their verdict. Every run of the verdict here is that exact `run:` text under
bash, from a working directory that holds no repository at all.
"""

import os
import subprocess
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = ROOT / ".github/workflows/ci.yml"
VERDICT_STEP = "Did every Tests (Python) leg pass?"
PASSED = dict(
    MAIN_COVERAGE_RESULT="success",
    COVERED="false",
    TEST_RESULT="success",
    COVERAGE_RESULT="success",
    EVENT_NAME="merge_group",
)
INPUTS = tuple(PASSED)


def output(result):
    return result.stdout + result.stderr


def _jobs():
    text = WORKFLOW.read_text(encoding="utf-8")
    return yaml.safe_load(text)["jobs"]


def _verdict_step():
    """The verdict step as the workflow configures it -- the thing CI runs."""
    (step,) = _jobs()["test-gate"]["steps"]
    assert step["name"] == VERDICT_STEP
    return step


@pytest.fixture
def workspace(tmp_path):
    """A gate runner's workspace with nothing fetched into it: the job has no
    checkout step, so no repository is there when the verdict runs."""
    path = tmp_path / "workspace"
    path.mkdir()
    return path


@pytest.fixture
def gate(tmp_path, workspace):
    """Runs the workflow's exact verdict script, from the empty `workspace`,
    on given job results; `None` leaves an input unset."""

    def run(**inputs):
        values = {**PASSED, **inputs}
        env = {k: v for k, v in os.environ.items() if k not in INPUTS}
        env.update({k: v for k, v in values.items() if v is not None})
        script = tmp_path / "verdict.sh"
        script.write_text(_verdict_step()["run"], encoding="utf-8")
        return subprocess.run(
            ["bash", str(script)],
            cwd=workspace,
            env=env,
            capture_output=True,
            text=True,
        )

    return run


# --------------------------------------------------------------------------
# The verdict
# --------------------------------------------------------------------------


def test_every_test_leg_succeeded_passes(gate):
    result = gate()
    assert result.returncode == 0
    assert "::error::" not in output(result)
    assert "::notice::" not in output(result)


@pytest.mark.parametrize(
    "test_result",
    [
        "failure",
        "cancelled",
        "skipped",
        "timed_out",
        "neutral",
        "Success",
        "success ",
    ],
)
def test_anything_but_success_fails_an_uncovered_run(gate, test_result):
    result = gate(TEST_RESULT=test_result)
    assert result.returncode == 1
    assert "::error::" in output(result)
    assert f"test='{test_result}'" in output(result)
    assert "probe=success, covered='false'" in output(result)


def test_a_covered_push_passes_without_running_the_suite(gate):
    result = gate(
        COVERED="true",
        TEST_RESULT="skipped",
        COVERAGE_RESULT="skipped",
        EVENT_NAME="push",
    )
    assert result.returncode == 0
    assert "::notice::" in result.stdout
    assert "#8483" in result.stdout
    assert "::error::" not in output(result)


@pytest.mark.parametrize("event", ["merge_group", "schedule", "pull_request"])
def test_only_a_push_may_skip_both_jobs(gate, event):
    result = gate(
        EVENT_NAME=event,
        COVERED="true",
        TEST_RESULT="skipped",
        COVERAGE_RESULT="skipped",
    )
    assert result.returncode == 1
    assert "::error::" in output(result)


@pytest.mark.parametrize(
    ("probe", "covered", "test_result"),
    [
        pytest.param("success", "false", "skipped", id="skipped-but-uncovered"),
        pytest.param("success", "", "skipped", id="probe-never-answered"),
        pytest.param("success", "True", "skipped", id="covered-not-lowercase-true"),
        pytest.param("success", "true", "failure", id="covered-but-a-leg-failed"),
        pytest.param(
            "success", "true", "cancelled", id="covered-but-a-leg-was-cancelled"
        ),
        pytest.param("failure", "", "skipped", id="failed-probe-skipped-suite"),
        pytest.param("failure", "true", "skipped", id="failed-probe-claims-covered"),
        pytest.param(
            "cancelled", "true", "skipped", id="cancelled-probe-claims-covered"
        ),
        pytest.param("skipped", "true", "skipped", id="skipped-probe-claims-covered"),
    ],
)
def test_a_skipped_or_red_suite_never_passes_unless_truly_covered(
    gate, probe, covered, test_result
):
    result = gate(
        EVENT_NAME="push",
        MAIN_COVERAGE_RESULT=probe,
        COVERED=covered,
        TEST_RESULT=test_result,
        COVERAGE_RESULT="skipped",
    )
    assert result.returncode == 1
    assert "::error::" in output(result)
    assert "::notice::" not in output(result)


def test_a_pull_request_passes_without_a_coverage_job(gate):
    result = gate(EVENT_NAME="pull_request", COVERAGE_RESULT="skipped")
    assert result.returncode == 0
    assert "::error::" not in output(result)


def test_the_reported_attempt_passes_with_no_repository_on_the_runner(gate, workspace):
    # Issue #11671, PR #11499's CI run 52233942202 attempt 1 (2026-12-28):
    # all four Python shards and Lint passed and the PR run collected no
    # coverage, yet the required gate failed because its checkout fetch never
    # returned and the verdict step never ran. Those inputs come from `needs`
    # and the event alone, so the verdict must reach its result from a
    # workspace that holds nothing -- no checkout, no fetch, no script file.
    assert list(workspace.iterdir()) == []
    result = gate(
        EVENT_NAME="pull_request", TEST_RESULT="success", COVERAGE_RESULT="skipped"
    )
    assert result.returncode == 0
    assert "every Tests (Python) leg succeeded" in result.stdout
    assert "::error::" not in output(result)
    assert list(workspace.iterdir()) == []


@pytest.mark.parametrize("event", ["merge_group", "push", "schedule", "Pull_request"])
def test_a_skipped_coverage_job_fails_every_other_event(gate, event):
    result = gate(EVENT_NAME=event, COVERAGE_RESULT="skipped")
    assert result.returncode == 1
    assert "coverage='skipped'" in output(result)


@pytest.mark.parametrize("event", ["merge_group", "push", "pull_request"])
@pytest.mark.parametrize("coverage_result", ["failure", "cancelled", "timed_out"])
def test_a_red_coverage_job_fails_the_gate(gate, event, coverage_result):
    # A missing or failed shard, or a coverage floor breach.
    result = gate(EVENT_NAME=event, COVERAGE_RESULT=coverage_result)
    assert result.returncode == 1
    assert "::error::" in output(result)


@pytest.mark.parametrize("test_result", ["failure", "cancelled", "skipped"])
def test_a_pull_request_with_a_red_leg_fails(gate, test_result):
    result = gate(
        EVENT_NAME="pull_request", TEST_RESULT=test_result, COVERAGE_RESULT="skipped"
    )
    assert result.returncode == 1


@pytest.mark.parametrize("coverage_result", ["success", "failure", "cancelled"])
def test_a_covered_push_expects_the_coverage_job_skipped_too(gate, coverage_result):
    result = gate(
        EVENT_NAME="push",
        COVERED="true",
        TEST_RESULT="skipped",
        COVERAGE_RESULT=coverage_result,
    )
    assert result.returncode == 1


def test_a_failed_probe_does_not_fail_a_suite_that_ran_and_passed(gate):
    # `test` runs on a red probe (its `if:` is `!cancelled()`), so the commit
    # is verified and the probe's own red job is what surfaces the probe.
    result = gate(MAIN_COVERAGE_RESULT="failure", COVERED="", TEST_RESULT="success")
    assert result.returncode == 0
    assert "::error::" not in output(result)


@pytest.mark.parametrize("missing", sorted(set(INPUTS) - {"COVERED"}))
def test_a_missing_verdict_input_fails_closed(gate, missing):
    result = gate(**{missing: None})
    assert result.returncode == 2
    assert "::error::" in output(result)
    assert missing in output(result)


@pytest.mark.parametrize(
    ("test_result", "returncode"), [("success", 0), ("skipped", 1)]
)
def test_an_absent_covered_flag_is_not_coverage(gate, test_result, returncode):
    assert gate(COVERED=None, TEST_RESULT=test_result).returncode == returncode


# --------------------------------------------------------------------------
# Workflow wiring
# --------------------------------------------------------------------------


def test_the_gate_needs_the_probe_the_test_matrix_and_the_coverage_job():
    job = _jobs()["test-gate"]
    assert job["name"] == "Tests (gate)"
    assert job["needs"] == ["main-coverage", "test", "test-coverage"]
    assert job["if"].strip() == "always()"
    assert job["timeout-minutes"] <= 5
    assert "continue-on-error" not in job
    (verdict,) = job["steps"]
    assert verdict["name"] == VERDICT_STEP
    assert "continue-on-error" not in verdict
    assert verdict["env"] == {
        "MAIN_COVERAGE_RESULT": "${{ needs.main-coverage.result }}",
        "COVERED": "${{ needs.main-coverage.outputs.covered }}",
        "TEST_RESULT": "${{ needs.test.result }}",
        "COVERAGE_RESULT": "${{ needs.test-coverage.result }}",
        "EVENT_NAME": "${{ github.event_name }}",
    }
    assert "uses" not in verdict
    assert verdict["run"].startswith("set -eu")


def test_the_gate_fetches_nothing_so_no_stall_can_stand_before_the_verdict():
    # Issue #11671: the job used to check out only to run
    # scripts/ci-test-gate.sh, so a fetch sat between the Python legs and
    # their verdict, and one that never returned (PR #11499, CI run
    # 52233942202 attempt 1) failed the required check on a head whose four
    # shards had all passed -- even with #11566's step bound in place, which
    # only renamed the failure. The verdict reads its inputs from `needs`
    # and the event, so the job must carry no step that fetches the
    # repository: the verdict is the step's own `run:` script. Anything that
    # needs the tree belongs in a job that has it.
    job = _jobs()["test-gate"]
    assert len(job["steps"]) == 1, "the gate is one step: the verdict"
    (verdict,) = job["steps"]
    assert "uses" not in verdict, "no action, so no actions/checkout fetch"
    assert "checkout" not in verdict["run"].lower()
    assert "scripts/" not in verdict["run"], "the verdict must not run a fetched file"


def test_exactly_one_job_carries_the_required_check_name():
    assert [job["name"] for job in _jobs().values()].count("Tests (gate)") == 1
