"""A failing macro pin gap probe through the stubbed flow (issue #11124).

Whatever stops the probe's own OpenROAD run, the floorplan stage stands, the
later stages run and only the measured fields are lost. The stubs are
``test_place_and_route_macro_gaps_flow.py``'s;
``test_place_and_route_macro_gap_probe.py`` covers each way the run can fail.
"""

from __future__ import annotations

import pytest

from klayout_tools import place_and_route_macro_gaps
from klayout_tools.place_and_route import run_place_and_route
from test_place_and_route import _stub_openroad_success
from test_place_and_route_macro_gaps import _ENGINE_LINES
from test_place_and_route_macro_gaps_flow import (
    _PROBE_SCRIPT,
    _answer_probe,
    _ran,
    _stack_request,
)
from test_place_and_route_power_connections import _probe_stdout
from test_place_and_route_resume import _record_stage_runs

pytestmark = pytest.mark.usefixtures("real_build_identity_git")

_ORD_2008 = "[CRITICAL ORD-2008] unknown master term type"
_PIN_TRACK_STDOUT = """
KLT_PIN_TRACKS UNITS 1000 5
KLT_PIN_TRACKS LAYER met4 VERTICAL 0
KLT_PIN_TRACKS PATTERN met4 X 200 1000 920
KLT_PIN_TRACKS INSTANCE u0 blocked_gcell_sram BLOCK 1 11000 12000 R0 11000 12000
KLT_PIN_TRACKS PIN u0 dout1[0] met4 151190 677185 151570 677565
KLT_PIN_TRACKS INSTANCE u1 blocked_gcell_sram BLOCK 1 11000 705000 R0 11000 705000
"""


def test_a_probe_that_ends_the_engine_leaves_the_flow_running(tmp_path, monkeypatch):
    """Issue #11124: a CRITICAL exits OpenROAD past the script's `catch`."""
    request_path = _stack_request(
        tmp_path,
        monkeypatch,
        target_stage="place",
        outputs={"dir": "artifacts"},
        power={"preset": "sky130hd", "require_connected_supplies": True},
    )
    _stub_openroad_success(monkeypatch)
    scripts = _answer_probe(
        monkeypatch,
        f"KLT_MACRO_GAP_WIRED 0 0 32\nKLT_MACRO_GAP_WIRED 0 1 32\n{_ORD_2008}\n",
        returncode=1,
        floorplan_stdout=_probe_stdout(0) + _PIN_TRACK_STDOUT,
    )

    report = run_place_and_route(request_path)

    assert (report["status"], report["stage_reached"]) == ("ok", "place")
    assert _ran(report) == [
        "pnr_gcd_floorplan.tcl",
        _PROBE_SCRIPT,
        "pnr_gcd_place.tcl",
    ]
    assert [log["returncode"] for log in report["engine_logs"]] == [0, 1, 0]
    # The later stage reads the checkpoint as the floorplan stage left it.
    checkpoint = tmp_path / "artifacts" / "gcd_floorplan.odb"
    assert checkpoint.read_text() == "fake odb checkpoint\n"
    assert scripts["place"][0] == f"read_db {checkpoint}"
    supplies = {"count": 0, "sample": [], "reason": None}
    assert report["power"]["unconnected_supplies"] == supplies
    assert report["power"]["crossed_supplies"] == supplies
    tracks = report["stages"][0]["macro_pin_tracks"]
    assert tracks["status"] == "measured"
    assert tracks["macros"][0]["off_track_pins"] == ["dout1[0]"]
    assert any("macro pins off routing tracks" in w for w in report["warnings"])
    block = report["stages"][0]["macro_pin_gaps"]
    assert block["status"] == "unmeasured"
    assert block["reason"] == (
        f"the probe's OpenROAD run exited with code 1: {_ORD_2008}"
    )
    assert block["undersized_count"] == 0
    assert [gap["pin_count"] for gap in block["gaps"]] == [64, 32, 32]
    assert [
        (edge["instance"], edge["side"], edge["pin_count"])
        for edge in block["gaps"][0]["edges"]
    ] == [("u0", "north", 32), ("u1", "south", 32)]
    (warning,) = [w for w in report["warnings"] if w.startswith("macro pin gap")]
    assert f"were not measured: {block['reason']}." in warning

    ran = _record_stage_runs(monkeypatch)
    resumed = run_place_and_route(request_path, resume=True)

    assert ran == []
    assert resumed["stages"][0]["macro_pin_gaps"] == block
    assert resumed["stages"][0]["macro_pin_tracks"] == tracks
    assert resumed["power"]["unconnected_supplies"] == supplies
    assert resumed["power"]["crossed_supplies"] == supplies
    assert resumed["warnings"] == report["warnings"]


def test_an_unreadable_probe_helper_leaves_the_flow_running(tmp_path, monkeypatch):
    request_path = _stack_request(tmp_path, monkeypatch, target_stage="place")
    _stub_openroad_success(monkeypatch)
    scripts = _answer_probe(monkeypatch, _ENGINE_LINES)
    # The helper is read from beside the module that builds the probe script.
    missing = str(tmp_path / "gone.py")
    monkeypatch.setattr(place_and_route_macro_gaps, "__file__", missing)

    report = run_place_and_route(request_path)

    assert (report["status"], report["stage_reached"]) == ("ok", "place")
    assert _ran(report) == ["pnr_gcd_floorplan.tcl", "pnr_gcd_place.tcl"]
    assert "gaps" not in scripts
    block = report["stages"][0]["macro_pin_gaps"]
    assert block["status"] == "unmeasured"
    assert "gone.tcl" in block["reason"]
    assert [gap["pin_count"] for gap in block["gaps"]] == [64, 32, 32]
    (warning,) = [w for w in report["warnings"] if w.startswith("macro pin gap")]
    assert f"were not measured: {block['reason']}." in warning
