"""Real open_pdks -> OpenROAD -> merged GDS and per-corner STA (issue #12387)."""

import hashlib
import os
from itertools import pairwise
from pathlib import Path

import klayout.db as kdb
import pytest

from helpers.tool_probes import SKIP_NO_COCOTB, SKIP_NO_ICARUS
from klayout_tools.cli.sta_cmd import _print_text as print_sta
from klayout_tools.functional_verification import run_functional_verification
from klayout_tools.place_and_route import run_place_and_route
from klayout_tools.place_and_route_merge_only import run_merge_from_def
from klayout_tools.post_route_sta import run_sta
from test_place_and_route import _base_request, _write_request
from test_post_route_sta import _LIVE_ONLY

_SKY_CORE = "sky130_fd_sc_hd"
_SKY_PAD = "sky130_fd_io__top_amuxsplitv2"
_TT = "tt_025C_1v80"
_SLOW = "ss_100C_1v60"
_SKY_MODEL = f"{_SKY_PAD}_tt_tt_025C_1v80_3v30.lib"
_OTHER_SLOW_MODEL = "sky130_fd_io__top_vrefcapv2_ss_ss_100C_1v60_1v65.lib"
_PDK_ROOT = Path(os.environ.get("PDK_ROOT") or "/nonexistent")
pytestmark = pytest.mark.usefixtures("real_build_identity_git")


def _chain(top, master, pad_ports, flop, *, input_net="d"):
    wires = [input_net, *(f"w[{i}]" for i in range(1, 8)), "q"]
    stages = [
        f"{flop} ff{i} (.CLK(clk), .D({d}), .Q({q}));"
        for i, (d, q) in enumerate(pairwise(wires))
    ]
    return "\n".join(
        [
            f"module {top}(input clk, input d, output q);",
            "wire [7:1] w;",
            *([f"wire {input_net};"] if input_net != "d" else []),
            f"{master} pad ({pad_ports});",
            *stages,
            "endmodule",
        ]
    )


def _floorplan(master, status, site, x, y, width, height, die_height):
    rows = [
        f"ROW R{i} {site} {x} {y + i * height} {'FS' if i % 2 else 'N'}"
        f" DO 100 BY 1 STEP {width} 0 ;"
        for i in range(10)
    ]
    return "\n".join(
        [
            "VERSION 5.8 ;",
            'DIVIDERCHAR "/" ;',
            'BUSBITCHARS "[]" ;',
            "DESIGN padded ;",
            "UNITS DISTANCE MICRONS 1000 ;",
            f"DIEAREA ( 0 0 ) ( 90000 {die_height} ) ;",
            *rows,
            "COMPONENTS 1 ;",
            f"- pad {master} + {status} ( 2000 2000 ) S ;",
            "END COMPONENTS",
            "END DESIGN",
            "",
        ]
    )


def _check_route(report, master, installed_gds, layer):
    assert report["status"] in {"ok", "ok_partial"}
    assert report["stage_reached"] == "route"
    route = report["stages"][-1]
    assert route["route_drc_violation_count"] == 0
    completeness = route["congestion"]["completeness"]
    assert completeness["unrouted_net_count"] == 0
    assert completeness["pin_connectivity"]["status"] == "checked"
    assert completeness["pin_connectivity"]["open_nets"] == []
    routed = Path(report["def_path"])
    assert f"- pad {master} + FIXED ( 2000 2000 ) S ;" in routed.read_text()
    assert (
        "place_macro " not in (routed.parent / "pnr_padded_floorplan.tcl").read_text()
    )
    layouts = [kdb.Layout(), kdb.Layout()]
    layouts[0].read(str(installed_gds))
    layouts[1].read(report["gds_path"])
    assert layouts[0].dbu == layouts[1].dbu
    regions = [
        kdb.Region(layout.cell(master).begin_shapes_rec(layout.layer(*layer)))
        for layout in layouts
    ]
    assert not regions[0].is_empty()
    assert (regions[0] ^ regions[1]).is_empty()


@_LIVE_ONLY
@pytest.mark.parametrize("status", ["PLACED", "FIXED"])
def test_sky130_def_pad_route_and_sta(tmp_path, status, capsys):
    inputs = (
        "enable_vdda_h",
        "hld_vdda_h_n",
        "switch_aa_s0",
        "switch_aa_sl",
        "switch_aa_sr",
        "switch_bb_s0",
        "switch_bb_sl",
        "switch_bb_sr",
    )
    (tmp_path / "padded.v").write_text(
        _chain(
            "padded",
            _SKY_PAD,
            ", ".join(f".{pin}(q)" for pin in inputs),
            _SKY_CORE + "__dfxtp_1",
        )
    )
    (tmp_path / "pads.def").write_text(
        _floorplan(_SKY_PAD, status, "unithd", 10120, 206720, 460, 2720, 245000)
    )
    pdk = {
        "cell_library": _SKY_CORE,
        "io_library": {
            "name": "sky130_fd_io",
            "lib": {_TT: [_SKY_MODEL], _SLOW: [_OTHER_SLOW_MODEL]},
        },
    }
    clocks = {"clock_port": "clk", "clock_period_ns": 10}
    request = _base_request(
        hdl_toplevel="padded",
        netlist="padded.v",
        threads=2,
        constraints=clocks,
        post_route_spef=status == "PLACED",
        pdk={**pdk, "corner": _TT, "sweep_corners": [_TT]},
        floorplan={"method": "def", "def_path": "pads.def"},
    )
    report = run_place_and_route(
        _write_request(tmp_path / "route.json", request),
        pdk_variant="sky130A",
        pdk_root=str(_PDK_ROOT),
    )
    gds = _PDK_ROOT / "sky130A/libs.ref/sky130_fd_io/gds/sky130_fd_io.gds"
    _check_route(report, _SKY_PAD, gds, (65, 20))
    if status == "FIXED":
        merged = run_merge_from_def(
            _write_request(
                tmp_path / "merge.json", {"hdl_toplevel": "padded", "pdk": pdk}
            ),
            report["def_path"],
            gds=report["gds_path"],
            pdk_variant="sky130A",
            pdk_root=str(_PDK_ROOT),
        )
        assert merged["from_def"]["gds"]["matches_def"]
        assert Path(merged["from_def"]["io_gds"]).samefile(gds)
    else:
        assert report["spef_sta"]["annotation_complete"]
        sta = run_sta(
            _write_request(
                tmp_path / "sta.json",
                {
                    "def": report["def_path"],
                    "constraints": clocks,
                    "pdk": {**pdk, "corners": [_TT, _SLOW]},
                },
            ),
            pdk_variant="sky130A",
            pdk_root=str(_PDK_ROOT),
        )
        tt, slow = (c["io_library"] for c in sta["corners"])
        assert tt["liberties"] == [_SKY_MODEL]
        assert tt["missing_liberty_cells"] == []
        assert slow["liberties"] == [_OTHER_SLOW_MODEL]
        assert slow["missing_liberty_cells"] == [_SKY_PAD]
        print_sta(sta)
        assert f"I/O cells missing Liberty: {_SKY_PAD}" in capsys.readouterr().out


def test_gf180_per_cell_lefs_route_bidirectional_pad(tmp_path):
    from test_place_and_route import HAVE_OPENROAD

    ref = _PDK_ROOT / "gf180mcuD/libs.ref/gf180mcu_fd_io"
    if not HAVE_OPENROAD or not (ref / "lef/gf180mcu_fd_io__bi_24t.lef").is_file():
        pytest.skip("requires OpenROAD and the gf180mcuD I/O library")
    core = "gf180mcu_fd_sc_mcu9t5v0"
    pad = "gf180mcu_fd_io__bi_24t"
    corner = "tt_025C_5v00"
    # The external bond face is exposed in the pad drawing. Route its core-side
    # control inputs and take the sampled pad output through the flip-flops.
    controls = ("A", "CS", "IE", "OE", "PD", "PU", "SL")
    ports = ", ".join([*(f".{pin}(d)" for pin in controls), ".Y(sampled)"])
    (tmp_path / "padded.v").write_text(
        _chain("padded", pad, ports, core + "__dffq_1", input_net="sampled")
    )
    (tmp_path / "pads.def").write_text(
        _floorplan(
            pad, "PLACED", "GF018hv5v_green_sc9", 11200, 357840, 560, 5040, 420000
        )
    )
    request = _base_request(
        hdl_toplevel="padded",
        netlist="padded.v",
        threads=2,
        pdk={
            "cell_library": core,
            "corner": corner,
            "sweep_corners": [corner],
            "io_library": {"name": "gf180mcu_fd_io"},
        },
        constraints={"clock_port": "clk", "clock_period_ns": 10},
        floorplan={"method": "def", "def_path": "pads.def"},
        io={"layer_h": "Metal3", "layer_v": "Metal2"},
    )
    report = run_place_and_route(
        _write_request(tmp_path / "route.json", request),
        pdk_variant="gf180mcuD",
        pdk_root=str(_PDK_ROOT),
    )
    _check_route(report, pad, ref / "gds/gf180mcu_fd_io.gds", (22, 0))
    assert report["stages"][-1]["corners"][0]["io_library"] == {
        "name": "gf180mcu_fd_io",
        "liberties": [f"gf180mcu_fd_io__{corner}.lib"],
        "missing_liberty_cells": [],
    }


@SKIP_NO_COCOTB
@SKIP_NO_ICARUS
def test_installed_gf180_input_pad_drives_standard_cell(tmp_path):
    ref = _PDK_ROOT / "gf180mcuD/libs.ref"
    io_name = "gf180mcu_fd_io"
    io_model = ref / io_name / "verilog" / f"{io_name}.v"
    if not io_model.is_file():
        pytest.skip("requires gf180mcuD behavioural models")
    core = "gf180mcu_fd_sc_mcu9t5v0"
    netlist = tmp_path / "input_pad.v"
    netlist.write_text(f"""module top(input pad, output y);
  wire sampled;
  {io_name}__in_c u_pad(.PAD(pad), .PU(1'b0), .PD(1'b0), .Y(sampled));
  {core}__inv_1 u_inv(.I(sampled), .ZN(y));
endmodule
""")
    (tmp_path / "test_input_pad.py").write_text("""import cocotb
from cocotb.triggers import Timer

@cocotb.test()
async def check(dut):
    for bit in (0, 1):
        dut.pad.value = bit
        await Timer(10, unit="ns")
        assert int(dut.y.value) == 1 - bit
""")
    report = run_functional_verification(
        _write_request(
            tmp_path / "sim.json",
            {
                "pdk": {
                    "variant": "gf180mcuD",
                    "root": str(_PDK_ROOT),
                    "cell_library": core,
                    "io_library": {"name": io_name},
                },
                "hdl_toplevel": "top",
                "sources": [netlist.name],
                "testbench": {"module": "test_input_pad"},
            },
        )
    )
    assert report["status"] == "pass"
    core_view = ref / core / "verilog"
    sources = [core_view / "primitives.v", core_view / f"{core}.v", io_model, netlist]
    assert [entry["sha256"] for entry in report["environment"]["sources"]] == [
        hashlib.sha256(p.read_bytes()).hexdigest() for p in sources
    ]
