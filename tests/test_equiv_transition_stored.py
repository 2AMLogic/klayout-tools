"""Joins judged on the registers as stored (issue #11227), against real Yosys.

Preparation's ``opt -noff`` merges registers with visibly identical inputs.
Those may still start apart, so a map that needs a join must not rest on the
merged design.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from klayout_tools import equiv
from klayout_tools._provenance import combined_content_hash
from klayout_tools.equiv_elaboration import ELABORATED_DESIGN, STORED_DESIGN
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


@pytest.fixture(params=["plain", "run dir; #1"])
def proof_dir(tmp_path, request):
    directory = tmp_path / request.param
    directory.mkdir()
    return directory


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
    proof_dir, rtl_side, source, netlist
):
    report = _both_ways(proof_dir, rtl_side, source, netlist)

    check = report["transition_check"]
    assert report["status"] != "equivalent"
    assert check["status"] == "unsupported", check["reason"]
    assert "can start independently" in check["reason"]
    assert "p[0], q[0]" in check["reason"]  # the outputs ra and rb drive


@requires_yosys
@pytest.mark.parametrize("rtl_side", ["gold", "gate"])
def test_initialized_registers_merged_by_preparation_are_proven(proof_dir, rtl_side):
    source = _fallback_rtl(" = 0")
    netlist = _fallback_netlist(source, " = 0")

    report = _both_ways(proof_dir, rtl_side, source, netlist)

    check = report["transition_check"]
    assert report["status"] == "equivalent", check["reason"]
    assert check["status"] == "proven"
    assert check["registers"][rtl_side] == check["registers"]["mapped"] + 2
    if proof_dir.name != "plain":
        attempt = Path(report["artifacts"]["attempt_dir"])
        assert report["provenance"]["input"][
            "elaboration_hash"
        ] == combined_content_hash(
            [str(attempt / ELABORATED_DESIGN), str(attempt / STORED_DESIGN)]
        )
    report_path = proof_dir / "report.json"
    report_path.write_text(json.dumps(report), encoding="utf-8")
    request_path = str(proof_dir / "r.json")
    assert equiv.check_equiv_report(str(report_path), request_path)["status"] == "match"
    resumed = equiv.run_equiv(request_path, resume=True)
    assert resumed["status"] == "equivalent"
    assert resumed["resume"]["resumed_stage"] == 1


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
    proof_dir, rtl_side, initial, selection
):
    rtl, netlist = _cut_rtl(initial), _cut_netlist(initial)
    if isinstance(selection, list):  # The stored design must cut every name.
        rtl, netlist = _with_second_macro(rtl), _with_second_macro(netlist)
    gold, gate = (rtl, netlist) if rtl_side == "gold" else (netlist, rtl)

    report = equiv.run_equiv(
        _request(proof_dir, rtl=gold, gate_rtl=gate, opaque_cut=selection)
    )

    check = report["transition_check"]
    if initial:
        assert report["status"] == "equivalent", check["reason"]
        assert check["status"] == "proven"
    else:
        assert report["status"] != "equivalent"
        assert check["status"] == "unsupported", check["reason"]
        assert "can start independently" in check["reason"]
