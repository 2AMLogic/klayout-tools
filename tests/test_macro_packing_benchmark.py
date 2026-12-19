"""Acceptance cases for the two deterministic macro-packing baselines."""

import json
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "benchmarks" / "macro-packing"
SCRIPT = ROOT / "scripts" / "benchmark_macro_packing.py"
TIMES = {"elapsed_ns", "first_legal_ns", "first_target_ns"}


def _run(*args):
    output = subprocess.check_output([sys.executable, str(SCRIPT), *args], text=True)
    return json.loads(output)


def _without_timings(run):
    rows = [{k: v for k, v in row.items() if k not in TIMES} for row in run["rows"]]
    return {**run, "rows": rows}


def test_four_results_reproduce_the_checked_in_benchmark():
    published = json.loads((DATA / "results.json").read_text())
    for run in (_run(), _run(), published):
        assert _without_timings(run) == _without_timings(published)
        assert len(run["rows"]) == 4
        for row in run["rows"]:
            assert row["budget_ns"] == 1_000_000_000
            assert row["seed"] == "deterministic"
            assert 0 <= row["elapsed_ns"] < row["budget_ns"]
            if row["status"] == "legal":
                assert 0 <= row["first_legal_ns"] <= row["elapsed_ns"]
                if row["score"]["target_met"]:
                    assert (
                        row["first_legal_ns"]
                        <= row["first_target_ns"]
                        <= row["elapsed_ns"]
                    )
                else:
                    assert row["first_target_ns"] is None
            else:
                assert row["first_legal_ns"] is None
                assert row["first_target_ns"] is None

    by_case = {(row["case_id"], row["engine"]): row for row in published["rows"]}
    for engine in ("explicit_replay", "compact_column"):
        small = by_case["two-squares", engine]
        assert small["status"] == "legal"
        assert small["violations"] == []
        assert small["score"] == {
            "bbox_nm": [0, 0, 21, 10],
            "occupied_area_nm2": 200,
            "enclosing_area_nm2": 210,
            "open_area_nm2": 10,
            "open_fraction": 10 / 210,
            "target_met": False,
        }

    replay = by_case["gf180-cryo-char-4um", "explicit_replay"]
    assert replay["status"] == "legal"
    assert replay["score"]["occupied_area_nm2"] == 3_406_814_400_000
    assert replay["score"]["enclosing_area_nm2"] == 3_510_561_600_000
    assert replay["score"]["open_fraction"] == 103_747_200_000 / 3_510_561_600_000
    assert replay["score"]["target_met"] is True

    rejected = by_case["gf180-cryo-char-4um", "compact_column"]
    assert rejected["status"] == "rejected"
    assert rejected["score"] is None
    assert rejected["violations"] == [
        {
            "kind": "core_containment",
            "ids": ["455"],
            "measured_nm": -447_280,
            "required_nm": 0,
        }
    ]


def test_zero_budget_is_unresolved_for_both_engines():
    rows = _run("--budget-ns", "0")["rows"]
    assert len(rows) == 4
    for row in rows:
        assert row["status"] == "unresolved_feasibility"
        assert row["score"] is None
        assert row["first_legal_ns"] is None
        assert row["first_target_ns"] is None


@pytest.mark.parametrize(
    ("missing_id", "verification_ns", "status"),
    [
        (False, 59, "legal"),
        (True, 59, "rejected"),
        (False, 60, "unresolved_feasibility"),
    ],
)
def test_deadline_includes_verification(
    monkeypatch, missing_id, verification_ns, status
):
    monkeypatch.syspath_prepend(str(SCRIPT.parent))
    import benchmark_macro_packing as bench

    case = bench.verifier.load_case(DATA / "gf180-case.json")
    witness = bench.verifier.load_placement(DATA / "gf180-placement.csv")
    now = 1_000
    if missing_id:
        witness = [row for row in witness if row.id != "00"]
    verify = bench.verifier.verify

    def replay():
        nonlocal now
        now += 40
        return witness

    def timed_verify(case, rows):
        nonlocal now
        result = verify(case, rows)
        now += verification_ns
        return result

    monkeypatch.setattr(bench.verifier, "verify", timed_verify)
    row = bench.measure(case, replay, budget_ns=100, clock=lambda: now)
    assert row["elapsed_ns"] == 40 + verification_ns
    assert row["status"] == status
    assert row["violations"] == (
        [{"kind": "missing_footprint", "ids": ["00"]}] if missing_id else []
    )
    if status == "legal":
        assert row["score"]["target_met"] is True
        assert row["first_legal_ns"] == row["first_target_ns"] == row["elapsed_ns"]
    else:
        assert row["score"] is None
        assert row["first_legal_ns"] is None
        assert row["first_target_ns"] is None
