"""Live ``request.dont_touch`` on a sky130 delay chain (issue #11745).

Four ``dlygate4sd1_1`` cells between two ports, one with an escaped bus-bit
name and one with an escaped ``/``, on a path the clock period cannot meet.
Without protection the resizer swaps and removes them (the control below);
with it every one is in the routed netlist with its own master, powered.
Measured on OpenROAD 26Q3-1510-g6cb3f2b704 and sky130A.
"""

from __future__ import annotations

import re
import subprocess

import pytest

from klayout_tools._tcl import tcl_literal
from klayout_tools.place_and_route import PlaceAndRouteError, run_place_and_route
from test_place_and_route import _base_request, _write, _write_request
from test_post_route_sta import _LIVE_ONLY

pytestmark = pytest.mark.usefixtures("real_build_identity_git")

_DELAY = "sky130_fd_sc_hd__dlygate4sd1_1"

_NETLIST = rf"""module chain (input din, input clk, output dout, output q);
  wire [4:1] n;
  {_DELAY} d0 (.A(din), .X(n[1]));
  {_DELAY} d1 (.A(n[1]), .X(n[2]));
  {_DELAY} \dly[2] (.A(n[2]), .X(n[3]));
  {_DELAY} \u_a/d3 (.A(n[3]), .X(dout));
  sky130_fd_sc_hd__dfxtp_1 ff0 (.CLK(clk), .D(din), .Q(q));
endmodule
"""

_CHAIN = ["d0", "d1", "dly[2]", "u_a/d3"]

#: ``<master> <instance> (`` in ``write_verilog``'s output; an escaped
#: identifier runs from its backslash to the next space.
_CELL_RE = re.compile(r"^\s*(sky130_fd_sc_hd__\w+)\s+\\?(\S+)\s+\(", re.M)


def _route(tmp_path, *, netlist_text=_NETLIST, **overrides):
    _write(tmp_path / "chain.v", netlist_text)
    request = _base_request(
        netlist="chain.v",
        hdl_toplevel="chain",
        floorplan={
            "method": "explicit",
            "die_area_um": [0, 0, 60, 60],
            "core_area_um": [5, 5, 55, 55],
            "site": "unithd",
        },
        constraints={
            "clock_port": "clk",
            "clock_period_ns": 0.2,
            "input_delay_ns": 0.05,
            "output_delay_ns": 0.05,
        },
    )
    request.update(overrides)
    return run_place_and_route(
        _write_request(tmp_path / "request.json", request), pdk_variant="sky130A"
    )


def _cells(report) -> dict[str, str]:
    with open(report["verilog_path"], encoding="utf-8") as handle:
        return {name: master for master, name in _CELL_RE.findall(handle.read())}


def _probe_checkpoint(tmp_path, stage, probe):
    checkpoint = tmp_path / ".klt" / "place-and-route" / f"chain_{stage}.odb"
    script = tmp_path / "probe.tcl"
    script.write_text(
        f"read_db {tcl_literal(str(checkpoint))}\n{probe}\n", encoding="utf-8"
    )
    done = subprocess.run(
        ["openroad", "-no_init", "-exit", str(script)],
        capture_output=True,
        text=True,
        check=True,
        timeout=300,
    )
    return done.stdout.splitlines()


def _supply_pins(tmp_path) -> dict[str, set[str]]:
    """Instance -> its connected supply pins in the routed database."""
    lines = _probe_checkpoint(
        tmp_path,
        "route",
        "foreach i [[ord::get_db_block] getInsts] {\n"
        "  foreach t [$i getITerms] {\n"
        "    if {[$t getSigType] in {POWER GROUND} && [$t getNet] ne {NULL}} {\n"
        '      puts "PIN [$i getName] [[$t getMTerm] getName]"\n'
        "    }\n"
        "  }\n"
        "}",
    )
    pins: dict[str, set[str]] = {}
    for line in lines:
        if line.startswith("PIN "):
            _, name, pin = line.split()
            pins.setdefault(name.replace("\\", ""), set()).add(pin)
    return pins


@_LIVE_ONLY
def test_live_protected_delay_chain_keeps_every_cell(tmp_path):
    control_dir = tmp_path / "control"
    control_dir.mkdir()
    control = _cells(_route(control_dir))
    # The control: the same request unprotected does lose the chain.
    assert [control.get(name) for name in _CHAIN] != [_DELAY] * 4

    report = _route(tmp_path, dont_touch={"instances": _CHAIN, "nets": ["n[2]"]})

    assert report["status"] == "ok"
    assert report["stage_reached"] == "route"
    assert report["applied"]["dont_touch"] == {"instances": _CHAIN, "nets": ["n[2]"]}
    cells = _cells(report)
    assert [cells.get(name) for name in _CHAIN] == [_DELAY] * 4
    # No `request.power`: the row rails connect supplies in the route stage,
    # where a do-not-touch instance would otherwise be left out.
    pins = _supply_pins(tmp_path)
    assert pins["ff0"]
    assert all(pins.get(name) == pins["ff0"] for name in _CHAIN)


@_LIVE_ONLY
def test_live_unknown_names_fail_and_are_all_named(tmp_path):
    with pytest.raises(PlaceAndRouteError) as error:
        _route(
            tmp_path,
            target_stage="floorplan",
            dont_touch={"instances": ["d*", "n[2]"], "nets": ["d0"]},
        )

    message = str(error.value)
    for named in ("instance 'd*'", "instance 'n[2]'", "net 'd0'"):
        assert f"{named} is not in the linked design" in message


@_LIVE_ONLY
def test_live_tapcell_cannot_delete_a_protected_instance(tmp_path):
    control = tmp_path / "normal_name"
    control.mkdir()
    power = {
        "preset": "sky130hd",
        "power_net": "VPWR",
        "ground_net": "VGND",
        "require_connected_supplies": True,
    }
    report = _route(
        control, target_stage="floorplan", power=power, dont_touch={"instances": ["d0"]}
    )
    assert report["status"] == "ok"
    lines = _probe_checkpoint(
        control,
        "floorplan",
        "set inst [[ord::get_db_block] findInst d0]\n"
        "set master [[$inst getMaster] getName]\n"
        'puts "INSTANCE [$inst getName] $master [$inst isDoNotTouch]"',
    )
    assert f"INSTANCE d0 {_DELAY} 1" in lines

    with pytest.raises(PlaceAndRouteError, match=r"(?i)destroy.*dont_touch.*TAP_delay"):
        _route(
            tmp_path,
            netlist_text=_NETLIST.replace(" d0 ", " TAP_delay "),
            target_stage="floorplan",
            power=power,
            dont_touch={"instances": ["TAP_delay"]},
        )


@_LIVE_ONLY
@pytest.mark.parametrize("explicit_power", [True, False], ids=["preset", "row-rails"])
def test_live_protected_rail_refuses_to_route(tmp_path, explicit_power):
    request = {
        "netlist_text": _NETLIST.replace("input din", "input VPWR, input din"),
        "constraints": {},
        "max_antenna_repair_iterations": 0,
    }
    if explicit_power:
        request["power"] = {
            "preset": "sky130hd",
            "power_net": "VPWR",
            "ground_net": "VGND",
            "require_connected_supplies": True,
        }
    control = tmp_path / "unprotected_rail"
    control.mkdir()
    assert _route(control, **request)["status"] == "ok"
    lines = _probe_checkpoint(
        control,
        "route",
        """
set block [ord::get_db_block]
set rail [$block findNet VPWR]
set total 0
set connected 0
foreach i [$block getInsts] {
    set pin [$i findITerm VPWR]
    if {$pin eq "NULL"} continue
    incr total
    if {[$pin getNet] eq $rail} { incr connected }
}
puts "SUPPLY $total $connected"
""",
    )
    summary = next(line for line in lines if line.startswith("SUPPLY "))
    _, total, connected = summary.split()
    assert int(total) > len(_CHAIN) and connected == total

    with pytest.raises(
        PlaceAndRouteError,
        match=r"request\.dont_touch\.nets: net 'VPWR'.*global_connect",
    ):
        _route(tmp_path, **request, dont_touch={"nets": ["VPWR"]})
    assert not (tmp_path / ".klt" / "place-and-route" / "chain_route.odb").exists()
