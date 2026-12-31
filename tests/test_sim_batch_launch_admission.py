"""What stops a late paid launch, and what a failed or timed-out one may claim
(issue #12243)."""

import json
import os
import subprocess
import threading
import time
from types import SimpleNamespace

import pytest

from helpers import batch_launch_harness as harness
from helpers.batch_launch_harness import GRACE_S, _run
from helpers.subprocess_fakes import fake_completed
from klayout_tools import sim_batch as sb
from klayout_tools import sim_batch_launch_bounds as launch_bounds
from klayout_tools import sim_batch_launch_process as launch_process
from klayout_tools import sim_batch_launch_record, sim_batch_submit_dispatch
from klayout_tools import sim_batch_launch_supervisor as supervisor
from klayout_tools.cli import main
from test_sim_batch import (
    _batch_request,
    _FakeClock,
    _FakeRunner,
    _install_fake_batch_transport,
    _status,
    _write_body,
    _write_request,
)
from test_sim_batch_async import _stderr_json
from test_sim_batch_capacity_retry import _fleet as corner_fleet
from test_sim_batch_launch_recovery import _corner_request
from test_sim_batch_launch_timeout import timed_out
from test_sim_batch_launch_unknown_resume import _shards, _two_shard_resume

fleet, lifeline = harness.fleet, harness.lifeline  # its fixtures

_posix = pytest.mark.skipif(os.name != "posix", reason="process groups")


def _bounds(budget_s):
    config = SimpleNamespace(capacity_wait_s=budget_s, launch_timeout_s=30.0)
    return launch_bounds.LaunchBounds(config, "job-1", time.monotonic)


@_posix
def test_supervisor_starts_nothing_past_the_deadline(fleet, lifeline):
    late = time.monotonic()
    status = supervisor.supervise(lifeline[0], GRACE_S, fleet.argv(), late)
    assert status == "not-started"
    assert fleet.launches() == []


@_posix
def test_a_client_delayed_around_the_spawn_sends_no_late_launch(fleet, monkeypatch):
    popen = subprocess.Popen

    def delayed(*args, **kwargs):
        time.sleep(1.0)  # past the deadline the client has already checked
        child = popen(*args, **kwargs)
        time.sleep(0.5)  # the supervisor admits before the lifeline can cut
        return child

    monkeypatch.setattr(launch_process.subprocess, "Popen", delayed)
    with pytest.raises(launch_bounds.BatchLaunchBudgetExpired):
        with _bounds(0.8).watching("launch attempt 1", 30.0, paid=True) as limit_s:
            _run(fleet, "ok", timeout_s=limit_s)
    assert fleet.launches() == []


@_posix
def test_a_launcher_refused_admission_in_time_is_a_budget_expiry(fleet, monkeypatch):
    monkeypatch.setattr(launch_bounds, "admit_by", lambda: time.monotonic())
    with pytest.raises(launch_bounds.BatchLaunchBudgetExpired):
        with _bounds(600.0).watching("launch attempt 1", 30.0, paid=True) as limit_s:
            _run(fleet, "ok", timeout_s=limit_s)
    assert fleet.launches() == []


@_posix
@pytest.mark.parametrize("stream", [1, 2])
def test_unreadable_paid_output_cannot_cause_a_second_launch(
    tmp_path, monkeypatch, capsys, stream
):
    path, fleet = _corner_request(tmp_path, monkeypatch)
    script = tmp_path / "batch-fleet-provision.sh"
    paid = tmp_path / "paid"
    script.write_text(
        f'#!/bin/sh\necho "$3" >> "{paid}"\nprintf \'private\\377\' >&{stream}\n'
    )
    monkeypatch.setattr(sim_batch_launch_record, "_ATTACH_UNSTARTED_GRACE_S", 0)
    reads = []

    def runner(argv, timeout_s):
        if "--apply" in argv:
            return launch_process.run(argv, timeout_s, None)
        if argv[1:3] == ["status", "--json"] or argv[-2].endswith("/status.json"):
            reads.append(timeout_s)
        return fleet(argv, timeout_s)

    monkeypatch.setattr(sb, "_run_subprocess", runner)
    out = tmp_path / "out"
    args = [
        "sim",
        str(path),
        "-o",
        str(out),
        "--format",
        "json",
        "--wait-for-capacity",
        "60",
    ]
    assert main([*args, "--submit-only"]) == 1
    error = _stderr_json(capsys)["error"]
    assert error["code"] == "batch_launch_unknown"
    assert "private" not in error["message"]
    assert len(reads) == 2 and max(reads) <= 55
    receipt_path = out / sb.BATCH_RECEIPT_FILENAME
    receipt = json.loads(receipt_path.read_text())
    assert receipt["launch_outcome_unknown"] is True
    assert "launch_ended_at" not in receipt
    assert main([*args, "--resume"]) == 1
    assert _stderr_json(capsys)["error"]["job_id"] == receipt["job_id"]
    assert paid.read_text().splitlines() == [receipt["job_id"]]
    assert json.loads(receipt_path.read_text()) == receipt


def test_resume_keeps_pending_shards_unconfirmed(tmp_path, monkeypatch, capsys):
    args, fleet, manifest = _two_shard_resume(tmp_path, monkeypatch)
    monkeypatch.setattr(sim_batch_submit_dispatch, "dispatch_width", lambda: 2)
    both = threading.Barrier(2)
    fleet.on_launch = lambda job: both.wait(timeout=10)
    fleet.launch_outcomes = [timed_out(), timed_out()]
    assert main([*args, "--submit-only"]) == 1
    capsys.readouterr()
    before = _shards(manifest)
    assert all(row["launch_outcome_unknown"] is True for row in before)
    jobs = [row["job_id"] for row in before]
    fleet.status_reads = [fake_completed('{"state":"pending"}')] * 20
    assert main([*args, "--resume"]) == 4
    capsys.readouterr()
    rows = _shards(manifest)
    assert [row["job_id"] for row in rows] == jobs
    for row in rows:
        assert row["state"] == "launching"
        assert row["launch_outcome_unknown"] is True
        assert row["launched_at"] is None
    assert len(fleet.argvs_matching("--apply")) == 2


_UNCONFIRMED = (
    "error: cannot confirm this launch's vCPU reservation under "
    "_records/_admission/inflight/ (S3 error, access denial or throttling) — "
    "refusing to launch under BATCH_MAX_VCPU=64 (batch-fleet.md §vCPU budget)"
)


@pytest.mark.parametrize(
    ("stderr", "longest_read_s"),
    [(_UNCONFIRMED, None), ("create-fleet failed", 10.0)],
    ids=["refused-reservation", "other-failure"],
)
def test_a_failed_shard_launch_opens_no_long_status_read(
    tmp_path, monkeypatch, stderr, longest_read_s
):
    clock = _FakeClock()
    failed, reads = [], []

    def setup(runner):
        def run(argv, timeout_s):
            if argv[1:2] == ["launch"] and "--apply" in argv and not failed:
                failed.append(argv[argv.index("--job") + 1])
                clock.now = 59.0
                return fake_completed(returncode=1, stderr=stderr)
            if failed and argv[-1] == "-" and f"{failed[0]}/status.json" in argv[-2]:
                reads.append(timeout_s)
                clock.now += timeout_s
                raise subprocess.TimeoutExpired(argv, timeout_s)
            return runner(argv, timeout_s)

        monkeypatch.setattr(sb, "_run_subprocess", run)

    _, _, (corners, _, _) = corner_fleet(
        tmp_path,
        monkeypatch,
        hosts=2,
        max_concurrent=1,
        wait_s=60,
        clock=clock,
        setup=setup,
    )

    assert any(c.get("diagnostics") for c in corners)
    if longest_read_s is None:
        assert reads == []
        assert "not launched" in json.dumps(corners)
    else:
        assert reads and max(reads) <= longest_read_s


@pytest.mark.parametrize(
    "record", [_status("pending"), "{}", _status("cancelled"), _status("new-state")]
)
def test_a_status_that_shows_no_launch_leaves_it_unknown(
    tmp_path, monkeypatch, capsys, record
):
    path, fleet = _corner_request(tmp_path, monkeypatch)
    outdir = tmp_path / "out"
    fleet.launch_outcomes = [timed_out()]
    fleet.status_reads = [fake_completed(record)]

    args = ["sim", str(path), "-o", str(outdir), "--format", "json"]
    assert main([*args, "--submit-only"]) == 1

    error = _stderr_json(capsys)["error"]
    assert error["code"] == "batch_launch_unknown"
    receipt = json.loads((outdir / sb.BATCH_RECEIPT_FILENAME).read_text())
    assert receipt["job_id"] == error["job_id"]
    assert receipt["launch_outcome_unknown"] is True
    monkeypatch.setattr(sim_batch_launch_record, "_ATTACH_UNSTARTED_GRACE_S", 0)
    fleet.status_reads = [fake_completed(record), fake_completed(_status("cancelled"))]
    assert main([*args, "--resume"]) == 1
    resumed = _stderr_json(capsys)["error"]
    assert (resumed["code"], resumed["job_id"]) == (
        "batch_launch_unknown",
        receipt["job_id"],
    )
    assert len(fleet.argvs_matching("--apply")) == 1


@pytest.mark.parametrize("state", ["running", "interrupted", "done", "failed"])
def test_a_status_of_a_launched_job_confirms_the_launch(
    tmp_path, monkeypatch, capsys, state
):
    path, fleet = _corner_request(tmp_path, monkeypatch)
    fleet.launch_outcomes = [timed_out()]
    fleet.status_reads = [fake_completed(_status(state))]

    args = ["sim", str(path), "-o", str(tmp_path / "out"), "--format", "json"]
    assert main([*args, "--submit-only"]) == 0

    assert json.loads(capsys.readouterr().out)["status"] == "submitted"


@pytest.mark.parametrize(
    "report",
    [
        {"corners": [None]},
        {"corners": 1},
        {"corners": [{"terminal_voltage": None}]},
        {"coverage": {"nothing_checked_reasons": 1}},
    ],
)
def test_a_malformed_report_keeps_the_job_status(tmp_path, monkeypatch, capsys, report):
    _write_body(tmp_path)
    runner = _install_fake_batch_transport(monkeypatch, runner=_FakeRunner())
    failed = json.dumps({"state": "failed", "exit_code": "3"})
    runner.queue("status.json", fake_completed(failed))
    runner.queue("outputs/report.json", fake_completed(json.dumps(report)))
    path = _write_request(tmp_path, _batch_request(tmp_path))

    assert main(["sim", str(path), "--job-status", "job-a", "--format", "json"]) == 0

    out = capsys.readouterr()
    payload = json.loads(out.out)
    assert payload["state"] == "failed" and payload["exit_code"] == "3"
    assert "exit_reason" not in payload
    assert "unexpected shape" in out.err
