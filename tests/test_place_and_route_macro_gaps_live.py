"""Live macro pin gaps (issue #10486): the engine's own track counts.

The floorplan stage of the stacked SRAM fixture
(``tests/fixtures/place_and_route/blocked_gcell_sram_stack.lef``) reports the
channel its 64 facing pins open into, and a single bank reports the gap its
pin edge leaves to the die boundary. Gated by ``_LIVE_ONLY``
(``post-route-sta-live`` CI lane, ``-m live_openroad``) and measured on
OpenROAD 26Q3-1510-g6cb3f2b704 with sky130A. The route-stage attribution is
asserted beside the failure it explains, in
``test_place_and_route_blocked_gcell_sram_live.py``.
"""

from __future__ import annotations

import json

import pytest

from klayout_tools.place_and_route import run_place_and_route
from test_place_and_route_blocked_gcell_live import _FIXTURES
from test_place_and_route_blocked_gcell_sram_live import (
    _SRAM_FIXTURE,
    _sram_stack_request,
)
from test_post_route_sta import _LIVE_ONLY

pytestmark = pytest.mark.usefixtures("real_build_identity_git")


def _floorplan_only(request_path: str, **changes) -> str:
    with open(request_path, encoding="utf-8") as handle:
        request = json.load(handle)
    request.update(changes, target_stage="floorplan")
    with open(request_path, "w", encoding="utf-8") as handle:
        json.dump(request, handle)
    return request_path


def _gaps(report) -> dict:
    block = report["stages"][0]["macro_pin_gaps"]
    assert block["status"] == "measured", block["reason"]
    return block


def _gap_warnings(report) -> list[str]:
    return [w for w in report["warnings"] if w.startswith("macro pin gap")]


@_LIVE_ONLY
def test_live_stacked_sram_channel_is_reported_before_routing(tmp_path, monkeypatch):
    """32 nets per bus: 64 wired pins face each other across the 15.435 um
    channel, and the engine has 62 tracks in its two whole GCell rows. The
    floorplan stage alone names both edges, the rows and the tracks -- the
    route this precedes fails with ``route_blocked_gcell_overflow``."""
    monkeypatch.setenv("PDK", "sky130A")
    request = _floorplan_only(_sram_stack_request(tmp_path, nets=32))

    report = run_place_and_route(request, pdk_variant="sky130A")

    block = _gaps(report)
    channel = block["gaps"][0]
    assert channel == {
        "kind": "macro",
        "direction": "horizontal",
        "edges": [
            {
                "instance": "u0",
                "side": "north",
                "pin_count": 32,
                "connected_pin_count": 32,
            },
            {
                "instance": "u1",
                "side": "south",
                "pin_count": 32,
                "connected_pin_count": 32,
            },
        ],
        "pin_count": 64,
        "connected_pin_count": 64,
        "gap_um": 15.435,
        "gcell_count": 2,
        "tracks": 62,
        # A pitch estimate would count met5 in both rows; the engine has
        # none in the lower one and loses one more to the power grid.
        "tracks_by_layer": {"met1": 41, "met3": 20, "met5": 1},
        "pins_exceed_tracks": True,
    }
    assert block["undersized_count"] == 1
    (warning,) = _gap_warnings(report)
    assert (
        "u0.north (32 of 32 pins wired) and u1.south (32 of 32 pins wired)" in warning
    )
    assert "across 15.435 um: 2 whole GCell rows offer 62 horizontal routing" in warning
    assert "for 64 wired pins" in warning
    # The outer edges face the die boundary across enough tracks.
    assert [
        (gap["kind"], gap["edges"][0]["side"], gap["pins_exceed_tracks"])
        for gap in block["gaps"][1:]
    ] == [("die", "south", False), ("die", "north", False)]


@_LIVE_ONLY
def test_live_stacked_sram_within_channel_demand_is_not_flagged(tmp_path, monkeypatch):
    """24 nets per bus route clean on this placement (issue #10149). The LEF
    still has 64 pins on the channel; the netlist wires 48 of them, which the
    62 tracks hold, so nothing is flagged."""
    monkeypatch.setenv("PDK", "sky130A")
    request = _floorplan_only(_sram_stack_request(tmp_path, nets=24))

    report = run_place_and_route(request, pdk_variant="sky130A")

    block = _gaps(report)
    channel = block["gaps"][0]
    assert (channel["pin_count"], channel["connected_pin_count"]) == (64, 48)
    assert (channel["tracks"], channel["pins_exceed_tracks"]) == (62, False)
    assert block["undersized_count"] == 0
    assert _gap_warnings(report) == []


def _single_bank_request(tmp_path, x_um: float) -> str:
    """One SRAM at R90, ``x_um`` from the west die boundary: its 32 read-data
    pins sit on the west edge and each drives one inverter."""
    (tmp_path / "blk.lef").write_bytes((_FIXTURES / _SRAM_FIXTURE).read_bytes())
    pins = range(32)
    ports = ", ".join(f".dout1[{i}](d[{i}])" for i in pins)
    cells = [f"  sky130_fd_sc_hd__inv_1 i{i} (.A(d[{i}]), .Y(y[{i}]));" for i in pins]
    (tmp_path / "top.v").write_text(
        "\n".join(
            [
                "module top (output wire [31:0] y);",
                "  wire [31:0] d;",
                f"  blocked_gcell_sram u0 ({ports});",
                *cells,
                "endmodule",
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    request = {
        "engine": "openroad",
        "netlist": "top.v",
        "hdl_toplevel": "top",
        "pdk": {"cell_library": "sky130_fd_sc_hd", "corner": "tt_025C_1v80"},
        "floorplan": {
            "method": "explicit",
            "die_area_um": [0, 0, 1200, 1410],
            "core_area_um": [10, 10, 1190, 1400],
            "site": "unithd",
        },
        "macros": [
            {
                "instance": "u0",
                "lef": "blk.lef",
                "x_um": x_um,
                "y_um": 12,
                "orientation": "R90",
            }
        ],
        "io": {"layer_h": "met3", "layer_v": "met2"},
        "power": {"preset": "sky130hd"},
        "seed": 1,
        "target_stage": "floorplan",
    }
    (tmp_path / "request.json").write_text(json.dumps(request), encoding="utf-8")
    return str(tmp_path / "request.json")


def _west_gap(report) -> dict:
    (gap,) = [
        gap
        for gap in _gaps(report)["gaps"]
        if gap["edges"][0]["side"] == "west" and gap["connected_pin_count"]
    ]
    assert gap["kind"] == "die"
    assert gap["direction"] == "vertical"
    assert gap["edges"] == [
        {"instance": "u0", "side": "west", "pin_count": 32, "connected_pin_count": 32}
    ]
    return gap


@_LIVE_ONLY
def test_live_pin_edge_facing_the_die_boundary_across_too_few_tracks(
    tmp_path, monkeypatch
):
    """12 um from the die boundary leaves one whole GCell column in front of
    the 32 west pins, with 22 vertical tracks: flagged. Moved to 30 um the
    same edge is still reported, across 78 tracks and with no warning."""
    monkeypatch.setenv("PDK", "sky130A")
    near = tmp_path / "near"
    wide = tmp_path / "wide"
    near.mkdir()
    wide.mkdir()

    report = run_place_and_route(_single_bank_request(near, 12), pdk_variant="sky130A")

    gap = _west_gap(report)
    assert (gap["gap_um"], gap["gcell_count"], gap["tracks"]) == (12.0, 1, 22)
    assert gap["tracks_by_layer"] == {"met2": 15, "met4": 7}
    assert gap["pins_exceed_tracks"] is True
    (warning,) = _gap_warnings(report)
    assert (
        "u0.west (32 of 32 pins wired) faces the die boundary across 12 um: 1 whole "
        "GCell column offers 22 vertical routing tracks (met2 15, met4 7) for 32 "
        "wired pins."
    ) in warning

    widened = run_place_and_route(_single_bank_request(wide, 30), pdk_variant="sky130A")

    gap = _west_gap(widened)
    assert (gap["gap_um"], gap["gcell_count"], gap["tracks"]) == (30.0, 4, 78)
    assert gap["tracks_by_layer"] == {"met2": 52, "met4": 26}
    assert gap["pins_exceed_tracks"] is False
    assert _gap_warnings(widened) == []
