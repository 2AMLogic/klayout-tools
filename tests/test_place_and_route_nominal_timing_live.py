"""Live (real OpenROAD + sky130A) check: the route stage's nominal timing and
a nominal-only corner sweep describe one wire estimate (issue #12633).

The sweep estimates wires from the route guides saved in the checkpoint. The
route session used to estimate from the router's own in-memory routes, which
after ``repair_antennas`` no longer reach every pin (``EST-0026``), so some
nets were timed without their wire. One small ring of flops with a timed hard
macro in it is routed here with a repair margin that makes that happen, and
the route stage is compared with the nominal-only sweep and with the same
checkpoint timed without any parasitics.

``_LIVE_ONLY`` skips without a live ``openroad`` and a ``PDK_ROOT`` sky130A
install, and registers the tests in the ``post-route-sta-live`` CI lane.
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import klayout.db as kdb
import pytest

from klayout_tools.place_and_route import run_place_and_route
from test_place_and_route import _base_request, _write_request
from test_place_and_route_corner_sweep_macro_lib_live import _LIVE_MACRO_LIB
from test_post_route_sta import _LIVE_ONLY

pytestmark = pytest.mark.usefixtures("real_build_identity_git")

TT, SS = "tt_025C_1v80", "ss_100C_1v60"
_TOP = "ring"
_FLOPS = 60
_CELL = "sky130_fd_sc_hd"
_MACRO_UM = 20.0
#: Slacks are reported to 1e-5 ns and Fmax to six significant digits.
_SLACK_TOL_NS = 1e-5
_FMAX_REL_TOL = 1e-5
_ESTIMATE = "estimate_parasitics -global_routing"


def _netlist() -> str:
    """Flops in a ring, each fed by the XOR of two others; the last one is
    also reached through the macro's timed ``A -> Y`` arc."""
    lines = [
        f"module {_TOP}(input clk, input rst_n, input d, output q);",
        f"  wire [{_FLOPS}:0] s; wire [{_FLOPS - 1}:0] x; wire y;",
        f"  assign s[0] = d; assign q = s[{_FLOPS}];",
        f"  macro_block u_macro (.A(s[{_FLOPS // 2}]), .Y(y));",
    ]
    for i in range(_FLOPS):
        other = "y" if i == _FLOPS - 1 else f"s[{(i * 37 + 11) % (_FLOPS + 1)}]"
        lines += [
            f"  {_CELL}__xor2_1 g{i} (.A(s[{i}]), .B({other}), .X(x[{i}]));",
            f"  {_CELL}__dfrtp_1 f{i} (.CLK(clk), .D(x[{i}]), "
            f".RESET_B(rst_n), .Q(s[{i + 1}]));",
        ]
    return "\n".join([*lines, "endmodule", ""])


def _write_macro(work: Path) -> dict:
    """``macro_block``: one pin on each side, one timed arc per corner."""
    pins = {"A": ("INPUT", 0.0), "Y": ("OUTPUT", _MACRO_UM - 1.0)}
    lef = ["VERSION 5.7 ;", "MACRO macro_block", "  CLASS BLOCK ;"]
    lef += ["  ORIGIN 0 0 ;", f"  SIZE {_MACRO_UM} BY {_MACRO_UM} ;"]
    layout = kdb.Layout()
    cell = layout.create_cell("macro_block")
    for name, (direction, x) in pins.items():
        box = (x, 9.0, x + 1.0, 10.0)
        lef += [f"  PIN {name}", f"    DIRECTION {direction} ;", "    USE SIGNAL ;"]
        lef += ["    PORT", "      LAYER met2 ;"]
        lef += [f"        RECT {' '.join(map(str, box))} ;", "    END", f"  END {name}"]
        cell.shapes(layout.layer(69, 20)).insert(kdb.DBox(*box))
    lef += ["END macro_block", "END LIBRARY", ""]
    (work / "macro.lef").write_text("\n".join(lef), encoding="utf-8")
    layout.write(str(work / "macro.gds"))
    for corner, arc in {TT: 0.5, SS: 1.0}.items():
        (work / f"macro_{corner}.lib").write_text(
            _LIVE_MACRO_LIB % {"arc": arc}, encoding="utf-8"
        )
    return {
        "instance": "u_macro",
        "cell_name": "macro_block",
        "lef": "macro.lef",
        "gds": "macro.gds",
        "lib": {corner: f"macro_{corner}.lib" for corner in (TT, SS)},
        "x_um": 82.8,
        "y_um": 81.6,
        "orientation": "R0",
    }


def _session(out: Path, tag: str, edit) -> dict:
    """The metrics of the sweep's own generated script after ``edit``."""
    script = (out / f"pnr_{_TOP}_route_corners.tcl").read_text(encoding="utf-8")
    assert script.count(_ESTIMATE) == 1
    tcl, metrics = out / f"{tag}.tcl", out / f"{tag}.json"
    tcl.write_text(edit(script), encoding="utf-8")
    run = subprocess.run(
        ["openroad", "-no_init", "-exit", "-metrics", str(metrics), str(tcl)],
        capture_output=True,
        text=True,
        timeout=600,
    )
    assert run.returncode == 0, run.stdout + run.stderr
    return json.loads(metrics.read_text(encoding="utf-8"))


@pytest.fixture(scope="module")
def runs(tmp_path_factory) -> dict:
    """One routed design, reported with three sweep scopes. The second and
    third reports resume from the first one's clock-tree checkpoint."""
    work = tmp_path_factory.mktemp("nominal")
    (work / "ring.v").write_text(_netlist(), encoding="utf-8")
    macro = _write_macro(work)
    found: dict = {}
    for name, corners in {"nominal": [TT], "other": [SS], "empty": []}.items():
        request = _base_request(
            netlist="ring.v",
            hdl_toplevel=_TOP,
            pdk={"cell_library": _CELL, "corner": TT, "sweep_corners": corners},
            floorplan={
                "method": "explicit",
                "die_area_um": [0, 0, 200, 200],
                "core_area_um": [10.12, 10.88, 189.98, 187.68],
                "site": "unithd",
            },
            constraints={"clock_port": "clk", "clock_period_ns": 5.0},
            macros=[macro],
            antenna_repair_ratio_margin=60,
            outputs={"dir": "out"},
        )
        path = _write_request(work / "request.json", request)
        found[name] = run_place_and_route(
            path, pdk_variant="sky130A", resume=name != "nominal"
        )
        if name == "nominal":
            out = work / "out"
            # The pass whose reroute used to leave pins without a wire.
            assert "__diode_2 " in (out / "ring.v").read_text(encoding="utf-8")
            found["reference"] = _session(
                out, "reference", lambda text: text + "\nreport_fmax_metric\n"
            )
            found["control"] = _session(
                out, "control", lambda text: text.replace(_ESTIMATE, "")
            )
    return found


def _trio(entry: dict) -> tuple[float, float, float]:
    return (entry["worst_slack_ns"], entry["nominal_hold_slack_ns"], entry["fmax_mhz"])


@_LIVE_ONLY
def test_live_route_timing_matches_the_nominal_only_sweep(runs):
    report = runs["nominal"]
    route = report["stages"][-1]
    assert route["name"] == "route"
    assert report["congestion"]["completeness"]["unrouted_net_count"] == 0
    assert [corner["name"] for corner in route["corners"]] == [TT]

    setup, hold, fmax = _trio(route)
    assert setup == pytest.approx(route["worst_setup_slack_ns"], abs=_SLACK_TOL_NS)
    assert hold == pytest.approx(route["worst_hold_slack_ns"], abs=_SLACK_TOL_NS)
    reference = runs["reference"]
    assert fmax == pytest.approx(reference["timing__fmax"] / 1e6, rel=_FMAX_REL_TOL)
    assert _trio(report) == _trio(route)
    # The comparison above means something only if the estimate moves timing.
    control = runs["control"]
    assert control["timing__setup__ws"] - setup > 0.01
    assert abs(control["timing__hold__ws"] - hold) > 0.002


@_LIVE_ONLY
def test_live_route_timing_stays_nominal_whatever_is_swept(runs):
    nominal = _trio(runs["nominal"])

    other = runs["other"]
    assert _trio(other) == _trio(other["stages"][-1]) == nominal
    assert [corner["name"] for corner in other["corners"]] == [SS]
    assert other["worst_setup_slack_ns"] < nominal[0] - 0.5

    empty = runs["empty"]
    assert _trio(empty) == _trio(empty["stages"][-1]) == nominal
    assert empty["corners"] == []
    assert empty["worst_setup_slack_ns"] is None
    assert empty["worst_hold_slack_ns"] is None
