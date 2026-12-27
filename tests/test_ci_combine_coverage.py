"""scripts/ci_combine_coverage.py: a shard that is not there fails (#11405)."""

import json
import os
import subprocess
import sys
from pathlib import Path

import coverage
import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts/ci_combine_coverage.py"
MODULE = """def pick(flag):
    if flag:
        return 1
    return 2
"""
# Lines 1-3 (flag true) and 1, 2, 4 (flag false) of MODULE, as branch arcs.
TRUE = [(-1, 1), (1, -1), (-1, 2), (2, 3), (3, -1)]
FALSE = [(-1, 1), (1, -1), (-1, 2), (2, 4), (4, -1)]


@pytest.fixture
def combine(tmp_path):
    """Runs the script over shards given as {file name: arcs, or bytes}."""
    package = tmp_path / "src/klayout_tools"
    package.mkdir(parents=True)
    (package / "pick.py").write_text(MODULE)
    shards = tmp_path / "coverage-shards"
    shards.mkdir()

    def run(files, generated=None):
        for name, content in files.items():
            if isinstance(content, bytes):
                (shards / name).write_bytes(content)
                continue
            data = coverage.CoverageData(basename=str(shards / name))
            data.add_arcs({str(package / "pick.py"): content, **(generated or {})})
            data.write()
        proc = subprocess.run(
            [sys.executable, str(SCRIPT), str(shards), "--json", "coverage.json"],
            cwd=tmp_path,
            capture_output=True,
            text=True,
        )
        report = tmp_path / "coverage.json"
        return proc, json.loads(report.read_text()) if report.exists() else None

    return run


def _name(index, count):
    return f"coverage-shard-{index}-of-{count}.data"


def test_the_report_is_the_union_of_the_shards(combine):
    proc, report = combine({_name(1, 2): TRUE, _name(2, 2): FALSE})
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert list(report["files"]) == ["src/klayout_tools/pick.py"]
    totals = report["totals"]
    assert (totals["covered_lines"], totals["num_statements"]) == (4, 4)
    assert (totals["covered_branches"], totals["num_branches"]) == (2, 2)


def test_an_unsharded_run_is_one_shard(combine):
    proc, report = combine({_name(1, 1): TRUE})
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert report["totals"]["covered_lines"] == 3


def test_a_module_a_test_generated_elsewhere_does_not_need_its_source(combine):
    gone = {"/nonexistent/pytest-0/_build_info.py": [(-1, 1), (1, -1)]}
    proc, report = combine({_name(1, 1): TRUE}, generated=gone)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert list(report["files"]) == ["src/klayout_tools/pick.py"]


@pytest.mark.parametrize(
    ("files", "reason"),
    [
        pytest.param({}, "no shard data", id="none"),
        pytest.param({_name(1, 2): TRUE}, "missing [2]", id="last-missing"),
        pytest.param({_name(2, 2): TRUE}, "missing [1]", id="first-missing"),
        pytest.param(
            {_name(1, 2): TRUE, _name(2, 3): FALSE}, "different splits", id="mixed"
        ),
        pytest.param({"coverage.data": TRUE}, "unexpected file", id="stray"),
        pytest.param(
            {_name(1, 2): TRUE, _name(2, 2): []}, "no measured branches", id="empty"
        ),
        pytest.param(
            {_name(1, 2): TRUE, _name(2, 2): b"junk"}, "not readable", id="corrupt"
        ),
    ],
)
def test_incomplete_shards_fail_and_write_no_report(combine, files, reason):
    proc, report = combine(files)
    assert proc.returncode == 1, proc.stdout + proc.stderr
    assert "::error::" in proc.stderr
    assert reason in proc.stderr
    assert report is None


def test_only_a_green_shard_uploads_its_data_and_the_names_match():
    text = (ROOT / ".github/workflows/ci.yml").read_text(encoding="utf-8")
    jobs = yaml.safe_load(text)["jobs"]
    steps = {s.get("name"): s for s in jobs["test"]["steps"]}
    stage = steps["Stage this shard's coverage data"]
    upload = steps["Upload this shard's coverage data"]
    # No status function in `if:`, so an earlier red step skips both.
    on_coverage_legs = (
        "matrix.python-version == '3.12' && github.event_name != 'pull_request'"
    )
    assert stage["if"] == upload["if"] == on_coverage_legs
    assert jobs["test"]["steps"][-2:] == [stage, upload]
    name = "coverage-shard-${{ matrix.shard }}-of-${{ matrix.shards }}.data"
    assert stage["run"] == f'mv .coverage "$RUNNER_TEMP/{name}"'
    assert upload["with"]["path"] == f"${{{{ runner.temp }}}}/{name}"
    assert upload["with"]["if-no-files-found"] == "error"
    (download,) = [
        s
        for s in jobs["test-coverage"]["steps"]
        if "download-artifact" in s.get("uses", "")
    ]
    assert upload["with"]["name"] == "coverage-data-shard-${{ matrix.shard }}"
    assert download["with"]["pattern"] == "coverage-data-shard-*"


def test_even_complete_artifacts_require_a_successful_test_matrix(combine, tmp_path):
    proc, report = combine({_name(k, 4): TRUE if k % 2 else FALSE for k in range(1, 5)})
    assert proc.returncode == 0, proc.stderr
    assert report["totals"]["percent_covered"] == 100

    jobs = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text())["jobs"]
    guard = jobs["test-coverage"]["steps"][0]
    assert guard["env"]["TEST_RESULT"] == "${{ needs.test.result }}"
    assert "if" not in guard and "continue-on-error" not in guard
    for result in ("success", "failure", "cancelled", "skipped"):
        check = subprocess.run(
            ["bash", "-e", "-c", guard["run"]],
            cwd=tmp_path,
            env={**os.environ, "TEST_RESULT": result, "RUNNER_TEMP": str(tmp_path)},
            capture_output=True,
            text=True,
        )
        assert check.returncode == (0 if result == "success" else 1), check.stderr
