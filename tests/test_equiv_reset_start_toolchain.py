"""``request.reset`` on the real toolchain (issue #11563): a stage-2 trace
that only the all-zero start shows is reproduced once the search starts
from the reset the request names, and the control pair -- equal after
reset, different only from the zero state -- never becomes a
``counterexample``.

Each test skips when ``yosys`` or ``iverilog`` is not on ``$PATH``, and
the ``sim_backend: "both"`` test also without ``verilator``.
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest

from klayout_tools.cli import main
from klayout_tools.equiv import check_equiv_report, run_equiv
from klayout_tools.equiv_reset_start import RESET_CYCLES
from test_equiv_opaque_cut import _commit
from test_equiv_opaque_cut import _request as _cut_request

HAVE_YOSYS = shutil.which("yosys") is not None
HAVE_IVERILOG = shutil.which("iverilog") is not None
HAVE_VERILATOR = shutil.which("verilator") is not None

requires_toolchain = pytest.mark.skipif(
    not HAVE_YOSYS or not HAVE_IVERILOG, reason="yosys/iverilog not installed"
)

#: The issue's pair: a synchronous reset to ``0``, and one gate changed.
#: The two differ in every state, the reset state included.
_ISSUE_GOLD_RTL = """\
module top(input clk, input rst, input en, input a, input b, output o);
  reg s;
  always @(posedge clk)
    if (rst) s <= 1'b0;
    else if (en) s <= 1'b1;
  assign o = s ^ (a & b);
endmodule
"""
_ISSUE_GATE_RTL = _ISSUE_GOLD_RTL.replace("a & b", "a | b")

#: The issue's control pair: equal after reset (``s = 1``), different only
#: from ``s = 0``, which the reset never leaves the design in.
_CONTROL_GOLD_RTL = """\
module top(input clk, input rst, input a, input b, output o);
  reg s;
  always @(posedge clk) if (rst) s <= 1'b1;
  assign o = s ^ (a & b);
endmodule
"""
_CONTROL_GATE_RTL = _CONTROL_GOLD_RTL.replace("a & b);", "s ? (a & b) : (a | b));")

#: An asynchronous reset and a register on the falling edge: the reset
#: cycle's falling edge is what clocks ``nq`` into its reset state.
_ASYNC_NEGEDGE_GOLD_RTL = """\
module top(input clk, input rst_n, input d, output reg q, output reg nq);
  always @(posedge clk or negedge rst_n) if (!rst_n) q <= 1'b0; else q <= d;
  always @(negedge clk) if (!rst_n) nq <= 1'b1; else nq <= d;
endmodule
"""
_ASYNC_NEGEDGE_GATE_RTL = _ASYNC_NEGEDGE_GOLD_RTL.replace("nq <= d;", "nq <= ~d;")

_RESET = {"input": "rst", "active_level": 1}


def _request(tmp_path: Path, gold_rtl: str, gate_rtl: str, **extra) -> str:
    (tmp_path / "gold.v").write_text(gold_rtl, encoding="utf-8")
    (tmp_path / "gate.v").write_text(gate_rtl, encoding="utf-8")
    request = {
        "engine": "yosys-sequential",
        "gold": {"sources": ["gold.v"], "top": "top"},
        "gate": {"sources": ["gate.v"], "top": "top"},
        **extra,
    }
    path = tmp_path / "req.json"
    path.write_text(json.dumps(request), encoding="utf-8")
    return str(path)


def _replayed(counterexample: dict, time: int) -> dict:
    return next(
        cycle
        for cycle in counterexample["simulation"]["cycles"]
        if cycle["time"] == time
    )


def _solver(counterexample: dict, time: int) -> dict:
    return next(cycle for cycle in counterexample["cycles"] if cycle["time"] == time)


def _assert_replay_is_the_solver_from(counterexample: dict, first: int) -> None:
    """From cycle ``first`` on, every replayed cycle is the solver's own:
    the reset cycles put the replay in the state the search started from."""
    solver = {cycle["time"]: cycle for cycle in counterexample["cycles"]}
    for replayed in counterexample["simulation"]["cycles"][first - 1 :]:
        for side in ("gold_outputs", "gate_outputs"):
            expected = {
                name: entry["bin"]
                for name, entry in solver[replayed["time"]][side].items()
            }
            assert replayed[side] == expected, (replayed["time"], side)


@requires_toolchain
@pytest.mark.parametrize("directory", ["plain", "run dir; #1"])
def test_issue_pair_is_a_counterexample_from_the_named_reset(
    tmp_path, capsys, directory
):
    """Through the CLI: exit ``3``, not ``4``, with the trace reproduced."""
    proof_dir = tmp_path / directory
    proof_dir.mkdir()
    request = _request(proof_dir, _ISSUE_GOLD_RTL, _ISSUE_GATE_RTL, reset=_RESET)

    assert main(["equiv", request, "--format", "json"]) == 3
    report = json.loads(capsys.readouterr().out)
    assert report["status"] == "counterexample"
    assert report["reset"] == _RESET
    counterexample = report["counterexample"]
    assert counterexample["confirmed_by_simulation"] is True
    assert counterexample["reset_cycles"] == RESET_CYCLES
    assert counterexample["first_diverging_cycle"] == RESET_CYCLES + 1
    assert [cycle["time"] for cycle in counterexample["cycles"]] == list(
        range(1, RESET_CYCLES + 4 + 1)
    )
    held = [
        (cycle["inputs"]["rst"]["bin"], cycle["inputs"]["clk"]["bin"])
        for cycle in counterexample["cycles"][:RESET_CYCLES]
    ]
    assert held == [("1", "0"), ("1", "1"), ("1", "0")]
    for side in ("gold_outputs", "gate_outputs"):
        assert _replayed(counterexample, 1)[side] == {"o": "x"}
    assert _replayed(counterexample, RESET_CYCLES + 1)["diverging_outputs"] == ["o"]
    _assert_replay_is_the_solver_from(counterexample, 2)
    assert not [
        diag
        for diag in report["diagnostics"]
        if diag["code"] == "counterexample_not_reproduced"
    ]


@requires_toolchain
def test_issue_pair_without_a_reset_stays_inconclusive(tmp_path):
    """The report the issue describes: the zero start's trace is not
    reproduced from ``x``, and no ``reset`` is echoed or counted."""
    report = run_equiv(_request(tmp_path, _ISSUE_GOLD_RTL, _ISSUE_GATE_RTL))

    assert report["status"] == "inconclusive"
    assert "reset" not in report
    counterexample = report["counterexample"]
    assert counterexample["confirmed_by_simulation"] is False
    assert counterexample["first_diverging_cycle"] == 1
    assert "reset_cycles" not in counterexample
    assert all(
        cycle["gold_outputs"]["o"] == "x" and cycle["gate_outputs"]["o"] == "x"
        for cycle in counterexample["simulation"]["cycles"]
    )


@requires_toolchain
@pytest.mark.parametrize("reset", [None, _RESET])
def test_control_pair_is_never_a_counterexample(tmp_path, reset):
    """Equal after reset, different only from ``s = 0``: ``inconclusive``
    with the reset (the search from the reset state finds nothing) and
    without it (the zero state's trace does not reproduce)."""
    extra = {} if reset is None else {"reset": reset}
    report = run_equiv(
        _request(tmp_path, _CONTROL_GOLD_RTL, _CONTROL_GATE_RTL, **extra)
    )

    assert report["status"] == "inconclusive"
    if reset is None:
        assert report["counterexample"]["confirmed_by_simulation"] is False
    else:
        assert report["counterexample"] is None
        assert any(
            diag["code"] == "unproven_by_induction"
            and "from the state request.reset produces" in diag["message"]
            for diag in report["diagnostics"]
        )


@requires_toolchain
def test_reset_cycles_clock_a_negedge_register_under_an_async_reset(tmp_path):
    """The reset's own edge: ``q`` resets at once, and the falling edge of
    the third reset cycle loads ``nq``'s reset value -- in the replay too,
    so the trace after the reset is the solver's."""
    report = run_equiv(
        _request(
            tmp_path,
            _ASYNC_NEGEDGE_GOLD_RTL,
            _ASYNC_NEGEDGE_GATE_RTL,
            reset={"input": "rst_n", "active_level": 0},
        )
    )

    assert report["status"] == "counterexample", report["diagnostics"]
    counterexample = report["counterexample"]
    assert counterexample["confirmed_by_simulation"] is True
    assert counterexample["first_diverging_cycle"] > RESET_CYCLES
    assert _replayed(counterexample, 1)["gold_outputs"]["q"] == "0"
    assert _replayed(counterexample, 2)["gold_outputs"]["nq"] == "x"
    assert _replayed(counterexample, 3)["gold_outputs"]["nq"] == "1"
    assert _replayed(counterexample, 3)["gate_outputs"]["nq"] == "1"
    _assert_replay_is_the_solver_from(counterexample, RESET_CYCLES + 1)
    assert _solver(counterexample, 3)["inputs"]["rst_n"]["bin"] == "0"
    assert _solver(counterexample, 3)["inputs"]["clk"]["bin"] == "0"


@requires_toolchain
@pytest.mark.parametrize("name", ["nope", "o"])
def test_reset_naming_no_input_port_is_exit_one(tmp_path, capsys, name):
    request = _request(
        tmp_path,
        _ISSUE_GOLD_RTL,
        _ISSUE_GATE_RTL,
        reset={"input": name, "active_level": 1},
    )

    assert main(["equiv", request, "--format", "json"]) == 1
    error = json.loads(capsys.readouterr().err)["error"]["message"]
    assert error.startswith(f"request.reset.input: '{name}'")


@requires_toolchain
def test_check_drifts_when_the_reset_changes(tmp_path, capsys):
    request = _request(tmp_path, _ISSUE_GOLD_RTL, _ISSUE_GATE_RTL, reset=_RESET)
    main(["equiv", request, "--format", "json"])
    committed = tmp_path / "report.json"
    committed.write_text(capsys.readouterr().out, encoding="utf-8")

    assert main(["equiv", request, "--check", str(committed), "--format", "json"]) == 0
    assert json.loads(capsys.readouterr().out)["status"] == "match"

    changed = _request(
        tmp_path,
        _ISSUE_GOLD_RTL,
        _ISSUE_GATE_RTL,
        reset={"input": "rst", "active_level": 0},
    )
    assert main(["equiv", changed, "--check", str(committed), "--format", "json"]) == 3
    result = json.loads(capsys.readouterr().out)
    assert result["status"] == "drifted"
    assert [check for check in result["checks"] if not check["match"]] == [
        {
            "field": "reset",
            "expected": _RESET,
            "actual": {"input": "rst", "active_level": 0},
            "match": False,
        }
    ]


@requires_toolchain
def test_resume_discards_a_record_committed_under_another_reset(tmp_path):
    """The stage fingerprint covers ``reset``: a record committed without
    one is not adopted by a request that names one, and the next resume of
    that same request is."""
    plain = _request(tmp_path, _ISSUE_GOLD_RTL, _ISSUE_GATE_RTL)
    assert run_equiv(plain)["status"] == "inconclusive"
    with_reset = _request(tmp_path, _ISSUE_GOLD_RTL, _ISSUE_GATE_RTL, reset=_RESET)

    first = run_equiv(with_reset, resume=True)

    assert first["resume"]["resumed_stage"] == 0
    assert any(
        diag["code"] == "resume_stage_record_discarded" for diag in first["diagnostics"]
    )

    second = run_equiv(with_reset, resume=True)

    assert second["resume"]["resumed_stage"] == 1
    assert second["status"] == "counterexample"
    assert second["counterexample"]["confirmed_by_simulation"] is True


@requires_toolchain
@pytest.mark.skipif(not HAVE_VERILATOR, reason="verilator is not installed")
def test_replay_backends_agree_from_the_reset_on(tmp_path):
    """Under ``sim_backend: "both"`` the two backends differ only in the
    cycle before the reset's first edge, where the 2-state backend reads a
    defined value for the 4-state backend's ``x``."""
    report = run_equiv(
        _request(
            tmp_path, _ISSUE_GOLD_RTL, _ISSUE_GATE_RTL, reset=_RESET, sim_backend="both"
        )
    )

    assert report["status"] == "counterexample", report["diagnostics"]
    counterexample = report["counterexample"]
    assert counterexample["confirmed_by_simulation"] is True
    cross_check = counterexample["simulation_cross_check"]
    assert cross_check["agreement"] == "agree"
    assert cross_check["confirmed_by_simulation"] is True
    assert [
        (entry["cycle"], entry["explained_by"])
        for entry in cross_check["output_mismatches"]
    ] == [(1, "two_state_backend")] * 2


#: A macro behind a synchronous reset, and the logic consuming its output
#: changed: the pair ``opaque_cut`` (issue #10869) and ``reset`` share.
_CUT_RESET_GOLD_RTL = """\
module seq (input wire clk, input wire rst, input wire [3:0] d,
            output reg [3:0] y);
  reg [3:0] r;
  wire [3:0] q;
  sram_256x32 u_sram (.A(r), .clk(clk), .Q(q));
  always @(posedge clk) begin
    if (rst) r <= 4'h0; else r <= d;
    if (rst) y <= 4'h0; else y <= q;
  end
endmodule
"""
_CUT_RESET_GATE_RTL = _CUT_RESET_GOLD_RTL.replace("y <= q;", "y <= ~q;")


@pytest.mark.skipif(not HAVE_YOSYS, reason="yosys not installed")
def test_an_uncut_macro_stops_a_proof_with_a_named_reset(tmp_path):
    request = _cut_request(
        tmp_path, rtl=_CUT_RESET_GOLD_RTL, gate_rtl=_CUT_RESET_GATE_RTL, reset=_RESET
    )

    report = run_equiv(request, resume=True)

    assert report["status"] == "inconclusive"
    assert report["reset"] == _RESET
    assert report["counterexample"] is None
    assert report["artifacts"]["netlist_path"] is None
    assert [d["code"] for d in report["diagnostics"]] == ["opaque_cell_unprovable"] * 2


@requires_toolchain
def test_an_opaque_cut_searches_from_the_named_reset(tmp_path):
    """Both request fields reach one run: the trace starts with the reset
    cycles and is replayed around the cut, the report echoes both, and
    ``--check`` compares both."""
    request = _cut_request(
        tmp_path,
        rtl=_CUT_RESET_GOLD_RTL,
        gate_rtl=_CUT_RESET_GATE_RTL,
        opaque_cut="u_sram",
        reset=_RESET,
    )

    report = run_equiv(request)

    assert report["status"] == "counterexample"
    assert report["reset"] == _RESET
    assert report["gold"]["opaque_cut"]["instance"] == "u_sram"
    counterexample = report["counterexample"]
    assert counterexample["reset_cycles"] == RESET_CYCLES
    assert "y" in counterexample["diverging_outputs"]
    assert counterexample["confirmed_by_simulation"] is True

    checked = check_equiv_report(_commit(tmp_path, report), request)
    matches = {check["field"]: check["match"] for check in checked["checks"]}
    assert checked["status"] == "match"
    assert matches["reset"] and matches["gold.opaque_cut"]
