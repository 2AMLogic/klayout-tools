"""Live SRAM stack: zero-capacity GCells that survive the checked detour
(issue #10149).

``tests/fixtures/place_and_route/blocked_gcell_sram_stack.lef`` reduces the
sky130 OpenRAM SRAM behind sky130-npu#43 and sky130-riscv-soc#37:
``met1``-``met4`` obstructed, no ``met5`` obstruction, met4 pins on the north
and south edges. Stacked two high with a 15.4 um channel, its pin nets outrun
that channel and FastRoute sends them through the interiors whatever the
checked CUGR detour does.
Gated by ``_LIVE_ONLY`` (``post-route-sta-live`` CI lane, ``-m live_openroad``)
and measured on OpenROAD 26Q3-1510-g6cb3f2b704 with sky130A. The single-macro
cases of issue #10002 are in ``test_place_and_route_blocked_gcell_live.py``.
"""

from __future__ import annotations

import json
import re
import subprocess

import pytest

from klayout_tools.pdk import lef_files
from klayout_tools.place_and_route import PlaceAndRouteError, run_place_and_route
from klayout_tools.place_and_route_route_overflow import BLOCKED_GCELL_CODE
from test_place_and_route_blocked_gcell_live import _FIXTURES, _retry_log
from test_post_route_sta import _LIVE_ONLY

pytestmark = pytest.mark.usefixtures("real_build_identity_git")


_SRAM_FIXTURE = "blocked_gcell_sram_stack.lef"


def _sram_stack_request(tmp_path, nets: int) -> str:
    """Two stacked SRAMs at sky130-npu's bank 0 and bank 1 coordinates
    (11, 12) and (11, 705): a 15.4 um channel carries bank 0's north pins and
    bank 1's south pins, and opens only at its east end. Each of `nets`
    write-data nets joins both banks' south `din0` pin to one driver, so it
    crosses bank 0 from below the stack to the channel; each read-data net
    leaves bank 0's north `dout1` pin for an inverter."""
    (tmp_path / "blk.lef").write_bytes((_FIXTURES / _SRAM_FIXTURE).read_bytes())
    pins = range(nets)
    banks = []
    for bank in ("u0", "u1"):
        ports = [f".din0[{i}](na[{i}])" for i in pins]
        ports += [f".dout1[{i}]({bank}_out[{i}])" for i in pins]
        banks.append(f"  blocked_gcell_sram {bank} ({', '.join(ports)});")
    cells = [
        line
        for i in pins
        for line in (
            f"  sky130_fd_sc_hd__inv_1 ia{i} (.A(in_a[{i}]), .Y(na[{i}]));",
            f"  sky130_fd_sc_hd__inv_1 ib{i} (.A(u0_out[{i}]), .Y(u1_out[{i}]));",
        )
    ]
    (tmp_path / "top.v").write_text(
        "\n".join(
            [
                f"module top (input wire [{nets - 1}:0] in_a);",
                f"  wire [{nets - 1}:0] na, u0_out, u1_out;",
                *banks,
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
                "x_um": 11,
                "y_um": 12,
                "orientation": "R0",
            },
            {
                "instance": "u1",
                "lef": "blk.lef",
                "x_um": 11,
                "y_um": 705,
                "orientation": "R0",
            },
        ],
        "io": {"layer_h": "met3", "layer_v": "met2"},
        "power": {"preset": "sky130hd"},
        "seed": 1,
        "target_stage": "route",
        "max_antenna_repair_iterations": 0,
    }
    (tmp_path / "request.json").write_text(json.dumps(request), encoding="utf-8")
    return str(tmp_path / "request.json")


@_LIVE_ONLY
def test_live_sram_stack_pin_nets_cross_blocked_interiors_and_detour_fails(
    tmp_path, monkeypatch, capsys
):
    """32 nets per bus: more pin nets need the channel's east end than it
    holds. FastRoute sends them through the SRAM interiors -- the diagnostic
    names them on zero-capacity edges inside both footprints -- and the CUGR
    detour is rejected, the sky130-npu#43 and sky130-riscv-soc#37 signature."""
    monkeypatch.setenv("PDK", "sky130A")
    request = _sram_stack_request(tmp_path, nets=32)

    with pytest.raises(PlaceAndRouteError) as info:
        run_place_and_route(request, pdk_variant="sky130A")

    error = info.value
    assert error.code == BLOCKED_GCELL_CODE
    global_route = error.details["congestion"]["global_route"]
    block = global_route["blocked_gcell_segments"]
    assert block["edge_count"] > 0
    # Every blocked edge lies in an SRAM, and a read-data pin net is named.
    assert {tuple(entry["macros"]["inside_footprint"]) for entry in block["nets"]} <= {
        ("u0",),
        ("u1",),
    }
    assert any(entry["net"].startswith("u0_out[") for entry in block["nets"])
    report = (tmp_path / ".klt/place-and-route/top_route_congestion.rpt").read_text(
        encoding="utf-8"
    )
    named = next(
        entry["net"] for entry in block["nets"] if entry["net"].startswith("u0_out[")
    )
    assert re.search(
        rf"srcs: net:{re.escape(named)}\s+comment: capacity:0 usage:1 congestion:1"
        r"\s+bbox = \([^\n]+ on Layer -",
        report,
    )
    log = _retry_log(tmp_path)
    assert "KLT_REJECTED_GCELL_DETOUR" in log
    assert "CUGR did not report zero fractional overflow" in log
    assert "KLT_VERIFIED_GCELL_DETOUR" not in log
    # Issue #10486: the named read-data net leaves bank 0's north pin edge,
    # the edge the floorplan stage flagged before this route started.
    entry = next(entry for entry in block["nets"] if entry["net"] == named)
    index = named[len("u0_out") :]
    assert entry["macro_pins"] == [
        {"instance": "u0", "pin": f"dout1{index}", "side": "north"}
    ]
    assert ("u0", "north") in {
        (edge["instance"], edge["side"]) for edge in block["by_macro_edge"]
    }
    assert "Their macro pins sit on " in error.args[0]
    assert (
        "macro pin gap (issue #10486): u0.north (32 of 32 pins wired) and u1.south "
        "(32 of 32 pins wired) face each other across 15.435 um: 2 whole GCell rows "
        "offer 62 horizontal routing tracks"
    ) in capsys.readouterr().err


@_LIVE_ONLY
def test_live_sram_stack_within_channel_demand_routes_clean(tmp_path, monkeypatch):
    """24 nets per bus fit the channel: FastRoute alone keeps every net out
    of the interiors. The structure is routable; the limit is pin demand
    against channel capacity, which no router retry can create."""
    monkeypatch.setenv("PDK", "sky130A")
    request = _sram_stack_request(tmp_path, nets=24)

    report = run_place_and_route(request, pdk_variant="sky130A")

    assert report["status"] == "ok"
    assert report["route_drc_violation_count"] == 0
    global_route = report["congestion"]["global_route"]
    assert global_route["total_overflow"] == 0
    assert global_route["blocked_gcell_segments"] is None
    # Issue #10486: 48 wired pins against the channel's 62 tracks, no warning.
    assert report["stages"][0]["macro_pin_gaps"]["undersized_count"] == 0


#: Builds FastRoute's adjusted capacity grid without routing anything, then
#: reports, per layer, how many of 81 interior GCells of the lower SRAM hold
#: no track and how many free tracks the two GCell rows of the channel offer
#: at its east end (the mouth every pin net leaving the channel must cross).
_CAPACITY_PROBE = """\
read_lef @TECH_LEF@
read_lef @CELL_LEF@
read_lef blk.lef
read_verilog stack.v
link_design stack
initialize_floorplan -die_area {0 0 1200 1410} \
    -core_area {10 10 1190 1400} -site unithd
make_tracks
place_macro -macro_name u0 -location {11 12} -orientation R0 -exact
place_macro -macro_name u1 -location {11 705} -orientation R0 -exact
set_routing_layers -signal met1-met5
global_route -start_incremental
global_route -end_incremental
set tech [ord::get_db_tech]
set grid [[ord::get_db_block] getGCellGrid]
foreach name {met1 met2 met3 met4 met5} {
  set layer [$tech findLayer $name]
  set interior 0
  for {set y 10} {$y <= 90} {incr y} {
    if {[$grid getCapacity $layer 50 $y] <= [$grid getUsage $layer 50 $y]} {
      incr interior
    }
  }
  set mouth 0
  foreach y {100 101} {
    set mouth [expr {$mouth + [$grid getCapacity $layer 101 $y]
                       - [$grid getUsage $layer 101 $y]}]
  }
  puts "FREE $name interior=$interior mouth=$mouth"
}
"""


def _free_capacity(tmp_path) -> dict[str, tuple[int, int]]:
    """Run the probe on ``tmp_path``'s copy of the fixture LEF."""
    lefs = lef_files("sky130_fd_sc_hd", variant="sky130A")
    assert lefs["tech_lef"] and lefs["cell_lef"]
    (tmp_path / "blk.lef").write_bytes((tmp_path / _SRAM_FIXTURE).read_bytes())
    (tmp_path / "stack.v").write_text(
        "module stack();\n  wire [31:0] n;\n"
        "  blocked_gcell_sram u0 (.dout1(n));\n"
        "  blocked_gcell_sram u1 (.din0(n));\nendmodule\n",
        encoding="utf-8",
    )
    probe = tmp_path / "capacity.tcl"
    probe.write_text(
        _CAPACITY_PROBE.replace("@TECH_LEF@", lefs["tech_lef"]).replace(
            "@CELL_LEF@", lefs["cell_lef"]
        ),
        encoding="utf-8",
    )
    result = subprocess.run(
        ["openroad", "-no_init", "-exit", probe.name],
        cwd=tmp_path,
        check=True,
        capture_output=True,
        text=True,
    )
    free = {}
    for line in result.stdout.splitlines():
        if line.startswith("FREE "):
            _, layer, interior, mouth = line.split()
            free[layer] = (
                int(float(interior.split("=")[1])),
                int(float(mouth.split("=")[1])),
            )
    assert set(free) == {"met1", "met2", "met3", "met4", "met5"}
    return free


@_LIVE_ONLY
def test_live_sram_interior_loses_met5_to_the_engine_not_the_lef(tmp_path, monkeypatch):
    """What removes capacity. The LEF obstructs met1-met4 only, yet the
    engine leaves no free track on any of met1-met5 over the interior: it
    blocks the top signal layer wherever the layer below is obstructed, one
    GCell beyond the footprint too, so the channel's lower row loses met5 as
    well. Strip the met4 obstruction and met4 and met5 come back everywhere,
    which isolates the rule and prices the channel: 63 tracks at its mouth."""
    monkeypatch.setenv("PDK", "sky130A")
    assert "LAYER met5" not in (_FIXTURES / _SRAM_FIXTURE).read_text(encoding="utf-8")

    (tmp_path / _SRAM_FIXTURE).write_bytes((_FIXTURES / _SRAM_FIXTURE).read_bytes())
    free = _free_capacity(tmp_path)

    assert {layer: value[0] for layer, value in free.items()} == dict.fromkeys(free, 81)
    # met1 21 + 20, met3 10 + 10, met5 0 + 2: the lower channel row is
    # outside both footprints and still has no met5 track.
    assert {layer: value[1] for layer, value in free.items()} == {
        "met1": 41,
        "met2": 30,
        "met3": 20,
        "met4": 16,
        "met5": 2,
    }
    # 41 + 20 + 2: every pin net leaving the channel shares 63 tracks.
    assert sum(free[layer][1] for layer in ("met1", "met3", "met5")) == 63
    stripped_dir = tmp_path / "no_met4"
    stripped_dir.mkdir()
    (stripped_dir / _SRAM_FIXTURE).write_text(
        (_FIXTURES / _SRAM_FIXTURE)
        .read_text(encoding="utf-8")
        .replace("    LAYER met4 ;\n      RECT 0.62 0.62 699.27 676.945 ;\n", ""),
        encoding="utf-8",
    )

    stripped = _free_capacity(stripped_dir)

    assert stripped["met4"][0] == 0
    assert stripped["met5"][0] == 0
    assert stripped["met5"][1] == 4
    assert stripped["met1"][0] == 81
