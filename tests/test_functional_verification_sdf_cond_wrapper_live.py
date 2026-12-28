"""Issue #11246 on real Icarus: a wrapped instance answers with the delay of
the ``COND`` entry whose condition holds, per corner, beside its siblings
and its ``INTERCONNECT`` arcs, on the Verilog-bench path (no PDK needed) and
on the cocotb path.

The fixtures are ``tests/test_functional_verification_sdf_cond_wrapper.py``'s.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

from helpers.tool_probes import SKIP_NO_COCOTB, SKIP_NO_ICARUS
from klayout_tools.functional_verification import (
    FunctionalVerificationError,
    run_functional_verification,
)
from test_functional_verification_sdf_cond_wrapper import (
    _EDGES,
    _TOP,
    _TS,
    _cell,
    _entry_text,
    _four,
    _sdf,
    _sources,
    _write,
)


def _checks(name: str, expected: list[int]) -> str:
    return " && ".join(
        f"{name}[{index}] === {value}" for index, value in enumerate(expected)
    )


def _bench(expected_y: list[int], expected_z: list[int] | None = None) -> str:
    """A bench that toggles `a` and `b` as :data:`_EDGES` describes and
    prints ``PASS`` when `y` (and `z`, when ``expected_z`` is given) show the
    expected edges, in ps."""
    second = expected_z is not None
    conditions = ["n === 6", _checks("t", expected_y)]
    lines = ["  integer n = 0;", "  integer t[0:5];"]
    if second:
        conditions += ["m === 6", _checks("u", expected_z)]
        lines += ["  integer m = 0;", "  integer u[0:5];"]
    lines.append(f"  top dut(.a(a), .b(b), .y(y){', .z(z)' if second else ''});")
    lines.append(
        "  always @(y) if ($realtime > 1) begin t[n] = $realtime * 1000; n = n + 1; end"
    )
    if second:
        lines.append(
            "  always @(z) if ($realtime > 1) begin u[m] = $realtime * 1000;"
            " m = m + 1; end"
        )
    return (
        "`timescale 1ns/1ps\nmodule tb;\n  reg a = 0, b = 0;\n"
        f"  wire y{', z' if second else ''};\n" + "\n".join(lines) + "\n"
        "  initial begin\n"
        "    #20 a = 1; #20 a = 0; #20 b = 1; #20 a = 1; #20 a = 0; #20 b = 0;\n"
        "    #20;\n"
        f'    if ({" && ".join(conditions)}) $display("PASS");\n'
        '    else $display("FAIL: n=%0d %0d %0d %0d %0d %0d %0d",'
        " n, t[0], t[1], t[2], t[3], t[4], t[5]);\n"
        "    $finish;\n  end\nendmodule\n"
    )


def _request(
    tmp_path: Path,
    sdf: str,
    *,
    corner: str = "typ",
    top: str = _TOP,
    bench: str | None = None,
    build_args: list[str] | None = None,
) -> str:
    sources = _sources(tmp_path, top=top)
    testbench: dict = {"module": "test_top", "testcase": None}
    _write(tmp_path / "test_top.py", "# stub testbench\n")
    if bench is not None:
        sources.append(_write(tmp_path / "tb.v", bench))
        testbench = {
            "verilog_top": "tb",
            "pass_marker": "PASS",
            "dut_instance": "tb.dut",
        }
    (tmp_path / "route.sdf").write_text(sdf, encoding="utf-8")
    request = {
        "engine": "icarus",
        "sources": sources,
        "hdl_toplevel": "top",
        "testbench": testbench,
        "options": {
            "sdf": {"file": "route.sdf", "corner": corner},
            "build_args": build_args or [],
        },
    }
    return _write(tmp_path / "request.json", json.dumps(request))


@SKIP_NO_ICARUS
@pytest.mark.parametrize(
    "corner,build_args",
    [
        ("min", []),
        ("typ", []),
        ("max", []),
        ("typ", ["-g2005", "-g", "2012"]),
    ],
)
def test_integration_icarus_applies_each_cond_entry_in_its_state_and_corner(
    tmp_path, corner, build_args
):
    report = run_functional_verification(
        _request(
            tmp_path,
            _sdf(_four()),
            corner=corner,
            bench=_bench(_EDGES[corner]),
            build_args=build_args,
        )
    )

    assert report["status"] == "pass", report["tests"]
    sdf = report["environment"]["sdf"]
    assert sdf["dropped"] == {} and sdf["partial"] is False
    assert sdf["time_unit"] == "1ns"
    assert sdf["cond_path_wrappers"][0]["arcs"] == [
        {"from": "A", "to": "Y", "paths": 2},
        {"from": "B", "to": "Y", "paths": 2},
    ]
    assert "COND" not in Path(report.local_paths["test_log"]).read_text()
    assert (tmp_path / "top.v").read_text() == _TS + _TOP


@SKIP_NO_ICARUS
def test_integration_icarus_two_instances_keep_their_own_delays(tmp_path):
    top = (
        _TOP.replace("module top (a, b, y);", "module top (a, b, y, z);")
        .replace("  output y;\n", "  output y;\n  output z;\n")
        .replace(
            "  cellx u (.A(a), .B(b), .Y(y));",
            "  cellx u1 (.A(a), .B(b), .Y(y));\n  cellx u2 (.A(a), .B(b), .Y(z));",
        )
    )
    request = _request(
        tmp_path,
        _sdf(_four("u1"), _four("u2", 0.1)),
        top=top,
        bench=_bench(_EDGES["typ"], [edge + 100 for edge in _EDGES["typ"]]),
    )
    report = run_functional_verification(request)

    assert report["status"] == "pass", report["tests"]
    assert [
        entry["wrapper"] for entry in report["environment"]["sdf"]["cond_path_wrappers"]
    ] == ["klt_cond_wrap_cellx_u1", "klt_cond_wrap_cellx_u2"]


@SKIP_NO_ICARUS
def test_integration_icarus_interconnects_onto_and_from_a_wrapped_instance_apply(
    tmp_path,
):
    interconnects = (
        '  (CELL (CELLTYPE "top") (INSTANCE)\n'
        "    (DELAY (ABSOLUTE\n"
        "      (INTERCONNECT a u.A (0.100:0.200:0.300))\n"
        "      (INTERCONNECT u.Y y (0.100:0.200:0.300))\n"
        "    )))\n"
    )
    # Every edge crosses `u.Y`; only the `a`-driven ones also cross `u.A`.
    expected = [
        edge + (200 if index in (2, 5) else 400)
        for index, edge in enumerate(_EDGES["typ"])
    ]
    request = _request(tmp_path, _sdf(_four(), interconnects), bench=_bench(expected))
    report = run_functional_verification(request)

    assert report["status"] == "pass", report["tests"]


# -- issue #11653: an escaped instance name is wrapped in place ----------------

#: The shapes a flattened netlist gives a leaf cell: how the netlist declares
#: it, how the SDF spells it, and the wrapper's plain name for it.
_ESCAPED = [
    ("\\u_blk/_1_ ", "u_blk\\/_1_", "u_blk__1_"),
    ("\\q_reg[0] ", "q_reg\\[0\\]", "q_reg_0_"),
    ("u$1", "u\\$1", "u$1"),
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
def test_integration_an_uncovered_shape_still_refuses_and_names_the_reason(tmp_path):
    # The SDF lacks the entry for the model's `if (A)` path on B -> Y.
    sdf = _sdf(_cell("u", "\n      ".join(_entry_text(c) for c in ("~B", "B", "~A"))))
    request = _request(tmp_path, sdf, bench=_bench(_EDGES["typ"]))
    with pytest.raises(
        FunctionalVerificationError, match="before the build"
    ) as refused:
        run_functional_verification(request)
    message = str(refused.value)
    assert "cellx A -> Y, cellx B -> Y" in message
    assert (
        "did not apply to 1 instance(s): u (cellx): a conditional path of the model "
        "has no equivalent COND entry" in message
    )
    assert refused.value.details["sdf"]["cond_wrapper_uncovered"][0]["instance"] == "u"
    assert not list(tmp_path.glob(".klt/functional-verification/**/*.vvp"))


@SKIP_NO_ICARUS
def test_integration_a_repeated_cell_refuses_before_the_build(tmp_path):
    with pytest.raises(FunctionalVerificationError) as refused:
        run_functional_verification(
            _request(tmp_path, _sdf(_four(), _four()), bench=_bench(_EDGES["typ"]))
        )

    message = str(refused.value)
    assert message.startswith("SDF back-annotation refused before the build")
    assert "u (cellx): 2 CELL blocks name this instance" in message
    assert len(refused.value.details["sdf"]["cond_wrapper_uncovered"]) == 1
    assert not list(tmp_path.rglob("klt_sdf_cond_wrapper*"))


@SKIP_NO_ICARUS
@pytest.mark.parametrize("verilog_bench", [True, False], ids=["verilog", "cocotb"])
@pytest.mark.parametrize(
    "build_args,reason",
    [
        (["-g1995"], "selects -g1995"),
        (["-g2001"], "selects -g2001"),
        (["-g2001-noconfig"], "selects -g2001-noconfig"),
        (["-g2005"], "selects -g2005"),
        (["-g2012", "-g", "2005"], "selects -g2005"),
        (["-c", "build.f"], "cannot determine active HDL"),
    ],
)
def test_integration_wrapper_requires_system_verilog(
    tmp_path, verilog_bench, build_args, reason
):
    bench = _bench(_EDGES["typ"]) if verilog_bench else None
    request = _request(tmp_path, _sdf(_four()), bench=bench, build_args=build_args)
    with pytest.raises(
        FunctionalVerificationError, match="before the build"
    ) as refused:
        run_functional_verification(request)

    assert "cellx A -> Y, cellx B -> Y" in str(refused.value)
    assert reason in str(refused.value)
    (uncovered,) = refused.value.details["sdf"]["cond_wrapper_uncovered"]
    assert (uncovered["instance"], uncovered["celltype"]) == ("u", "cellx")
    assert reason in uncovered["reason"]
    output = tmp_path / ".klt" / "functional-verification"
    assert not list(output.glob("klt_sdf_cond_wrap*"))
    assert not (output / "build_icarus.log").exists()


@SKIP_NO_COCOTB
@SKIP_NO_ICARUS
def test_integration_cocotb_path_carries_the_entries(tmp_path):
    """The issue's own shape: a Python testbench addresses the DUT directly."""
    request = _request(tmp_path, _sdf(_four()))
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
        "    assert dut.y.value == 1, 'y did not rise at its ~B delay'\n"
        "    dut.b.value = 1\n"
        "    await Timer(1, unit='ns')\n"
        "    dut.a.value = 0\n"
        "    await Timer(20, unit='ps')\n"
        "    assert dut.y.value == 0, 'y rose before its B delay'\n"
        "    await Timer(4, unit='ps')\n"
        "    assert dut.y.value == 1, 'y did not rise at its B delay'\n",
    )
    report = run_functional_verification(request)

    assert report["status"] == "pass", report["tests"]
    sdf = report["environment"]["sdf"]
    assert sdf["dropped"] == {} and sdf["time_unit"] == "1ns"
    assert sdf["cond_path_wrappers"][0]["instance"] == "u"


def _buffer_report(tmp_path: Path, condition: str, entry: str, bench: str):
    """Run a one-arc buffer whose model and SDF share ``condition``."""
    cell = (
        "`timescale 1ns/1ps\nmodule bufx (Y, A, B);\n  output Y;\n  input A, B;\n"
        f"  assign Y = A;\n  specify\n    if ({condition}) (A => Y) = 0;\n"
        "  endspecify\nendmodule\n"
    )
    top = _TOP.replace("cellx u", "bufx u")
    request = _request(
        tmp_path,
        _sdf(_cell("u", entry, celltype="bufx")),
        top=top,
        bench="`timescale 1ns/1fs\nmodule tb;\n  reg a = 0, b;\n  wire y;\n"
        f"  top dut(.a(a), .b(b), .y(y));\n  initial begin\n{bench}"
        "    $finish;\n  end\nendmodule\n",
    )
    _write(tmp_path / "cellx.v", cell)
    return run_functional_verification(request)


def _rise_after(stimulus: str, before: str, after: str) -> str:
    """Raise `a` at 20 ns; `y` still low at ``before`` ns past it, high by
    ``after``."""
    return (
        f"    {stimulus}\n    #20 a = 1;\n    #{before} if (y !== 0) $finish;\n"
        f'    #({after} - {before}) if (y === 1) $display("PASS");\n'
    )


@SKIP_NO_ICARUS
def test_integration_a_case_inequality_keeps_its_delay_on_an_unknown_input(tmp_path):
    report = _buffer_report(
        tmp_path,
        "B !== 1'b1",
        "(COND B!==1'b1 (IOPATH A Y (2) (2)))",
        _rise_after("b = 1'bx;", "1.999", "2.001"),
    )
    assert report["status"] == "pass", report["tests"]


@SKIP_NO_ICARUS
def test_integration_a_delay_below_a_picosecond_is_not_rounded_away(tmp_path):
    report = _buffer_report(
        tmp_path,
        "B",
        "(COND B (IOPATH A Y (0.0003:0.0004:0.0005) (0.0003:0.0004:0.0005)))",
        _rise_after("b = 1;", "0.000399", "0.000401"),
    )
    assert report["status"] == "pass", report["tests"]


@SKIP_NO_ICARUS
def test_integration_a_single_triple_operand_compiles_and_selects_typ(tmp_path):
    report = _buffer_report(
        tmp_path,
        "B",
        "(COND B (IOPATH A Y (1:2:3)))",
        _rise_after("b = 1;", "1.999", "2.001"),
    )
    assert report["status"] == "pass", report["tests"]


@SKIP_NO_ICARUS
def test_integration_a_sibling_outside_the_scope_is_not_given_the_delays(tmp_path):
    bench = _bench(_EDGES["typ"]).replace(
        ".y(y));", ".y(y)), sibling(.a(a), .b(b), .y());"
    )
    with pytest.raises(FunctionalVerificationError, match="before the build") as err:
        run_functional_verification(_request(tmp_path, _sdf(_four()), bench=bench))
    assert "not provably elaborated once" in str(err.value) or "instantiated" in str(
        err.value
    )


@SKIP_NO_ICARUS
def test_integration_the_netlist_copy_keeps_its_scoped_defines(tmp_path):
    # `USE_A` selects the XOR's first input: without it the netlist inverts.
    top = _TOP.replace(
        "  cellx u (.A(a),",
        "  wire x;\n`ifdef USE_A\n  assign x = a;\n`else\n  assign x = ~a;\n"
        "`endif\n  cellx u (.A(x),",
    )
    path = _request(tmp_path, _sdf(_four()), top=top, bench=_bench(_EDGES["typ"]))
    request = json.loads(Path(path).read_text(encoding="utf-8"))
    request["options"]["source_defines"] = {request["sources"][1]: {"USE_A": "1"}}
    report = run_functional_verification(_write(Path(path), json.dumps(request)))

    assert report["status"] == "pass", report["tests"]
    assert report["environment"]["sdf"]["cond_path_wrappers"][0]["instance"] == "u"
    (echo,) = report["environment"]["source_defines"]
    assert echo["defines"] == {"USE_A": "1"}
    # The echo names the caller's file, not the build copy.
    original = (tmp_path / "top.v").read_bytes()
    assert echo["source"]["sha256"].endswith(hashlib.sha256(original).hexdigest())


@SKIP_NO_ICARUS
@pytest.mark.parametrize("args", [["-gno-specify"], ["-Ipdk-g", "-gno-specify"]])
def test_integration_cond_delays_are_refused_when_specify_is_compiled_out(
    tmp_path, args
):
    """``-gno-specify`` would leave the wrapper's paths out of the compile: the
    run is refused rather than reported as annotated at zero delay."""
    request = _request(
        tmp_path,
        _sdf(_four()),
        bench=_bench(_EDGES["typ"]),
        build_args=args,
    )

    with pytest.raises(FunctionalVerificationError, match="-gno-specify"):
        run_functional_verification(request)
