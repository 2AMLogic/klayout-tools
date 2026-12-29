"""``klt sim --job-status``: never-started diagnostic (#5332), in JSON
and in text (#11989)."""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

import pytest

from helpers.subprocess_fakes import fake_completed
from klayout_tools import sim_batch_async as sba
from klayout_tools.cli import main, sim_job_status
from test_sim_batch import (
    _batch_request,
    _FakeRunner,
    _install_fake_batch_transport,
    _status,
    _write_request,
)
from test_sim_batch_async import _poll_never_launched


def _pending_with_job_age(tmp_path, monkeypatch, written, now):
    runner = _FakeRunner()
    runner.queue("status.json", fake_completed("", returncode=1))
    runner.queue("head-object", fake_completed(json.dumps({"LastModified": written})))
    _install_fake_batch_transport(monkeypatch, runner=runner)
    return sba.read_job_status(_batch_request(tmp_path), "klt-sim-deadbeef", now=now)


def test_job_status_reports_never_started_past_provision_slack(tmp_path, monkeypatch):
    now = datetime(2026, 11, 11, 12, 0, tzinfo=timezone.utc)
    status = _pending_with_job_age(
        tmp_path, monkeypatch, "2026-11-11T10:00:00+00:00", now
    )

    assert status["state"] == "pending"
    assert status["never_started"] is True
    assert status["unstarted_seconds"] == 7200
    assert "never started" in status["diagnostic"]


def test_job_status_pending_within_provision_slack_has_no_diagnostic(
    tmp_path, monkeypatch
):
    now = datetime(2026, 11, 11, 12, 0, tzinfo=timezone.utc)
    status = _pending_with_job_age(
        tmp_path, monkeypatch, "2026-11-11T11:50:00+00:00", now
    )

    assert status["state"] == "pending"
    assert "never_started" not in status
    assert "diagnostic" not in status


def _job_status_text(tmp_path, monkeypatch, capsys, *, age_s, status_text=None):
    """Stdout of a text ``klt sim --job-status`` read of a job whose
    ``job.json`` is ``age_s`` old, with ``status_text`` as its ``status.json``
    (none when ``None``)."""
    now = datetime(2026, 11, 11, 12, 0, tzinfo=timezone.utc)
    written = (now - timedelta(seconds=age_s)).isoformat()
    runner = _FakeRunner()
    runner.queue(
        "status.json",
        fake_completed(status_text or "", returncode=0 if status_text else 1),
    )
    runner.queue("head-object", fake_completed(json.dumps({"LastModified": written})))
    _install_fake_batch_transport(monkeypatch, runner=runner)
    path = _write_request(tmp_path, _batch_request(tmp_path))
    real = sim_job_status.read_job_status
    monkeypatch.setattr(
        sim_job_status,
        "read_job_status",
        lambda request, job_id: real(request, job_id, now=now),
    )

    assert main(["sim", str(path), "--job-status", "klt-sim-deadbeef"]) == 0
    return capsys.readouterr().out


def test_job_status_text_shows_the_never_started_verdict(tmp_path, monkeypatch, capsys):
    out = _job_status_text(tmp_path, monkeypatch, capsys, age_s=7200)

    assert "job: klt-sim-deadbeef  state: pending" in out
    assert "never_started: True" in out
    assert "unstarted_seconds: 7200" in out
    assert "diagnostic: klt sim: batch job klt-sim-deadbeef was never started" in out
    assert "klt sim --cancel klt-sim-deadbeef" in out
    # Age is the only evidence, so the message says how to check.
    assert "may still be waiting for capacity" in out
    assert "klt sim --list-jobs" in out
    assert "waiting: true" in out
    assert "still waiting, but" not in out


@pytest.mark.parametrize(
    "age_s, status_text",
    [
        (600, None),
        (7200, _status("pending")),
        (7200, _status("running")),
        (7200, _status("done")),
    ],
    ids=["young", "pending-record", "running", "done"],
)
def test_job_status_text_has_no_never_started_wording(
    tmp_path, monkeypatch, capsys, age_s, status_text
):
    out = _job_status_text(
        tmp_path, monkeypatch, capsys, age_s=age_s, status_text=status_text
    )

    assert "job: klt-sim-deadbeef  state: " in out
    assert "never_started" not in out
    assert "never started" not in out
    assert "unstarted_seconds" not in out
    assert "diagnostic" not in out


def test_attach_never_started_note_says_it_is_still_waiting(tmp_path, capsys):
    err = _poll_never_launched(
        tmp_path, capsys, unstarted_grace_s=30.0, timeout_s=200.0
    )

    assert "still waiting, but it may never run" in err
    assert "klt sim --list-jobs" in err
    assert "--cancel" not in err
