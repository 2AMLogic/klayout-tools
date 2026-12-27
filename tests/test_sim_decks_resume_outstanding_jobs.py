"""A recorded ``batch`` job that may still be running is neither replaced early
nor left out of ``batch.max_concurrent_jobs`` (issue #10669). Every test counts
the jobs the fake fleet launched; no cloud call is made."""

from __future__ import annotations

import contextlib
import json
import threading
from datetime import datetime, timedelta

import pytest

from klayout_tools import (
    sim,
    sim_batch_async,
    sim_batch_launch_record,
    sim_batch_shard_map,
    sim_decks_liveness,
)
from klayout_tools import sim_batch as sb
from test_sim_decks_resume_running_job import (
    IDS,
    _codes,
    _receipt,
    _request,
    _run,
    install_fleet,
)


@pytest.fixture
def fleet(monkeypatch, tmp_path_factory):
    return install_fleet(monkeypatch, tmp_path_factory.mktemp("uploads"))


class _Clock(datetime):
    """The wall clock of the records, moved on by ``offset``."""

    offset = timedelta()

    @classmethod
    def now(cls, tz=None):
        return datetime.now(tz) + cls.offset


@pytest.mark.parametrize(
    ("batch", "jobs"),
    [({}, [IDS]), ({"max_units_per_job": 2}, [IDS[:2], IDS[2:]])],
    ids=["one-job", "two-jobs"],
)
def test_the_grace_period_restarts_with_each_launch_attempt(
    tmp_path, fleet, monkeypatch, batch, jobs
):
    monkeypatch.setattr(_Clock, "offset", timedelta())
    monkeypatch.setattr(sim_batch_shard_map, "datetime", _Clock)
    monkeypatch.setattr(sim_decks_liveness, "datetime", _Clock)
    path = _request(tmp_path, **batch)

    one_at_a_time = threading.Lock()  # shards share the clock

    def refused_then_unanswered(config, job_id, *, on_phase, **kwargs):
        with one_at_a_time:
            _Clock.offset = timedelta(seconds=-2047.5)  # the refused attempt
            on_phase("launching")
            on_phase("launch_refused")
            _Clock.offset = timedelta()
            on_phase("launching")
            on_phase("launch_ended")
        raise sb.BatchError("the launch command was killed")

    with monkeypatch.context() as refusing:
        refusing.setattr(sb, "launch_job", refused_then_unanswered)
        with contextlib.suppress(sim.SimError):
            _run(path, resume=False)
    fleet.jobs = dict.fromkeys(fleet.specs)  # no status can be read
    monkeypatch.setattr(sim_batch_async, "_job_head", lambda c, j, r, name: None)

    assert _codes(_run(path)) == {"batch_poll_timeout"}
    assert fleet.new_jobs() == []

    _Clock.offset = timedelta(seconds=sb._BATCH_PROVISION_SLACK_S)
    _run(path)
    assert fleet.new_jobs() == jobs


@pytest.mark.parametrize(
    ("cause", "attempts"),
    [(None, 1), (OSError("not found"), 4)],
    ids=["killed", "never-started"],
)
def test_only_a_launch_that_never_started_frees_its_slot(
    tmp_path, fleet, monkeypatch, cause, attempts
):
    path = _request(tmp_path, max_units_per_job=1, max_concurrent_jobs=1)
    launched = []

    def fail(config, job_id, *, on_phase, **kwargs):
        on_phase("launching")
        launched.append(job_id)
        fleet.jobs[job_id] = "running"  # what the fleet shows if it took it
        on_phase("launch_ended")
        raise sb.BatchError("launch command exited -15") from cause

    monkeypatch.setattr(sb, "launch_job", fail)
    report = _run(path, resume=False)

    assert len(launched) == attempts
    codes = [unit["diagnostics"][0]["code"] for unit in report["units"]]
    assert codes.count("batch_concurrency_held") == len(IDS) - attempts


@pytest.mark.parametrize(
    "batch", [{}, {"max_units_per_job": 1}], ids=["receipt", "shard-map"]
)
def test_the_job_of_an_edited_deck_keeps_its_slot(tmp_path, fleet, capsys, batch):
    path = _request(tmp_path, max_concurrent_jobs=1, **batch)
    fleet.decks = dict.fromkeys(IDS, "running")
    _run(path, resume=False)
    (running,) = fleet.launched
    edited = fleet.new_jobs()[0]
    for deck_id in edited:
        (tmp_path / f"{deck_id}.spice").write_text(f"* {deck_id}, edited\n")

    for _ in range(2):
        capsys.readouterr()
        report = _run(path)
        assert fleet.new_jobs() == []
        assert _codes(report) == {"batch_concurrency_held"}
        assert running in capsys.readouterr().err

    fleet.decks = {}
    assert _run(path)["status"] == "pass"
    assert edited[0] in sum(fleet.new_jobs(), [])


@pytest.mark.parametrize(
    ("written", "override", "attempts"), [(1, 0, 1), (0, 1, 2)], ids=["off", "on"]
)
def test_a_mixed_resume_applies_the_capacity_retries_override(
    tmp_path, fleet, monkeypatch, written, override, attempts
):
    path = _request(tmp_path, max_units_per_job=2, capacity_retries=written)
    fleet.decks = {"d0": "running", "d3": "failed"}
    _run(path, resume=False)
    fleet.new_jobs()
    monkeypatch.setattr(sb.time, "sleep", lambda _: None)
    launch = sb.launch_job
    calls: list[str] = []

    def refuse_first(config, job_id, *, on_phase, **kwargs):
        calls.append(job_id)
        if len(calls) > 1:
            return launch(config, job_id, on_phase=on_phase, **kwargs)
        on_phase("launching")
        on_phase("launch_refused")
        raise sb.BatchError("no capacity", code=sb.BATCH_NO_CAPACITY_CODE)

    monkeypatch.setattr(sb, "launch_job", refuse_first)
    _run(path, capacity_retries=override)
    assert len(calls) == attempts


def test_a_launch_the_client_was_killed_during_is_never_repeated(
    tmp_path, fleet, monkeypatch
):
    """A killed client records no outcome, which on disk is the same as a
    timeout whose update failed, so no age authorizes another launch (#10665)."""
    monkeypatch.setattr(sim_batch_launch_record, "_ATTACH_UNSTARTED_GRACE_S", 0)
    monkeypatch.setattr(sim_batch_async, "_job_head", lambda c, j, r, name: None)
    path = _request(tmp_path)

    def die(config, job_id, *, on_phase, **kwargs):
        on_phase("launching")
        raise KeyboardInterrupt  # no later phase: the process is gone

    with monkeypatch.context() as killed:
        killed.setattr(sb, "launch_job", die)
        with pytest.raises(KeyboardInterrupt):
            _run(path, resume=False)
    receipt = _receipt(path)
    assert receipt["launch_outcome_unknown"] is True

    fleet.jobs[receipt["job_id"]] = None
    receipt["launch_started_at"] = "2026-01-01T00:00:00+00:00"
    (tmp_path / "out" / sb.BATCH_RECEIPT_FILENAME).write_text(json.dumps(receipt))
    with pytest.raises(sim.SimError, match=receipt["job_id"]) as err:
        _run(path)
    assert err.value.code == "batch_launch_unknown"
    assert fleet.new_jobs() == []
