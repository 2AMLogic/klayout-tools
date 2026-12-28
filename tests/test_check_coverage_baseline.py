"""Tests for the per-module coverage floor ratchet (issue #3312)."""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

import pytest
import yaml

REPO_ROOT = Path(__file__).parent.parent
SCRIPT = REPO_ROOT / "scripts" / "check_coverage_baseline.py"
BASELINE_PATH = REPO_ROOT / "coverage-baseline.json"
WORKFLOW = REPO_ROOT / ".github" / "workflows" / "ci.yml"


def _load():
    spec = importlib.util.spec_from_file_location("check_coverage_baseline", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


ccb = _load()


def _report(files: dict[str, tuple[int, int, int, int]]) -> dict:
    """files: name -> (statements, covered, branches, covered_branches)."""
    out = {}
    ts = tc = tb = tcb = 0
    for name, (s, c, b, cb) in files.items():
        out[name] = {
            "summary": {
                "num_statements": s,
                "covered_lines": c,
                "num_branches": b,
                "covered_branches": cb,
            }
        }
        ts, tc, tb, tcb = ts + s, tc + c, tb + b, tcb + cb
    totals = {
        "num_statements": ts,
        "covered_lines": tc,
        "num_branches": tb,
        "covered_branches": tcb,
    }
    return {"files": out, "totals": totals}


A = "src/klayout_tools/a.py"


def test_build_takes_minimum_across_reports_rounded_down():
    hi = _report({A: (100, 95, 10, 9)})
    lo = _report({A: (100, 90, 10, 7)})
    base = ccb.build_baseline([hi, lo])
    assert base["modules"][A] == {"line": 90.0, "branch": 70.0}
    assert base["total"] == {"line": 90.0, "branch": 70.0}
    third = _report({A: (3, 2, 0, 0)})
    assert ccb.build_baseline([third])["modules"][A] == {"line": 66.6, "branch": None}


def test_same_report_passes_its_own_baseline():
    rep = _report({A: (7, 5, 3, 1)})
    assert ccb.compare(rep, ccb.build_baseline([rep])) == ([], [])


def test_drop_within_tolerance_passes_beyond_fails():
    base = ccb.build_baseline([_report({A: (100, 90, 0, 0)})])
    assert ccb.compare(_report({A: (100, 89, 0, 0)}), base)[0] == []
    regressions, _ = ccb.compare(_report({A: (100, 80, 0, 0)}), base)
    assert any(r.startswith(A) and "line" in r for r in regressions)
    assert any(r.startswith("TOTAL") for r in regressions)


def test_branch_regression_fails():
    base = ccb.build_baseline([_report({A: (100, 100, 10, 10)})])
    regressions, _ = ccb.compare(_report({A: (100, 100, 10, 5)}), base)
    assert any("branch" in r for r in regressions)


def test_improvement_and_removed_module_never_fail():
    base = ccb.build_baseline(
        [_report({A: (100, 50, 0, 0), "src/b.py": (10, 5, 0, 0)})]
    )
    assert ccb.compare(_report({A: (100, 100, 0, 0)}), base) == ([], [])


def test_new_module_needs_floor():
    base = ccb.build_baseline([_report({A: (100, 100, 0, 0)})])
    _, bad = ccb.compare(
        _report({A: (100, 100, 0, 0), "src/new.py": (10, 5, 0, 0)}), base
    )
    assert len(bad) == 1 and "src/new.py" in bad[0]
    _, ok = ccb.compare(
        _report({A: (100, 100, 0, 0), "src/new.py": (10, 9, 0, 0)}), base
    )
    assert ok == []


def test_absolute_tmp_paths_ignored():
    assert ccb.module_pcts(_report({"/tmp/x/gen.py": (1, 1, 0, 0)})) == {}


def test_main_exit_codes(tmp_path, capsys):
    rep = tmp_path / "coverage.json"
    rep.write_text(json.dumps(_report({A: (100, 90, 0, 0)})))
    bl = tmp_path / "bl.json"
    assert ccb.main(["--baseline", str(bl), "--update-baseline", str(rep)]) == 0
    assert ccb.main(["--baseline", str(bl), str(rep)]) == 0
    rep.write_text(json.dumps(_report({A: (100, 10, 0, 0)})))
    assert ccb.main(["--baseline", str(bl), str(rep)]) == 1
    assert ccb.main(["--baseline", str(bl), str(tmp_path / "missing.json")]) == 2


# --- scoped check (--module), issue #10132 -----------------------------------
#
# Real repo modules so the CLI's on-disk validation accepts them; the floors
# come from synthetic reports shaped like the committed baseline's.

GEN_SPEC = "src/klayout_tools/gen_spec.py"
GEN = "src/klayout_tools/gen.py"
UNTOUCHED = "src/klayout_tools/untouched.py"


def _write_json(path: Path, data: dict) -> Path:
    path.write_text(json.dumps(data), encoding="utf-8")
    return path


def test_scoped_20_of_21_fails_and_21_of_21_passes_at_a_100_line_floor():
    """PR #10089's queue ejection: gen_spec.py is floored at 100% with no
    branches, so the one re-raise its subset run missed is a breach."""
    base = ccb.build_baseline([_report({GEN_SPEC: (21, 21, 0, 0)})])
    assert base["modules"][GEN_SPEC] == {"line": 100.0, "branch": None}
    assert base["tolerance_pct"] == 1.0

    passing = ccb.compare_scoped(_report({GEN_SPEC: (21, 21, 0, 0)}), base, [GEN_SPEC])
    assert passing == ([], [], [f"{GEN_SPEC}: line 100.0% (floor 100.0%)"], [])

    failing = ccb.compare_scoped(_report({GEN_SPEC: (21, 20, 0, 0)}), base, [GEN_SPEC])
    assert failing == (
        [f"{GEN_SPEC}: line 95.2% < floor 100.0% (tolerance 1.0)"],
        [],
        [],
        [],
    )


def test_scoped_ignores_unrelated_modules_and_the_total():
    low = _report(
        {GEN_SPEC: (21, 21, 0, 0), UNTOUCHED: (100, 10, 0, 0), "src/x.py": (4, 1, 0, 0)}
    )
    base = ccb.build_baseline(
        [_report({GEN_SPEC: (21, 21, 0, 0), UNTOUCHED: (100, 90, 0, 0)})]
    )
    assert ccb.compare_scoped(low, base, [GEN_SPEC]) == (
        [],
        [],
        [f"{GEN_SPEC}: line 100.0% (floor 100.0%)"],
        [],
    )
    # The default check on the same subset report is what makes the scope
    # necessary: it fails on the modules and the total the subset never ran.
    regressions, new_failures = ccb.compare(low, base)
    assert any(r.startswith(UNTOUCHED) for r in regressions)
    assert any(r.startswith("TOTAL") for r in regressions)
    assert [n.split(":")[0] for n in new_failures] == ["src/x.py"]


def test_scoped_selected_branch_regression_fails():
    base = ccb.build_baseline(
        [_report({GEN_SPEC: (21, 21, 0, 0), GEN: (50, 48, 30, 28)})]
    )
    assert base["modules"][GEN] == {"line": 96.0, "branch": 93.3}
    regressions, _, ok, _ = ccb.compare_scoped(
        _report({GEN_SPEC: (21, 21, 0, 0), GEN: (50, 48, 30, 20)}),
        base,
        [GEN_SPEC, GEN],
    )
    assert regressions == [f"{GEN}: branch 66.7% < floor 93.3% (tolerance 1.0)"]
    # The module that meets its floors is still reported as such.
    assert ok == [f"{GEN_SPEC}: line 100.0% (floor 100.0%)"]


@pytest.mark.parametrize("branch_enabled", [False, None])
def test_scoped_main_rejects_unmeasured_branch_floor(tmp_path, capsys, branch_enabled):
    base = ccb.build_baseline([_report({GEN: (50, 48, 30, 28)})])
    report = _report({GEN: (50, 48, 0, 0)})
    if branch_enabled is not None:
        report["meta"] = {"branch_coverage": branch_enabled}
    for summary in (report["files"][GEN]["summary"], report["totals"]):
        del summary["num_branches"], summary["covered_branches"]
    bl = _write_json(tmp_path / "bl.json", base)
    rep = _write_json(tmp_path / "coverage.json", report)

    assert ccb.main(["--baseline", str(bl), "--module", GEN, str(rep)]) == 2
    captured = capsys.readouterr()
    assert GEN in captured.err and "branch coverage was not measured" in captured.err
    assert "--cov-branch" in captured.err
    assert "OK" not in captured.out

    # The unscoped check retains its existing handling of absent branch data.
    assert ccb.main(["--baseline", str(bl), str(rep)]) == 0


def test_scoped_main_accepts_measured_zero_branches(tmp_path, capsys):
    base = ccb.build_baseline([_report({GEN: (50, 48, 30, 28)})])
    report = _report({GEN: (50, 48, 0, 0)})
    report["meta"] = {"branch_coverage": True}
    bl = _write_json(tmp_path / "bl.json", base)
    rep = _write_json(tmp_path / "coverage.json", report)

    assert ccb.main(["--baseline", str(bl), "--module", GEN, str(rep)]) == 0
    assert f"OK: {GEN}: line 96.0%" in capsys.readouterr().out


def test_scoped_main_reports_a_gap_alongside_an_unmeasured_branch_floor(
    tmp_path, capsys
):
    base = ccb.build_baseline(
        [_report({GEN: (50, 48, 30, 28), GEN_SPEC: (21, 21, 0, 0)})]
    )
    report = _report({GEN: (50, 48, 0, 0), GEN_SPEC: (21, 20, 0, 0)})
    report["meta"] = {"branch_coverage": False}
    bl = _write_json(tmp_path / "bl.json", base)
    rep = _write_json(tmp_path / "coverage.json", report)

    argv = ["--baseline", str(bl), "--module", GEN, "--module", GEN_SPEC, str(rep)]
    assert ccb.main(argv) == 2
    captured = capsys.readouterr()
    assert f"{GEN}: branch coverage was not measured" in captured.err
    assert f"{GEN_SPEC}: line 95.2% < floor 100.0%" in captured.out
    assert "OK" not in captured.out


def test_scoped_main_accepts_line_only_report_without_branch_floor(tmp_path, capsys):
    base = ccb.build_baseline([_report({GEN_SPEC: (21, 21, 0, 0)})])
    report = _report({GEN_SPEC: (21, 21, 0, 0)})
    report["meta"] = {"branch_coverage": False}
    for summary in (report["files"][GEN_SPEC]["summary"], report["totals"]):
        del summary["num_branches"], summary["covered_branches"]
    bl = _write_json(tmp_path / "bl.json", base)
    rep = _write_json(tmp_path / "coverage.json", report)

    assert ccb.main(["--baseline", str(bl), "--module", GEN_SPEC, str(rep)]) == 0
    assert f"OK: {GEN_SPEC}: line 100.0%" in capsys.readouterr().out


def test_scoped_selected_new_module_needs_the_new_module_floor():
    base = ccb.build_baseline([_report({GEN_SPEC: (21, 21, 0, 0)})])
    at_floor = ccb.compare_scoped(_report({GEN: (10, 8, 0, 0)}), base, [GEN_SPEC, GEN])
    assert at_floor[1] == []
    assert at_floor[2] == [f"{GEN}: new module, line 80.0% >= new-module floor 80.0%"]
    below = ccb.compare_scoped(_report({GEN: (10, 7, 0, 0)}), base, [GEN])
    assert below[1] == [f"{GEN}: line 70.0% < new-module floor 80.0%"]
    assert below[2] == []


def test_scoped_module_absent_from_the_report_is_missing_not_passed():
    base = ccb.build_baseline([_report({GEN_SPEC: (21, 21, 0, 0)})])
    assert ccb.compare_scoped(_report({GEN: (10, 8, 0, 0)}), base, [GEN_SPEC]) == (
        [],
        [],
        [],
        [f"selected module not in the report: {GEN_SPEC}"],
    )
    assert ccb.compare_scoped({"files": {}, "totals": {}}, base, [GEN_SPEC])[3] == [
        f"selected module not in the report: {GEN_SPEC}"
    ]


def test_scoped_main_reports_each_module_and_exits_nonzero_on_a_gap(tmp_path, capsys):
    bl = tmp_path / "bl.json"
    _write_json(bl, ccb.build_baseline([_report({GEN_SPEC: (21, 21, 0, 0)})]))
    rep = tmp_path / "coverage.json"

    _write_json(rep, _report({GEN_SPEC: (21, 21, 0, 0), UNTOUCHED: (100, 10, 0, 0)}))
    assert ccb.main(["--baseline", str(bl), "--module", GEN_SPEC, str(rep)]) == 0
    out = capsys.readouterr().out
    assert f"OK: {GEN_SPEC}: line 100.0% (floor 100.0%)" in out
    assert "TOTAL" in out  # the scoped pass never claims the total
    assert "untouched" not in out

    _write_json(rep, _report({GEN_SPEC: (21, 20, 0, 0)}))
    assert ccb.main(["--baseline", str(bl), "--module", GEN_SPEC, str(rep)]) == 1
    captured = capsys.readouterr()
    assert f"{GEN_SPEC}: line 95.2% < floor 100.0% (tolerance 1.0)" in captured.out
    assert "docs/guides/test-coverage.md" in captured.err
    assert "OK" not in captured.out


def test_scoped_main_missing_selected_module_is_an_explicit_failure(tmp_path, capsys):
    bl = _write_json(
        tmp_path / "bl.json", ccb.build_baseline([_report({GEN_SPEC: (21, 21, 0, 0)})])
    )
    rep = _write_json(tmp_path / "coverage.json", _report({GEN: (10, 8, 0, 0)}))
    assert ccb.main(["--baseline", str(bl), "--module", GEN_SPEC, str(rep)]) == 2
    err = capsys.readouterr().err
    assert GEN_SPEC in err and "not in the report" in err
    assert (
        ccb.main(
            ["--baseline", str(bl), "--module", GEN_SPEC, str(tmp_path / "no.json")]
        )
        == 2
    )


@pytest.mark.parametrize(
    "selection",
    [
        "tests/test_gen.py",
        "/repo/src/klayout_tools/gen_spec.py",
        "src/klayout_tools/../gen_spec.py",
        "src/klayout_tools/gen_spec",
        "klayout_tools.gen_spec",
        "src/klayout_tools/does_not_exist.py",
    ],
)
def test_scoped_main_rejects_invalid_selections(tmp_path, capsys, selection):
    rep = _write_json(tmp_path / "coverage.json", _report({GEN_SPEC: (21, 21, 0, 0)}))
    bl = _write_json(
        tmp_path / "bl.json", ccb.build_baseline([_report({GEN_SPEC: (21, 21, 0, 0)})])
    )
    assert ccb.main(["--baseline", str(bl), "--module", selection, str(rep)]) == 2
    err = capsys.readouterr().err
    assert selection in err and "invalid --module" in err
    assert "OK" not in capsys.readouterr().out


def test_scoped_main_refuses_to_update_the_baseline(tmp_path, capsys):
    rep = _write_json(tmp_path / "coverage.json", _report({GEN_SPEC: (21, 21, 0, 0)}))
    bl = tmp_path / "bl.json"
    argv = ["--baseline", str(bl), "--module", GEN_SPEC, "--update-baseline", str(rep)]
    assert ccb.main(argv) == 2
    assert "update-baseline" in capsys.readouterr().err
    assert not bl.exists()


def test_scoped_main_dedupes_a_repeated_selection(tmp_path, capsys):
    rep = _write_json(tmp_path / "coverage.json", _report({GEN_SPEC: (21, 21, 0, 0)}))
    bl = _write_json(
        tmp_path / "bl.json", ccb.build_baseline([_report({GEN_SPEC: (21, 21, 0, 0)})])
    )
    argv = ["--baseline", str(bl), "--module", GEN_SPEC, "--module", GEN_SPEC, str(rep)]
    assert ccb.main(argv) == 0
    out = capsys.readouterr().out
    assert out.count(f"OK: {GEN_SPEC}") == 1
    assert "(1 selected module(s))" in out


def test_default_check_is_unchanged_by_the_scope_option(tmp_path, capsys):
    """Without --module every reported module and the total are still checked,
    and a low unrelated module still fails the run."""
    base = ccb.build_baseline(
        [_report({GEN_SPEC: (21, 21, 0, 0), UNTOUCHED: (100, 90, 0, 0)})]
    )
    bl = _write_json(tmp_path / "bl.json", base)
    rep = _write_json(tmp_path / "coverage.json", _report({GEN_SPEC: (21, 21, 0, 0)}))
    assert ccb.main(["--baseline", str(bl), str(rep)]) == 0
    assert "2 modules" in capsys.readouterr().out

    _write_json(rep, _report({GEN_SPEC: (21, 21, 0, 0), UNTOUCHED: (100, 10, 0, 0)}))
    assert ccb.main(["--baseline", str(bl), str(rep)]) == 1
    assert ccb.main(["--baseline", str(bl), "--module", GEN_SPEC, str(rep)]) == 0

    assert (
        ccb.main(["--baseline", str(bl), "--module", GEN_SPEC, str(rep), str(rep)]) == 2
    )


def test_documented_scoped_command_against_the_committed_baseline(tmp_path, capsys):
    """The guide's recipe: gen_spec.py selected from a subset report, checked
    against coverage-baseline.json itself."""
    rep = _write_json(tmp_path / "coverage.json", _report({GEN_SPEC: (21, 21, 0, 0)}))
    assert (
        ccb.main(["--baseline", str(BASELINE_PATH), "--module", GEN_SPEC, str(rep)])
        == 0
    )
    assert f"OK: {GEN_SPEC}: line 100.0%" in capsys.readouterr().out


def test_committed_baseline_is_consistent():
    data = json.loads(BASELINE_PATH.read_text(encoding="utf-8"))
    assert data["schema_version"] == ccb.BASELINE_SCHEMA_VERSION
    assert data["modules"]
    for name, floors in data["modules"].items():
        assert name.startswith("src/klayout_tools/"), name
        assert 0.0 <= floors["line"] <= 100.0
        assert floors["branch"] is None or 0.0 <= floors["branch"] <= 100.0
        assert (REPO_ROOT / name).exists(), f"baselined module no longer exists: {name}"


def test_ci_runs_the_check_on_the_combined_coverage():
    """The floors gate the report made from every shard (#11405)."""
    text = WORKFLOW.read_text(encoding="utf-8")
    steps = yaml.safe_load(text)["jobs"]["test-coverage"]["steps"]
    combine, check = (
        next(i for i, s in enumerate(steps) if command in s.get("run", ""))
        for command in (
            "scripts/ci_combine_coverage.py",
            "scripts/check_coverage_baseline.py coverage.json",
        )
    )
    assert combine < check
    for step in (steps[combine], steps[check]):
        assert "if" not in step and "continue-on-error" not in step


def test_ci_collects_coverage_off_pull_requests_only():
    """Issue #8489: --cov is off on PR pushes; the floor ratchet stays
    enforced on merge_group and main pushes."""
    text = WORKFLOW.read_text(encoding="utf-8")
    cov_args = [
        line for line in text.splitlines() if line.strip().startswith("COV_ARGS:")
    ]
    assert len(cov_args) == 1, cov_args
    expr = cov_args[0]
    assert "matrix.python-version == '3.12'" in expr
    assert "github.event_name != 'pull_request'" in expr
    assert "'--cov --cov-report='" in expr
