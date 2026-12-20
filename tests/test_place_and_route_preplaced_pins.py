"""A ``floorplan.def_path`` DEF that already places every signal pin (#8293).

A DEF written after IO placement carries every top-level port as
``PLACED``/``FIXED``/``COVER``, and OpenROAD's ``place_pins`` rejects
re-placing them (``PPL-0106``/``PPL-0107``). The ``place`` stage therefore
omits ``set_io_pin_constraint`` and ``place_pins`` when -- and only when --
the DEF places every port of the netlist. Every other request keeps the
byte-identical script it had before. Script-text, request-validation and
stubbed-engine tests only; no ``openroad`` is ever invoked here.
"""

from __future__ import annotations

import os
from pathlib import Path
from unittest import mock

import pytest

from helpers.pdk_install_fixtures import isolate_pdk_search_space as _isolate_pdk
from klayout_tools import place_and_route_preplaced_pins as preplaced_pins
from klayout_tools.place_and_route import (
    PlaceAndRouteError,
    _stage_script_lines,
    run_place_and_route,
)
from klayout_tools.place_and_route_preplaced_pins import def_pins_preplaced
from test_place_and_route import (
    _base_request,
    _make_pdk_install,
    _stub_openroad_success,
    _write,
    _write_request,
)

pytestmark = pytest.mark.usefixtures("real_build_identity_git")

IO = {"layer_h": "met3", "layer_v": "met2"}
CONSTRAINED = {
    **IO,
    "pin_constraints": [{"pins": ["a[*]"], "edge": "west"}],
}
CONSTRAINT_LINE = "set_io_pin_constraint -pin_names {a[*]} -region left:*"

NETLIST = """\
module top(clk, a, y);
  input clk;
  input [2:0] a;
  output y;
  wire n1;
endmodule
"""
#: ``netlist_top_ports``' own bit-expanded order for ``NETLIST``'s ``top``.
PORTS = ["clk", "a[2]", "a[1]", "a[0]", "y"]

_DEF_HEAD = "UNITS DISTANCE MICRONS 1000 ;\nDIEAREA ( 0 0 ) ( 100000 50000 ) ;\n"


def _pin(name: str, status: str | None = "PLACED") -> str:
    placed = f"\n    + {status} ( 0 20000 ) N" if status else ""
    return (
        f"  - {name} + NET {name} + USE SIGNAL\n"
        "    + LAYER met3 ( -150 -150 ) ( 150 150 )"
        f"{placed} ;\n"
    )


def _def(*pins: str, head: str = _DEF_HEAD) -> str:
    if not pins:
        return head
    return head + f"PINS {len(pins)} ;\n" + "".join(pins) + "END PINS\n"


#: DEF-escaped bus bits (``\\a[2]``), the way OpenROAD writes them.
ALL_PLACED = _def(_pin("clk"), *(_pin(f"\\{p}") for p in PORTS[1:]))
#: Every port but the last bus bit -- a partially placed set.
SUBSET_PLACED = _def(_pin("clk"), *(_pin(f"\\{p}") for p in PORTS[1:-1]))


# --------------------------------------------------------------------------- #
# `_stage_script_lines` script text
# --------------------------------------------------------------------------- #

#: Issue #10034's timing-coverage metric, which every constrained stage now
#: emits right after the clock inventory; spelled apart to fit one source line.
_COVERAGE_METRIC = (
    "utl::metric_integer timing__unclocked__registers "
    "[expr {[llength [all_registers]] - "
    "[llength [all_registers -clock [all_clocks]]]}]\n"
)

#: The ``place`` stage script exactly as generated before issue #8293, for
#: ``_place_script``'s own arguments (captured from the pre-change tree), plus
#: the coverage metric above.
_PRE_CHANGE_GOLDEN = (
    """\
read_db in.odb
read_liberty l.lib
set_dont_use {sky130_fd_sc_hd__lpflow_*}
set_dont_use {sky130_fd_sc_hd__probe*}
set_cmd_units -time ns -capacitance pF
set klt_root [get_ports -quiet clk]
if {[llength $klt_root] != 1 || ![string equal [get_full_name $klt_root] clk]} {
    error [format {cannot resolve clock port '%s'} clk]
}
create_clock -name clk -period 1.0 $klt_root
place_pins -hor_layers met3 -ver_layers met2
set_wire_rc -layer met2
global_placement -density 0.6 -routability_driven -timing_driven -random_seed 1
estimate_parasitics -placement
repair_design
repair_timing
detailed_placement
report_worst_slack_metric -setup
report_tns_metric -setup
report_worst_slack_metric -hold
report_design_area_metrics
report_fmax_metric
report_power_metric
set klt_roots [dict create]
foreach clk [all_clocks] {dict set klt_roots [get_name $clk] $clk}
foreach port [list clk] {
    set clk [dict get $klt_roots $port]
    set key [binary encode hex [encoding convertto utf-8 $port]]
    utl::metric_float clock__period_ns__$key [get_property $clk period]
    utl::metric_integer clock__registers__$key [llength [all_registers -clock $clk]]
}
"""
    + _COVERAGE_METRIC
    + """puts "===KLT_SETUP_VIOLATIONS_BEGIN==="
report_check_types -max_delay -recovery -clock_gating_setup -violators -format end
puts "===KLT_SETUP_VIOLATIONS_END==="
puts "===KLT_HOLD_VIOLATIONS_BEGIN==="
report_check_types -min_delay -removal -clock_gating_hold -violators -format end
puts "===KLT_HOLD_VIOLATIONS_END==="
write_def /tmp/x/top.place.def
write_db out.odb
"""
)
GOLDEN_LINES = _PRE_CHANGE_GOLDEN.splitlines()
PLACE_PINS = "place_pins -hor_layers met3 -ver_layers met2"


def _place_script(io_spec=IO, pins_preplaced=False):
    with mock.patch.object(
        preplaced_pins, "def_pins_preplaced", return_value=pins_preplaced
    ):
        return _stage_script_lines_place(io_spec)


def _stage_script_lines_place(io_spec):
    return _stage_script_lines(
        stage="place",
        checkpoint_in="in.odb",
        checkpoint_out="out.odb",
        tech_lef="t.lef",
        cell_lef="c.lef",
        liberty_path="l.lib",
        netlist_path="n.v",
        hdl_toplevel="top",
        floorplan={},
        io_spec=io_spec,
        macros=[],
        power=None,
        clock_port="clk",
        clock_period_ns=1.0,
        max_transition_ns=None,
        max_capacitance_pf=None,
        max_fanout=None,
        input_delay_ns=None,
        output_delay_ns=None,
        cell_library="sky130_fd_sc_hd",
        seed=1,
        output_dir="/tmp/x",
        route_critical_nets_percentage=0,
        max_antenna_repair_iterations=0,
    )


def test_place_script_is_byte_identical_to_the_pre_change_golden():
    assert _place_script() == GOLDEN_LINES
    assert _place_script(pins_preplaced=False) == GOLDEN_LINES


def test_place_script_omits_place_pins_when_pins_preplaced():
    lines = _place_script(pins_preplaced=True)
    assert PLACE_PINS not in lines
    # Everything else stays, in order: exactly the golden minus that line.
    assert lines == [line for line in GOLDEN_LINES if line != PLACE_PINS]
    assert (
        lines.index("set_wire_rc -layer met2")
        == lines.index(
            "global_placement -density 0.6 -routability_driven -timing_driven"
            " -random_seed 1"
        )
        - 1
    )
    assert "detailed_placement" in lines


def test_place_script_omits_pin_constraints_too_when_pins_preplaced():
    assert _place_script(CONSTRAINED, pins_preplaced=True) == [
        line for line in GOLDEN_LINES if line != PLACE_PINS
    ]


def test_constraints_still_precede_place_pins_by_default():
    lines = _place_script(CONSTRAINED)
    assert lines.index(CONSTRAINT_LINE) + 1 == lines.index(PLACE_PINS)


# --------------------------------------------------------------------------- #
# `def_pins_preplaced`
# --------------------------------------------------------------------------- #


def _write_def(tmp_path: Path, text: str) -> str:
    return _write(tmp_path / "in.def", text)


def _write_netlist(tmp_path: Path, text: str = NETLIST) -> str:
    return _write(tmp_path / "top.v", text)


@pytest.mark.parametrize("status", ["PLACED", "FIXED", "COVER"])
def test_every_port_placed_is_preplaced_regardless_of_status(tmp_path, status):
    def_text = _def(_pin("clk"), *(_pin(f"\\{p}", status) for p in PORTS[1:]))
    floorplan = {"method": "def", "def_path": _write_def(tmp_path, def_text)}
    assert def_pins_preplaced(floorplan, _write_netlist(tmp_path), "top") is True


def test_bus_bits_match_across_def_escaping(tmp_path):
    # `a[2]` from the netlist vs `\a[2]` in the DEF.
    assert def_pins_preplaced(
        {"method": "def", "def_path": _write_def(tmp_path, ALL_PLACED)},
        _write_netlist(tmp_path),
        "top",
    )


def test_partially_placed_ports_are_not_preplaced(tmp_path):
    assert (
        def_pins_preplaced(
            {"method": "def", "def_path": _write_def(tmp_path, SUBSET_PLACED)},
            _write_netlist(tmp_path),
            "top",
        )
        is False
    )


def test_a_port_with_an_unplaced_pin_entry_is_not_preplaced(tmp_path):
    # `read_def_pins` skips entries with no PLACED/FIXED/COVER status, so a
    # port that is merely listed does not count as placed.
    def_text = _def(
        _pin("clk"), *(_pin(f"\\{p}") for p in PORTS[1:-1]), _pin("y", None)
    )
    assert (
        def_pins_preplaced(
            {"method": "def", "def_path": _write_def(tmp_path, def_text)},
            _write_netlist(tmp_path),
            "top",
        )
        is False
    )


@pytest.mark.parametrize(
    "def_text",
    [
        _def(),  # no PINS section at all
        _def(
            _pin("clk"), *(_pin(f"\\{p}") for p in PORTS[1:]), head=""
        ),  # no UNITS/DIEAREA
    ],
)
def test_def_without_placed_pins_is_not_preplaced(tmp_path, def_text):
    assert (
        def_pins_preplaced(
            {"method": "def", "def_path": _write_def(tmp_path, def_text)},
            _write_netlist(tmp_path),
            "top",
        )
        is False
    )


def test_missing_def_is_not_preplaced(tmp_path):
    floorplan = {"method": "def", "def_path": str(tmp_path / "missing.def")}
    assert def_pins_preplaced(floorplan, _write_netlist(tmp_path), "top") is False


def test_unreadable_netlist_is_not_preplaced(tmp_path):
    floorplan = {"method": "def", "def_path": _write_def(tmp_path, ALL_PLACED)}
    missing = str(tmp_path / "missing.v")
    assert def_pins_preplaced(floorplan, missing, "top") is False


def test_module_not_in_netlist_is_not_preplaced(tmp_path):
    floorplan = {"method": "def", "def_path": _write_def(tmp_path, ALL_PLACED)}
    assert def_pins_preplaced(floorplan, _write_netlist(tmp_path), "other") is False


def test_netlist_without_ports_is_not_preplaced(tmp_path):
    # Vacuously "every port placed" must not suppress place_pins.
    floorplan = {"method": "def", "def_path": _write_def(tmp_path, ALL_PLACED)}
    bare = _write(tmp_path / "bare.v", "module top(); wire n1; endmodule\n")
    assert def_pins_preplaced(floorplan, bare, "top") is False


@pytest.mark.parametrize(
    "floorplan",
    [
        {"method": "utilization", "utilization_pct": 40, "site": "unithd"},
        {
            "method": "explicit",
            "die_area_um": [0, 0, 10, 10],
            "core_area_um": [0, 0, 10, 10],
            "site": "unithd",
        },
        {},
    ],
)
def test_non_def_floorplan_is_never_preplaced(tmp_path, floorplan):
    # Even with a fully placed DEF on disk, only `method: "def"` consults it.
    netlist = _write_netlist(tmp_path)
    _write_def(tmp_path, ALL_PLACED)
    assert def_pins_preplaced(floorplan, netlist, "top") is False


# --------------------------------------------------------------------------- #
# Request validation + the stubbed flow's generated script
# --------------------------------------------------------------------------- #


def _setup_env(tmp_path: Path, monkeypatch, *, def_text: str, **overrides) -> str:
    """A fabricated sky130A install plus a ``top`` netlist and a DEF, with a
    ``target_stage: "place"`` request; ``def_text`` is written to
    ``in.def`` and ``floorplan.def_path`` points at it (absolute)."""
    _isolate_pdk(monkeypatch, tmp_path)
    install_root = tmp_path / "install"
    _make_pdk_install(install_root, "sky130A")
    monkeypatch.setenv("PDK_ROOT", str(install_root))
    netlist = _write_netlist(tmp_path)
    if def_text is not None:
        floorplan = {"method": "def", "def_path": _write_def(tmp_path, def_text)}
    else:
        floorplan = {
            "method": "utilization",
            "utilization_pct": 38,
            "aspect_ratio": 1.0,
            "core_margin_um": 2.0,
            "site": "unithd",
        }
    request = _base_request(
        netlist=netlist,
        hdl_toplevel="top",
        floorplan=floorplan,
        target_stage="place",
        **overrides,
    )
    return _write_request(tmp_path / "request.json", request)


def _place_tcl(request_path: str) -> list[str]:
    path = os.path.join(
        os.path.dirname(request_path), ".klt", "place-and-route", "pnr_top_place.tcl"
    )
    return Path(path).read_text(encoding="utf-8").splitlines()


def test_flow_omits_place_pins_for_a_def_that_places_every_port(tmp_path, monkeypatch):
    request_path = _setup_env(tmp_path, monkeypatch, def_text=ALL_PLACED)
    _stub_openroad_success(monkeypatch, stages=("floorplan", "place"))

    report = run_place_and_route(request_path)

    assert report["status"] == "ok"
    assert report["stage_reached"] == "place"
    lines = _place_tcl(request_path)
    assert not [line for line in lines if line.startswith("place_pins")]
    assert any(line.startswith("set_wire_rc") for line in lines)
    assert any(line.startswith("global_placement") for line in lines)
    assert "detailed_placement" in lines


def test_flow_keeps_place_pins_for_a_partially_placed_def(tmp_path, monkeypatch):
    request_path = _setup_env(tmp_path, monkeypatch, def_text=SUBSET_PLACED)
    _stub_openroad_success(monkeypatch, stages=("floorplan", "place"))

    report = run_place_and_route(request_path)

    assert report["status"] == "ok"
    lines = _place_tcl(request_path)
    assert PLACE_PINS in lines


def test_flow_keeps_place_pins_for_a_utilization_floorplan(tmp_path, monkeypatch):
    request_path = _setup_env(tmp_path, monkeypatch, def_text=None)
    _stub_openroad_success(monkeypatch, stages=("floorplan", "place"))

    report = run_place_and_route(request_path)

    assert report["status"] == "ok"
    assert PLACE_PINS in _place_tcl(request_path)


def test_preplaced_def_with_pin_constraints_is_a_request_error(tmp_path, monkeypatch):
    request_path = _setup_env(
        tmp_path, monkeypatch, def_text=ALL_PLACED, io=dict(CONSTRAINED)
    )
    _stub_openroad_success(monkeypatch, stages=("floorplan", "place"))

    with pytest.raises(PlaceAndRouteError) as err:
        run_place_and_route(request_path)

    message = str(err.value)
    assert "io.pin_constraints" in message
    assert "floorplan.def_path" in message


def test_partially_placed_def_keeps_its_pin_constraints(tmp_path, monkeypatch):
    # The constraints still take effect there, so no error and both lines.
    request_path = _setup_env(
        tmp_path, monkeypatch, def_text=SUBSET_PLACED, io=dict(CONSTRAINED)
    )
    _stub_openroad_success(monkeypatch, stages=("floorplan", "place"))

    report = run_place_and_route(request_path)

    assert report["status"] == "ok"
    lines = _place_tcl(request_path)
    assert lines.index(CONSTRAINT_LINE) + 1 == lines.index(PLACE_PINS)
