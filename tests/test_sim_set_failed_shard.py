"""Batch-set shard failures whose status file cannot be read (#9649), and the
error a pinned member reports when its job was refused (#11029)."""

import json
import subprocess
import threading
import time
from collections import Counter
from pathlib import Path

import pytest

from helpers.subprocess_fakes import fake_completed
from klayout_tools import sim_batch, sim_set, sim_set_runtime
from klayout_tools.sim_batch_contract import DEFAULT_POLL_INTERVAL_S
from test_sim_batch import (
    _batch_request,
    _config,
    _envelope,
    _FakeRunner,
    _install_fake_batch_transport,
    _SbTime,
    _status,
    _write_body,
    _write_request,
    job_id_of,
)
from test_sim_set_shard_grace import _FakeClock, _scheduler

_CAUSE = "pinned simulator unavailable: request requires ngspice 47"


class _SetClock:
    def __init__(self, shards: int) -> None:
        self._lock = threading.Lock()
        self.now = 0.0
        self._first_sleep = threading.Barrier(shards, timeout=10.0)
        self._slept_threads: set[int] = set()

    def monotonic(self) -> float:
        with self._lock:
            return self.now

    def sleep(self, seconds: float) -> None:
        tid = threading.get_ident()
        first = False
        with self._lock:
            if tid not in self._slept_threads:
                self._slept_threads.add(tid)
                first = True
        if first:
            self._first_sleep.wait()
        with self._lock:
            self.now += seconds

    def install(self, monkeypatch) -> None:
        clock = self
        tracker_cls = sim_set_runtime._ShardTracker
        poll_status = sim_batch.poll_status

        class _Tracker(tracker_cls):
            def __init__(self, *, inventory) -> None:
                super().__init__(clock=clock.monotonic, inventory=inventory)

        def _poll_status(*args, **kwargs):
            kwargs.setdefault("monotonic", clock.monotonic)
            return poll_status(*args, **kwargs)

        fleet_time = _SbTime(self)
        fleet_time.sleep = lambda seconds: None
        monkeypatch.setattr(sim_set_runtime, "_ShardTracker", _Tracker)
        monkeypatch.setattr(sim_batch, "time", fleet_time)
        monkeypatch.setattr(sim_batch, "_abortable_sleep", lambda abort: self.sleep)
        monkeypatch.setattr(sim_batch, "poll_status", _poll_status)


class _MissingShardStatus(_FakeRunner):
    # Use the same wall clock as the set scheduler for these short-budget runs.
    sleep = staticmethod(time.sleep)

    def __init__(self, member_dir: Path, evidence: str) -> None:
        super().__init__()
        self.member_dir = member_dir
        self.evidence = evidence
        self.output_reads = Counter()
        self.status_reads = Counter()
        self._lock = threading.Lock()

    def __call__(self, argv, timeout_s):
        if argv[-1] == "-" and argv[-2].endswith("/status.json"):
            job_id = job_id_of(argv[-2])
            with self._lock:
                self.status_reads[job_id] += 1
            if self.evidence == "receipt":
                receipt_path = self.member_dir / f"batch-receipt-{job_id}.json"
                receipt = json.loads(receipt_path.read_text())
                receipt["state"] = "failed"
                receipt_path.write_text(json.dumps(receipt))
            if self.evidence == "stderr.log":
                return fake_completed("{")  # status file exists but is unreadable
            return fake_completed("", returncode=1)
        if "get-object" in argv:
            key = argv[argv.index("--key") + 1]
            with self._lock:
                self.output_reads[key] += 1
                reads = self.output_reads[key]
            if reads == 1 or not key.endswith(f"/outputs/{self.evidence}"):
                return fake_completed("", returncode=1)
            error = _envelope(_CAUSE, code="engine_version_unmet")
            if self.evidence == "stderr.log":
                error = f"runner preflight output\n{error}\n"
            Path(argv[-1]).write_text(error)
            return fake_completed()
        return super().__call__(argv, timeout_s)


@pytest.mark.parametrize("evidence", ["receipt", "report.json", "stderr.log"])
def test_batch_set_surfaces_failed_shards_without_status(
    tmp_path, monkeypatch, evidence
):
    out = tmp_path / "out"
    clock = _SetClock(shards=2)
    clock.install(monkeypatch)
    runner = _MissingShardStatus(out / "request", evidence)
    _install_fake_batch_transport(monkeypatch, runner=runner)
    monkeypatch.setattr(sim_set, "SET_POLL_INTERVAL_S", 0.01)
    _write_body(tmp_path)
    request = _batch_request(tmp_path, engine_version="47")
    request["corners"] = {"temperature_c": [25, 27]}
    request["batch"].update(poll_interval_s=0.02, poll_timeout_s=3.0)
    path = _write_request(tmp_path, request)

    envelope = sim_set.run_sim_set(
        [str(path)], outdir=str(out), max_units_per_job=1, capacity_wait_s=1.0
    )

    (entry,) = envelope["requests"]
    # Issue #11029: a recovered runner envelope naming the pin keeps
    # `engine_version_unmet`. A job known failed from its receipt alone
    # recovered no envelope, so nothing says the pin was refused: that is
    # `engine_version_unreported`, with the job's failure carried.
    expected = (
        "engine_version_unreported" if evidence == "receipt" else "engine_version_unmet"
    )
    assert entry["error"]["code"] == expected
    assert "requires ngspice 47" in entry["error"]["message"]
    assert "finished 'failed'" in entry["error"]["message"]
    assert len(entry["shards"]) == 2
    assert {shard["last_state"] for shard in entry["shards"]} == {"failed"}
    if evidence == "receipt":
        assert clock.monotonic() == 0.0
        assert not any("/outputs/" in key for key in runner.output_reads)
        assert all(
            runner.status_reads[shard["job_id"]] == 1 for shard in entry["shards"]
        )
    else:
        assert 0.5 <= clock.monotonic() < 1.0
        assert all(
            runner.output_reads[f"jobs/{shard['job_id']}/outputs/{evidence}"] == 2
            for shard in entry["shards"]
        )
        assert all(
            shard["error"] == {"code": "engine_version_unmet", "message": _CAUSE}
            for shard in entry["shards"]
        )
        assert all(_CAUSE in line for line in sim_set.shard_text_lines(entry))


@pytest.mark.parametrize("pin_refusal", [None, "job-first", "job-second"])
def test_pinned_member_prioritizes_a_recovered_pin_refusal_on_either_shard(
    tmp_path, monkeypatch, pin_refusal
):
    out = tmp_path / "out"
    runner = _FakeRunner()
    runner.default = fake_completed(_status("failed", exit_code="87"))
    monkeypatch.setattr(
        sim_batch, "new_job_id", iter(["job-first", "job-second"]).__next__
    )
    if pin_refusal:
        runner.outputs_by_job[pin_refusal] = {
            "report.json": _envelope(_CAUSE, code="engine_version_unmet")
        }
    _install_fake_batch_transport(monkeypatch, runner=runner)
    monkeypatch.setattr(sim_set, "SET_POLL_INTERVAL_S", 0.01)
    _write_body(tmp_path)
    request = _batch_request(tmp_path, engine_version="47")
    request["corners"] = {"temperature_c": [25, 27]}
    request["batch"].update(poll_interval_s=0.02, poll_timeout_s=3.0)
    path = _write_request(tmp_path, request)

    # No `capacity_wait_s`: a set also uses it as the wall-clock launch budget
    # (#5324). A shard still unlaunched past it, with its sibling failed, closes
    # the member `batch_job_failed` before any report is collected.
    envelope = sim_set.run_sim_set([str(path)], outdir=str(out), max_units_per_job=1)

    (entry,) = envelope["requests"]
    assert entry["status"] == "error"
    assert {shard["last_state"] for shard in entry["shards"]} == {"failed"}
    message = entry["error"]["message"]
    if pin_refusal:
        assert entry["error"]["code"] == "engine_version_unmet"
        assert f"batch job {pin_refusal} finished 'failed'" in message
        assert _CAUSE in message and message.endswith(
            "(runner_code: engine_version_unmet)"
        )
    else:
        assert entry["error"]["code"] == "engine_version_unreported"
        assert (
            "batch job job-first finished 'failed' without a usable report" in message
        )
        assert "[exit 87 is the runner preflight reject" in message
        assert "runner_code" not in message
    assert "job command exited 87" in message


def test_absent_status_and_outputs_keep_scheduler_and_worker_timeouts(
    tmp_path, monkeypatch
):
    member_dir = tmp_path / "out" / "request"
    runner = _MissingShardStatus(member_dir, "no-error-output")
    _install_fake_batch_transport(monkeypatch, runner=runner)
    monkeypatch.setattr(sim_set, "SET_POLL_INTERVAL_S", 0.01)
    _write_body(tmp_path)
    request = _batch_request(tmp_path)
    request["batch"].update(poll_interval_s=0.02, poll_timeout_s=0.8)
    path = _write_request(tmp_path, request)

    # The set returns when it abandons the member. Wait for the actual worker
    # to finish before reading its receipt or releasing the fake transport.
    finished = threading.Event()

    def run(*args, **kwargs):
        try:
            return sim_set.run_sim(*args, **kwargs)
        finally:
            finished.set()

    result = sim_set.run_sim_set(
        [str(path)], outdir=str(member_dir.parent), capacity_wait_s=0.2, run=run
    )
    assert finished.wait(5)
    (entry,) = result["requests"]
    assert entry["error"]["code"] == sim_set.NOT_LAUNCHED_CODE
    assert entry["shards"][0]["last_state"] == "pending"
    receipt = json.loads((member_dir / "batch-receipt.json").read_text())
    assert receipt["poll_timed_out"] and receipt["last_state"] is None


@pytest.mark.parametrize(
    ("poll_interval", "expected_probes"), [(DEFAULT_POLL_INTERVAL_S, 5), (0.0, 1)]
)
def test_unreadable_status_limits_remote_reads_per_job(
    tmp_path, poll_interval, expected_probes
):
    runner = _FakeRunner()
    runner.default = fake_completed("", returncode=1)
    config = _config(tmp_path, poll_interval_s=poll_interval, poll_timeout_s=1200)
    clock = _FakeClock()

    def sleep(seconds):
        clock.now += seconds

    for job in ("job-a", "job-b"):
        status_key = f"/{job}/status.json"
        report_key = f"{job}/outputs/report.json"
        stderr_key = f"{job}/outputs/stderr.log"
        runner.queue(report_key, subprocess.TimeoutExpired("aws", 5))
        runner.queue(status_key, fake_completed(_status("running")))
        for index in range(20):
            runner.queue(
                status_key,
                fake_completed("{") if index % 2 else fake_completed("", returncode=1),
            )
        runner.queue(status_key, fake_completed(_status("done")))
        result = sim_batch.poll_status(
            config,
            job,
            runner=runner,
            sleep=sleep,
            monotonic=clock,
            failed_receipt_path=str(tmp_path / f"{job}.json"),
        )
        assert result["state"] == "done"
        status_reads = runner.argvs_matching(status_key)
        assert len(status_reads) == 22
        report_reads = runner.argvs_matching("s3api get-object", report_key)
        stderr_reads = runner.argvs_matching("s3api get-object", stderr_key)
        assert len(report_reads) == len(stderr_reads) == expected_probes
        # The first unreadable status starts a probe, even after a readable poll.
        job_calls = runner.argvs_matching(f"/{job}/")
        assert job_calls[:3] == [*status_reads[:2], report_reads[0]]


def test_matching_failed_receipt_ends_cooldown_without_remote_reads(tmp_path):
    receipt = tmp_path / "batch-receipt.json"
    runner = _FakeRunner()
    runner.default = fake_completed("", returncode=1)
    job_ids = iter(["other-job", "job-queued"])

    def publish_receipt(_seconds):
        receipt.write_text(json.dumps({"job_id": next(job_ids), "state": "failed"}))

    status = sim_batch.poll_status(
        _config(tmp_path),
        "job-queued",
        runner=runner,
        sleep=publish_receipt,
        monotonic=_FakeClock(),
        failed_receipt_path=str(receipt),
    )
    assert status == {"state": "failed"}
    assert len(runner.argvs_matching("/status.json")) == 3
    assert len(runner.argvs_matching("s3api get-object", "/outputs/")) == 2


@pytest.mark.parametrize("with_cause", [True, False])
def test_member_with_failed_and_stalled_shards_keeps_failure(tmp_path, with_cause):
    clock = _FakeClock()
    scheduler = _scheduler(tmp_path, clock, members=1)
    tracker = scheduler.trackers[0]
    tracker.on_job("job-queued")
    tracker.on_state("job-failed", "failed")
    if with_cause:
        tracker.on_failure(
            "job-failed", {"code": "engine_version_unmet", "message": _CAUSE}
        )
    clock.now += 11

    with scheduler.cond:
        assert scheduler._next_index() == 0
        scheduler._scan_stalled()

    (entry,) = scheduler.results
    expected_code = "engine_version_unmet" if with_cause else "batch_job_failed"
    assert entry["error"]["code"] == expected_code
    assert "job-failed" in entry["error"]["message"]
    if with_cause:
        assert _CAUSE in entry["error"]["message"]
    assert {shard["job_id"]: shard["last_state"] for shard in entry["shards"]} == {
        "job-queued": "pending",
        "job-failed": "failed",
    }
    assert tracker.pending_job() == "job-queued"
