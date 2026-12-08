"""The ``stale`` verdict on a job re-read after a cancel (issue #9375): a
job cancelled, then reported ``running`` again hours later with a frozen
status record, is named stale by ``klt sim --job-status``. The verdict itself
(``STALE_AFTER_S``, issue #4616) is ``test_sim_batch_async.py``'s; these are
the reported shape and the edge cases around it, split out of that file to
keep it at its file-size ceiling."""

from __future__ import annotations

import json
from datetime import timedelta

from helpers.subprocess_fakes import fake_completed
from klayout_tools.cli import main, sim_job_status
from test_sim_batch import _FakeRunner, _status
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
        lambda request, job_id: real(
            request, job_id, now=_UPDATED_AT + timedelta(seconds=_THREE_HOURS)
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
