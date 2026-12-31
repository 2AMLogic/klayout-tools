"""What ties a staged ``klt sim --submit-only`` job to its submission (issue
#10745): the submit record kept until launch succeeds and the receipt names it. The
caller's ``--submit-token`` is ``test_sim_batch_submit_token.py``.

Every test uses the fake bucket below; nothing here reaches ``aws`` or S3.
"""

from __future__ import annotations

import errno
import json
import os
import stat
import time

import pytest

from helpers.batch_submit_fakes import (
    CASES,
    ClientStopped,
    FakeBucket,
    corner_case,
    deck_case,
    fix_job_id,
    install,
    no_capacity,
    records,
    submit_prepared,
)
from klayout_tools import sim
from klayout_tools import sim_batch as sb
from klayout_tools import sim_batch_async as sba
from klayout_tools import sim_batch_submit_record as sbr
from klayout_tools.cli import main
from test_sim_batch import (
    FAKE_BUCKET,
    _batch_request,
    _provision_script,
    _sim_report,
    _status,
)

_RECORD_FIELDS = {
    "schema_version",
    "job_id",
    "jobs_prefix",
    "region",
    "profile",
    "request_sha256",
    "started_at",
}

#: The one unit of ``corner_case``, which declares no ``corners``.
_CORNER_ID = "default/novdd/27C"


@pytest.fixture
def bucket(monkeypatch):
    return install(monkeypatch, FakeBucket())


def _submit(path, out, **kwargs):
    return sim.run_sim(str(path), submit_only=True, artifacts_dir=str(out), **kwargs)


def _control_digest(tmp_path, monkeypatch, case) -> str:
    """The ``request_sha256`` a completed submit of the same request reports."""
    with monkeypatch.context() as patch:
        install(patch, FakeBucket())
        return _submit(case(tmp_path), tmp_path / "control")["request_sha256"]


@pytest.mark.parametrize("job_id", ["", "nightly batch", "nightly\n", "a/b", "a\\b"])
def test_prepared_submit_rejects_invalid_job_id_before_any_side_effect(
    tmp_path, bucket, job_id
):
    with pytest.raises(sim.SimError) as err:
        submit_prepared(tmp_path, job_id=job_id)

    assert err.value.code == sba.BATCH_JOB_ID_INVALID_CODE
    assert bucket.calls == []
    assert not (tmp_path / "out").exists()


def test_prepared_submit_keeps_a_valid_job_id_for_status_lookup(tmp_path, bucket):
    job_id = "nightly.Batch_42-1"
    bucket.launches = [no_capacity()]

    with pytest.raises(sim.SimError) as err:
        submit_prepared(tmp_path, job_id=job_id)

    assert err.value.code == sb.BATCH_NO_CAPACITY_CODE
    [record] = records(tmp_path / "out")
    assert record["job_id"] == job_id
    status = sba.read_job_status(_batch_request(tmp_path), job_id)
    assert status["state"] == sba.PENDING_STATE


# --------------------------------------------------------------------------- #
# A client stopped before the launch answers
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("case", CASES)
@pytest.mark.parametrize("stop_at", ["inputs", "job.json", "launch"])
def test_a_stopped_submit_leaves_a_record_naming_its_job(
    tmp_path, monkeypatch, case, stop_at
):
    digest = _control_digest(tmp_path, monkeypatch, case)
    bucket = install(monkeypatch, FakeBucket())
    bucket.stop_at = stop_at

    with pytest.raises(ClientStopped):
        _submit(case(tmp_path), tmp_path / "out")

    [record] = records(tmp_path / "out")
    assert set(record) == _RECORD_FIELDS
    assert record["job_id"] == bucket.touched_job
    assert record["request_sha256"] == digest
    assert record["started_at"].endswith("Z")
    receipt_path = tmp_path / "out" / sb.BATCH_RECEIPT_FILENAME
    if stop_at == "launch":
        # Stopped at the paid command: the job is on record first (#10591,
        # #10669), whether a corner request or a deck list.
        receipt = json.loads(receipt_path.read_text())
        assert receipt["job_id"] == record["job_id"]
        assert receipt["request_sha256"] == digest
        if case is deck_case:
            assert receipt["launch_state"] == "launching"
            assert receipt["deck_inputs"] and receipt["location"]
        else:
            assert receipt["state"] == "launching"
    else:
        assert not receipt_path.exists()
    # As with the receipt: a bucket name embeds the cloud account id.
    assert FAKE_BUCKET not in json.dumps(record)


@pytest.mark.parametrize("case", CASES)
def test_the_record_survives_a_stop_in_the_capacity_wait(
    tmp_path, monkeypatch, bucket, case
):
    bucket.launches = [no_capacity()]
    real_sleep = time.sleep

    def stopped(seconds):
        # `subprocess` polls through `time.sleep` too, before the submit.
        if bucket.argvs_matching("launch", "--apply"):
            raise ClientStopped
        real_sleep(seconds)

    monkeypatch.setattr(sb.time, "sleep", stopped)

    with pytest.raises(ClientStopped):
        _submit(case(tmp_path), tmp_path / "out", capacity_wait_s=600)

    [record] = records(tmp_path / "out")
    [staged] = bucket.jobs
    assert record["job_id"] == staged
    if case is deck_case:
        receipt = json.loads((tmp_path / "out" / sb.BATCH_RECEIPT_FILENAME).read_text())
        assert receipt["launch_state"] == "submitted"
        assert "launch_refusal" not in receipt


def test_a_deck_submit_uses_the_default_output_directory(tmp_path, bucket):
    path = deck_case(tmp_path)
    out = tmp_path / ".klt" / "sim"
    bucket.stop_at = "job.json"

    with pytest.raises(ClientStopped):
        sim.run_sim(str(path), submit_only=True, submit_token="default-dir")

    [record] = records(out)
    assert record["job_id"] == bucket.touched_job
    assert record["submit_token"] == "default-dir"
    assert not (out / sb.BATCH_RECEIPT_FILENAME).exists()


@pytest.mark.parametrize("case", CASES)
def test_the_record_is_on_disk_before_the_first_s3_write(tmp_path, bucket, case):
    seen = []
    bucket.on_upload = lambda: seen.append(records(tmp_path / "out"))

    result = _submit(case(tmp_path), tmp_path / "out")

    assert [r["job_id"] for r in seen[0]] == [result["job_id"]]


# --------------------------------------------------------------------------- #
# A launch that answers
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("case", CASES)
def test_a_completed_submit_leaves_only_its_receipt(tmp_path, bucket, case):
    prefix = f"archive/{FAKE_BUCKET}/jobs"
    batch = {
        "bucket": FAKE_BUCKET,
        "jobs_prefix": prefix,
        "provision_script_path": str(_provision_script(tmp_path)),
    }
    result = _submit(case(tmp_path, batch=batch), tmp_path / "out")

    assert records(tmp_path / "out") == []
    receipt = json.loads((tmp_path / "out" / sb.BATCH_RECEIPT_FILENAME).read_text())
    assert receipt["job_id"] == result["job_id"]
    assert receipt["jobs_prefix"] == result["jobs_prefix"] == prefix
    expected = {"job_id", "jobs_prefix", "region", "profile", "launched_at", "state"}
    expected |= {"request_sha256"}
    if case is corner_case:
        # Recorded before the paid launch (#10591), as the blocking path's is.
        expected |= {"launch_started_at"}
        expected |= {"netlist_sha256", "netlist_closure", "unit_count", "units_sha256"}
        expected |= {"attach_request_sha256", "corner_ids", "units_request_sha256"}
        assert len(receipt["corner_ids"]) == receipt["unit_count"]
    else:
        expected |= {"deck_inputs", "location"}
    assert set(receipt) == expected
    assert set(result) == {
        "schema_version",
        "status",
        "job_id",
        "bucket",
        "region",
        "jobs_prefix",
        "job_uri",
        "launched_at",
        "request_sha256",
        "unit_count",
        "job_ceiling",
    }


@pytest.mark.parametrize("case", CASES)
def test_a_refused_launch_keeps_the_record_of_the_staged_job(tmp_path, bucket, case):
    bucket.launches = [no_capacity()]

    with pytest.raises(sim.SimError) as err:
        _submit(case(tmp_path), tmp_path / "out")

    assert err.value.code == sb.BATCH_NO_CAPACITY_CODE
    [record] = records(tmp_path / "out")
    [staged] = bucket.jobs
    assert record["job_id"] == staged


@pytest.mark.parametrize("case", CASES)
def test_a_retry_into_the_same_directory_keeps_the_earlier_record(
    tmp_path, bucket, case
):
    bucket.launches = [no_capacity()]
    path = case(tmp_path)
    with pytest.raises(sim.SimError):
        _submit(path, tmp_path / "out")
    [refused] = bucket.jobs

    result = _submit(path, tmp_path / "out")

    assert result["job_id"] != refused
    receipt = json.loads((tmp_path / "out" / sb.BATCH_RECEIPT_FILENAME).read_text())
    assert receipt["job_id"] == result["job_id"] and receipt["launched_at"]
    assert "launch_refusal" not in receipt
    assert [r["job_id"] for r in records(tmp_path / "out")] == [refused]


@pytest.mark.parametrize("case", CASES)
def test_a_receipt_that_cannot_be_written_keeps_the_record_and_prevents_launch(
    tmp_path, bucket, case
):
    """Without a receipt a later ``--resume`` would launch a second job, so
    the launch is refused: for a corner request (#10591) as for a deck list
    (#10669). The record stays as the trace of the staged job."""
    out = tmp_path / "out"
    (out / sb.BATCH_RECEIPT_FILENAME).mkdir(parents=True)

    with pytest.raises(sim.SimError) as err:
        _submit(case(tmp_path), out, submit_token="staged")

    assert err.value.code == "batch_receipt_unwritable"
    [staged] = bucket.jobs
    [record] = records(out)
    assert record["job_id"] == staged
    assert record["submit_token"] == "staged"
    assert not bucket.argvs_matching("launch", "--apply")


def test_a_record_that_cannot_be_removed_is_a_warning(
    tmp_path, monkeypatch, bucket, capsys
):
    real = os.unlink

    def unlink(path, *args, **kwargs):
        if os.path.basename(path).startswith("batch-submit-"):
            raise PermissionError(13, "Permission denied", str(path))
        return real(path, *args, **kwargs)

    monkeypatch.setattr(sbr.os, "unlink", unlink)

    result = _submit(corner_case(tmp_path), tmp_path / "out")

    assert result["status"] == "submitted"
    assert "could not remove submit record" in capsys.readouterr().err


# --------------------------------------------------------------------------- #
# A record that cannot be written
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("case", CASES)
def test_an_unwritable_record_refuses_the_submit_before_any_upload(
    tmp_path, monkeypatch, bucket, case
):
    fix_job_id(monkeypatch, "klt-sim-fixed")
    (tmp_path / "out" / sbr.record_filename("klt-sim-fixed")).mkdir(parents=True)

    with pytest.raises(sim.SimError) as err:
        _submit(case(tmp_path), tmp_path / "out")

    assert err.value.code == sbr.SUBMIT_RECORD_UNWRITABLE_CODE
    assert "nothing was uploaded" in str(err.value)
    assert bucket.calls == []


def test_a_record_that_does_not_reach_the_disk_is_refused_and_withdrawn(
    tmp_path, monkeypatch, bucket
):
    def fsync(_fd):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(sbr.os, "fsync", fsync)

    with pytest.raises(sim.SimError) as err:
        _submit(corner_case(tmp_path), tmp_path / "out")

    assert err.value.code == sbr.SUBMIT_RECORD_UNWRITABLE_CODE
    assert records(tmp_path / "out") == []
    assert bucket.calls == []


def _fail_directory_fsync(monkeypatch, code: int) -> None:
    """``fsync`` answers ``code`` for a directory and works for a file."""
    real_fsync = os.fsync

    def fsync(descriptor):
        if stat.S_ISDIR(os.fstat(descriptor).st_mode):
            raise OSError(code, os.strerror(code))
        real_fsync(descriptor)

    monkeypatch.setattr(sbr.os, "fsync", fsync)


@pytest.mark.parametrize("case", CASES)
@pytest.mark.parametrize("code", [errno.EIO, errno.ENOSPC])
def test_a_failed_directory_sync_refuses_the_submit_before_any_upload(
    tmp_path, monkeypatch, bucket, case, code
):
    path = case(tmp_path)
    _fail_directory_fsync(monkeypatch, code)

    with pytest.raises(sim.SimError) as err:
        _submit(path, tmp_path / "out")

    assert err.value.code == sbr.SUBMIT_RECORD_UNWRITABLE_CODE
    assert records(tmp_path / "out") == []
    assert bucket.calls == []


@pytest.mark.parametrize("code", sorted({errno.EINVAL, errno.ENOTSUP}))
def test_a_file_system_without_directory_sync_still_submits(
    tmp_path, monkeypatch, bucket, code
):
    path = corner_case(tmp_path)
    _fail_directory_fsync(monkeypatch, code)

    assert _submit(path, tmp_path / "out")["status"] == "submitted"


def test_cli_reports_an_unwritable_record_as_an_error_envelope(
    tmp_path, monkeypatch, bucket, capsys
):
    fix_job_id(monkeypatch, "klt-sim-fixed")
    (tmp_path / "out" / sbr.record_filename("klt-sim-fixed")).mkdir(parents=True)
    path = corner_case(tmp_path)

    argv = ["sim", str(path), "--submit-only", "-o", str(tmp_path / "out")]
    assert main([*argv, "--format", "json"]) == 1

    captured = capsys.readouterr()
    assert captured.out == ""
    error = json.loads(captured.err)["error"]
    assert error["code"] == sbr.SUBMIT_RECORD_UNWRITABLE_CODE


# --------------------------------------------------------------------------- #
# The record is not a receipt
# --------------------------------------------------------------------------- #


def _leave_only_a_record(tmp_path, bucket, path, out) -> str:
    bucket.launches = [no_capacity()]
    with pytest.raises(sim.SimError):
        _submit(path, out)
    [record] = records(out)
    return record["job_id"]


def test_resume_beside_a_record_submits_afresh(tmp_path, bucket):
    """As in an empty directory: only a receipt is re-attached to."""
    path = corner_case(tmp_path)
    recorded = _leave_only_a_record(tmp_path, bucket, path, tmp_path / "out")
    bucket.status = _status("done")
    bucket.outputs = {"report.json": _sim_report(corner_ids=(_CORNER_ID,))}

    report = sim.run_sim(str(path), resume=True, artifacts_dir=str(tmp_path / "out"))

    assert [c["corner_id"] for c in report["corners"]] == [_CORNER_ID]
    assert report["environment"]["remote"]["job_id"] != recorded
    assert [r["job_id"] for r in records(tmp_path / "out")] == [recorded]


def test_attach_beside_a_record_collects_the_named_job(tmp_path, bucket):
    path = corner_case(tmp_path)
    recorded = _leave_only_a_record(tmp_path, bucket, path, tmp_path / "out")
    launches = len(bucket.argvs_matching("launch", "--apply"))
    bucket.status = _status("done")
    bucket.outputs = {"report.json": _sim_report(corner_ids=(_CORNER_ID,))}

    report = sim.run_sim(
        str(path), attach_job_id=recorded, artifacts_dir=str(tmp_path / "out")
    )

    assert report["environment"]["remote"]["job_id"] == recorded
    assert len(bucket.argvs_matching("launch", "--apply")) == launches


def test_a_recorded_job_reads_as_pending(tmp_path, bucket):
    path = corner_case(tmp_path)
    recorded = _leave_only_a_record(tmp_path, bucket, path, tmp_path / "out")

    status = sba.read_job_status(json.loads(path.read_text()), recorded)

    assert status["state"] == sba.PENDING_STATE


def test_a_recorded_job_that_was_never_staged_is_not_found(tmp_path, bucket):
    bucket.stop_at = "inputs"
    path = corner_case(tmp_path)
    with pytest.raises(ClientStopped):
        _submit(path, tmp_path / "out")
    [record] = records(tmp_path / "out")

    with pytest.raises(sim.SimError) as err:
        sba.read_job_status(json.loads(path.read_text()), record["job_id"])

    assert err.value.code == sba.BATCH_JOB_NOT_FOUND_CODE
