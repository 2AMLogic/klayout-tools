"""Candidates of a search through routing and the project checks (issue #10005).

The fixture is three 10 um blocks in one row, every arrangement the same
smallest box. The geometry oracle cannot tell the arrangements apart; the
router can: a net between adjacent blocks has no channel at the declared
clearance, and one with a block between its pins detours around it. Each
retained placement is read back from the stream it was routed into and
re-verified, never trusted from the flow's own report.
"""

from __future__ import annotations

import json
import sys
from dataclasses import replace
from pathlib import Path

import klayout.db as kdb
import pytest

from helpers import macro_packing_variants as fixtures
from test_gen_compose import pdk_root as pdk_root

DATA = fixtures.ROOT / "benchmarks" / "macro-packing"
FIXTURE = DATA / "routed-candidates"
CASE, PAIR = FIXTURE / "case.json", FIXTURE / "pair-case.json"
CLI = fixtures.SCRIPTS / "route_macro_packing.py"
PASSING = {"drc": "clean", "lvs": "match"}
BLOCKS = {("sink", 0, 0), ("cap", 10300, 0), ("src", 20600, 0)}


def _modules():
    sys.path.insert(0, str(fixtures.SCRIPTS))
    import macro_packing_route as route
    import search_macro_packing as floorplan
    import verify_macro_packing as oracle

    return route, floorplan, oracle


def _case(path: Path, root, **overrides):
    _, _, oracle = _modules()
    case = replace(
        oracle.load_case(path), pdk={"variant": "sky130A", "root": str(root)}
    )
    return replace(case, **overrides)


def _found(case):
    """The fixture's candidates, searched as the CLI does by default."""
    _, floorplan, _ = _modules()
    return floorplan.search(case, seed=9278, work_limit=64)


def _passing(seen: list, failing: dict | None = None):
    """A stand-in for the declared checks: it records the stream and answers."""

    def checks(case, composition, out, *, case_dir, pdk_root):
        seen.append(Path(composition["gds_path"]).parent.name)
        return {
            kind: {
                "verdict": "fail" if kind in (failing or {}) else "pass",
                "status": (failing or {}).get(kind, PASSING[kind]),
                "report": f"{kind}.json",
            }
            for kind in case.checks
        }

    return checks


def _order(candidate) -> list[str]:
    """The candidate's blocks from left to right."""
    return [row.id for row in sorted(candidate.rows, key=lambda row: row.x)]


def _stages(flow) -> list[str | None]:
    return [attempt.stage for attempt in flow.attempts]


def test_dense_candidates_are_rejected_and_a_routable_one_is_retained(
    tmp_path, pdk_root
):
    route, _, oracle = _modules()
    case = _case(CASE, pdk_root)
    found = _found(case)
    # Six arrangements, one box: the oracle ranks them equal and every one hits.
    boxes = {c.verification["enclosing_area_nm2"] for _, c in found.candidates}
    assert len(found.candidates) == 6 and len(boxes) == 1
    assert all(c.verification["target_met"] for _, c in found.candidates)
    seen: list[str] = []
    out = tmp_path / "out"
    flow = route.select(
        case, found.candidates, out, case_dir=CASE.parent, checks=_passing(seen)
    )
    assert flow.outcome(found.outcome) == "verified_routed"
    assert _stages(flow) == ["routing"] * 4 + [None]
    for attempt in flow.attempts[:4]:
        assert (attempt.verdict, attempt.detail["unrouted_nets"]) == (
            "unrouted",
            ["sig"],
        )
    kept = flow.selected
    assert kept.index == 4 and _order(kept.candidate) == ["sink", "cap", "src"]
    assert seen == ["candidate-4"]
    # The stream places the blocks where the candidate said; the oracle agrees.
    gds = out / "candidate-4" / "routed.gds"
    rows = route.placed_rows(kept.composition, gds)
    assert {(r.id, r.x, r.y) for r in rows} == BLOCKS
    assert oracle.verify(case, rows) == kept.detail["geometry"]
    assert kept.detail["route"]["nets"] == [
        {
            "net": "sig",
            "status": "routed",
            "routed": True,
            "landed_on_block": True,
            "reason": None,
        }
    ]
    ports = [
        (p["block"], p["port"], p["x_um"], p["y_um"])
        for p in route.port_locations(case, kept.candidate)
    ]
    assert ports == [("src", "out", 30.6, 5.0), ("sink", "in", 0.0, 5.5)]
    # Every rejected candidate is reported with its stage and the net that failed.
    report = [a.report() for a in flow.attempts]
    assert [r["stage_reached"] for r in report[:4]] == ["routing"] * 4
    assert all(r["failed"]["unrouted_nets"] == ["sig"] for r in report[:4])
    assert (report[4]["stage_reached"], report[4]["failed"]) == ("checks", None)


def test_nothing_passing_reports_each_failed_stage(tmp_path, pdk_root):
    route, _, _ = _modules()
    case = _case(PAIR, pdk_root)
    found = _found(case)
    assert len(found.candidates) == 2
    seen: list[str] = []
    flow = route.select(
        case, found.candidates, tmp_path, case_dir=PAIR.parent, checks=_passing(seen)
    )
    assert flow.outcome(found.outcome) == "route_rejected"
    assert flow.selected is None and seen == []
    assert _stages(flow) == ["routing", "routing"]
    assert [a.detail["unrouted_nets"] for a in flow.attempts] == [["sig"], ["sig"]]


def test_a_failed_check_is_the_stage_reported(tmp_path, pdk_root):
    route, _, _ = _modules()
    case = _case(CASE, pdk_root)
    found = _found(case)
    flow = route.select(
        case,
        found.candidates,
        tmp_path,
        case_dir=CASE.parent,
        checks=_passing([], {"drc": "violations"}),
    )
    assert flow.outcome(found.outcome) == "route_rejected"
    assert _stages(flow) == ["routing"] * 4 + ["checks", "checks"]
    for attempt in flow.attempts[4:]:
        assert (attempt.verdict, attempt.detail) == (
            "check_failed",
            {"checks": {"drc": "violations"}},
        )


def test_exhaust_tries_every_candidate_and_keeps_the_first_to_pass(tmp_path, pdk_root):
    route, _, _ = _modules()
    case = _case(CASE, pdk_root)
    seen: list[str] = []
    flow = route.select(
        case,
        _found(case).candidates,
        tmp_path,
        case_dir=CASE.parent,
        checks=_passing(seen),
        exhaust=True,
    )
    assert _stages(flow) == ["routing"] * 4 + [None, None]
    assert flow.selected.index == 4 and seen == ["candidate-4", "candidate-5"]


def test_without_a_declared_check_a_routed_placement_is_unchecked(tmp_path, pdk_root):
    route, _, _ = _modules()
    case = _case(CASE, pdk_root, checks={})
    flow = route.select(case, _found(case).candidates, tmp_path, case_dir=CASE.parent)
    assert (flow.outcome("verified_geometry"), flow.checks) == ("routed_unchecked", ())
    assert flow.selected.index == 4


def test_a_search_with_nothing_to_route_keeps_its_outcome(tmp_path, pdk_root):
    route, _, oracle = _modules()
    case = _case(PAIR, pdk_root)
    tight = replace(case, core=oracle.Rect(0, 0, 20300, 5000))
    nothing = _found(tight)
    assert (nothing.outcome, nothing.candidates) == ("proven_infeasible", [])
    flow = route.select(case, nothing.candidates, tmp_path, case_dir=PAIR.parent)
    assert (flow.attempts, flow.outcome(nothing.outcome)) == ([], "proven_infeasible")


def _unchecked_case(tmp_path: Path) -> Path:
    """The fixture without its checks, usable from any directory."""
    doc = json.loads(CASE.read_text())
    doc.pop("checks")
    for fp in doc["footprints"].values():
        fp["layout"]["gds_path"] = str(FIXTURE / "cells.gds")
    path = tmp_path / "case.json"
    path.write_text(json.dumps(doc))
    return path


def test_a_saved_search_report_routes_the_same_candidates(tmp_path, pdk_root):
    route, _, _ = _modules()
    path = _unchecked_case(tmp_path)
    saved = json.loads(fixtures.run(fixtures.SEARCH, path, "--work-limit", 64).stdout)
    case = _case(path, pdk_root)
    rebuilt = [route.rebuild(case, entry) for entry in saved["candidates"]]
    found = _found(case)
    assert [c.rows for c in rebuilt] == [c.rows for _, c in found.candidates]
    assert [c.plan.selection for c in rebuilt] == [
        c.plan.selection for _, c in found.candidates
    ]
    report_path = tmp_path / "search.json"
    report_path.write_text(json.dumps(saved))
    proc = fixtures.run(
        CLI,
        path,
        "--search",
        report_path,
        "--out",
        tmp_path / "out",
        "--pdk-root",
        pdk_root,
    )
    report = json.loads(proc.stdout)
    assert report["outcome"] == "routed_unchecked"
    assert (report["selected"]["index"], report["flow"]["attempted"]) == (4, 5)
    assert (report["search"]["candidates"], report["flow"]["checks"]) == (6, [])
    assert report["selected"]["placement"] == saved["candidates"][4]["placement"]
    assert report["target_met"] is True

    # The same saved candidates must use the current case's 1% target.
    stricter = json.loads(path.read_text())
    stricter["target"]["open_fraction_max"] = [1, 100]
    path.write_text(json.dumps(stricter))
    proc = fixtures.run(
        CLI,
        path,
        "--search",
        report_path,
        "--out",
        "strict",
        "--pdk-root",
        pdk_root,
        cwd=tmp_path,
    )
    report = json.loads(proc.stdout)
    geometry = report["selected"]["geometry"]
    assert report["search"]["outcome"] == "budget_exhausted"
    assert report["target_met"] is geometry["target_met"] is False
    assert report["open_fraction"] == geometry["open_fraction"]
    assert all(not c["target_met"] for c in report["flow"]["candidates"])


def test_the_command_routes_the_search_it_runs(tmp_path, pdk_root):
    path = _unchecked_case(tmp_path)
    proc = fixtures.run(CLI, path, "--out", tmp_path / "out", "--pdk-root", pdk_root)
    report = json.loads(proc.stdout)
    assert (report["outcome"], report["case_id"]) == (
        "routed_unchecked",
        "routed_candidates",
    )
    assert report["search"]["candidates"] == 6 and report["flow"]["attempted"] == 5
    selected = report["selected"]
    assert selected["variants"] == {
        "cap": "default",
        "sink": "default",
        "src": "default",
    }
    assert selected["layout"]["cell_name"] == "routed_candidates"
    # The layout references are compose's own blocks, in the request's order.
    assert [
        (b["id"], b["offset_um"]["x"], b["cell_name"])
        for b in selected["layout"]["blocks"]
    ] == [
        ("cap", 10.3, "cap"),
        ("sink", 0.0, "sink"),
        ("src", 20.6, "src"),
    ]
    # One stream sources all three blocks: one digest, and it is a digest.
    digests = {b["source_digest"] for b in selected["layout"]["blocks"]}
    assert len(digests) == 1 and next(iter(digests)).startswith("sha256:")
    assert selected["ports"][0]["x_um"] == 30.6
    routed = tmp_path / "out" / "candidate-4" / "routed.gds"
    assert routed.is_file() and selected["layout"]["output"] == "candidate-4/routed.gds"
    request = json.loads((routed.parent / "request.json").read_text())
    assert request["placement"] == selected["placement"]
    assert request["routing"] == {"layer_role": "metal2", "width_um": 0.42}


def test_a_case_without_a_flow_keeps_its_geometry_outcome(tmp_path):
    proc = fixtures.run(CLI, DATA / "small-case.json", "--out", tmp_path / "out")
    report = json.loads(proc.stdout)
    assert (report["outcome"], report["flow"], report["selected"]) == (
        "budget_exhausted",
        None,
        None,
    )
    assert report["target_met"] is False and report["open_fraction"] == 10 / 210


def test_the_command_refuses_a_malformed_flow(tmp_path):
    doc = json.loads(CASE.read_text())
    doc["router"]["width_um"] = -1
    path = tmp_path / "case.json"
    path.write_text(json.dumps(doc))
    proc = fixtures.run(CLI, path, check=False)
    assert proc.returncode == 2 and "positive finite" in proc.stderr


def test_pin_entry_requires_every_net_to_land(tmp_path):
    route, _, _ = _modules()
    case = _case(CASE, ".")
    pins = [{"block": "src", "port": "out"}, {"block": "sink", "port": "in"}]
    net = {"net": "sig", "status": "routed", "routed": True, "landed_on_block": True}
    assert route.routing_verdict(case, {"nets": [{**net, "pins": pins}]})[0] == "passed"
    floating = {**net, "landed_on_block": False}
    verdict, detail = route.routing_verdict(
        case, {"nets": [{**floating, "pins": pins}]}
    )
    assert (verdict, detail["unlanded_nets"]) == ("not_landed", ["sig"])
    assert route.routing_verdict(case, {"nets": []})[0] == "incomplete"
    swapped = [{"block": "src", "port": "out"}, {"block": "cap", "port": "in"}]
    assert route.routing_verdict(case, {"nets": [{**net, "pins": swapped}]})[0] == (
        "incomplete"
    )


def test_readback_rejects_a_stream_that_moved_a_block(tmp_path):
    route, _, _ = _modules()
    case = _case(CASE, ".")
    candidate = _found(case).candidates[0][1]
    composition = {
        "blocks": [
            {"id": r.id, "placed_cell_name": f"{r.id}__cell"} for r in candidate.rows
        ]
    }
    moved = tmp_path / "moved.gds"
    layout = kdb.Layout()
    layout.dbu = 0.001
    top = layout.create_cell("routed_candidates")
    for row in candidate.rows:
        cell = layout.create_cell(f"{row.id}__cell")
        cell.shapes(layout.layer(65, 20)).insert(kdb.Box(0, 0, row.width, row.height))
        top.insert(kdb.CellInstArray(cell.cell_index(), kdb.Trans(row.x + 1000, row.y)))
    layout.write(str(moved))
    verdict, detail = route.readback(case, composition, moved, candidate)
    assert verdict == "mismatch"
    assert sorted(map(list, detail["written"])) == [
        ["cap", 0, 0, 10000, 10000],
        ["cap", 1000, 0, 10000, 10000],
        ["sink", 10300, 0, 10000, 10000],
        ["sink", 11300, 0, 10000, 10000],
        ["src", 20600, 0, 10000, 10000],
        ["src", 21600, 0, 10000, 10000],
    ]


# --- the declared checks through the real CLI and decks ----------------------------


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
def test_the_declared_checks_run_through_klt_on_the_routed_stream(tmp_path):
    proc = fixtures.run(CLI, CASE, "--out", "out", cwd=tmp_path)
    report = json.loads(proc.stdout)
    assert (report["outcome"], report["selected"]["checks"]) == (
        "verified_routed",
        {"drc": "clean"},
    )
    native = json.loads((tmp_path / "out" / "candidate-4" / "drc.json").read_text())
    assert (native["status"], native["top"]) == ("clean", "routed_candidates")


@needs_pdk
def test_a_reference_the_layout_disagrees_with_is_the_failed_stage(tmp_path):
    """LVS against a schematic with a device the stream does not have."""
    doc = json.loads(CASE.read_text())
    doc["checks"]["lvs"] = {"deck": "sky130", "reference": "top.spice"}
    for fp in doc["footprints"].values():
        fp["layout"]["gds_path"] = str(FIXTURE / "cells.gds")
    path = tmp_path / "case.json"
    path.write_text(json.dumps(doc))
    (tmp_path / "top.spice").write_text(
        ".subckt routed_candidates sig\nM1 sig sig sig sig nfet W=1 L=0.15\n.ends\n"
    )
    proc = fixtures.run(CLI, path, "--out", "out", cwd=tmp_path)
    report = json.loads(proc.stdout)
    assert report["outcome"] == "route_rejected" and report["selected"] is None
    assert [c["stage_reached"] for c in report["flow"]["candidates"]] == [
        "routing",
        "routing",
        "routing",
        "routing",
        "checks",
        "checks",
    ]
    for candidate in report["flow"]["candidates"][4:]:
        assert candidate["failed"] == {"stage": "checks", "checks": {"lvs": "mismatch"}}
    native = json.loads((tmp_path / "out" / "candidate-4" / "lvs.json").read_text())
    assert (native["status"], native["top"]) == ("mismatch", "routed_candidates")
