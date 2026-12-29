"""The pin-direction sources of the open-input scan (issue #11674): Liberty
cells and LEF macros as :class:`klayout_tools.netlist_connectivity_scan.
CellPins`, with supply pins never inputs, and the text rendering of a scan's
findings shared by `klt synthesize`'s text output and the `klt
place-and-route` rejection.
"""

from __future__ import annotations

from klayout_tools.netlist_connectivity_scan import (
    CellPins,
    cell_pins_from_lef,
    lef_pin_directions,
    liberty_pin_directions,
    scan_open_inputs,
    summarize_open_inputs,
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


def test_summarize_open_inputs_names_counts_findings_and_the_rest():
    text = """\
module top(a, y);
  input a;
  wire a;
  output y;
  wire y;
  wire \\inst/port ;
  nand2 u1 (.A1(a), .ZN(y));
  nand2 u2 (.A1(y), .A2(\\inst/port ), .ZN(y));
endmodule
"""
    scan = _scan(text)

    summary = summarize_open_inputs("top_synth.v", scan, max_items=1)

    assert summary == (
        "netlist 'top_synth.v' has 1 input pin(s) with no connection and "
        "1 net(s) that cells read and nothing drives:\n"
        "  module 'top', instance 'u1' ('nand2'), port 'A2' (line 7)\n"
        "  (+1 more)"
    )


def test_summarize_open_inputs_bounds_the_list_at_ten_by_default():
    text = (
        "module top(y);\n  output y;\n"
        + "".join(f"  nand2 u{i} (.A1(y), .ZN(y));\n" for i in range(12))
        + "endmodule\n"
    )
    summary = summarize_open_inputs("top.v", _scan(text))

    assert summary.count("\n") == 11
    assert summary.endswith("  (+2 more)")


#: A Liberty excerpt: signal pins, a `pg_pin`, a bus and a cell-less group.
_LIBERTY = """\
library (test) {
  cell ("nand2") {
    area : 1.0;
    pg_pin ("VPWR") { pg_type : "primary_power"; }
    pin ("A1") { direction : "input"; }
    pin ("A2") { direction : "input"; }
    pin ("ZN") { direction : "output"; }
  }
  cell ("ram") {
    pin ("CLK") { direction : "input"; }
    bus ("D") { bus_type : bus8; direction : "input"; }
    pin ("Q") { direction : "output"; }
    pin ("NCR") { direction : "internal"; }
  }
}
"""

#: The same two cells as a LEF header: power pins excluded, bus bits folded.
_LEF = """\
VERSION 5.8 ;
MACRO nand2
  CLASS CORE ;
  PIN A1
    DIRECTION INPUT ;
    USE SIGNAL ;
  END A1
  PIN A2
    DIRECTION INPUT ;
  END A2
  PIN ZN
    DIRECTION OUTPUT ;
  END ZN
  PIN VPWR
    DIRECTION INPUT ;
    USE POWER ;
  END VPWR
  PIN VGND
    DIRECTION INOUT ;
    USE GROUND ;
  END VGND
END nand2
MACRO ram
  CLASS CORE ;
  PIN CLK
    DIRECTION INPUT ;
  END CLK
  PIN D[0]
    DIRECTION INPUT ;
  END D[0]
  PIN D[1]
    DIRECTION INPUT ;
  END D[1]
  PIN Q
    DIRECTION OUTPUT ;
  END Q
END ram
END LIBRARY
"""


def test_liberty_pin_directions(tmp_path):
    path = tmp_path / "cells.lib"
    path.write_text(_LIBERTY)

    assert liberty_pin_directions(str(path)) == {
        "nand2": _NAND2,
        "ram": CellPins(inputs={"CLK", "D"}, outputs={"Q"}),
    }


def test_liberty_pin_directions_tolerate_an_unparseable_file(tmp_path):
    path = tmp_path / "fragment.lib"
    path.write_text('    default_operating_conditions : "tt";\n')

    assert liberty_pin_directions(str(path)) == {}
    assert liberty_pin_directions(str(tmp_path / "absent.lib")) == {}


def test_lef_pin_directions(tmp_path):
    path = tmp_path / "cells.lef"
    path.write_text(_LEF)

    assert lef_pin_directions(str(path)) == {
        "nand2": _NAND2,
        "ram": CellPins(inputs={"CLK", "D"}, outputs={"Q"}),
    }
    assert lef_pin_directions(str(tmp_path / "absent.lef")) == {}


def test_cell_pins_from_lef_leaves_a_mixed_bus_and_a_scalar_claim_alone():
    """A bus whose bits disagree, or whose base name is also a scalar pin,
    is not folded: the netlist's `.BASE(...)` is a connection of unknown
    role, never a checked input."""
    pins = [
        {"name": "A", "direction": "INPUT", "use": "SIGNAL"},
        {"name": "B[0]", "direction": "INPUT", "use": None},
        {"name": "B[1]", "direction": "OUTPUT", "use": None},
        {"name": "C[0]", "direction": "INPUT", "use": "SIGNAL"},
        {"name": "C", "direction": "OUTPUT", "use": "SIGNAL"},
        {"name": "VDD", "direction": "INPUT", "use": "POWER"},
    ]

    assert cell_pins_from_lef(pins) == CellPins(inputs={"A"}, outputs={"C"})
