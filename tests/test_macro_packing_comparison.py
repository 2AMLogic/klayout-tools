"""The benchmark comparison across families and search modes (issue #10005).

Every measured row of the macro-packing benchmark in one record, with its
leaf-to-outer-box open area, its 3% verdict, its routed verdict where a flow
ran, its runtime and its failures. The record replays offline from the
results on disk; the candidate flows it keeps are re-measured against their
cases when the PDK is resolvable.
"""

from __future__ import annotations

import hashlib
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

    def strip(value):
        if isinstance(value, dict):
            return {
                key: strip(item) for key, item in value.items() if key != "elapsed_ns"
            }
        if isinstance(value, list):
            return [strip(item) for item in value]
        return value

    return strip(doc)


def test_the_recorded_comparison_replays_from_disk():
    assert json.loads(fixtures.run(SCRIPT).stdout) == _record()


def test_every_family_reports_its_target_and_routed_hits():
    record = _record()
    for family, summary in record["families"].items():
        rows = [r for r in record["rows"] if r["family"] == family]
        routed = [r for r in rows if r["routed"] is not None]
        assert summary["runs"] == len(rows)
        assert summary["designs"] == len({r["design"] for r in rows})
        assert summary["routed_runs"] == len(routed)
        assert summary["routed_designs"] == len({r["design"] for r in routed})
        assert summary["target_hits"] == sum(r["target_met"] is True for r in rows)
        assert summary["routed_hits"] == sum(
            r["routed"] == "pass" and r["target_met"] is True for r in routed
        )
    assert record["families"]["routed"]["designs"] == 1
    assert record["families"]["routed"]["routed_runs"] == 4


def test_flat_and_hierarchical_search_on_identical_fixtures():
    record = _record()
    assert set(record["paired"]) == {
        "two-squares",
        "routed_candidates",
        "dense_pair",
        "gf180-cryo-char-4um",
        "five-transistor-ota",
    }
    for fixture, pair in record["paired"].items():
        rows = [
            r
            for r in record["rows"]
            if r["fixture"] == fixture and r["search"].startswith("paired/")
        ]
        assert {r["search"] for r in rows} == {"paired/flat", "paired/grouped"}
        assert len({r["design"] for r in rows}) == 1
        manifest = DATA / rows[0]["manifest"]
        assert all(r["manifest"] == rows[0]["manifest"] for r in rows)
        assert (
            pair["manifest_sha256"] == hashlib.sha256(manifest.read_bytes()).hexdigest()
        )
        assert (pair["seed"], pair["trial_limit"], pair["candidate_limit"]) == (
            9278,
            65,
            8,
        )
        for result in pair["modes"].values():
            assert (
                result["attempted_routes"]
                <= result["candidate_count"]
                <= pair["candidate_limit"]
            )
    ota = record["paired"]["five-transistor-ota"]["modes"]
    assert all(m["checks"] == {"drc": "clean", "lvs": "match"} for m in ota.values())
    assert all(m["score"]["target_met"] is False for m in ota.values())


def test_the_three_percent_target_is_reported_by_family():
    doc = _record()
    assert doc["target"] == {"open_fraction_max": [3, 100], "comparison": "strict"}
    interlock = [r for r in doc["rows"] if r["family"] == "hierarchical"]
    assert sum(r["fixture_target_met"] is True for r in interlock) == 7
    assert sum(r["target_met"] is True for r in interlock) == 0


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
    assert (routed["routed"], routed["target_met"]) == ("rejected", False)
    assert routed["signals_verified"]
    assert routed["checks"] == {
        "pin_entry": "pass",
        "connectivity": "pass",
        "power_grid": "pass",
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
