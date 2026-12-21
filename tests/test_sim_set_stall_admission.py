"""A pending batch-set job can be replaced only after withdrawal (#9993)."""

from __future__ import annotations

import json
import threading
from pathlib import Path

import pytest

from helpers.subprocess_fakes import fake_completed
from klayout_tools import sim_batch as sb
from klayout_tools import sim_set, sim_set_runtime
from klayout_tools.sim_batch_observer import current_job_observer
from test_sim_batch import (
    _CAPACITY_REFUSAL,
    _batch_request,
    _install_fake_batch_transport,
    _write_body,
    _write_request,
    _write_set,
)
from test_sim_set_stall_retry import _fleet_job_store, _shards, queued_probe  # noqa: F401
from test_sim_set_withdrawal import _NoStatusFleet


@pytest.mark.parametrize(
    "poll_interval_s, status_read",
    [(None, None), (1800, None), (None, fake_completed('{"state": "pending"}'))],
)
def test_stall_stops_poll_before_grace_expires(
    tmp_path, monkeypatch, poll_interval_s, status_read
):
    now = 0.0
    scanned = threading.Event()

    def clock():
        return now

    class ClockedTracker(sim_set_runtime._ShardTracker):
        def __init__(self, *, inventory):
            super().__init__(clock, inventory=inventory)

        def scan_stall(self, *args):
            result = super().scan_stall(*args)
            scanned.set()
            return result

    def advance_poll(seconds):
        nonlocal now
        now += seconds
        scanned.clear()
        assert scanned.wait(5)

    monkeypatch.setattr(sim_set_runtime, "_ShardTracker", ClockedTracker)
    monkeypatch.setattr(sim_set, "SET_POLL_INTERVAL_S", 0.005)
    monkeypatch.setattr(
        sb.poll_status,
        "__kwdefaults__",
        {**sb.poll_status.__kwdefaults__, "monotonic": clock},
    )
    runner = _NoStatusFleet(status_read)
    _install_fake_batch_transport(monkeypatch, runner=runner)
    monkeypatch.setattr(
        sb._run_batch_job,
        "__kwdefaults__",
        {**sb._run_batch_job.__kwdefaults__, "sleep": advance_poll},
    )
    _write_body(tmp_path)
    request = _batch_request(tmp_path)
    if poll_interval_s is None:
        del request["batch"]["poll_interval_s"]
    else:
        request["batch"]["poll_interval_s"] = poll_interval_s
    path = _write_request(tmp_path, request)
    _fleet_job_store(tmp_path)

    report = sim_set.run_sim_set(
        [str(path)],
        outdir=str(tmp_path / "out"),
        capacity_wait_s=600,
        capacity_retries=1,
        sleep=lambda _: None,
    )

    (entry,) = report["requests"]
    assert entry["error"] is None and entry["capacity_retries"] == 1
    first, second = runner.argvs_matching("launch", "--apply")
    (cancel,) = runner.argvs_matching("cancel")
    assert cancel[1:4] == ["cancel-queued", first[3], "--apply"]
    assert _shards(entry) == {first[3]: "cancelled", second[3]: "done"}
    assert (
        runner.calls.index(first)
        < runner.calls.index(cancel)
        < runner.calls.index(second)
    )
    assert 600 < now < 600 + sim_set_runtime.STALL_RETRY_GRACE_S


@pytest.mark.parametrize("budget_s", [0.2, None])
def test_refused_withdrawal_keeps_pending_job_slot(tmp_path, monkeypatch, budget_s):
    monkeypatch.setattr(sim_set, "SET_POLL_INTERVAL_S", 0.01)
    runner = _NoStatusFleet()
    runner.queue("cancel", fake_completed(returncode=1, stderr="Nothing to cancel"))
    if budget_s is None:
        runner.queue(
            "launch --job", fake_completed(returncode=75, stderr=_CAPACITY_REFUSAL)
        )
    _install_fake_batch_transport(monkeypatch, runner=runner)
    paths = _write_set(tmp_path, 2)
    _fleet_job_store(tmp_path)
    request = _batch_request(tmp_path)
    request["batch"].update(poll_timeout_s=0.5, poll_interval_s=0.02)
    for path in paths:
        Path(path).write_text(json.dumps(request))

    report = sim_set.run_sim_set(
        paths,
        outdir=str(tmp_path / "out"),
        max_in_flight=1,
        capacity_wait_s=budget_s,
        capacity_retries=1,
        sleep=lambda _: None,
    )

    first, second = report["requests"]
    assert (
        first["status"] == "error" and "could not withdraw" in first["error"]["message"]
    )
    (launch,) = runner.argvs_matching("launch", "--apply")
    (cancel,) = runner.argvs_matching("cancel")
    stuck = launch[3]
    assert cancel[1:4] == ["cancel-queued", stuck, "--apply"]
    assert first["job_ids"] == [stuck] and _shards(first) == {stuck: "pending"}
    assert "capacity_retries" not in first
    assert second["job_ids"] == [] and second["error"]["code"] == "not_launched"
    assert stuck in second["error"]["message"]


@pytest.mark.usefixtures("queued_probe")
def test_an_exhausted_capacity_refusal_holds_the_slot(tmp_path):
    attempts = []
    cancelled = []

    def run(path, **kwargs):
        attempts.append(path)
        current_job_observer().on_job(f"job-{len(attempts)}")
        raise sim_set.SimError("full", code="batch_no_capacity")

    paths = _write_set(tmp_path, 2)
    result = sim_set.run_sim_set(
        paths,
        outdir=str(tmp_path / "out"),
        max_in_flight=1,
        capacity_retries=1,
        run=run,
        sleep=lambda _: None,
        cancel=lambda _, job: cancelled.append(job),
    )
    first, second = result["requests"]
    assert attempts == [paths[0], paths[0]] and cancelled == ["job-1"]
    assert first["capacity_retries"] == 1 and first["job_ids"] == ["job-2"]
    assert second["error"]["code"] == "not_launched" and second["job_ids"] == []


def test_timeout_between_scheduler_scans_honors_the_elapsed_launch_budget(
    tmp_path, monkeypatch
):
    # The poll clock advances beyond both deadlines before another scan can run.
    now = 0.0
    scanned = threading.Event()
    scan_times = []

    def clock():
        return now

    class ClockedTracker(sim_set_runtime._ShardTracker):
        def __init__(self, *, inventory):
            super().__init__(clock, inventory=inventory)

        def scan_stall(self, *args):
            if scanned.is_set() or self.pending_job() is None:
                return None
            result = super().scan_stall(*args)
            scan_times.append(now)
            scanned.set()
            return result

    def advance_poll(seconds):
        nonlocal now
        assert scanned.wait(5)
        now += seconds

    monkeypatch.setattr(sim_set_runtime, "_ShardTracker", ClockedTracker)
    monkeypatch.setattr(sim_set, "SET_POLL_INTERVAL_S", 0.01)
    monkeypatch.setattr(
        sb.poll_status,
        "__kwdefaults__",
        {**sb.poll_status.__kwdefaults__, "monotonic": clock},
    )
    runner = _NoStatusFleet(fake_completed('{"state":"pending"}'))
    _install_fake_batch_transport(monkeypatch, runner=runner)
    monkeypatch.setattr(
        sb._run_batch_job,
        "__kwdefaults__",
        {**sb._run_batch_job.__kwdefaults__, "sleep": advance_poll},
    )
    paths = _write_set(tmp_path, 2)
    request = _batch_request(tmp_path)
    request["batch"].update(poll_timeout_s=0.82, poll_interval_s=0.82)
    for path in paths:
        Path(path).write_text(json.dumps(request))
    _fleet_job_store(tmp_path)
    result = sim_set.run_sim_set(
        paths,
        outdir=str(tmp_path / "out"),
        capacity_wait_s=0.8,
        capacity_retries=1,
        max_in_flight=1,
        sleep=lambda _: None,
    )
    first, second = result["requests"]
    assert scan_times and scan_times[0] < 0.8 < now
    launches = runner.argvs_matching("launch", "--apply")
    (cancel,) = runner.argvs_matching("cancel")
    stuck = launches[0][3]
    assert cancel[2] == stuck
    assert len(launches) == 3
    assert runner.calls.index(cancel) < runner.calls.index(launches[1])
    assert first["capacity_retries"] == 1
    assert _shards(first) == {stuck: "cancelled", launches[1][3]: "done"}
    assert second["job_ids"] == [launches[2][3]]
