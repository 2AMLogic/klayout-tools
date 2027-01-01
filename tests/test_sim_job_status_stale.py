"""The ``stale`` verdict on a ``klt sim --job-status`` read.

A job cancelled, then reported ``running`` again hours later with a frozen
status record, is named stale (issue #9375). The verdict itself
(``STALE_AFTER_S``, issue #4616) is ``test_sim_batch_async.py``'s; the
reported shape and the edge cases around it were split out of that file to
keep it at its file-size ceiling. The budget-aware threshold of issue #9712
-- a healthy ``running`` / ``executing`` unit that outlives 900 s must not
read like a lost job -- is tested here too.
"""

from __future__ import annotations

import json
import subprocess
from datetime import timedelta

import pytest

from helpers.subprocess_fakes import fake_completed
from klayout_tools import sim_batch_async as sba
from klayout_tools.cli import main, sim_job_status
from test_sim_batch import (
    _batch_request,
    _FakeRunner,
    _install_fake_batch_transport,
    _status,
)
from test_sim_batch_async import _UPDATED_AT, _read_at, _setup

_THREE_HOURS = 3 * 3600
_RELAUNCHED = {"detail": "executing", "elapsed_seconds": 11}


def test_job_status_running_job_three_hours_old_is_marked_stale(tmp_path, monkeypatch):
    status = _read_at(
        tmp_path, monkeypatch, _status("running", **_RELAUNCHED), _THREE_HOURS
    )

    assert status["state"] == "running"
    assert status["elapsed_seconds"] == 11
    assert status["stale"] is True
    assert status["stale_seconds"] == float(_THREE_HOURS)


def test_cli_job_status_names_a_relaunched_running_job_stale(
    tmp_path, monkeypatch, capsys
):
    runner = _FakeRunner()
    runner.default = fake_completed(_status("running", **_RELAUNCHED))
    path = _setup(tmp_path, monkeypatch, runner)
    real = sim_job_status.read_job_status
    monkeypatch.setattr(
        sim_job_status,
        "read_job_status",
        lambda request, job_id, **kw: real(
            request, job_id, **kw, now=_UPDATED_AT + timedelta(seconds=_THREE_HOURS)
        ),
    )

    argv = ["sim", str(path), "--job-status", "klt-sim-deadbeef", "--format", "json"]
    assert main(argv) == 0
    status = json.loads(capsys.readouterr().out)

    assert status["state"] == "running"
    assert status["detail"] == "executing"
    assert status["elapsed_seconds"] == 11
    assert status["stale"] is True
    assert status["stale_seconds"] == float(_THREE_HOURS)


def test_job_status_missing_updated_at_makes_no_stale_claim(tmp_path, monkeypatch):
    document = json.loads(_status("running", **_RELAUNCHED))
    del document["updated_at"]

    status = _read_at(tmp_path, monkeypatch, json.dumps(document), _THREE_HOURS)

    assert "stale" not in status
    assert "updated_at" not in status


def test_job_status_two_reads_of_a_frozen_record_differ_only_in_stale_seconds(
    tmp_path, monkeypatch
):
    """The record is frozen, so ``stale_seconds`` is what moves between two
    polls of a wedged job."""
    text = _status("running", **_RELAUNCHED)

    first = _read_at(tmp_path, monkeypatch, text, _THREE_HOURS)
    second = _read_at(tmp_path, monkeypatch, text, _THREE_HOURS + 60)

    assert first["updated_at"] == second["updated_at"]
    assert first["elapsed_seconds"] == second["elapsed_seconds"] == 11
    assert first["stale"] is True and second["stale"] is True
    assert second["stale_seconds"] - first["stale_seconds"] == 60.0


# --- issue #9712: a running / executing record is stale only past its budget ---

#: The record the harness writes just before it starts a one-unit job command
#: (the report's ``elapsed_seconds: 3``, frozen for the whole run).
_ONE_UNIT = {"detail": "executing", "elapsed_seconds": 3}
#: Joined-argv tail of a ``job.json`` *content* read; a pending job's
#: ``head-object`` probe of the same key does not match it.
_SPEC_READ = "/job.json -"
_PROGRESS = {"sim_time_s": 1.5e-6, "stop_time_s": 1e-5}


def _spec(**fields) -> subprocess.CompletedProcess:
    """A ``job.json`` read answered with a job spec document."""
    return fake_completed(json.dumps({"cmd": "true"} | fields))


#: The reported jobs' spec: ``options.timeout_s`` 3000 plus the 120 s job
#: overhead, so stale only from 3150 s (the harness's 30 s kill grace added).
_LONG_UNIT_JOB = _spec(timeout_seconds=3120)


def _calls_beside_token_read(runner):
    """Every command of a status read but its one ``job.json`` *head*, which
    looks for a ``--submit-token`` (issue #10745) and reads no spec."""
    assert len(runner.argvs_matching("head-object")) == 1
    return [argv for argv in runner.calls if "head-object" not in argv]


def _read_record_at(
    tmp_path, monkeypatch, state, age_s, job_json=_LONG_UNIT_JOB, **overrides
):
    """``(runner, payload)`` for one read of a ``state`` record ``age_s`` old
    whose ``job.json`` is answered by ``job_json``."""
    runner = _FakeRunner()
    runner.default = fake_completed(_status(state, **overrides))
    if job_json is not None:
        runner.queue("job.json", job_json)
    _install_fake_batch_transport(monkeypatch, runner=runner)
    payload = sba.read_job_status(
        _batch_request(tmp_path),
        "klt-sim-deadbeef",
        now=_UPDATED_AT + timedelta(seconds=age_s),
    )
    return runner, payload


def _read_executing_at(
    tmp_path, monkeypatch, age_s, job_json=_LONG_UNIT_JOB, **overrides
):
    """``(runner, payload)`` for one read of a ``running / executing`` record
    ``age_s`` old."""
    return _read_record_at(
        tmp_path, monkeypatch, "running", age_s, job_json, **(_ONE_UNIT | overrides)
    )


@pytest.mark.parametrize("age_s", [2561, 2714])
def test_reported_healthy_units_are_not_stale_inside_their_budget(
    tmp_path, monkeypatch, age_s
):
    """The two jobs of the report: 2564 s and 2717 s from launch to ``done``
    with ``options.timeout_s`` 3000, each read 3 s after launch."""
    runner, status = _read_executing_at(tmp_path, monkeypatch, age_s)

    assert "stale" not in status
    assert "stale_seconds" not in status
    # Runner-owned fields pass through as written, and nothing is invented.
    assert status["state"] == "running"
    assert status["terminal"] is False
    assert status["detail"] == "executing"
    assert status["elapsed_seconds"] == 3
    assert status["updated_at"] == "2026-09-18T00:05:00Z"
    assert "progress" not in status
    # The wider threshold cost exactly one bounded spec read.
    assert len(runner.argvs_matching(_SPEC_READ)) == 1
    assert len(_calls_beside_token_read(runner)) == 2


def test_executing_record_at_its_deadline_is_not_stale(tmp_path, monkeypatch):
    _, status = _read_executing_at(tmp_path, monkeypatch, 3150)

    assert "stale" not in status
    assert "stale_seconds" not in status


@pytest.mark.parametrize("age_s", [3150.5, 4000])
def test_executing_record_past_timeout_plus_kill_grace_is_stale(
    tmp_path, monkeypatch, age_s
):
    _, status = _read_executing_at(tmp_path, monkeypatch, age_s)

    assert status["stale"] is True
    # The age of ``updated_at`` itself, never the amount past the deadline.
    assert status["stale_seconds"] == float(age_s)
    assert status["state"] == "running"
    assert status["elapsed_seconds"] == 3


def test_short_timeout_does_not_lower_the_900s_floor(tmp_path, monkeypatch):
    short = _spec(timeout_seconds=30)
    _, inside = _read_executing_at(tmp_path, monkeypatch, 900, short)
    _, past = _read_executing_at(tmp_path, monkeypatch, 900.5, short)

    assert "stale" not in inside
    assert past["stale"] is True
    assert past["stale_seconds"] == 900.5


def test_budget_counts_from_the_executing_write_not_from_the_job_start(
    tmp_path, monkeypatch
):
    """``started_at`` / ``elapsed_seconds`` put three hours before the
    ``executing`` write (a long input fetch on this instance): that time
    spends none of the budget."""
    _, status = _read_executing_at(
        tmp_path,
        monkeypatch,
        2700,
        started_at="2026-09-17T21:05:00Z",
        elapsed_seconds=_THREE_HOURS + 2700,
    )

    assert "stale" not in status
    assert status["elapsed_seconds"] == _THREE_HOURS + 2700


_UNUSABLE_SPECS = [
    pytest.param(
        fake_completed(
            "",
            returncode=1,
            stderr=(
                "download failed: s3://b/jobs/j/job.json to [0-1] An error "
                "occurred (404) when calling the HeadObject operation: Not Found"
            ),
        ),
        id="missing",
    ),
    pytest.param(
        fake_completed(
            "", returncode=254, stderr="An error occurred (403): AccessDenied"
        ),
        id="forbidden",
    ),
    pytest.param(subprocess.TimeoutExpired("aws s3 cp", 60), id="timed-out"),
    pytest.param(OSError("aws: not found"), id="not-spawned"),
    pytest.param(fake_completed("not json"), id="not-json"),
    pytest.param(fake_completed("[]"), id="json-array"),
    pytest.param(fake_completed("null"), id="json-null"),
    pytest.param(_spec(), id="no-timeout"),
    pytest.param(_spec(timeout_seconds=None), id="null-timeout"),
    pytest.param(_spec(timeout_seconds=True), id="bool-timeout"),
    pytest.param(_spec(timeout_seconds=0), id="zero-timeout"),
    pytest.param(_spec(timeout_seconds=-5), id="negative-timeout"),
    pytest.param(_spec(timeout_seconds="3120"), id="string-timeout"),
    pytest.param(_spec(timeout_seconds=3120.0), id="float-timeout"),
    pytest.param(_spec(timeout_seconds=10**400), id="unrenderable-timeout"),
]


@pytest.mark.parametrize("job_json", _UNUSABLE_SPECS)
def test_unusable_job_spec_keeps_the_900s_rule(tmp_path, monkeypatch, job_json):
    """Missing, unreadable, malformed or invalid: the status read still
    succeeds and the verdict is the 900 s one."""
    _, inside = _read_executing_at(tmp_path, monkeypatch, 900, job_json)
    runner, past = _read_executing_at(tmp_path, monkeypatch, 2700, job_json)

    assert "stale" not in inside
    assert past["stale"] is True
    assert past["stale_seconds"] == 2700.0
    assert len(runner.argvs_matching(_SPEC_READ)) == 1


def test_fresh_executing_record_reads_no_job_spec(tmp_path, monkeypatch):
    """At the 900 s floor the record is not yet a stale candidate."""
    runner, status = _read_executing_at(tmp_path, monkeypatch, 900)

    assert "stale" not in status
    assert runner.argvs_matching(_SPEC_READ) == []
    assert len(_calls_beside_token_read(runner)) == 1


@pytest.mark.parametrize(
    "state, detail",
    [
        ("running", "fetching inputs"),
        ("running", ""),
        ("interrupted", "spot reclamation notice received"),
    ],
)
def test_old_record_outside_executing_is_stale_without_a_job_spec_read(
    tmp_path, monkeypatch, state, detail
):
    """Only ``running`` / ``executing`` is bounded by the job's timeout;
    every other non-terminal record keeps the 900 s verdict, unread."""
    runner, status = _read_record_at(tmp_path, monkeypatch, state, 2700, detail=detail)

    assert status["state"] == state
    assert status["stale"] is True
    assert status["stale_seconds"] == 2700.0
    assert runner.argvs_matching(_SPEC_READ) == []


@pytest.mark.parametrize("updated_at", ["not-a-date", None])
def test_unparseable_updated_at_makes_no_stale_claim_and_reads_no_job_spec(
    tmp_path, monkeypatch, updated_at
):
    runner, status = _read_executing_at(
        tmp_path, monkeypatch, _THREE_HOURS, updated_at=updated_at
    )

    assert "stale" not in status
    assert runner.argvs_matching(_SPEC_READ) == []


def test_naive_updated_at_reads_as_utc(tmp_path, monkeypatch):
    _, status = _read_executing_at(
        tmp_path, monkeypatch, 3151, updated_at="2026-09-18T00:05:00"
    )

    assert status["stale"] is True
    assert status["stale_seconds"] == 3151.0


@pytest.mark.parametrize("state", ["done", "failed", "timeout", "cancelled"])
def test_terminal_states_are_never_stale_and_read_no_job_spec(
    tmp_path, monkeypatch, state
):
    runner, status = _read_record_at(tmp_path, monkeypatch, state, 86400, **_ONE_UNIT)

    assert status["state"] == state
    assert status["terminal"] is True
    assert "stale" not in status
    assert len(_calls_beside_token_read(runner)) == 2
    assert len(runner.argvs_matching("/status.json -")) == 1
    assert len(runner.argvs_matching("/outputs/runner_identity.json -")) == 1
    assert runner.argvs_matching(_SPEC_READ) == []


def test_pending_job_keeps_its_head_probe_and_reads_no_job_spec(tmp_path, monkeypatch):
    """No ``status.json`` yet: the ``job.json`` *head* probe and the
    never-started diagnostic (#5332) are as before, and no spec is read."""
    runner = _FakeRunner()
    absent = "fatal error: An error occurred (404): Not Found"
    for _ in range(2):  # the status read, then its confirmation
        runner.queue("status.json", fake_completed(returncode=1, stderr=absent))
    runner.queue(
        "head-object",
        fake_completed(json.dumps({"LastModified": "2026-09-18T00:00:00Z"})),
    )
    _install_fake_batch_transport(monkeypatch, runner=runner)

    pending = sba.read_job_status(
        _batch_request(tmp_path),
        "klt-sim-deadbeef",
        now=_UPDATED_AT + timedelta(days=1),
    )

    assert pending["state"] == "pending"
    assert pending["never_started"] is True
    assert "stale" not in pending
    assert runner.argvs_matching("head-object")
    assert runner.argvs_matching(_SPEC_READ) == []


def test_a_record_that_says_pending_is_never_stale(tmp_path, monkeypatch):
    """``pending`` keeps its exemption whatever ``updated_at`` claims."""
    runner, status = _read_record_at(
        tmp_path, monkeypatch, "pending", 86400, **_ONE_UNIT
    )

    assert status["state"] == "pending"
    assert "stale" not in status
    assert runner.argvs_matching(_SPEC_READ) == []


@pytest.mark.parametrize("age_s", [2700, 3151])
def test_progress_is_passed_through_only_when_published(tmp_path, monkeypatch, age_s):
    _, published = _read_executing_at(tmp_path, monkeypatch, age_s, progress=_PROGRESS)
    _, silent = _read_executing_at(tmp_path, monkeypatch, age_s)

    assert published["progress"] == _PROGRESS
    assert "progress" not in silent


def _cli_job_status(tmp_path, monkeypatch, capsys, age_s, job_json=_LONG_UNIT_JOB):
    """``(exit code, JSON payload)`` of ``klt sim --job-status --format
    json`` on a ``running / executing`` record ``age_s`` old."""
    runner = _FakeRunner()
    runner.default = fake_completed(_status("running", **_ONE_UNIT))
    runner.queue("job.json", job_json)
    path = _setup(tmp_path, monkeypatch, runner)
    real = sim_job_status.read_job_status
    monkeypatch.setattr(
        sim_job_status,
        "read_job_status",
        lambda request, job_id, **kw: real(
            request, job_id, **kw, now=_UPDATED_AT + timedelta(seconds=age_s)
        ),
    )

    argv = ["sim", str(path), "--job-status", "klt-sim-deadbeef", "--format", "json"]
    code = main(argv)
    return code, json.loads(capsys.readouterr().out)


@pytest.mark.parametrize("age_s, stale", [(2700, False), (3150, False), (3151, True)])
def test_cli_job_status_reads_a_long_unit_on_both_sides_of_its_deadline(
    tmp_path, monkeypatch, capsys, age_s, stale
):
    code, status = _cli_job_status(tmp_path, monkeypatch, capsys, age_s)

    assert code == 0
    assert status["state"] == "running"
    assert status["detail"] == "executing"
    assert status["elapsed_seconds"] == 3
    assert status["updated_at"] == "2026-09-18T00:05:00Z"
    assert ("stale" in status) is stale
    assert status.get("stale_seconds") == (float(age_s) if stale else None)
    assert "progress" not in status
