"""Replicated-driver fan-out control through ``klt synthesize`` (issues #4538, #10908).

A design that duplicates a high-fan-out driver to cap fan-out needs the copies
to survive the flow. Yosys's ``opt_merge`` folds identical flops unless the
*flop cell* carries ``keep``, which ``(* keep *)`` on every register copy now
reaches. ``(* keep_hierarchy *)`` on a small slice module remains the route
for any driver, combinational ones included.
"""

from __future__ import annotations

import json
import os
import re

import pytest

from klayout_tools import synthesize
from klayout_tools.synthesize_script import run_script_path
from test_synthesize import _REAL_SKY130_VARIANT
from test_synthesize_arithmetic import (
    _script_lines,
    _synth_script_path,
    requires_engine,
)

requires_fanout_engine = pytest.mark.skipif(
    _REAL_SKY130_VARIANT is None,
    reason="needs yosys and an installed sky130_fd_sc_hd liberty",
)

_SETATTR = "setattr -set keep 1 w:* a:keep %i %ci1:+[Q] c:* %i"

#: Two registers with the same `d`, each driving its own half of the loads.
_KEEP_PAIR_RTL = """
module top (input clk, input d, input [7:0] a, output [7:0] y);
  (* keep *) reg q0;
  (* keep *) reg q1;
  always @(posedge clk) begin q0 <= d; q1 <= d; end
  assign y = {a[7:4] & {4{q1}}, a[3:0] & {4{q0}}};
endmodule
"""

_KEEP_RESET_PAIR_RTL = """
module top (input clk, input rst_n, input d, input [7:0] a, output [7:0] y);
  (* keep *) reg q0;
  (* keep *) reg q1;
  always @(posedge clk or negedge rst_n) begin
    if (!rst_n) begin q0 <= 1'b0; q1 <= 1'b0; end
    else begin q0 <= d; q1 <= d; end
  end
  assign y = {a[7:4] & {4{q1}}, a[3:0] & {4{q0}}};
endmodule
"""

_ONE_KEEP_RTL = """
module top (input clk, input rst_n, input d, input [7:0] a, output [7:0] y);
  reg q0;
  (* keep *) reg q1;
  always @(posedge clk or negedge rst_n) begin
    if (!rst_n) begin q0 <= 1'b0; q1 <= 1'b0; end
    else begin q0 <= d; q1 <= d; end
  end
  assign y = {a[7:4] & {4{q1}}, a[3:0] & {4{q0}}};
endmodule
"""

_NO_KEEP_RTL = """
module top (input clk, input rst_n, input en, input [3:0] d, output [3:0] y);
  reg [3:0] reset_q;
  reg [3:0] enabled_q;
  reg [3:0] plain_q;
  always @(posedge clk or negedge rst_n)
    if (!rst_n) reset_q <= 4'd0; else reset_q <= d;
  always @(posedge clk) if (en) enabled_q <= d;
  always @(posedge clk) plain_q <= d ^ reset_q;
  assign y = (reset_q & enabled_q) | plain_q;
endmodule
"""

_KEEP_LATCH_PAIR_RTL = """
module top (input en, input d, output [1:0] y);
  (* keep *) reg l0;
  (* keep *) reg l1;
  always @* if (en) begin l0 <= d; l1 <= d; end
  assign y = {l1, l0};
endmodule
"""

#: The same replication, but each copy lives in a `keep_hierarchy` slice.
_SLICE_RTL = """
(* keep_hierarchy *)
module slice (input clk, input d, input [3:0] a, output [3:0] y);
  reg q;
  always @(posedge clk) q <= d;
  assign y = a & {4{q}};
endmodule

module top (input clk, input d, input [7:0] a, output [7:0] y);
  slice s0 (.clk(clk), .d(d), .a(a[3:0]), .y(y[3:0]));
  slice s1 (.clk(clk), .d(d), .a(a[7:4]), .y(y[7:4]));
endmodule
"""


def _synthesize(tmp_path, monkeypatch, rtl, **request_extra):
    root, variant = _REAL_SKY130_VARIANT
    monkeypatch.setenv("PDK_ROOT", root)
    monkeypatch.setenv("PDK", variant)
    (tmp_path / "top.v").write_text(rtl)
    request = {
        "sources": ["top.v"],
        "hdl_toplevel": "top",
        "pdk": {"cell_library": "sky130_fd_sc_hd"},
    }
    request.update(request_extra)
    request_path = tmp_path / "request.json"
    request_path.write_text(json.dumps(request))
    report = synthesize.run_synthesize(str(request_path))
    script = _synth_script_path(tmp_path, report, "top")
    with open(os.path.join(os.path.dirname(script), "top_synth.v")) as handle:
        return report, handle.read()


def _flop_count(netlist: str) -> int:
    """Flop instances across the whole netlist, hierarchy included."""
    return len(re.findall(r"^\s*sky130_fd_sc_hd__df\w+\s", netlist, re.MULTILINE))


def _instances(netlist: str) -> dict[str, tuple[str, dict[str, str]]]:
    """`{instance: (cell type, {port: net})}` for every cell instance."""
    pattern = r"^\s*(\w+)\s+(\w+)\s*\((.*?)\);"
    return {
        name: (kind, dict(re.findall(r"\.(\w+)\(([^)]*)\)", body)))
        for kind, name, body in re.findall(pattern, netlist, re.MULTILINE | re.DOTALL)
    }


def _driving_flops(netlist: str) -> dict[str, tuple[str, str, dict[str, str]]]:
    """`{Q net: (instance, cell type, {port: net})}` for every mapped flop."""
    return {
        ports["Q"]: (name, kind, ports)
        for name, (kind, ports) in _instances(netlist).items()
        if kind.startswith("sky130_fd_sc_hd__df")
    }


def _loads(netlist: str, net: str) -> set[str]:
    """Output nets of the gates that take `net` as an input."""
    return {
        ports["X"]
        for kind, ports in _instances(netlist).values()
        if not kind.startswith("sky130_fd_sc_hd__df")
        and ports.get("X") != net
        and net in ports.values()
    }


@requires_engine
@requires_fanout_engine
def test_keep_on_every_register_keeps_replicated_flops_distinct(tmp_path, monkeypatch):
    _, netlist = _synthesize(tmp_path, monkeypatch, _KEEP_PAIR_RTL)
    assert _flop_count(netlist) == 2
    assert set(_driving_flops(netlist)) == {"q0", "q1"}
    assert _loads(netlist, "q0") == {f"y[{bit}]" for bit in range(4)}
    assert _loads(netlist, "q1") == {f"y[{bit}]" for bit in range(4, 8)}


@requires_engine
@requires_fanout_engine
def test_keep_registers_with_async_reset_map_to_two_flops(tmp_path, monkeypatch):
    _, netlist = _synthesize(tmp_path, monkeypatch, _KEEP_RESET_PAIR_RTL)
    assert _flop_count(netlist) == 2
    flops = _driving_flops(netlist)
    assert set(flops) == {"q0", "q1"}
    assert {ports["RESET_B"] for _, _, ports in flops.values()} == {"rst_n"}
    assert _loads(netlist, "q0") == {f"y[{bit}]" for bit in range(4)}
    assert _loads(netlist, "q1") == {f"y[{bit}]" for bit in range(4, 8)}


@requires_engine
@requires_fanout_engine
def test_keep_on_one_register_of_a_pair_still_folds_to_one_flop(tmp_path, monkeypatch):
    """`keep` protects only the flop carrying it: the unmarked twin folds in."""
    _, netlist = _synthesize(tmp_path, monkeypatch, _ONE_KEEP_RTL)
    assert _flop_count(netlist) == 1
    assert re.search(r"^\s*assign q[01] = q[01];$", netlist, re.MULTILINE)


@requires_engine
@requires_fanout_engine
def test_keep_on_every_latch_keeps_replicated_latches_distinct(tmp_path, monkeypatch):
    report, netlist = _synthesize(
        tmp_path,
        monkeypatch,
        _KEEP_LATCH_PAIR_RTL,
        latch_map={
            "positive": {
                "cell": "sky130_fd_sc_hd__dlxtp_1",
                "enable": "GATE",
                "data": "D",
                "q": "Q",
            }
        },
    )
    assert report["instance_counts_by_type"]["sky130_fd_sc_hd__dlxtp_1"] == 2
    driven = {
        ports["Q"]
        for kind, ports in _instances(netlist).values()
        if kind == "sky130_fd_sc_hd__dlxtp_1"
    }
    assert driven == {"l0", "l1"}


@requires_engine
@requires_fanout_engine
def test_keep_hierarchy_slice_keeps_replicated_flops_distinct(tmp_path, monkeypatch):
    """The route for any driver: one flop per `keep_hierarchy` slice instance."""
    _, netlist = _synthesize(tmp_path, monkeypatch, _SLICE_RTL)
    assert len(re.findall(r"^\s*slice\s+\S+\s*\(", netlist, re.MULTILINE)) == 2
    assert _flop_count(netlist) == 1  # one definition, instantiated twice


@requires_engine
@requires_fanout_engine
def test_design_without_keep_maps_identically_without_the_keep_lines(
    tmp_path, monkeypatch
):
    """The `proc`/`setattr` pair is a no-op for a design with no `keep` wire:
    rerunning the emitted script minus those two lines writes the same netlist."""
    report, netlist = _synthesize(tmp_path, monkeypatch, _NO_KEEP_RTL)
    script = _synth_script_path(tmp_path, report, "top")
    run = run_script_path(script)
    directory = os.path.dirname(script)
    control_netlist = os.path.join(directory, "top_no_keep_lines.v")
    control_script = os.path.join(directory, "synth_top.no_keep_lines.ys")
    lines = []
    with open(run if os.path.isfile(run) else script) as handle:
        for line in handle.read().splitlines():
            if line in ("proc", _SETATTR):
                continue
            if line.startswith("write_verilog -noattr "):
                line = f"write_verilog -noattr {control_netlist}"
            elif line.startswith("tee -q -o ") and " stat " in line:
                line = re.sub(
                    r"^tee -q -o \S+ ", f"tee -q -o {control_netlist}.stat.json ", line
                )
            lines.append(line)
    with open(control_script, "w") as handle:
        handle.write("\n".join(lines) + "\n")
    synthesize._run_yosys(control_script)
    with open(control_netlist) as handle:
        assert handle.read() == netlist


def test_staged_script_carries_the_keep_setattr_before_its_synth(tmp_path):
    """An ABC budget splits the flow into three scripts; the first one runs
    `synth -noabc`, so it must carry the `proc`/`setattr` pair itself."""
    staged = synthesize._write_script(
        script_path=str(tmp_path / "synth.ys"),
        sources=["unit.v"],
        hdl_toplevel="unit",
        liberty_path="cells.lib",
        netlist_path="unit_net.v",
        stats_path="out.json",
        abc_timeout_s=5,
    )
    with open(staged.frontend) as handle:
        lines = handle.read().splitlines()
    setattr_index = lines.index(_SETATTR)
    assert lines[setattr_index - 1] == "proc"
    assert lines[setattr_index + 1] == "synth -noabc -top unit -encfile unit_fsm.enc"


def test_keep_setattr_ends_the_frontend_before_synth(tmp_path):
    lines = _script_lines(tmp_path)
    assert lines[3:6] == ["hierarchy -check -top top", "proc", _SETATTR]
    assert lines[6] == "synth -top top -encfile /abs/top_fsm.enc"


def test_arithmetic_techmap_precedes_the_keep_setattr(tmp_path):
    """The arithmetic substitution runs its own `proc`; the same one serves
    the `setattr`, which still ends the frontend."""
    lines = _script_lines(
        tmp_path,
        adder_sources=("/abs/adder16.v",),
        adder_techmap_path="/abs/add_techmap.v",
    )
    assert lines.count("proc") == 1
    techmap = lines.index("techmap -map /abs/add_techmap.v")
    synth = lines.index("synth -top top -encfile /abs/top_fsm.enc")
    assert techmap < lines.index(_SETATTR) < synth
