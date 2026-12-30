"""The less common structural syntax the open-input scan steps over or
follows (issue #11674): ANSI headers, positional and ``.*`` connections,
part-selects, parameter blocks, ``specify`` blocks, generate scaffolding,
gate primitives and behavioural code -- none of which may produce a
finding, and none of which may hide one. The scan itself is
:mod:`klayout_tools.netlist_connectivity_scan`; the findings are
`tests/test_netlist_connectivity_scan.py`.
"""

from __future__ import annotations

import pytest

from klayout_tools.netlist_connectivity_scan import CellPins, scan_open_inputs

_NAND2 = CellPins(inputs={"A1", "A2"}, outputs={"ZN"})
_DFXTP = CellPins(inputs={"CLK", "D"}, outputs={"Q", "Q_N"})
#: The one cell with a declared pin order, as a Verilog module has: the only
#: kind a positional connection can bind against.
_INV = CellPins(inputs={"I"}, outputs={"O"}, order=("O", "I"))
_PINS = {"nand2": _NAND2, "dfxtp": _DFXTP, "inv": _INV}


def _scan(text, pins=None, top="top"):
    return scan_open_inputs(
        text, pin_directions=_PINS if pins is None else pins, top=top
    )


def _kinds(scan):
    return (
        [(f["module"], f["instance"], f["port"]) for f in scan["open_input_pins"]],
        [(f["module"], f["net"], f["bits"]) for f in scan["undriven_nets"]],
        scan["unchecked_cells"],
    )


def test_ansi_header_positional_and_wildcard_connections():
    """An ANSI port list declares directions and order; a positional
    connection binds against that order; `.*` connects the ports not
    named, and never overrides a named one."""
    text = """\
module leaf(input a, b, output y);
  nand2 n (.A1(a), .A2(b), .ZN(y));
endmodule
module top(input a, input [1:0] c, output y, output z, output s);
  leaf u1 (a, c[0], y);
  leaf u2 (.a(a), .b(c[1]), .*);
  assign z = y & a;
  assign s = z;
endmodule
"""
    missing_bit = text.replace("leaf u1 (a, c[0], y);", "leaf u1 (a, , y);")

    assert _kinds(_scan(text)) == ([], [], [])
    assert _kinds(_scan(missing_bit)) == ([("top", "u1", "b")], [], [])


def test_part_selects_parameters_and_bus_bit_connections():
    """``+:``/``-:`` part-selects are expanded, an instance parameter block
    is skipped, a parameterised range is followed as a whole net, and a
    connection to one bit of a bus pin (``.D[0](...)``) leaves the pin
    connected."""
    pins = {"nand2": _NAND2, "ram": CellPins(inputs={"CLK", "D"}, outputs={"Q"})}
    text = """\
module top(clk, a, q, y);
  input clk;
  input [3:0] a;
  output [3:0] q;
  output y;
  parameter W = 4;
  wire [W-1:0] w;
  ram #(.W(4)) u_ram (.CLK(clk), .D(a), .Q(q));
  assign w[0+:2] = q[1-:2];
  assign w[3:2] = a[3:2];
  nand2 g (.A1(w[2+:2]), .A2(w[0]), .ZN(y));
  ram v (.CLK(clk), .D[0](a[0]), .D[1](a[1]), .D[2](a[2]), .D[3](a[3]), .Q());
endmodule
"""
    partial = text.replace("  assign w[3:2] = a[3:2];\n", "")

    assert _kinds(scan_open_inputs(text, pin_directions=pins, top="top")) == (
        [],
        [],
        [],
    )
    assert _kinds(scan_open_inputs(partial, pin_directions=pins, top="top")) == (
        [],
        [("top", "w", [2, 3])],
        [],
    )


def test_specify_block_drive_strength_and_net_delay_are_stepped_over():
    text = """\
module top(a, y);
  input a;
  output y;
  specify
    (a => y) = (1, 1);
  endspecify
  wire (strong0, strong1) n = a;
  wire #1.5 delayed = n;
  assign (strong0, strong1) y = ~delayed;
endmodule
"""

    assert _kinds(_scan(text)) == ([], [], [])


def test_generate_blocks_attributes_and_parameters_are_stepped_over():
    text = """\
module top(a, y);
  input a;
  output y;
  parameter W = 2;
  localparam X = 1;
  generate if (W > 1) begin : g
    (* keep = 1 *) inv i0 (.I(a), .O(w));
  end else begin : h
    inv i1 (.I(a), .O(w));
  end endgenerate
  for (i = 0; i < 2; i = i + 1) begin : f
    inv i2 (.I(w), .O(y));
  end
endmodule
"""

    assert _kinds(_scan(text)) == ([], [], [])


def test_behavioural_module_keeps_pin_findings_and_skips_nets():
    """A process drives nets this scan cannot see, so a module with one
    reports no undriven net -- while its instances' pins are still
    checked."""
    text = """\
module top(a, b, y, z);
  input a, b;
  output reg y;
  output z;
  always @*
    if (a) y = b;
  nand2 u (.A1(y), .ZN(z));
endmodule
"""

    assert _kinds(_scan(text)) == ([("top", "u", "A2")], [], [])


def test_gate_primitives_are_modelled_and_switches_are_left_alone():
    text = """\
module top(a, b, y, z, t);
  input a, b;
  output y, z, t;
  wire n;
  and g1 (n, a, b);
  not g2 (y, n);
  tran tr (z, a);
  buf bf (t, z);
endmodule
"""

    assert _kinds(_scan(text)) == ([], [], [])


@pytest.mark.parametrize(
    "primitive",
    [
        "not (y, alias_bit);",
        "not u0(y, alias_bit);",
        "not #1 (y, alias_bit);",
        "not #(1, 2) u0(y, alias_bit);",
        "not (strong1, pull0) u0(y, alias_bit);",
        "not u0[1:0] (y, alias_bit);",
        "not u0(y, a), u1(z, alias_bit);",
        "not (y, a), (z, alias_bit);",
        "and (y, a, a, a, a, a, a, a, a, alias_bit);",
        "nmos (y, alias_bit, a);",
        "cmos c0(y, a, alias_bit, a);",
        "tranif1 (y, z, alias_bit);",
    ],
)
def test_every_primitive_spelling_loads_its_inputs(primitive):
    text = f"""\
module top(input a, output y, output z);
  wire floating;
  wire alias_bit = floating;
  {primitive}
endmodule
"""
    scan = _scan(text)

    assert [(f["net"], f["line"]) for f in scan["undriven_nets"]] == [("floating", 3)]
    assert scan["open_input_pins"] == []
    assert scan["unchecked_cells"] == []


@pytest.mark.parametrize(
    "ports",
    [
        "(* keep = 1 *) output y",
        "input a, (* keep, depth = 2*4 *) (* top *) output y",
    ],
)
def test_an_attribute_before_a_port_keeps_its_direction(ports):
    text = f"""\
module top({ports});
  wire floating;
  assign y = floating;
endmodule
"""

    assert _kinds(_scan(text)) == ([], [("top", "floating", [])], [])


def test_the_event_wildcard_is_not_an_attribute():
    text = """\
module top(input a, output reg y, output z);
  always @(*) begin y = a; end
  nand2 u (.A1(a), .ZN(z));
endmodule
"""

    assert _kinds(_scan(text)) == ([("top", "u", "A2")], [], [])


@pytest.mark.parametrize(
    "declaration, header",
    [("genvar i, j;", "i=0"), ("", "genvar i=0")],
)
@pytest.mark.parametrize("source", ["a[i]", "i[0] ? a[i] : 1'b0"])
def test_a_genvar_is_a_constant_not_an_undriven_net(declaration, header, source):
    text = f"""\
module top(input [3:0] a, output [3:0] y);
  {declaration}
  generate for ({header}; i<4; i=i+1) begin : g
    assign y[i] = {source};
  end endgenerate
endmodule
"""

    assert _kinds(_scan(text)) == ([], [], [])


@pytest.mark.parametrize(
    "literal",
    [
        "8'b 00111111",
        "8 'b00111111",
        "8 'sb\n 1",
        "4'h F",
        "1'b x",
        "8'b /* c */ 1",
        "8'b // c\n 1",
        "'x",
        "'Z",
    ],
)
def test_a_literal_is_a_constant_however_it_is_spaced(literal):
    """White space or a comment between a literal's size, base and digits is
    legal Verilog, as are SystemVerilog's ``'x``/``'z``: no digit is a net,
    and an undriven net beside such a literal is still reported."""
    tied = f"""\
module top(a, y, oe);
  input a;
  output y;
  output [8:0] oe;
  wire tie, open;
  assign tie = {literal};
  assign oe = {{open, {literal}}};
  nand2 u (.A1(a), .A2(tie), .ZN(y));
endmodule
"""
    driven = tied.replace("endmodule", "  assign open = a;\nendmodule")

    assert _kinds(_scan(driven)) == ([], [], [])
    assert [f["net"] for f in _scan(tied)["undriven_nets"]] == ["open"]


def test_the_gap_before_a_literal_base_stops_at_a_comment_end():
    """A number, a comment and a later comment followed by a base are not one
    literal: the net named between them is still read."""
    text = """\
module top(output [8:0] y);
  wire open;
  assign y = {1 /* hi */, open, /* lo */ 'b0};
endmodule
"""

    assert [f["net"] for f in _scan(text)["undriven_nets"]] == ["open"]


@pytest.mark.parametrize(
    ("declaration", "assignment", "read", "expected"),
    [
        ("wire [3:0] x;", "assign w[1:0] = x;", "w[1]", [1]),
        ("wire [1:0] x;", "assign w = x;", "w[3]", []),
        ("wire signed [1:0] x;", "assign w = (x);", "w[3]", [1]),
        ("wire signed [1:0] x;", "assign w = x[1:0];", "w[3]", []),
        ("wire [0:3] x;", "assign w[1+:2] = x[1+:2];", "w[1]", [2]),
        ("wire [3:0] x;", "assign {w[0], w[3]} = x[2-:2];", "w[3]", [1]),
    ],
)
def test_live_bit_through_sized_wiring(declaration, assignment, read, expected):
    text = f"""\
module top(output y);
  {declaration}
  wire [3:0] w;
  {assignment}
  assign y = {read};
endmodule
"""
    assert _kinds(_scan(text)) == ([], [("top", "x", expected)] if expected else [], [])


def test_unresolved_target_width_retains_sources_only_for_a_live_target():
    text = """\
module top #(parameter N = 2) (input a, output y);
  wire [N-1:0] w;
  wire [1:0] x;
  assign w = x;
  assign y = a;
endmodule
"""
    assert _kinds(_scan(text)) == ([], [], [])
    assert _kinds(_scan(text.replace("y = a", "y = w[1]"))) == (
        [],
        [("top", "x", [0, 1])],
        [],
    )


def test_static_selects_on_parameterized_packed_vectors_keep_bit_alignment():
    text = """\
module top #(parameter N = 2) (input a, output y);
  wire [N-1:0] w;
  wire floating;
  assign w[1:0] = {floating, a};
  assign y = w[0];
endmodule
"""
    assert _kinds(_scan(text)) == ([], [], [])
    assert _kinds(_scan(text.replace("y = w[0]", "y = w[1]"))) == (
        [],
        [("top", "floating", [])],
        [],
    )


@pytest.mark.parametrize(
    "load",
    [
        "assign y = d[sel];",
        "assign y = d[sel +: 1];",
        "assign y = d[indices[sel]];",
        "inv u (.I(d[sel]), .O(y));",
        "inv u (y, d[sel]);",
    ],
)
def test_live_select_reads_its_index(load):
    text = f"""\
module top(input [1:0] d, indices, output y);
  wire floating;
  wire sel = floating;
  {load}
endmodule
"""
    scan = _scan(text)
    assert _kinds(scan) == ([], [("top", "floating", [])], [])
    assert scan["undriven_nets"][0]["line"] == 3


def test_unused_select_leaves_its_index_unused():
    text = """\
module top(input [1:0] d, indices);
  wire floating;
  wire sel = floating;
  wire unused = d[indices[sel]];
endmodule
"""
    assert _kinds(_scan(text)) == ([], [], [])


def test_live_select_distinguishes_escaped_names_from_numeric_indices():
    text = """\
module top(input [1:0] d, output y);
  wire floating;
  wire \\1 = floating;
  assign y = d[\\1 ];
endmodule
"""
    assert _kinds(_scan(text)) == ([], [("top", "floating", [])], [])


def test_parameter_selects_and_positional_constants_are_connected():
    text = """\
module top #(parameter OFFSET = 1) (input [1:0] d, output a, b, c);
  localparam INDEX = 0;
  inv g1 (a, d[$clog2(OFFSET) + INDEX]);
  inv g2 (b, 1'b0);
  inv g3 (c, );
endmodule
"""
    assert _kinds(_scan(text)) == ([("top", "g3", "I")], [], [])


@pytest.mark.parametrize(
    "declaration", ["wire [1:0] words [0:1];", "wire [0:1][1:0] words;"]
)
def test_live_word_select_uses_the_whole_word_dependency(declaration):
    text = f"""\
module top(output y);
  wire floating, unused;
  {declaration}
  assign words[0] = {{floating, 1'b0}};
  assign words[1] = {{unused, 1'b0}};
  assign y = words[0][1];
endmodule
"""
    assert _kinds(_scan(text)) == ([], [("top", "floating", [])], [])


def test_variable_word_select_checks_every_possible_word():
    text = """\
module top(input a, b, sel, output y);
  wire [1:0] words [0:1];
  assign words[0] = {1'b0, a};
  assign words[1] = {1'b0, b};
  assign y = words[sel][0];
endmodule
"""
    assert _kinds(_scan(text)) == ([], [], [])
    without_second_word = text.replace("assign words[1] = {1'b0, b};", "")
    assert _kinds(_scan(without_second_word)) == ([], [("top", "words", [1])], [])


@pytest.mark.parametrize(
    "ports",
    [
        "(output integer y);",
        "(output integer other, y);",
        "(y); output integer y;",
        "(y); output y; integer y;",
    ],
)
def test_integer_ports_retain_their_upper_bits(ports):
    text = f"""\
module top{ports}
  wire truncated, floating;
  assign y = {{truncated, floating, 31'b0}};
endmodule
"""
    assert _kinds(_scan(text)) == ([], [("top", "floating", [])], [])
