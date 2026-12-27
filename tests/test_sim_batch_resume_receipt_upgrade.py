"""Paid launches and uploads when a raised-host resume cannot verify a receipt."""

from __future__ import annotations

import json
from collections import Counter

import pytest

from helpers.subprocess_fakes import (
    INPUTS_UPLOAD_ARGV,
    fake_completed,
    inputs_upload_of,
    job_id_of,
)
from klayout_tools import sim, sim_batch_receipt, sim_batch_resume_receipt
from klayout_tools import sim_batch as sb
from klayout_tools.sim_batch_history import _utc
from test_sim_batch import _CAP_REFUSAL, _launches
from test_sim_batch_resume_receipt_fleet import (
    _abandoned_first_run,
    _codes,
    _edited,
    _receipt_fleet_fixture,
)

pytestmark = pytest.mark.usefixtures("bare_name_ngspice_resolution")


@pytest.mark.parametrize(
    ("state", "operation", "response", "diagnostic"),
    [
        (
            "running",
            "head-object",
            fake_completed("", 255, "An error occurred (SlowDown)"),
            "SlowDown",
        ),
        ("running", "/status.json -", fake_completed("{}"), "unknown state"),
        (
            "done",
            "/outputs/",
            fake_completed("", 255, "An error occurred (SlowDown)"),
            "SlowDown",
        ),
    ],
    ids=["throttled-job-lookup", "missing-status-state", "throttled-collection"],
)
def test_inconclusive_reattach_preserves_the_job(
    tmp_path, monkeypatch, state, operation, response, diagnostic
):
    fixture = _receipt_fleet_fixture(tmp_path, monkeypatch)
    job = _abandoned_first_run(fixture)
    path = fixture.artifacts / sb.BATCH_RECEIPT_FILENAME
    original = path.read_bytes()
    if state == "done":
        fixture.states[job] = state
    uploads = fixture.runner.argvs_matching(INPUTS_UPLOAD_ARGV)
    for _ in range(2):
        fixture.runner.queue(operation, response)
        with pytest.raises(sim.SimError, match=job) as error:
            fixture.run(resume=True, hosts=2)
        assert diagnostic in str(error.value)
        assert fixture.runner.argvs_matching(INPUTS_UPLOAD_ARGV) == uploads
        assert [argv[3] for argv in _launches(fixture.runner)] == [job]
        assert path.read_bytes() == original
        assert not (fixture.artifacts / sb.BATCH_SHARDS_FILENAME).exists()

    fixture.states[job] = "done"
    report = fixture.run(resume=True, hosts=2)
    assert all(c["status"] == "pass" for c in report["corners"])
    assert len(_launches(fixture.runner)) == 1


def test_resume_retries_a_capacity_refused_replacement_under_its_submitted_id(
    tmp_path, monkeypatch, capsys
):
    fixture = _receipt_fleet_fixture(tmp_path, monkeypatch)
    fixture.request["batch"]["capacity_retries"] = 1
    fixture.rewrite(fixture.request)
    recorded = _abandoned_first_run(fixture)
    fixture.gone.add(recorded)
    fixture.fleet.default_state = "done"
    fixture.runner.queue(
        "launch --job", fake_completed(returncode=1, stderr=_CAP_REFUSAL)
    )
    transport = sb._run_subprocess
    pending: set[str] = set()

    def launch_aware_transport(argv, timeout_s):
        joined = " ".join(argv)
        if joined.endswith("status.json -") and job_id_of(joined) in pending:
            return fake_completed(returncode=1, stderr="NoSuchKey")
        result = transport(argv, timeout_s)
        if argv[1:3] == ["launch", "--job"] and "--apply" in argv:
            if result.returncode:
                pending.add(argv[3])
            else:
                pending.discard(argv[3])
        return result

    monkeypatch.setattr(sb, "_run_subprocess", launch_aware_transport)
    monkeypatch.setattr(sb, "_abortable_sleep", lambda abort: fixture.runner.sleep)

    resumed = fixture.run(resume=True, hosts=2)

    assert [c["corner_id"] for c in resumed["corners"]] == fixture.ids
    assert all(c["status"] == "pass" for c in resumed["corners"])
    remote = resumed["environment"]["remote"]
    shard_ids = [entry["job_id"] for entry in remote["fleet"]]
    attempts = Counter(argv[3] for argv in _launches(fixture.runner))
    assert attempts.pop(recorded) == 1
    assert set(attempts) == set(shard_ids)
    assert sorted(attempts.values()) == [1, 2]
    assert remote["capacity_retry_passes"] == {
        str(index): attempts[job_id] - 1 for index, job_id in enumerate(shard_ids)
    }
    submit_ids = [
        job_id_of(upload[1])
        for argv in fixture.runner.calls
        if (upload := inputs_upload_of(argv)) is not None
    ]
    assert Counter(submit_ids) == Counter([recorded, *shard_ids])
    assert remote["run"]["observed_launched_jobs"] == 3
    assert "capacity retry pass 1 of 1" in capsys.readouterr().err


def test_interrupted_grace_requires_a_fresh_status(tmp_path, monkeypatch):
    fixture = _receipt_fleet_fixture(tmp_path, monkeypatch)
    job = _abandoned_first_run(fixture)
    receipt = fixture.artifacts / sb.BATCH_RECEIPT_FILENAME
    original = receipt.read_bytes()
    transport = sb._run_subprocess
    reads = 0

    def interrupted_then_unreadable(argv, timeout_s):
        nonlocal reads
        if " ".join(argv).endswith(f"/{job}/status.json -"):
            reads += 1
            if reads == 1:
                return fake_completed('{"state": "interrupted"}')
            return fake_completed("", 255, "An error occurred (SlowDown)")
        return transport(argv, timeout_s)

    with monkeypatch.context() as patch:
        patch.setattr(sb, "_RESUME_INTERRUPTED_GRACE_S", 0.005)
        patch.setattr(sb, "_run_subprocess", interrupted_then_unreadable)
        report = fixture.run(resume=True, hosts=2)
    assert reads > 1
    assert _codes(report["corners"]) == {"batch_poll_timeout"}
    assert [argv[3] for argv in _launches(fixture.runner)] == [job]
    assert set(fixture.uploads) == {job}
    assert receipt.read_bytes() == original
    assert not (fixture.artifacts / sb.BATCH_SHARDS_FILENAME).exists()

    fixture.states[job] = "done"
    report = fixture.run(resume=True, hosts=2)
    assert all(c["status"] == "pass" for c in report["corners"])
    assert len(_launches(fixture.runner)) == 1


@pytest.mark.parametrize("contents", [None, "{", "[]"], ids=["denied", "json", "shape"])
def test_unreadable_receipt_blocks_replacement(tmp_path, monkeypatch, contents):
    fixture = _receipt_fleet_fixture(tmp_path, monkeypatch)
    job = _abandoned_first_run(fixture)
    receipt = fixture.artifacts / sb.BATCH_RECEIPT_FILENAME
    original = receipt.read_bytes()
    real_open = open

    def deny_receipt(path, *args, **kwargs):
        if path == str(receipt):
            raise PermissionError("permission denied")
        return real_open(path, *args, **kwargs)

    with monkeypatch.context() as patch:
        if contents is None:
            patch.setattr("builtins.open", deny_receipt)
        else:
            receipt.write_text(contents)
        with pytest.raises(sim.SimError, match=sb.BATCH_RECEIPT_FILENAME) as error:
            fixture.run(resume=True, hosts=2)
    assert str(receipt) in str(error.value)
    assert set(fixture.uploads) == {job}
    assert [argv[3] for argv in _launches(fixture.runner)] == [job]
    assert not (fixture.artifacts / sb.BATCH_SHARDS_FILENAME).exists()

    receipt.write_bytes(original)
    fixture.states[job] = "done"
    report = fixture.run(resume=True, hosts=2)
    assert all(c["status"] == "pass" for c in report["corners"])
    assert len(_launches(fixture.runner)) == 1


@pytest.mark.parametrize(
    "mixed", [True, False], ids=["throttled-report", "nested-file"]
)
def test_ambiguous_download_failure_preserves_a_terminal_job(
    tmp_path, monkeypatch, mixed
):
    fixture = _receipt_fleet_fixture(tmp_path, monkeypatch)
    job = _abandoned_first_run(fixture)
    fixture.states[job] = fixture.fleet.default_state = "done"
    receipt = fixture.artifacts / sb.BATCH_RECEIPT_FILENAME
    original = receipt.read_bytes()
    source = f"s3://{fixture.request['batch']['bucket']}/jobs/{job}/outputs"
    if mixed:
        stderr = (
            f"download failed: {source}/report.json to ../../report.json "
            "An error occurred (SlowDown) when calling the GetObject operation\n"
            f"download failed: {source}/worker.log to ../../worker.log "
            "An error occurred (NoSuchKey) when calling the GetObject operation"
        )
    else:
        stderr = (
            f"download failed: {source}/artifacts/outputs/report.json to artifact.json "
            "An error occurred (NoSuchKey) when calling the GetObject operation"
        )
    fixture.runner.queue(
        f"/{job}/outputs/",
        fake_completed("", 1, stderr),
    )

    with pytest.raises(
        sim.SimError, match=f"{job}.*{'SlowDown' if mixed else 'NoSuchKey'}"
    ):
        fixture.run(resume=True, hosts=2)
    assert set(fixture.uploads) == {job}
    assert [argv[3] for argv in _launches(fixture.runner)] == [job]
    assert receipt.read_bytes() == original
    assert not (fixture.artifacts / sb.BATCH_SHARDS_FILENAME).exists()

    report = fixture.run(resume=True, hosts=2)
    assert all(c["status"] == "pass" for c in report["corners"])
    assert len(_launches(fixture.runner)) == 1


@pytest.mark.parametrize(
    ("report", "options", "detail"),
    [
        ({}, {"ngspice_options": {"gminsteps": 0}}, "ngspice_options.gminsteps"),
        ({"environment": {"netlist_sha256": "0" * 64}}, {}, "netlist sha256"),
    ],
    ids=["stale-runner-echo", "netlist-mismatch"],
)
def test_runner_diagnosis_outranks_report_shape_and_blocks_replacement(
    tmp_path, monkeypatch, report, options, detail
):
    fixture = _receipt_fleet_fixture(tmp_path, monkeypatch)
    fixture.request.setdefault("options", {}).update(options)
    fixture.rewrite(fixture.request)
    job = _abandoned_first_run(fixture)
    fixture.states[job] = fixture.fleet.default_state = "done"
    receipt = fixture.artifacts / sb.BATCH_RECEIPT_FILENAME
    original = receipt.read_bytes()
    fixture.runner.outputs_by_job[job] = {"report.json": json.dumps(report)}

    with pytest.raises(sim.SimError, match=detail):
        fixture.run(resume=True, hosts=2)
    assert set(fixture.uploads) == {job}
    assert [argv[3] for argv in _launches(fixture.runner)] == [job]
    assert receipt.read_bytes() == original
    assert not (fixture.artifacts / sb.BATCH_SHARDS_FILENAME).exists()


@pytest.mark.parametrize(
    ("contents", "detail"),
    [
        (None, "NoSuchKey"),
        ('{"corners":', "not valid JSON"),
        ("[]", "not a JSON object"),
        ("{}", "unrecognized shape"),
    ],
    ids=["missing-object", "truncated", "non-object", "shape"],
)
def test_resume_replaces_an_unusable_terminal_report_once(
    tmp_path, monkeypatch, capsys, contents, detail
):
    fixture = _receipt_fleet_fixture(tmp_path, monkeypatch)
    job = _abandoned_first_run(fixture)
    fixture.states[job] = fixture.fleet.default_state = "done"
    if contents is None:
        bucket = fixture.request["batch"]["bucket"]
        fixture.runner.queue(
            f"/{job}/outputs/",
            fake_completed(
                "",
                1,
                f"download failed: s3://{bucket}/jobs/{job}/outputs/report.json "
                "to report.json "
                "An error occurred (NoSuchKey) when calling the GetObject operation",
            ),
        )
    else:
        fixture.runner.outputs_by_job[job] = {"report.json": contents}

    for attempt in range(2):
        report = fixture.run(resume=True, hosts=2)
        assert all(c["status"] == "pass" for c in report["corners"])
        launches = [argv[3] for argv in _launches(fixture.runner)]
        assert len(launches) == len(set(launches)) == 3
        assert sorted(
            unit for j in launches[1:] for unit in fixture.uploads[j]
        ) == sorted(fixture.ids)
        assert "_replaced_receipt_launch" not in report["environment"]["remote"]
        if attempt == 0:
            (notice,) = (
                line
                for line in capsys.readouterr().err.splitlines()
                if "cannot re-attach batch job" in line
            )
            assert job in notice and detail in notice
            assert "submitting the request again" in notice and "--attach" not in notice


def test_local_report_read_error_preserves_the_job(tmp_path, monkeypatch):
    fixture = _receipt_fleet_fixture(tmp_path, monkeypatch)
    job = _abandoned_first_run(fixture)
    fixture.states[job] = "done"
    outputs = fixture.runner.outputs_by_job[job]
    fixture.runner.outputs_by_job[job] = {"report.json/placeholder": ""}

    with pytest.raises(sim.SimError, match="could not read collected report"):
        fixture.run(resume=True, hosts=2)
    assert set(fixture.uploads) == {job}
    assert [argv[3] for argv in _launches(fixture.runner)] == [job]

    fixture.runner.outputs_by_job[job] = outputs
    report = fixture.run(resume=True, hosts=2)
    assert all(c["status"] == "pass" for c in report["corners"])
    assert len(_launches(fixture.runner)) == 1


def _legacy_run(tmp_path, monkeypatch, *, old_hosts=None):
    fixture = _receipt_fleet_fixture(tmp_path, monkeypatch)
    submitted = _edited(fixture.request, {"batch": {"max_units_per_job": 4}})
    if old_hosts is not None:
        submitted = _edited(submitted, {"remote": {"hosts": old_hosts}})
    fixture.rewrite(submitted)
    # The base writer stored only the exact request digest alongside the
    # ordered units, netlist and closure. Run the rest of submission normally.
    with monkeypatch.context() as patch:
        patch.setattr(
            sim_batch_resume_receipt,
            "request_digests",
            lambda req: {
                "request_sha256": sim_batch_receipt.receipt_request_sha256(req)
            },
        )
        job = _abandoned_first_run(fixture)
    path = fixture.artifacts / sb.BATCH_RECEIPT_FILENAME
    receipt = json.loads(path.read_text())
    assert receipt["request_sha256"] == sim_batch_receipt.receipt_request_sha256(
        submitted
    )
    assert "units_request_sha256" not in receipt
    return fixture, submitted, job, path


@pytest.mark.parametrize("old_hosts", [None, 1], ids=["implicit-host", "explicit-host"])
def test_legacy_receipt_keeps_unchanged_cap_when_hosts_are_raised(
    tmp_path, monkeypatch, old_hosts
):
    fixture, submitted, job, path = _legacy_run(
        tmp_path, monkeypatch, old_hosts=old_hosts
    )
    fixture.rewrite(_edited(submitted, {"remote": {"hosts": 2}}))
    uploads = fixture.runner.argvs_matching(INPUTS_UPLOAD_ARGV)
    report = fixture.run(resume=True)
    assert _codes(report["corners"]) == {"batch_poll_timeout"}
    remote = report["environment"]["remote"]
    assert remote["fleet"][0]["job_id"] == job
    assert remote["run"]["observed_launched_jobs"] == 1
    assert remote["run"]["first_launch"] == _utc(
        json.loads(path.read_text())["launched_at"]
    )
    assert fixture.runner.argvs_matching(INPUTS_UPLOAD_ARGV) == uploads
    assert [argv[3] for argv in _launches(fixture.runner)] == [job]


def test_ambiguous_legacy_cap_waits_until_the_recorded_job_finishes(
    tmp_path, monkeypatch
):
    fixture, submitted, job, path = _legacy_run(tmp_path, monkeypatch)
    fixture.rewrite(_edited(submitted, {"batch": {"max_units_per_job": 2}}))
    original = path.read_bytes()
    uploads = fixture.runner.argvs_matching(INPUTS_UPLOAD_ARGV)
    for unreadable in (False, True):
        if unreadable:
            fixture.unreadable.add(job)
        with pytest.raises(sim.SimError, match=job) as error:
            fixture.run(resume=True)
        assert error.value.code == sb.BATCH_SHARD_MANIFEST_CODE
        assert fixture.runner.argvs_matching(INPUTS_UPLOAD_ARGV) == uploads
        assert [argv[3] for argv in _launches(fixture.runner)] == [job]
        assert path.read_bytes() == original
        assert not (fixture.artifacts / sb.BATCH_SHARDS_FILENAME).exists()

    fixture.unreadable.clear()
    fixture.states[job] = fixture.fleet.default_state = "done"
    report = fixture.run(resume=True)
    assert all(c["status"] == "pass" for c in report["corners"])
    replacements = [argv[3] for argv in _launches(fixture.runner)[1:]]
    assert len(replacements) == 2
    assert sorted(unit for j in replacements for unit in fixture.uploads[j]) == sorted(
        fixture.ids
    )
