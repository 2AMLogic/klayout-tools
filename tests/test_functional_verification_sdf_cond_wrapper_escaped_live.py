"""Issue #11653 on real Icarus: a wrapped instance keeps the escaped name the
netlist declares it by, and answers with the plain control's edge times.

The fixtures are ``tests/test_functional_verification_sdf_cond_wrapper.py``'s
and its ``_live`` sibling's.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from helpers.tool_probes import SKIP_NO_COCOTB, SKIP_NO_ICARUS
from klayout_tools.functional_verification import run_functional_verification
from test_functional_verification_sdf_cond_wrapper import (
    _EDGES,
    _TOP,
    _TS,
    _four,
    _sdf,
    _write,
)
from test_functional_verification_sdf_cond_wrapper_live import _bench, _request

#: The shapes a flattened netlist gives a leaf cell: how the netlist declares
#: it, how the SDF spells it, and the wrapper's plain name for it.
_ESCAPED = [
    ("\\u_blk/_1_ ", "u_blk\\/_1_", "u_blk__1_"),
    ("\\q_reg[0] ", "q_reg\\[0\\]", "q_reg_0_"),
    ("u$1", "u\\$1", "u$1"),
    # An escaped `)` closes no SDF clause.
    ("\\x)y ", "x\\)y", "x_y"),
]


def _escaped_top(declared: str) -> str:
    return _TOP.replace("cellx u (", f"cellx {declared}(")


@SKIP_NO_ICARUS
@pytest.mark.parametrize(("declared", "spelled", "suffix"), _ESCAPED)
@pytest.mark.parametrize("corner", ["min", "typ", "max"])
def test_integration_an_escaped_instance_name_is_wrapped_in_place(
    tmp_path, declared, spelled, suffix, corner
):
    """The issue's shape: a leaf cell the netlist declares by an escaped
    identifier the SDF spells with backslash escapes. The bench times `y`'s
    edges, which must land where the plain control's do (:data:`_EDGES`)."""
    request = _request(
        tmp_path,
        _sdf(_four(spelled)),
        top=_escaped_top(declared),
        corner=corner,
        bench=_bench(_EDGES[corner]),
    )
    report = run_functional_verification(request)

    assert report["status"] == "pass", report["tests"]
    sdf = report["environment"]["sdf"]
    assert sdf["annotated"] is True and sdf["partial"] is False
    assert sdf["dropped"] == {} and "renamed" not in sdf
    (wrapper,) = sdf["cond_path_wrappers"]
    assert (wrapper["instance"], wrapper["wrapper"]) == (
        spelled,
        f"klt_cond_wrap_cellx_{suffix}",
    )
    assert wrapper["arcs"] == [
        {"from": "A", "to": "Y", "paths": 2},
        {"from": "B", "to": "Y", "paths": 2},
    ]
    assert "SDF ERROR" not in Path(report.local_paths["test_log"]).read_text()
    assert (tmp_path / "top.v").read_text() == _TS + _escaped_top(declared)


@SKIP_NO_ICARUS
@pytest.mark.parametrize(("declared", "spelled"), [(d, s) for d, s, _ in _ESCAPED])
def test_integration_interconnects_onto_an_escaped_instance_apply(
    tmp_path, declared, spelled
):
    interconnects = (
        '  (CELL (CELLTYPE "top") (INSTANCE)\n    (DELAY (ABSOLUTE\n'
        f"      (INTERCONNECT a {spelled}.A (0.100:0.200:0.300))\n"
        f"      (INTERCONNECT {spelled}.Y y (0.100:0.200:0.300))\n"
        "    )))\n"
    )
    expected = [
        edge + (200 if index in (2, 5) else 400)
        for index, edge in enumerate(_EDGES["typ"])
    ]
    request = _request(
        tmp_path,
        _sdf(_four(spelled), interconnects),
        top=_escaped_top(declared),
        bench=_bench(expected),
    )
    report = run_functional_verification(request)

    assert report["status"] == "pass", report["tests"]
    assert report["environment"]["sdf"]["dropped"] == {}


@SKIP_NO_COCOTB
@SKIP_NO_ICARUS
@pytest.mark.parametrize(("declared", "spelled"), [(d, s) for d, s, _ in _ESCAPED])
def test_integration_cocotb_path_carries_the_entries_of_an_escaped_instance(
    tmp_path, declared, spelled
):
    request = _request(tmp_path, _sdf(_four(spelled)), top=_escaped_top(declared))
    _write(
        tmp_path / "test_top.py",
        "import cocotb\n"
        "from cocotb.triggers import Timer\n\n\n"
        "@cocotb.test()\n"
        "async def test_carried(dut):\n"
        "    dut.a.value = 0\n"
        "    dut.b.value = 0\n"
        "    await Timer(1, unit='ns')\n"
        "    dut.a.value = 1\n"
        "    await Timer(30, unit='ps')\n"
        "    assert dut.y.value == 0, 'y rose before its ~B delay'\n"
        "    await Timer(4, unit='ps')\n"
        "    assert dut.y.value == 1, 'y did not rise at its ~B delay'\n",
    )
    report = run_functional_verification(request)

    assert report["status"] == "pass", report["tests"]
    sdf = report["environment"]["sdf"]
    assert sdf["annotated"] is True and sdf["dropped"] == {}
    assert sdf["cond_path_wrappers"][0]["instance"] == spelled


#: A flop whose only arc is conditional, declared under an escaped name, and
#: a bench that fails unless `options.initial_state` drove it off `x`.
_FLOP_CELLS = """\
`timescale 1ns/1ps
primitive udp_dff (q, d, clk);
    output q; reg q;
    input d, clk;
    table
       0 (01) : ? : 0 ;
       1 (01) : ? : 1 ;
       ? (?0) : ? : - ;
       ? (1x) : ? : - ;
       * ?    : ? : - ;
    endtable
endprimitive
module DFFC (input D, input CLK, output Q);
    udp_dff u (Q, D, CLK);
    specify
        if (D) (CLK => Q) = 0;
        if (~D) (CLK => Q) = 0;
    endspecify
endmodule
"""
_FLOP_NETLIST = """\
module dut (clk, q);
    input clk;
    output q;
    DFFC \\q_reg[0]  (.D(q), .CLK(clk), .Q(q));
endmodule
"""
_FLOP_TB = """\
`timescale 1ns/1ps
module tb;
    reg clk = 0;
    wire q;
    dut u_dut (.clk(clk), .q(q));
    always #5 clk = ~clk;
    initial begin
        repeat (4) @(posedge clk);
        #1;
        if (q === 1'bx) $display("tb: FAIL q=%b", q);
        else            $display("tb: PASS q=%b", q);
        $finish;
    end
endmodule
"""
_FLOP_SDF = r"""(DELAYFILE (SDFVERSION "3.0") (DESIGN "dut") (DIVIDER .) (TIMESCALE 1ns)
  (CELL (CELLTYPE "DFFC") (INSTANCE q_reg\[0\])
    (DELAY (ABSOLUTE
      (COND D (IOPATH CLK Q (0.020:0.022:0.024) (0.016:0.018:0.020)))
      (COND ~D (IOPATH CLK Q (0.030:0.032:0.034) (0.026:0.027:0.028)))
    )))
)
"""


@SKIP_NO_ICARUS
def test_integration_initial_state_drives_an_escaped_flop_through_its_wrapper(
    tmp_path,
):
    """The instance is not renamed, so the initial-state shim reaches it by
    the name the netlist declares it by."""
    (tmp_path / "cells.v").write_text(_FLOP_CELLS, encoding="utf-8")
    (tmp_path / "netlist.v").write_text(_FLOP_NETLIST, encoding="utf-8")
    (tmp_path / "tb.v").write_text(_FLOP_TB, encoding="utf-8")
    (tmp_path / "route.sdf").write_text(_FLOP_SDF, encoding="utf-8")
    request = _write(
        tmp_path / "request.json",
        json.dumps(
            {
                "engine": "icarus",
                "sources": ["netlist.v", "cells.v", "tb.v"],
                "hdl_toplevel": "dut",
                "testbench": {
                    "verilog_top": "tb",
                    "pass_marker": "tb: PASS",
                    "fail_marker": "tb: FAIL",
                    "dut_instance": "tb.u_dut",
                },
                "options": {
                    "initial_state": {
                        "mode": "random",
                        "seeds": [1, 2],
                        "netlist": "netlist.v",
                        "clock": "clk",
                    },
                    "sdf": {"file": "route.sdf", "corner": "typ"},
                },
            }
        ),
    )
    report = run_functional_verification(request)

    assert report["status"] == "pass", report["tests"]
    sdf = report["environment"]["sdf"]
    assert sdf["annotated"] is True and sdf["partial"] is False
    assert "renamed" not in sdf
    (wrapper,) = sdf["cond_path_wrappers"]
    assert (wrapper["instance"], wrapper["wrapper"]) == (
        "q_reg\\[0\\]",
        "klt_cond_wrap_DFFC_q_reg_0_",
    )
    assert report["environment"]["initial_state"]["state_elements"] == 1
    netlist = (
        tmp_path
        / ".klt/functional-verification/klt_sdf_cond_wrapper_sources/0/netlist.v"
    ).read_text()
    assert (
        "klt_cond_wrap_DFFC_q_reg_0_ \\q_reg[0]  (.D(q), .CLK(clk), .Q(q));" in netlist
    )
    assert (tmp_path / "netlist.v").read_text() == _FLOP_NETLIST


@SKIP_NO_ICARUS
@pytest.mark.parametrize(
    ("leaf", "spelled", "beside"),
    [
        ("\\q_reg[2] ", "q_reg\\[2\\]", "cellx q_reg[2] (.A(a), .B(b), .Y(spare));"),
        ("\\top/_1_ ", "top\\/_1_", ""),
        ("\\block/if/q ", "block\\/if\\/q", ""),
    ],
    ids=["beside-an-array", "module-name-inside", "keyword-inside"],
)
def test_integration_structural_checks_read_an_escaped_name_as_one_token(
    tmp_path, leaf, spelled, beside
):
    top = _TOP.replace(
        "  cellx u (", f"  wire [1:0] spare;\n  {beside}\n  cellx {leaf}("
    )
    request = _request(
        tmp_path, _sdf(_four(spelled)), top=top, bench=_bench(_EDGES["typ"])
    )
    report = run_functional_verification(request)

    assert report["status"] == "pass", report["tests"]
    sdf = report["environment"]["sdf"]
    assert sdf["annotated"] is True and sdf["dropped"] == {}
    assert [w["instance"] for w in sdf["cond_path_wrappers"]] == [spelled]
