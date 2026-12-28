"""Tests for the counterexample-replay compile budget of ``klt equiv``
(issue #11624).

The replay compile step had one fixed budget per backend (30 s for
``iverilog``, 300 s for ``verilator``) that no request field could raise,
so on a large netlist the replay was lost to ``simulation_unavailable``.
``request.replay_compile_timeout_s`` now overrides both defaults, is
refused up front when malformed, and a compile that exceeds the budget is
reported naming the budget actually applied. Split out of
``tests/test_equiv.py`` to keep that file under its per-file size ceiling
(issue #2766).
"""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

from helpers.subprocess_fakes import fake_completed
from klayout_tools import _paths as paths_module
from klayout_tools import equiv_replay, equiv_replay_backends
from klayout_tools.equiv import EquivError, run_equiv

pytestmark = pytest.mark.usefixtures("real_build_identity_git")

_FIELD = "replay_compile_timeout_s"

_GOLD_AND = """\
module top(input a, input b, output y);
  assign y = a & b;
endmodule
"""

_GATE_OR = """\
module top(input a, input b, output y);
  assign y = a | b;
endmodule
"""

_SAT_FAIL_TEXT = """
Solving problem with 25 variables and 59 clauses..
SAT proof finished - model found: FAIL!

  Signal Name             Dec       Hex           Bin
  --------------- ----------- --------- -------------
  \\gate_y                   1         1             1
  \\gold_y                   0         0             0
  \\in_a                     1         1             1
  \\in_b                     0         0             0

End of script.
"""

_REPLAY_DIVERGES = "EQUIV_SIM gold y 0\nEQUIV_SIM gate y 1\n"


@pytest.fixture(autouse=True)
def _bare_name_binary_resolution(monkeypatch):
    """Resolve the bare ``yosys``/``iverilog``/``vvp`` names to themselves, so
    the stubbed ``subprocess.run`` sees the bare-name argv whatever this
    host's ``$PATH`` holds (the stub ``tests/test_equiv.py`` uses)."""
    real_which = shutil.which

    def _which(cmd, *args, **kwargs):
        if cmd in ("yosys", "iverilog", "vvp"):
            return cmd
        return real_which(cmd, *args, **kwargs)

    monkeypatch.setattr(paths_module.shutil, "which", _which)


# --- resolution ------------------------------------------------------------- #


@pytest.mark.parametrize(("backend", "default"), [("iverilog", 30), ("verilator", 300)])
def test_unset_field_keeps_each_backend_default(backend, default):
    """A request that sets nothing gets exactly the budget it always had;
    an explicit ``null`` is the same as omitted."""
    assert equiv_replay_backends.replay_compile_timeout_s(backend, {}) == default
    assert (
        equiv_replay_backends.replay_compile_timeout_s(backend, {_FIELD: None})
        == default
    )


@pytest.mark.parametrize("backend", ["iverilog", "verilator"])
def test_request_field_overrides_either_backend(backend):
    assert equiv_replay_backends.replay_compile_timeout_s(backend, {_FIELD: 900}) == 900


@pytest.mark.parametrize("bad", [0, -5, "300", True, float("inf"), float("nan")])
def test_malformed_field_is_a_request_error(bad):
    with pytest.raises(
        EquivError, match=f"request.{_FIELD} must be a positive finite number"
    ):
        equiv_replay_backends.replay_compile_timeout_s("iverilog", {_FIELD: bad})


# --- the budget reaching the compile subprocess ----------------------------- #


def _is_compile_step(cmd: list[str]) -> bool:
    return cmd[:2] == ["iverilog", "-g2012"] or cmd[0] == "verilator"


def _run_replay(tmp_path: Path, monkeypatch, *, request_doc: dict, backend: str):
    """``run_replay_backend`` under a ``subprocess.run`` stub that records
    each call's ``timeout``; ``(result, {step: timeout})``."""
    seen: dict[str, float] = {}

    def _run(cmd, **kwargs):
        step = "compile" if _is_compile_step(cmd) else "run"
        seen[step] = kwargs.get("timeout")
        if step == "run":
            return fake_completed(stdout=_REPLAY_DIVERGES)
        return fake_completed(returncode=0)

    monkeypatch.setattr(equiv_replay_backends.subprocess, "run", _run)
    result = equiv_replay_backends.run_replay_backend(
        backend=backend,
        netlist_path=str(tmp_path / "netlist.v"),
        tb_path=str(tmp_path / "tb.v"),
        output_dir=str(tmp_path),
        stem="equiv_tb",
        request_doc=request_doc,
        request_dir=str(tmp_path),
    )
    return result, seen


@pytest.mark.parametrize(
    ("backend", "request_doc", "expected"),
    [
        ("iverilog", {}, 30),
        ("verilator", {}, 300),
        ("iverilog", {_FIELD: 900}, 900),
        ("verilator", {_FIELD: 900}, 900),
    ],
)
def test_effective_budget_reaches_the_compile_subprocess(
    tmp_path, monkeypatch, backend, request_doc, expected
):
    result, seen = _run_replay(
        tmp_path, monkeypatch, request_doc=request_doc, backend=backend
    )

    assert result[1] is None
    assert seen["compile"] == expected
    # The run step keeps its own, unaffected budget.
    assert seen["run"] == 30


@pytest.mark.parametrize(
    ("backend", "request_doc", "budget"),
    [
        ("iverilog", {}, 30),
        ("iverilog", {_FIELD: 900}, 900),
        ("verilator", {_FIELD: 7.5}, 7.5),
    ],
)
def test_compile_timeout_diagnostic_names_the_budget_applied(
    tmp_path, monkeypatch, backend, request_doc, budget
):
    def _run(cmd, **kwargs):
        if _is_compile_step(cmd):
            raise subprocess.TimeoutExpired(cmd=cmd, timeout=kwargs.get("timeout"))
        raise AssertionError(f"unexpected subprocess.run call: {cmd!r}")

    monkeypatch.setattr(equiv_replay_backends.subprocess, "run", _run)
    stdout, failure, _ = equiv_replay_backends.run_replay_backend(
        backend=backend,
        netlist_path=str(tmp_path / "netlist.v"),
        tb_path=str(tmp_path / "tb.v"),
        output_dir=str(tmp_path),
        stem="equiv_tb",
        request_doc=request_doc,
        request_dir=str(tmp_path),
    )

    assert stdout is None
    tool = "iverilog" if backend == "iverilog" else "verilator"
    assert failure == (
        f"{tool} did not complete within {budget}s while compiling the "
        "counterexample-confirmation testbench"
    )


# --- through ``run_equiv`` -------------------------------------------------- #


def test_compile_timeout_is_a_simulation_unavailable_diagnostic(tmp_path, monkeypatch):
    """An exceeded budget degrades exactly as before -- the solver's verdict
    stands, ``confirmed_by_simulation`` stays ``null`` -- with the diagnostic
    naming the limit actually applied."""

    def _run(cmd, **kwargs):
        if _is_compile_step(cmd):
            raise subprocess.TimeoutExpired(cmd=cmd, timeout=kwargs.get("timeout"))
        raise AssertionError(f"unexpected subprocess.run call: {cmd!r}")

    monkeypatch.setattr(equiv_replay_backends.subprocess, "run", _run)
    counterexample = {
        "inputs": {"a": {"width": 1, "bin": "0"}},
        "gold_outputs": {"y": {"width": 1, "bin": "0"}},
        "gate_outputs": {"y": {"width": 1, "bin": "1"}},
        "diverging_outputs": ["y"],
        "confirmed_by_simulation": None,
        "simulation": None,
    }
    diagnostics: list[dict] = []

    equiv_replay.confirm_counterexample(
        counterexample=counterexample,
        netlist_path=str(tmp_path / "netlist.v"),
        output_dir=str(tmp_path),
        diagnostics=diagnostics,
        request_doc={_FIELD: 600},
        request_dir=str(tmp_path),
    )

    assert counterexample["confirmed_by_simulation"] is None
    assert counterexample["simulation"] is None
    assert diagnostics == [
        {
            "severity": "warning",
            "code": "simulation_unavailable",
            "message": "iverilog did not complete within 600s while compiling the "
            "counterexample-confirmation testbench",
        }
    ]


def _broken_pair_request(tmp_path: Path, **extra) -> str:
    (tmp_path / "gold.v").write_text(_GOLD_AND, encoding="utf-8")
    (tmp_path / "gate.v").write_text(_GATE_OR, encoding="utf-8")
    request = {
        "gold": {"sources": ["gold.v"], "top": "top"},
        "gate": {"sources": ["gate.v"], "top": "top"},
        **extra,
    }
    path = tmp_path / "r.json"
    path.write_text(json.dumps(request), encoding="utf-8")
    return str(path)


def _mock_pipeline_run(calls: list):
    """A ``subprocess.run`` stand-in answering every call a counterexample
    ``run_equiv`` makes -- the yosys proof and version probe, the ``iverilog``
    compile and ``vvp`` run -- recording ``(argv, timeout)`` as it goes."""

    def _run(cmd, **kwargs):
        calls.append((cmd, kwargs.get("timeout")))
        if cmd[0] == "yosys":
            if cmd[1] == "-V":
                return fake_completed(stdout="Yosys 0.67 (git sha1 deadbeef)\n")
            return fake_completed(stdout=_SAT_FAIL_TEXT)
        if cmd[:2] == ["iverilog", "-V"]:
            return fake_completed(stdout="Icarus Verilog version 12.0 (stable)\n")
        if cmd[0] == "vvp":
            return fake_completed(stdout=_REPLAY_DIVERGES)
        return fake_completed(returncode=0)

    return _run


def test_request_field_reaches_the_replay_compile_through_run_equiv(
    tmp_path, monkeypatch
):
    calls: list = []
    monkeypatch.setattr(
        equiv_replay_backends.subprocess, "run", _mock_pipeline_run(calls)
    )

    report = run_equiv(_broken_pair_request(tmp_path, **{_FIELD: 120}))

    assert report["status"] == "counterexample"
    assert report["counterexample"]["confirmed_by_simulation"] is True
    compile_calls = [entry for entry in calls if _is_compile_step(entry[0])]
    assert [timeout for _, timeout in compile_calls] == [120]


@pytest.mark.parametrize("bad", [0, "120", -1])
def test_malformed_field_is_refused_before_any_proof_runs(tmp_path, monkeypatch, bad):
    """Exit ``1`` naming the field before Yosys is ever launched, exactly as a
    malformed ``timeout_s`` is -- not only when a counterexample happens to
    reach the replay compile that reads the field."""
    calls: list = []
    monkeypatch.setattr(
        equiv_replay_backends.subprocess, "run", _mock_pipeline_run(calls)
    )

    with pytest.raises(EquivError, match=f"request.{_FIELD} must be a positive"):
        run_equiv(_broken_pair_request(tmp_path, **{_FIELD: bad}))

    assert [cmd for cmd, _ in calls if cmd[0] == "yosys"] == []
