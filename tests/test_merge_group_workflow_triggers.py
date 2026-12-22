"""Merge queue checks must run independently for each combined tree."""

import json
import os
import shlex
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

WORKFLOWS = Path(__file__).resolve().parents[1] / ".github" / "workflows"


@pytest.mark.parametrize("filename", ["ci.yml", "tt-corpus-sample.yml"])
def test_merge_group_trigger_and_concurrency(filename: str) -> None:
    workflow = yaml.safe_load((WORKFLOWS / filename).read_text(encoding="utf-8"))
    # PyYAML reads an unquoted `on` key as True.
    triggers = workflow.get("on", workflow.get(True))
    assert triggers["merge_group"] == {"types": ["checks_requested"]}

    concurrency = workflow["concurrency"]
    assert "github.event.merge_group.head_sha || github.ref" in concurrency["group"]
    assert (
        concurrency["cancel-in-progress"]
        == "${{ github.event_name == 'pull_request' }}"
    )


def test_authorization_rechecks_only_same_repository_merge_group_ci() -> None:
    workflow = yaml.safe_load((WORKFLOWS / "merge-group-check.yml").read_text())
    ci = yaml.safe_load((WORKFLOWS / "ci.yml").read_text())
    triggers = workflow.get("on", workflow.get(True))
    assert triggers == {
        "merge_group": {"types": ["checks_requested"]},
        "workflow_run": {
            "workflows": [ci["name"]],
            "types": ["completed"],
            "branches": ["gh-readonly-queue/**"],
        },
    }
    job = workflow["jobs"]["group-check"]
    assert " ".join(job["if"].split()) == (
        "github.event_name == 'merge_group' || "
        "(github.event_name == 'workflow_run' && "
        "github.event.workflow_run.event == 'merge_group' && "
        "github.event.workflow_run.head_repository.full_name == github.repository)"
    )
    group_sha = (
        "${{ github.event.merge_group.head_sha || github.event.workflow_run.head_sha }}"
    )
    assert workflow["concurrency"] == {
        "group": "merge-group-check-" + group_sha,
        "cancel-in-progress": False,
    }
    (verifier,) = [
        step
        for step in job["steps"]
        if "forge merge-queue group-check" in step.get("run", "")
    ]
    assert verifier["env"]["GROUP_SHA"] == group_sha
    assert verifier["env"]["GH_REPO"] == "${{ github.repository }}"
    assert '--commit "$GROUP_SHA" --repo "$GH_REPO"' in verifier["run"]


def test_authorization_uses_trusted_configuration_and_scoped_permissions() -> None:
    workflow = yaml.safe_load((WORKFLOWS / "merge-group-check.yml").read_text())
    assert workflow["permissions"] == {}
    job = workflow["jobs"]["group-check"]
    assert job["permissions"] == {
        "contents": "read",
        "pull-requests": "read",
        "checks": "read",
        "statuses": "write",
    }
    (checkout,) = [
        step
        for step in job["steps"]
        if step.get("uses", "").startswith("actions/checkout@")
    ]
    assert checkout["with"]["ref"] == "refs/heads/main"
    assert checkout["with"]["persist-credentials"] is False
    assert checkout["with"]["sparse-checkout"] == ".loom"

    (install,) = [step for step in job["steps"] if "LOOM_SHA256" in step.get("env", {})]
    assert install["env"]["LOOM_VERSION"].startswith("v")
    assert len(bytes.fromhex(install["env"]["LOOM_SHA256"])) == 32
    assert "github.com/2AMLogic/loom/releases/download/" in install["run"]
    assert "sha256sum --check -" in install["run"]


JUDGE_APP = "2am-fleet-dispatch-2amlogic[bot]"


def _scoped_trust_step() -> tuple[dict, list[dict]]:
    workflow = yaml.safe_load((WORKFLOWS / "merge-group-check.yml").read_text())
    steps = workflow["jobs"]["group-check"]["steps"]
    (step,) = [s for s in steps if "JUDGE_APP_LOGIN" in s.get("env", {})]
    return step, steps


def test_judge_app_trust_is_scoped_between_checkout_and_verifier() -> None:
    step, steps = _scoped_trust_step()
    assert step["env"]["JUDGE_APP_LOGIN"] == JUDGE_APP
    assert step["env"]["LOOM_CONFIG"] == ".loom/config.json"
    order = [
        next(i for i, s in enumerate(steps) if pred(s))
        for pred in (
            lambda s: s.get("uses", "").startswith("actions/checkout@"),
            lambda s: s is step,
            lambda s: "forge merge-queue group-check" in s.get("run", ""),
        )
    ]
    assert order == sorted(order) and len(set(order)) == 3
    # The trust lives in the job only: the committed configuration does not
    # name the App, so no other consumer of the list accepts its comments.
    committed = json.loads(
        (WORKFLOWS.parents[1] / ".loom" / "config.json").read_text(encoding="utf-8")
    )
    assert JUDGE_APP not in committed["forge"]["trustedCommenters"]


@pytest.mark.skipif(
    shutil.which("jq") is None or shutil.which("bash") is None,
    reason="the workflow step runs jq under bash",
)
def test_judge_app_trust_step_adds_once_and_refuses_a_missing_list(tmp_path) -> None:
    step, _ = _scoped_trust_step()

    def run(config: dict) -> subprocess.CompletedProcess:
        path = tmp_path / "config.json"
        path.write_text(json.dumps(config), encoding="utf-8")
        return subprocess.run(
            ["bash", "-c", step["run"]],
            env={
                "PATH": os.environ["PATH"],
                "JUDGE_APP_LOGIN": step["env"]["JUDGE_APP_LOGIN"],
                "LOOM_CONFIG": str(path),
                "TMPDIR": str(tmp_path),
            },
            capture_output=True,
            text=True,
            check=False,
        )

    before = {
        "forge": {"type": "auto", "trustedCommenters": ["rjwalters"], "gitea": {}},
        "other": {"kept": True},
    }
    path = tmp_path / "config.json"
    assert run(before).returncode == 0
    once = json.loads(path.read_text(encoding="utf-8"))
    assert once["forge"]["trustedCommenters"] == ["rjwalters", JUDGE_APP]
    assert {k: v for k, v in once["forge"].items() if k != "trustedCommenters"} == {
        "type": "auto",
        "gitea": {},
    }
    assert once["other"] == {"kept": True}

    assert run(once).returncode == 0
    assert json.loads(path.read_text(encoding="utf-8")) == once

    refused = run({"forge": {"type": "auto"}})
    assert refused.returncode != 0
    assert "refusing to invent one" in refused.stderr
    assert json.loads(path.read_text(encoding="utf-8")) == {"forge": {"type": "auto"}}


def _run_verifier_against_stub(
    tmp_path: Path, exit_code: int
) -> tuple[subprocess.CompletedProcess, list[str]]:
    """Run the verifier step's script the way GitHub runs a `run:` block on
    Linux (`bash -e`), with `$RUNNER_TEMP/loom-daemon` a stub that records
    its argv and exits `exit_code` -- never the real binary."""
    argv_log = tmp_path / "argv.txt"
    stub = tmp_path / "loom-daemon"
    stub.write_text(
        "#!/bin/sh\n"
        f"printf '%s\\n' \"$@\" > {shlex.quote(str(argv_log))}\n"
        f"exit {exit_code}\n"
    )
    stub.chmod(0o755)
    workflow = yaml.safe_load((WORKFLOWS / "merge-group-check.yml").read_text())
    (verifier,) = [
        step
        for step in workflow["jobs"]["group-check"]["steps"]
        if "forge merge-queue group-check" in step.get("run", "")
    ]
    script = tmp_path / "verify.sh"
    script.write_text(verifier["run"])
    result = subprocess.run(
        ["bash", "-e", str(script)],
        env={
            **os.environ,
            "RUNNER_TEMP": str(tmp_path),
            "GH_TOKEN": "stub-token",
            "GH_REPO": "owner/name",
            "GROUP_SHA": "d63a4b73e028",
        },
        capture_output=True,
        text=True,
    )
    return result, argv_log.read_text().splitlines()


@pytest.mark.parametrize(
    ("stub_exit", "job_exit", "notice"),
    [
        pytest.param(0, 0, False, id="posted-success"),
        # Run 46669116494, job 142719141589 (d63a4b73e): the first run of
        # every merge group posts the pending status and exits 6 -- 273 red
        # "pending" jobs in #8490's audit window.
        pytest.param(6, 0, True, id="posted-pending-d63a4b73e"),
        # PR #8385's later verifier run (43ab068df): a real refusal.
        pytest.param(1, 1, False, id="posted-failure-43ab068df"),
        pytest.param(3, 3, False, id="nothing-confirmed-posted"),
        pytest.param(2, 2, False, id="unknown-code"),
    ],
)
def test_only_a_posted_pending_status_leaves_the_job_green(
    tmp_path: Path, stub_exit: int, job_exit: int, notice: bool
) -> None:
    """`group-check` exits 6 when it has posted the *pending* status. The
    required check is the `loom/merge-authorization` commit status, not this
    job, so a green job on 6 weakens nothing -- while every other non-zero
    code (a posted failure, nothing confirmed, anything unknown) must still
    redden it."""
    result, argv = _run_verifier_against_stub(tmp_path, stub_exit)
    assert result.returncode == job_exit, result.stdout + result.stderr
    assert ("::notice::" in result.stdout) is notice
    if notice:
        assert "pending" in result.stdout
    assert argv == [
        "forge",
        "merge-queue",
        "group-check",
        "--commit",
        "d63a4b73e028",
        "--repo",
        "owner/name",
    ]
