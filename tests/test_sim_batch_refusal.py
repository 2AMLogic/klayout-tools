"""Capacity refusal diagnostics at the CLI, with a recorded fleet transport."""

import json
import shutil

import pytest

from helpers.batch_submit_fakes import (
    CASES,
    FakeBucket,
    deck_case,
    no_capacity,
    records,
)
from helpers.subprocess_fakes import fake_completed
from klayout_tools import sim_batch as sb
from klayout_tools.cli import main
from test_sim_batch import (
    _CAP_REFUSAL,
    _CAPACITY_REFUSAL,
    _VCPU_REFUSAL,
    FAKE_BUCKET,
    _FakeClock,
    _FakeRunner,
    _install_fake_batch_transport,
    _provision_script,
    _status,
)
from test_sim_batch_async import _stderr_json
from test_sim_batch_capacity_exit import PROFILE_REFUSAL
from test_sim_batch_capacity_provenance import _on_clock
from test_sim_batch_launch_timeout import timed_out
from test_sim_decks import write_request
from test_sim_decks_batch_split import _request

_POOL_HEADER = "  pools that refused (this is diversification doing its job):"
_POOL_ROWS = f"""  attempt 1: 0 instance(s) — none
{_POOL_HEADER}
    InsufficientInstanceCapacity c7i.4xlarge/subnet-aaaaaaaa
    SpotInstanceCountLimitExceeded c7i.4xlarge/subnet-bbbbbbbb
  short by 1 — re-requesting in 5s
  attempt 2: 0 instance(s) — none
{_POOL_HEADER}
    InsufficientInstanceCapacity c7i.4xlarge/subnet-aaaaaaaa
    InsufficientInstanceCapacity m7i.4xlarge/subnet-aaaaaaaa
  unrelated output
    UnrelatedLine c7i.4xlarge/subnet-deadbeef
"""


@pytest.mark.parametrize(
    ("stderr", "status", "limit", "description"),
    [
        (_CAPACITY_REFUSAL, 1, "spot_pools", "no instance from the Spot pools"),
        (_VCPU_REFUSAL, 1, "shared_vcpu_budget", "shared vCPU budget"),
        (PROFILE_REFUSAL, 75, "profile_vcpu_slice", "profile vCPU slice"),
        (_CAP_REFUSAL, 75, "instance_cap", "fleet instance cap"),
        ("try again later", 75, "unidentified", "temporary refusal"),
    ],
)
def test_deck_launch_reports_profile_and_limit(
    tmp_path, monkeypatch, capsys, stderr, status, limit, description
):
    runner = _install_fake_batch_transport(monkeypatch, runner=_FakeRunner())
    request = _request(tmp_path, count=3)
    profile = "simlong" if limit == "profile_vcpu_slice" else "sim"
    if profile == "simlong":
        (tmp_path / "batch-fleet.env").write_text(
            "BATCH_SIMLONG_MAX_JOB_SECONDS=7200\n"
        )
        request["batch"]["image_profile"] = profile
    runner.queue("launch", fake_completed(stderr=stderr, returncode=status))
    path = write_request(tmp_path, request)

    assert main(["sim", str(path), "--wait-for-capacity", "0", "--format", "json"]) == 1
    error = _stderr_json(capsys)["error"]
    assert error["code"] == (
        "batch_concurrency_cap" if limit == "instance_cap" else "batch_no_capacity"
    )
    assert stderr in error["message"] and description in error["message"]
    assert f"image profile {profile}" in error["message"]
    assert error["image_profile"] == profile and error["limit"] == limit
    assert error["pool_error_counts"] == {}
    if limit == "spot_pools":
        assert "no per-pool error codes were printed" in error["message"]


def test_wait_reports_only_final_launch_pool_evidence(tmp_path, monkeypatch, capsys):
    runner = _install_fake_batch_transport(monkeypatch, runner=_FakeRunner())
    _on_clock(monkeypatch, _FakeClock())
    runner.queue(
        "launch",
        fake_completed(
            f"{_POOL_HEADER}\n    FirstCallOnly c7i.4xlarge/subnet-aaaa",
            returncode=1,
            stderr=_CAPACITY_REFUSAL,
        ),
    )
    warning = "WARNING: stale image for profile=sim"
    runner.queue(
        "launch",
        fake_completed(
            _POOL_ROWS, returncode=1, stderr=f"{warning}\n{_CAPACITY_REFUSAL}"
        ),
    )
    path = write_request(tmp_path, _request(tmp_path, count=3))

    assert main(["sim", str(path), "--wait-for-capacity", "5", "--format", "json"]) == 1
    error = _stderr_json(capsys)["error"]
    assert error["code"] == "batch_no_capacity"
    assert error["image_profile"] == "sim" and error["limit"] == "spot_pools"
    assert error["pool_error_counts"] == {
        "InsufficientInstanceCapacity": 2,
        "SpotInstanceCountLimitExceeded": 1,
    }
    message = error["message"]
    assert warning in message and _CAPACITY_REFUSAL in message
    assert "capacity wait budget of 5s exhausted after 2 launch attempt(s)" in message
    assert (
        "InsufficientInstanceCapacity=2" in message
        and "SpotInstanceCountLimitExceeded=1" in message
    )
    assert "subnet-" not in message and "FirstCallOnly" not in message


def test_batch_set_member_keeps_refusal_fields(tmp_path, monkeypatch, capsys):
    runner = _install_fake_batch_transport(monkeypatch, runner=_FakeRunner())
    runner.queue("launch", fake_completed(stderr=_CAP_REFUSAL, returncode=75))
    path = write_request(tmp_path, _request(tmp_path, count=3))
    assert main(["sim", "--batch-set", str(path), "--format", "json"]) == 1
    (member,) = json.loads(capsys.readouterr().out)["requests"]
    assert member["error"]["code"] == "batch_concurrency_cap"
    assert member["error"]["image_profile"] == "sim"
    assert member["error"]["limit"] == "instance_cap"
    assert member["error"]["pool_error_counts"] == {}


_CAPACITY_CASES = pytest.mark.parametrize(
    ("refusal", "code", "limit"),
    [
        (_CAPACITY_REFUSAL, "batch_no_capacity", "spot_pools"),
        (_CAP_REFUSAL, "batch_concurrency_cap", "instance_cap"),
    ],
    ids=["spot", "instance-cap"],
)


@pytest.mark.parametrize("case", CASES)
@pytest.mark.parametrize(
    ("prefix", "reported_prefix"),
    [
        ("nightly/jobs", "nightly/jobs"),
        (f"{FAKE_BUCKET}/archive-{FAKE_BUCKET}/jobs", "<bucket>/archive-<bucket>/jobs"),
    ],
    ids=["plain-prefix", "bucket-in-prefix"],
)
@_CAPACITY_CASES
@pytest.mark.parametrize(
    ("wait", "region", "attempts"),
    [(5, "us-west-2", 2), (0, None, 1)],
    ids=["retry", "no-wait"],
)
def test_submit_only_refusal_identifies_the_staged_job(
    tmp_path,
    monkeypatch,
    capsys,
    case,
    prefix,
    reported_prefix,
    refusal,
    code,
    limit,
    wait,
    region,
    attempts,
):
    bucket = FakeBucket()
    monkeypatch.setattr(sb, "_run_subprocess", bucket)
    _on_clock(monkeypatch, _FakeClock())
    script = _provision_script(
        tmp_path,
        fleet_env=(
            f"BATCH_JOB_BUCKET={FAKE_BUCKET}\nBATCH_JOBS_PREFIX={prefix}\n"
            f"BATCH_REGION={region or ''}\n"
        ),
    )
    monkeypatch.setenv(sb.PROVISION_SCRIPT_ENV, str(script))
    monkeypatch.delenv(sb.BUCKET_ENV, raising=False)
    monkeypatch.delenv(sb.REGION_ENV, raising=False)
    path = case(tmp_path, batch={})
    bucket.launches = [
        fake_completed(_POOL_ROWS, returncode=75, stderr=f"{FAKE_BUCKET}: {refusal}")
    ] * attempts
    report = tmp_path / "refusal.json"
    out = tmp_path / "artifacts"
    submit = ["sim", str(path), "--submit-only", "--wait-for-capacity", str(wait)]
    assert (
        main([*submit, "--format", "json", "--report-out", str(report), "-o", str(out)])
        == 1
    )

    captured = capsys.readouterr()
    assert captured.out == ""
    start = captured.err.index("{")
    document = captured.err[start:]
    assert report.read_text() == document
    assert FAKE_BUCKET not in document
    error = json.loads(document)["error"]
    job_id = error["job_id"]
    assert "launched_job_ids" not in error
    assert isinstance(job_id, str)
    assert error["jobs_prefix"] == reported_prefix and error["region"] == region
    assert error["code"] == code and error["limit"] == limit
    assert error["image_profile"] == "sim"
    assert error["pool_error_counts"] == (
        {"InsufficientInstanceCapacity": 2, "SpotInstanceCountLimitExceeded": 1}
        if limit == "spot_pools"
        else {}
    )
    assert f"batch job {job_id} left submitted" in captured.err[:start]
    assert list(bucket.jobs) == [job_id]
    job_uri = f"s3://{FAKE_BUCKET}/{prefix}/{job_id}"
    (upload,) = bucket.argvs_matching("cp", "/job.json", "--only-show-errors")
    assert f"{job_uri}/job.json" in upload
    launches = bucket.argvs_matching("launch", "--apply")
    assert [argv[argv.index("--job") + 1] for argv in launches] == [job_id] * attempts
    assert all(argv[1] not in {"cancel", "cancel-queued"} for argv in bucket.calls)
    receipt_path = out / sb.BATCH_RECEIPT_FILENAME
    if case is deck_case:
        receipt = json.loads(receipt_path.read_text())
        assert receipt["job_id"] == job_id
        assert receipt["launch_state"] == "submitted"
        assert receipt["launch_refusal"] == {"code": code, "withdrawn": False}
        assert not receipt.get("launch_outcome_unknown")
    else:
        assert not receipt_path.exists()

    path.unlink()
    shutil.rmtree(out)
    assert main(["sim", "--job-status", job_id, "--format", "json"]) == 0
    status = json.loads(capsys.readouterr().out)
    assert status["state"] == "pending" and status["job_uri"] == job_uri
    assert main(["sim", "--cancel", job_id, "--format", "json"]) == 0
    assert json.loads(capsys.readouterr().out)["state"] == "cancelled"
    (cancel,) = bucket.argvs_matching("cancel", "--apply")
    assert cancel[2] == job_id


@pytest.mark.parametrize("explicit", [False, True], ids=["implicit", "report-out"])
def test_deck_submit_retry_replaces_refusal_with_new_job(
    tmp_path, monkeypatch, capsys, explicit
):
    bucket = FakeBucket()
    _install_fake_batch_transport(monkeypatch, runner=bucket)
    bucket.launches = [no_capacity()]
    path = deck_case(tmp_path)
    out = tmp_path / "out"
    args = ["sim", str(path), "--backend", "batch", "--submit-only", "-o", str(out)]
    args += ["--wait-for-capacity", "0", "--format", "json"]
    implicit_report = out / "report.json"
    report = implicit_report
    if explicit:
        out.mkdir()
        implicit_report.write_text('{"status": "pass"}\n')
        report = tmp_path / "submission.json"
        args += ["--report-out", str(report)]

    assert main(args) == 1
    error = _stderr_json(capsys)["error"]
    assert error["code"] == "batch_no_capacity"
    assert json.loads(report.read_text())["error"] == error
    receipt = out / sb.BATCH_RECEIPT_FILENAME
    assert json.loads(receipt.read_text())["job_id"] == error["job_id"]

    assert main(args) == 0
    stdout = capsys.readouterr().out
    submitted = json.loads(stdout)
    assert submitted["status"] == "submitted"
    assert submitted["job_id"] == json.loads(receipt.read_text())["job_id"]
    assert submitted["job_id"] != error["job_id"]
    launches = bucket.argvs_matching("launch", "--apply")
    assert [argv[argv.index("--job") + 1] for argv in launches] == [
        error["job_id"],
        submitted["job_id"],
    ]
    saved = report.read_text()
    if explicit:
        assert saved == stdout
        assert implicit_report.read_text() == '{"status": "pass"}\n'
    else:
        assert submitted["bucket"] not in saved
        assert json.loads(saved) == {
            "schema_version": submitted["schema_version"],
            "status": "submitted",
            "job_id": submitted["job_id"],
        }


@pytest.mark.parametrize("case", CASES)
def test_refusal_during_upload_omits_the_minted_job(
    tmp_path, monkeypatch, capsys, case
):
    bucket = FakeBucket()
    _install_fake_batch_transport(monkeypatch, runner=bucket)

    def refuse_upload():
        raise sb.BatchError("upload refused", code=sb.BATCH_NO_CAPACITY_CODE)

    bucket.on_upload = refuse_upload
    path = case(tmp_path)
    out = tmp_path / "out"
    submit = ["sim", str(path), "--submit-only", "-o", str(out), "--format", "json"]
    assert main(submit) == 1
    error = _stderr_json(capsys)["error"]
    assert error["code"] == sb.BATCH_NO_CAPACITY_CODE
    assert {"job_id", "jobs_prefix", "region"}.isdisjoint(error)
    (record,) = records(out)
    assert record["job_id"] and not bucket.jobs
    assert bucket.argvs_matching("launch", "--apply") == []
    assert not (out / sb.BATCH_RECEIPT_FILENAME).exists()


@pytest.mark.parametrize("timeout", [False, True], ids=["launched", "unknown"])
def test_deck_receipt_after_a_paid_retry(tmp_path, monkeypatch, capsys, timeout):
    runner = _install_fake_batch_transport(monkeypatch, runner=_FakeRunner())
    _on_clock(monkeypatch, _FakeClock())
    runner.queue("--apply", fake_completed(stderr=_CAPACITY_REFUSAL, returncode=75))
    if timeout:
        runner.queue("--apply", timed_out())
    request = _request(tmp_path, count=1)
    path = write_request(tmp_path, request)
    out = tmp_path / "out"
    args = ["sim", str(path), "-o", str(out), "--format", "json"]

    rc = main([*args, "--submit-only", "--wait-for-capacity", "5"])
    receipt = json.loads((out / sb.BATCH_RECEIPT_FILENAME).read_text())
    job = receipt["job_id"]
    assert [argv[3] for argv in runner.argvs_matching("--apply")] == [job, job]
    assert "launch_refusal" not in receipt
    if timeout:
        assert rc == 1
        error = _stderr_json(capsys)["error"]
        assert (error["code"], error["job_id"]) == ("batch_launch_unknown", job)
        assert receipt["launch_state"] == "launching"
        assert receipt["launch_outcome_unknown"] is True
    else:
        assert rc == 0 and json.loads(capsys.readouterr().out)["job_id"] == job
        assert receipt["launched_at"] and receipt["state"] is None
        runner.queue("/inputs/request.json -", fake_completed(json.dumps(request)))
        runner.queue("/status.json -", fake_completed(_status("done", job_id=job)))
        runner.outputs = {
            "report.json": json.dumps(
                {
                    "mode": "decks",
                    "status": "pass",
                    "units": [{"id": "d0", "status": "pass"}],
                }
            )
        }
        assert main([*args, "--attach", job]) == 0
        attached = json.loads(capsys.readouterr().out)
        assert attached["environment"]["remote"]["job_id"] == job


@pytest.mark.parametrize("submit_only", [False, True])
def test_report_only_refusal_counts_rows_without_pool_identity(
    tmp_path, monkeypatch, capsys, submit_only
):
    runner = _install_fake_batch_transport(monkeypatch, runner=_FakeRunner())
    rows = f"{_POOL_HEADER}\n    Capacity.Aggregate ?/?\n    Capacity.Aggregate ?/?"
    runner.queue("launch", fake_completed(rows, returncode=1, stderr=_CAPACITY_REFUSAL))
    path = write_request(tmp_path, _request(tmp_path, count=3, max_launch_attempts=1))
    out = tmp_path / "out"
    args = ["sim", str(path), "-o", str(out), "--format", "json"]
    assert main([*args, "--submit-only"] if submit_only else args) == 1
    error = _stderr_json(capsys)["error"]
    assert error["pool_error_counts"] == {"Capacity.Aggregate": 2}
    assert "launch report failed" in error["message"]
    assert len(runner.argvs_matching("launch")) == 1
    assert runner.argvs_matching("--apply") == []
    if submit_only:
        receipt = json.loads((out / sb.BATCH_RECEIPT_FILENAME).read_text())
        assert receipt["job_id"] == error["job_id"]
        assert receipt["launch_refusal"] == {"code": error["code"], "withdrawn": False}
        assert receipt["launch_state"] == "submitted"


@_CAPACITY_CASES
def test_split_submit_reports_pool_counts_for_the_shard_supplying_the_code(
    tmp_path, monkeypatch, capsys, refusal, code, limit
):
    runner = _install_fake_batch_transport(monkeypatch, runner=_FakeRunner())
    for _ in range(2):
        runner.queue("launch", fake_completed(_POOL_ROWS, returncode=1, stderr=refusal))
    path = write_request(tmp_path, _request(tmp_path, count=2, max_units_per_job=1))

    assert main(["sim", str(path), "--submit-only", "--format", "json"]) == 1
    error = _stderr_json(capsys)["error"]
    assert "shard 0" in error["message"] and "shard 1" in error["message"]
    assert error["code"] == code
    assert "launched_job_ids" not in error
    assert error["image_profile"] == "sim" and error["limit"] == limit
    assert error["pool_error_counts"] == (
        {"InsufficientInstanceCapacity": 2, "SpotInstanceCountLimitExceeded": 1}
        if limit == "spot_pools"
        else {}
    )


@pytest.mark.parametrize("written", ["out/report.json", "r.json"])
def test_shared_vcpu_refusal_saves_the_envelope_the_cli_emits(
    tmp_path, monkeypatch, capsys, written
):
    """Issue #11288: the refused run's file is the JSON document on stderr,
    refusal fields included, and the streams and exit are as they were."""
    runner = _install_fake_batch_transport(monkeypatch, runner=_FakeRunner())
    runner.queue("launch", fake_completed(stderr=_VCPU_REFUSAL, returncode=1))
    path = write_request(tmp_path, _request(tmp_path, count=3))
    options = (
        ["-o", str(tmp_path / "out")]
        if written.endswith("report.json")
        else ["--report-out", str(tmp_path / "r.json")]
    )

    argv = ["sim", str(path), "--wait-for-capacity", "0", "--format", "json"]
    assert main([*argv, *options]) == 1
    document = capsys.readouterr().err
    document = document[document.index("{") :]
    saved = (tmp_path / written).read_text()
    assert saved == document
    error = json.loads(saved)["error"]
    assert error["command"] == "sim"
    assert error["code"] == "batch_no_capacity"
    assert error["image_profile"] == "sim" and error["limit"] == "shared_vcpu_budget"
    assert error["pool_error_counts"] == {}
    assert _VCPU_REFUSAL in error["message"]
