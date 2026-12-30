"""Which bits the tie pass of `synthesis.tie_undriven` (issue #12094) may name:
negative vector indices are resolved, and a bit the declarations do not
identify is left untied for the rescan to report.
"""

from __future__ import annotations

import pytest

from klayout_tools.netlist_connectivity_tie import tie_undriven_nets
from test_synthesize_tie_undriven import _CONB, _one_bus, _scan


@pytest.mark.parametrize(
    ("declaration", "pin_a", "bit"),
    [
        ("wire [-1:0] t;", "t[-1]", -1),
        ("wire [0:-1] t;", "t[-1]", -1),
        ("wire [0:-1] t;", "t", -1),
        ("wire [-1:-2] t;", "t[-1-:1]", -1),
        ("wire [-1:-2] t;", "t[-2+:1]", -2),
    ],
)
def test_a_negative_index_is_tied_by_that_index(declaration, pin_a, bit):
    netlist = _one_bus(declaration, pin_a)
    findings = _scan(netlist)["undriven_nets"]
    assert [finding["bits"] for finding in findings] == [[bit]]

    text, tied, _ = tie_undriven_nets(netlist, findings, cell=_CONB, port="LO")

    assert tied == [{"module": "gcd", "net": "t", "bit": bit}]
    assert f".LO(t[{bit}])" in text
    assert _scan(text)["undriven_nets"] == []


def test_a_driven_negative_bit_is_not_reported():
    netlist = _one_bus("wire [-1:0] t;").replace(
        "assign t[0] = a;", "assign t[0] = a;\n  assign t[-1] = a;"
    )

    assert _scan(netlist)["undriven_nets"] == []


def test_a_negative_range_select_aligns_bit_for_bit():
    """`s[0]` takes `t[-1]`, the low bit of `t[0:-1]`; only it has a load."""
    netlist = _one_bus("wire [0:-1] t;\n  wire [1:0] s;", "s[0]", "a").replace(
        "assign t[0] = a;", "assign s = t[0:-1];"
    )

    findings = _scan(netlist)["undriven_nets"]

    assert [(f["net"], f["bits"]) for f in findings] == [("t", [-1])]


@pytest.mark.parametrize(
    ("declaration", "pin_a"),
    [
        ("wire [W:0] t;", "t"),  # bounds the scan cannot resolve
        ("wire [1:0][1:0] t;", "t[1]"),  # a select naming two wires
        ("wire [1:0] t [0:1];", "t[1]"),  # an array word
        ("wire [1:0] t;", "t[2]"),  # outside the declared range
        ("", "t"),  # no declaration to prove it a scalar
    ],
)
def test_a_bit_the_declaration_does_not_identify_is_not_tied(declaration, pin_a):
    netlist = _one_bus(declaration, pin_a, pin_b="a")
    if not declaration:  # an undeclared name takes no select or assignment
        netlist = netlist.replace("  assign t[0] = a;\n", "")
    findings = _scan(netlist)["undriven_nets"]
    assert len(findings) == 1

    text, tied, added = tie_undriven_nets(netlist, findings, cell=_CONB, port="LO")

    assert (text, tied, added) == (netlist, [], {"gcd": 0})


@pytest.mark.parametrize(
    "driver", ["alias n = a;", "my_udp (n, a);", "UNKNOWN u0(.*);"]
)
def test_possible_driver_is_never_shorted(driver):
    netlist = f"""\
module gcd(input a, output y);
  wire n;
  {driver}
  sky130_fd_sc_hd__xor2_1 u (.A(n), .B(a), .X(y));
endmodule
"""
    findings = _scan(netlist)["undriven_nets"]
    assert [finding["net"] for finding in findings] == ["n"]
    assert tie_undriven_nets(netlist, findings, cell=_CONB, port="LO") == (
        netlist,
        [],
        {"gcd": 0},
    )


def test_module_boundaries_agree_with_the_scan():
    # The tolerant reader skips attributes, including between the module keyword
    # and name. Incomplete modules have no safe insertion point.
    complete = _one_bus("wire [1:0] t;", "t[1]").replace(
        "module gcd", "module (* marker *) gcd"
    )
    text, tied, _ = tie_undriven_nets(
        complete, _scan(complete)["undriven_nets"], cell=_CONB, port="LO"
    )
    assert tied == [{"module": "gcd", "net": "t", "bit": 1}]
    assert _scan(text)["undriven_nets"] == []

    incomplete = complete.removesuffix("endmodule\n")
    findings = _scan(incomplete)["undriven_nets"]
    assert findings
    assert tie_undriven_nets(incomplete, findings, cell=_CONB, port="LO") == (
        incomplete,
        [],
        {"gcd": 0},
    )
