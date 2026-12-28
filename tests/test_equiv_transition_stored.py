"""Joins judged on the registers as stored (issue #11227), against real Yosys.

Preparation's ``opt -noff`` merges registers with visibly identical inputs.
Those may still start apart, so a map that needs a join must not rest on the
merged design.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from klayout_tools import equiv
from test_equiv_opaque_cut import _request
from test_equiv_transition_duplicate import (
    _POISON_RTL,
    _run_equiv,
    _write,
    requires_yosys,
)


def _fallback_rtl(initial: str) -> str:
    """``_POISON_RTL`` (stage 1 cannot finish it): ``ra``/``rb`` have visibly
    identical next states and start at ``initial``; ``ia``/``ib`` have equal ones
    written differently and start at zero."""

    source = _POISON_RTL.replace(
        "output p, output q", "output p, output q, output s, output t"
    ).replace("rb <= ~(~d | ~e);", "rb <= d & e;")
    declared = "  reg ia = 0, ib = 0;\n" + (
        "  always @(posedge clk) begin ia <= d | e; ib <= ~(~d & ~e); end\n"
        "  assign s = ia;\n  assign t = ib;\n"
    )
    source = source.replace("  assign p =", declared + "  assign p =")
    return source.replace("reg ra, rb;", f"reg ra{initial}, rb{initial};")


def _fallback_netlist(source: str, initial: str) -> str:
    """One flip-flop for each pair, and the rewrite stage 1 cannot finish."""

    return (
        source.replace(
            f"reg ra{initial}, rb{initial};", f"reg ra{initial}; wire rb = ra;"
        )
        .replace("reg ia = 0, ib = 0;", "reg ia = 0; wire ib = ia;")
        .replace("    rb <= d & e;\n", "")
        .replace(" ib <= ~(~d & ~e);", "")
        .replace("assign n1 = a & b;", "assign n1 = ~(a & b);")
        .replace("state_r <= n1 ^ c;", "state_r <= (~n1) ^ c;")
    )


#: Two read members preparation merges, and a third, unread one it keeps.
_ONE_GROUP = _POISON_RTL.replace("reg ra, rb;", "(* keep *) reg ra, rb, rc;").replace(
    "rb <= ~(~d | ~e);", "rb <= d & e;\n    rc <= ~(~d | ~e);"
)
_ONE_GROUP_NETLIST = (
    _ONE_GROUP.replace("reg ra, rb, rc;", "reg ra; wire rb = ra; wire rc = ra;")
    .replace("    rb <= d & e;\n    rc <= ~(~d | ~e);\n", "")
    .replace("assign n1 = a & b;", "assign n1 = ~(a & b);")
    .replace("state_r <= n1 ^ c;", "state_r <= (~n1) ^ c;")
)


def _both_ways(tmp_path: Path, rtl_side: str, source: str, netlist: str) -> dict:
    rtl = _write(tmp_path, "rtl.v", source)
    other = _write(tmp_path, "netlist.v", netlist)
    gold, gate = (rtl, other) if rtl_side == "gold" else (other, rtl)
    return _run_equiv(tmp_path, gold, gate)


@requires_yosys
@pytest.mark.parametrize("rtl_side", ["gold", "gate"])
@pytest.mark.parametrize(
    "source, netlist",
    [
        (_fallback_rtl(""), _fallback_netlist(_fallback_rtl(""), "")),
        (_ONE_GROUP, _ONE_GROUP_NETLIST),
    ],
    ids=["beside-a-join", "within-a-join"],
)
def test_registers_merged_by_preparation_still_have_to_start_alike(
    tmp_path, rtl_side, source, netlist
):
    report = _both_ways(tmp_path, rtl_side, source, netlist)

    check = report["transition_check"]
    assert report["status"] != "equivalent"
    assert check["status"] == "unsupported", check["reason"]
    assert "can start independently" in check["reason"]
    assert "p[0], q[0]" in check["reason"]  # the outputs ra and rb drive


@requires_yosys
@pytest.mark.parametrize("rtl_side", ["gold", "gate"])
def test_initialized_registers_merged_by_preparation_are_proven(tmp_path, rtl_side):
    source = _fallback_rtl(" = 0")
    netlist = _fallback_netlist(source, " = 0")

    report = _both_ways(tmp_path, rtl_side, source, netlist)

    check = report["transition_check"]
    assert report["status"] == "equivalent", check["reason"]
    assert check["status"] == "proven"
    assert check["registers"][rtl_side] == check["registers"]["mapped"] + 2


def _cut_rtl(initial: str) -> str:
    return f"""\
module seq(input clk, input sample, input d, input e, output [3:0] y);
  reg a{initial}, b{initial};
  reg c = 0, h = 0;
  always @(posedge clk) begin
    a <= d & e;
    b <= d & e;
    c <= d | e;
    h <= ~(~d & ~e);
  end
  sram_256x32 u_sram (.A({{a,b,c,h}}), .clk(sample), .Q(y));
endmodule
"""


def _cut_netlist(initial: str) -> str:
    return (
        _cut_rtl(initial)
        .replace(f"reg a{initial}, b{initial};", f"reg a{initial}; wire b = a;")
        .replace("reg c = 0, h = 0;", "reg c = 0; wire h = c;")
        .replace("    b <= d & e;\n", "")
        .replace("    h <= ~(~d & ~e);\n", "")
    )


def _with_second_macro(source: str) -> str:
    return source.replace(
        "output [3:0] y);", "output [3:0] y, output [3:0] z);"
    ).replace(
        "endmodule",
        "  sram_256x32 u_sram_b (.A({h,c,b,a}), .clk(sample), .Q(z));\nendmodule",
    )


@requires_yosys
@pytest.mark.parametrize("rtl_side", ["gold", "gate"])
@pytest.mark.parametrize("initial", ["", " = 0"], ids=["uninitialized", "zero"])
@pytest.mark.parametrize(
    "selection", ["u_sram", ["u_sram", "u_sram_b"]], ids=["one-macro", "two-macros"]
)
def test_a_cut_join_is_judged_on_the_stored_registers(
    tmp_path, rtl_side, initial, selection
):
    rtl, netlist = _cut_rtl(initial), _cut_netlist(initial)
    if isinstance(selection, list):  # The stored design must cut every name.
        rtl, netlist = _with_second_macro(rtl), _with_second_macro(netlist)
    gold, gate = (rtl, netlist) if rtl_side == "gold" else (netlist, rtl)

    report = equiv.run_equiv(
        _request(tmp_path, rtl=gold, gate_rtl=gate, opaque_cut=selection)
    )

    check = report["transition_check"]
    if initial:
        assert report["status"] == "equivalent", check["reason"]
        assert check["status"] == "proven"
    else:
        assert report["status"] != "equivalent"
        assert check["status"] == "unsupported", check["reason"]
        assert "can start independently" in check["reason"]
