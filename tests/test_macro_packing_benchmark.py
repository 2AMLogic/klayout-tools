"""Acceptance cases for the two deterministic macro-packing baselines."""

import hashlib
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


# --- flat, sealed and flexible searches on the interlock fixtures (#9985) ----------

INTERLOCK = DATA / "interlock"
MODES = ["flat", "fixed_hierarchy", "flexible_hierarchy"]
TARGETS = {"interlock-case.json": 0.4, "snug-case.json": 0.4, "exchange-case.json": 0.2}


def _steady(run: dict) -> dict:
    """The run without what the clock decides: row and summary timings."""
    rows = [{k: v for k, v in row.items() if k != "elapsed_ns"} for row in run["rows"]]
    summary = {
        mode: {k: v for k, v in tally.items() if k != "elapsed_ns"}
        for mode, tally in run["summary"].items()
    }
    return {**run, "rows": rows, "summary": summary}


def test_hierarchy_rows_reproduce_the_checked_in_benchmark():
    published = json.loads((INTERLOCK / "results.json").read_text())
    for run in (_run("--hierarchy"), _run("--hierarchy"), published):
        assert _steady(run) == _steady(published)
        assert (run["seed"], run["work_limit"], run["modes"]) == (9278, 256, MODES)
        assert [row["mode"] for row in run["rows"]] == MODES * 3
        for row in run["rows"]:
            assert 0 <= row["elapsed_ns"]
            if row["leaf_score"] is None:
                # Nothing legal to score: the budget ran out or a proof rules it out.
                assert row["outcome"] in ("budget_exhausted", "proven_infeasible")
                assert row["placement_sha256"] is None
                continue
            score = row["leaf_score"]
            assert (
                score["open_area_nm2"]
                == score["enclosing_area_nm2"] - score["occupied_area_nm2"]
            )
            # Leaf to outer box is the one metric all three searches answer to.
            assert score["target_met"] == (
                score["open_fraction"] < TARGETS[row["fixture"]]
            )
        assert [tally["cases"] for tally in run["summary"].values()] == [3, 3, 3]
        assert sum(t["elapsed_ns"] for t in run["summary"].values()) == sum(
            row["elapsed_ns"] for row in run["rows"]
        )


def test_benchmark_hashes_the_saved_witness_and_counts_prior_assignments(tmp_path):
    published = json.loads((INTERLOCK / "results.json").read_text())
    flexible = {
        r["fixture"]: r for r in published["rows"] if r["mode"] == "flexible_hierarchy"
    }
    for stem, prior, local in (("interlock", 3 * 64, 3), ("exchange", 128, 1)):
        row = flexible[f"{stem}-case.json"]
        witness = tmp_path / f"{stem}.csv"
        result = subprocess.check_output(
            [
                sys.executable,
                str(SCRIPT.with_name("search_macro_packing.py")),
                INTERLOCK / row["fixture"],
                "--work-limit",
                str(row["work_limit"]),
                "--seed",
                str(row["seed"]),
                "--csv",
                witness,
            ]
        )
        assert json.loads(result)["best_trial"] == local
        assert row["attempts_to_best"] == prior + local
        assert (
            row["placement_sha256"] == hashlib.sha256(witness.read_bytes()).hexdigest()
        )


@pytest.mark.parametrize("inclusive", [False, True])
def test_leaf_score_obeys_the_target_at_equality(monkeypatch, inclusive):
    monkeypatch.syspath_prepend(str(SCRIPT.parent))
    import benchmark_macro_packing as bench

    oracle = bench.verifier
    box = oracle.Rect(0, 0, 10, 10)
    fp = oracle.Footprint("one", "leaf", 10, 10)
    case = oracle.Case("full", box, {}, 0, (0, 1), {fp.id: fp}, inclusive=inclusive)
    rows = [oracle.Placement(fp.id, 0, 0, 10, 10)]
    assert oracle.verify(case, rows)["target_met"] is inclusive
    assert bench.leaf_score(case, rows, {fp.id: "default"})["target_met"] is inclusive


def test_flexible_groups_hit_where_straight_cuts_miss():
    published = json.loads((INTERLOCK / "results.json").read_text())
    rows = {(row["fixture"], row["mode"]): row for row in published["rows"]}
    summary = published["summary"]
    # Under one budget the flexible groups hit every target; sealed into
    # rectangles the same groups hit one and are proved out of another.
    assert [(summary[m]["target_hits"], summary[m]["infeasible"]) for m in MODES] == [
        (3, 0),
        (1, 1),
        (3, 0),
    ]
    assert [summary[m]["exhausted"] for m in MODES] == [0, 0, 0]
    for fixture in ("interlock-case.json", "snug-case.json"):
        flexible = rows[fixture, "flexible_hierarchy"]
        assert flexible["outcome"] == "verified_geometry"
        assert flexible["leaf_score"]["open_fraction"] == (1344 - 1128) / 1344
    sealed = rows["interlock-case.json", "fixed_hierarchy"]
    assert sealed["outcome"] == "verified_geometry"
    assert sealed["leaf_score"]["occupied_area_nm2"] == 1128
    assert sealed["leaf_score"]["target_met"] is False
    tight = rows["snug-case.json", "fixed_hierarchy"]
    assert (tight["outcome"], tight["leaf_score"]) == ("proven_infeasible", None)
    for mode in MODES:
        assert rows["exchange-case.json", mode]["leaf_score"]["target_met"] is True


def test_each_fixture_is_run_flat_sealed_and_flexible(monkeypatch):
    monkeypatch.syspath_prepend(str(SCRIPT.parent))
    import benchmark_macro_packing as bench

    doc = json.loads((INTERLOCK / "interlock-case.json").read_text())
    flat = bench.opened(doc)
    assert set(flat["footprints"]) == {
        "ana",
        "ctl.inv",
        "ctl.cap",
        "dll.inv",
        "dll.cap",
    }
    assert all(
        "flexible" not in fp and "variants" not in fp
        for fp in flat["footprints"].values()
    )
    assert flat["case_id"] == "interlock-flat"
    sealed = bench.sealed(doc)
    assert not any(fp.get("flexible") for fp in sealed["footprints"].values())
    # Sealing keeps the alternatives: the same assignments are searched.
    assert [v["name"] for v in sealed["footprints"]["ctl"]["variants"]] == ["open_tl"]
    assert doc["footprints"]["ctl"]["flexible"] is True
    exchange = json.loads((INTERLOCK / "exchange-case.json").read_text())
    assert set(bench.opened(exchange)["footprints"]) == {
        "ana",
        "west.da",
        "west.db",
        "east.dc",
        "east.dd",
    }
    assert bench.opened(exchange)["fixed_nm"] == {"ana": [68, 0]}
