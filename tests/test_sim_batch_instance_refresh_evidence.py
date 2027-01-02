"""What ``--refresh-instance-time`` trusts and what it writes (issue #12613): a
job the run's history lost is taken from the saved report or the total is
withdrawn, only the caller's flag reads the fleet, and only the completion
record that was replayed is written.
"""

from __future__ import annotations

import json
import subprocess

import pytest

from klayout_tools import sim_batch as sb
from klayout_tools import sim_batch_instance_refresh
from test_sim_batch_instance_refresh import (
    _RECORD,
    _assert_complete,
    _close,
    _refresh,
    _remote,
    _Run,
    _serve,
    _total,
)
from test_sim_batch_run_jobs import _one_job_at_a_time

pytestmark = pytest.mark.usefixtures("bare_name_ngspice_resolution")


@pytest.fixture
def completed(tmp_path, monkeypatch):
    return lambda **kwargs: _Run(tmp_path, monkeypatch, **kwargs)


# --------------------------------------------------------------------------- #
# A job the history lost
# --------------------------------------------------------------------------- #


def _forget(*jobs):
    """Every mention of ``jobs`` gone from a record, its counts as they were."""

    def edit(document):
        document["history"] = None
        remote = document["remote"]
        for holder in (remote["run"], remote["instance_time"]):
            holder["jobs"] = [j for j in holder["jobs"] if j["job_id"] not in jobs]

    return edit


def _replaced(run) -> str:
    (job,) = [
        job["job_id"]
        for job in _remote(run.report)["run"]["jobs"]
        if job["contributed_units"] == 0 and job["state"] == "failed"
    ]
    return job


@pytest.mark.parametrize("evidence", ["run", "instance_time"])
def test_a_job_only_the_saved_report_names_still_counts(completed, evidence):
    """The replaced job is in no ``fleet[]`` and no unit names it, so without
    the history only the report's own lists can say it was there."""
    run = completed(fail=True)
    _close(run.ledger)
    _assert_complete(_refresh(run.run), seconds=240, jobs=4)
    other = {"run": "instance_time", "instance_time": "run"}[evidence]

    def lose(document):
        document["history"] = None
        document["remote"][other].pop("jobs")
        if other == "instance_time":
            document["remote"][other].pop("job_count")

    run.edit_record(lose)
    run.ledger.reads.clear()

    _assert_complete(_refresh(run.run), seconds=240, jobs=4)

    assert _replaced(run) in run.ledger.reads and len(run.ledger.reads) == 4
    assert _replaced(run) in run.jobs()  # and on the history again
    run.ledger.reads.clear()
    _assert_complete(run.run(resume=True), seconds=240, jobs=4)
    assert run.ledger.reads == []


def test_a_restored_job_keeps_its_record_and_its_reading(completed):
    run = completed(fail=True)
    _close(run.ledger)
    before = _remote(_refresh(run.run))["run"]
    run.edit_record(lambda document: document.update(history=None))
    lost = _replaced(run)
    run.ledger.answers[lost] = subprocess.CompletedProcess([], 1, "", "AccessDenied")

    report = _refresh(run.run)

    _assert_complete(report, seconds=240, jobs=4)
    after = _remote(report)["run"]
    assert {job["job_id"]: job for job in after["jobs"]} == {
        job["job_id"]: job for job in before["jobs"]
    }
    for key in ("first_launch", "last_terminal", "observed_launched_jobs"):
        assert after[key] == before[key]


def test_a_total_that_counted_a_job_nothing_names_is_withdrawn(completed, capsys):
    """180 s of a 240 s run is no total, and the record is the only evidence
    left that there was a fourth job."""
    run = completed(fail=True)
    _close(run.ledger)
    _refresh(run.run)
    run.edit_record(_forget(_replaced(run)))
    before = (run.artifacts / _RECORD).read_bytes()
    capsys.readouterr()

    total = _total(_refresh(run.run))

    assert (total["status"], total["estimated_instance_seconds"]) == ("partial", None)
    assert total["known_instance_seconds"] == 180
    assert "it counts more jobs than it names" in capsys.readouterr().err
    assert (run.artifacts / _RECORD).read_bytes() == before


def test_an_unsplit_run_that_lost_a_job_has_no_total(tmp_path, monkeypatch):
    """Its block is one job's: without the other it must not pass for the run."""
    run, artifacts = _one_job_at_a_time(tmp_path, monkeypatch, skip_in_first_job=True)
    ledger = _serve(monkeypatch)
    run(resume=True)
    run(resume=True)
    _close(ledger)
    report = _refresh(run)
    _assert_complete(report, seconds=120, jobs=2)
    path = artifacts / _RECORD
    document = json.loads(path.read_text())
    last = document["remote"]["job_id"]
    (first,) = {job["job_id"] for job in _total(report)["jobs"]} - {last}
    _forget(first)(document)
    for corner in document["corners"]:
        corner["job_id"] = last
    path.write_text(json.dumps(document))

    total = _total(_refresh(run))

    assert (total["status"], total["estimated_instance_seconds"]) == ("partial", None)
    assert total["known_instance_seconds"] == 60


# --------------------------------------------------------------------------- #
# Only the caller's flag reads, and only the replayed record is written
# --------------------------------------------------------------------------- #


def test_nothing_a_record_says_makes_a_plain_resume_read_the_fleet(completed):
    run = completed()
    _close(run.ledger)
    run.ledger.reads.clear()
    run.edit_record(lambda d: d["history"].update(refresh_instance_time=True))
    before = (run.artifacts / _RECORD).read_bytes()
    calls = len(run.runner.calls)

    report = run.run(resume=True)

    assert _total(report) == _total(run.report)
    assert (run.ledger.reads, len(run.runner.calls)) == ([], calls)
    assert (run.artifacts / _RECORD).read_bytes() == before


def _during_the_read(run, monkeypatch, act) -> None:
    """Do ``act`` once, while the refresh reads its first ledger."""
    inner, pending = sb._run_subprocess, [act]

    def serve(argv, timeout_s):
        if "sync" in argv and pending:
            pending.pop()()
        return inner(argv, timeout_s)

    monkeypatch.setattr(sb, "_run_subprocess", serve)


@pytest.mark.parametrize("units", ["same", "other"])
def test_a_record_replaced_during_the_read_is_left_alone(
    completed, monkeypatch, capsys, units
):
    """Another host finished a run into the same directory. The output lock
    does not reach it, and a record of both runs would describe neither."""
    run = completed()
    _close(run.ledger)
    second = run.record()
    second["completed_at"] = "2027-01-02T00:00:00+00:00"
    for corner in second["corners"]:
        corner["job_id"] = "klt-sim-second"
        if units == "other":
            corner["corner_id"] += "-other"
    path = run.artifacts / _RECORD
    content = json.dumps(second)
    _during_the_read(run, monkeypatch, lambda: path.write_text(content))

    _assert_complete(_refresh(run.run), seconds=120, jobs=2)

    assert path.read_text() == content
    assert "it changed while the ledgers were read" in capsys.readouterr().err


def test_a_record_removed_during_the_read_is_not_written_back(
    completed, monkeypatch, capsys
):
    """A fresh run on another host discards it before it dispatches, and its
    shard map must survive too."""
    run = completed()
    _close(run.ledger)
    path, other = run.artifacts / _RECORD, run.artifacts / sb.BATCH_SHARDS_FILENAME

    def supersede():
        path.unlink()
        other.write_text("{}")

    _during_the_read(run, monkeypatch, supersede)

    _assert_complete(_refresh(run.run), seconds=120, jobs=2)

    assert not path.exists() and other.read_text() == "{}"
    assert "it can no longer be read" in capsys.readouterr().err


def test_a_record_that_became_unreadable_does_not_fail_the_refresh(
    completed, monkeypatch, capsys
):
    run = completed()
    _close(run.ledger)
    before = (run.artifacts / _RECORD).read_bytes()

    def deny():
        def denied(_):
            raise PermissionError(13, "Permission denied")

        monkeypatch.setattr(sim_batch_instance_refresh, "_read", denied)

    _during_the_read(run, monkeypatch, deny)

    _assert_complete(_refresh(run.run), seconds=120, jobs=2)

    assert "Permission denied" in capsys.readouterr().err
    assert (run.artifacts / _RECORD).read_bytes() == before
