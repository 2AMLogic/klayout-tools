"""Live fully blocked GCells: the real engine on the committed fixture
(issue #10002).

``tests/fixtures/place_and_route/blocked_gcell_macro_*.lef`` are hard macros
with ``met2``-``met5`` obstructed over the whole footprint and ``met1``
everywhere but a 3.5 um notch behind each edge pin. One net joins the two
edge pins, so the connection between them exists whatever placement does.
Gated by ``_LIVE_ONLY`` (``post-route-sta-live`` CI lane, ``-m live_openroad``)
and measured on OpenROAD 26Q3-1510-g6cb3f2b704 with sky130A.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from klayout_tools.place_and_route import PlaceAndRouteError, run_place_and_route
from klayout_tools.place_and_route_route_overflow import BLOCKED_GCELL_CODE
from test_post_route_sta import _LIVE_ONLY

pytestmark = pytest.mark.usefixtures("real_build_identity_git")

_FIXTURES = Path(__file__).resolve().parent / "fixtures" / "place_and_route"


#: One net joins the macro's two edge pins and an inverter, so the connection
#: between `L` and `R` exists whatever placement does with the inverter.
_NETLIST = """\
module top (output wire out);
  wire n1;
  blocked_gcell_macro u_blk (.L(n1), .R(n1));
  sky130_fd_sc_hd__inv_1 u_t (.A(n1), .Y(out));
endmodule
"""


def _live_request(
    tmp_path, lef: str, die: list, core: list, x: float, y: float, **extra
):
    (tmp_path / "top.v").write_text(_NETLIST, encoding="utf-8")
    (tmp_path / "blk.lef").write_bytes((_FIXTURES / lef).read_bytes())
    request = {
        "engine": "openroad",
        "netlist": "top.v",
        "hdl_toplevel": "top",
        "pdk": {"cell_library": "sky130_fd_sc_hd", "corner": "tt_025C_1v80"},
        "floorplan": {
            "method": "explicit",
            "die_area_um": die,
            "core_area_um": core,
            "site": "unithd",
        },
        "macros": [{"instance": "u_blk", "lef": "blk.lef", "x_um": x, "y_um": y}],
        "io": {"layer_h": "met3", "layer_v": "met2"},
        "seed": 1,
        "target_stage": "route",
        # The engine's antenna repair re-runs global routing inside
        # `repair_antennas`, which is not this test's subject; without it
        # the stage's outcome is global routing and detailed routing alone.
        "max_antenna_repair_iterations": 0,
    }
    request.update(extra)
    (tmp_path / "request.json").write_text(json.dumps(request), encoding="utf-8")
    return str(tmp_path / "request.json")


@_LIVE_ONLY
def test_live_engine_routes_around_a_fully_blocked_macro_with_a_legal_path(
    tmp_path, monkeypatch
):
    """A 345 um square macro: the detour over its top edge is within reach of
    the engine's search, so global routing takes it. The route reaches both
    edge pins with no DRC violation and no segment on a zero-capacity GCell --
    equivalent evidence that every fully blocked interior GCell was avoided,
    since a wire through one would short the macro obstruction."""
    monkeypatch.setenv("PDK", "sky130A")
    request = _live_request(
        tmp_path,
        "blocked_gcell_macro_square.lef",
        [0, 0, 500, 500],
        [10, 10, 490, 490],
        69.0,
        69.0,
    )

    report = run_place_and_route(request, pdk_variant="sky130A")

    assert report["status"] == "ok"
    assert report["stage_reached"] == "route"
    assert report["route_drc_violation_count"] == 0
    congestion = report["congestion"]
    assert congestion["completeness"]["unrouted_net_count"] == 0
    gr = congestion["global_route"]
    assert gr["total_overflow"] == 0
    assert gr["overflow_regions"] is None
    assert gr["blocked_gcell_segments"] is None


@_LIVE_ONLY
def test_live_engine_crossing_a_blocked_macro_fails_with_the_named_diagnostic(
    tmp_path, monkeypatch
):
    """A 69 x 552 um macro: the detour is beyond the engine's 2D search, so
    the unfixed engine routes `n1` straight through the interior. The strict
    run ends in `GRT-0116`; the diagnostic names the net instead of letting
    it read as ordinary congestion."""
    monkeypatch.setenv("PDK", "sky130A")
    request = _live_request(
        tmp_path,
        "blocked_gcell_macro_tall.lef",
        [0, 0, 500, 710],
        [10, 10, 490, 700],
        69.0,
        13.8,
    )

    with pytest.raises(PlaceAndRouteError) as info:
        run_place_and_route(request, pdk_variant="sky130A")

    error = info.value
    assert error.code == BLOCKED_GCELL_CODE
    assert "[ERROR GRT-0116]" in error.args[0]
    assert "n1 (" in error.args[0] and "inside u_blk" in error.args[0]
    block = error.details["congestion"]["global_route"]["blocked_gcell_segments"]
    assert [entry["net"] for entry in block["nets"]] == ["n1"]
    assert block["nets"][0]["macros"]["inside_footprint"] == ["u_blk"]
    assert block["edge_count"] > 0
    assert block["overflow_sum"] == block["edge_count"]


@_LIVE_ONLY
def test_live_route_allow_congestion_cannot_pass_through_a_blocked_macro(
    tmp_path, monkeypatch
):
    """The same crossing under ``route_allow_congestion``: the engine exits
    0 and the detailed router leaves wires shorting the macro obstruction.
    The stage must still fail with the named diagnostic rather than report
    a route."""
    monkeypatch.setenv("PDK", "sky130A")
    request = _live_request(
        tmp_path,
        "blocked_gcell_macro_tall.lef",
        [0, 0, 500, 710],
        [10, 10, 490, 700],
        69.0,
        13.8,
        route_allow_congestion=True,
    )

    with pytest.raises(PlaceAndRouteError) as info:
        run_place_and_route(request, pdk_variant="sky130A")

    error = info.value
    assert error.code == BLOCKED_GCELL_CODE
    assert "the engine exited 0" in error.args[0]
    assert "n1 (" in error.args[0]
    block = error.details["congestion"]["global_route"]["blocked_gcell_segments"]
    assert [entry["net"] for entry in block["nets"]] == ["n1"]
