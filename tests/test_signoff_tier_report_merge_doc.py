"""Run the guide's two merge steps with an item-10 audit that checks the report."""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

from helpers.signoff_record_git import commit_all, git, merge_conflicting, stage
from klayout_tools.cli import main
from test_signoff import _hash_of, _manifest
from test_signoff_attest_glob import _git, _inv, _tracked_repo
from test_signoff_attest_record_format import _attest

_GUIDE = Path(__file__).resolve().parents[1] / "docs" / "cli" / "signoff.md"
_REPORT = "reports/block.signoff.json"
_RECORDS = "attest/item10.records"
_MEMBER = "records/a.md"
_GRADE = ["signoff", "--manifest", "manifest.json", "--reproducible"]


def _merge_steps() -> tuple[str, str]:
    section = _GUIDE.read_text().split(
        "##### When an audit reads the committed tier report", 1
    )[1]
    section = section.split("\n#### ", 1)[0]
    diagnostic, retry = re.findall(r"^```bash\n(.*?)^```$", section, re.M | re.S)
    return diagnostic, retry


@pytest.mark.parametrize("mode", ["--manifest", "--attest"])
def test_failed_final_check_stops_before_staging_report_or_committing(tmp_path, mode):
    _, retry = _merge_steps()
    # Only the selected final check fails. Record which Git commands the
    # shell reaches, including a premature add even if the commit is gated.
    commands = """
        failed_mode=$1
        klt() {
            if [[ " $* " == *" $failed_mode "* && " $* " == *" --check "* ]]; then
                return 3
            fi
            return 0
        }
        git() { echo "git $*"; }
    """
    result = subprocess.run(
        ["bash", "-c", commands + retry, "retry", mode],
        cwd=tmp_path,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 3
    assert _REPORT not in result.stdout
    assert "git commit" not in result.stdout


def _renew(repo, inventory):
    """The report must match the tree both before and after the audit runs."""
    render = [*_GRADE, "--format", "json", "-o", _REPORT]
    assert main(render) == 3
    assert _attest(repo, 10, inventory)[0] == 0
    stage(repo, _RECORDS, "evidence/item10.json")
    assert main(render) == 3  # other T1 items remain unmet


def _conflicted_repo(tmp_path, monkeypatch):
    repo = _tracked_repo(tmp_path)
    monkeypatch.chdir(repo)
    (repo / "reports").mkdir()
    inventory = _inv(
        repo,
        hygiene=[_MEMBER],
        checks=[{"name": "fresh report", "argv": ["klt", *_GRADE, "--check", _REPORT]}],
    )
    citation = {"file": "evidence/item10.json", "content_hash": _hash_of(inventory)}
    (repo / "manifest.json").write_text(
        json.dumps(_manifest(kind="mixed-signal", evidence={"10": citation}))
    )
    stage(repo, inventory, "manifest.json")
    _renew(repo, inventory)
    commit_all(repo, "base evidence")
    base = git(repo, "rev-parse", "HEAD").stdout.strip()
    for side in ("left", "right"):
        _git("checkout", "-b", side, base, cwd=repo)
        (repo / _MEMBER).write_text(f"{side}\n")
        _renew(repo, inventory)
        commit_all(repo, f"renew {side}")

    _git("checkout", "left", cwd=repo)
    assert set(merge_conflicting(repo, "right")) == {_MEMBER, _RECORDS, _REPORT}
    (repo / _MEMBER).write_text("left\nright\n")
    stage(repo, _MEMBER)
    return repo


def test_merge_recipe_stops_on_refusal_then_commits_verified_report(
    tmp_path, monkeypatch
):
    monkeypatch.setenv("PATH", str(Path(sys.executable).parent), prepend=os.pathsep)
    monkeypatch.setenv("GIT_EDITOR", "true")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
    repo = _conflicted_repo(tmp_path, monkeypatch)
    diagnostic, retry = _merge_steps()

    def run(block):
        return subprocess.run(
            ["bash", "-c", block], cwd=repo, capture_output=True, text=True
        )

    # A branch report parses but fails the circular audit. The retry must
    # leave the records conflict in the index and the merge in progress.
    _git("checkout", "--ours", "--", _REPORT, cwd=repo)
    stage(repo, _REPORT)
    assert run(retry).returncode == 3
    assert git(repo, "ls-files", "-u", "--", _RECORDS).stdout
    assert (repo / ".git" / "MERGE_HEAD").exists()

    # Restore the report conflict and run both steps as printed in the guide.
    _git("checkout", "-m", "--", _REPORT, cwd=repo)
    assert git(repo, "ls-files", "-u", "--", _REPORT).stdout
    refused = run(diagnostic)
    assert refused.returncode == 1, refused.stdout + refused.stderr
    assert _MEMBER in refused.stdout + refused.stderr
    resolved = run(retry)
    assert resolved.returncode == 0, resolved.stdout + resolved.stderr
    assert len(git(repo, "rev-list", "--parents", "-1", "HEAD").stdout.split()) == 3
    assert git(repo, "status", "--porcelain").stdout == ""
    items = json.loads((repo / _REPORT).read_text())["items"]
    rows = [row for row in items if row["id"] == 10]
    assert {row["partition"] for row in rows} == {"analog", "digital"}
    for row in rows:
        assert row["status"] == "met"
        [member] = row["citation"]["artifact_binding"]["members"]
        assert member["content_hash"] == _hash_of(repo / _MEMBER)
