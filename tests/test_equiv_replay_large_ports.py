"""Tests for the generated counterexample-replay testbench of ``klt equiv``
on a design with many one-bit ports (issue #11624).

Both engines' testbenches put each ``gold``/``gate`` instance's whole
connection list on one line. At a few thousand ports Verilator's
preprocessor refuses that line (``Too many preprocessor tokens on a line
(>40000)``), so a ``sim_backend: "verilator"`` replay of such a
counterexample could not compile at all. The list is now wrapped
(:mod:`klayout_tools.equiv_replay_testbench`). The token-count tests need no
Verilator; the replay tests at the end run only where the backend is
installed.
"""

from __future__ import annotations

import re
import shutil
from pathlib import Path

import pytest

from klayout_tools import equiv_replay, equiv_replay_testbench, equiv_seq_trace

HAVE_VERILATOR = shutil.which("verilator") is not None
HAVE_IVERILOG = shutil.which("iverilog") is not None

#: One-bit input ports in the issue's reproduction.
MANY_PORTS = 20_000

#: Verilator's own preprocessor limit, spelled out here so the assertion is
#: against the documented threshold, not the module's copy of it.
VERILATOR_MAX_TOKENS_PER_LINE = 40_000

#: One Verilog preprocessor token: an escaped identifier, a based literal
#: (one token at any width), an identifier, a number, a string, or one
#: punctuation mark -- the count Verilator's error refers to.
_TOKEN_RE = re.compile(
    r"\\[^\s]+"
    r"|\d+'[sS]?[bBoOdDhH][0-9a-fA-FxXzZ_?]+"
    r"|[A-Za-z_$][A-Za-z0-9_$]*"
    r"|\d+"
    r'|"[^"]*"'
    r"|\S"
)


def _max_tokens_per_line(source: str) -> int:
    return max(len(_TOKEN_RE.findall(line)) for line in source.splitlines())


def _many_port_counterexample() -> tuple[list[str], dict]:
    # Include a reserved word to exercise identifier escaping and wrapping
    # together in both testbench generators and in the live replay.
    names = ["reg", *(f"a{i}" for i in range(1, MANY_PORTS))]
    counterexample = {
        "inputs": {name: {"width": 1, "bin": "0"} for name in names},
        "gold_outputs": {"y": {"width": 1, "bin": "0"}},
        "gate_outputs": {"y": {"width": 1, "bin": "1"}},
        "diverging_outputs": [],
        "confirmed_by_simulation": None,
        "simulation": None,
    }
    return names, counterexample


def _many_port_testbench(sequential: bool) -> str:
    names, counterexample = _many_port_counterexample()
    if not sequential:
        return equiv_replay.build_testbench(counterexample)
    ports = {name: "input" for name in names}
    ports["y"] = "output"
    return equiv_seq_trace._build_sequential_testbench(
        {"cycles": [{"time": 1, **counterexample}]}, ports
    )


# --- the generated text (no simulator needed) -------------------------------- #


@pytest.mark.parametrize("sequential", [False, True])
def test_many_port_testbench_stays_under_verilator_token_limit(sequential):
    source = _many_port_testbench(sequential)

    assert _max_tokens_per_line(source) <= VERILATOR_MAX_TOKENS_PER_LINE
    assert max(len(line) for line in source.splitlines()) <= (
        equiv_replay_testbench.MAX_LINE_CHARS
    )
    # Every connection is still made, on both instances.
    last_plain_port = f"a{MANY_PORTS - 1}"
    assert source.count(f".{last_plain_port}({last_plain_port})") == 2
    assert source.count(r".\reg (\reg )") == 2


def test_short_connection_list_stays_on_one_line_as_before():
    """A design of a few ports gets the byte-for-byte testbench every
    generated file before #11624 had."""
    counterexample = {
        "inputs": {
            "a": {"width": 1, "bin": "0"},
            "b": {"width": 1, "bin": "1"},
        },
        "gold_outputs": {"y": {"width": 1, "bin": "0"}},
        "gate_outputs": {"y": {"width": 1, "bin": "1"}},
    }
    lines = equiv_replay.build_testbench(counterexample).splitlines()

    assert "  gold u_gold (.a(a), .b(b), .y(gold_y));" in lines
    assert "  gate u_gate (.a(a), .b(b), .y(gate_y));" in lines


def test_wrapped_instance_is_the_same_statement():
    """Wrapping only inserts line breaks: the statement rejoined is the
    one-line spelling, so nothing about the replay changed but the layout."""
    connections = [f".p{i}(p{i})" for i in range(500)]

    lines = equiv_replay_testbench.instance_lines("gold u_gold", connections)

    assert len(lines) > 1
    assert all(len(line) <= equiv_replay_testbench.MAX_LINE_CHARS for line in lines)
    assert " ".join(line.strip() for line in lines) == (
        f"gold u_gold ({', '.join(connections)});"
    )


def test_instance_without_connections_and_oversized_single_connection():
    assert equiv_replay_testbench.instance_lines("gold u_gold", []) == [
        "  gold u_gold ();"
    ]
    # A single connection longer than the width cannot be split; it gets a
    # line of its own rather than being dropped or broken.
    long_connection = f".{'p' * 150}({'p' * 150})"
    lines = equiv_replay_testbench.instance_lines(
        "gold u_gold", [".a(a)", long_connection, ".b(b)"]
    )
    assert " ".join(line.strip() for line in lines) == (
        f"gold u_gold (.a(a), {long_connection}, .b(b));"
    )
    assert lines[1].strip() == long_connection + ","


# --- the replay itself (real backend) --------------------------------------- #


def _wrapped(items: list[str], indent: str = "", width: int = 118) -> str:
    """``items`` as a comma-separated Verilog list wrapped to ``width``, the
    way Yosys ``write_verilog`` wraps a long port list."""
    lines: list[str] = []
    current = indent
    for index, item in enumerate(items):
        piece = item + ("," if index < len(items) - 1 else "")
        if current != indent and len(current) + 1 + len(piece) > width:
            lines.append(current)
            current = indent
        current = f"{current} {piece}" if current != indent else f"{indent}{piece}"
    lines.append(current)
    return "\n".join(lines)


def _many_port_netlist(path: Path, names: list[str]) -> str:
    """A flattened ``gold``/``gate`` pair with the one-bit inputs ``names``
    that differs on ``y`` for ``reg = 0``: ``gold`` buffers ``reg``, ``gate``
    inverts it. Every other input is untouched, as a flattened netlist of a
    cone-of-logic would still declare it."""
    declared_names = [r"\reg " if name == "reg" else name for name in names]
    ports = _wrapped([*declared_names, "y"])
    inputs = _wrapped(declared_names, "  ")
    netlist_path = path / "netlist.v"
    netlist_path.write_text(
        f"module gold({ports});\n  input {inputs};\n  output y;\n"
        "  assign y = \\reg ;\nendmodule\n"
        f"module gate({ports});\n  input {inputs};\n  output y;\n"
        "  assign y = ~\\reg ;\nendmodule\n",
        encoding="utf-8",
    )
    return str(netlist_path)


def _replay_many_port_counterexample(tmp_path: Path, sim_backend: str) -> dict:
    _, counterexample = _many_port_counterexample()
    diagnostics: list[dict] = []
    equiv_replay.confirm_counterexample(
        counterexample=counterexample,
        netlist_path=_many_port_netlist(tmp_path, list(counterexample["inputs"])),
        output_dir=str(tmp_path),
        diagnostics=diagnostics,
        sim_backend=sim_backend,
        request_doc={},
        request_dir=str(tmp_path),
    )
    assert diagnostics == []
    return counterexample


@pytest.mark.skipif(not HAVE_VERILATOR, reason="verilator is not installed")
def test_many_port_replay_compiles_and_confirms_under_verilator(tmp_path):
    counterexample = _replay_many_port_counterexample(tmp_path, "verilator")

    assert counterexample["confirmed_by_simulation"] is True
    assert counterexample["simulation"]["engine"] == "verilator"
    assert counterexample["simulation"]["diverging_outputs"] == ["y"]


@pytest.mark.skipif(not HAVE_IVERILOG, reason="iverilog is not installed")
def test_many_port_replay_compiles_and_confirms_under_iverilog(tmp_path):
    counterexample = _replay_many_port_counterexample(tmp_path, "iverilog")

    assert counterexample["confirmed_by_simulation"] is True
    assert counterexample["simulation"]["engine"] == "icarus"
    assert counterexample["simulation"]["diverging_outputs"] == ["y"]
