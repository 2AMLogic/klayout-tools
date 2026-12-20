"""The benchmark comparison across families and search modes (issue #10005).

Every measured row of the macro-packing benchmark in one record, with its
leaf-to-outer-box open area, its 3% verdict, its routed verdict where a flow
ran, its runtime and its failures. The record replays offline from the
results on disk; the candidate flows it keeps are re-measured against their
cases when the PDK is resolvable.
"""

from __future__ import annotations

import json
import sys

import pytest

from helpers import macro_packing_variants as fixtures

DATA = fixtures.ROOT / "benchmarks" / "macro-packing"
RECORD = DATA / "comparison.json"
SCRIPT = fixtures.SCRIPTS / "compare_macro_packing.py"
CASES = {
    "routed_candidates": "case.json",
    "dense_pair": "pair-case.json",
    "five_transistor_ota": "ota-case.json",
}


def _record() -> dict:
    return json.loads(RECORD.read_text())


def _strip(doc: dict) -> dict:
    """The comparison without runtimes, which differ run to run."""
    rows = [{k: v for k, v in r.items() if k != "elapsed_ns"} for r in doc["rows"]]

    def tallies(group: dict) -> dict:
        return {
            n: {k: v for k, v in t.items() if k != "elapsed_ns"}
            for n, t in group.items()
        }

    flows = {}
    for name, flow in doc["flows"].items():
        candidates = [{**c, "elapsed_ns": 0} for c in flow["flow"]["candidates"]]
        stage = {**flow["flow"], "elapsed_ns": 0, "candidates": candidates}
        flows[name] = {**flow, "elapsed_ns": 0, "flow": stage}
    return {
        "rows": rows,
        "families": tallies(doc["families"]),
        "searches": tallies(doc["searches"]),
        "flows": flows,
    }


def test_the_recorded_comparison_replays_from_disk():
    assert json.loads(fixtures.run(SCRIPT).stdout) == _record()


def test_every_family_reports_its_target_and_routed_hits():
    families = _record()["families"]
    assert {k: v for k, v in families["exact"].items() if k != "elapsed_ns"} == {
        "cases": 4,
        "target_hits": 1,
        "routed_cases": 2,
        "routed_hits": 1,
        "placements_failed": 0,
        "routes_failed": 6,
    }
    gf180, hierarchical, routed = (
        families["gf180"],
        families["hierarchical"],
        families["routed"],
    )
    assert (gf180["cases"], gf180["target_hits"], gf180["placements_failed"]) == (
        15,
        9,
        3,
    )
    assert (gf180["routed_cases"], gf180["routed_hits"]) == (1, 0)
    assert (hierarchical["cases"], hierarchical["target_hits"]) == (9, 7)
    assert hierarchical["placements_failed"] == 1
    assert (routed["cases"], routed["target_hits"]) == (2, 0)
    assert (routed["routed_cases"], routed["routes_failed"]) == (2, 6)


def test_flat_and_hierarchical_search_on_identical_fixtures():
    """The Phase 3 fixtures, searched three ways under one budget."""
    rows = _record()["rows"]
    searches = _record()["searches"]
    assert (searches["flat"]["target_hits"], searches["flat"]["cases"]) == (3, 3)
    fixed = searches["fixed_hierarchy"]
    assert (fixed["target_hits"], fixed["cases"], fixed["placements_failed"]) == (
        1,
        3,
        1,
    )
    flexible = searches["flexible_hierarchy"]
    assert (flexible["target_hits"], flexible["cases"]) == (3, 3)
    by_mode = {}
    for mode in ("flat", "fixed_hierarchy", "flexible_hierarchy"):
        by_mode[mode] = {r["fixture"] for r in rows if r["search"] == mode}
    assert {frozenset(v) for v in by_mode.values()} == {
        frozenset({"interlock-case.json", "snug-case.json", "exchange-case.json"})
    }


def test_the_three_percent_target_is_reported_by_family():
    doc = _record()
    assert doc["target"] == {"open_fraction_max": [3, 100], "comparison": "strict"}
    hits = {n: (t["target_hits"], t["cases"]) for n, t in doc["families"].items()}
    assert hits == {
        "exact": (1, 4),
        "gf180": (9, 15),
        "hierarchical": (7, 9),
        "routed": (0, 2),
    }


def test_the_gf180_witness_rows_and_the_routed_record():
    """The 33-macro witness meets 3% by geometry; routed, the same footprints do not."""
    rows = [r for r in _record()["rows"] if r["fixture"].startswith("gf180")]
    replay = next(r for r in rows if r["search"] == "explicit_replay")
    assert (replay["target_met"], replay["open_fraction"]) == (
        True,
        103747200000 / 3510561600000,
    )
    column = next(r for r in rows if r["search"] == "compact_column")
    assert (column["placements_failed"], column["open_fraction"]) == (1, None)
    routed = next(r for r in rows if r["search"] == "recorded/route.py")
    assert (routed["routed"], routed["target_met"]) == ("pass", False)
    assert routed["checks"] == {
        "pin_entry": "pass",
        "connectivity": "pass",
        "power_grid": "not_routed",
        "design_rules": "pass",
        "parasitic_limits": "miss",
    }


def test_each_recorded_flow_retains_the_first_candidate_that_passed():
    """Offline: every candidate's placement replays through the oracle, and
    the retained one is the first the flow reports as passed."""
    sys.path.insert(0, str(fixtures.SCRIPTS))
    import macro_packing_route as route
    import verify_macro_packing as oracle

    for name, flow in _record()["flows"].items():
        case = oracle.load_case(DATA / "routed-candidates" / CASES[name])
        assert flow["case_id"] == case.case_id
        kept = flow["flow"]["candidates"]
        passed = [c["index"] for c in kept if c["verdict"] == "passed"]
        rejected = [c for c in kept if c["verdict"] != "passed"]
        assert all(c["failed"]["stage"] in route.STAGES for c in rejected)
        if flow["selected"]:
            assert flow["selected"]["index"] == passed[0]
        for entry in kept:
            candidate = route.rebuild(case, entry)
            verdict = oracle.verify(case, candidate.rows)
            assert verdict["geometry_legal"], (name, entry["index"])
            assert verdict["open_fraction"] == entry["open_fraction"]
            assert verdict["target_met"] == entry["target_met"]


def _deck_resolvable() -> bool:
    from klayout_tools import pdk

    try:
        pdk.find_pdk("sky130A")
    except pdk.PdkNotFoundError:
        return False
    return True


needs_pdk = pytest.mark.skipif(
    not _deck_resolvable(), reason="sky130A is not resolvable (klt drc and lvs need it)"
)


@needs_pdk
def test_the_recorded_flows_reproduce_under_measurement():
    measured = json.loads(fixtures.run(SCRIPT, "--measure").stdout)
    assert _strip(measured) == _strip(_record())
