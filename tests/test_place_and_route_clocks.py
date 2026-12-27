"""Independent root clocks in implementation and post-route timing."""

import shutil
import subprocess
from pathlib import Path

import pytest

from klayout_tools.place_and_route import PlaceAndRouteError, run_place_and_route
from klayout_tools.place_and_route_clock import ClockConstraints
from klayout_tools.place_and_route_feedback import FEEDBACK_BEGIN, FEEDBACK_END
from klayout_tools.place_and_route_request import _validate_constraints
from klayout_tools.place_and_route_unconstrained import cts_stage_lines
from test_place_and_route import (
    _REAL_GF180MCU_7T_PNR_VARIANT,
    _STAGE_METRICS,
    HAVE_OPENROAD,
    _setup_success_env,
    _stub_merge_def_to_gds,
    _stub_openroad_success_with_post_route_spef,
    _stub_run_extract_for_post_route_spef,
    _write_request,
)

pytestmark = pytest.mark.usefixtures("real_build_identity_git")

CLOCKS = [{"port": "clk_a", "period_ns": 40}, {"port": "clk_b", "period_ns": 80}]
GROUPS = [["clk_a"], ["clk_b"]]
NETLIST = """module pair(input clk_a, clk_b, da, db, output qa, qb);
  gf180mcu_fd_sc_mcu7t5v0__dffq_1 a(.CLK(clk_a), .D(da), .Q(qa));
  gf180mcu_fd_sc_mcu7t5v0__dffq_1 b(.CLK(clk_b), .D(db), .Q(qb));
endmodule
"""


@pytest.mark.parametrize(
    ("constraints", "field"),
    [
        (
            {"clocks": CLOCKS, "clock_port": "clk_a", "clock_period_ns": 40},
            "clock_port",
        ),
        ({"clocks": CLOCKS, "clock_period_ns": 40}, "clock_period_ns"),
        ({"clocks": CLOCKS, "clock_port": None}, "clock_port"),
        ({"clocks": []}, "clocks"),
        ({"clocks": None}, "clocks"),
        ({"clocks": [CLOCKS[0], CLOCKS[0]]}, "clk_a"),
        ({"clocks": ["clk_a"]}, "clocks"),
        ({"clocks": [{"period_ns": 40}]}, "port"),
        ({"clocks": [{"port": "clk_b"}]}, "period_ns"),
        ({"clocks": [{**CLOCKS[0], "perod": 40}]}, "perod"),
        ({"clocks": CLOCKS, "clock_groups": [["clk_a"], ["typo"]]}, "typo"),
        ({"clocks": CLOCKS, "clock_groups": [["clk_a"]]}, "clock_groups"),
        ({"cloks": CLOCKS}, "cloks"),
        ({"clock_groups": GROUPS}, "clock_groups"),
        ({"clocks": CLOCKS, "clock_groups": [[], ["clk_b"]]}, "clock_groups"),
        ({"clocks": [{**CLOCKS[0], "duty": 45}]}, "duty"),
        ({"clock_port": "clk", "clock_period_ns": 40, "clock_duty": 45}, "clock_duty"),
    ],
)
def test_invalid_clocks(constraints, field):
    with pytest.raises(PlaceAndRouteError, match=field):
        _validate_constraints(constraints)


@pytest.mark.parametrize(
    "period", [0, -1, False, float("inf"), float("nan"), 10**400, "80", {"tt": 80}]
)
def test_invalid_period(period):
    with pytest.raises(PlaceAndRouteError, match="period_ns"):
        _validate_constraints({"clocks": [{"port": "clk_b", "period_ns": period}]})


@pytest.mark.parametrize("groups", [None, GROUPS])
def test_every_session_declares_both_clocks(tmp_path, monkeypatch, groups):
    constraints = {"clocks": CLOCKS, "input_delay_ns": 1, "output_delay_ns": 2}
    if groups:
        constraints["clock_groups"] = groups
    request = _setup_success_env(
        tmp_path, monkeypatch, constraints=constraints, post_route_spef=True
    )
    # Inventory keys captured from the two-flop GF180D OpenROAD run.
    measured = {
        "clock__period_ns__636c6b5f61": 40,
        "clock__registers__636c6b5f61": 1,
        "clock__period_ns__636c6b5f62": 80,
        "clock__registers__636c6b5f62": 1,
    }
    _stub_openroad_success_with_post_route_spef(
        monkeypatch,
        stage_metrics={s: {**m, **measured} for s, m in _STAGE_METRICS.items()},
    )
    _stub_run_extract_for_post_route_spef(monkeypatch)
    _stub_merge_def_to_gds(monkeypatch)
    run_place_and_route(request)
    scripts = list((tmp_path / ".klt/place-and-route").glob("pnr_*.tcl"))
    assert {p.stem for p in scripts} >= {
        f"pnr_gcd_{stage}"
        for stage in (
            "floorplan",
            "place",
            "cts",
            "route",
            "route_corners",
            "route_spef",
        )
    }
    for script in scripts:
        tcl = script.read_text()
        for clock in CLOCKS:
            period = float(clock["period_ns"])
            assert f"create_clock -name {clock['port']} -period {period} " in tcl
        if groups:
            assert (
                "set_clock_groups -asynchronous -group [get_clocks [list clk_a]] "
                "-group [get_clocks [list clk_b]]" in tcl
            )
        else:
            assert "set_clock_groups" not in tcl
        assert "$klt_non_clock_inputs [get_ports clk_b]" in tcl
        assert "set_input_delay 1.0 -clock clk_a" in tcl
        assert "set_output_delay 2.0 -clock clk_a" in tcl


def test_missing_engine_inventory_names_the_dropped_clock():
    clocks, *_ = _validate_constraints({"clocks": CLOCKS})
    with pytest.raises(PlaceAndRouteError, match="clk_b"):
        clocks.inventory(
            {"clock__period_ns__636c6b5f61": 40, "clock__registers__636c6b5f61": 1}
        )


def _cts(clocks: ClockConstraints) -> str:
    return "\n".join(cts_stage_lines(False, "buf", clocks, [], "out", "top"))


def test_cts_uses_divider_pin_despite_a_port_named_after_the_generated_clock(tmp_path):
    tcl = shutil.which("tclsh")
    if not tcl:
        pytest.skip("requires tclsh")
    # The port named klt_gen_clk_0 is connected to data_net, unlike div_ff/Q.
    prelude = """
namespace eval ord {proc get_db_block {} {return block}}
proc block {op name} {return [dict get {clk root klt_gen_clk_0 data} $name]}
proc root {op} {return root_net}
proc data {op} {return data_net}
proc root_net {op} {return clk}
proc data_net {op} {return data_net}
proc all_clocks {} {return {clk klt_gen_clk_0}}
proc all_registers {args} {return ff}
proc get_name {clk} {return $clk}
proc get_property {clk prop} {return [dict get {clk clk klt_gen_clk_0 div_ff/Q} $clk]}
proc get_nets {flag pin} {return [dict get {div_ff/Q div_q} $pin]}
proc get_full_name {net} {return $net}
proc clock_tree_synthesis {args} {
    puts [lindex $args [expr {[lsearch $args -clk_nets] + 1}]]
}
foreach cmd {estimate_parasitics repair_timing detailed_placement write_def} {
    proc $cmd {args} {}
}
# Issue #10098: no pin here starts a path into the divider, so the stage's
# feedback block stays empty and no load is detached.
proc get_cells {flag obj} {return divider}
proc get_clocks {name} {return $name}
proc get_pins {args} {return {}}
proc find_timing_paths {args} {return {}}
proc set_propagated_clock {args} {}
namespace eval utl {proc metric_integer {args} {}}
"""
    script = tmp_path / "cts.tcl"
    constraints = {
        "clock_port": "clk",
        "clock_period_ns": 10,
        "generated_clocks": [{"source": "clk", "pin": "div_ff/Q", "divide_by": 2}],
    }
    clocks, *_ = _validate_constraints(constraints)
    script.write_text(prelude + _cts(clocks))
    result = subprocess.run([tcl, script], capture_output=True, text=True, check=True)
    lines = result.stdout.splitlines()
    assert lines[lines.index(FEEDBACK_BEGIN) + 1] == FEEDBACK_END
    assert lines[: lines.index(FEEDBACK_BEGIN)] == ["clk div_q"]
    assert "-clk_nets" not in _cts(ClockConstraints("clk", 10.0))


def _pair_request(tmp_path, constraints, stage="route"):
    return _write_request(
        tmp_path / "pair.json",
        {
            "netlist": "pair.v",
            "hdl_toplevel": "pair",
            "pdk": {
                "cell_library": "gf180mcu_fd_sc_mcu7t5v0",
                "corner": "tt_025C_3v30",
                "sweep_corners": ["tt_025C_3v30"],
            },
            "floorplan": {
                "method": "explicit",
                "die_area_um": [0, 0, 100, 100],
                "core_area_um": [8, 8, 92, 92],
                "site": "GF018hv5v_mcu_sc7",
            },
            "io": {"layer_h": "Metal3", "layer_v": "Metal2"},
            "constraints": constraints,
            "seed": 1,
            "target_stage": stage,
            "outputs": {"dir": "out"},
        },
    )


@pytest.fixture
def pair(tmp_path, monkeypatch):
    if not HAVE_OPENROAD or _REAL_GF180MCU_7T_PNR_VARIANT is None:
        pytest.skip("requires OpenROAD and the GF180 7-track PDK")
    root, variant = _REAL_GF180MCU_7T_PNR_VARIANT
    monkeypatch.setenv("PDK_ROOT", root)
    monkeypatch.setenv(
        "PDK", "gf180mcuD" if (Path(root) / "gf180mcuD").exists() else variant
    )
    (tmp_path / "pair.v").write_text(NETLIST)
    return tmp_path


@pytest.mark.parametrize("groups", [None, GROUPS])
def test_live_pair_routes_both_domains(pair, groups):
    constraints = {"clocks": CLOCKS}
    if groups:
        constraints["clock_groups"] = groups
    report = run_place_and_route(_pair_request(pair, constraints))
    assert report["stage_reached"] == "route"
    expected = [{**clock, "clocked_registers": 1} for clock in CLOCKS]
    assert report["clock_roots"] == expected
    assert report["stages"][2]["clock_roots"] == expected


def test_live_cts_distributes_a_bus_bit_root(pair):
    # OpenSTA accepts the literal bus pin. TritonCTS must also resolve its DB net.
    (pair / "pair.v").write_text(
        """module pair(input clk_a, input [1:0] clk_bus, input da, db,
                       output qa, qb, qa2, qb2);
          gf180mcu_fd_sc_mcu7t5v0__dffq_1 a(.CLK(clk_a), .D(da), .Q(qa));
          gf180mcu_fd_sc_mcu7t5v0__dffq_1 a2(.CLK(clk_a), .D(qa), .Q(qa2));
          gf180mcu_fd_sc_mcu7t5v0__dffq_1 b(.CLK(clk_bus[1]), .D(db), .Q(qb));
          gf180mcu_fd_sc_mcu7t5v0__dffq_1 b2(.CLK(clk_bus[1]), .D(qb), .Q(qb2));
        endmodule
        """
    )
    clocks = [CLOCKS[0], {**CLOCKS[1], "port": "clk_bus[1]"}]
    report = run_place_and_route(_pair_request(pair, {"clocks": clocks}, "cts"))
    assert report["clock_roots"] == [
        {**clock, "clocked_registers": 2} for clock in clocks
    ]
    stage = next(
        log for log in report["engine_logs"] if log["script_name"].endswith("_cts.tcl")
    )
    log = (
        pair / "out" / "openroad-logs" / stage["invocation_id"] / "stdout.log"
    ).read_text()
    for clock in clocks:
        assert f'Clock net "{clock["port"]}" has 2 sinks' in log


def test_live_pair_missing_port(pair):
    clocks = [CLOCKS[0], {**CLOCKS[1], "port": "missing_clk"}]
    with pytest.raises(PlaceAndRouteError, match="missing_clk"):
        run_place_and_route(_pair_request(pair, {"clocks": clocks}, "floorplan"))


def test_live_first_clock_without_sinks(pair):
    (pair / "pair.v").write_text(NETLIST.replace(".CLK(clk_a)", ".CLK(clk_b)"))
    report = run_place_and_route(_pair_request(pair, {"clocks": CLOCKS}, "cts"))
    assert [row["clocked_registers"] for row in report["clock_roots"]] == [0, 2]
    cts_def = (pair / "out/pair.cts.def").read_text()
    assert "clkbuf_0_clk_b" in cts_def
    assert "clkbuf_0_clk_a" not in cts_def
