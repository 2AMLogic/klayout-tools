"""The ``yosys-sequential`` counterexample replay drives each step's clock
before the step's other inputs (issue #10948).

The solver's ``clk2fflogic`` model holds, at step ``t``, the state that the
clock edge between step ``t - 1`` and step ``t`` produced from the *data of
step ``t - 1``*. ``_build_sequential_testbench`` drove every input of a step
in one time step, so the edge sampled that same step's data -- or the
preceding step's, by the simulator's ordering of the register's ``always``
block against the logic feeding it. A genuine counterexample then did not
reproduce (``inconclusive``, ``counterexample_not_reproduced``), or under
``sim_backend: "both"`` the two backends disagreed.

The generated-text tests and the mocked confirmation need no external tool.
Which inputs are clocks is ``tests/test_equiv_seq_clock_ports.py``; the
real-toolchain regressions are in
``tests/test_equiv_seq_replay_order_toolchain.py``.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from klayout_tools import equiv_replay, equiv_seq_trace


def _entry(bin_str: str) -> dict:
    return {"bin": bin_str, "width": len(bin_str), "value": int(bin_str, 2)}


def _cycle(time: int, inputs: dict, gold: str, gate: str, diverging=()) -> dict:
    return {
        "time": time,
        "inputs": {name: _entry(value) for name, value in inputs.items()},
        "gold_outputs": {"q": _entry(gold)},
        "gate_outputs": {"q": _entry(gate)},
        "diverging_outputs": list(diverging),
    }


def _counterexample(cycles: list[dict]) -> dict:
    return {
        "cycles": cycles,
        "diverging_outputs": ["q"],
        "first_diverging_cycle": 2,
        "confirmed_by_simulation": None,
        "simulation": None,
        "simulation_cross_check": None,
    }


#: The solver's trace for the issue's one-bit reproduction: cycle 1 holds
#: ``d = en = 1``, the edge of cycle 2 loads them, and gold and gate differ
#: from there on.
_ONE_BIT_TRACE = [
    _cycle(1, {"clk": "0", "d": "1", "en": "1"}, "0", "0"),
    _cycle(2, {"clk": "1", "d": "0", "en": "0"}, "1", "0", ["q"]),
    _cycle(3, {"clk": "0", "d": "0", "en": "0"}, "1", "0", ["q"]),
    _cycle(4, {"clk": "0", "d": "0", "en": "0"}, "1", "0", ["q"]),
]

_ONE_BIT_PORTS = {"clk": "input", "d": "input", "en": "input", "q": "output"}

_GOLD_1 = '    $display("EQUIV_SIM_CYCLE 1 gold q %b", gold_q);'
_GATE_1 = '    $display("EQUIV_SIM_CYCLE 1 gate q %b", gate_q);'


def _initial_block(testbench: str) -> list[str]:
    lines = testbench.splitlines()
    start = lines.index("  initial begin")
    return lines[start + 1 : lines.index("    $finish;")]


# --- generated testbench text ----------------------------------------------- #


def test_sequential_testbench_drives_the_clock_before_the_data():
    block = _initial_block(
        equiv_seq_trace._build_sequential_testbench(
            _counterexample(_ONE_BIT_TRACE), _ONE_BIT_PORTS, clock_inputs={"clk"}
        )
    )

    assert block[:14] == [
        "    clk = 1'b0;",
        "    #1;",
        "    d = 1'b1;",
        "    en = 1'b1;",
        "    #1;",
        _GOLD_1,
        _GATE_1,
        "    clk = 1'b1;",
        "    #1;",
        "    d = 1'b0;",
        "    en = 1'b0;",
        "    #1;",
        '    $display("EQUIV_SIM_CYCLE 2 gold q %b", gold_q);',
        '    $display("EQUIV_SIM_CYCLE 2 gate q %b", gate_q);',
    ]


@pytest.mark.parametrize(
    ("first_clk", "declaration"),
    [("0", "  reg clk = 1'b0;"), ("1", "  reg clk = 1'b1;")],
)
def test_sequential_testbench_declares_only_its_clocks_with_an_initial_level(
    first_clk, declaration
):
    """A clock ``reg`` starts at the level its first step records, so that
    step is no edge: the solver's model has a first-step edge load nothing.
    A declaration initializer sets the net before any process starts, so no
    simulator sees a transition onto it; every other ``reg`` is unchanged."""
    trace = [_cycle(1, {"clk": first_clk, "d": "1", "en": "1"}, "0", "0")]
    trace += _ONE_BIT_TRACE[1:]
    testbench = equiv_seq_trace._build_sequential_testbench(
        _counterexample(trace), _ONE_BIT_PORTS, clock_inputs={"clk"}
    )

    assert testbench.splitlines()[:4] == [
        "module equiv_tb;",
        declaration,
        "  reg d;",
        "  reg en;",
    ]


@pytest.mark.parametrize("clock_inputs", [frozenset(), {"gclk"}])
def test_sequential_testbench_without_a_clock_drives_a_step_together(clock_inputs):
    """No port the replay was told is a clock (a gated clock, or none at
    all): every input of a step is driven together, as before."""
    testbench = equiv_seq_trace._build_sequential_testbench(
        _counterexample(_ONE_BIT_TRACE), _ONE_BIT_PORTS, clock_inputs=clock_inputs
    )

    assert "  reg clk;" in testbench.splitlines()
    assert _initial_block(testbench)[:6] == [
        "    clk = 1'b0;",
        "    d = 1'b1;",
        "    en = 1'b1;",
        "    #1;",
        _GOLD_1,
        _GATE_1,
    ]


def test_sequential_testbench_drives_a_multibit_clock_and_skips_a_missing_entry():
    """A clock is declared and driven at its width. A step that records no
    value for it leaves the clock holding its level, and the clock starts at
    the first level a step does record."""
    trace = [
        _cycle(1, {"d": "1"}, "0", "0"),
        _cycle(2, {"clk": "10", "d": "0"}, "1", "0", ["q"]),
    ]

    testbench = equiv_seq_trace._build_sequential_testbench(
        _counterexample(trace),
        {"clk": "input", "d": "input", "q": "output"},
        clock_inputs={"clk"},
    )

    assert "  reg [1:0] clk = 2'b10;" in testbench.splitlines()
    assert _initial_block(testbench)[:9] == [
        "    #1;",
        "    d = 1'b1;",
        "    #1;",
        _GOLD_1,
        _GATE_1,
        "    clk = 2'b10;",
        "    #1;",
        "    d = 1'b0;",
        "    #1;",
    ]


def test_sequential_testbench_leaves_an_unrecorded_clock_undeclared_and_undriven():
    """A clock no step records a value for gets no initial level and no
    assignment; its phase is still the delay that keeps the step's shape."""
    testbench = equiv_seq_trace._build_sequential_testbench(
        _counterexample([_cycle(1, {"d": "1"}, "0", "0")]),
        {"clk": "input", "d": "input", "q": "output"},
        clock_inputs={"clk"},
    )

    assert "  reg clk;" in testbench.splitlines()
    assert _initial_block(testbench)[:3] == ["    #1;", "    d = 1'b1;", "    #1;"]


# --- through the confirmation (mocked replay) ------------------------------- #


def _capture_testbench(monkeypatch) -> dict:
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
    return written


def _confirm(tmp_path, monkeypatch, netlist_text: str, ports: dict, cycles) -> str:
    written = _capture_testbench(monkeypatch)
    netlist_path = tmp_path / "netlist.v"
    netlist_path.write_text(netlist_text, encoding="utf-8")

    equiv_seq_trace._confirm_sequential_counterexample(
        counterexample=_counterexample(cycles),
        ports=ports,
        netlist_path=str(netlist_path),
        output_dir=str(tmp_path),
        diagnostics=[],
        request_doc={},
        request_dir=str(tmp_path),
    )
    return written["equiv_seq_tb"]


def test_confirmation_drives_the_clocks_the_netlist_names(tmp_path, monkeypatch):
    """The clocks reach the builder through the confirmation, the only
    caller that has the netlist: the clock is declared at zero and driven
    first, the asynchronous reset is driven after it with the data."""
    testbench = _confirm(
        tmp_path,
        monkeypatch,
        "module gold(clk, rst, d, q);\n"
        "  input clk;\n"
        "  input rst;\n"
        "  input d;\n"
        "  output q;\n"
        "  reg q;\n"
        "  always @(posedge clk, posedge rst)\n"
        "    if (rst) q <= 1'h0;\n"
        "    else q <= d;\n"
        "endmodule\n",
        {"clk": "input", "rst": "input", "d": "input", "q": "output"},
        [_cycle(1, {"clk": "0", "rst": "1", "d": "1"}, "0", "0")],
    )

    assert testbench.splitlines()[1:4] == [
        "  reg clk = 1'b0;",
        "  reg d;",
        "  reg rst;",
    ]
    assert _initial_block(testbench)[:5] == [
        "    clk = 1'b0;",
        "    #1;",
        "    d = 1'b1;",
        "    rst = 1'b1;",
        "    #1;",
    ]


def test_confirmation_drives_a_step_together_when_no_port_is_a_clock(
    tmp_path, monkeypatch
):
    testbench = _confirm(
        tmp_path,
        monkeypatch,
        "module gold(clk, d, o);\n"
        "  input clk;\n"
        "  input [3:0] d;\n"
        "  output [3:0] o;\n"
        "  assign o = d;\n"
        "endmodule\n",
        _ONE_BIT_PORTS,
        _ONE_BIT_TRACE[:1],
    )

    assert "  reg clk;" in testbench.splitlines()
    assert _initial_block(testbench)[:4] == [
        "    clk = 1'b0;",
        "    d = 1'b1;",
        "    en = 1'b1;",
        "    #1;",
    ]
