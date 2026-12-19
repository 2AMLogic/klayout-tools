"""Regression test: CI size ratchet runs on schedule and workflow_dispatch."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

REPO_ROOT = Path(__file__).parent.parent
WORKFLOW = REPO_ROOT / ".github" / "workflows" / "ci.yml"
SCRIPT = REPO_ROOT / "scripts" / "check_file_size_baseline.py"

GIT_ENV = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
GIT_ENV["GIT_CONFIG_GLOBAL"] = os.devnull
GIT_ENV["GIT_CONFIG_SYSTEM"] = os.devnull


def _ratchet_step_script(repo: Path) -> str:
    doc = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))
    target = "uv run --frozen --extra dev python scripts/check_file_size_baseline.py"
    replacement = f'"{sys.executable}" "{SCRIPT}" --repo-root "{repo}"'
    for step in doc["jobs"]["lint"]["steps"]:
        if step.get("name") == "Per-file size ratchet (merge-base)":
            return step["run"].replace(target, replacement)
    raise AssertionError("Per-file size ratchet (merge-base) step not found in ci.yml")


def _init_fixture_repo(tmp_path: Path, *, debts: list[dict] | None = None) -> Path:
    repo = tmp_path / "repo"
    repo.mkdir()
    for cmd in (
        ["init", "-q", "-b", "main"],
        ["config", "user.name", "Test"],
        ["config", "user.email", "test@example.com"],
    ):
        subprocess.run(["git", "-C", str(repo), *cmd], check=True, env=GIT_ENV)

    (repo / "file-size-baseline.json").write_text(
        json.dumps(
            {
                "schema_version": 1,
                "hard_limit": 500,
                "generated_by": "scripts/check_file_size_baseline.py --update-baseline",
                "debts": debts or [],
                "vendor_hashes": [],
            },
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )
    (repo / "src.py").write_text("x = 1\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(repo), "add", "-A"], check=True, env=GIT_ENV)
    subprocess.run(
        ["git", "-C", str(repo), "commit", "-q", "-m", "init"], check=True, env=GIT_ENV
    )
    return repo


@pytest.mark.parametrize("event_name", ["schedule", "workflow_dispatch"])
def test_ratchet_step_succeeds_on_schedule_and_workflow_dispatch(
    tmp_path: Path, event_name: str
) -> None:
    repo = _init_fixture_repo(tmp_path)
    env = {
        **GIT_ENV,
        "GITHUB_EVENT_NAME": event_name,
        "PR_BASE_BRANCH": "",
        "MERGE_GROUP_BASE_SHA": "",
        "PUSH_BEFORE": "",
    }
    res = subprocess.run(
        ["bash", "-euo", "pipefail", "-c", _ratchet_step_script(repo)],
        cwd=repo,
        env=env,
        capture_output=True,
        text=True,
    )
    assert res.returncode == 0, f"stdout={res.stdout}\nstderr={res.stderr}"
    assert "OK:" in res.stdout


def test_ratchet_step_still_fails_closed_on_push_without_before_sha(
    tmp_path: Path,
) -> None:
    repo = _init_fixture_repo(tmp_path)
    env = {
        **GIT_ENV,
        "GITHUB_EVENT_NAME": "push",
        "PR_BASE_BRANCH": "",
        "MERGE_GROUP_BASE_SHA": "",
        "PUSH_BEFORE": "",
    }
    res = subprocess.run(
        ["bash", "-euo", "pipefail", "-c", _ratchet_step_script(repo)],
        cwd=repo,
        env=env,
        capture_output=True,
        text=True,
    )
    assert res.returncode == 2
    assert "push event has no usable 'before' SHA" in res.stderr
