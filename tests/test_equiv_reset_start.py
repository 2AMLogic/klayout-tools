"""``request.reset`` starts the ``"yosys-sequential"`` engine's stage-2
search from a reset's state (issue #11563): the request field, the stage-2
script it shapes, the report it echoes into, the stage fingerprint and
``--check``. Deterministic and toolchain-free -- ``subprocess.run`` is
stubbed where a whole run is exercised, and the stubbed stage 1 writes the
flattened netlist stage 2 reads the reset's port from. The real toolchain's
verdicts on the issue's two pairs are in
``test_equiv_reset_start_toolchain.py``.
"""

from __future__ import annotations

import json
import re
import shutil
from pathlib import Path

import pytest

from helpers.subprocess_fakes import fake_completed
from klayout_tools import _paths as paths_module
from klayout_tools import equiv, equiv_sequential
from klayout_tools.equiv import EquivError, run_equiv
from klayout_tools.equiv_counterexample import _write_sequential_stage2_script
from klayout_tools.equiv_reset_start import (
    _CLOCK_LEVELS,
    RESET_CYCLES,
    RESET_FIELD,
    check_reset_port,
    reset_checks,
    reset_start_options,
    resolve_reset,
    validate_reset_input,
    with_reset_cycles,
)
from klayout_tools.equiv_stage import stage_fingerprint

pytestmark = pytest.mark.usefixtures("real_build_identity_git")


@pytest.fixture(autouse=True)
def _bare_name_binary_resolution(monkeypatch):
    """Issue #2423: see the identically-named fixture in ``test_equiv.py``
    for the full rationale -- the stubbed runs below assert the bare-name
    ``["yosys", "-s"]`` shape."""
    real_which = shutil.which

    def fake_which(cmd, *args, **kwargs):
        if cmd in ("yosys", "iverilog", "vvp"):
            return cmd
        return real_which(cmd, *args, **kwargs)

    monkeypatch.setattr(paths_module.shutil, "which", fake_which)


_RESET = {"input": "rst", "active_level": 1}

#: The flattened netlist a stubbed stage 1 leaves behind: a posedge
#: register with a synchronous reset, so ``_clock_inputs`` names ``clk``.
_NETLIST = """\
module gold(clk, rst, a, b, o);
  input clk;
  wire clk;
  input rst;
  wire rst;
  input a;
  wire a;
  input b;
  wire b;
  output o;
  wire o;
  reg s;
  always @(posedge clk)
    s <= rst ? 1'h0 : s;
  assign o = s ^ (a & b);
endmodule
"""


def test_reset_cycles_match_the_clock_levels():
    assert RESET_CYCLES == len(_CLOCK_LEVELS) == 3


def test_resolve_reset_normalizes_and_ignores_the_combinational_engine():
    assert resolve_reset({}, "yosys-sequential") is None
    assert resolve_reset({"reset": _RESET}, "yosys-sequential") == _RESET
    assert resolve_reset({"reset": _RESET}, "yosys") is None
    assert resolve_reset(
        {"reset": {"active_level": 0, "input": "rst_n"}}, "yosys-sequential"
    ) == {"input": "rst_n", "active_level": 0}


@pytest.mark.parametrize(
    "value, message",
    [
        ("rst", f"request.{RESET_FIELD} must be a JSON object"),
        ({"input": "rst"}, f"request.{RESET_FIELD} must be a JSON object"),
        (
            {"input": "rst", "active_level": 1, "cycles": 2},
            f"request.{RESET_FIELD} must be a JSON object",
        ),
        (
            {"input": "", "active_level": 1},
            f"request.{RESET_FIELD}.input must be a non-empty string",
        ),
        (
            {"input": "rst", "active_level": 2},
            f"request.{RESET_FIELD}.active_level must be 0 or 1",
        ),
        (
            {"input": "rst", "active_level": "1"},
            f"request.{RESET_FIELD}.active_level must be 0 or 1",
        ),
        (
            {"input": "rst", "active_level": True},
            f"request.{RESET_FIELD}.active_level must be 0 or 1",
        ),
    ],
)
def test_resolve_reset_rejects_a_malformed_value_naming_the_field(value, message):
    """Whatever the engine: a malformed value is exit ``1`` naming the field,
    as a malformed ``fsm_encoding`` map is."""
    with pytest.raises(EquivError, match=re.escape(message)):
        resolve_reset({"reset": value}, "yosys-sequential")
    with pytest.raises(EquivError, match=re.escape(message)):
        resolve_reset({"reset": value}, "yosys")


@pytest.mark.parametrize(
    "decls, name, message",
    [
        (
            {"clk": ("input", 1)},
            "nope",
            "'nope' is not a port of the flattened gold module",
        ),
        ({"o": ("output", 1)}, "o", "'o' is an output port, not an input"),
        ({"bus": ("input", 2)}, "bus", "'bus' is 2 bits wide"),
        ({"io": ("inout", 1)}, "io", "'io' is an inout port, not an input"),
    ],
)
def test_check_reset_port_requires_a_one_bit_input(decls, name, message):
    with pytest.raises(EquivError, match=f"request.{RESET_FIELD}.input: {message}"):
        check_reset_port(decls, {"input": name, "active_level": 1})


def test_check_reset_port_accepts_a_one_bit_input():
    check_reset_port({"clk": ("input", 1), "rst": ("input", 1)}, _RESET)


def test_validate_reset_input_skips_a_netlist_that_cannot_be_read(tmp_path):
    """Stage 1 failing before it wrote the netlist is that stage's own
    report, not a reset error; stage 2 reads the netlist itself."""
    validate_reset_input(str(tmp_path / "missing.v"), _RESET)
    validate_reset_input(str(tmp_path / "missing.v"), None)
    (tmp_path / "netlist.v").write_text(
        "module gold(clk);\n  input clk;\n  wire clk;\nendmodule\n", encoding="utf-8"
    )
    with pytest.raises(EquivError, match="request.reset.input: 'rst' is not a port"):
        validate_reset_input(str(tmp_path / "netlist.v"), _RESET)


def test_reset_start_options_holds_the_reset_and_toggles_every_clock():
    options = reset_start_options(_RESET, ["clk2", "clk", "rst"])

    assert options == (
        "-set-at 1 rst 1'b1 -set-at 2 rst 1'b1 -set-at 3 rst 1'b1 "
        "-set-at 1 clk 1'b0 -set-at 2 clk 1'b1 -set-at 3 clk 1'b0 "
        "-set-at 1 clk2 1'b0 -set-at 2 clk2 1'b1 -set-at 3 clk2 1'b0 "
        "-prove-skip 3"
    )
    assert reset_start_options({"input": "rst_n", "active_level": 0}, ()) == (
        "-set-at 1 rst_n 1'b0 -set-at 2 rst_n 1'b0 -set-at 3 rst_n 1'b0 -prove-skip 3"
    )


def _sat_line(script_path: str) -> str:
    lines = Path(script_path).read_text(encoding="utf-8").splitlines()
    return next(line for line in lines if line.startswith("sat "))


def _write_script(tmp_path: Path, bmc_depth: int = 4, **extra) -> str:
    script = str(tmp_path / "stage2.ys")
    _write_sequential_stage2_script(
        script_path=script,
        gold={"top": "t", "sources": ["gold.v"]},
        gate={"top": "t", "sources": ["gate.v"]},
        port_map={},
        ports={"clk": "input", "rst": "input", "o": "output"},
        bmc_depth=bmc_depth,
        sat_timeout_s=60,
        **extra,
    )
    return script


def test_stage2_script_without_a_reset_is_unchanged(tmp_path):
    """No ``-set-at``, no ``-prove-skip``: the line a report committed before
    the field existed was produced by."""
    assert _sat_line(_write_script(tmp_path)) == (
        "sat -seq 4 -set-init-zero -prove-asserts -show-ports "
        "-show clk_gold -show clk_gate -show o_gold -show o_gate "
        "-show rst_gold -show rst_gate -timeout 60 equiv2"
    )


def test_stage2_script_with_a_reset_starts_the_search_after_it(tmp_path):
    line = _sat_line(
        _write_script(tmp_path, bmc_depth=7, reset=_RESET, clock_names={"clk"})
    )

    assert line.startswith("sat -seq 7 -set-init-zero -set-at 1 rst 1'b1 ")
    assert " -set-at 1 clk 1'b0 -set-at 2 clk 1'b1 -set-at 3 clk 1'b0" in line
    assert " -prove-skip 3 -prove-asserts -show-ports " in line
    assert line.endswith(" -timeout 60 equiv2")


def test_with_reset_cycles_places_the_count_after_first_diverging_cycle():
    counterexample = {
        "cycles": [],
        "diverging_outputs": [],
        "first_diverging_cycle": None,
        "confirmed_by_simulation": None,
    }

    shaped = with_reset_cycles(counterexample)

    assert list(shaped) == [
        "cycles",
        "diverging_outputs",
        "first_diverging_cycle",
        "reset_cycles",
        "confirmed_by_simulation",
    ]
    assert shaped["reset_cycles"] == 3
    assert counterexample == {key: shaped[key] for key in counterexample}


def test_reset_checks_contribute_an_entry_only_when_a_side_has_one():
    request = {"engine": "yosys-sequential"}

    assert reset_checks({}, request) == []
    assert reset_checks({"reset": _RESET}, dict(request, reset=_RESET)) == [
        {"field": "reset", "expected": _RESET, "actual": _RESET, "match": True}
    ]
    (entry,) = reset_checks({}, dict(request, reset=_RESET))
    assert entry == {
        "field": "reset",
        "expected": None,
        "actual": _RESET,
        "match": False,
    }
    (entry,) = reset_checks(
        {"reset": _RESET}, dict(request, reset={"input": "rst", "active_level": 0})
    )
    assert entry["match"] is False and entry["expected"] == _RESET
    (entry,) = reset_checks({"reset": _RESET}, request)
    assert entry == {
        "field": "reset",
        "expected": _RESET,
        "actual": None,
        "match": False,
    }
    assert reset_checks({}, {"reset": _RESET}) == []


def test_stage_fingerprint_covers_the_reset(tmp_path):
    source = tmp_path / "gold.v"
    source.write_text("module t; endmodule\n", encoding="utf-8")
    side = {"top": "t", "sources": [str(source)], "liberty": None}
    common = dict(
        gold=side,
        gate=side,
        port_map={},
        effective_timeout_s=60.0,
        engine="yosys-sequential",
        engine_version="0.67",
        induction_depth=4,
        sim_backend="iverilog",
    )

    without = stage_fingerprint(**common)
    assert without == stage_fingerprint(**common, reset=None)
    with_reset = stage_fingerprint(**common, reset=_RESET)
    assert with_reset != without
    assert with_reset == stage_fingerprint(**common, reset=dict(_RESET))
    assert (
        stage_fingerprint(**common, reset={"input": "rst", "active_level": 0})
        != with_reset
    )


_STAGE1_UNPROVEN = """
Found 3 unproven $equiv cells (3 groups) in equiv:
  Of those cells 1 are proven and 2 are unproven.
"""

_STAGE1_ALL_PROVEN = "Equivalence successfully proven!"


def _sat_seq_fail_text(steps: int) -> str:
    """A ``sat -seq <steps> ... -show`` dump whose ``o`` diverges at step 4:
    a ``Time Signal Name ... Bin`` table, one block per timestep."""
    rows = []
    for step in range(1, steps + 1):
        for name in ("clk", "rst"):
            for side in ("gold", "gate"):
                rows.append(f"     {step} \\{name}_{side}  0  0  0")
        gold, gate = ("0", "1") if step == 4 else ("0", "0")
        rows.append(f"     {step} \\o_gold  0  0  {gold}")
        rows.append(f"     {step} \\o_gate  1  1  {gate}")
    return (
        "Solving problem with 9 variables and 9 clauses..\n"
        "SAT proof finished - model found: FAIL!\n\n"
        "  Time Signal Name       Dec  Hex  Bin\n"
        "  ----\n" + "\n".join(rows) + "\n\nEnd of script.\n"
    )


def _stub_yosys(stage1_stdout: str, stage2_stdout: str, netlist: str = _NETLIST):
    """``subprocess.run`` for the sequential engine's scripts, stage 1
    writing the flattened netlist its script names before it answers."""

    def _run(cmd, **kwargs):
        if cmd == ["yosys", "-V"]:
            return fake_completed(stdout="Yosys 0.67 (git sha1 deadbeef)\n")
        if cmd[:2] != ["yosys", "-s"]:
            raise AssertionError(f"unexpected subprocess.run call in stub: {cmd!r}")
        script_path = cmd[2]
        if script_path.endswith("stage1.ys"):
            script = Path(script_path).read_text(encoding="utf-8")
            (netlist_path,) = re.findall(r"^write_verilog -noattr (.+)$", script, re.M)
            Path(netlist_path).write_text(netlist, encoding="utf-8")
            return fake_completed(stdout=stage1_stdout)
        if script_path.endswith(("stage2.ys", "transition_analysis.ys")):
            return fake_completed(stdout=stage2_stdout)
        raise AssertionError(f"unexpected yosys script in stub: {script_path!r}")

    return _run


def _request(tmp_path: Path, **extra) -> str:
    for name in ("gold", "gate"):
        (tmp_path / f"{name}.v").write_text("module t; endmodule\n", encoding="utf-8")
    request = {
        "engine": "yosys-sequential",
        "gold": {"sources": ["gold.v"], "top": "t"},
        "gate": {"sources": ["gate.v"], "top": "t"},
        **extra,
    }
    path = tmp_path / "r.json"
    path.write_text(json.dumps(request), encoding="utf-8")
    return str(path)


def _confirm(confirmed: bool):
    def _fake(*, counterexample, diagnostics, **_):
        counterexample["confirmed_by_simulation"] = confirmed
        counterexample["simulation"] = {"cycles": [], "diverging_outputs": []}

    return _fake


def test_run_from_a_reset_echoes_it_and_adds_its_cycles_to_the_trace(
    tmp_path, monkeypatch
):
    request = _request(tmp_path, reset=_RESET)
    monkeypatch.setattr(
        equiv.subprocess,
        "run",
        _stub_yosys(_STAGE1_UNPROVEN, _sat_seq_fail_text(7)),
    )
    monkeypatch.setattr(
        equiv_sequential, "_confirm_sequential_counterexample", _confirm(True)
    )

    report = run_equiv(request)

    assert report["status"] == "counterexample"
    assert list(report).index("reset") == list(report).index("induction_depth") + 1
    assert report["reset"] == _RESET
    counterexample = report["counterexample"]
    assert counterexample["reset_cycles"] == 3
    assert [cycle["time"] for cycle in counterexample["cycles"]] == list(range(1, 8))
    assert counterexample["first_diverging_cycle"] == 4
    assert _sat_line(report["artifacts"]["stage2_script_path"]).startswith(
        "sat -seq 7 -set-init-zero -set-at 1 rst 1'b1 -set-at 2 rst 1'b1 "
        "-set-at 3 rst 1'b1 -set-at 1 clk 1'b0 -set-at 2 clk 1'b1 -set-at 3 clk 1'b0 "
        "-prove-skip 3 -prove-asserts"
    )


def test_a_reset_trace_the_replay_does_not_reproduce_is_inconclusive(
    tmp_path, monkeypatch
):
    """The reset moves the search's start, never the verdict rule: a
    divergence is ``"counterexample"`` only when the replay reproduces it."""
    monkeypatch.setattr(
        equiv.subprocess,
        "run",
        _stub_yosys(_STAGE1_UNPROVEN, _sat_seq_fail_text(7)),
    )
    monkeypatch.setattr(
        equiv_sequential, "_confirm_sequential_counterexample", _confirm(False)
    )

    report = run_equiv(_request(tmp_path, reset=_RESET))

    assert report["status"] == "inconclusive"
    assert report["counterexample"]["confirmed_by_simulation"] is False


def test_a_reset_search_that_finds_nothing_says_where_it_started_from(
    tmp_path, monkeypatch
):
    monkeypatch.setattr(
        equiv.subprocess,
        "run",
        _stub_yosys(
            _STAGE1_UNPROVEN, "SAT proof finished - no model found: SUCCESS!\n"
        ),
    )
    monkeypatch.setattr(
        equiv_sequential, "_confirm_sequential_counterexample", _confirm(True)
    )

    report = run_equiv(_request(tmp_path, reset=_RESET))
    (warning,) = [
        d for d in report["diagnostics"] if d["code"] == "unproven_by_induction"
    ]

    assert report["status"] == "inconclusive" and report["counterexample"] is None
    assert "from the state request.reset produces" in warning["message"]


def test_a_reset_naming_no_input_port_is_an_error_when_stage_two_runs(
    tmp_path, monkeypatch
):
    monkeypatch.setattr(
        equiv.subprocess,
        "run",
        _stub_yosys(_STAGE1_UNPROVEN, _sat_seq_fail_text(7)),
    )
    monkeypatch.setattr(
        equiv_sequential, "_confirm_sequential_counterexample", _confirm(True)
    )
    for name in ("nope", "o"):
        with pytest.raises(EquivError, match=f"request.{RESET_FIELD}.input: '{name}'"):
            run_equiv(_request(tmp_path, reset={"input": name, "active_level": 1}))


@pytest.mark.parametrize("stage1_stdout", [_STAGE1_ALL_PROVEN, _STAGE1_UNPROVEN])
def test_a_reset_naming_no_input_port_is_an_error_however_stage_one_ended(
    tmp_path, monkeypatch, stage1_stdout
):
    """Stage 1 proving the pair does not let a reset naming no port pass:
    the request error names the field however stage 1 ended."""
    monkeypatch.setattr(
        equiv.subprocess,
        "run",
        _stub_yosys(stage1_stdout, "SAT proof finished - no model found: SUCCESS!\n"),
    )
    request = _request(tmp_path, reset={"input": "nope", "active_level": 1})

    with pytest.raises(EquivError, match=f"request.{RESET_FIELD}.input: 'nope'"):
        run_equiv(request)


def test_a_valid_reset_on_a_pair_stage_one_proves_is_echoed(tmp_path, monkeypatch):
    monkeypatch.setattr(equiv.subprocess, "run", _stub_yosys(_STAGE1_ALL_PROVEN, ""))

    report = run_equiv(_request(tmp_path, reset=_RESET))

    assert report["status"] == "equivalent"
    assert report["reset"] == _RESET
    assert "reset_cycles" not in (report["counterexample"] or {})
