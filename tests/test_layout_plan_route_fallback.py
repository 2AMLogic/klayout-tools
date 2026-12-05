"""Physical acceptance of the netlist-sized SKY130 MIM plate on the original rows."""

import json

import pytest

from klayout_tools.drc import run_drc
from klayout_tools.layout_plan_execute import (
    execute_layout_plan_document,
    exit_code_for,
)
from klayout_tools.lvs import run_lvs
from test_gen_compose import _make_install
from test_layout_plan_mixed_sky130_block import _request, _top_texts


@pytest.fixture
def plan(tmp_path):
    root = tmp_path / "pdk"
    _make_install(root, "sky130A")
    return _request(tmp_path, root)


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
