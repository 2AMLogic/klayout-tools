"""A batch-set worker can finish after its launch budget expires (#12638)."""

import json
import threading
from pathlib import Path

import jsonschema
import pytest

from klayout_tools import sim_set, sim_set_runtime
from klayout_tools.cli import main
from klayout_tools.sim_batch_observer import current_job_observer
from test_sim_batch import _fake_report, _write_set
from test_sim_batch_set_forwarding import _patch_set_run
from test_sim_set_shard_grace import _FakeClock
from test_sim_set_stall_retry import SET_SCHEMA_PATH, _fast_scan, _shards


def _after_stall(observer, outcome, ready, release):
    if outcome == "closed":
        ready.set()
        observer.admit_dispatch()
        pytest.fail("the abandoned member admitted another dispatch")
    observer.on_state("late", "running")
    if outcome != "pass":
        ready.set()
    if outcome == "running":
        assert release.wait(10)
        raise KeyboardInterrupt
    if outcome == "interrupted":
        raise KeyboardInterrupt
    if outcome == "error":
        observer.on_state("late", "failed")
        raise sim_set.SimError("job failed", code="batch_job_failed")
    observer.on_state("late", "done")
    return _fake_report(status=outcome, job_id="late")


def _late_member(tmp_path, monkeypatch, capsys, outcome):
    """Hold the sibling open until the late worker exits or is deliberately
    blocked in collection. Only advance the job clock after submission."""
    paths = _write_set(tmp_path, 2)
    out = tmp_path / "out"
    manifest = out / sim_set.MANIFEST_FILENAME
    report = tmp_path / "set.json"
    clock = _FakeClock()
    abandoned = threading.Event()
    ready = threading.Event()
    release = threading.Event()
    worker = None
    finish = sim_set_runtime._MemberScheduler._finish

    def finish_records(tracker):
        # The report can be ready even if the worker is still writing
        # allocation records and has not yet reacquired the scheduler lock.
        if threading.current_thread() is worker and outcome == "pass":
            ready.set()
            assert release.wait(10)
        original_finish_records(tracker)

    def observe_finish(scheduler, index, code, message):
        finish(scheduler, index, code, message)
        if index == 0 and code == sim_set.NOT_LAUNCHED_CODE:
            abandoned.set()

    def run(path, **kwargs):
        nonlocal worker
        if path == paths[1]:
            assert ready.wait(10)
            if outcome not in {"running", "pass"}:
                worker.join(10)
                assert not worker.is_alive()
            return _fake_report(job_id="sibling")
        worker = threading.current_thread()
        observer = current_job_observer()
        observer.on_job("late")
        observer.on_state("late", "pending")
        clock.now += 601
        assert abandoned.wait(10)
        return _after_stall(observer, outcome, ready, release)

    tracker = sim_set_runtime._ShardTracker
    original_finish_records = tracker.finish_allocation_records
    monkeypatch.setattr(tracker, "finish_allocation_records", finish_records)
    _fast_scan(monkeypatch, clock)
    monkeypatch.setattr(sim_set_runtime._MemberScheduler, "_finish", observe_finish)
    _patch_set_run(monkeypatch, run)
    try:
        code = main(
            [
                "sim", "--batch-set", *paths, "-o", str(out),
                "--wait-for-capacity", "600", "--report-out", str(report),
                "--format", "text",
            ]
        )  # fmt: skip
        frozen = manifest.read_bytes()
    finally:
        release.set()
        if worker is not None:
            worker.join(10)
    assert abandoned.is_set() and not worker.is_alive()
    assert manifest.read_bytes() == frozen
    envelope = json.loads(report.read_text())
    jsonschema.validate(envelope, json.loads(SET_SCHEMA_PATH.read_text()))
    first, sibling = envelope["requests"]
    assert sibling["status"] == "pass", sibling
    row = json.loads(frozen)["requests"][0]
    assert row["job_ids"] == first["job_ids"] == ["late"]
    assert row["job_id"] == first["job_id"] == "late"
    assert row["status"] == first["status"] == envelope["status"]
    assert code == first["exit_code"]
    text = capsys.readouterr().out
    assert f"{paths[0]}  [{first['status']}]  job=late" in text
    assert f"refused: {envelope['refused']}" in text
    return envelope, first, row, text


@pytest.mark.parametrize(("status", "code"), [("pass", 0), ("fail", 3)])
def test_late_report_replaces_stall(tmp_path, monkeypatch, capsys, status, code):
    envelope, entry, row, text = _late_member(tmp_path, monkeypatch, capsys, status)
    assert entry["status"] == status and entry["exit_code"] == code
    assert entry["error"] is None and "expected_report" not in entry
    assert _shards(entry) == {"late": "done"}
    assert json.loads(Path(entry["report"]).read_text()) == _fake_report(status, "late")
    assert envelope["refused"] == 0 and envelope["refused_codes"] == []
    assert "error_code" not in row
    assert "shard late: done" in text and "not_launched" not in text


def test_late_error_replaces_stall(tmp_path, monkeypatch, capsys):
    envelope, entry, row, text = _late_member(tmp_path, monkeypatch, capsys, "error")
    assert entry["error"]["code"] == "batch_job_failed"
    assert entry["exit_code"] == 1 and entry["report"] is None
    assert _shards(entry) == {"late": "failed"}
    assert envelope["refused"] == 1 and envelope["refused_codes"] == [
        "batch_job_failed"
    ]
    assert row["error_code"] == "batch_job_failed"
    assert "batch_job_failed: job failed" in text and "not_launched" not in text


def test_uncollected_member_keeps_latest_state_at_set_exit(
    tmp_path, monkeypatch, capsys
):
    envelope, entry, row, text = _late_member(tmp_path, monkeypatch, capsys, "running")
    assert entry["error"]["code"] == row["error_code"] == "not_launched"
    assert entry["report"] is None and entry["exit_code"] == 4
    assert Path(entry["expected_report"]) == tmp_path / "out/req0/report.json"
    assert _shards(entry) == {"late": "running"}
    assert envelope["refused"] == 1 and envelope["refused_codes"] == ["not_launched"]
    assert "running" in entry["error"]["message"]
    assert (
        "--job-status late" in text and "pending" not in text and "--cancel" not in text
    )


def test_dispatch_stopped_by_the_stall_keeps_the_refusal(tmp_path, monkeypatch, capsys):
    _, entry, row, text = _late_member(tmp_path, monkeypatch, capsys, "closed")
    assert entry["error"]["code"] == row["error_code"] == "not_launched"
    assert entry["report"] is None and entry["exit_code"] == 4
    assert _shards(entry) == {"late": "pending"}
    assert Path(entry["expected_report"]) == tmp_path / "out/req0/report.json"
    assert "--job-status late" in text and "--cancel late" in text


def test_worker_interrupt_before_snapshot_replaces_stall(tmp_path, monkeypatch, capsys):
    _, entry, row, text = _late_member(tmp_path, monkeypatch, capsys, "interrupted")
    assert entry["error"]["code"] == row["error_code"] == "set_interrupted"
    assert "KeyboardInterrupt" in text and "not_launched" not in text
