"""Transition proofs and partial resume records after a sequential stage-1 timeout."""

import json
import os
import shutil
from pathlib import Path

import pytest

from helpers.subprocess_fakes import fake_completed
from klayout_tools import _paths as paths_module
from klayout_tools import equiv, equiv_sequential, equiv_transition
from klayout_tools.equiv import run_equiv
from klayout_tools.equiv_transition import ANALYSIS_SCRIPT, PROOF_SCRIPT
from test_equiv_transition import (
    _DFF_GOLD,
    _FAIL_TABLE,
    STAGE1_SCRIPT,
    STAGE2_SCRIPT,
    _codes,
    _FakeYosys,
    _request,
)

#: Exact stage splits: the transition check's post-processing clock is
#: frozen (#10996), so the fake's claimed run times are all it reports.
pytestmark = pytest.mark.usefixtures("frozen_transition_clock")

_STAGE1_TIMEOUT_MESSAGE = (
    "yosys (stage 1: equiv_make/equiv_induct) did not complete within 60.0s "
    "(process killed) -- stage 1 supplies no evidence of equivalence"
)


@pytest.fixture
def mocked_yosys(monkeypatch):
    """Resolve the bare ``yosys`` name without consulting ``PATH`` and answer
    its ``-V`` version probe from canned data, so a run whose ``run_yosys``
    callable is a :class:`_FakeYosys` spawns nothing at all."""

    real_which = shutil.which
    real_run = equiv.subprocess.run

    def fake_which(cmd, *args, **kwargs):
        return cmd if cmd == "yosys" else real_which(cmd, *args, **kwargs)

    def fake_run(cmd, *args, **kwargs):
        if cmd == ["yosys", "-V"]:
            return fake_completed(stdout="Yosys 0.67 (git sha1 deadbeef)\n")
        return real_run(cmd, *args, **kwargs)

    monkeypatch.setattr(paths_module.shutil, "which", fake_which)
    monkeypatch.setattr(equiv.subprocess, "run", fake_run)


def _after_stage1_timeout(tmp_path: Path, monkeypatch, fake: _FakeYosys) -> dict:
    """``run_equiv`` with stage 1 killed and the transition stage answered by
    ``fake``: the stage's own ``timeout_s`` is the default 60 s."""

    monkeypatch.setattr(equiv_sequential, "_run_yosys_subprocess", fake)
    report = run_equiv(_request(tmp_path, _DFF_GOLD, _DFF_GOLD))

    # Every stage got the one-stage budget in full: the transition stage's
    # budget is independent of what stage 1 spent, and shares it between
    # its own two runs. Stage 2 was never asked for.
    assert fake.budgets[STAGE1_SCRIPT] == 60.0
    assert STAGE2_SCRIPT not in fake.scripts
    assert not (tmp_path / ".klt" / "equiv" / STAGE2_SCRIPT).exists()
    assert report["artifacts"]["stage2_script_path"] is None
    assert report["artifacts"]["stage2_log_path"] is None
    # The timed-out attempt is still only a partial marker, never a commit.
    record = json.loads(
        (tmp_path / ".klt" / "equiv" / "stage1.commit.json").read_text()
    )
    assert record["partial"] is True
    assert record["reason"] == "process_timeout"
    assert report["diagnostics"][0] == {
        "severity": "error",
        "code": "process_timeout",
        "message": _STAGE1_TIMEOUT_MESSAGE,
    }
    return report


def test_stage1_timeout_then_a_proven_transition_is_equivalent(
    tmp_path, monkeypatch, mocked_yosys
):
    fake = _FakeYosys(
        "SAT proof finished - no model found: SUCCESS!\n", kill_stage1=True
    )

    report = _after_stage1_timeout(tmp_path, monkeypatch, fake)

    assert report["status"] == "equivalent"
    assert report["counterexample"] is None
    assert _codes(report) == ["process_timeout", "equiv_transition_proven"]
    check = report["transition_check"]
    assert check["status"] == "proven"
    assert check["elapsed_s"] == 1.0
    # Stage 1's 0.5 s plus the proof's 1.0 s: the stage split is readable.
    assert report["elapsed_s"] == 1.5
    assert fake.scripts == [STAGE1_SCRIPT, ANALYSIS_SCRIPT, PROOF_SCRIPT]
    assert fake.budgets[ANALYSIS_SCRIPT] == 60.0
    assert fake.budgets[PROOF_SCRIPT] == 59.5
    for key in (
        "transition_miter_path",
        "transition_script_path",
        "transition_log_path",
    ):
        assert os.path.isfile(report["artifacts"][key])


@pytest.mark.parametrize(
    ("fake", "status", "severity", "violations", "elapsed_s", "total_s"),
    [
        (
            _FakeYosys(_FAIL_TABLE, kill_stage1=True),
            "not_proven",
            "info",
            ["reg.q[0].D"],
            1.0,
            1.5,
        ),
        (
            _FakeYosys("", kill_stage1=True, fail_analysis=True),
            "unsupported",
            "info",
            None,
            0.5,
            1.0,
        ),
        (
            _FakeYosys("", kill_stage1=True, kill="analysis"),
            "inconclusive",
            "warning",
            None,
            0.5,
            1.0,
        ),
        (
            _FakeYosys("", kill_stage1=True, kill="proof"),
            "inconclusive",
            "warning",
            None,
            1.0,
            1.5,
        ),
    ],
)
def test_stage1_timeout_without_a_proof_stays_inconclusive(
    tmp_path,
    monkeypatch,
    mocked_yosys,
    fake,
    status,
    severity,
    violations,
    elapsed_s,
    total_s,
):
    """A timed-out stage supplies no evidence, so only a proof is a verdict:
    every other transition outcome leaves the run ``"inconclusive"`` -- never
    ``"counterexample"`` either, since stage 2 did not run -- with the
    timeout kept first and the transition diagnostic appended after it."""

    report = _after_stage1_timeout(tmp_path, monkeypatch, fake)

    assert report["status"] == "inconclusive"
    assert report["counterexample"] is None
    assert _codes(report) == ["process_timeout", f"equiv_transition_{status}"]
    assert report["diagnostics"][1]["severity"] == severity
    assert "Stage 2 was skipped" in report["diagnostics"][1]["message"]
    check = report["transition_check"]
    assert check["status"] == status
    assert check["elapsed_s"] == elapsed_s
    assert check["violations"] == violations
    assert report["elapsed_s"] == total_s


def test_stage1_timeout_then_a_spent_transition_budget_still_reports(
    tmp_path, monkeypatch, mocked_yosys, frozen_transition_clock
):
    """The check's own post-processing runs out of its budget (issue #10996):
    that is a transition-check timeout like any other -- the run ends
    ``"inconclusive"`` with the stage-1 timeout first and the check's warning
    after it -- instead of running on past the budget with no report."""

    real_plan = equiv_transition.plan

    def slow_plan(document, sharing=None):
        frozen_transition_clock.advance(100.0)
        return real_plan(document, sharing)

    monkeypatch.setattr(equiv_transition, "plan", slow_plan)
    fake = _FakeYosys("", kill_stage1=True)

    report = _after_stage1_timeout(tmp_path, monkeypatch, fake)

    assert PROOF_SCRIPT not in fake.scripts
    check = report["transition_check"]
    assert check["status"] == "inconclusive"
    assert check["reason"] == (
        "the check's 60.0s budget ran out while mapping the registers "
        "(100.5s spent); the proof did not start"
    )
    # Stage 1's 0.5 s, then the check's analysis run and the overrun.
    assert check["elapsed_s"] == 100.5
    assert report["elapsed_s"] == 101.0
    assert _codes(report) == ["process_timeout", "equiv_transition_inconclusive"]


def test_resume_discards_partial_record_after_transition_timeout(
    tmp_path, monkeypatch, mocked_yosys
):
    fake = _FakeYosys("", kill_stage1=True, kill="analysis")
    first = _after_stage1_timeout(tmp_path, monkeypatch, fake)
    assert first["transition_check"]["status"] == "inconclusive"

    resumed = run_equiv(str(tmp_path / "r.json"), resume=True)
    assert resumed["status"] == "inconclusive"
    assert resumed["resume"]["resumed_stage"] == 0
    assert _codes(resumed) == [
        "resume_stage_record_discarded",
        "process_timeout",
        "equiv_transition_inconclusive",
    ]
    record = json.loads((tmp_path / ".klt/equiv/stage1.commit.json").read_text())
    assert record["partial"] is True


def test_killed_stage_logs_partial_streams_but_cannot_commit_a_proof(tmp_path):
    request = Path(_request(tmp_path, _DFF_GOLD, _DFF_GOLD))
    binary = tmp_path / "yosys"
    binary.write_text(
        "#!/bin/sh\n"
        'case "$2" in\n'
        "*equiv_seq_stage1.ys)\n"
        "  echo 'Executing EQUIV_INDUCT pass'\n"
        "  echo 'Equivalence successfully proven!'\n"
        "  printf 'partial stderr: \\377' >&2\n"
        "  exec sleep 30 ;;\n"
        "esac\n"
    )
    binary.chmod(0o755)
    request.write_text(
        json.dumps({**json.loads(request.read_text()), "yosys_binary": str(binary)})
    )

    for resume in (False, True):
        report = run_equiv(str(request), timeout_s=0.5, resume=resume)
        log = Path(report["artifacts"]["log_path"]).read_text()
        assert "Executing EQUIV_INDUCT pass" in log
        assert "Equivalence successfully proven!" in log
        assert "partial stderr: \ufffd" in log
        assert report["status"] == "inconclusive"
        assert "process_timeout" in _codes(report)
        assert report["coverage"]["equiv_cells"] is None
        record = json.loads((tmp_path / ".klt/equiv/stage1.commit.json").read_text())
        assert record["partial"] is True
        if resume:
            assert report["resume"]["resumed_stage"] == 0
            assert "resume_stage_record_discarded" in _codes(report)


def test_early_model_then_stage1_timeout_charges_each_check_once(
    tmp_path, monkeypatch, mocked_yosys
):
    fake = _FakeYosys(_FAIL_TABLE, kill_stage1=True)
    monkeypatch.setattr(equiv_sequential, "_run_yosys_subprocess", fake)
    request = Path(_request(tmp_path, _DFF_GOLD, _DFF_GOLD))
    request.write_text(
        json.dumps({**json.loads(request.read_text()), "transition_first": True})
    )

    for resume in (False, True):
        fake.scripts.clear()
        report = run_equiv(str(request), resume=resume)
        assert fake.scripts == [ANALYSIS_SCRIPT, PROOF_SCRIPT, STAGE1_SCRIPT]
        assert fake.budgets[STAGE1_SCRIPT] == 60.0
        assert report["status"] == "inconclusive"
        assert report["elapsed_s"] == 1.5
        assert report["transition_check"]["elapsed_s"] == 1.0
        assert _codes(report)[-2:] == ["process_timeout", "equiv_transition_not_proven"]
        if resume:
            assert report["resume"]["resumed_stage"] == 0
