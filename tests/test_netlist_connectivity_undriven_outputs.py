"""The ``undriven_outputs`` list of
:func:`klayout_tools.netlist_connectivity_scan.scan_open_inputs`: output ports
nothing drives, which no reader inside the netlist can reveal (issue #11964).
"""

from __future__ import annotations

from klayout_tools.netlist_connectivity_scan import CellPins, scan_open_inputs

_PINS = {"nand2": CellPins(inputs={"A1", "A2"}, outputs={"ZN"})}


def _scan(text, pins=None, top="top"):
    return scan_open_inputs(
        text, pin_directions=_PINS if pins is None else pins, top=top
    )


def test_undriven_outputs_names_output_ports_nothing_drives():
    text = """\
module top(a, b, y, z, w, v, io);
  input a, b;
  output y, z;
  output [1:0] w;
  output [3:0] v;
  inout io;
  wire a, b, y, z, w, v, io;
  assign z = a;
  nand2 u1 (.A1(a), .A2(b), .ZN(w[0]));
endmodule
"""
    assert _scan(text)["undriven_outputs"] == [
        {
            "kind": "undriven_output",
            "module": "top",
            "port": "v",
            "bits": [0, 1, 2, 3],
            "line": 1,
        },
        {
            "kind": "undriven_output",
            "module": "top",
            "port": "w",
            "bits": [1],
            "line": 1,
        },
        {
            "kind": "undriven_output",
            "module": "top",
            "port": "y",
            "bits": [],
            "line": 1,
        },
    ]
    driven = """\
module top(a, y, w);
  input a;
  output y;
  output [1:0] w;
  wire a, y, w;
  nand2 u1 (.A1(a), .A2(a), .ZN(y));
  nand2 u2 (.A1(a), .A2(a), .ZN(w));
endmodule
"""
    assert _scan(driven)["undriven_outputs"] == []


def test_undriven_outputs_name_the_outer_bits_of_an_array_output():
    text = """\
module top(a, y);
  input a;
  output [1:0][3:0] y;
  buf u1 (y[0], a);
endmodule
"""
    assert [(f["port"], f["bits"]) for f in _scan(text)["undriven_outputs"]] == [
        ("y", [1])
    ]


def test_undriven_outputs_share_the_undriven_nets_silences():
    behavioural = """\
module top(clk, d, q);
  input clk, d;
  output q;
  reg q;
  always @(posedge clk) q <= d;
endmodule
"""
    assert _scan(behavioural)["undriven_outputs"] == []
    unknown_cell = """\
module top(a, y);
  input a;
  output y;
  mystery u1 (.A(a), .Z(y));
endmodule
"""
    scan = _scan(unknown_cell, pins={})
    assert scan["undriven_outputs"] == [] and scan["unchecked_cells"] == ["mystery"]
    hierarchical = """\
module top(a, y);
  input a;
  output y;
  leaf u1 (.a(a), .y(y));
endmodule

module leaf(a, y);
  input a;
  output y;
endmodule
"""
    assert [f["module"] for f in _scan(hierarchical)["undriven_outputs"]] == ["leaf"]
    assert _scan(hierarchical, top="leaf")["undriven_outputs"] == [
        {
            "kind": "undriven_output",
            "module": "leaf",
            "port": "y",
            "bits": [],
            "line": 7,
        }
    ]


def test_undriven_outputs_see_the_emptied_netlist_of_issue_11964():
    #: What Yosys wrote after `clean` removed every instance whose generated
    #: gate named a `Y` the Liberty cell does not have.
    emptied = """\
module fan(clk, d, a, y);
  input clk;
  wire clk;
  input d;
  wire d;
  input [63:0] a;
  wire [63:0] a;
  output [63:0] y;
  wire [63:0] y;
endmodule
"""
    scan = _scan(emptied)
    assert scan["undriven_nets"] == []  # nothing reads an output port
    assert scan["undriven_outputs"] == [
        {
            "kind": "undriven_output",
            "module": "fan",
            "port": "y",
            "bits": list(range(64)),
            "line": 1,
        }
    ]
