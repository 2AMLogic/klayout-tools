"""`Tests (gate)` is the single check the `main` ruleset requires for the test
suite (issue #9367), so the `test` matrix can change shape (#9369, #11405)
without leaving PRs pending on a check name that no longer exists.

The verdict is computed by scripts/ci-test-gate.sh from the results of the
jobs it `needs:`. It is an allow-list: every test leg and the coverage job
`success` (a PR run has no coverage job), or both skipped because a probe that
itself succeeded found the commit already verified by its merge group (#8483).
Everything else fails -- CI principles rules 6 and 7: a check that did not run
must not read as a check that passed.
"""

import os
import subprocess
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
GATE = ROOT / "scripts/ci-test-gate.sh"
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


@pytest.fixture
def gate():
    """Runs the real gate script on given job results; `None` leaves an input unset."""

    def run(**inputs):
        values = {**PASSED, **inputs}
        env = {k: v for k, v in os.environ.items() if k not in INPUTS}
        env.update({k: v for k, v in values.items() if v is not None})
        return subprocess.run(
            ["bash", str(GATE)], env=env, capture_output=True, text=True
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


@pytest.mark.parametrize("argument", [["ci.yml"], ["--help"], ["a", "b"]])
def test_the_gate_takes_no_arguments(argument):
    result = subprocess.run(
        ["bash", str(GATE), *argument], capture_output=True, text=True
    )
    assert result.returncode == 2
    assert "usage" in result.stderr


# --------------------------------------------------------------------------
# Workflow wiring
# --------------------------------------------------------------------------


def _jobs():
    text = (ROOT / ".github/workflows/ci.yml").read_text(encoding="utf-8")
    return yaml.safe_load(text)["jobs"]


def test_the_gate_needs_the_probe_the_test_matrix_and_the_coverage_job():
    job = _jobs()["test-gate"]
    assert job["name"] == "Tests (gate)"
    assert job["needs"] == ["main-coverage", "test", "test-coverage"]
    assert job["if"].strip() == "always()"
    assert job["timeout-minutes"] <= 5
    assert "continue-on-error" not in job
    checkout, verdict = job["steps"]
    assert checkout["with"] == {"persist-credentials": False}
    assert "continue-on-error" not in verdict
    assert verdict["env"] == {
        "MAIN_COVERAGE_RESULT": "${{ needs.main-coverage.result }}",
        "COVERED": "${{ needs.main-coverage.outputs.covered }}",
        "TEST_RESULT": "${{ needs.test.result }}",
        "COVERAGE_RESULT": "${{ needs.test-coverage.result }}",
        "EVENT_NAME": "${{ github.event_name }}",
    }
    assert verdict["run"].strip() == "scripts/ci-test-gate.sh"


def test_a_hung_checkout_fails_in_its_step_before_the_job_cap():
    # Issue #11566: a fetch that never returned ate the gate's whole 5-minute
    # job budget (PR #10334), so the required check reported `cancelled` with
    # the verdict step `skipped` and a passing suite had no verdict. The
    # checkout step carries its own bound, strictly inside the job cap, so a
    # hang fails there -- a named `failure` in that step, not a cancellation --
    # while the verdict step still has budget to run. The verdict itself is
    # unchanged and fails closed: a job that never reaches the script fails.
    job = _jobs()["test-gate"]
    checkout, _verdict = job["steps"]
    assert "actions/checkout" in checkout["uses"]
    step_cap = checkout["timeout-minutes"]
    assert isinstance(step_cap, int) and step_cap > 0
    assert step_cap < job["timeout-minutes"], (
        "the checkout bound must leave the gate's verdict room before the job cap"
    )


def test_exactly_one_job_carries_the_required_check_name():
    assert [job["name"] for job in _jobs().values()].count("Tests (gate)") == 1
