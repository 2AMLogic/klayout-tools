"""Exercise the path decision that schedules the five native CI jobs."""

import os
import re
import subprocess
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
JOBS = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text())["jobs"]
NATIVE = ("native", "native-statime", "native-techmap", "native-wave")


def test_gate_wiring_and_native_inputs():
    job = JOBS["native-changes"]
    checkout, step = job["steps"]
    assert checkout["with"]["fetch-depth"] == 0
    assert job["outputs"]["changed"] == "${{ steps.paths.outputs.changed }}"
    assert step["id"] == "paths"
    assert "github.event.merge_group.base_sha" in step["env"]["BASE"]
    assert "github.event.pull_request.base.sha" in step["env"]["BASE"]
    assert "github.event.pull_request.head.sha" in step["env"]["HEAD"]
    assert "github.sha" in step["env"]["HEAD"]
    paths = set(step["env"]["NATIVE_PATHS"].split())
    for path in paths:
        assert (ROOT / path).exists(), path
    assert {"native/", ".github/workflows/ci.yml", "pyproject.toml", "uv.lock"} <= paths
    matrix = JOBS["native"]["strategy"]["matrix"]["include"]
    assert len(matrix) == 2
    for entry in matrix:
        # The shared signoff file has one selected node. Main runs cover it.
        for target in entry["test_paths"].split():
            filename = target.partition("::")[0]
            if filename != "tests/test_signoff.py":
                assert filename in paths
    for key in NATIVE:
        needs = JOBS[key]["needs"]
        assert "native-changes" in ([needs] if isinstance(needs, str) else needs)
        assert "!cancelled()" in JOBS[key]["if"]
        assert "needs.native-changes.outputs.changed != 'false'" in JOBS[key]["if"]
        for native_step in JOBS[key]["steps"]:
            assert (
                set(re.findall(r"tests/test_[\w]+\.py", native_step.get("run", "")))
                <= paths
            )
    assert set(NATIVE) <= set(JOBS["wall-clock-budget"]["needs"])
    assert "always()" in JOBS["wall-clock-budget"]["if"]
    for required in ("test", "lint"):
        assert "native-changes" not in JOBS[required].get("needs", [])


def test_mom_job_collects_every_native_only_mom_suite():
    job = JOBS["native"]
    mom = next(
        row for row in job["strategy"]["matrix"]["include"] if row["crate"] == "mom"
    )
    collected = set(mom["test_paths"].split())
    # The external-oracle suites run in their own pytest steps on the MoM leg.
    for step in job["steps"]:
        if step.get("if") == "matrix.crate == 'mom'":
            collected.update(
                re.findall(r"\bpytest (tests/test_\w+\.py)", step.get("run", ""))
            )

    # A module-level importorskip removes the entire suite from the Python shards.
    gate = re.compile(
        r'^(?:\w+ = )?pytest\.importorskip\(\s*["\']klt_mom_native["\']', re.M
    )
    for suite in (ROOT / "tests").glob("test_mom*.py"):
        if gate.search(suite.read_text()):
            assert suite.relative_to(ROOT).as_posix() in collected


def git(repo, *args):
    return subprocess.check_output(["git", "-C", str(repo), *args], text=True).strip()


@pytest.fixture
def history(tmp_path):
    git(tmp_path, "init", "-q")
    git(tmp_path, "config", "user.email", "test@example.invalid")
    git(tmp_path, "config", "user.name", "Test")
    git(tmp_path, "commit", "-qm", "base", "--allow-empty")
    base = git(tmp_path, "rev-parse", "HEAD")

    def change(path):
        target = tmp_path / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text("changed\n")
        git(tmp_path, "add", "--", path)
        git(tmp_path, "commit", "-qm", "change")
        return git(tmp_path, "rev-parse", "HEAD")

    return tmp_path, base, change


@pytest.mark.parametrize(
    ("event", "path", "expected"),
    [
        ("pull_request", "README.md", False),
        ("pull_request", "src/klayout_tools/cli/parser.py", False),
        ("pull_request", ".github/workflows/ci.yml", True),
        ("pull_request", "tests/test_mom_pypeec_cross_validation.py", True),
        ("pull_request", "tests/test_mom_polygon_winding.py", True),
        ("pull_request", "tests/helpers/mom_winding_fixtures.py", True),
        ("pull_request", "src/klayout_tools/mom_winding.py", True),
        ("pull_request", "src/klayout_tools/mom_touchstone.py", True),
        ("pull_request", "scripts/native_source_fingerprint.py", True),
        ("merge_group", "src/klayout_tools/wave.py", True),
        ("merge_group", "native/statime/src/lib.rs", True),
        ("merge_group", "docs/cli/lvs.md", False),
        ("push", "README.md", True),
        ("schedule", "README.md", True),
        ("workflow_dispatch", "README.md", True),
    ],
)
def test_workflow_decision(history, event, path, expected):
    repo, base, change = history
    head = change(path)
    if event == "pull_request" and not expected:
        git(repo, "checkout", "-qb", "advanced-base", base)
        base = change("native/mom/src/lib.rs")
    assert run_gate(repo, event, base, head) == expected


def run_gate(repo, event, base, head):
    step = JOBS["native-changes"]["steps"][-1]
    out = repo / "out"
    env = dict(
        os.environ,
        GITHUB_EVENT_NAME=event,
        GITHUB_OUTPUT=str(out),
        NATIVE_PATHS=step["env"]["NATIVE_PATHS"],
        BASE=base,
        HEAD=head,
    )
    subprocess.run(
        ["bash", "-eu", "-o", "pipefail", "-c", step["run"]],
        cwd=repo,
        env=env,
        check=True,
    )
    return {"changed=true": True, "changed=false": False}[out.read_text().strip()]


@pytest.mark.parametrize(
    ("base", "head"), [("", "HEAD"), ("f" * 40, "HEAD"), ("HEAD", "f" * 40)]
)
def test_unreadable_diff_runs_native_jobs(history, base, head):
    repo, _, _ = history
    assert run_gate(repo, "merge_group", base, head)
