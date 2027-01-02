"""A batch-set worker can finish after its launch budget expires (#12638)."""

import json
import threading
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace

import jsonschema
import pytest

from klayout_tools import sim_set, sim_set_member, sim_set_runtime
from klayout_tools.cli import main
from klayout_tools.sim_batch_observer import current_job_observer
from test_sim_batch import _fake_report, _write_set
from test_sim_batch_set_forwarding import _patch_set_run
from test_sim_set_interrupted_retry import _interrupted, _report
from test_sim_set_shard_grace import _FakeClock, _scheduler
from test_sim_set_stall_retry import SET_SCHEMA_PATH, _fast_scan, _shards

#: Evidence that the stalled job may have an instance, before its first poll.
_LAUNCHES = {
    "confirmed": lambda observer: observer.on_launched("late", True),
    "acknowledged": lambda observer: observer.on_launched("late", False),
    "unknown": lambda observer: observer.on_launch_error(
        "late", "batch_launch_unknown"
    ),
}


def _after_stall(observer, outcome, ready, release):
    if outcome in _LAUNCHES:
        _LAUNCHES[outcome](observer)
        ready.set()
        assert release.wait(10)
        raise KeyboardInterrupt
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
    if outcome == "reclaimed":
        observer.on_state("late", "interrupted")
        return _interrupted("late")
    observer.on_state("late", "done")
    return _fake_report(status=outcome, job_id="late")


def _late_member(tmp_path, monkeypatch, capsys, outcome, *flags):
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
    late_runs = []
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
            if outcome not in {"running", "pass", *_LAUNCHES}:
                worker.join(10)
                assert not worker.is_alive()
            return _fake_report(job_id="sibling")
        late_runs.append(kwargs)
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
                "--format", "text", *flags,
            ]
        )  # fmt: skip
        frozen = manifest.read_bytes()
    finally:
        release.set()
        if worker is not None:
            worker.join(10)
    assert abandoned.is_set() and not worker.is_alive()
    assert len(late_runs) == 1  # a closed member starts no further attempt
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


@pytest.mark.parametrize("launch", _LAUNCHES)
def test_job_launched_after_the_stall_gets_no_cancel_advice(
    tmp_path, monkeypatch, capsys, launch
):
    """Before the first poll the state is still ``pending``, but a manual
    cancel could terminate the instance."""
    _, entry, row, text = _late_member(tmp_path, monkeypatch, capsys, launch)
    assert entry["error"]["code"] == row["error_code"] == "not_launched"
    assert entry["report"] is None and entry["exit_code"] == 4
    assert Path(entry["expected_report"]) == tmp_path / "out/req0/report.json"
    assert _shards(entry) == {"late": "pending"}
    assert "--job-status late" in text
    assert "--cancel" not in text and "still pending" not in text


def _stall_first_member(tmp_path, monkeypatch, members):
    """Drive one occupied slot through abandonment without a wall-clock wait."""
    clock = _FakeClock()
    monkeypatch.setattr(sim_set_runtime, "time", SimpleNamespace(monotonic=clock))
    scheduler = _scheduler(tmp_path, clock, members=members)
    tracker = scheduler.trackers[0]
    with scheduler.cond:
        assert scheduler._next_index() == 0
        tracker.on_job("late")
        clock.now += 11
        scheduler._scan_stalled()
    assert scheduler.abandoned == {0}
    return scheduler, tracker, clock


def test_confirmed_job_finishes_as_the_set_reads_its_final_state(tmp_path, monkeypatch):
    """A terminal update just after the snapshot must not erase the evidence
    that was already present when the shard was still pending."""
    scheduler, tracker, _ = _stall_first_member(tmp_path, monkeypatch, 1)
    tracker.on_launched("late", True)
    lock = tracker._lock

    @contextmanager
    def finish_after_first_read():
        with lock:
            yield
        tracker._lock = lock
        tracker.on_state("late", "done")

    tracker._lock = finish_after_first_read()
    scheduler._finalize_stalls()
    (entry,) = scheduler.results
    assert tracker.summary(None)[0]["last_state"] == "done"
    assert _shards(entry) == {"late": "pending"}
    message = entry["error"]["message"]
    assert "confirmed an allocation" in message and "--job-status late" in message
    assert "still pending" not in message and "--cancel" not in message


@pytest.mark.parametrize("launch", [*_LAUNCHES, "at_exit"])
def test_one_held_slot_uses_the_same_launch_evidence_for_every_member(
    tmp_path, monkeypatch, launch
):
    """An uncertain launch still holds the only slot. The grace window limits
    the wait for that slot, even when the fleet never reports another state."""
    scheduler, tracker, clock = _stall_first_member(tmp_path, monkeypatch, 3)
    observer = tracker.observer("request", tracker.on_job, 0, 10)
    if launch != "at_exit":
        _LAUNCHES[launch](observer)
    with scheduler.cond:
        clock.now += 9
        scheduler._scan_stalled()
        assert scheduler.pending == [1, 2]
        clock.now += 2
        scheduler._scan_stalled()
    assert scheduler.started == {0} and scheduler.pending == []
    assert tracker.held_job() == "late"
    if launch == "at_exit":
        # The acknowledgement can also land after the admission decision.
        observer.on_launched("late", False)
    scheduler._finalize_stalls()
    for index, entry in enumerate(scheduler.results):
        assert entry["job_ids"] == (["late"] if index == 0 else [])
        assert entry["error"]["code"] == "not_launched"
        message = entry["error"]["message"]
        assert "--job-status late" in message
        assert "--cancel" not in message and "still pending" not in message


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


@pytest.mark.parametrize("retries", ["0", "1"])
def test_reclaimed_job_of_a_closed_member_keeps_its_report(
    tmp_path, monkeypatch, capsys, retries
):
    """The closed member may not resume, so the report it already collected is
    its result, as without ``--retry-interrupted``."""
    envelope, entry, row, text = _late_member(
        tmp_path, monkeypatch, capsys, "reclaimed", "--retry-interrupted", retries
    )
    assert entry["status"] == "error" and entry["exit_code"] == 4
    assert entry["error"] is None and "interrupted_retries" not in entry
    assert json.loads(Path(entry["report"]).read_text()) == _interrupted("late")
    assert _shards(entry) == {"late": "interrupted"}
    assert envelope["refused"] == 1 and envelope["refused_codes"] == []
    assert "error_code" not in row
    assert "not_launched" not in text and "closed before" not in text


def _run_member(path, tmp_path, run, tracker, **kwargs):
    return sim_set._run_one(
        0, path, str(tmp_path / "out"), run, {}, tracker=tracker, **kwargs
    )


def test_member_closed_during_the_resume_backoff_keeps_its_report(tmp_path):
    """A pending sibling shard can stall while the reclaimed one backs off."""
    (path,) = _write_set(tmp_path, 1)
    tracker = sim_set_runtime._ShardTracker()
    runs = []

    def run(path, **kwargs):
        runs.append(kwargs)
        return _interrupted("late")

    entry = _run_member(
        path, tmp_path, run, tracker,
        retry_interrupted=2, sleep=lambda _: tracker.close(),
    )  # fmt: skip
    assert len(runs) == 1 and "interrupted_retries" not in entry
    assert entry["error"] is None and entry["exit_code"] == 4
    assert json.loads(Path(entry["report"]).read_text()) == _interrupted("late")


def test_attempt_refused_by_a_closed_member_is_not_launched(tmp_path):
    (path,) = _write_set(tmp_path, 1)
    tracker = sim_set_runtime._ShardTracker()
    tracker.close()
    entry = _run_member(path, tmp_path, pytest.fail, tracker)
    assert entry["error"]["code"] == "not_launched" and entry["exit_code"] == 4


@pytest.mark.parametrize("raised", [True, False], ids=["raised", "reported"])
def test_member_closed_before_the_withdrawal_cancels_nothing(
    tmp_path, monkeypatch, raised
):
    """The set closes the member after the last retry check. No cancel was
    attempted, so ``batch_cancel_failed`` must not replace the refusal, and a
    report the worker already holds is kept."""
    (path,) = _write_set(tmp_path, 1)
    tracker = sim_set_runtime._ShardTracker()
    refresh = tracker.refresh_allocations
    refused = _report("batch_no_capacity", "late")

    def close_then_refresh():
        tracker.close()
        return refresh()

    def run(path, **kwargs):
        current_job_observer().on_job("late")
        if raised:
            raise sim_set.SimError("fleet is full", code="batch_no_capacity")
        return refused

    monkeypatch.setattr(tracker, "refresh_allocations", close_then_refresh)
    monkeypatch.setattr(
        sim_set_member, "_withdrawal_probe", lambda *_: lambda _job: "pending"
    )
    entry = _run_member(
        path, tmp_path, run, tracker,
        capacity_retries=1, sleep=pytest.fail, cancel=pytest.fail,
    )  # fmt: skip
    assert entry["exit_code"] == 4 and "capacity_retries" not in entry
    assert _shards(entry) == {"late": "pending"}
    if raised:
        assert entry["error"]["code"] == "not_launched" and entry["report"] is None
    else:
        assert entry["error"] is None
        assert entry["refused_codes"] == ["batch_no_capacity"]
        assert json.loads(Path(entry["report"]).read_text()) == refused
