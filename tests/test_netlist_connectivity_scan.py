"""The open-input scan of a structural netlist (issue #11674): an instance
input pin no connection names, and a net cells read and nothing drives, as
`klt synthesize` and `klt place-and-route` both report them.

The scan reads the written netlist because that is the one place both
shapes are visible: Yosys elaborates an omitted input port as a constant
``x`` driver, so its own ``check -assert`` passes and ``synth``'s log stays
silent, and OpenROAD links the pin unconnected and routes every other net.
The netlists below are the shapes `write_verilog` and a hand edit produce;
`tests/test_synthesize_open_inputs.py` and
`tests/test_place_and_route_open_inputs.py` run the real flows over them.
"""

from __future__ import annotations

import pytest

from klayout_tools.netlist_connectivity_scan import (
    CellPins,
    describe_finding,
    scan_open_inputs,
)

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


#: The issue's reproducer: `leaf` two levels down, its `b` never mentioned.
_OMITTED_PORT = """\
module leaf(a, b, y);
  input a;
  wire a;
  input b;
  wire b;
  output y;
  wire y;
  nand2 _0_ (
    .A1(a),
    .A2(b),
    .ZN(y)
  );
endmodule

module mid(a, b, y);
  input a;
  wire a;
  input b;
  wire b;
  output y;
  wire y;
  leaf u_leaf (
    .a(a),
    .y(y)
  );
endmodule

module top(a, b, c, y, z);
  input a;
  wire a;
  input b;
  wire b;
  input c;
  wire c;
  output y;
  wire y;
  output z;
  wire z;
  nand2 _1_ (
    .A1(y),
    .A2(c),
    .ZN(z)
  );
  mid u_mid (
    .a(a),
    .b(b),
    .y(y)
  );
endmodule
"""

_CONNECTED_PORT = _OMITTED_PORT.replace(
    "  leaf u_leaf (\n    .a(a),\n    .y(y)\n  );",
    "  leaf u_leaf (.a(a), .b(b), .y(y));",
)


def test_omitted_instance_input_is_found_through_hierarchy_with_line():
    """The issue's first acceptance criterion: the top omits nothing, `mid`
    omits `leaf`'s `b`, and the finding names `mid`, `u_leaf`, `leaf` and
    `b` at the instance's own line."""
    scan = _scan(_OMITTED_PORT)

    assert _kinds(scan) == ([("mid", "u_leaf", "b")], [], [])
    finding = scan["open_input_pins"][0]
    assert finding["cell"] == "leaf"
    assert finding["line"] == 22
    assert describe_finding(finding) == (
        "module 'mid', instance 'u_leaf' ('leaf'), port 'b' (line 22)"
    )


def test_connected_instance_input_is_silent():
    """The same request with the port connected: every list empty."""
    assert _kinds(_scan(_CONNECTED_PORT)) == ([], [], [])


def test_empty_connection_is_open():
    """`.b()` names the port and connects nothing: the same finding."""
    text = _OMITTED_PORT.replace(".a(a),\n    .y(y)", ".a(a),\n    .b(),\n    .y(y)")

    assert _kinds(_scan(text)) == ([("mid", "u_leaf", "b")], [], [])


def test_library_cell_input_omitted_in_rtl_is_found():
    """A cell instantiated in the RTL itself with one input missing is
    found from its Liberty/LEF pin directions."""
    text = """\
module top(a, y);
  input a;
  wire a;
  output y;
  wire y;
  nand2 u_nand (
    .A1(a),
    .ZN(y)
  );
endmodule
"""

    assert _kinds(_scan(text)) == ([("top", "u_nand", "A2")], [], [])


def test_constant_connection_is_not_open():
    """`.A2(1'b0)` is a tie, not an open pin."""
    text = _OMITTED_PORT.replace(
        "    .a(a),\n    .y(y)", "    .a(a),\n    .b(1'b0),\n    .y(y)"
    )

    assert _kinds(_scan(text)) == ([], [], [])


def test_unconnected_output_is_never_a_finding():
    text = _OMITTED_PORT.replace(
        "  output y;\n  wire y;\n  nand2 _0_ (",
        "  output y;\n  wire y;\n  output spare;\n  wire spare;\n  nand2 _0_ (",
    )

    assert _kinds(_scan(text)) == ([("mid", "u_leaf", "b")], [], [])


def test_unconnected_inout_is_never_a_finding():
    pins = {
        "pad": CellPins(inputs={"i"}, outputs={"o"}),
        "nand2": _NAND2,
    }
    text = """\
module top(a, y, io);
  input a;
  output y;
  inout io;
  pad u_pad (.i(a), .o(y));
  nand2 g (.A1(y), .A2(a), .ZN(y));
endmodule
"""
    scan = scan_open_inputs(text, pin_directions=pins, top="top")

    assert _kinds(scan) == ([], [], [])


def test_inout_pin_connection_leaves_its_net_alone():
    """A pin the cell declares neither input nor output is a connection
    whose role is unknown: its net may be driven, so it is never reported
    undriven."""
    pins = {"nand2": CellPins(inputs={"A1"}, outputs={"ZN"}), "inv": _INV}
    text = """\
module top(y);
  output y;
  wire io;
  nand2 g (.A1(io), .A2(io), .ZN(y));
endmodule
"""
    scan = scan_open_inputs(text, pin_directions=pins, top="top")

    assert scan["undriven_nets"] == []


def test_undriven_net_in_the_flat_escaped_form_is_found_with_its_name():
    """The issue's filed netlist shape: `wire \\inst/port ;` declared and
    read by cells, driven by nothing. Reported by net name."""
    text = """\
module top(a, y);
  input a;
  wire a;
  output y;
  wire y;
  wire \\inst/port ;
  nand2 u1 (.A1(a), .A2(\\inst/port ), .ZN(n1));
  nand2 u2 (.A1(\\inst/port ), .A2(a), .ZN(n2));
  nand2 u3 (.A1(n1), .A2(n2), .ZN(y));
endmodule
"""
    scan = _scan(text)

    assert _kinds(scan) == ([], [("top", "inst/port", [])], [])
    assert scan["undriven_nets"][0]["line"] == 7
    assert describe_finding(scan["undriven_nets"][0]) == (
        "module 'top', net 'inst/port' (line 7)"
    )


def test_undeclared_net_read_by_a_cell_is_found():
    text = """\
module top(a, y);
  input a;
  output y;
  inv u1 (.O(n1), .I(a));
  nand2 u2 (.A1(n1), .A2(floating), .ZN(y));
endmodule
"""

    assert _kinds(_scan(text)) == ([], [("top", "floating", [])], [])


def test_module_inputs_assigns_and_supply_nets_are_drivers():
    """An input port, an `assign`, a cell output, a `supply0` and a net
    initializer each drive; none of their nets is a finding."""
    text = """\
module top(a, y, z);
  input a;
  wire a;
  output y, z;
  supply0 gnd;
  supply1 vdd;
  wire w = a;
  wire n;
  assign y = w;
  inv i (.I(a), .O(n));
  assign z = n & vdd;
  nand2 g (.A1({y, z}), .A2(gnd), .ZN(z));
endmodule
"""

    assert _kinds(_scan(text)) == ([], [], [])


def test_output_port_read_but_never_driven_is_undriven():
    text = """\
module top(a, y, z);
  input a;
  output y, z;
  wire y;
  assign z = y ^ a;
endmodule
"""

    assert _kinds(_scan(text)) == ([], [("top", "y", [])], [])


def test_bus_is_followed_bit_by_bit():
    """A bus read as a whole with one bit undriven names the bit; a bit
    read that is driven is silent; a part-select drives exactly its bits."""
    driven = """\
module top(a, y);
  input [3:0] a;
  output y;
  wire [3:0] w;
  assign w[3:2] = a[3:2];
  nand2 u (.A1(w[2]), .A2(a[0]), .ZN(y));
endmodule
"""
    missing_bit = driven.replace(".A2(a[0])", ".A2(w[0])")
    whole_read = driven.replace(".A1(w[2]), .A2(a[0])", ".A1(w[2]), .A2(w)")

    assert _kinds(_scan(driven)) == ([], [], [])
    assert _kinds(_scan(missing_bit)) == ([], [("top", "w", [0])], [])
    assert _kinds(_scan(whole_read)) == ([], [("top", "w", [0, 1])], [])
    assert describe_finding(_scan(whole_read)["undriven_nets"][0]) == (
        "module 'top', net 'w' (bits 0, 1; line 6)"
    )


def test_unknown_cell_is_unchecked_and_its_nets_untouched():
    """With no pin directions for a cell, neither its pins nor the nets it
    touches can be judged: the cell is named, the nets left alone."""
    text = """\
module top(a, y);
  input a;
  output y;
  mystery u (.X(a), .Y(y));
  nand2 g (.A1(y), .A2(f), .ZN(y));
endmodule
"""

    assert _kinds(_scan(text)) == ([], [("top", "f", [])], ["mystery"])


@pytest.mark.parametrize(
    "body",
    [
        "wire [1:0] x; wire unused_x; assign x[0] = a; assign unused_x = x[1];",
        "wire g; wire d1 = g; wire d2; assign d2 = d1;",
        "wire g, p, q; assign p = q & g; assign q = p;",
        "wire [31:0] bar_ext; assign bar_ext[31:9] = {23{bar_ext[8]}};",
        "wire [31:0] stored_d, live; wire [1:0] addr; "
        "assign stored_d = {live[31:2], addr[1:0]};",
    ],
)
def test_assigns_and_initializers_with_no_live_load_are_silent(body):
    assert _kinds(
        _scan(f"module top(input a, output y); {body} assign y = a; endmodule")
    ) == ([], [], [])


@pytest.mark.parametrize(
    "sink",
    ["inv u (.I(q), .O(y));", "assign y = q;", "assign io = q;"],
)
def test_only_live_reads_in_a_chain_or_cycle_count(sink):
    text = f"""\
module top(output y, inout io);
  wire [3:0] source;
  wire dead = source[1];
  wire p, q;
  assign p = q | source[1];
  assign q = p;
  {sink}
endmodule
"""
    assert _scan(text)["undriven_nets"] == [
        {
            "kind": "undriven_net",
            "module": "top",
            "net": "source",
            "bits": [1],
            "line": 5,
        }
    ]


def test_reading_a_different_bit_does_not_make_a_self_extension_live():
    text = """\
module top(input a, output y);
  wire [31:0] bar_ext;
  assign bar_ext[0] = a;
  assign bar_ext[31:9] = {23{bar_ext[8]}};
  assign y = bar_ext[0];
endmodule
"""
    assert _kinds(_scan(text)) == ([], [], [])
    assert _kinds(_scan(text.replace("y = bar_ext[0]", "y = bar_ext[31]"))) == (
        [],
        [("top", "bar_ext", [8])],
        [],
    )


def test_selected_bit_through_whole_bus_and_concatenation_aliases():
    text = """\
module top(output y);
  wire [0:7] alias_bus = packed_bus;
  wire [7:0] packed_bus;
  wire [3:0] source;
  assign packed_bus = {2{1'b0, source[1:0], source[3]}};
  assign y = alias_bus[5];
endmodule
"""
    assert _kinds(_scan(text)) == ([], [("top", "source", [1])], [])


def test_unknown_pin_roles_keep_their_aliases_live():
    text = """\
module top();
  wire g, alias1, alias2;
  assign alias1 = g, alias2 = g;
  mystery u (.P(alias1));
  inv v (.I(1'b0), .O(), .EXTRA(alias2));
endmodule
"""
    assert _kinds(_scan(text)) == ([], [("top", "g", [])], ["mystery"])


def test_only_modules_under_the_top_are_scanned():
    text = """\
module top(a, y);
  input a;
  output y;
  leaf u (.a(a), .y(y));
endmodule
module leaf(input a, b, output y);
  nand2 n (.A1(a), .A2(b), .ZN(y));
endmodule
module other(a, y);
  input a;
  output y;
  leaf v (.a(a), .y(y));
  nand2 g (.A1(y), .A2(f), .ZN(y));
endmodule
"""

    assert _kinds(_scan(text, top="top")) == ([("top", "u", "b")], [], [])
    assert _kinds(_scan(text, top="other")) == (
        [("other", "v", "b")],
        [("other", "f", [])],
        [],
    )
    assert _kinds(_scan(text, top=None)) == (
        [("other", "v", "b"), ("top", "u", "b")],
        [("other", "f", [])],
        [],
    )


def test_unreadable_text_yields_empty_lists_and_never_raises():
    assert _scan("// fake mapped netlist\n") == {
        "open_input_pins": [],
        "undriven_nets": [],
        "unchecked_cells": [],
        "undriven_outputs": [],
    }
    assert _scan("module top( ; wire [ ; endmodule") == {
        "open_input_pins": [],
        "undriven_nets": [],
        "unchecked_cells": [],
        "undriven_outputs": [],
    }


def test_findings_are_sorted_and_deterministic():
    text = """\
module top(a, y, z);
  input a;
  output y, z;
  nand2 u2 (.A1(y), .ZN(f));
  nand2 u1 (.A1(a), .ZN(y));
  nand2 u3 (.A1(z), .A2(g), .ZN(z));
endmodule
"""
    scan = _scan(text)

    assert [f["instance"] for f in scan["open_input_pins"]] == ["u1", "u2"]
    assert [f["net"] for f in scan["undriven_nets"]] == ["g"]
    assert scan == _scan(text)
