# ruff: noqa: F811  (fixtures imported from the sibling test module)
"""``--resume`` of a job whose ``status.json`` cannot be read (issue #10567).

A failed read says nothing about whether the job was launched, so it must never
lead to a second paid launch the way a confirmed missing object may. Same fake
fleet as ``test_sim_batch_receipt_before_launch.py``; no cloud call is made.
"""

from __future__ import annotations

import errno
import subprocess

import pytest

from helpers.subprocess_fakes import fake_completed
from klayout_tools import sim
from klayout_tools import sim_batch as sb
from klayout_tools.sim_batch_launch_record import status_published
from test_sim_batch import FAKE_BUCKET, _config
from test_sim_batch_receipt_before_launch import (
    _assert_collected,
    fleet,  # noqa: F401  (pytest fixture)
    killed_during_launch,  # noqa: F401  (pytest fixture)
    receipt_path,  # noqa: F401  (pytest fixture)
    run,  # noqa: F401  (pytest fixture)
)

STATUS_UNREADABLE = "batch_job_status_unreadable"


def _failed_read(error: str):
    return fake_completed(
        "",
        returncode=1,
        stderr=f"fatal error: An error occurred ({error}) when calling the "
        f"GetObject operation: {FAKE_BUCKET}",
    )


SLOW_DOWN = _failed_read("SlowDown")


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


def test_launching_receipt_survives_a_failed_job_lookup(
    run, fleet, receipt_path, killed_during_launch
):
    job_id = killed_during_launch(age_s=7200.0, paid=True)
    before = receipt_path.read_text()
    fleet.queue(
        f"{job_id}/job.json",
        fake_completed(
            returncode=254,
            stderr="An error occurred (SlowDown) when calling the HeadObject operation",
        ),
    )

    with pytest.raises(sim.SimError, match=job_id) as stopped:
        run(resume=True)

    assert stopped.value.code == "batch_job_lookup_failed"
    assert receipt_path.read_text() == before
    assert fleet.paid == [job_id]
    _assert_collected(run(resume=True), job_id)
    assert fleet.paid == [job_id]
    assert fleet.submitted == {job_id}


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
