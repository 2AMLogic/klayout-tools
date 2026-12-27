"""A ``signed`` port is a port like any other to the ``yosys-sequential``
engine, and a port it cannot read is an error (issue #10963).

``write_verilog`` declares such a port ``output signed [7:0] o;``. The port
parser did not read the word, so stage 1 took the port for an internal wire
and could blacklist the comparison that defines equivalence: two designs with
different outputs ended ``"equivalent"``.

The parser tests need no external tool. The real-toolchain tests skip when
``yosys``/``iverilog`` are not on ``$PATH``.
"""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

from klayout_tools import equiv_seq_ports, equiv_sequential
from klayout_tools.equiv import EquivError, run_equiv

HAVE_YOSYS = shutil.which("yosys") is not None
HAVE_IVERILOG = shutil.which("iverilog") is not None

needs_yosys = pytest.mark.skipif(
    not HAVE_YOSYS, reason="yosys is not installed on this machine"
)
needs_iverilog = pytest.mark.skipif(
    not HAVE_IVERILOG, reason="iverilog is not installed on this machine"
)


def _netlist(tmp_path: Path, text: str) -> str:
    path = tmp_path / "netlist.v"
    path.write_text(text, encoding="utf-8")
    return str(path)


# --- flattened-netlist port declarations (no external tool) ----------------- #


#: The `write_verilog -noattr` shape of signed ports of one and several bits,
#: in all three directions. The header wraps, as Yosys wraps a long one, and
#: holds escaped names with a `)` and a `,` in them.
_SIGNED_PORT_NETLIST = """\
module gold(a, b, c, \\d.x , \\e),f , o
, p, io);
  input signed a;
  wire signed a;
  input signed [3:0] b;
  input signed [0:3] c;
  input signed \\d.x ;
  input signed [1:0] \\e),f ;
  output signed o;
  output signed [7:0] p;
  inout signed [-1:-4] io;
endmodule
"""


def test_parse_module_port_decls_reads_signed_ports(tmp_path):
    decls = equiv_seq_ports._parse_module_port_decls(
        _netlist(tmp_path, _SIGNED_PORT_NETLIST), "gold"
    )

    assert decls == {
        "a": ("input", 1),
        "b": ("input", 4),
        "c": ("input", 4),
        "d.x": ("input", 1),
        "e),f": ("input", 2),
        "o": ("output", 1),
        "p": ("output", 8),
        "io": ("inout", 4),
    }


#: Each leaves the header name `o` without a declaration the parser reads.
_UNREAD_PORT_NETLISTS = {
    "unknown-qualifier": """\
module gold(a, o);
  input a;
  output wibble [3:0] o;
endmodule
""",
    "no-declaration": """\
module gold(a, o);
  input a;
endmodule
""",
    "function-argument-only": """\
module gold(a, o);
  input a;
  function f;
    input o;
  endfunction
endmodule
""",
    "wrapped-header": """\
module gold(a
, o);
  input a;
endmodule
""",
}


@pytest.mark.parametrize("case", sorted(_UNREAD_PORT_NETLISTS))
def test_parse_module_port_decls_refuses_a_port_it_cannot_read(tmp_path, case):
    netlist_path = _netlist(tmp_path, _UNREAD_PORT_NETLISTS[case])

    with pytest.raises(EquivError, match=r"port\(s\) o of module 'gold'"):
        equiv_seq_ports._parse_module_port_decls(netlist_path, "gold")
    # Cut-point refinement stops there too: with the ports unknown it must
    # not blacklist anything.
    assert equiv_sequential._new_blacklist_candidates("", netlist_path, set()) is None


# --- real toolchain (skipif) ----------------------------------------------- #


@needs_yosys
def test_port_parser_reads_a_long_signed_header_as_yosys_writes_it(tmp_path):
    """Enough ports that ``write_verilog`` wraps the module header."""
    names = [f"p{index}" for index in range(30)]
    declarations = ", ".join(f"input signed [1:0] {name}" for name in names)
    (tmp_path / "rtl.v").write_text(
        f"module gold({declarations}, output signed o);\n"
        "  assign o = ^{p0, p29};\n"
        "endmodule\n",
        encoding="utf-8",
    )
    subprocess.run(
        ["yosys", "-q", "-p", "read_verilog rtl.v; write_verilog -noattr out.v"],
        cwd=tmp_path,
        check=True,
        capture_output=True,
    )

    decls = equiv_seq_ports._parse_module_port_decls(str(tmp_path / "out.v"), "gold")

    assert decls == {name: ("input", 2) for name in names} | {"o": ("output", 1)}


def _run_sequential_equiv(tmp_path: Path, gold_rtl: str, gate_rtl: str) -> dict:
    (tmp_path / "gold.v").write_text(gold_rtl, encoding="utf-8")
    (tmp_path / "gate.v").write_text(gate_rtl, encoding="utf-8")
    request_path = tmp_path / "req.json"
    request_path.write_text(
        json.dumps(
            {
                "engine": "yosys-sequential",
                "gold": {"sources": ["gold.v"], "top": "top"},
                "gate": {"sources": ["gate.v"], "top": "top"},
            }
        ),
        encoding="utf-8",
    )
    return run_equiv(str(request_path))


#: The issue's reproduction: the gate side zero-extends where gold
#: sign-extends, so only bits 7:4 of ``o`` can differ.
_SIGN_EXTEND_RTL = """\
module top(input clk, input [3:0] d, output signed [7:0] o);
  reg signed [3:0] q;
  always @(posedge clk) q <= d;
  assign o = q;
endmodule
"""

_SIGNED_VECTOR_RTL = """\
module top(input clk, input [3:0] d, output signed [3:0] o);
  reg [3:0] q;
  always @(posedge clk) q <= d;
  assign o = q;
endmodule
"""

_SIGNED_SCALAR_RTL = """\
module top(input clk, input signed d, output signed o);
  reg q;
  always @(posedge clk) q <= d;
  assign o = q;
endmodule
"""

_DIFFERING_SIGNED_OUTPUTS = {
    "upper-bits": (
        _SIGN_EXTEND_RTL,
        _SIGN_EXTEND_RTL.replace("reg signed [3:0] q;", "reg [3:0] q;"),
    ),
    "all-bits": (
        _SIGNED_VECTOR_RTL,
        _SIGNED_VECTOR_RTL.replace("assign o = q;", "assign o = ~q;"),
    ),
    "one-bit": (
        _SIGNED_SCALAR_RTL,
        _SIGNED_SCALAR_RTL.replace("assign o = q;", "assign o = ~q;"),
    ),
}


@needs_yosys
@pytest.mark.parametrize("case", sorted(_DIFFERING_SIGNED_OUTPUTS))
def test_differing_signed_output_is_a_counterexample(tmp_path, case):
    """Before the fix ``upper-bits`` was ``"equivalent"`` and the other two
    lost every ``$equiv`` cell to cut-point refinement."""
    report = _run_sequential_equiv(tmp_path, *_DIFFERING_SIGNED_OUTPUTS[case])

    assert report["status"] == "counterexample", report["diagnostics"]
    assert report["counterexample"]["diverging_outputs"] == ["o"]


#: The two sides differ exactly when ``d[2]`` is 1. Both read their register
#: input through the same kind of expression, so the replayed difference is
#: the designs' own.
_SIGNED_INPUT_GOLD_RTL = """\
module top(input clk, input signed [3:0] d, output signed [3:0] o);
  reg [3:0] q;
  always @(posedge clk) q <= d ^ {d[1], 3'b000};
  assign o = q;
endmodule
"""

_SIGNED_INPUT_GATE_RTL = _SIGNED_INPUT_GOLD_RTL.replace("{d[1],", "{d[1] | d[2],")


@needs_yosys
@needs_iverilog
def test_signed_input_is_driven_in_the_replay(tmp_path):
    """An unread signed input was left unconnected, and the replay compared
    outputs computed from ``z``."""
    report = _run_sequential_equiv(
        tmp_path, _SIGNED_INPUT_GOLD_RTL, _SIGNED_INPUT_GATE_RTL
    )

    assert report["status"] == "counterexample", report["diagnostics"]
    counterexample = report["counterexample"]
    assert counterexample["confirmed_by_simulation"] is True
    replayed = counterexample["simulation"]["cycles"]
    for cycle in replayed:
        assert "z" not in cycle["gold_outputs"]["o"] + cycle["gate_outputs"]["o"]
    differences = {
        int(cycle["gold_outputs"]["o"], 2) ^ int(cycle["gate_outputs"]["o"], 2)
        for cycle in replayed
        if cycle["diverging_outputs"]
    }
    assert differences == {0b1000}


@needs_yosys
@pytest.mark.parametrize(
    "rtl",
    [_SIGN_EXTEND_RTL, _SIGNED_SCALAR_RTL, _SIGNED_INPUT_GOLD_RTL],
    ids=["sign-extend", "one-bit", "signed-input"],
)
def test_equal_designs_with_signed_ports_are_equivalent(tmp_path, rtl):
    report = _run_sequential_equiv(tmp_path, rtl, rtl)

    assert report["status"] == "equivalent", report["diagnostics"]
