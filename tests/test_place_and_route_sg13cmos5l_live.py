"""Live `sg13cmos5l` preset run: a real `openroad` + a real IHP-Open-PDK
install (issue #11310), split from
``tests/test_place_and_route_sg13cmos5l_library.py`` to keep that file under
the 500-line hard limit."""

from __future__ import annotations

import os
import re
from collections import Counter
from pathlib import Path

import pytest

import test_place_and_route
from klayout_tools import drc as drc_module
from klayout_tools import extract as extract_module
from klayout_tools import lvs as lvs_module
from klayout_tools import place_and_route  # noqa: F401
from test_place_and_route import (
    _EXPECTED_PRESET_STRAPS,
    _base_request,
    _write_request,
    run_place_and_route,
)
from test_place_and_route_sg13cmos5l_library import _CELL_LIBRARY, _IO, _PRESET

# --------------------------------------------------------------------------- #
# Live verification (real `openroad` + a real IHP-Open-PDK install)
# --------------------------------------------------------------------------- #

_LIVE_VARIANT = test_place_and_route._find_real_ihp_pnr_variant(_CELL_LIBRARY)


def _probe_netlist() -> str:
    """A hand-mapped structural `sg13cmos5l_stdcell` netlist: 8 registered
    and/xor/or bits plus a reduction-or (35 cells, 27 ports, no constants),
    in the plain ANSI-header style OpenROAD's Verilog reader accepts. Mapped
    by hand so this run does not depend on `klt synthesize`'s own per-library
    tables, which are outside issue #11310's place-and-route scope."""
    lines = [
        "module cmos5l_probe(clk, rst_n, a, b, y, z);",
        "  input clk;",
        "  input rst_n;",
        "  input [7:0] a;",
        "  input [7:0] b;",
        "  output [7:0] y;",
        "  output z;",
        "  wire [7:0] n_and;",
        "  wire [7:0] n_xor;",
        "  wire [7:0] n_or;",
        "  wire [7:0] q_n;",
        "  wire n_stage0;",
        "  wire n_stage1;",
    ]
    for i in range(8):
        for cell, inst, pins in (
            (
                "and2_1",
                f"u_and{i}",
                ("X", f"n_and[{i}]", "A", f"a[{i}]", "B", f"b[{i}]"),
            ),
            (
                "xor2_1",
                f"u_xor{i}",
                ("X", f"n_xor[{i}]", "A", f"a[{i}]", "B", f"b[{i}]"),
            ),
            (
                "or2_1",
                f"u_or{i}",
                ("X", f"n_or[{i}]", "A", f"n_and[{i}]", "B", f"n_xor[{i}]"),
            ),
            (
                "dfrbp_1",
                f"u_ff{i}",
                (
                    "Q",
                    f"y[{i}]",
                    "Q_N",
                    f"q_n[{i}]",
                    "CLK",
                    "clk",
                    "D",
                    f"n_or[{i}]",
                    "RESET_B",
                    "rst_n",
                ),
            ),
        ):
            body = [
                f"    .{pin}({net}),"
                for pin, net in zip(pins[::2], pins[1::2], strict=True)
            ]
            lines += [
                f"  sg13cmos5l_{cell} {inst} (",
                *body[:-1],
                body[-1].rstrip(","),
                "  );",
            ]
    for cell, inst, pins in (
        (
            "or4_1",
            "u_red0",
            ("X", "n_stage0", "A", "y[0]", "B", "y[1]", "C", "y[2]", "D", "y[3]"),
        ),
        (
            "or4_1",
            "u_red1",
            ("X", "n_stage1", "A", "y[4]", "B", "y[5]", "C", "y[6]", "D", "y[7]"),
        ),
        ("or2_1", "u_red2", ("X", "z", "A", "n_stage0", "B", "n_stage1")),
    ):
        body = [
            f"    .{pin}({net}),"
            for pin, net in zip(pins[::2], pins[1::2], strict=True)
        ]
        lines += [
            f"  sg13cmos5l_{cell} {inst} (",
            *body[:-1],
            body[-1].rstrip(","),
            "  );",
        ]
    return "\n".join([*lines, "endmodule", ""])


def test_probe_netlist_instance_names_are_unique():
    """Duplicate instance names are illegal Verilog (Icarus rejects them);
    OpenROAD only warns (`STA-1396`) and renames them, so the live run alone
    does not catch one. Needs no toolchain."""
    names = re.findall(r"^  sg13cmos5l_\w+ (\w+) \($", _probe_netlist(), re.M)
    assert len(names) == 35
    assert [name for name, n in Counter(names).items() if n > 1] == []


@pytest.mark.skipif(
    not test_place_and_route.HAVE_OPENROAD,
    reason="openroad is not installed on this machine",
)
@pytest.mark.skipif(
    _LIVE_VARIANT is None,
    reason=(
        "no real sg13cmos5l_stdcell LEF/liberty/GDS set resolves via "
        "_find_real_ihp_pnr_variant()"
    ),
)
def test_integration_real_openroad_preset_pdn_sg13cmos5l(tmp_path, monkeypatch):
    """Issue #11310's conditional acceptance criterion: `power.preset
    "sg13cmos5l"` with no `request.library` block, floorplan through a full
    detailed route on a real `openroad` + a real IHP-Open-PDK install, with
    a complete `power.placed` audit, decaps placed by the default filler
    list, a `klt drc --deck sg13cmos5l` clean routed GDS and a matching
    gate-level `klt lvs`. Verified live 2026-12-27: `openroad 26Q3-1510-g6cb3f2b704`,
    IHP-Open-PDK v.0.4.0 (`266cbed6`) -- see `docs/cli/place-and-route.md`'s
    "Live verification" section for the measured numbers."""
    root, variant = _LIVE_VARIANT
    monkeypatch.setenv("PDK_ROOT", root)
    monkeypatch.setenv("PDK", variant)
    netlist_path = tmp_path / "cmos5l_probe.v"
    netlist_path.write_text(_probe_netlist(), encoding="utf-8")
    request_path = _write_request(
        tmp_path / "pnr_request.json",
        _base_request(
            netlist=str(netlist_path),
            hdl_toplevel="cmos5l_probe",
            pdk={"cell_library": _CELL_LIBRARY},
            floorplan={
                "method": "utilization",
                "utilization_pct": 38,
                "aspect_ratio": 1.0,
                "core_margin_um": 4.0,
                "site": "CoreSite",
            },
            io=_IO,
            constraints={"clock_port": "clk", "clock_period_ns": 10.0},
            # The entire point: no `straps`/`library` transcribed by hand.
            power={"preset": _PRESET},
        ),
    )

    report = run_place_and_route(request_path)

    assert report["status"] == "ok"
    assert report["stage_reached"] == "route"
    assert report["route_drc_violation_count"] == 0
    assert report["warnings"] == []
    power = report["power"]
    assert power["preset"] == _PRESET
    assert power["straps"] == _EXPECTED_PRESET_STRAPS[_PRESET]
    assert [connect["layers"] for connect in power["connects"]] == [
        ["Metal1", "Metal4"],
        ["Metal4", "TopMetal1"],
    ]
    placed = power["placed"]
    assert placed["status"] == "complete"
    assert placed["missing"] == []
    # No tap/endcap masters exist in this library (same as sg13g2_stdcell).
    assert (placed["tapcells"], placed["endcaps"]) == (0, 0)
    assert placed["fillers"] > 0
    # Both of IHP's `DECAP_CELLS` are offered to `filler_placement`, and the
    # physical-only instances stay out of the written Verilog.
    routed_def = Path(report["def_path"]).read_text(encoding="utf-8")
    assert re.search(r"\bsg13cmos5l_decap_[48]\b", routed_def)
    verilog = Path(report["verilog_path"]).read_text(encoding="utf-8")
    assert not re.search(r"\bsg13cmos5l_(decap|fill)_", verilog)
    # The non-adjacent `Metal1`/`Metal4` connect built the full via stack:
    # every rail and strap layer of the 5-metal stack carries PDN geometry.
    for net in placed["special_nets"]:
        assert {"Metal1", "Metal4", "TopMetal1"} <= set(net["stripe_layers"])
        assert net["followpin_segments"] > 0 and net["vias"] > 0

    gds_path = report["gds_path"]
    assert gds_path is not None and os.path.isfile(gds_path)
    drc = drc_module.run_drc(gds_path, "sg13cmos5l")
    assert drc["status"] == "clean"
    assert drc["violation_count"] == 0

    cell_lef = os.path.join(
        root, variant, "libs.ref", _CELL_LIBRARY, "lef", f"{_CELL_LIBRARY}.lef"
    )
    layout_netlist = tmp_path / "cmos5l_probe.spice"
    extract_module.run_extract(
        gds_path,
        "sg13cmos5l",
        output=str(layout_netlist),
        top="cmos5l_probe",
        abstract_cell_patterns=("sg13cmos5l_*",),
        abstract_cell_lef_paths=(cell_lef,),
        def_net_names=True,
    )
    lvs_request = _write_request(
        tmp_path / "lvs_request.json",
        {
            "layout": {"netlist": str(layout_netlist), "top": "cmos5l_probe"},
            "reference": {
                "netlist": report["verilog_path"],
                "top": "cmos5l_probe",
                "form": "gate-level-verilog",
                "library": _CELL_LIBRARY,
            },
        },
    )
    lvs = lvs_module.run_lvs(lvs_request)
    assert lvs["status"] == "match"
    assert lvs["error_count"] == 0
