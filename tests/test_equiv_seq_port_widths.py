"""The ``yosys-sequential`` counterexample replay declares every testbench
net at its port's full width (issue #10930).

``_build_sequential_testbench`` declared each input ``reg`` and each
``gold_``/``gate_`` output ``wire`` one bit wide, whatever the port's width.
The replay then drove only bit 0 of a multi-bit input and displayed only
bit 0 of a multi-bit output, so a genuine solver counterexample whose
divergence lived above bit 0 never reproduced: ``klt equiv`` reported
``"inconclusive"`` with a ``counterexample_not_reproduced`` warning.

The generated-text tests need no external tool. The real-toolchain
tests skip when ``yosys``/``iverilog`` (and, for the ``both`` replay
backend, ``verilator``) are not on ``$PATH``.

Kept out of ``tests/test_equiv.py``, which is at its recorded size cap.
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest

from klayout_tools import (
    equiv_replay,
    equiv_seq_ports,
    equiv_seq_trace,
    equiv_sequential,
)
from klayout_tools.equiv import EquivError, run_equiv

HAVE_YOSYS = shutil.which("yosys") is not None
HAVE_IVERILOG = shutil.which("iverilog") is not None
HAVE_VERILATOR = shutil.which("verilator") is not None


# --- generated testbench text (no external tool) ---------------------------- #


def _entry(bin_str: str) -> dict:
    return {"bin": bin_str, "width": len(bin_str), "value": int(bin_str, 2)}


def _netlist(tmp_path: Path, text: str) -> str:
    path = tmp_path / "netlist.v"
    path.write_text(text, encoding="utf-8")
    return str(path)


def _counterexample(cycles: list[dict]) -> dict:
    return {
        "cycles": cycles,
        "diverging_outputs": ["o"],
        "first_diverging_cycle": 1,
        "confirmed_by_simulation": None,
        "simulation": None,
        "simulation_cross_check": None,
    }


#: The solver's own first cycle for the issue's reproduction: a 1-bit clock,
#: a 4-bit input and a 4-bit output that differs from gold in bit 1.
_FLIPPED_BIT1_CYCLE = {
    "time": 1,
    "inputs": {"clk": _entry("0"), "d": _entry("0101")},
    "gold_outputs": {"o": _entry("0000")},
    "gate_outputs": {"o": _entry("0010")},
    "diverging_outputs": ["o"],
}


def test_sequential_testbench_declares_multibit_nets_at_full_width():
    testbench = equiv_seq_trace._build_sequential_testbench(
        _counterexample([_FLIPPED_BIT1_CYCLE]),
        {"clk": "input", "d": "input", "o": "output"},
        {"clk": 1, "d": 4, "o": 4},
    )

    assert testbench.splitlines()[:4] == [
        "module equiv_tb;",
        "  reg clk;",
        "  reg [3:0] d;",
        "  wire [3:0] gold_o, gate_o;",
    ]
    # The drive and the display already carried the whole vector; only the
    # declarations used to truncate them to bit 0.
    assert "    d = 4'b0101;" in testbench
    assert '$display("EQUIV_SIM_CYCLE 1 gold o %b", gold_o);' in testbench


@pytest.mark.parametrize(
    ("direction", "name", "width", "declaration"),
    [
        ("input", "unused", 2, "  reg [1:0] unused;"),
        ("output", "idle", 8, "  wire [7:0] gold_idle, gate_idle;"),
    ],
)
def test_sequential_testbench_falls_back_to_declared_port_width(
    direction, name, width, declaration
):
    """A port no replayed cycle has an entry for is declared at the width
    the flattened netlist declares the port itself."""
    testbench = equiv_seq_trace._build_sequential_testbench(
        _counterexample([_FLIPPED_BIT1_CYCLE]),
        {"clk": "input", "d": "input", "o": "output", name: direction},
        {"clk": 1, "d": 4, "o": 4, name: width},
    )

    assert declaration in testbench.splitlines()


def test_sequential_testbench_declares_width_on_escaped_identifiers():
    """A port name that is not a simple identifier (a flattened ``d.x``, a
    bit-blasted ``q[0]``) is still an escaped identifier with the range in
    front of it, whitespace-terminated as before (issue #1999)."""
    cycle = {
        "time": 1,
        "inputs": {"d.x": _entry("1010")},
        "gold_outputs": {"q[0]": _entry("01")},
        "gate_outputs": {"q[0]": _entry("11")},
        "diverging_outputs": ["q[0]"],
    }

    testbench = equiv_seq_trace._build_sequential_testbench(
        _counterexample([cycle]),
        {"d.x": "input", "q[0]": "output", "r.x": "output"},
        {"d.x": 4, "q[0]": 2, "r.x": 8},
    )

    assert testbench.splitlines()[1:4] == [
        "  reg [3:0] \\d.x ;",
        "  wire [1:0] \\gold_q[0] , \\gate_q[0] ;",
        "  wire [7:0] \\gold_r.x , \\gate_r.x ;",
    ]


@pytest.mark.parametrize("port_widths", [None, {"clk": 1, "d": 1, "o": 8}])
def test_sequential_testbench_takes_the_width_a_cycle_records(port_widths):
    """The width a cycle records for a port stands alone when no declared
    width is passed, and wins over a different declared one."""
    testbench = equiv_seq_trace._build_sequential_testbench(
        _counterexample([_FLIPPED_BIT1_CYCLE]),
        {"clk": "input", "d": "input", "o": "output"},
        port_widths,
    )

    assert testbench.splitlines()[1:4] == [
        "  reg clk;",
        "  reg [3:0] d;",
        "  wire [3:0] gold_o, gate_o;",
    ]


def test_sequential_testbench_keeps_one_bit_nets_when_no_width_is_known():
    """No declared width and no entry to read one from leaves the net one
    bit wide, the shape every 1-bit design already replayed under."""
    testbench = equiv_seq_trace._build_sequential_testbench(
        _counterexample([]), {"q": "output"}
    )

    assert "  wire gold_q, gate_q;" in testbench.splitlines()


def test_confirmation_writes_the_full_width_testbench_to_disk(tmp_path, monkeypatch):
    """The declared widths reach the builder through the confirmation, the
    only caller that has the netlist: what the replay compiles declares
    every net of the issue's reproduction at four bits."""
    written = {}

    def _fake_replay(
        *, backend, netlist_path, tb_path, output_dir, stem, request_doc, request_dir
    ):
        written[stem] = Path(tb_path).read_text(encoding="utf-8")
        return ("", None, {})

    monkeypatch.setattr(equiv_replay, "run_replay_backend", _fake_replay)
    monkeypatch.setattr(
        equiv_replay, "sim_backend_version", lambda backend, binary=None: "0.0"
    )
    netlist_path = _netlist(
        tmp_path,
        "module gold(clk, d, o);\n"
        "  input clk;\n"
        "  input [3:0] d;\n"
        "  output [3:0] o;\n"
        "endmodule\n",
    )

    equiv_seq_trace._confirm_sequential_counterexample(
        counterexample=_counterexample([_FLIPPED_BIT1_CYCLE]),
        ports={"clk": "input", "d": "input", "o": "output"},
        netlist_path=netlist_path,
        output_dir=str(tmp_path),
        diagnostics=[],
        request_doc={},
        request_dir=str(tmp_path),
    )

    assert written["equiv_seq_tb"].splitlines()[1:4] == [
        "  reg clk;",
        "  reg [3:0] d;",
        "  wire [3:0] gold_o, gate_o;",
    ]


# --- flattened-netlist port declarations (no external tool) ----------------- #


#: A `write_verilog -noattr` shape with every kind of range: none, descending,
#: ascending, escaped and -- which `write_verilog` never emits, but must not
#: turn a port invisible -- not two integer literals. `gate` comes first, so
#: the parser also has to pass over the other module.
_PORT_DECL_NETLIST = """\
module gate(a);
  input a;
endmodule
module gold(clk, a, b, p, \\q.x , \\top/u1/z );
  input clk;
  input [3:0] a;
  output [0:3] b;
  input [WIDTH-1:0] p;
  output [1:0] \\q.x ;
  inout \\top/u1/z ;
  wire [3:0] n1;
  function [3:0] _14_;
    input [7:0] a;
    output [1:0] s;
  endfunction
endmodule
"""


def test_parse_module_port_decls_records_direction_and_width(tmp_path):
    decls = equiv_seq_ports._parse_module_port_decls(
        _netlist(tmp_path, _PORT_DECL_NETLIST), "gold"
    )

    assert decls == {
        "clk": ("input", 1),
        "a": ("input", 4),
        "b": ("output", 4),
        "p": ("input", 1),
        "q.x": ("output", 2),
        "top/u1/z": ("inout", 1),
    }


def test_parse_module_ports_still_returns_directions_only(tmp_path):
    """The historical contract, through the historical import path:
    ``{port_name: direction}``, nothing else."""
    ports = equiv_sequential._parse_module_ports(
        _netlist(tmp_path, _PORT_DECL_NETLIST), "gold"
    )

    assert ports == {
        "clk": "input",
        "a": "input",
        "b": "output",
        "p": "input",
        "q.x": "output",
        "top/u1/z": "inout",
    }


def test_parse_module_port_decls_unreadable_netlist_is_an_error(tmp_path):
    with pytest.raises(EquivError, match="could not read generated netlist"):
        equiv_seq_ports._parse_module_port_decls(str(tmp_path / "missing.v"), "gold")


def test_declared_port_widths_follow_the_netlist(tmp_path):
    assert equiv_seq_trace._declared_port_widths(
        _netlist(tmp_path, _PORT_DECL_NETLIST)
    ) == {"clk": 1, "a": 4, "b": 4, "p": 1, "q.x": 2, "top/u1/z": 1}


def test_declared_port_widths_unreadable_netlist_is_empty(tmp_path):
    """The replay compiles the netlist itself and reports the failure; the
    declared widths are only the fallback for nets without an entry."""
    assert equiv_seq_trace._declared_port_widths(str(tmp_path / "missing.v")) == {}


# --- real toolchain (skipif) ----------------------------------------------- #


#: Gold and gate hold the same 4-bit register, the issue's reproduction.
_SEQ_MULTIBIT_GOLD_RTL = """\
module top(input clk, input [3:0] d, output [3:0] o);
  reg [3:0] q;
  always @(posedge clk) q <= d;
  assign o = q;
endmodule
"""

#: Gate flips bit 1 of the output: the two sides can never agree above bit
#: 0 of ``o``, and always agree on bit 0.
_SEQ_MULTIBIT_OUTPUT_FLIP_RTL = _SEQ_MULTIBIT_GOLD_RTL.replace(
    "assign o = q;", "assign o = q ^ 4'b0010;"
)

#: Gate flips bit 3 of the register input while bit 2 of ``d`` is set too,
#: so the two sides differ exactly when ``d[2]`` is 1, whatever bit 0 says.
#: A replay that drives bit 0 of ``d`` alone sees them agree on every cycle.
#: Both sides read their register input through the same kind of expression,
#: so the replayed difference is the designs' own, bit 3 of ``o`` and no
#: other bit.
_SEQ_MULTIBIT_INPUT_GATED_GOLD_RTL = """\
module top(input clk, input [3:0] d, output [3:0] o);
  reg [3:0] q;
  always @(posedge clk) q <= d ^ {d[1], 3'b000};
  assign o = q;
endmodule
"""

_SEQ_MULTIBIT_INPUT_GATED_GATE_RTL = """\
module top(input clk, input [3:0] d, output [3:0] o);
  reg [3:0] q;
  always @(posedge clk) q <= d ^ {d[1] | d[2], 3'b000};
  assign o = q;
endmodule
"""


def _run_sequential_equiv(
    tmp_path: Path, gold_rtl: str, gate_rtl: str, **request_extra
) -> dict:
    (tmp_path / "gold.v").write_text(gold_rtl, encoding="utf-8")
    (tmp_path / "gate.v").write_text(gate_rtl, encoding="utf-8")
    request_path = tmp_path / "req.json"
    request_path.write_text(
        json.dumps(
            {
                "engine": "yosys-sequential",
                "gold": {"sources": ["gold.v"], "top": "top"},
                "gate": {"sources": ["gate.v"], "top": "top"},
                **request_extra,
            }
        ),
        encoding="utf-8",
    )
    return run_equiv(str(request_path))


def _assert_replay_shows(report: dict, difference: int) -> dict:
    """The issue's acceptance bar: a solver counterexample that diverges
    only above bit 0 of a multi-bit output is ``"counterexample"``,
    confirmed by a replay that saw all four bits of ``o`` -- so every
    replayed difference is exactly ``difference``, and bit 0 never
    differs."""
    assert report["status"] == "counterexample", report["diagnostics"]
    assert "counterexample_not_reproduced" not in {
        diag["code"] for diag in report["diagnostics"]
    }
    counterexample = report["counterexample"]
    assert counterexample["diverging_outputs"] == ["o"]
    assert counterexample["confirmed_by_simulation"] is True
    simulation = counterexample["simulation"]
    assert simulation["engine"] == "icarus"
    assert simulation["diverging_outputs"] == ["o"]
    replayed = simulation["cycles"]
    assert all(len(cycle["gold_outputs"]["o"]) == 4 for cycle in replayed)
    differences = [
        int(cycle["gold_outputs"]["o"], 2) ^ int(cycle["gate_outputs"]["o"], 2)
        for cycle in replayed
        if cycle["diverging_outputs"]
    ]
    assert differences
    assert set(differences) == {difference}
    return counterexample


@pytest.mark.skipif(not HAVE_YOSYS, reason="yosys is not installed on this machine")
@pytest.mark.skipif(
    not HAVE_IVERILOG, reason="iverilog is not installed on this machine"
)
def test_sequential_multibit_output_counterexample_is_simulation_confirmed(
    tmp_path,
):
    """The issue's reproduction: bit 1 of a 4-bit output flips, so before
    the fix the one-bit ``wire gold_o, gate_o`` never showed the
    difference and the run was ``"inconclusive"``."""
    report = _run_sequential_equiv(
        tmp_path, _SEQ_MULTIBIT_GOLD_RTL, _SEQ_MULTIBIT_OUTPUT_FLIP_RTL
    )

    _assert_replay_shows(report, difference=0b0010)


@pytest.mark.skipif(not HAVE_YOSYS, reason="yosys is not installed on this machine")
@pytest.mark.skipif(
    not HAVE_IVERILOG, reason="iverilog is not installed on this machine"
)
def test_sequential_counterexample_needing_upper_input_bit_is_confirmed(tmp_path):
    """The divergence depends on bit 2 of a 4-bit input: before the fix the
    one-bit ``reg d`` delivered bit 0 only, the two sides always agreed,
    and the run was ``"inconclusive"``."""
    report = _run_sequential_equiv(
        tmp_path, _SEQ_MULTIBIT_INPUT_GATED_GOLD_RTL, _SEQ_MULTIBIT_INPUT_GATED_GATE_RTL
    )

    counterexample = _assert_replay_shows(report, difference=0b1000)
    # The solver could only reach the difference through the upper input
    # bit, and the replay drove it.
    assert any(
        cycle["inputs"]["d"]["value"] & 0b0100 for cycle in counterexample["cycles"]
    )


@pytest.mark.skipif(not HAVE_YOSYS, reason="yosys is not installed on this machine")
@pytest.mark.skipif(
    not HAVE_IVERILOG, reason="iverilog is not installed on this machine"
)
@pytest.mark.skipif(
    not HAVE_VERILATOR, reason="verilator is not installed on this machine"
)
def test_sequential_multibit_replay_backends_agree(tmp_path):
    """The widened declarations compile and mean the same thing under the
    2-state cross-check backend: same verdict, and every replayed-bit
    mismatch confined to the declared start-state gap."""
    report = _run_sequential_equiv(
        tmp_path,
        _SEQ_MULTIBIT_GOLD_RTL,
        _SEQ_MULTIBIT_OUTPUT_FLIP_RTL,
        sim_backend="both",
    )

    counterexample = _assert_replay_shows(report, difference=0b0010)
    cross_check = counterexample["simulation_cross_check"]
    assert cross_check["engine"] == "verilator"
    assert cross_check["agreement"] == "agree"
    assert cross_check["diverging_outputs"] == ["o"]
    assert all(
        entry["explained_by"] == "two_state_backend"
        for entry in cross_check["output_mismatches"]
    )
