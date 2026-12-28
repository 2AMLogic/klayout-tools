"""The ``yosys-sequential`` replay tells a flattened netlist's clock inputs
from its asynchronous set, reset and load inputs (issue #10948).

The counterexample replay drives a step's clocks before the step's other
inputs, so that an edge samples the preceding step's data as the solver's
``clk2fflogic`` model does. Which inputs are clocks is read from the
netlist stage 1 wrote: ``write_verilog`` renders a flip-flop as ``always
@(posedge clk)``, adds each asynchronous control to the sensitivity list
and tests it in an ``if``, and leaves a synchronous reset or enable out of
the list altogether.

No external tool is needed.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from klayout_tools import equiv_seq_ports
from klayout_tools.equiv import EquivError


def _netlist(tmp_path: Path, text: str) -> str:
    path = tmp_path / "netlist.v"
    path.write_text(text, encoding="utf-8")
    return str(path)


#: ``write_verilog -noattr`` shapes: a posedge and a negedge clock, an
#: active-high and an active-low asynchronous reset, a synchronous reset and
#: an enable (neither in a sensitivity list), a combinational block that
#: reads a clock, a gated clock and two asynchronous controls on one
#: flip-flop. ``gate`` comes first, so the parser also has to pass over the
#: other module.
_CLOCK_NETLIST = """\
module gate(clk, clk_n, rst, rst_n, sync, en, load, set, d, q, qn, y);
  input clk;
  input clk_n;
  input rst;
  input rst_n;
  input sync;
  input en;
  input load;
  input set;
  input d;
  output q;
  output qn;
  output y;
  reg q;
  reg qn;
  always @(negedge clk_n)
    qn <= d;
  always @(posedge clk, posedge rst)
    if (rst) q <= 1'h0;
    else q <= d;
  always @(posedge clk, negedge rst_n)
    if (!rst_n) qn <= 1'h0;
    else qn <= d;
  always @(posedge clk)
    if (sync) q <= 1'h0;
    else if (en) q <= d;
  always @(posedge clk, posedge load)
    if (load) q <= d;
    else q <= d;
  always @(posedge clk, posedge set, posedge rst)
    if (set) q <= 1'h1;
    else if (rst) q <= 1'h0;
    else q <= d;
  always @(*) y = clk ? d : q;
endmodule
module gold(clk, clk_n, rst, rst_n, sync, en, load, set, d, q, qn, y);
  input clk;
  input clk_n;
  input rst;
  input rst_n;
  input sync;
  input en;
  input load;
  input set;
  input d;
  output q;
  output qn;
  output y;
  reg q;
  always @(posedge clk)
    q <= d;
endmodule
"""


def test_parse_module_clock_ports_separates_clocks_from_async_controls(tmp_path):
    """Of the inputs a sensitivity list names an edge of, the ones the same
    block tests in an ``if`` are asynchronous controls; the rest clock."""
    netlist_path = _netlist(tmp_path, _CLOCK_NETLIST)

    assert equiv_seq_ports._parse_module_clock_ports(netlist_path, "gate") == {
        "clk",
        "clk_n",
    }
    assert equiv_seq_ports._parse_module_clock_ports(netlist_path, "gold") == {"clk"}


def test_parse_module_clock_ports_reads_a_body_on_the_header_line(tmp_path):
    """An older ``write_verilog`` wrote a flip-flop's body after its
    sensitivity list, on the same line."""
    netlist_path = _netlist(
        tmp_path,
        "module gold(clk, rst, d, q);\n"
        "  input clk;\n"
        "  input rst;\n"
        "  input d;\n"
        "  output q;\n"
        "  reg q;\n"
        "  always @(posedge clk, posedge rst) if (rst) q <= 1'h0; else q <= d;\n"
        "  always @(posedge clk) q <= d;\n"
        "endmodule\n",
    )

    assert equiv_seq_ports._parse_module_clock_ports(netlist_path, "gold") == {"clk"}


def test_clock_inputs_is_the_union_over_both_sides(tmp_path):
    """A clock that only gate's registers use directly still drives gate's
    clock tree from its port, so it keeps the clock phase of the replay."""
    assert equiv_seq_ports._clock_inputs(_netlist(tmp_path, _CLOCK_NETLIST)) == {
        "clk",
        "clk_n",
    }


def test_parse_module_clock_ports_matches_escaped_identifiers(tmp_path):
    netlist_path = _netlist(
        tmp_path,
        "module gold(\\clk.x , \\rst.x , d, q);\n"
        "  input \\clk.x ;\n"
        "  input \\rst.x ;\n"
        "  input d;\n"
        "  output q;\n"
        "  reg q;\n"
        "  always @(posedge \\clk.x , posedge \\rst.x )\n"
        "    if (\\rst.x ) q <= 1'h0;\n"
        "    else q <= d;\n"
        "endmodule\n",
    )

    assert equiv_seq_ports._parse_module_clock_ports(netlist_path, "gold") == {"clk.x"}


def test_parse_module_clock_ports_reads_only_the_same_block(tmp_path):
    """An ``if`` of another block is no asynchronous control, and a net
    whose name only extends the clock's is not the clock."""
    netlist_path = _netlist(
        tmp_path,
        "module gold(clk, clk_en, d, q, y);\n"
        "  input clk;\n"
        "  input clk_en;\n"
        "  input d;\n"
        "  output q;\n"
        "  output y;\n"
        "  reg q;\n"
        "  reg y;\n"
        "  always @(posedge clk)\n"
        "    q <= d;\n"
        "  always @(posedge clk_en)\n"
        "    y <= d;\n"
        "  always @(*)\n"
        "    if (clk_en) y = d;\n"
        "    else y = clk;\n"
        "endmodule\n",
    )

    assert equiv_seq_ports._parse_module_clock_ports(netlist_path, "gold") == {
        "clk",
        "clk_en",
    }


def test_parse_module_clock_ports_ignores_a_gated_clock(tmp_path):
    """A register clocked by an internal net names no port, so the replay
    drives every input of a step together."""
    netlist_path = _netlist(
        tmp_path,
        "module gold(clk, en, d, q);\n"
        "  input clk;\n"
        "  input en;\n"
        "  input d;\n"
        "  output q;\n"
        "  reg q;\n"
        "  wire gclk;\n"
        "  assign gclk = clk & en;\n"
        "  always @(posedge gclk)\n"
        "    q <= d;\n"
        "endmodule\n",
    )

    assert equiv_seq_ports._parse_module_clock_ports(netlist_path, "gold") == set()


def test_clock_inputs_unreadable_netlist_is_empty(tmp_path):
    """The replay compiles that same netlist next and reports the failure;
    without the clocks its testbench only loses the two-phase drive."""
    missing = str(tmp_path / "missing.v")

    assert equiv_seq_ports._clock_inputs(missing) == set()
    with pytest.raises(EquivError, match="could not read generated netlist"):
        equiv_seq_ports._parse_module_clock_ports(missing, "gold")
