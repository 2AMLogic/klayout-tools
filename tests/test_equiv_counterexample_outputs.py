"""Stage 2 of ``yosys-sequential`` searches again when its first trace shows no
output difference (#12649): an unread bit tied on one side used to end the
search with a trace on which every output agreed."""

from __future__ import annotations

import json
import shutil
from dataclasses import replace
from pathlib import Path

import pytest

from klayout_tools import equiv_replay, equiv_sequential
from klayout_tools.cli import main
from klayout_tools.equiv_counterexample import _only_internal_difference
from klayout_tools.equiv_reset_start import RESET_CYCLES
from klayout_tools.equiv_yosys import _YosysRunResult

pytestmark = pytest.mark.skipif(
    shutil.which("yosys") is None or shutil.which("iverilog") is None,
    reason="yosys/iverilog not installed",
)

_GOLD = """\
module top(input clk, rst, en, a, b, output y);
  wire [1:0] n;
  assign n[0] = a;
  reg gq;
  always @(posedge clk or posedge rst)
    if (rst) gq <= 1'b0; else gq <= a;
  assign y = en ? ~(a & b) : gq;
endmodule
"""
#: The register has another name, so stage 1 cannot pair it, and ``n[1]`` is
#: tied where the gold leaves it undriven.
_GATE = """\
module top(input clk, rst, en, a, b, output y);
  wire [1:0] n;
  assign n[0] = a;
  helper u(a, n[1]);
  reg tq;
  always @(posedge clk or posedge rst)
    if (rst) tq <= 1'b0; else tq <= a;
  assign y = en ? ~(a & b) : tq;
endmodule
module helper(input d, output o);
  assign o = 1'b1;
endmodule
"""
#: The outputs differ only once the counter reaches 8, past the bound.
_LATE = """\
module top(input clk, rst, a, output y);
  wire [1:0] n;
  assign n[0] = a;
  TIE
  reg [3:0] cnt;
  always @(posedge clk or posedge rst)
    if (rst) cnt <= 4'd0; else cnt <= cnt + 4'd1;
  assign y = a ^ LATE;
endmodule
module helper(input d, output o);
  assign o = 1'b1;
endmodule
"""
#: The outputs differ for one value of ``d``.
_RARE = """\
module top(input clk, rst, input [7:0] d, output y);
  wire [1:0] n;
  assign n[0] = rst;
  TIE
  reg q;
  always @(posedge clk) if (rst) q <= 1'b0; else q <= d[0];
  assign y = q ^ FAULT;
endmodule
module helper(input d, output o);
  assign o = 1'b1;
endmodule
"""
#: ``z`` can differ only before the first reset edge. ``y`` differs after the
#: reset in the search, but no reset defines ``q``, so its replay stays ``x``.
_RESET_ONLY = """\
module top(input clk, rst, d, output y, z, extra);
  wire [1:0] n;
  assign n[0] = rst;
  TIE
  reg seen = 0, w, q;
  always @(posedge clk) begin
    if (rst && !seen) begin seen <= 1; w <= d; end
    q <= q ^ d;
  end
  assign extra = seen ^ w;
  assign y = q ^ FAULT;
  assign z = EARLY;
endmodule
"""


def _equiv(tmp_path: Path, capsys, gold: str, gate: str, **extra) -> tuple[int, dict]:
    (tmp_path / "gold.v").write_text(gold, encoding="utf-8")
    (tmp_path / "gate.v").write_text(gate, encoding="utf-8")
    request = {
        "engine": "yosys-sequential",
        "induction_depth": 4,
        "gold": {"sources": ["gold.v"], "top": "top"},
        "gate": {"sources": ["gate.v"], "top": "top"},
        **extra,
    }
    path = tmp_path / "request.json"
    path.write_text(json.dumps(request), encoding="utf-8")
    code = main(["equiv", str(path), "--format", "json"])
    return code, json.loads(capsys.readouterr().out)


def _codes(report: dict) -> set[str]:
    return {diag["code"] for diag in report["diagnostics"]}


def _record_stage2(monkeypatch, *, elapsed_s: float) -> list[tuple[float, str]]:
    """The ``(timeout, sat line)`` of every stage-2 run, each of which is
    reported to have taken ``elapsed_s``."""
    runs: list[tuple[float, str]] = []
    real = equiv_sequential._run_yosys_subprocess

    def _run(script_path, timeout_s, *args, **kwargs):
        result = real(script_path, 60.0, *args, **kwargs)
        if Path(script_path).name == "equiv_seq_stage2.ys":
            lines = Path(script_path).read_text(encoding="utf-8").splitlines()
            sat = next(line for line in lines if line.startswith("sat "))
            runs.append((timeout_s, sat))
            return replace(result, elapsed_s=elapsed_s)
        return result

    monkeypatch.setattr(equiv_sequential, "_run_yosys_subprocess", _run)
    return runs


def test_a_wrong_gate_beside_a_tied_unread_bit_is_a_counterexample(tmp_path, capsys):
    gate = _GATE.replace("a & b", "a | b")

    code, report = _equiv(tmp_path, capsys, _GOLD, gate)

    assert (code, report["status"]) == (3, "counterexample")
    # The path the issue describes: no refinement, no transition verdict.
    assert report["artifacts"]["stage1_blacklist_path"] is None
    assert "equiv_transition_not_proven" in _codes(report)
    counterexample = report["counterexample"]
    assert any("y" in cycle["diverging_outputs"] for cycle in counterexample["cycles"])
    assert "y" in counterexample["simulation"]["diverging_outputs"]
    assert counterexample["confirmed_by_simulation"] is True


def test_the_same_tied_bit_on_a_correct_gate_is_equivalent(tmp_path, capsys):
    code, report = _equiv(tmp_path, capsys, _GOLD, _GATE)

    assert (code, report["status"]) == (0, "equivalent")


def test_no_output_difference_within_the_bound_is_inconclusive(tmp_path, capsys):
    gold = _LATE.replace("TIE", "").replace("LATE", "1'b0")
    gate = _LATE.replace("TIE", "helper u(a, n[1]);").replace("LATE", "(cnt == 4'd8)")

    code, report = _equiv(tmp_path, capsys, gold, gate)

    assert (code, report["status"]) == (4, "inconclusive")
    assert report["artifacts"]["stage2_script_path"] is not None
    assert report["artifacts"]["stage1_blacklist_path"] is None
    # Nothing to replay: the tied bit alone is not reported as a trace.
    assert report["counterexample"] is None
    assert "unproven_by_induction" in _codes(report)


def _rare_pair() -> tuple[str, str]:
    gold = _RARE.replace("TIE", "").replace("FAULT", "1'b0")
    gate = _RARE.replace("TIE", "helper u(rst, n[1]);")
    return gold, gate.replace("FAULT", "(d == 8'ha5)")


def test_the_second_search_starts_from_the_named_reset(tmp_path, capsys, monkeypatch):
    """One value of ``d`` shows the fault, so the first search stops at ``n[1]``."""
    runs = _record_stage2(monkeypatch, elapsed_s=1.0)
    reset = {"input": "rst", "active_level": 1}

    code, report = _equiv(tmp_path, capsys, *_rare_pair(), reset=reset)

    assert (code, report["status"]) == (3, "counterexample")
    assert len(runs) == 2
    assert all(f" -prove-skip {RESET_CYCLES} " in sat for _timeout, sat in runs)
    counterexample = report["counterexample"]
    assert counterexample["reset_cycles"] == RESET_CYCLES
    assert counterexample["confirmed_by_simulation"] is True
    # A difference in the cycles the search proves, not only while it resets.
    searched = counterexample["cycles"][RESET_CYCLES:]
    assert any("y" in cycle["diverging_outputs"] for cycle in searched)


def test_a_difference_during_the_reset_does_not_confirm_the_trace(tmp_path, capsys):
    gold = _RESET_ONLY.replace("TIE", "").replace("FAULT", "1'b0")
    gate = _RESET_ONLY.replace("TIE", "assign n[1] = 1'b1;")
    gate = gate.replace("FAULT", "(w && !rst)").replace("EARLY", "!seen && d")
    reset = {"input": "rst", "active_level": 1}

    code, report = _equiv(
        tmp_path, capsys, gold.replace("EARLY", "1'b0"), gate, reset=reset
    )

    assert (code, report["status"]) == (4, "inconclusive")
    counterexample = report["counterexample"]
    assert counterexample["confirmed_by_simulation"] is False
    assert "counterexample_not_reproduced" in _codes(report)
    # The full trace is still reported, and both sides differ on ``z`` in it.
    assert counterexample["cycles"][0]["diverging_outputs"] == ["z"]
    assert counterexample["simulation"]["diverging_outputs"] == ["z"]
    searched = counterexample["cycles"][RESET_CYCLES:]
    assert {name for cycle in searched for name in cycle["diverging_outputs"]} == {"y"}


@pytest.mark.parametrize(
    "solver, replay, reset_cycles, confirmed",
    [
        ({1: "z", 7: "y"}, {1: "z"}, 3, False),
        ({1: "z", 7: "y"}, {2: "y"}, 3, False),
        ({2: "y", 7: "z"}, {5: "y"}, 3, False),
        ({7: "y"}, {5: "y"}, 3, True),
        ({1: "z"}, {2: "z"}, None, True),
    ],
)
@pytest.mark.parametrize("sim_backend", ["iverilog", "both"])
def test_only_cycles_after_the_reset_confirm(
    tmp_path, monkeypatch, sim_backend, solver, replay, reset_cycles, confirmed
):
    def _trace(differing: dict[int, str]) -> dict:
        cycles = [
            {"time": time, "diverging_outputs": sorted({differing.get(time)} - {None})}
            for time in range(1, 8)
        ]
        names = sorted(set(differing.values()))
        return {"cycles": cycles, "diverging_outputs": names}

    monkeypatch.setattr(
        equiv_replay, "run_replay_backend", lambda **kwargs: ("", None, {})
    )
    monkeypatch.setattr(
        equiv_replay, "sim_backend_version", lambda backend, binary=None: "0.0"
    )
    monkeypatch.setattr(
        equiv_replay, "level_async_replay_netlist", lambda path, out: path
    )
    counterexample = _trace(solver)
    if reset_cycles is not None:
        counterexample["reset_cycles"] = reset_cycles
    diagnostics: list[dict[str, str]] = []

    equiv_replay.run_counterexample_confirmation(
        counterexample=counterexample,
        netlist_path=str(tmp_path / "flat.v"),
        output_dir=str(tmp_path),
        diagnostics=diagnostics,
        tb_source="",
        sequential=True,
        parse_outputs=lambda stdout: (_trace(replay), {}),
        sim_backend=sim_backend,
        request_doc={},
        request_dir=str(tmp_path),
    )

    assert counterexample["confirmed_by_simulation"] is confirmed
    assert [diag["code"] for diag in diagnostics] == (
        [] if confirmed else ["counterexample_not_reproduced"]
    )
    if sim_backend == "both":
        cross_check = counterexample["simulation_cross_check"]
        assert cross_check["confirmed_by_simulation"] is confirmed
        assert cross_check["agreement"] == "agree"


@pytest.mark.parametrize(
    "differing, skipped, expected",
    [((), 0, True), ((2,), 0, False), ((2,), 3, True), ((4,), 3, False)],
)
def test_only_searched_cycles_count_as_an_output_difference(
    differing, skipped, expected
):
    rows = [
        f"  {time} \\y_{side}  {bit}  {bit}  {bit}"
        for time in range(1, 5)
        for side, bit in (("gold", 0), ("gate", int(time in differing)))
    ]
    table = ["  Time Signal Name  Dec  Hex  Bin", "  ---- ----", *rows, ""]
    found = _YosysRunResult(
        timed_out=False,
        returncode=0,
        stdout="SAT proof finished - model found: FAIL!\n" + "\n".join(table),
        stderr="",
        elapsed_s=1.0,
    )
    ports = {"y": "output"}

    assert _only_internal_difference(found, ports, skipped) is expected
    for unusable in ({"timed_out": True}, {"returncode": 1}, {"stdout": ""}):
        assert not _only_internal_difference(replace(found, **unusable), ports, skipped)


def test_the_second_search_gets_what_is_left_of_the_budget(
    tmp_path, capsys, monkeypatch
):
    runs = _record_stage2(monkeypatch, elapsed_s=12.0)
    gate = _GATE.replace("a & b", "a | b")

    code, report = _equiv(tmp_path, capsys, _GOLD, gate, timeout_s=40)

    assert code == 3
    (first_s, first), (second_s, second) = runs
    assert (first_s, second_s) == (40, 28)
    assert "-prove-asserts" in first and "-timeout 40 " in first
    assert "-prove y_gold y_gate" in second and "-timeout 28 " in second
    assert report["elapsed_s"] >= 24


def test_a_spent_budget_keeps_the_first_trace(tmp_path, capsys, monkeypatch):
    runs = _record_stage2(monkeypatch, elapsed_s=40.0)
    gate = _GATE.replace("a & b", "a | b")

    code, report = _equiv(tmp_path, capsys, _GOLD, gate, timeout_s=40)

    assert (code, report["status"], len(runs)) == (4, "inconclusive", 1)
    assert report["counterexample"]["diverging_outputs"] == []
    assert "counterexample_not_reproduced" in _codes(report)


def test_a_trace_that_shows_an_output_difference_is_kept(tmp_path, capsys, monkeypatch):
    runs = _record_stage2(monkeypatch, elapsed_s=1.0)
    gate = _GOLD.replace("a & b", "a | b")

    code, _report = _equiv(tmp_path, capsys, _GOLD, gate)

    assert (code, len(runs)) == (3, 1)
