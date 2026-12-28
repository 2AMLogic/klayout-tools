"""Generated Verilog for the counterexample replay of :mod:`klayout_tools.equiv`.

The helpers both engines' confirmation testbenches share -- Verilog identifier
spelling (:func:`_verilog_ident`) and the connection list formatter
(:func:`instance_lines`) -- and the combinational engine's single-vector
testbench (:func:`build_testbench`); the ``"yosys-sequential"`` engine's
multi-cycle testbench is :mod:`klayout_tools.equiv_seq_trace`'s own. The
identifier helper, its pattern and the reserved-word table are
:mod:`klayout_tools._verilog_identifiers`'s, bound here under the names
``equiv_seq_trace`` and ``equiv_sequential`` import them by; the ``klt
synthesize`` blackbox stub consults the same table (issue #11634). Split out
of ``equiv_replay.py`` (#11562) with behaviour and JSON output unchanged.
"""

from __future__ import annotations

from typing import Any

from klayout_tools._verilog_identifiers import (
    SIMPLE_IDENTIFIER_RE,
    VERILOG_RESERVED_WORDS,
    verilog_identifier,
)

#: Wrap connection lists well below Verilator's limit of 40,000 tokens on
#: one line (#11624). An individual connection can exceed the target width.
MAX_LINE_CHARS = 100

_INDENT = "  "
_CONTINUATION = _INDENT * 2

_SIMPLE_IDENT_RE = SIMPLE_IDENTIFIER_RE
_VERILOG_RESERVED_WORDS = VERILOG_RESERVED_WORDS
_verilog_ident = verilog_identifier


def instance_lines(head: str, connections: list[str]) -> list[str]:
    """Wrap an instance statement between complete ``.port(net)`` connections.

    Keep lists that fit on the first line. Longer lists continue on indented
    lines with commas at line ends. This preserves the whitespace inside
    connections, including the terminators of escaped identifiers.
    """
    prefix = f"{_INDENT}{head} ("
    if not connections:
        return [f"{prefix});"]

    lines: list[str] = []
    current = prefix
    for index, connection in enumerate(connections):
        piece = connection + ("," if index < len(connections) - 1 else ");")
        candidate = f"{current} {piece}" if current != prefix else f"{prefix}{piece}"
        if len(candidate) > MAX_LINE_CHARS and current != prefix:
            lines.append(current)
            current = f"{_CONTINUATION}{piece}"
        else:
            current = candidate
    lines.append(current)
    return lines


def build_testbench(counterexample: dict[str, Any]) -> str:
    """Generate a minimal Verilog testbench that drives ``gold``/``gate``
    (as written by ``write_verilog`` to the netlist) with the exact
    concrete counterexample input vector and ``$display``s both modules'
    output vectors, so :func:`klayout_tools.equiv_replay.confirm_counterexample`
    can compare them independently of the SAT solver's own report.

    Port names that are not simple, non-reserved Verilog identifiers (a
    flattened hierarchical ``a.b``, a bit-blasted ``q[0]``, a reserved word
    such as ``reg``) are emitted through :func:`_verilog_ident` so the
    generated testbench still compiles; the ``$display`` *text* keeps the
    plain, unescaped spelling, since that is what the replay parses back
    out and what keys ``diverging_outputs`` and
    ``simulation.gold_outputs``/``gate_outputs`` (issue #11562).
    """
    inputs = counterexample["inputs"]
    outputs = sorted(
        set(counterexample["gold_outputs"]) | set(counterexample["gate_outputs"])
    )

    def _tb_net(prefix: str, name: str) -> str:
        """The testbench-local net carrying ``prefix``'s copy of ``name``."""
        return _verilog_ident(f"{prefix}_{name}")

    lines = ["module equiv_tb;"]
    for name, entry in inputs.items():
        ident = _verilog_ident(name)
        width = entry["width"]
        if width == 1:
            lines.append(f"  wire {ident} = 1'b{entry['bin']};")
        else:
            lines.append(f"  wire [{width - 1}:0] {ident} = {width}'b{entry['bin']};")

    for name in outputs:
        width = counterexample["gold_outputs"].get(
            name, counterexample["gate_outputs"].get(name)
        )["width"]
        if width == 1:
            lines.append(f"  wire {_tb_net('gold', name)}, {_tb_net('gate', name)};")
        else:
            lines.append(
                f"  wire [{width - 1}:0] {_tb_net('gold', name)}, "
                f"{_tb_net('gate', name)};"
            )

    def _ports(prefix: str) -> list[str]:
        conns = []
        for name in inputs:
            ident = _verilog_ident(name)
            conns.append(f".{ident}({ident})")
        conns += [
            f".{_verilog_ident(name)}({_tb_net(prefix, name)})" for name in outputs
        ]
        return conns

    lines.extend(instance_lines("gold u_gold", _ports("gold")))
    lines.extend(instance_lines("gate u_gate", _ports("gate")))
    lines.append("  initial begin")
    lines.append("    #1;")
    for name in outputs:
        for side in ("gold", "gate"):
            lines.append(
                f'    $display("EQUIV_SIM {side} {name} %b", {_tb_net(side, name)});'
            )
    lines.append("    $finish;")
    lines.append("  end")
    lines.append("endmodule")
    return "\n".join(lines) + "\n"
