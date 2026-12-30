"""A corner request's ``--submit-only`` job is on record before its paid
launch (issue #10591).

``klt sim --submit-only`` wrote ``batch-receipt.json`` only after the launch,
as a courtesy. When that write failed -- on a full disk, or through a stderr
on the same full disk -- the paid job was named only by the submit record,
which ``--resume`` does not read, so a ``--resume`` launched a second job for
the same corners. The blocking path records the job before its launch
(#10567, ``test_sim_batch_receipt_before_launch.py``); the corner submit now
does the same. These tests drive ``run_sim`` through ``--submit-only`` and
``--resume`` against a fake fleet that counts paid launches. No cloud call is
made. A deck list's own record is ``test_sim_decks_resume_job_records.py``.
"""

from __future__ import annotations

import json
import os
import signal
import sys

import pytest

from helpers.batch_launch_fakes import PaidFleet
from helpers.batch_submit_fakes import (
    CASES,
    corner_case,
    install,
    no_capacity,
    records,
)
from helpers.subprocess_fakes import fake_completed
from klayout_tools import sim
from klayout_tools import sim_batch as sb
from klayout_tools import sim_batch_async as sba
from klayout_tools.sim_batch_earlier_receipt import EarlierReceipt
from klayout_tools.sim_batch_launch_record import LaunchRecord
from test_sim_batch import _batch_request, _error_envelope, _status
from test_sim_batch_receipt_before_launch import (
    PAID_REPORT,
    _fail_receipt_writes,
    _FullDiskStderr,
)

CORNER_ID = "default/novdd/27C"
UNWRITABLE = "batch_receipt_unwritable"


@pytest.fixture
def fleet(monkeypatch):
    return install(monkeypatch, PaidFleet(PAID_REPORT))


@pytest.fixture
def out(tmp_path):
    return tmp_path / "out"


def _submit(path, out) -> dict:
    return sim.run_sim(str(path), submit_only=True, artifacts_dir=str(out))


def _resume(path, out) -> dict:
    return sim.run_sim(str(path), resume=True, artifacts_dir=str(out))


def _read(out) -> dict:
    return json.loads((out / sb.BATCH_RECEIPT_FILENAME).read_text())


def _collected_by(report) -> str:
    assert [corner["corner_id"] for corner in report["corners"]] == [CORNER_ID]
    assert report["corners"][0]["status"] == "pass"
    return report["environment"]["remote"]["job_id"]


# -- The job is on record before the money is spent ------------------------- #


def test_a_submit_without_an_artifacts_directory_records_nothing(tmp_path, fleet):
    """No directory, so no record and no receipt: the launch still happens,
    and nothing is written beside the request."""
    path = corner_case(tmp_path)
    before = {entry.name for entry in tmp_path.iterdir()}

    result = sba.submit_only(
        request=json.loads(path.read_text()),
        corner_points=sim.expand_corners({"temperature_c": [27]}, []),
        netlist_path=str(tmp_path / "body.spice"),
        timeout_s=60.0,
        keep_artifacts=False,
        want_waveforms=False,
    )

    assert result["status"] == "submitted"
    assert fleet.paid == [result["job_id"]]
    assert {entry.name for entry in tmp_path.iterdir()} == before


def test_the_receipt_names_the_job_before_the_paid_command(tmp_path, out, fleet):
    at_launch: list[dict] = []
    fleet.on_launch = lambda job_id: at_launch.append(_read(out))

    result = _submit(corner_case(tmp_path), out)

    (job_id,) = fleet.paid
    assert job_id == result["job_id"]
    assert at_launch[0]["job_id"] == job_id
    assert at_launch[0]["state"] == "launching"
    assert at_launch[0]["request_sha256"] == result["request_sha256"]
    assert at_launch[0]["launch_started_at"] and "launched_at" not in at_launch[0]
    final = _read(out)
    assert (final["job_id"], final["state"]) == (job_id, None)
    assert final["launched_at"]
    assert records(out) == []


@pytest.mark.parametrize("submit_only", [False, True], ids=["blocking", "submit-only"])
def test_sigterm_during_paid_launch_keeps_the_job_for_resume(
    tmp_path, out, fleet, monkeypatch, submit_only
):
    path = corner_case(tmp_path)

    def interrupt(_job_id):
        assert callable(signal.getsignal(signal.SIGTERM))
        signal.raise_signal(signal.SIGTERM)

    with monkeypatch.context() as patched:
        patched.setattr(fleet, "on_launch", interrupt)
        with pytest.raises(
            sim.SimError, match="may or may not have launched"
        ) as interrupted:
            sim.run_sim(str(path), submit_only=submit_only, artifacts_dir=str(out))

    assert interrupted.value.code == "batch_client_interrupted"
    [first_launch] = fleet.argvs_matching("launch", "--apply")
    job_id = first_launch[3]
    receipt = _read(out)
    assert receipt["job_id"] == job_id and receipt["state"] == "launching"
    assert receipt["launch_ended_at"]

    fleet.calls.clear()
    assert _collected_by(_resume(path, out)) == job_id
    [retry] = fleet.argvs_matching("launch", "--apply")
    assert retry[3] == job_id
    probe = fleet.argvs_matching(f"/{job_id}/status.json")[0]
    assert fleet.calls.index(probe) < fleet.calls.index(retry)


def _signal_after(patched, owner, name: str, signum, *, when=lambda *args: True):
    """Deliver ``signum`` once, as soon as ``owner.name`` has returned."""
    real = getattr(owner, name)
    delivered: list[int] = []

    def wrapper(*args, **kwargs):
        result = real(*args, **kwargs)
        if not delivered and when(*args):
            delivered.append(signum)
            signal.raise_signal(signum)
        return result

    patched.setattr(owner, name, wrapper)
    return delivered


def _phase_is(phase: str):
    return lambda _record, reported: reported == phase


@pytest.mark.parametrize("submit_only", [False, True], ids=["blocking", "submit-only"])
@pytest.mark.parametrize("signum", [signal.SIGTERM, signal.SIGINT])
@pytest.mark.parametrize(
    "boundary",
    [
        (EarlierReceipt, "replace_with", lambda *args: True),
        (LaunchRecord, "_on_phase", _phase_is("launching")),
    ],
    ids=["receipt-written", "launching-recorded"],
)
def test_a_signal_before_dispatch_keeps_the_earlier_job(
    tmp_path, out, fleet, monkeypatch, boundary, signum, submit_only
):
    path = corner_case(tmp_path)
    _submit(path, out)
    (first,) = fleet.paid
    before = (out / sb.BATCH_RECEIPT_FILENAME).read_text()

    owner, name, when = boundary
    with monkeypatch.context() as patched:
        delivered = _signal_after(patched, owner, name, signum, when=when)
        with pytest.raises(sim.SimError) as interrupted:
            sim.run_sim(str(path), submit_only=submit_only, artifacts_dir=str(out))

    assert delivered and interrupted.value.code == "batch_client_interrupted"
    message = str(interrupted.value)
    assert "No launch is outstanding" in message and signum.name in message
    assert "may or may not have launched" not in message
    assert fleet.paid == [first]
    assert (out / sb.BATCH_RECEIPT_FILENAME).read_text() == before
    assert _collected_by(_resume(path, out)) == first
    assert fleet.paid == [first]


@pytest.mark.parametrize("submit_only", [False, True], ids=["blocking", "submit-only"])
@pytest.mark.parametrize("signum", [signal.SIGTERM, signal.SIGINT])
def test_a_signal_as_a_refusal_is_recorded_reports_no_launch(
    tmp_path, out, fleet, monkeypatch, signum, submit_only
):
    # An override replaces the whole `batch` block, so add to the standard one.
    batch = _batch_request(tmp_path)["batch"] | {"capacity_wait_s": 600}
    path = corner_case(tmp_path, batch=batch)
    _submit(path, out)
    (first,) = fleet.paid
    before = (out / sb.BATCH_RECEIPT_FILENAME).read_text()

    fleet.launch_outcomes = [no_capacity()]
    fleet.calls.clear()
    with monkeypatch.context() as patched:
        delivered = _signal_after(
            patched,
            LaunchRecord,
            "_on_phase",
            signum,
            when=_phase_is("launch_refused"),
        )
        with pytest.raises(sim.SimError) as interrupted:
            sim.run_sim(str(path), submit_only=submit_only, artifacts_dir=str(out))

    assert delivered and interrupted.value.code == "batch_client_interrupted"
    message = str(interrupted.value)
    assert "No launch is outstanding" in message and signum.name in message
    assert "may or may not have launched" not in message
    assert len(fleet.argvs_matching("launch", "--apply")) == 1
    assert fleet.paid == [first]
    assert (out / sb.BATCH_RECEIPT_FILENAME).read_text() == before
    assert _collected_by(_resume(path, out)) == first
    assert fleet.paid == [first]


# -- A receipt that cannot be written refuses the launch -------------------- #


@pytest.mark.parametrize("stderr_fails", [False, True], ids=["writable", "full"])
def test_an_unwritable_receipt_refuses_the_launch_and_resume_pays_once(
    tmp_path, out, fleet, monkeypatch, stderr_fails
):
    path = corner_case(tmp_path)
    with monkeypatch.context() as patched:
        _fail_receipt_writes(patched)
        if stderr_fails:
            patched.setattr(sys, "stderr", _FullDiskStderr())
        with pytest.raises(sim.SimError) as refused:
            _submit(path, out)

    assert refused.value.code == UNWRITABLE
    assert fleet.paid == []  # refused before anything was spent
    [staged] = fleet.submitted  # the job the refused attempt uploaded
    assert [record["job_id"] for record in records(out)] == [staged]
    assert not (out / sb.BATCH_RECEIPT_FILENAME).exists()

    report = _resume(path, out)  # the disk has room again

    (paid,) = fleet.paid
    assert paid != staged  # the staged job does not strand the request
    assert _collected_by(report) == paid


def test_an_unwritable_receipt_leaves_the_older_receipt_as_it_was(
    tmp_path, out, fleet, monkeypatch
):
    path = corner_case(tmp_path)
    _submit(path, out)
    (older,) = fleet.paid
    before = (out / sb.BATCH_RECEIPT_FILENAME).read_text()
    with monkeypatch.context() as patched:
        _fail_receipt_writes(patched)
        with pytest.raises(sim.SimError) as refused:
            _submit(path, out)

    assert refused.value.code == UNWRITABLE
    assert fleet.paid == [older]
    assert (out / sb.BATCH_RECEIPT_FILENAME).read_text() == before


def test_cli_reports_an_unwritable_receipt_as_an_error_envelope(
    tmp_path, out, fleet, monkeypatch, capsys
):
    from klayout_tools.cli import main

    path = corner_case(tmp_path)
    with monkeypatch.context() as patched:
        _fail_receipt_writes(patched)
        argv = ["sim", str(path), "--submit-only", "-o", str(out), "--format", "json"]
        assert main(argv) == 1

    captured = capsys.readouterr()
    assert captured.out == ""
    error = _error_envelope(captured.err)["error"]
    assert error["code"] == UNWRITABLE
    assert fleet.paid == []


# -- A receipt that fails only after the launch ------------------------------ #


def _fail_receipt_completion(patched) -> None:
    """The record before the launch is written; completing it is not."""
    _fail_receipt_writes(
        patched, when=lambda document: document["state"] != "launching"
    )


@pytest.mark.parametrize("stderr_fails", [False, True], ids=["writable", "full"])
def test_a_receipt_that_fails_only_after_the_launch_keeps_the_job_on_record(
    tmp_path, out, fleet, monkeypatch, capsys, stderr_fails
):
    """The job is paid for by then: its id is still returned, and the receipt
    from before the launch still names it for ``--resume``."""
    path = corner_case(tmp_path)
    with monkeypatch.context() as patched:
        _fail_receipt_completion(patched)
        if stderr_fails:
            patched.setattr(sys, "stderr", _FullDiskStderr())
        result = _submit(path, out)

    (paid,) = fleet.paid
    assert result["job_id"] == paid
    assert (_read(out)["job_id"], _read(out)["state"]) == (paid, "launching")
    assert records(out) == []  # the receipt names the job, so the record goes
    warned = "could not write batch receipt" in capsys.readouterr().err
    assert warned is (not stderr_fails)

    report = _resume(path, out)

    assert fleet.paid == [paid]
    assert _collected_by(report) == paid


def test_resume_follows_a_recorded_job_that_is_still_running(
    tmp_path, out, fleet, monkeypatch
):
    path = corner_case(tmp_path)
    with monkeypatch.context() as patched:
        _fail_receipt_completion(patched)
        submitted = _submit(path, out)["job_id"]
    assert _read(out)["state"] == "launching"
    # Still at work when --resume looks: three status reads say `running`.
    fleet.status_reads = [fake_completed(_status("running"))] * 3

    report = _resume(path, out)

    assert fleet.paid == [submitted]
    assert _read(out)["job_id"] == submitted
    assert _collected_by(report) == submitted


@pytest.mark.parametrize("case", CASES)
def test_a_paid_job_id_is_returned_when_nothing_after_the_launch_can_be_written(
    tmp_path, out, fleet, monkeypatch, case
):
    """A read-only artifacts directory and a full stderr: neither the receipt
    completion nor the submit record cleanup may cost the caller the id."""
    if os.geteuid() == 0:
        pytest.skip("root writes to a read-only directory")
    path = case(tmp_path)
    fleet.on_launch = lambda job_id: out.chmod(0o500)
    try:
        with monkeypatch.context() as patched:
            patched.setattr(sys, "stderr", _FullDiskStderr())
            result = _submit(path, out)
    finally:
        out.chmod(0o755)

    assert fleet.paid == [result["job_id"]]
    assert _read(out)["job_id"] == result["job_id"]
