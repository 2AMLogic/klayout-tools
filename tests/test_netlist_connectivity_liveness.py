"""Wiring the open-input scan's liveness walk must read correctly
(issue #11884): constant scopes, typed ports, gate terminal roles and formal
port widths. Neighbouring syntax cases are in
`tests/test_netlist_connectivity_syntax.py`.
"""

from __future__ import annotations

import pytest

from klayout_tools.netlist_connectivity_scan import CellPins, scan_open_inputs


def _scan(text):
    return scan_open_inputs(text, pin_directions={}, top="top")


def _kinds(scan):
    return (
        [(f["module"], f["instance"], f["port"]) for f in scan["open_input_pins"]],
        [(f["module"], f["net"], f["bits"]) for f in scan["undriven_nets"]],
        scan["unchecked_cells"],
    )


@pytest.mark.parametrize(
    "body",
    [
        # A string occupies eight bit slots below the net beside it.
        'wire [8:0] bus = {floating, "A"}; assign y = bus[8];',
        # A constant local to a block or loop does not hide the module net.
        "if (1) begin : g localparam floating = 1; end assign y = floating;",
        "if (1) begin : g parameter floating = 1; end assign y = floating;",
        "for (genvar floating=0; floating<1; floating=floating+1) begin : g end "
        "assign y = floating;",
        # A block-local net hides a module constant of the same name.
        "if (1) begin : g localparam k = 0; end "
        "if (1) begin : h wire floating; assign y = floating; end",
        # A switch control is a load; its other terminals are left alone.
        "tranif1 sw(a, b, floating); assign y = floating;",
        "tranif1 sw(a, b, floating);",
    ],
)
def test_wiring_around_a_live_undriven_net_does_not_hide_it(body):
    text = f"""\
module top(inout a, b, output y);
  wire floating;
  {body}
endmodule
"""
    assert [f["net"] for f in _scan(text)["undriven_nets"]] == ["floating"]


def test_a_nested_net_hides_an_outer_constant():
    text = """\
module top(output y);
  localparam floating = 0;
  if (1) begin : g
    wire floating;
    assign y = floating;
  end
endmodule
"""
    assert _kinds(_scan(text)) == ([], [("top", "floating", [])], [])


@pytest.mark.parametrize(
    "body",
    [
        "for (genvar i=0; i<2; i=i+1) for (genvar j=0; j<2; j=j+1) "
        "assign y[i*2+j] = a[i*2+j];",
        "for (genvar i=0; i<4; i=i+1) "
        "if (i==0) begin : p assign y[i] = a[i]; end "
        "else begin : q assign y[i] = a[i]; end",
    ],
)
def test_an_inline_genvar_covers_its_whole_loop(body):
    text = f"module top(input [3:0] a, output [3:0] y);\n  {body}\nendmodule\n"

    assert _kinds(_scan(text)) == ([], [], [])


@pytest.mark.parametrize(
    "ports",
    [
        "(output int y);",
        "(output byte y);",
        "(output uwire [1:0] y);",
        "(output shortint other, y);",
        "(output word_t y);",
        "(y); output int y;",
        "(y); output word_t y;",
    ],
)
def test_a_typed_port_keeps_its_name_and_width(ports):
    text = f"""\
module top{ports}
  wire floating;
  assign y = {{floating, 1'b0}};
endmodule
"""
    assert _kinds(_scan(text)) == ([], [("top", "floating", [])], [])


def test_a_type_keyword_may_name_a_verilog_2005_net():
    text = """\
module top(int, y);
  input int;
  output y;
  wire byte;
  assign byte = int;
  assign y = byte;
endmodule
"""
    assert _kinds(_scan(text)) == ([], [], [])


@pytest.mark.parametrize("gate", ["buf", "not"])
def test_every_terminal_but_the_last_of_a_fan_out_gate_is_driven(gate):
    text = f"""\
module top(input a, output y, z);
  {gate} g(y, z, a);
endmodule
"""
    assert _kinds(_scan(text)) == ([], [], [])
    floating_input = text.replace("(y, z, a)", "(y, a, z)")
    assert _kinds(_scan(floating_input)) == ([], [("top", "z", [])], [])


@pytest.mark.parametrize(
    "load",
    [
        "assign y = bus[1'b0];",
        "assign y = bus[32'sd0];",
        "assign y = bus[1'h0 +: 1];",
        "sink u(.i(bus), .o(y));",
        "sink u(bus, y);",
        "sink u(.i({floating, a}), .o(y));",
    ],
)
def test_a_load_of_bit_zero_leaves_the_upper_bit_dead(load):
    text = f"""\
module sink(input i, output o);
  assign o = i;
endmodule
module top(input a, output y);
  wire floating;
  wire [1:0] bus = {{floating, a}};
  {load}
endmodule
"""
    assert _kinds(_scan(text)) == ([], [], [])


@pytest.mark.parametrize(
    "sink, load",
    [
        ("input [1:0] i", "sink u(.i(bus), .o(y));"),
        ("input int i", "sink u(.i(bus), .o(y));"),
        ("input word_t i", "sink u(.i(bus), .o(y));"),
        ("input [W-1:0] i", "sink u(.i(bus), .o(y));"),
        ("input i", "sink u[1:0](.i(bus), .o(y));"),
        ("input i", "sink u(.i(bus[a]), .o(y));"),
    ],
)
def test_a_formal_not_known_to_be_narrow_loads_the_whole_actual(sink, load):
    text = f"""\
module sink({sink}, output o);
endmodule
module top(input a, output y);
  wire floating;
  wire [1:0] bus = {{floating, a}};
  {load}
endmodule
"""
    assert [f["net"] for f in _scan(text)["undriven_nets"]] == ["floating"]


_LEAF = "module leaf(inout io, output o); assign o = 1'b0; endmodule\n"
_ALIASED = """\
module top(inout b, output y);
  wire floating;
  wire a = floating;
  {body}
endmodule
"""


@pytest.mark.parametrize(
    "body",
    [
        "leaf u0(.io(a), .o(y));",
        "leaf u0(a, y);",
        "wire io = a; leaf u0(.*);",
        "UNKNOWN u0(.A(a), .Z(y));",
        "UNKNOWN u0(a, y);",
        "UNKNOWN u0(.*);",
        "tran u0(a, b);",
        "tran (a, b);",
        "tranif1 u0(a, b, 1'b1);",
        "pullup (a);",
        "alias b = a;",
        "my_udp (y, a);",
        "my_udp #5 (y, a);",
        "my_udp #(1, 2) (y, a);",
        "my_udp (y, 1'b0), (b, a);",
        "my_udp (strong0, weak1) (y, a);",
    ],
)
def test_an_alias_into_an_unmodelled_connection_stays_live(body):
    scan = _scan(_LEAF + _ALIASED.format(body=body))

    assert [(f["net"], f["line"]) for f in scan["undriven_nets"]] == [("floating", 4)]
    assert set(scan["unchecked_cells"]) <= {"UNKNOWN"}


@pytest.mark.parametrize(
    "body",
    [
        "UNKNOWN u0(.Z(y));",
        "tran u0(b, y);",
        "my_udp (y, b);",
        # Neither statement lists the alias.
        "for (i=0; i<(2); i=i+1) begin : g end",
        '$info("elaborated");',
    ],
)
def test_an_unused_alias_beside_an_unmodelled_connection_stays_dead(body):
    scan = _scan(_ALIASED.format(body=body))

    assert scan["undriven_nets"] == []


@pytest.mark.parametrize(
    "connection, expected",
    [
        # An alias used as an index feeds the connection.
        ("wire sel = floating; UNKNOWN u0(.A(d[sel]));", ["floating"]),
        # A net only on the connection is not itself a reportable read.
        ("wire sel; UNKNOWN u0(.A(d[sel]));", []),
        ("UNKNOWN u0(.A(floating));", []),
    ],
)
def test_an_unmodelled_connection_is_not_itself_a_finding(connection, expected):
    text = f"""\
module top();
  wire floating;
  wire [1:0] d = 2'b0;
  {connection}
endmodule
"""
    assert [f["net"] for f in _scan(text)["undriven_nets"]] == expected


def test_a_known_cell_pin_of_unknown_role_keeps_its_alias_live():
    pins = {"PAD": CellPins(frozenset({"A"}), frozenset({"Y"}))}
    text = _ALIASED.format(body="PAD u0(.A(1'b0), .Y(y), .IO(a));")

    scan = scan_open_inputs(text, pin_directions=pins, top="top")

    assert [f["net"] for f in scan["undriven_nets"]] == ["floating"]
