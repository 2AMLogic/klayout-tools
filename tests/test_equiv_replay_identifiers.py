"""The counterexample-replay testbench of ``klt equiv`` compiles when a
top-level port is not a plain, non-reserved Verilog identifier (issue #11562).

``build_testbench`` (the combinational engine) emitted every port name
verbatim: for a design whose top-level port is a Verilog escaped identifier
(``\\a.b ``, ``\\y.z `` -- the shape flattening and port-exposing passes
leave behind) the generated testbench read ``wire a.b = 1'b1;`` and did not
compile, so the replay was skipped (``simulation_unavailable``) and
``confirmed_by_simulation`` stayed ``null``. The sequential engine already
escaped through ``_verilog_ident`` (#1999), but that helper let a reserved
word through (``reg reg;``), failing both engines for a port named ``\\reg ``.

The generated-text tests need no external tool. The real-toolchain tests
skip when ``yosys``/``iverilog`` (and, for the ``both`` replay backend,
``verilator``) are not on ``$PATH``.

Kept out of ``tests/test_equiv.py``, which is at its recorded size cap.
"""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

from klayout_tools import (
    equiv_replay,
    equiv_replay_testbench,
    equiv_seq_trace,
    equiv_sequential,
)
from klayout_tools.equiv import run_equiv

HAVE_YOSYS = shutil.which("yosys") is not None
HAVE_IVERILOG = shutil.which("iverilog") is not None
HAVE_VERILATOR = shutil.which("verilator") is not None


# --- _verilog_ident (no external tool) -------------------------------------- #


@pytest.mark.parametrize(
    "name",
    [
        "reg",
        "wire",
        "module",
        "input",
        "output",
        "begin",
        "end",
        "if",
        "case",
        "always",
        "signed",
        "logic",
        "always_ff",
        "bit",
        "byte",
        "ref",
        "let",
    ],
)
def test_verilog_ident_escapes_reserved_words(name):
    """A reserved word matches the simple-identifier pattern, so the pattern
    alone used to pass it through and the testbench read ``reg reg;``. It is
    now spelled as a whitespace-terminated escaped identifier, which denotes
    the same name -- exactly how Yosys writes such a port."""
    assert equiv_replay_testbench._SIMPLE_IDENT_RE.match(name)
    assert equiv_replay_testbench._verilog_ident(name) == f"\\{name} "


def test_every_reserved_word_is_escaped_and_the_set_is_well_formed():
    """The whole table, not a sample: each word is simple-identifier shaped
    (so the reserved-word set, not the pattern, is what catches it), unique,
    and escaped by :func:`equiv_replay_testbench._verilog_ident`."""
    words = equiv_replay_testbench._VERILOG_RESERVED_WORDS

    assert isinstance(words, frozenset)
    assert len(words) > 200
    assert all(
        equiv_replay_testbench._SIMPLE_IDENT_RE.fullmatch(word) for word in words
    )
    assert all(
        equiv_replay_testbench._verilog_ident(word) == f"\\{word} " for word in words
    )


#: IEEE 1800-2017 Annex B, "Keywords", transcribed independently of the table
#: under test, so that an omission there cannot validate itself: the table's
#: first cut lacked 17 of these (``until``, ``weak``, ``restrict``, ...).
_IEEE_1800_2017_KEYWORDS = """
accept_on alias always always_comb always_ff always_latch and assert assign assume
automatic before begin bind bins binsof bit break buf bufif0 bufif1 byte case casex
casez cell chandle checker class clocking cmos config const constraint context
continue cover covergroup coverpoint cross deassign default defparam design disable
dist do edge else end endcase endchecker endclass endclocking endconfig endfunction
endgenerate endgroup endinterface endmodule endpackage endprimitive endprogram
endproperty endsequence endspecify endtable endtask enum event eventually expect
export extends extern final first_match for force foreach forever fork forkjoin
function generate genvar global highz0 highz1 if iff ifnone ignore_bins illegal_bins
implements implies import incdir include initial inout input inside instance int
integer interconnect interface intersect join join_any join_none large let liblist
library local localparam logic longint macromodule matches medium modport module
nand negedge nettype new nexttime nmos nor noshowcancelled not notif0 notif1 null or
output package packed parameter pmos posedge primitive priority program property
protected pull0 pull1 pulldown pullup pulsestyle_ondetect pulsestyle_onevent pure
rand randc randcase randsequence rcmos real realtime ref reg reject_on release
repeat restrict return rnmos rpmos rtran rtranif0 rtranif1 s_always s_eventually
s_nexttime s_until s_until_with scalared sequence shortint shortreal showcancelled
signed small soft solve specify specparam static string strong strong0 strong1
struct super supply0 supply1 sync_accept_on sync_reject_on table tagged task this
throughout time timeprecision timeunit tran tranif0 tranif1 tri tri0 tri1 triand
trior trireg type typedef union unique unique0 unsigned until until_with untyped use
uwire var vectored virtual void wait wait_order wand weak weak0 weak1 while wildcard
wire with within wor xnor xor
""".split()


def test_reserved_word_table_is_the_ieee_1800_keyword_list():
    """Completeness, not just shape: a keyword missing from the table leaves
    a port of that name exactly as broken as before issue #11562."""
    assert len(set(_IEEE_1800_2017_KEYWORDS)) == 248
    assert equiv_replay_testbench._VERILOG_RESERVED_WORDS == frozenset(
        _IEEE_1800_2017_KEYWORDS
    )


@pytest.mark.parametrize(
    "compiler",
    [
        pytest.param(
            ["iverilog", "-g2012", "-o", "kw.vvp"],
            id="iverilog",
            marks=pytest.mark.skipif(not HAVE_IVERILOG, reason="no iverilog"),
        ),
        pytest.param(
            ["verilator", "--lint-only", "-Wno-fatal"],
            id="verilator",
            marks=pytest.mark.skipif(not HAVE_VERILATOR, reason="no verilator"),
        ),
    ],
)
def test_front_ends_accept_every_keyword_as_the_helper_spells_it(tmp_path, compiler):
    nets = "".join(
        f"  wire {equiv_replay_testbench._verilog_ident(word)};\n"
        for word in _IEEE_1800_2017_KEYWORDS
    )
    (tmp_path / "kw.v").write_text(f"module kw;\n{nets}endmodule\n", encoding="utf-8")

    result = subprocess.run(
        [*compiler, "kw.v"], cwd=tmp_path, capture_output=True, text=True, timeout=60
    )

    assert result.returncode == 0, result.stderr


@pytest.mark.parametrize(
    "name", ["y", "a", "_560_", "sum$next", "Reg", "REG", "reg_", "regs", "_reg", "r3g"]
)
def test_verilog_ident_keeps_plain_identifiers_verbatim(name):
    """Only an exact reserved word is escaped: Verilog keywords are
    lowercase, and a name that merely contains or resembles one is a legal
    simple identifier and passes through unchanged."""
    assert equiv_replay_testbench._verilog_ident(name) == name


def test_historical_import_paths_still_resolve_to_the_shared_helper():
    """``equiv_seq_trace`` used to define the helper itself and
    ``equiv_replay`` the combinational testbench; both now import them from
    the dependency-free leaf, under the names every existing importer uses."""
    assert equiv_seq_trace._verilog_ident is equiv_replay_testbench._verilog_ident
    assert equiv_seq_trace._SIMPLE_IDENT_RE is equiv_replay_testbench._SIMPLE_IDENT_RE
    assert equiv_sequential._verilog_ident is equiv_replay_testbench._verilog_ident
    assert equiv_sequential._SIMPLE_IDENT_RE is equiv_replay_testbench._SIMPLE_IDENT_RE
    assert equiv_replay.build_testbench is equiv_replay_testbench.build_testbench


# --- generated testbench text (no external tool) ---------------------------- #


def _entry(bin_str: str) -> dict:
    return {"bin": bin_str, "width": len(bin_str), "value": int(bin_str, 2)}


def _counterexample(inputs: dict, gold: dict, gate: dict) -> dict:
    return {
        "inputs": inputs,
        "gold_outputs": gold,
        "gate_outputs": gate,
        "diverging_outputs": sorted(gold),
        "confirmed_by_simulation": None,
        "simulation": None,
        "simulation_cross_check": None,
    }


def test_combinational_testbench_escapes_port_identifiers():
    """Every place a port name lands in the combinational testbench -- the
    input declarations, the ``gold_``/``gate_`` nets, the port connections
    and the ``$display`` *arguments* -- spells an escaped or reserved-word
    port as a legal Verilog identifier. Only the ``$display`` *text* keeps
    the plain spelling, because that is what is parsed back out."""
    testbench = equiv_replay_testbench.build_testbench(
        _counterexample(
            {"a.b": _entry("1"), "reg": _entry("0"), "d.x": _entry("1010")},
            {"y.z": _entry("1")},
            {"y.z": _entry("0")},
        )
    )

    assert testbench == (
        "module equiv_tb;\n"
        "  wire \\a.b  = 1'b1;\n"
        "  wire \\reg  = 1'b0;\n"
        "  wire [3:0] \\d.x  = 4'b1010;\n"
        "  wire \\gold_y.z , \\gate_y.z ;\n"
        "  gold u_gold (.\\a.b (\\a.b ), .\\reg (\\reg ), .\\d.x (\\d.x ),"
        " .\\y.z (\\gold_y.z ));\n"
        "  gate u_gate (.\\a.b (\\a.b ), .\\reg (\\reg ), .\\d.x (\\d.x ),"
        " .\\y.z (\\gate_y.z ));\n"
        "  initial begin\n"
        "    #1;\n"
        '    $display("EQUIV_SIM gold y.z %b", \\gold_y.z );\n'
        '    $display("EQUIV_SIM gate y.z %b", \\gate_y.z );\n'
        "    $finish;\n"
        "  end\n"
        "endmodule\n"
    )


def test_combinational_testbench_escapes_a_multibit_escaped_output():
    testbench = equiv_replay_testbench.build_testbench(
        _counterexample(
            {"a": _entry("11")},
            {"q[0]": _entry("01")},
            {"q[0]": _entry("11")},
        )
    )

    assert testbench.splitlines()[2:4] == [
        "  wire [1:0] \\gold_q[0] , \\gate_q[0] ;",
        "  gold u_gold (.a(a), .\\q[0] (\\gold_q[0] ));",
    ]


def test_combinational_testbench_with_plain_identifiers_is_unchanged():
    """Byte for byte the testbench emitted before the fix, for the only
    port-name shape it ever compiled under: plain, non-reserved identifiers."""
    testbench = equiv_replay_testbench.build_testbench(
        _counterexample(
            {"a": _entry("1"), "c": _entry("0"), "d": _entry("1010")},
            {"y": _entry("1"), "sum": _entry("0110")},
            {"y": _entry("0"), "sum": _entry("0110")},
        )
    )

    assert testbench == (
        "module equiv_tb;\n"
        "  wire a = 1'b1;\n"
        "  wire c = 1'b0;\n"
        "  wire [3:0] d = 4'b1010;\n"
        "  wire [3:0] gold_sum, gate_sum;\n"
        "  wire gold_y, gate_y;\n"
        "  gold u_gold (.a(a), .c(c), .d(d), .sum(gold_sum), .y(gold_y));\n"
        "  gate u_gate (.a(a), .c(c), .d(d), .sum(gate_sum), .y(gate_y));\n"
        "  initial begin\n"
        "    #1;\n"
        '    $display("EQUIV_SIM gold sum %b", gold_sum);\n'
        '    $display("EQUIV_SIM gate sum %b", gate_sum);\n'
        '    $display("EQUIV_SIM gold y %b", gold_y);\n'
        '    $display("EQUIV_SIM gate y %b", gate_y);\n'
        "    $finish;\n"
        "  end\n"
        "endmodule\n"
    )


def test_replayed_outputs_are_keyed_by_the_plain_port_name():
    """The ``$display`` text carries the unescaped spelling, so the parsed
    replay outputs and ``diverging_outputs`` key on ``y.z``, not ``\\y.z ``
    -- the JSON report's documented, unescaped spelling."""
    stdout = (
        "EQUIV_SIM gold y.z 1\n"
        "EQUIV_SIM gate y.z 0\n"
        "EQUIV_SIM gold ok 1\n"
        "EQUIV_SIM gate ok 1\n"
    )

    gold, gate = equiv_replay._parse_replay_outputs(stdout)

    assert gold == {"y.z": "1", "ok": "1"}
    assert gate == {"y.z": "0", "ok": "1"}
    assert equiv_replay.diverging_names(gold, gate) == ["y.z"]


def test_sequential_testbench_escapes_a_reserved_word_port():
    """The sequential engine shared the defect through the same helper: an
    input named ``reg`` was declared ``reg reg;``."""
    testbench = equiv_seq_trace._build_sequential_testbench(
        {
            "cycles": [
                {
                    "time": 1,
                    "inputs": {"reg": _entry("1")},
                    "gold_outputs": {"y": _entry("1")},
                    "gate_outputs": {"y": _entry("0")},
                    "diverging_outputs": ["y"],
                }
            ],
            "diverging_outputs": ["y"],
            "first_diverging_cycle": 1,
            "confirmed_by_simulation": None,
            "simulation": None,
            "simulation_cross_check": None,
        },
        {"reg": "input", "y": "output"},
    )

    lines = testbench.splitlines()
    assert lines[1:3] == ["  reg \\reg ;", "  wire gold_y, gate_y;"]
    assert "    \\reg  = 1'b1;" in lines
    assert "  gold u_gold (.\\reg (\\reg ), .y(gold_y));" in lines
    assert "  gate u_gate (.\\reg (\\reg ), .y(gate_y));" in lines


# --- real toolchain --------------------------------------------------------- #


def _write(path: Path, text: str) -> str:
    path.write_text(text, encoding="utf-8")
    return str(path)


def _side(sources: list[str], top: str = "m") -> dict:
    return {"sources": sources, "top": top}


def _rtl(op: str, *, input_name: str, output_name: str, sequential: bool) -> str:
    """The issue's reproduction: ``gold`` computes ``&``, ``gate`` ``|``;
    the two differ exactly when ``input_name`` is 1 and ``c`` is 0. Both
    ports are written as Verilog escaped identifiers whatever their name,
    as a flow that emits ``\\a.b `` would."""
    if sequential:
        return (
            f"module m(input clk, input \\{input_name} , input c,"
            f" output reg \\{output_name} );\n"
            "  always @(posedge clk) begin\n"
            f"    \\{output_name}  <= \\{input_name}  {op} c;\n"
            "  end\n"
            "endmodule\n"
        )
    return (
        f"module m(input \\{input_name} , input c, output \\{output_name} );\n"
        f"  assign \\{output_name}  = \\{input_name}  {op} c;\n"
        "endmodule\n"
    )


#: The issue's own table: every row that failed to compile, plus the two
#: sequential rows that already worked, kept as regression guards.
_CASES = [
    pytest.param("a.b", "y", False, id="comb-escaped-input"),
    pytest.param("a", "y.z", False, id="comb-escaped-output"),
    pytest.param("reg", "y", False, id="comb-reserved-input"),
    pytest.param("until", "y", False, id="comb-sv2009-keyword-input"),
    pytest.param("a", "weak", False, id="comb-sv2009-keyword-output"),
    pytest.param("bool", "y", False, id="comb-icarus-keyword-input"),
    pytest.param("a", "wreal", False, id="comb-icarus-keyword-output"),
    pytest.param("a.b", "y", True, id="seq-escaped-input"),
    pytest.param("a", "q.x", True, id="seq-escaped-output"),
    pytest.param("reg", "y", True, id="seq-reserved-input"),
    pytest.param("restrict", "y", True, id="seq-sv2009-keyword-input"),
    pytest.param("bool", "y", True, id="seq-icarus-keyword-input"),
]


def _run_case(tmp_path: Path, input_name: str, output_name: str, sequential: bool):
    rtl_kwargs = {"input_name": input_name, "output_name": output_name}
    _write(tmp_path / "gold.v", _rtl("&", sequential=sequential, **rtl_kwargs))
    _write(tmp_path / "gate.v", _rtl("|", sequential=sequential, **rtl_kwargs))
    request: dict = {"gold": _side(["gold.v"]), "gate": _side(["gate.v"])}
    if sequential:
        request["engine"] = "yosys-sequential"
    request_path = _write(tmp_path / "r.json", json.dumps(request))
    return run_equiv(request_path)


def _replayed_outputs(simulation: dict, side: str) -> dict[str, str]:
    """``{port_name: bits}`` the replay displayed for ``side``, across every
    cycle of a multi-cycle replay (a combinational replay has one vector)."""
    if "gold_outputs" in simulation:
        return simulation[side]
    merged: dict[str, str] = {}
    for cycle in simulation["cycles"]:
        merged.update(cycle[side])
    return merged


@pytest.mark.skipif(not HAVE_YOSYS, reason="yosys is not installed on this machine")
@pytest.mark.skipif(
    not HAVE_IVERILOG, reason="iverilog is not installed on this machine"
)
@pytest.mark.parametrize(("input_name", "output_name", "sequential"), _CASES)
def test_replay_confirms_when_port_names_need_escaping(
    tmp_path, input_name, output_name, sequential
):
    report = _run_case(tmp_path, input_name, output_name, sequential)

    assert report["status"] == "counterexample", report["diagnostics"]
    assert "simulation_unavailable" not in {
        diagnostic["code"] for diagnostic in report["diagnostics"]
    }
    counterexample = report["counterexample"]
    assert counterexample["confirmed_by_simulation"] is True
    simulation = counterexample["simulation"]
    assert simulation["engine"] == "icarus"
    # The report keys on the plain, unescaped spelling throughout, and the
    # divergence reproduced on that key: gold 0 against gate 1 for `&`/`|`.
    assert simulation["diverging_outputs"] == [output_name]
    gold = _replayed_outputs(simulation, "gold_outputs")
    gate = _replayed_outputs(simulation, "gate_outputs")
    assert set(gold) == {output_name}
    assert set(gate) == {output_name}
    assert "0" in gold[output_name] and "1" in gate[output_name]
    assert output_name in counterexample["diverging_outputs"]
    cycles = counterexample.get("cycles") or [counterexample]
    assert {name for cycle in cycles for name in cycle["inputs"]} == (
        {"clk", input_name, "c"} if sequential else {input_name, "c"}
    )


@pytest.mark.skipif(not HAVE_YOSYS, reason="yosys is not installed on this machine")
@pytest.mark.skipif(
    not HAVE_IVERILOG, reason="iverilog is not installed on this machine"
)
@pytest.mark.skipif(
    not HAVE_VERILATOR, reason="verilator is not installed on this machine"
)
@pytest.mark.parametrize(("input_name", "output_name"), [("a.b", "y"), ("reg", "y.z")])
def test_replay_cross_check_agrees_on_escaped_testbench(
    tmp_path, input_name, output_name
):
    """The second replay backend (Verilator, a SystemVerilog front end)
    compiles the same escaped testbench and reaches the same verdict."""
    rtl_kwargs = {"input_name": input_name, "output_name": output_name}
    _write(tmp_path / "gold.v", _rtl("&", sequential=False, **rtl_kwargs))
    _write(tmp_path / "gate.v", _rtl("|", sequential=False, **rtl_kwargs))
    request_path = _write(
        tmp_path / "r.json",
        json.dumps(
            {
                "gold": _side(["gold.v"]),
                "gate": _side(["gate.v"]),
                "sim_backend": "both",
            }
        ),
    )

    report = run_equiv(request_path)

    assert report["sim_backend"] == "both"
    assert report["counterexample"]["confirmed_by_simulation"] is True
    cross_check = report["counterexample"]["simulation_cross_check"]
    assert cross_check["engine"] == "verilator"
    assert cross_check["agreement"] == "agree"
    assert cross_check["confirmed_by_simulation"] is True
    assert cross_check["diverging_outputs"] == [output_name]
