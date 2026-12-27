"""The ``yosys-sequential`` counterexample replay, against the real
toolchain, reproduces the counterexamples the issue's drive order lost
(issue #10948).

Each test replays the solver's own trace and checks that, from the first
diverging cycle on, every replayed cycle is the solver's: each edge loaded
the *preceding* step's data. Under the old drive order the same step's data
was loaded instead, and these traces showed no divergence at all or made the
two replay backends disagree.

The tests skip when ``yosys``/``iverilog`` (and, for ``both``, ``verilator``)
are not on ``$PATH``.
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest

from klayout_tools.cli import main
from klayout_tools.equiv import run_equiv

HAVE_YOSYS = shutil.which("yosys") is not None
HAVE_IVERILOG = shutil.which("iverilog") is not None
HAVE_VERILATOR = shutil.which("verilator") is not None


#: The issue's one-bit reproduction: gate inverts the register input when
#: ``en`` is set, and the solver's trace changes ``d`` and ``en`` in the
#: same step as the clock edge.
_ONE_BIT_GOLD_RTL = """\
module top(input clk, input d, input en, output reg q);
  always @(posedge clk) q <= d;
endmodule
"""
_ONE_BIT_GATE_RTL = """\
module top(input clk, input d, input en, output reg q);
  always @(posedge clk) q <= d ^ en;
endmodule
"""

#: The same pair on a falling edge.
_NEGEDGE_GOLD_RTL = _ONE_BIT_GOLD_RTL.replace("posedge", "negedge")
_NEGEDGE_GATE_RTL = _ONE_BIT_GATE_RTL.replace("posedge", "negedge")

#: The same pair behind an asynchronous reset the solver holds inactive.
_ASYNC_RESET_GOLD_RTL = """\
module top(input clk, input rst, input d, input en, output reg q);
  always @(posedge clk or posedge rst)
    if (rst) q <= 1'b0;
    else q <= d;
endmodule
"""
_ASYNC_RESET_GATE_RTL = _ASYNC_RESET_GOLD_RTL.replace("q <= d;", "q <= d ^ en;")

#: Gate's register input reads a wire a continuous assign drives, where
#: gold's reads the port: the two sides can order their sampling differently.
_FOUR_BIT_GOLD_RTL = """\
module top(input clk, input [3:0] d, output [3:0] o);
  reg [3:0] q;
  always @(posedge clk) q <= d;
  assign o = q;
endmodule
"""
_FOUR_BIT_GATE_RTL = _FOUR_BIT_GOLD_RTL.replace("q <= d;", "q <= d ^ {d[2], 3'b000};")

#: Gold resets asynchronously, gate only on the clock edge. The solver's
#: trace raises ``rst`` in the same step as an edge: gold resets at once,
#: and gate -- which sees the reset only after that edge -- still loads the
#: data the edge sampled.
_ASYNC_VS_SYNC_GOLD_RTL = """\
module top(input clk, input rst, input d, output reg q);
  always @(posedge clk or posedge rst)
    if (rst) q <= 1'b0;
    else q <= d;
endmodule
"""
_ASYNC_VS_SYNC_GATE_RTL = """\
module top(input clk, input rst, input d, output reg q);
  always @(posedge clk)
    if (rst) q <= 1'b0;
    else q <= d;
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


def _assert_replay_matches_solver(counterexample: dict, replay: dict) -> None:
    """From the solver's first diverging cycle on, every replayed cycle is
    the solver's own: each edge loaded the *preceding* step's data. Under
    the old drive order the same-step data was loaded instead, and these
    cycles showed no divergence at all."""
    solver = {cycle["time"]: cycle for cycle in counterexample["cycles"]}
    replayed = {cycle["time"]: cycle for cycle in replay["cycles"]}
    for time in range(counterexample["first_diverging_cycle"], max(solver) + 1):
        for side in ("gold_outputs", "gate_outputs"):
            expected = {
                name: entry["bin"] for name, entry in solver[time][side].items()
            }
            assert replayed[time][side] == expected, (time, side)


@pytest.mark.skipif(not HAVE_YOSYS, reason="yosys is not installed on this machine")
@pytest.mark.skipif(
    not HAVE_IVERILOG, reason="iverilog is not installed on this machine"
)
def test_data_changing_at_the_edge_reproduces_the_counterexample(tmp_path, capsys):
    """The issue's reproduction, through the CLI: exit 3, not 4."""
    _run_sequential_equiv(tmp_path, _ONE_BIT_GOLD_RTL, _ONE_BIT_GATE_RTL)

    exit_code = main(["equiv", str(tmp_path / "req.json"), "--format", "json"])

    assert exit_code == 3
    report = json.loads(capsys.readouterr().out)
    assert report["status"] == "counterexample"
    counterexample = report["counterexample"]
    assert counterexample["confirmed_by_simulation"] is True
    assert counterexample["first_diverging_cycle"] == 2
    assert not [
        diag
        for diag in report["diagnostics"]
        if diag["code"] == "counterexample_not_reproduced"
    ]
    _assert_replay_matches_solver(counterexample, counterexample["simulation"])


@pytest.mark.skipif(not HAVE_YOSYS, reason="yosys is not installed on this machine")
@pytest.mark.skipif(
    not HAVE_IVERILOG, reason="iverilog is not installed on this machine"
)
def test_negedge_counterexample_consumes_the_preceding_steps_data(tmp_path):
    report = _run_sequential_equiv(tmp_path, _NEGEDGE_GOLD_RTL, _NEGEDGE_GATE_RTL)

    assert report["status"] == "counterexample", report["diagnostics"]
    counterexample = report["counterexample"]
    assert counterexample["confirmed_by_simulation"] is True
    assert counterexample["first_diverging_cycle"] == 3
    _assert_replay_matches_solver(counterexample, counterexample["simulation"])


@pytest.mark.skipif(not HAVE_YOSYS, reason="yosys is not installed on this machine")
@pytest.mark.skipif(
    not HAVE_IVERILOG, reason="iverilog is not installed on this machine"
)
def test_async_reset_counterexample_is_confirmed(tmp_path):
    report = _run_sequential_equiv(
        tmp_path, _ASYNC_RESET_GOLD_RTL, _ASYNC_RESET_GATE_RTL
    )

    assert report["status"] == "counterexample", report["diagnostics"]
    counterexample = report["counterexample"]
    assert counterexample["confirmed_by_simulation"] is True
    assert counterexample["first_diverging_cycle"] == 2
    _assert_replay_matches_solver(counterexample, counterexample["simulation"])


@pytest.mark.skipif(not HAVE_YOSYS, reason="yosys is not installed on this machine")
@pytest.mark.skipif(
    not HAVE_IVERILOG, reason="iverilog is not installed on this machine"
)
@pytest.mark.skipif(
    not HAVE_VERILATOR, reason="verilator is not installed on this machine"
)
def test_replay_backends_agree_when_the_sides_sample_at_different_depths(tmp_path):
    """The issue's four-bit reproduction under ``sim_backend: "both"``: the
    backends used to load a different step's data into gate's register."""
    report = _run_sequential_equiv(
        tmp_path, _FOUR_BIT_GOLD_RTL, _FOUR_BIT_GATE_RTL, sim_backend="both"
    )

    assert report["status"] == "counterexample", report["diagnostics"]
    counterexample = report["counterexample"]
    assert counterexample["confirmed_by_simulation"] is True
    assert counterexample["first_diverging_cycle"] == 4
    simulation = counterexample["simulation"]
    cross_check = counterexample["simulation_cross_check"]
    assert cross_check["agreement"] == "agree"
    assert cross_check["confirmed_by_simulation"] is True
    _assert_replay_matches_solver(counterexample, simulation)
    _assert_replay_matches_solver(counterexample, cross_check)
    mismatches = cross_check["output_mismatches"]
    assert {mismatch["cycle"] for mismatch in mismatches} == {1}
    assert all(
        mismatch["explained_by"] == "two_state_backend"
        for mismatch in cross_check["output_mismatches"]
    )


@pytest.mark.skipif(not HAVE_YOSYS, reason="yosys is not installed on this machine")
@pytest.mark.skipif(
    not HAVE_IVERILOG, reason="iverilog is not installed on this machine"
)
@pytest.mark.skipif(
    not HAVE_VERILATOR, reason="verilator is not installed on this machine"
)
def test_async_reset_arriving_at_an_edge_agrees_across_backends(tmp_path):
    """An asynchronous reset is driven after the edge, as the solver models
    it; under the old drive order the backends disagreed on this pair."""
    report = _run_sequential_equiv(
        tmp_path, _ASYNC_VS_SYNC_GOLD_RTL, _ASYNC_VS_SYNC_GATE_RTL, sim_backend="both"
    )

    assert report["status"] == "counterexample", report["diagnostics"]
    counterexample = report["counterexample"]
    assert counterexample["confirmed_by_simulation"] is True
    assert counterexample["simulation_cross_check"]["agreement"] == "agree"
    assert counterexample["simulation_cross_check"]["confirmed_by_simulation"] is True
    _assert_replay_matches_solver(counterexample, counterexample["simulation"])
    _assert_replay_matches_solver(
        counterexample, counterexample["simulation_cross_check"]
    )
