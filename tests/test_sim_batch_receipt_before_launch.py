"""An unsharded batch job is on record before its paid launch (issue #10567).

``klt sim --backend batch`` used to write ``batch-receipt.json`` after the
launch, so a write that failed left a paid job nothing on disk named, and
``--resume`` launched a second one. These tests drive ``run_sim`` end to end
against a fake fleet that counts paid launches. No cloud call is made.
"""

from __future__ import annotations

import contextlib
import errno
import io
import json
import os
import subprocess
import sys
from datetime import datetime, timedelta, timezone

import pytest

from helpers.batch_launch_fakes import PaidFleet
from helpers.subprocess_fakes import fake_completed
from klayout_tools import sim, sim_batch_shard_map
from klayout_tools import sim_batch as sb
from klayout_tools.sim_batch_launch_record import status_published
from test_sim_batch import (
    FAKE_BUCKET,
    _batch_request,
    _config,
    _install_fake_batch_transport,
    _status,
    _write_body,
    _write_request,
)

#: The one unit `_batch_request` expands to; a resumed run reassembles the
#: collected report by this id.
CORNER_ID = "default/novdd/27C"
UNWRITABLE = "batch_receipt_unwritable"
#: How long after a failed launch --resume allows for an unlisted instance.
LISTING_LAG_S = 30.0
NO_CAPACITY = fake_completed("", returncode=75, stderr="error: fleet is full")
UNKNOWN_FAILURE = fake_completed("", returncode=1, stderr="error: create-fleet failed")
STATUS_UNREADABLE = "batch_job_status_unreadable"


def _failed_read(error: str):
    return fake_completed(
        "",
        returncode=1,
        stderr=f"fatal error: An error occurred ({error}) when calling the "
        f"GetObject operation: {FAKE_BUCKET}",
    )


SLOW_DOWN = _failed_read("SlowDown")


class _FullDiskStderr(io.StringIO):
    """A stderr on a full disk from the first write naming the receipt on."""

    full = False

    def write(self, text: str) -> int:
        self.full = self.full or "receipt" in text
        if self.full:
            raise OSError(errno.ENOSPC, os.strerror(errno.ENOSPC))
        return super().write(text)


@pytest.fixture
def fleet(monkeypatch):
    return _install_fake_batch_transport(monkeypatch, runner=PaidFleet(CORNER_ID))


@pytest.fixture
def run(tmp_path, fleet):
    """``run(resume=...)`` on one unsharded request and one artifacts dir."""
    _write_body(tmp_path)
    path = str(_write_request(tmp_path, _batch_request(tmp_path)))

    def _run(*, resume=False):
        return sim.run_sim(path, artifacts_dir=str(tmp_path / "out"), resume=resume)

    return _run


@pytest.fixture
def receipt_path(tmp_path):
    return tmp_path / "out" / sb.BATCH_RECEIPT_FILENAME


def _fail_receipt_writes(patched, *, when=lambda document: True) -> None:
    """Every ``batch-receipt.json`` write ``when`` selects raises ``ENOSPC``."""
    real = sim_batch_shard_map._publish_batch_json

    def publish(path, document):
        if os.path.basename(path) == sb.BATCH_RECEIPT_FILENAME and when(document):
            raise OSError(errno.ENOSPC, os.strerror(errno.ENOSPC))
        real(path, document)

    patched.setattr(sim_batch_shard_map, "_publish_batch_json", publish)


def _read(path) -> dict:
    return json.loads(path.read_text())


def _assert_collected(report, job_id) -> None:
    assert [corner["corner_id"] for corner in report["corners"]] == [CORNER_ID]
    assert report["corners"][0]["status"] == "pass"
    assert report["environment"]["remote"]["job_id"] == job_id


# -- The job is on record before the money is spent ------------------------- #


def test_the_receipt_names_the_job_before_the_paid_command(run, fleet, receipt_path):
    at_launch: list[dict] = []
    fleet.on_launch = lambda job_id: at_launch.append(_read(receipt_path))

    report = run()

    (job_id,) = fleet.paid
    assert (at_launch[0]["job_id"], at_launch[0]["state"]) == (job_id, "launching")
    assert at_launch[0]["launch_started_at"] and "launched_at" not in at_launch[0]
    final = _read(receipt_path)
    assert (final["job_id"], final["state"]) == (job_id, "done")
    assert final["launched_at"] and final["allocation_confirmed"] is True
    _assert_collected(report, job_id)


def test_receipt_and_stderr_on_a_full_disk_cost_at_most_one_launch(
    run, fleet, receipt_path, monkeypatch
):
    with monkeypatch.context() as patched:
        _fail_receipt_writes(patched)
        patched.setattr(sys, "stderr", _FullDiskStderr())
        with pytest.raises((OSError, sim.SimError)):
            run()
        assert fleet.paid == []  # refused before anything was spent
        with pytest.raises((OSError, sim.SimError)):
            run(resume=True)
        assert fleet.paid == []
    assert not receipt_path.exists()

    report = run(resume=True)  # the disk has room again

    assert len(fleet.paid) == 1
    _assert_collected(report, fleet.paid[0])


def test_an_unwritable_receipt_refuses_the_launch_and_keeps_the_older_one(
    run, fleet, receipt_path, monkeypatch
):
    run()
    older = receipt_path.read_text()
    with monkeypatch.context() as patched:
        _fail_receipt_writes(patched)
        with pytest.raises(sim.SimError) as refused:
            run()

    assert refused.value.code == UNWRITABLE
    assert str(receipt_path) in str(refused.value)
    assert len(fleet.paid) == 1  # the older job's
    assert receipt_path.read_text() == older


def test_a_disk_that_fills_during_the_launch_leaves_the_job_on_record(
    run, fleet, monkeypatch
):
    """Whether the run that hits this still completes is not pinned here."""
    with monkeypatch.context() as patched:
        _fail_receipt_writes(patched, when=lambda doc: doc["state"] != "launching")
        patched.setattr(sys, "stderr", _FullDiskStderr())
        with contextlib.suppress(OSError):
            run()
    assert len(fleet.paid) == 1

    report = run(resume=True)

    assert len(fleet.paid) == 1
    _assert_collected(report, fleet.paid[0])


def test_a_later_receipt_update_that_fails_is_a_warning(
    run, fleet, receipt_path, monkeypatch, capsys
):
    _fail_receipt_writes(monkeypatch, when=lambda doc: doc["state"] != "launching")

    report = run()

    _assert_collected(report, fleet.paid[0])
    assert "could not write batch receipt" in capsys.readouterr().err
    assert _read(receipt_path)["job_id"] == fleet.paid[0]


def test_an_older_receipt_of_the_same_request_is_not_taken_for_the_new_job(
    run, fleet, receipt_path
):
    run()
    (older,) = fleet.paid
    fleet.launch_outcomes = [("paid", KeyboardInterrupt())]
    with pytest.raises(KeyboardInterrupt):
        run()
    newer = fleet.paid[1]
    assert _read(receipt_path)["job_id"] == newer != older

    report = run(resume=True)

    assert fleet.paid == [older, newer]
    _assert_collected(report, newer)


# -- A launch that did not happen does not strand --resume ------------------ #


@pytest.mark.parametrize(
    ("failure", "code"),
    [(NO_CAPACITY, sb.BATCH_NO_CAPACITY_CODE), (OSError("no such script"), None)],
    ids=["refused", "never-issued"],
)
def test_no_launch_leaves_no_receipt_and_resume_runs_the_corners(
    run, fleet, receipt_path, failure, code
):
    fleet.launch_outcomes = [failure]
    with pytest.raises(sim.SimError) as refused:
        run()
    assert refused.value.code == code
    assert not receipt_path.exists()

    report = run(resume=True)

    assert len(fleet.paid) == 1
    assert fleet.waited_s == 0
    _assert_collected(report, fleet.paid[0])


def test_a_refused_launch_puts_the_older_receipt_back(run, fleet, receipt_path):
    run()
    before = receipt_path.read_text()
    fleet.launch_outcomes = [NO_CAPACITY]

    with pytest.raises(sim.SimError):
        run()

    assert receipt_path.read_text() == before


def test_a_refusal_that_cannot_be_taken_back_still_does_not_strand_resume(
    run, fleet, receipt_path, monkeypatch, capsys
):
    real_unlink = os.unlink

    def unlink(path, **kwargs):
        if os.fspath(path) == str(receipt_path):
            raise PermissionError(errno.EACCES, "denied")
        real_unlink(path, **kwargs)

    fleet.launch_outcomes = [NO_CAPACITY]
    with monkeypatch.context() as patched:
        patched.setattr(os, "unlink", unlink)
        with pytest.raises(sim.SimError) as refused:
            run()
    assert refused.value.code == sb.BATCH_NO_CAPACITY_CODE
    assert "could not remove batch receipt" in capsys.readouterr().err
    recorded = _read(receipt_path)["job_id"]

    report = run(resume=True)

    assert fleet.paid == [recorded]
    assert fleet.waited_s <= LISTING_LAG_S
    _assert_collected(report, recorded)


@pytest.mark.parametrize("failure", [KeyboardInterrupt(), UNKNOWN_FAILURE])
def test_resume_launches_a_recorded_job_the_fleet_never_took(
    run, fleet, receipt_path, failure
):
    fleet.launch_outcomes = [failure]
    with pytest.raises((KeyboardInterrupt, sim.SimError)):
        run()
    recorded = _read(receipt_path)
    assert recorded["state"] == "launching" and recorded["launch_ended_at"]

    report = run(resume=True)

    # The same job, already uploaded, launched once.
    assert fleet.paid == [recorded["job_id"]]
    assert fleet.submitted == {recorded["job_id"]}
    assert fleet.waited_s <= LISTING_LAG_S
    _assert_collected(report, recorded["job_id"])


def test_resume_reattaches_to_a_job_whose_launch_command_timed_out(run, fleet):
    fleet.launch_outcomes = [("paid", subprocess.TimeoutExpired("launch", 900.0))]
    with pytest.raises(sim.SimError, match="timed out"):
        run()

    report = run(resume=True)

    assert len(fleet.paid) == 1
    _assert_collected(report, fleet.paid[0])


# -- A client that died without recording how its launch ended -------------- #


@pytest.fixture
def killed_during_launch(run, fleet, receipt_path):
    """Leave the record a SIGKILLed client does, ``age_s`` after it started
    the launch, and return the job id. ``paid``: whether the fleet took it."""

    def _kill(*, age_s: float, paid: bool = False) -> str:
        stop = KeyboardInterrupt()
        fleet.launch_outcomes = [("paid", stop) if paid else stop]
        with pytest.raises(KeyboardInterrupt):
            run()
        receipt = _read(receipt_path)
        del receipt["launch_ended_at"]
        started = datetime.now(timezone.utc) - timedelta(seconds=age_s)
        receipt["launch_started_at"] = started.isoformat()
        receipt_path.write_text(json.dumps(receipt))
        return receipt["job_id"]

    return _kill


@pytest.mark.parametrize(
    ("age_s", "readable", "waited_s"),
    [
        (0.0, True, 600.0),  # its launch command may still be running
        (601.0, True, 0.0),
        (0.0, False, 1800.0),  # nothing but age says it never started
        (1801.0, False, 0.0),
    ],
)
def test_resume_waits_only_while_the_launch_may_still_land(
    run, fleet, killed_during_launch, capsys, age_s, readable, waited_s
):
    job_id = killed_during_launch(age_s=age_s)
    fleet.inventory_readable = readable

    report = run(resume=True)

    assert fleet.paid == [job_id]
    assert fleet.waited_s == pytest.approx(waited_s, abs=5.0)
    assert ("may still be starting" in capsys.readouterr().err) is (waited_s > 0)
    _assert_collected(report, job_id)


def test_resume_stops_waiting_once_the_launch_lands(
    run, fleet, killed_during_launch, monkeypatch
):
    """The provisioner outlived its client and got an instance meanwhile."""
    job_id = killed_during_launch(age_s=0.0)

    def sleep(seconds):
        fleet.sleeps.append(seconds)
        if seconds < 1.0:
            return
        if job_id not in fleet.paid:
            fleet.paid.append(job_id)
            fleet.booting.add(job_id)

    monkeypatch.setattr(sb.time, "sleep", sleep)

    report = run(resume=True)

    assert fleet.paid == [job_id]
    _assert_collected(report, job_id)


def test_an_unreadable_launch_time_counts_as_just_started(
    run, fleet, receipt_path, killed_during_launch
):
    job_id = killed_during_launch(age_s=9000.0)
    receipt = _read(receipt_path) | {"launch_started_at": "yesterday"}
    receipt_path.write_text(json.dumps(receipt))

    run(resume=True)

    assert fleet.paid == [job_id]
    assert fleet.waited_s == pytest.approx(600.0)


def test_a_receipt_with_a_confirmed_instance_is_never_relaunched(
    run, fleet, receipt_path, killed_during_launch
):
    """Another member's inventory read saw it: ``allocation_confirmed``."""
    job_id = killed_during_launch(age_s=9000.0, paid=True)
    fleet.inventory_readable = False
    receipt = _read(receipt_path) | {"allocation_confirmed": True}
    receipt_path.write_text(json.dumps(receipt))

    _assert_collected(run(resume=True), job_id)
    assert fleet.paid == [job_id]


# -- A status that cannot be read never counts as a missing one ------------- #


@pytest.mark.parametrize("inventory_readable", [True, False])
@pytest.mark.parametrize("up", [True, False], ids=["running", "finished"])
def test_a_paid_job_whose_status_reads_fail_is_never_launched_again(
    run, fleet, receipt_path, killed_during_launch, up, inventory_readable
):
    """Two hours on, age alone would say the launch never happened."""
    job_id = killed_during_launch(age_s=7200.0, paid=True)
    before = receipt_path.read_text()
    fleet.up = {job_id} if up else set()
    fleet.inventory_readable = inventory_readable
    fleet.status_reads = [SLOW_DOWN, SLOW_DOWN]

    if not (up and inventory_readable):  # else the inventory settles it
        with pytest.raises(sim.SimError) as stopped:
            run(resume=True)
        assert stopped.value.code == STATUS_UNREADABLE
        for part in (job_id, "SlowDown", "--resume", f"--attach {job_id}"):
            assert part in str(stopped.value)
        assert fleet.waited_s == 30.0
        assert receipt_path.read_text() == before
    _assert_collected(run(resume=True), job_id)

    assert fleet.paid == [job_id]
    assert fleet.submitted == {job_id}


def test_one_failed_status_read_does_not_stop_the_resume(
    run, fleet, killed_during_launch, capsys
):
    job_id = killed_during_launch(age_s=7200.0, paid=True)
    fleet.status_reads = [SLOW_DOWN]

    _assert_collected(run(resume=True), job_id)

    assert fleet.paid == [job_id]
    assert "trying again for up to 30s" in capsys.readouterr().err


def test_a_status_read_that_fails_at_the_age_limit_gets_a_second_look(
    run, fleet, killed_during_launch
):
    job_id = killed_during_launch(age_s=575.0, paid=True)
    missing = fake_completed("", returncode=1, stderr="404 Not Found")
    fleet.status_reads = [missing, SLOW_DOWN]

    _assert_collected(run(resume=True), job_id)

    assert fleet.paid == [job_id]
    assert fleet.waited_s == pytest.approx(55.0, abs=5.0)


def test_an_unlaunched_job_whose_status_reads_fail_waits_for_a_later_resume(
    run, fleet, killed_during_launch
):
    job_id = killed_during_launch(age_s=7200.0)
    fleet.status_reads = [SLOW_DOWN, SLOW_DOWN]
    with pytest.raises(sim.SimError) as stopped:
        run(resume=True)
    assert stopped.value.code == STATUS_UNREADABLE
    assert fleet.paid == []

    _assert_collected(run(resume=True), job_id)

    assert fleet.paid == [job_id]
    assert fleet.submitted == {job_id}


@pytest.mark.parametrize(
    ("failure", "code"),
    [
        (SLOW_DOWN, STATUS_UNREADABLE),
        (subprocess.TimeoutExpired(["aws", FAKE_BUCKET], 900.0), STATUS_UNREADABLE),
        (FileNotFoundError(errno.ENOENT, "no aws command"), STATUS_UNREADABLE),
        (_failed_read("ExpiredToken"), sb.BATCH_LAUNCH_CREDENTIALS_CODE),
    ],
    ids=["throttled", "timed-out", "no-command", "expired-credentials"],
)
def test_the_last_status_read_before_the_launch_must_succeed_too(
    run, fleet, receipt_path, killed_during_launch, failure, code
):
    job_id = killed_during_launch(age_s=7200.0)
    before = receipt_path.read_text()
    fleet.status_reads = [None, failure]

    with pytest.raises(sim.SimError) as stopped:
        run(resume=True)

    assert stopped.value.code == code
    assert job_id in str(stopped.value)
    assert FAKE_BUCKET not in str(stopped.value)
    assert fleet.paid == []
    assert receipt_path.read_text() == before


def test_an_instance_without_a_job_tag_leaves_the_inventory_unsettled(
    run, fleet, killed_during_launch
):
    """It may be this job's, so only the longer age limit says it is not."""
    job_id = killed_during_launch(age_s=601.0)
    fleet.up = {None}

    run(resume=True)

    assert fleet.paid == [job_id]
    assert fleet.waited_s == pytest.approx(1800.0 - 601.0, abs=5.0)


def test_only_a_missing_object_reads_as_no_status(tmp_path):
    def published(stderr):
        return status_published(
            _config(tmp_path), "j", lambda *_: fake_completed("", 1, stderr)
        )

    missing = "An error occurred (404) when calling the HeadObject operation: Not Found"
    assert published(f"fatal error: {missing}") is False
    assert published(f"\nwarning: old Python\nfatal error: {missing}") is False
    for stderr in ("", "An error occurred (403) when calling the HeadObject operation"):
        with pytest.raises(sb.BatchError, match="cannot tell whether batch job j"):
            published(stderr)


# -- The launch --resume makes is recorded the same way --------------------- #


def test_a_relaunch_refused_for_capacity_is_not_submitted_as_a_second_job(
    run, fleet, receipt_path, killed_during_launch
):
    job_id = killed_during_launch(age_s=9000.0)
    before = _read(receipt_path)
    fleet.launch_outcomes = [NO_CAPACITY]

    with pytest.raises(sim.SimError) as refused:
        run(resume=True)

    assert refused.value.code == sb.BATCH_NO_CAPACITY_CODE
    assert fleet.submitted == {job_id}
    assert _read(receipt_path) == before
    _assert_collected(run(resume=True), job_id)
    assert fleet.paid == [job_id]


def test_a_relaunch_with_an_unknown_outcome_is_not_submitted_as_a_second_job(
    run, fleet, killed_during_launch
):
    job_id = killed_during_launch(age_s=9000.0)
    fleet.launch_outcomes = [("paid", subprocess.TimeoutExpired("launch", 900.0))]

    with pytest.raises(sim.SimError, match="timed out"):
        run(resume=True)

    assert fleet.submitted == {job_id}
    _assert_collected(run(resume=True), job_id)
    assert fleet.paid == [job_id]


def test_a_relaunch_that_cannot_be_recorded_is_refused(
    run, fleet, killed_during_launch, monkeypatch
):
    job_id = killed_during_launch(age_s=9000.0)
    with monkeypatch.context() as patched:
        _fail_receipt_writes(patched)
        with pytest.raises(sim.SimError) as refused:
            run(resume=True)

    assert refused.value.code == UNWRITABLE
    assert fleet.paid == []
    assert fleet.submitted == {job_id}


def test_a_relaunched_job_that_fails_is_reported_like_a_fresh_one(
    run, fleet, killed_during_launch
):
    """Not replaced, as a job that had already failed before --resume is."""
    job_id = killed_during_launch(age_s=9000.0)
    fleet.default = fake_completed(_status("failed", exit_code="1"))

    report = run(resume=True)

    assert report["environment"]["remote"]["job_id"] == job_id
    assert report["corners"][0]["status"] == "error"
    assert fleet.paid == [job_id]
    assert fleet.submitted == {job_id}


def test_a_recorded_job_that_expired_unlaunched_is_submitted_afresh(
    run, fleet, killed_during_launch, capsys
):
    gone = killed_during_launch(age_s=9000.0)
    fleet.expired.add(gone)

    report = run(resume=True)

    assert f"batch job {gone} is gone" in capsys.readouterr().err
    assert len(fleet.paid) == 1 and gone not in fleet.paid
    _assert_collected(report, fleet.paid[0])
