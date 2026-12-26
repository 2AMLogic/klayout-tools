"""Tests for ``counterexample.diverging_outputs`` of ``klt equiv``'s
combinational engine when the difference is an ``x`` against a value
(issue #11255).

``_build_counterexample`` derives the list from the ``sat -show-ports``
table, and that run has no ``-enable_undef``: an ``x`` output is printed
as ``0``. The list could then be empty, or miss a port, while the
four-state Icarus replay showed the port diverging. A confirming replay
now adds the replayed diverging ports to the list. Split out of
``tests/test_equiv.py`` to keep that file under its per-file size ceiling
(issue #2766).
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest

from klayout_tools import equiv, equiv_replay
from klayout_tools.equiv import run_equiv

HAVE_YOSYS = shutil.which("yosys") is not None
HAVE_IVERILOG = shutil.which("iverilog") is not None

needs_replay_tools = pytest.mark.skipif(
    not (HAVE_YOSYS and HAVE_IVERILOG),
    reason="yosys and iverilog are not both installed on this machine",
)

_X_BUS_GOLD = """\
module top(input [1:0] a, output [3:0] y);
  assign y = 4'bx;
endmodule
"""

_CONST_ZERO_GATE = """\
module top(input [1:0] a, output [3:0] y);
  assign y = 4'd0;
endmodule
"""

_X_AND_ONE_GOLD = """\
module top(input clk, output p, output q);
  assign p = 1'bx;
  assign q = 1'b1;
endmodule
"""

_ZEROS_GATE = """\
module top(input clk, output p, output q);
  assign p = 1'b0;
  assign q = 1'b0;
endmodule
"""


def _run_pair(tmp_path: Path, gold: str, gate: str) -> dict:
    (tmp_path / "gold.v").write_text(gold, encoding="utf-8")
    (tmp_path / "gate.v").write_text(gate, encoding="utf-8")
    request_path = tmp_path / "r.json"
    request_path.write_text(
        json.dumps(
            {
                "gold": {"sources": ["gold.v"], "top": "top"},
                "gate": {"sources": ["gate.v"], "top": "top"},
            }
        ),
        encoding="utf-8",
    )
    return run_equiv(str(request_path))


@needs_replay_tools
def test_x_against_value_is_a_diverging_output(tmp_path):
    """The solver's table prints gold's ``4'bx`` as ``0000``, equal to
    gate's constant: a counterexample verdict whose own list used to be
    empty."""
    report = _run_pair(tmp_path, _X_BUS_GOLD, _CONST_ZERO_GATE)

    assert report["status"] == "counterexample"
    counterexample = report["counterexample"]
    assert counterexample["diverging_outputs"] == ["y"]
    assert counterexample["confirmed_by_simulation"] is True
    assert counterexample["simulation"]["gold_outputs"] == {"y": "xxxx"}
    assert counterexample["simulation"]["gate_outputs"] == {"y": "0000"}
    assert report["diagnostics"] == []


@needs_replay_tools
def test_x_and_value_differences_are_both_diverging_outputs(tmp_path):
    """``q`` differs in the solver's model already; ``p`` only in the
    four-state replay. Both ports are reported, and the solver's own
    output model is left as it was."""
    report = _run_pair(tmp_path, _X_AND_ONE_GOLD, _ZEROS_GATE)

    assert report["status"] == "counterexample"
    counterexample = report["counterexample"]
    assert counterexample["diverging_outputs"] == ["p", "q"]
    assert counterexample["confirmed_by_simulation"] is True
    assert counterexample["simulation"]["diverging_outputs"] == ["p", "q"]
    assert counterexample["gold_outputs"]["q"]["bin"] == "1"
    assert counterexample["gate_outputs"]["q"]["bin"] == "0"
    assert set(counterexample["gold_outputs"]) == {"p", "q"}


def _solver_counterexample() -> dict:
    """The two-output case as the solver reports it: only ``q`` differs."""
    return equiv._build_counterexample(
        {"in_clk": "0", "gold_p": "0", "gold_q": "1", "gate_p": "0", "gate_q": "0"}
    )


def _confirm_with_replay(tmp_path, monkeypatch, *, stdout: str | None) -> tuple:
    counterexample = _solver_counterexample()
    monkeypatch.setattr(
        equiv_replay,
        "run_replay_backend",
        lambda **kwargs: (stdout, None if stdout else "iverilog: not found", {}),
    )
    monkeypatch.setattr(
        equiv_replay, "sim_backend_version", lambda backend, binary=None: "0.0"
    )
    diagnostics: list[dict] = []
    equiv_replay.confirm_counterexample(
        counterexample=counterexample,
        netlist_path=str(tmp_path / "netlist.v"),
        output_dir=str(tmp_path),
        diagnostics=diagnostics,
        request_doc={},
        request_dir=str(tmp_path),
    )
    return counterexample, diagnostics


def test_confirming_replay_unions_replayed_divergence(tmp_path, monkeypatch):
    counterexample, diagnostics = _confirm_with_replay(
        tmp_path,
        monkeypatch,
        stdout=(
            "EQUIV_SIM gold p x\nEQUIV_SIM gold q 1\n"
            "EQUIV_SIM gate p 0\nEQUIV_SIM gate q 0\n"
        ),
    )

    assert counterexample["diverging_outputs"] == ["p", "q"]
    assert counterexample["confirmed_by_simulation"] is True
    assert diagnostics == []
    solver_model = _solver_counterexample()
    assert counterexample["gold_outputs"] == solver_model["gold_outputs"]
    assert counterexample["gate_outputs"] == solver_model["gate_outputs"]


def test_unconfirmed_replay_leaves_solver_list(tmp_path, monkeypatch):
    """The replay ran but reproduced no divergence: the list stays the
    solver's own, as does the caller's ``inconclusive`` downgrade."""
    counterexample, diagnostics = _confirm_with_replay(
        tmp_path,
        monkeypatch,
        stdout=(
            "EQUIV_SIM gold p 0\nEQUIV_SIM gold q 0\n"
            "EQUIV_SIM gate p 0\nEQUIV_SIM gate q 0\n"
        ),
    )

    assert counterexample["diverging_outputs"] == ["q"]
    assert counterexample["confirmed_by_simulation"] is False
    assert [diag["code"] for diag in diagnostics] == ["counterexample_not_reproduced"]


def test_unavailable_replay_leaves_solver_list(tmp_path, monkeypatch):
    counterexample, diagnostics = _confirm_with_replay(
        tmp_path, monkeypatch, stdout=None
    )

    assert counterexample["diverging_outputs"] == ["q"]
    assert counterexample["confirmed_by_simulation"] is None
    assert counterexample["simulation"] is None
    assert [diag["code"] for diag in diagnostics] == ["simulation_unavailable"]
