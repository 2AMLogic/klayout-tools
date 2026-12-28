"""The register-transition check's post-processing is part of its stage
budget (issue #10996).

Between its two Yosys runs the check loads the analysis design JSON, maps
the registers and builds and writes the comparison circuit in Python. None
of that was counted against ``timeout_s``, so on a large design the check
ran on past its budget until something outside killed the run, which then
had no report. Split out of ``tests/test_equiv_transition.py`` to keep that
module under the 500-line governed-source limit; the fake Yosys and the run
helpers live there. The fake claims 0.5 s per run and the clock is frozen,
so the check's ``elapsed_s`` is exactly those runs plus what a test makes a
post-processing phase take.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from klayout_tools import equiv, equiv_transition
from klayout_tools.equiv import run_equiv
from klayout_tools.equiv_transition import (
    ANALYSIS_SCRIPT,
    MITER_JSON,
    PROOF_LOG,
    PROOF_SCRIPT,
)
from test_equiv_envelope import (
    _SAT_SUCCESS_TEXT,
    _STAGE1,
    _STAGE2,
    _TRANSITION,
    _reaches,
    _request,
)
from test_equiv_envelope import (
    _FakeYosys as _ScriptedYosys,
)
from test_equiv_stage1_timeout import mocked_yosys  # noqa: F401  (pytest fixture)
from test_equiv_transition import _DESIGN, _FakeYosys, _run_outcome
from test_equiv_transition_separator import _SLASH_DESIGN

pytestmark = pytest.mark.usefixtures("frozen_transition_clock")

_PROVEN = "SAT proof finished - no model found: SUCCESS!\n"
#: The budget ``_run_outcome`` gives the check, and the fake's claim per run.
_BUDGET = 60.0
_RUN = 0.5
_ARTIFACTS = (MITER_JSON, PROOF_SCRIPT, PROOF_LOG)

#: Every post-processing phase: the ``equiv_transition`` attribute a test
#: makes slow, how the reason names it, and the proof artifacts on disk once
#: it has ended.
_PHASES = [
    ("_load_analysis", "loading the analysis design JSON", ()),
    ("plan", "mapping the registers", ()),
    ("build_miter", "building the comparison circuit", ()),
    ("_write_proof_script", "writing the proof artifacts", _ARTIFACTS[:2]),
]


def _slow(monkeypatch, clock, target: str, seconds: float) -> None:
    """Make ``equiv_transition.<target>`` take ``seconds`` of clock time."""

    real = getattr(equiv_transition, target)

    def slow(*args, **kwargs):
        clock.advance(seconds)
        return real(*args, **kwargs)

    monkeypatch.setattr(equiv_transition, target, slow)


@pytest.mark.parametrize(("target", "phase", "written"), _PHASES)
def test_a_phase_that_spends_the_budget_ends_the_check_before_the_proof(
    tmp_path, monkeypatch, frozen_transition_clock, target, phase, written
):
    """Each post-processing phase is charged as it ends. One that spends the
    budget makes the check ``inconclusive`` -- naming the phase, with the
    time it took in ``elapsed_s`` -- and the proof never runs, whatever was
    written by then."""

    _slow(monkeypatch, frozen_transition_clock, target, _BUDGET)
    fake = _FakeYosys(_PROVEN)

    outcome = _run_outcome(tmp_path, fake)

    assert fake.scripts == [ANALYSIS_SCRIPT]
    assert outcome.status == "inconclusive"
    assert outcome.block["status"] == "inconclusive"
    assert outcome.block["reason"] == (
        f"the check's {_BUDGET}s budget ran out while {phase} "
        f"({_BUDGET + _RUN}s spent); the proof did not start"
    )
    assert outcome.block["elapsed_s"] == outcome.elapsed_s == _BUDGET + _RUN
    assert outcome.block["violations"] is None
    assert (outcome.miter_path, outcome.script_path, outcome.log_path) == tuple(
        str(tmp_path / name) if name in written else None for name in _ARTIFACTS
    )
    assert [(tmp_path / name).exists() for name in _ARTIFACTS] == [
        name in written for name in _ARTIFACTS
    ]
    assert outcome.diagnostic["code"] == "equiv_transition_inconclusive"
    assert outcome.diagnostic["severity"] == "warning"
    assert outcome.terminal_diagnostic()["message"].endswith(
        "Stage 2 was skipped after the stage 1 timeout."
    )


@pytest.mark.parametrize(("target", "phase", "written"), _PHASES)
def test_a_spent_budget_keeps_the_separator_record_once_a_map_exists(
    tmp_path, monkeypatch, frozen_transition_clock, target, phase, written
):
    """A map built through separator normalisation (issue #11218) is recorded
    on the timeout report of every phase that has one, the mapping phase
    included. Only the design JSON load ends before there is a map."""

    _slow(monkeypatch, frozen_transition_clock, target, _BUDGET)
    fake = _FakeYosys(_PROVEN, design=_SLASH_DESIGN)

    outcome = _run_outcome(tmp_path, fake)

    assert fake.scripts == [ANALYSIS_SCRIPT]
    assert outcome.status == "inconclusive"
    assert phase in outcome.block["reason"]
    assert outcome.block["hierarchy_separator_normalised"] is (
        target != "_load_analysis"
    )


def test_post_processing_time_comes_off_the_proof_budget(
    tmp_path, monkeypatch, frozen_transition_clock
):
    """Within the budget a phase's time is spent all the same: the proof run
    gets only what is left, and ``elapsed_s`` covers the whole check."""

    _slow(monkeypatch, frozen_transition_clock, "plan", 9.5)
    fake = _FakeYosys(_PROVEN)

    outcome = _run_outcome(tmp_path, fake)

    assert outcome.status == "proven"
    assert fake.budgets[PROOF_SCRIPT] == _BUDGET - _RUN - 9.5
    assert (
        f"-timeout {round(_BUDGET - _RUN - 9.5)} "
        in (tmp_path / PROOF_SCRIPT).read_text()
    )
    assert outcome.block["elapsed_s"] == _RUN + 9.5 + _RUN


def test_a_budget_spent_to_its_last_second_does_not_start_the_proof(
    tmp_path, monkeypatch, frozen_transition_clock
):
    """No time left is no budget, however exactly it ran out."""

    _slow(monkeypatch, frozen_transition_clock, "plan", _BUDGET - _RUN)
    fake = _FakeYosys(_PROVEN)

    outcome = _run_outcome(tmp_path, fake)

    assert fake.scripts == [ANALYSIS_SCRIPT]
    assert outcome.status == "inconclusive"
    assert "(60.0s spent)" in outcome.block["reason"]
    assert outcome.block["elapsed_s"] == _BUDGET


@pytest.mark.usefixtures("real_build_identity_git", "mocked_yosys")
def test_a_spent_budget_falls_through_to_stage_two_and_still_reports(
    tmp_path, monkeypatch, frozen_transition_clock
):
    """Through ``run_equiv`` with a completed stage 1: the check running out
    of budget goes as a transition-check timeout goes (``docs/cli/equiv.md``)
    -- a ``warning``, then the bounded counterexample search (stage 2)
    decides as before, and the run ends with its report."""

    fake = _ScriptedYosys(_reaches(_STAGE2, _SAT_SUCCESS_TEXT))
    monkeypatch.setattr(equiv.subprocess, "run", fake)
    monkeypatch.setattr(
        equiv_transition, "_load_analysis", lambda path: (_DESIGN, None)
    )
    _slow(monkeypatch, frozen_transition_clock, "plan", _BUDGET)

    report = run_equiv(_request(tmp_path, "yosys-sequential"))

    assert fake.scripts == [_STAGE1, _TRANSITION, _STAGE2]
    assert report["status"] == "inconclusive"
    check = report["transition_check"]
    assert check["status"] == "inconclusive"
    assert "budget ran out while mapping the registers" in check["reason"]
    assert check["elapsed_s"] >= _BUDGET
    (warning,) = [
        entry
        for entry in report["diagnostics"]
        if entry["code"] == "equiv_transition_inconclusive"
    ]
    assert warning["severity"] == "warning"
    assert warning["message"].endswith(
        "the bounded counterexample search (stage 2) decides"
    )
    assert report["artifacts"]["stage2_script_path"] is not None
    assert Path(report["artifacts"]["stage2_script_path"]).is_file()
