"""Exercise the live inventory gate from the lint and scheduled workflows."""

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
WORKFLOWS = ROOT / ".github/workflows"
GATE = "scripts/ci-canary-manifest.sh"


def _workflow(name):
    return yaml.safe_load((WORKFLOWS / name).read_text())


def _git(repo, *args):
    return subprocess.check_output(["git", *args], cwd=repo, text=True).strip()


@pytest.fixture
def checkout(tmp_path):
    _git(tmp_path, "init", "-q")
    _git(tmp_path, "config", "user.name", "Test")
    _git(tmp_path, "config", "user.email", "test@example.invalid")
    script = tmp_path / GATE
    script.parent.mkdir()
    shutil.copy2(ROOT / GATE, script)
    _git(tmp_path, "add", ".")
    _git(tmp_path, "commit", "-qm", "base", "--allow-empty")
    # Stand in for the live comparison, including its nonzero exit on drift.
    uv = tmp_path / "uv"
    uv.write_text('#!/bin/sh\nprintf "%s\\n" "$*" >> "$CALL_LOG"\nexit 1\n')
    uv.chmod(0o755)
    return tmp_path


@pytest.mark.parametrize(
    ("event", "path", "must_check"),
    [
        ("pull_request", "docs/cli/lvs.md", False),
        ("pull_request", "blocks/canaries.json", True),
        ("pull_request", "scripts/ingest-canary.py", True),
        ("pull_request", "scripts/_canary_layout_inventory.py", True),
        ("pull_request", "scripts/_canary_layout_streams.py", True),
        ("pull_request", GATE, True),
        ("pull_request", ".github/workflows/canary-manifest.yml", True),
        ("merge_group", "README.md", False),
        ("merge_group", "blocks/canaries.json", True),
        ("push", "README.md", True),
        ("schedule", "README.md", True),
        ("workflow_dispatch", "README.md", True),
    ],
)
def test_inventory_gate(checkout, event, path, must_check):
    base = _git(checkout, "rev-parse", "HEAD")
    changed = checkout / path
    changed.parent.mkdir(parents=True, exist_ok=True)
    with changed.open("a") as out:
        out.write("\n# changed\n")
    _git(checkout, "add", "--", path)
    _git(checkout, "commit", "-qm", "change")
    head = _git(checkout, "rev-parse", "HEAD")
    # A base-only manifest change must not become part of an unrelated PR's diff.
    if event == "pull_request" and not must_check:
        _git(checkout, "checkout", "-q", "-b", "base-advanced", base)
        manifest = checkout / "blocks/canaries.json"
        manifest.parent.mkdir()
        manifest.write_text("[]\n")
        _git(checkout, "add", "blocks/canaries.json")
        _git(checkout, "commit", "-qm", "base inventory update")
        base = _git(checkout, "rev-parse", "HEAD")
        _git(checkout, "checkout", "-q", "--detach", head)

    assert _run_gate(checkout, event, base, head) == (must_check, int(must_check))


def test_scheduled_and_manual_inventory_share_a_read_only_job():
    workflow = _workflow("canary-manifest.yml")
    assert workflow[True]["schedule"] == [{"cron": "43 5 * * *"}]
    assert "workflow_dispatch" in workflow[True]
    assert workflow["permissions"] == {"contents": "read"}
    assert "permissions" not in workflow["jobs"]["inventory"]
    assert workflow["concurrency"] == {
        "group": "canary-manifest-${{ github.ref }}",
        "cancel-in-progress": False,
    }
    assert set(_workflow("refresh-canaries.yml")[True]) == {"workflow_dispatch"}


def test_only_a_failed_scheduled_inventory_can_write_the_tracker():
    workflow = _workflow("canary-manifest.yml")
    report = workflow["jobs"]["report-failure"]
    assert report["needs"] == "inventory"
    assert report["if"] == (
        "${{ !cancelled() && github.event_name == 'schedule' "
        "&& needs.inventory.result == 'failure' }}"
    )
    assert report["permissions"] == {"issues": "write"}
    assert (
        workflow["jobs"]["inventory"]["outputs"]["drift"]
        == "${{ steps.drift.outputs.details }}"
    )
    assert report["steps"][0]["env"]["DRIFT"] == "${{ needs.inventory.outputs.drift }}"


def test_failed_check_passes_only_inventory_drift_to_the_report(checkout):
    missing = "public canary repo Org/new is not in the manifest"
    removed = "listed repo Org/old is no longer public"
    (checkout / "uv").write_text(
        f"#!/bin/sh\necho 'ingest-canary: {missing}' >&2\n"
        f"echo 'ingest-canary: {removed}' >&2\necho 'unrelated log line'\nexit 1\n"
    )
    steps = _workflow("canary-manifest.yml")["jobs"]["inventory"]["steps"]
    by_id = {step["id"]: step for step in steps if "id" in step}
    output = checkout / "output"
    env = dict(
        os.environ,
        PATH=f"{checkout}{os.pathsep}{os.environ['PATH']}",
        GITHUB_EVENT_NAME="schedule",
        GITHUB_OUTPUT=str(output),
        RUNNER_TEMP=str(checkout),
    )
    check = subprocess.run(
        ["bash", "-ec", by_id["check"]["run"]], cwd=checkout, env=env
    )
    assert check.returncode == 1
    subprocess.run(
        ["bash", "-ec", by_id["drift"]["run"]], cwd=checkout, env=env, check=True
    )
    assert output.read_text().splitlines() == [
        "details<<EOF",
        f"- {missing}",
        f"- {removed}",
        "EOF",
    ]


@pytest.mark.parametrize("lookup", ["missing", "found", "lookup-error"])
def test_report_creates_updates_or_reopens_the_exact_tracker(tmp_path, lookup):
    title = "Daily canary inventory check failed"
    issues = [{"number": 17, "title": title + " yesterday"}]
    matching = [{"number": 42, "title": title}] if lookup == "found" else []
    pages = [
        {"data": {"repository": {"issues": {"nodes": nodes}}}}
        for nodes in (issues, matching)
    ]
    (tmp_path / "pages").write_text("\n".join(map(json.dumps, pages)))
    gh = tmp_path / "gh"
    gh.write_text(
        """#!/bin/bash
set -eu
if [[ $1 == api && $2 == graphql ]]; then
  [[ "$*" == *--paginate* && "$*" == *'states: [OPEN, CLOSED]'* ]]
  cat pages
  [[ "$LOOKUP" != lookup-error ]]
else
  printf '%s\\0' "$@" >> mutation
fi
"""
    )
    gh.chmod(0o755)
    drift = "- listed repo Org/old is no longer public" if matching else ""
    step = _workflow("canary-manifest.yml")["jobs"]["report-failure"]["steps"][0]
    env = dict(
        os.environ,
        PATH=f"{tmp_path}{os.pathsep}{os.environ['PATH']}",
        LOOKUP=lookup,
        GITHUB_SERVER_URL="https://github.com",
        GITHUB_REPOSITORY="Org/repo",
        GITHUB_REPOSITORY_OWNER="Org",
        GITHUB_RUN_ID="123",
        GITHUB_RUN_ATTEMPT="2",
        DRIFT=drift,
        ISSUES_QUERY=step["env"]["ISSUES_QUERY"],
    )
    result = subprocess.run(["bash", "-ec", step["run"]], cwd=tmp_path, env=env)
    mutation = tmp_path / "mutation"
    if lookup == "lookup-error":
        assert result.returncode != 0
        assert not mutation.exists()
        return
    assert result.returncode == 0
    args = mutation.read_text().split("\0")
    assert args.count("api") == 1
    if lookup == "missing":
        assert args[:4] == ["api", "--method", "POST", "repos/Org/repo/issues"]
        assert f"title={title}" in args
    else:
        assert args[:4] == ["api", "--method", "PATCH", "repos/Org/repo/issues/42"]
        assert "state=open" in args
    body = next(arg for arg in args if arg.startswith("body="))
    assert "https://github.com/Org/repo/actions/runs/123/attempts/2" in body
    assert (drift or "See the run log") in body


def test_unavailable_diff_falls_back_to_live_check(checkout):
    head = _git(checkout, "rev-parse", "HEAD")
    assert _run_gate(checkout, "pull_request", "0" * 40, head) == (True, 1)


def _run_gate(checkout, event, base, head):
    if event in {"schedule", "workflow_dispatch"}:
        workflow = _workflow("canary-manifest.yml")
        assert event in workflow[True]  # PyYAML reads the Actions key "on" as True.
        job = workflow["jobs"]["inventory"]
    else:
        job = _workflow("ci.yml")["jobs"]["lint"]
    step = next(
        s for s in job["steps"] if s.get("name") == "Canary manifest matches the forge"
    )
    # The wrapper owns event selection. An outer main-only condition would
    # skip relevant PRs before these event and path checks could run.
    assert "if" not in job and "if" not in step
    env = dict(
        os.environ,
        GITHUB_EVENT_NAME=event,
        RUNNER_TEMP=str(checkout),
        CALL_LOG=str(checkout / "calls"),
        PATH=f"{checkout}{os.pathsep}{os.environ['PATH']}",
    )
    if event in {"pull_request", "merge_group"}:
        context = "github.event." + event
        for var, pr_key, group_key in (
            ("CANARY_BASE_SHA", "base.sha", "base_sha"),
            ("CANARY_HEAD_SHA", "head.sha", "head_sha"),
        ):
            key = pr_key if event == "pull_request" else group_key
            assert f"{context}.{key}" in step["env"][var]
        env.update(CANARY_BASE_SHA=base, CANARY_HEAD_SHA=head)
    result = subprocess.run(["bash", "-e", "-c", step["run"]], cwd=checkout, env=env)
    calls = checkout / "calls"
    if calls.exists():
        assert calls.read_text().splitlines() == [
            "run --locked --extra dev python scripts/ingest-canary.py --check-manifest"
        ]
    return calls.exists(), result.returncode
