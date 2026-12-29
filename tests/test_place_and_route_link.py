"""Input ports keep their bindings through the floorplan link (issue #11804)."""

import os
import shutil
import subprocess
from pathlib import Path

import pytest

from klayout_tools.cli import main
from klayout_tools.place_and_route_base import PlaceAndRouteError
from klayout_tools.place_and_route_dont_touch import DontTouch
from klayout_tools.place_and_route_link import link_design_lines
from klayout_tools.place_and_route_verilog import audit_verilog_port_bindings
from test_place_and_route import (
    _setup_success_env,
    _stub_merge_def_to_gds,
    _stub_openroad_success,
)
from test_place_and_route_verilog import _LEF, _LIBERTY


@pytest.mark.usefixtures("real_build_identity_git")
def test_floorplan_names_port_nets_before_reading_them(tmp_path, monkeypatch, capsys):
    request = _setup_success_env(tmp_path, monkeypatch)
    _stub_openroad_success(monkeypatch)
    _stub_merge_def_to_gds(monkeypatch)
    assert main(["place-and-route", request, "--format", "json"]) == 0
    capsys.readouterr()

    (script,) = tmp_path.rglob("pnr_gcd_floorplan.tcl")
    lines = script.read_text().splitlines()
    start = next(i for i, line in enumerate(lines) if line.startswith("read_verilog "))
    linked = link_design_lines("unused.v", "gcd")
    assert lines[start + 1 : start + len(linked)] == linked[1:]


# A stand-in for the few OpenDB objects the Tcl touches, so its choice of which
# net to rename runs without OpenROAD.
_FAKE_ODB = """
namespace eval ord { proc get_db_block {} { return block } }
proc block {method args} {
  if {$method eq "getBTerms"} { return $::bterms }
  foreach {id name} [array get ::net_names] {
    if {$name eq [lindex $args 0]} { return $id }
  }
  return NULL
}
proc net {id method args} {
  if {$method eq "getName"} { return $::net_names($id) }
  set ::net_names($id) [lindex $args 0]
}
proc bterm {name direction id method} {
  switch $method {
    getName { return $name }
    getIoType { return $direction }
    getNet { if {$id eq "NULL"} { return NULL }; return $id }
  }
}
"""


def _tcl_word(text):
    return "{" + text + "}"


@pytest.mark.skipif(shutil.which("tclsh") is None, reason="requires a Tcl interpreter")
def test_only_input_and_inout_port_nets_are_renamed(tmp_path):
    nets = {
        "n_alias": "bus[0]",  # input feeding a wire that also drives an output
        "n_inout": "pad_w",  # inout behind a wire
        "n_output": "inner",  # output alone: write_verilog assigns it
        "n_named": "clk",  # input already carrying its own name
        "n_short": "s1",  # two input ports on one net stay unprovable
    }
    ports = [
        ("in_i[0]", "INPUT", "n_alias"),
        ("z_o[0]", "OUTPUT", "n_alias"),
        ("pad", "INOUT", "n_inout"),
        ("y", "OUTPUT", "n_output"),
        ("clk", "INPUT", "n_named"),
        ("unused", "INPUT", "NULL"),
        ("s1", "INPUT", "n_short"),
        ("s2", "INPUT", "n_short"),
    ]
    script = [_FAKE_ODB]
    for net_id, name in nets.items():
        script.append(f"set net_names({net_id}) {_tcl_word(name)}")
        script.append(f"interp alias {{}} {net_id} {{}} net {net_id}")
    for index, (name, direction, net_id) in enumerate(ports):
        script.append(
            f"interp alias {{}} t{index} {{}} bterm {_tcl_word(name)} "
            f"{direction} {net_id}"
        )
    script.append(f"set bterms {{{' '.join(f't{i}' for i in range(len(ports)))}}}")
    script += link_design_lines("top.v", "top")[2:]
    script += [f'puts "{net_id}=$net_names({net_id})"' for net_id in nets]
    path = tmp_path / "rename.tcl"
    path.write_text("\n".join(script) + "\n")

    run = subprocess.run(
        ["tclsh", str(path)], capture_output=True, text=True, timeout=60
    )

    assert run.returncode == 0, run.stderr
    assert dict(line.split("=", 1) for line in run.stdout.splitlines()) == {
        "n_alias": "in_i[0]",
        "n_inout": "pad",
        "n_output": "inner",
        "n_named": "clk",
        "n_short": "s2",
    }


_requires_openroad = pytest.mark.skipif(
    not shutil.which("openroad") or os.environ.get("KLT_SKIP_OPENROAD_TESTS") == "1",
    reason="requires OpenROAD",
)

_PASS = """module pass_mod(input [1:0] p_i, output [1:0] q_o);
assign q_o = p_i; endmodule"""
_SINK = """module sink_mod(input [1:0] d_i, output [1:0] y_o);
INV u0(.A(d_i[0]), .Y(y_o[0])); INV u1(.A(d_i[1]), .Y(y_o[1])); endmodule"""
_HIERARCHY = f"""{_PASS}
{_SINK}
module top(input [1:0] in_i, output [1:0] y_o, output [1:0] z_o);
wire [1:0] bus;
pass_mod u_pass(.p_i(in_i), .q_o(bus));
sink_mod u_sink(.d_i(bus), .y_o(y_o));
assign z_o = bus;
endmodule
"""
# Each output bit and inverter input must still be on its input port's net.
_INSPECT = r"""
set block [ord::get_db_block]
foreach k {0 1} {
  set want [[[$block findBTerm "in_i\[$k\]"] getNet] getName]
  set load [[[$block findInst "u_sink\\/u$k"] findITerm A] getNet]
  set out [[$block findBTerm "z_o\[$k\]"] getNet]
  if {$load eq "NULL" || [$load getName] ne $want} { puts "UNDRIVEN $k" }
  if {$out eq "NULL" || [$out getName] ne $want} { puts "OPEN_OUTPUT $k" }
}
"""


def _openroad(tmp_path, lines):
    script = tmp_path / "run.tcl"
    script.write_text(
        "\n".join(["read_lef cells.lef", "read_liberty cells.lib", *lines]) + "\n"
    )
    run = subprocess.run(
        ["openroad", "-no_init", "-exit", str(script)],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert run.returncode == 0, run.stdout + run.stderr
    return run.stdout


def _export(tmp_path, netlist, link=None) -> tuple[Path, Path, str]:
    (tmp_path / "cells.lib").write_text(_LIBERTY)
    (tmp_path / "cells.lef").write_text(_LEF)
    (tmp_path / "top.v").write_text(netlist)
    link = link or link_design_lines("top.v", "top")
    log = _openroad(tmp_path, [*link, "write_def out.def", "write_verilog out.v"])
    return tmp_path / "out.def", tmp_path / "out.v", log


@_requires_openroad
def test_openroad_exports_hierarchical_input_feedthrough(tmp_path):
    deffile, verilog, _ = _export(tmp_path, _HIERARCHY)

    audit_verilog_port_bindings(
        str(deffile), str(verilog), "top", [str(tmp_path / "cells.lef")]
    )
    # A fresh database reading only the exported Verilog agrees with the DEF.
    result = _openroad(
        tmp_path, ["read_verilog out.v", "link_design top", _INSPECT.strip()]
    )
    assert "UNDRIVEN" not in result and "OPEN_OUTPUT" not in result


@_requires_openroad
def test_openroad_dont_touch_net_is_found_by_its_linked_name(tmp_path):
    # ``dont_touch`` splices its lookup in right after ``link_design``, so the
    # netlist's ``bus[0]`` still resolves and the flag follows the rename.
    link = DontTouch(requested=True, nets=("bus[0]",)).stage_lines(
        "floorplan", link_design_lines("top.v", "top")
    )
    flag = "[[[ord::get_db_block] findNet {in_i[0]}] isDoNotTouch]"
    deffile, verilog, log = _export(
        tmp_path, _HIERARCHY, [*link, f'puts "PROTECTED {flag}"']
    )

    assert "PROTECTED 1" in log
    audit_verilog_port_bindings(
        str(deffile), str(verilog), "top", [str(tmp_path / "cells.lef")]
    )


@_requires_openroad
def test_openroad_shorted_inputs_stay_refused(tmp_path):
    netlist = (
        "module pass_bit(input i, output o); assign o = i; endmodule\n"
        "module top(input a, input b, output y); wire w;\n"
        "pass_bit u0(.i(a), .o(w)); pass_bit u1(.i(b), .o(w));\n"
        "INV u2(.A(w), .Y(y)); endmodule\n"
    )
    deffile, verilog, _ = _export(tmp_path, netlist)

    with pytest.raises(PlaceAndRouteError, match="cannot verify DEF port-to-net"):
        audit_verilog_port_bindings(
            str(deffile), str(verilog), "top", [str(tmp_path / "cells.lef")]
        )
