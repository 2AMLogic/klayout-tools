"""``sim_batch_job_timeout.check_single_unit_job_ceiling`` (issue #8550): the
pre-submit whole-job ceiling check the single-unit batch verbs -- ``klt drc``
and ``klt extract`` -- share. Each verb used to carry a verbatim copy of the
helper; these tests pin what the deduplication must keep identical: the
verbatim warning and refusal messages (part of the JSON contract,
``docs/json-contract.md``), the ``batch_job_ceiling_exceeded`` code, the
verb's own error class and no-fallback suffix, and that
``sim_batch.assess_job_ceiling`` is looked up on the module at call time, so
``monkeypatch.setattr(sim_batch, ...)`` reaches it as before.

``enforce`` (issue #9787) is ``klt drc``'s opt-in: an over-ceiling bound is
refused whatever check mode the request resolved to -- DRC accepts no
``batch.job_ceiling_check`` key, so a verb that only refused under ``enforce``
would still submit -- and the assessment reports the check that was applied.
"""

from __future__ import annotations

import subprocess
import sys

import pytest

from klayout_tools import drc_batch, extract_batch, sim_batch
from klayout_tools import sim_batch_job_timeout as sjt

OVER = {
    "exceeds_ceiling": True,
    "max_job_seconds": 60.0,
    "job_bound_s": 120.0,
    "overhead_s": 10.0,
    "max_job_seconds_source": "the test",
    "check": "warn",
}
WITHIN = {**OVER, "exceeds_ceiling": False, "max_job_seconds": 3600.0}

#: Per verb: the error class the refusal is raised as, the flag the message
#: names, the no-fallback suffix, and the shared body of both messages.
VERBS = {
    "drc": (
        drc_batch.DrcBatchError,
        "--batch-timeout-s",
        drc_batch._NO_FALLBACK,
        "drc job bound 120s (--batch-timeout-s 110 + 10s overhead) exceeds the "
        "fleet's whole-job ceiling of 60s (max_job_seconds from the test); a job "
        "still running at the ceiling is killed. Raise the fleet's max_job_seconds "
        f"(${sim_batch.MAX_JOB_SECONDS_ENV}), or lower --batch-timeout-s to at "
        "most 50",
    ),
    "extract": (
        extract_batch.ExtractError,
        "--timeout-s",
        extract_batch._NO_FALLBACK,
        "extract job bound 120s (--timeout-s 110 + 10s overhead) exceeds the "
        "fleet's whole-job ceiling of 60s (max_job_seconds from the test); a job "
        "still running at the ceiling is killed. Raise the fleet's max_job_seconds "
        f"(${sim_batch.MAX_JOB_SECONDS_ENV}), or lower --timeout-s to at most 50",
    ),
}


def _check(
    verb: str,
    config,
    timeout_s: float,
    assessment: dict,
    monkeypatch,
    enforce: bool = False,
):
    err_cls, timeout_flag, no_fallback, _ = VERBS[verb]
    calls: list[dict] = []

    def _assess(**kwargs):
        calls.append(kwargs)
        return assessment

    monkeypatch.setattr(sim_batch, "assess_job_ceiling", _assess)
    result = sjt.check_single_unit_job_ceiling(
        config,
        timeout_s,
        verb=verb,
        timeout_flag=timeout_flag,
        err_cls=err_cls,
        no_fallback=no_fallback,
        enforce=enforce,
    )
    assert calls == [
        {"unit_count": 1, "per_unit_timeout_s": timeout_s, "config": config}
    ]
    return result


@pytest.mark.parametrize("verb", sorted(VERBS))
def test_within_the_ceiling_returns_the_assessment_and_stays_silent(
    verb, capsys, monkeypatch
):
    config = object()
    assert _check(verb, config, 110.0, WITHIN, monkeypatch) is WITHIN
    assert capsys.readouterr().err == ""


@pytest.mark.parametrize("verb", sorted(VERBS))
def test_over_the_ceiling_warns_verbatim_and_returns_the_assessment(
    verb, capsys, monkeypatch
):
    assessment = _check(verb, None, 110.0, OVER, monkeypatch)
    assert assessment is OVER
    assert capsys.readouterr().err == f"klt {verb}: warning: {VERBS[verb][3]}\n"


@pytest.mark.parametrize("verb", sorted(VERBS))
def test_over_the_ceiling_under_enforce_is_refused_verbatim(verb, capsys, monkeypatch):
    err_cls = VERBS[verb][0]
    with pytest.raises(err_cls) as err:
        _check(verb, None, 110.0, {**OVER, "check": "enforce"}, monkeypatch)
    assert err.value.code == sim_batch.BATCH_JOB_CEILING_CODE
    assert str(err.value) == (
        f"backend 'batch' refused before submission: {VERBS[verb][3]} {VERBS[verb][2]}"
    )
    assert capsys.readouterr().err == ""


@pytest.mark.parametrize("check", sim_batch.JOB_CEILING_CHECK_MODES)
@pytest.mark.parametrize("verb", sorted(VERBS))
def test_enforce_refuses_over_the_ceiling_whatever_the_check_mode(
    verb, capsys, monkeypatch, check
):
    err_cls = VERBS[verb][0]
    with pytest.raises(err_cls) as err:
        _check(verb, None, 110.0, {**OVER, "check": check}, monkeypatch, enforce=True)
    assert err.value.code == sim_batch.BATCH_JOB_CEILING_CODE
    assert str(err.value) == (
        f"backend 'batch' refused before submission: {VERBS[verb][3]} {VERBS[verb][2]}"
    )
    assert capsys.readouterr().err == ""


@pytest.mark.parametrize("verb", sorted(VERBS))
def test_enforce_within_the_ceiling_reports_the_applied_check(
    verb, capsys, monkeypatch
):
    assessment = _check(verb, None, 110.0, WITHIN, monkeypatch, enforce=True)
    assert assessment == {**WITHIN, "check": "enforce"}
    assert WITHIN["check"] == "warn"
    assert capsys.readouterr().err == ""


def test_module_still_imports_without_sim_batch():
    """``sim_batch`` imports this module at load time; the ceiling helper
    must not reverse that edge (it binds ``sim_batch`` when called)."""
    script = (
        "import sys, klayout_tools.sim_batch_job_timeout\n"
        "loaded = {m.rsplit('.', 1)[-1] for m in sys.modules "
        "if m.startswith('klayout_tools.')}\n"
        "assert 'sim_batch' not in loaded, loaded\n"
    )
    proc = subprocess.run(
        [sys.executable, "-c", script], capture_output=True, text=True
    )
    assert proc.returncode == 0, proc.stderr
