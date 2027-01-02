"""``klt sim --resume --refresh-instance-time`` (issue #12613): a completed
corner run reports its whole instance time once the fleet has written the
completion records its collection was too early for.

Driven end to end against the faked transport and ledger. What a reading and a
sum mean is in ``test_sim_batch_instance_records.py`` and
``test_sim_batch_instance_run_total.py``; the flag's refusals are in
``test_sim_batch_instance_refresh_refusals.py``, and a record that lost a job,
changed or vanished in ``test_sim_batch_instance_refresh_evidence.py``.
"""

from __future__ import annotations

import json
import subprocess

import pytest

from helpers.batch_ledger_fakes import FleetLedger, end_record
from klayout_tools import sim_batch as sb
from klayout_tools import sim_batch_complete
from test_sim_batch import _launches
from test_sim_batch_resume_harvest_run import _harvest_run_fixture
from test_sim_batch_run_jobs import _one_job_at_a_time
from test_sim_decks_resume_running_job import _map, install_fleet
from test_sim_decks_resume_running_job import _request as _deck_request
from test_sim_decks_resume_running_job import _run as _run_decks

pytestmark = pytest.mark.usefixtures("bare_name_ngspice_resolution")

_RECORD = sim_batch_complete.COMPLETE_FILENAME
_HISTORY = "batch-run-history.json"


def _serve(monkeypatch) -> FleetLedger:
    """Every job the run launches has one launch, still open when it is read."""
    ledger = FleetLedger()
    ledger.populate = lambda job_id: ledger.launch(job_id, closed=False)
    monkeypatch.setattr(sb, "_run_subprocess", ledger.serving(sb._run_subprocess))
    return ledger


def _close(ledger, *jobs) -> None:
    """Write the 60-second completion record of each of ``jobs``' launches."""
    for job_id in jobs or list(ledger.objects):
        for name in list(ledger.objects[job_id]):
            if name.startswith("start-"):
                stamp = name.removeprefix("start-").removesuffix(".json")
                body = end_record(job_id, stamp, wall=60, cost="0.0100")
                ledger.put(job_id, f"end-{name}", body)


def _remote(report) -> dict:
    return report["environment"]["remote"]


def _total(report) -> dict:
    return _remote(report)["instance_time"]


def _assert_complete(report, *, seconds, jobs) -> None:
    total = _total(report)
    assert (total["status"], total["estimated_instance_seconds"]) == (
        "complete",
        seconds,
    )
    assert (total["job_count"], total["incomplete_jobs"]) == (jobs, 0)
    assert len({job["job_id"] for job in total["jobs"]}) == jobs  # each once


def _refresh(run):
    return run(resume=True, refresh_instance_time=True)


class _Run:
    """A split corner run completed while every one of its launches was open."""

    def __init__(self, tmp_path, monkeypatch, *, fail=False, submit=False):
        self.runner, self.run, self.uploads, self.artifacts = _harvest_run_fixture(
            tmp_path, monkeypatch, fail_second_shard=fail
        )
        self.ledger = _serve(monkeypatch)
        self.report = self.run(**({"submit_only": True} if submit else {}))
        if fail or submit:
            self.report = self.run(resume=True)
        assert _remote(self.report)["run"]["complete"] is True
        self.launches = len(_launches(self.runner))
        for job_id in self.jobs():
            if job_id not in self.ledger.objects:  # launched, and not read yet
                self.ledger.launch(job_id, closed=False)

    def jobs(self) -> list[str]:
        return [job["job_id"] for job in self.record()["history"]["jobs"]]

    def record(self) -> dict:
        return json.loads((self.artifacts / _RECORD).read_text())

    def edit_record(self, edit) -> None:
        document = self.record()
        edit(document)
        (self.artifacts / _RECORD).write_text(json.dumps(document))


@pytest.fixture
def completed(tmp_path, monkeypatch):
    return lambda **kwargs: _Run(tmp_path, monkeypatch, **kwargs)


# --------------------------------------------------------------------------- #
# The refreshed total
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("submit", [False, True], ids=["blocking", "submit-only"])
@pytest.mark.parametrize(
    ("fail", "jobs"), [(False, 2), (True, 4)], ids=["two-jobs", "replaced-shard"]
)
def test_a_refresh_after_the_records_arrive_reports_the_whole_run(
    completed, capsys, submit, fail, jobs
):
    """Every job of the run counts once, the failed one a resume replaced and
    the ones ``--resume`` harvested without following them included."""
    run = completed(fail=fail, submit=submit)
    before = _remote(run.report).get("instance_time")
    if submit and not fail:
        assert before is None and run.ledger.reads == []  # harvested, not followed
    else:
        assert (before["status"], before["estimated_instance_seconds"]) == (
            "unknown",
            None,
        )
    _close(run.ledger)
    run.ledger.reads.clear()

    report = _refresh(run.run)

    _assert_complete(report, seconds=60 * jobs, jobs=jobs)
    assert _total(report)["estimated_cost"]["amount"] == pytest.approx(0.01 * jobs)
    assert sorted(run.ledger.reads) == sorted(run.jobs())  # one read per job
    assert f"instance time of {jobs} job(s) is complete" in capsys.readouterr().err
    # Nothing but the time changed, and nothing was launched.
    assert len(_launches(run.runner)) == run.launches
    assert report["corners"] == run.report["corners"]
    assert report["status"] == run.report["status"]
    for entry in _remote(report)["fleet"]:
        assert entry["instance_time"]["estimated_instance_seconds"] == 60
    for job in _remote(report)["run"]["jobs"]:
        assert job["instance_time"]["estimated_instance_seconds"] == 60


@pytest.mark.parametrize("fail", [False, True], ids=["two-jobs", "replaced-shard"])
def test_a_plain_resume_replays_the_saved_reading_offline(completed, fail):
    run = completed(fail=fail)
    _close(run.ledger)
    run.ledger.reads.clear()

    stale = run.run(resume=True)
    assert _total(stale) == _total(run.report)  # as recorded, records or not
    assert run.ledger.reads == []

    refreshed = _refresh(run.run)
    reads = len(run.ledger.reads)
    calls = len(run.runner.calls)
    replayed = run.run(resume=True)
    assert _remote(replayed) == _remote(refreshed)
    assert (len(run.ledger.reads), len(run.runner.calls)) == (reads, calls)


def test_a_refresh_changes_only_the_times_in_the_completion_record(completed):
    run = completed(fail=True)
    before = run.record()
    _close(run.ledger)

    _refresh(run.run)

    def untimed(value):
        if isinstance(value, dict):
            return {k: untimed(v) for k, v in value.items() if k != "instance_time"}
        return [untimed(v) for v in value] if isinstance(value, list) else value

    after = run.record()
    assert after != before
    assert untimed(after["corners"]) == before["corners"]
    # The replay lists the run's jobs; the record of a first run did not.
    for document in (before, after):
        document["remote"]["run"].pop("jobs", None)
        document["remote"]["run"].pop("unattributed_units", None)
    assert untimed(after) == untimed(before)


def test_an_open_launch_leaves_no_total_until_a_later_refresh(completed):
    run = completed(fail=True)
    first, *others = run.jobs()

    assert _total(_refresh(run.run))["status"] == "unknown"  # all still open

    _close(run.ledger, first)
    total = _total(_refresh(run.run))
    assert (total["status"], total["estimated_instance_seconds"]) == ("partial", None)
    assert (total["known_instance_seconds"], total["incomplete_jobs"]) == (60, 3)

    _close(run.ledger, *others)
    _assert_complete(_refresh(run.run), seconds=240, jobs=4)


def test_a_failed_read_keeps_the_reading_the_run_had(completed, capsys):
    run = completed()
    known, late = run.jobs()
    _close(run.ledger, known)
    _refresh(run.run)
    _close(run.ledger)
    denied = subprocess.CompletedProcess([], 1, "", "AccessDenied")
    run.ledger.answers[known] = denied
    capsys.readouterr()

    _assert_complete(_refresh(run.run), seconds=120, jobs=2)
    assert "the records of 1 could not be read" in capsys.readouterr().err

    # Every read failing erases nothing either, in the report or the record.
    run.ledger.answers[late] = denied
    _assert_complete(_refresh(run.run), seconds=120, jobs=2)
    _assert_complete(run.run(resume=True), seconds=120, jobs=2)


def test_a_record_that_cannot_be_rewritten_still_reports_the_reading(
    completed, monkeypatch, capsys
):
    run = completed()
    _close(run.ledger)
    before = run.record()

    def full(*_):
        raise OSError(28, "No space left on device")

    with monkeypatch.context() as patch:
        patch.setattr(sim_batch_complete.os, "replace", full)
        _assert_complete(_refresh(run.run), seconds=120, jobs=2)

    assert "could not write completion record" in capsys.readouterr().err
    assert run.record() == before


def test_one_job_after_another_is_a_run_too(tmp_path, monkeypatch):
    """A resumed unsplit run has no ``fleet[]``: its block carries the sum."""
    run, _ = _one_job_at_a_time(tmp_path, monkeypatch, skip_in_first_job=True)
    ledger = _serve(monkeypatch)
    run(resume=True)
    assert _total(run(resume=True))["status"] == "unknown"
    _close(ledger)

    report = _refresh(run)

    assert "fleet" not in _remote(report)
    _assert_complete(report, seconds=120, jobs=2)


# --------------------------------------------------------------------------- #
# When the evidence is missing
# --------------------------------------------------------------------------- #


def test_a_job_never_seen_to_end_keeps_the_total_partial(completed):
    """Its records are all closed, but the fleet may launch it again."""
    run = completed(fail=True)
    (failed,) = [
        job
        for job in run.record()["history"]["jobs"]
        if job["record"]["state"] == "failed"
    ]

    def forget(document):
        for job in document["history"]["jobs"]:
            if job["job_id"] == failed["job_id"]:
                job["record"]["state"] = "interrupted"
                job["terminal_states"] = {}

    run.edit_record(forget)
    _close(run.ledger)

    total = _total(_refresh(run.run))

    assert (total["status"], total["estimated_instance_seconds"]) == ("partial", None)
    assert (total["known_instance_seconds"], total["incomplete_jobs"]) == (240, 1)
    reasons = {job["job_id"]: job["reason"] for job in total["jobs"]}
    assert reasons[failed["job_id"]] == "job_not_terminal"


def test_a_run_without_its_history_has_no_total(completed):
    """A job no retained file names may be missing from the sum. A total that
    was complete already is not: it counted every job there was."""
    run = completed()
    _close(run.ledger)
    run.edit_record(lambda document: document.update(history=None))

    total = _total(_refresh(run.run))
    assert (total["status"], total["known_instance_seconds"]) == ("partial", 120)
    assert (total["job_count"], total["incomplete_jobs"]) == (2, 0)

    def whole(document):
        document["history"] = None
        document["remote"]["instance_time"]["status"] = "complete"

    run.edit_record(whole)
    _assert_complete(_refresh(run.run), seconds=120, jobs=2)


def test_a_record_that_names_no_job_reads_nothing(completed, capsys):
    """Written before a record kept the run's jobs or a unit named its own."""
    run = completed()
    _close(run.ledger)
    run.ledger.reads.clear()

    def strip(document):
        document.update(remote=None, history=None)
        for corner in document["corners"]:
            corner.pop("job_id", None)

    run.edit_record(strip)

    report = _refresh(run.run)

    assert "instance_time" not in (_remote(report) or {})
    assert run.ledger.reads == []
    assert "this run recorded no job" in capsys.readouterr().err


def test_a_job_only_its_units_name_is_read_and_kept(completed):
    """The reading of a job with no retained record does not make one up."""
    run = completed()
    _close(run.ledger)
    run.edit_record(lambda document: document.update(remote=None, history=None))

    report = _refresh(run.run)

    total = _total(report)
    assert (total["job_count"], total["known_instance_seconds"]) == (2, 120)
    assert {job["reason"] for job in total["jobs"]} == {"job_not_terminal"}
    for job in _remote(report)["run"]["jobs"]:
        assert (job["record_status"], job["state"]) == ("unknown", None)
        assert job["instance_time"]["known_instance_seconds"] == 60
    assert _remote(run.run(resume=True)) == _remote(report)  # kept


# --------------------------------------------------------------------------- #
# What a split submit records for it
# --------------------------------------------------------------------------- #


def test_a_split_submit_opens_the_runs_history(tmp_path, monkeypatch):
    """The resume that collects the jobs is then the run's second round, and a
    repeated submit does not start the history again."""
    _, run, _, artifacts = _harvest_run_fixture(
        tmp_path, monkeypatch, fail_second_shard=True
    )
    run(submit_only=True)
    opened = json.loads((artifacts / _HISTORY).read_text())
    assert (opened["from_start"], opened["closed"]) == (True, False)
    assert (opened["declared_hosts"], opened["observed_rounds"]) == (2, 1)

    run(submit_only=True)
    again = json.loads((artifacts / _HISTORY).read_text())
    assert (again["from_start"], again["observed_rounds"]) == (True, 2)
    launched = [job["job_id"] for job in again["jobs"]]
    assert len(launched) == 2

    summary = _remote(run(resume=True))["run"]
    assert (summary["history_coverage"], summary["rounds"]) == ("from_start", 3)
    (replaced,) = [job for job in summary["jobs"] if job["contributed_units"] == 0]
    assert replaced["job_id"] in launched
    assert list(replaced["terminal_states"]) == ["failed"]


def test_a_submit_map_without_its_history_stays_partial(tmp_path, monkeypatch):
    """One an earlier client wrote: jobs it replaced are not on record."""
    _, run, _, artifacts = _harvest_run_fixture(
        tmp_path, monkeypatch, fail_second_shard=False
    )
    ledger = _serve(monkeypatch)
    run(submit_only=True)
    (artifacts / _HISTORY).unlink()
    run(submit_only=True)  # a retry cannot vouch for the first round either
    assert _remote(run(resume=True))["run"]["history_coverage"] == "partial"
    for job in json.loads((artifacts / _RECORD).read_text())["history"]["jobs"]:
        ledger.launch(job["job_id"], wall=60)

    total = _total(_refresh(run))

    assert (total["status"], total["known_instance_seconds"]) == ("partial", 120)
    assert total["incomplete_jobs"] == 0


# --------------------------------------------------------------------------- #
# The routes that already refreshed
# --------------------------------------------------------------------------- #


def test_attaching_a_retained_map_again_still_refreshes_it(tmp_path, monkeypatch):
    _, run, _, artifacts = _harvest_run_fixture(
        tmp_path, monkeypatch, fail_second_shard=False
    )
    ledger = _serve(monkeypatch)
    manifest = run(submit_only=True)["manifest_path"]
    assert _total(run(attach_job_id=manifest))["status"] == "unknown"
    assert (artifacts / sb.BATCH_SHARDS_FILENAME).exists()
    _close(ledger)

    _assert_complete(run(attach_job_id=manifest), seconds=120, jobs=2)


@pytest.mark.parametrize(
    ("batch", "seconds"),
    [({"max_units_per_job": 2}, 120), ({}, 60)],
    ids=["map", "job"],
)
def test_attaching_a_completed_deck_list_still_refreshes_it(
    tmp_path, tmp_path_factory, monkeypatch, batch, seconds
):
    """A deck list keeps its shard map. Its replay names no job to read for."""
    fleet = install_fleet(monkeypatch, tmp_path_factory.mktemp("uploads"))
    ledger = _serve(monkeypatch)
    path = _deck_request(tmp_path, **batch)
    first = _run_decks(path, resume=False)
    assert first["status"] == "pass" and _total(first)["status"] == "unknown"
    _close(ledger)
    launched = list(fleet.launched)

    assert "remote" not in _run_decks(path)["environment"]  # a completed replay
    target = str(_map(path)) if batch else launched[0]
    total = _total(_run_decks(path, resume=False, attach_job_id=target))

    assert (total["status"], total["estimated_instance_seconds"]) == (
        "complete",
        seconds,
    )
    assert fleet.launched == launched
