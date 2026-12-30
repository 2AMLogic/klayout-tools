"""Physical acceptance of the netlist-sized SKY130 MIM plate on the original rows.

Also the planner half of the well-tap repair (#8879): ``retry_partial_route``
offers a net left open at a bare well pin the deck's tie as a candidate,
under the same LVS-plus-curated-DRC acceptance as a layer assignment, and
the candidate it accepts is the request a caller replays through ordinary
``gen-compose``.
"""

import json

import klayout.db as kdb
import pytest

from helpers.pdk_install_fixtures import pdk_isolation as pdk_isolation
from klayout_tools import layout_plan_ports
from klayout_tools.drc import run_drc
from klayout_tools.gen_compose import compose
from klayout_tools.layout_plan_execute import (
    execute_layout_plan_document,
    exit_code_for,
)
from klayout_tools.layout_plan_route_fallback import retry_partial_route
from klayout_tools.lvs import run_lvs
from test_gen_compose import _make_install
from test_gen_compose_well_tap import (
    _FAMILIES,
    _TIE,
    _assert_connected,
    _reference,
)
from test_gen_compose_well_tap import (
    _request as _well_request,
)
from test_layout_plan_mixed_sky130_block import _bottom_plate_rc_request, _top_texts

pytestmark = pytest.mark.usefixtures("pdk_isolation")


@pytest.fixture
def plan(tmp_path):
    root = tmp_path / "pdk"
    _make_install(root, "sky130A")
    return _bottom_plate_rc_request(tmp_path, root)


def test_netlist_sized_cap_uses_a_verified_route(tmp_path, plan, monkeypatch):
    from klayout_tools import layout_plan_route_fallback as fallback

    drc_trials = []

    def record_drc(path, deck):
        report = run_drc(path, deck)
        drc_trials.append(report["rule_counts"])
        return report

    monkeypatch.setattr(fallback, "run_drc", record_drc)
    plan["device_groups"][1]["params"] = {"num": 1}
    response = execute_layout_plan_document(plan, request_dir=str(tmp_path))
    assert exit_code_for(response) == 0, response["unrouted_reasons"]
    assert response["unrouted_nets"] == []
    assert drc_trials[0].get("met1.space.1") == 1
    assert sum(drc_trials[-1].values()) == 0
    assert _top_texts(response["gds_path"]) == dict.fromkeys(
        ("flag_in", "vdd33", "gnd", "flag_f"), 1
    )
    reference = dict(plan["netlist"])
    reference["netlist"] = reference.pop("path")
    layout = {"file": response["gds_path"], "deck": "sky130"}
    report = run_lvs(json.dumps({"layout": layout, "reference": reference}))
    assert report["status"] == "match"
    assert report["body_verification"]["inspected_count"] == 4
    assert report["body_verification"]["status"] == "verified"
    assert [
        report["counts"][key]["matched"] for key in ("devices", "nets", "pins")
    ] == [6, 6, 4]
    assert run_drc(response["gds_path"], "sky130")["violation_count"] == 0


def test_already_routed_plan_bypasses_the_search(tmp_path, plan, monkeypatch):
    from klayout_tools import layout_plan_route_fallback as fallback

    def unexpected_search(*args):
        raise AssertionError("the original 5 x 5 plate routes unaided")

    monkeypatch.setattr(fallback, "retry_partial_route", unexpected_search)
    response = execute_layout_plan_document(plan, request_dir=str(tmp_path))
    assert exit_code_for(response) == 0


def _well_netlist(tmp_path, family):
    f = _FAMILIES[family] | {"deck": family}
    return {
        "path": str(_reference(tmp_path, f)),
        "top": "TIE",
        "form": "subckt-call",
        "deck": family,
    }


@pytest.mark.parametrize("family", sorted(_FAMILIES))
def test_fallback_selects_a_well_tap_that_ordinary_compose_replays(tmp_path, family):
    request = _well_request(tmp_path, family)
    # The caller's pinned routing constraint: no layer may change.
    request["connectivity"][0]["layer_role"] = "metal"
    baseline = compose(request)
    assert baseline["unrouted_nets"] == ["N"]

    report = retry_partial_route(
        request, baseline, None, _well_netlist(tmp_path, family), compose
    )

    assert report["unrouted_nets"] == []
    assert report["well_taps"]["applied"] == {"N": [dict(_TIE)]}
    _assert_connected(
        tmp_path, _FAMILIES[family] | {"deck": family}, report["gds_path"]
    )

    # Ordinary compose at the caller's placement, with the selected repair.
    replay = json.loads(json.dumps(request))
    replay["connectivity"][0]["well_taps"] = report["well_taps"]["applied"]["N"]
    replay["options"]["output"] = str(tmp_path / "replay.gds")
    replayed = compose(replay)
    assert replayed["unrouted_nets"] == []
    assert replayed["blocks"] == report["blocks"]
    assert replayed["nets"] == report["nets"]


def test_fallback_rejects_a_tie_whose_contact_was_removed(tmp_path):
    """The acceptance is electrical: with the tie's contact stripped, metal
    still covers the well, but the body is off the net, so the original
    partial layout is kept."""
    family = "sky130"
    contact = _FAMILIES[family]["contact"]
    request = _well_request(tmp_path, family)
    request["connectivity"][0]["layer_role"] = "metal"
    baseline = compose(request)
    tried = []

    def contactless(candidate, request_dir):
        report = compose(candidate, request_dir)
        layout = kdb.Layout()
        layout.read(report["gds_path"])
        layout.top_cell().shapes(layout.layer(*contact)).clear()
        layout.write(report["gds_path"])
        tried.append(report["gds_path"])
        return report

    report = retry_partial_route(
        request, baseline, None, _well_netlist(tmp_path, family), contactless
    )

    assert tried, "the repaired candidate was evaluated"
    assert report is baseline
    assert report["unrouted_nets"] == ["N"]


def test_execute_echoes_the_well_taps_the_fallback_selected(
    tmp_path, plan, monkeypatch
):
    real = layout_plan_ports.compose_with_ports
    taps = {"suggested": {}, "applied": {"N": [dict(_TIE)]}, "failed": [], "stack": {}}

    def with_well_taps(*args, **kwargs):
        composed = real(*args, **kwargs)
        composed["well_taps"] = taps
        return composed

    monkeypatch.setattr(layout_plan_ports, "compose_with_ports", with_well_taps)
    response = execute_layout_plan_document(plan, request_dir=str(tmp_path))
    assert response["well_taps"] == taps
