"""A bound on this process's launcher commands, apart from its running jobs
(issue #11975).

Each launch is a local shell process tree making many cloud CLI calls, so
``--batch-set`` members and shards must not start one apiece.
"""

from __future__ import annotations

import contextvars
import signal
import threading
import time
from concurrent.futures import ThreadPoolExecutor

import pytest

from helpers.subprocess_fakes import fake_completed
from klayout_tools import sim_batch as sb
from klayout_tools import (
    sim_batch_launch,
    sim_batch_launch_process,
    sim_batch_observer,
    sim_set,
)
from klayout_tools.sim_errors import SimError
from klayout_tools.sim_set_tracker import _ShardTracker
from test_sim_batch import (
    _batch_request,
    _config,
    _fake_report,
    _FakeClock,
    _status,
    _write_set,
)

ENV = sim_batch_launch.MAX_LAUNCHES_ENV
_LAUNCHED = "launched 1 instance(s) for job {job}\n"
_NO_CAPACITY = "error: no capacity in any of the 30 pools after 3 attempt(s)"


def _gate(monkeypatch, limit=None):
    gate = sim_batch_launch.LaunchGate(poll_s=0.01, limit=limit)
    monkeypatch.setattr(sim_batch_launch, "_launch_gate", gate)
    return gate


def _until(predicate) -> None:
    deadline = time.monotonic() + 10
    while not predicate():
        assert time.monotonic() < deadline, "condition never held"
        time.sleep(0.005)


class _Launcher:
    """Every launcher command, both forms: counts those in flight. ``block``
    keeps each one running until it is set."""

    def __init__(self, hold_s: float = 0.0, block=None) -> None:
        self.hold_s = hold_s
        self.block = block
        self.lock = threading.Lock()
        self.running = 0
        self.peak = 0
        self.commands: list[tuple[str, bool]] = []

    def __call__(self, argv, timeout_s):
        assert argv[1:3] == ["launch", "--job"], argv
        job = argv[3]
        paid = "--apply" in argv
        with self.lock:
            self.commands.append((job, paid))
            self.running += 1
            self.peak = max(self.peak, self.running)
        try:
            if self.block is not None:
                assert self.block.wait(10)
            time.sleep(self.hold_s)
            if paid:
                return fake_completed(_LAUNCHED.format(job=job))
            return fake_completed("launch attempts: 0 of 3\n")
        finally:
            with self.lock:
                self.running -= 1

    def jobs(self) -> list[str]:
        return [job for job, paid in self.commands if paid]


@pytest.mark.parametrize(("slots", "default"), [(2, 1), (3, 1), (4, 2), (8, 4)])
def test_the_default_limit_is_half_the_subprocess_slots(monkeypatch, slots, default):
    monkeypatch.setattr(sim_batch_launch, "SPAWN_SLOTS", slots)
    assert sim_batch_launch.launch_limit() == default
    monkeypatch.setenv(ENV, "  ")
    assert sim_batch_launch.launch_limit() == default


def test_a_host_never_has_more_than_eight_slots_nor_fewer_than_two():
    # So the default limit is at most 4 wherever this runs.
    assert 2 <= sim_batch_launch.SPAWN_SLOTS <= 8


@pytest.mark.parametrize(("raw", "limit"), [("1", 1), (" 6 ", 6), ("999", 7)])
def test_the_environment_overrides_it_and_leaves_a_slot(monkeypatch, raw, limit):
    monkeypatch.setattr(sim_batch_launch, "SPAWN_SLOTS", 8)
    monkeypatch.setenv(ENV, raw)
    assert sim_batch_launch.launch_limit() == limit


@pytest.mark.parametrize("raw", ["0", "-1", "1.5", "four"])
def test_a_malformed_override_fails_config_resolution(tmp_path, monkeypatch, raw):
    """Every batch verb resolves its config here, before it uploads."""
    monkeypatch.setenv(ENV, raw)
    with pytest.raises(SimError, match=f"{ENV} must be a positive integer"):
        sb.resolve_batch_config(
            _batch_request(tmp_path),
            corner_count=1,
            timeout_s=30.0,
            check_runner=False,
        )


def test_set_members_shards_share_one_limit(tmp_path, monkeypatch):
    """Four members of four shards each, all in flight: never more than the
    limit of launcher commands, the report-only form included."""
    _gate(monkeypatch, limit=2)
    launcher = _Launcher(hold_s=0.02)
    # Neither cap on running jobs has a say in it.
    config = _config(tmp_path, max_launch_attempts=3, max_concurrent_jobs=64)
    paths = _write_set(tmp_path, 4)

    def run(path, **kwargs):
        def launch(shard):
            job = f"job-{paths.index(path)}-{shard}"
            sim_batch_observer.current_job_observer().on_job(job)
            return sb.launch_job(config, job, runner=launcher)

        with ThreadPoolExecutor(max_workers=4) as pool:
            context = contextvars.copy_context()
            futures = [pool.submit(context.copy().run, launch, n) for n in range(4)]
            assert all(future.result().allocated for future in futures)
        return _fake_report()

    report = sim_set.run_sim_set(
        paths, outdir=str(tmp_path / "out"), run=run, max_in_flight=4
    )

    assert [entry.get("error") for entry in report["requests"]] == [None] * 4
    assert launcher.peak == 2
    assert len(launcher.commands) == 32 and len(set(launcher.jobs())) == 16


def test_a_launched_job_does_not_count_against_the_limit(tmp_path, monkeypatch):
    gate = _gate(monkeypatch, limit=1)
    launcher = _Launcher()
    config = _config(tmp_path)
    for job in ("job-a", "job-b", "job-c"):  # none is ever collected
        assert sb.launch_job(config, job, runner=launcher).allocated
        assert not gate.held
    assert launcher.jobs() == ["job-a", "job-b", "job-c"]


@pytest.mark.parametrize("slots", [2, 4])
def test_a_status_poll_completes_while_launchers_fill_the_limit(
    tmp_path, monkeypatch, slots
):
    """Through the default runner and its subprocess slots, with the largest
    override there is."""
    monkeypatch.setattr(sim_batch_launch, "SPAWN_SLOTS", slots)
    monkeypatch.setattr(sb, "_SPAWN_SEMAPHORE", threading.BoundedSemaphore(slots))
    monkeypatch.setenv(ENV, "999")
    _gate(monkeypatch)
    release = threading.Event()
    launcher = _Launcher(block=release)

    def spawn(argv, timeout_s, env):
        if argv[1:3] == ["launch", "--job"]:
            return launcher(argv, timeout_s)
        return fake_completed(_status("running", job_id="job-up"))

    monkeypatch.setattr(sim_batch_launch_process, "run", spawn)
    config = _config(tmp_path)
    with ThreadPoolExecutor(max_workers=slots + 3) as pool:
        launches = [
            pool.submit(sb.launch_job, config, f"job-{n}") for n in range(slots + 2)
        ]
        try:
            _until(lambda: launcher.running == slots - 1)
            poll = pool.submit(sb._read_status, config, "job-up", sb._run_subprocess)
            assert poll.result(timeout=10)["state"] == "running"
            assert launcher.running == slots - 1
        finally:
            release.set()
        assert all(launch.result(timeout=10).allocated for launch in launches)
    assert launcher.peak == slots - 1


def test_queued_commands_run_in_arrival_order():
    """A later command, such as another job's retry, never overtakes."""
    gate = sim_batch_launch.LaunchGate(poll_s=0.01, limit=1)
    release = threading.Event()
    order: list[int] = []

    def command(number, queued):
        with gate.hold(on_queue=lambda waiting: waiting and queued.set()):
            order.append(number)
            if number == 0:
                assert release.wait(10)

    with ThreadPoolExecutor(max_workers=6) as pool:
        futures = [pool.submit(command, 0, threading.Event())]
        _until(lambda: order == [0])
        for number in range(1, 6):
            queued = threading.Event()
            futures.append(pool.submit(command, number, queued))
            assert queued.wait(10)
        release.set()
        for future in futures:
            future.result(timeout=10)
    assert order == list(range(6))


def test_a_refused_report_closes_the_gate(tmp_path, monkeypatch):
    gate = _gate(monkeypatch)
    config = _config(tmp_path, max_launch_attempts=3)

    def refuse(argv, timeout_s):
        assert "--apply" not in argv
        return fake_completed(returncode=1, stderr=_NO_CAPACITY)

    with pytest.raises(sb.BatchError) as refused:
        sb.launch_job(config, "job-a", runner=refuse)
    assert refused.value.code == "batch_no_capacity"
    assert gate.closed and not gate.held


def test_an_interrupt_releases_a_command_queued_at_the_limit(tmp_path, monkeypatch):
    """A worker thread with no ``abort`` of its own leaves the queue while the
    launcher ahead of it is still running, and records no ``launching``."""
    _gate(monkeypatch, limit=1)
    release = threading.Event()
    launcher = _Launcher(block=release)
    config = _config(tmp_path)
    phases: list[str] = []

    with sim_batch_launch_process.stop_scope():
        launch = sim_batch_launch_process.scoped(sb.launch_job)
        with ThreadPoolExecutor(max_workers=2) as pool:
            holder = pool.submit(launch, config, "job-holder", runner=launcher)
            _until(lambda: launcher.running == 1)
            waiter = pool.submit(
                launch, config, "job-waiter", runner=launcher, on_phase=phases.append
            )
            sim_batch_launch_process.stop_launchers(signal.SIGINT)
            try:
                with pytest.raises(sim_batch_launch_process.LaunchNotStarted):
                    waiter.result(timeout=5)
                assert not holder.done()
            finally:
                release.set()
            assert holder.result(timeout=10).allocated
    assert launcher.jobs() == ["job-holder"] and phases == []


def test_a_first_launch_queued_at_the_gate_is_not_stalled():
    clock = _FakeClock()
    tracker = _ShardTracker(clock=clock.monotonic)
    tracker.on_job("job")
    tracker.on_launch_queued("job", True)
    clock.sleep(100)
    assert tracker.stalled_job(10) is None
    # Its pending budget starts when it leaves the queue.
    tracker.on_launch_queued("job", False)
    clock.sleep(9)
    assert tracker.stalled_job(10) is None
    clock.sleep(2)
    assert tracker.stalled_job(10) == "job"
    # A refused job queued for its retry keeps its clock, as before.
    tracker.on_launch_error("job", "batch_no_capacity")
    tracker.on_launch_queued("job", True)
    assert tracker.stalled_job(10) == "job"


def test_a_set_member_waiting_for_its_first_attempt_is_not_abandoned(
    tmp_path, monkeypatch
):
    """With capacity free, a member queued behind another's launcher for longer
    than ``capacity_wait_s`` still gets its attempt."""
    monkeypatch.setattr(sim_set, "SET_POLL_INTERVAL_S", 0.01)
    _gate(monkeypatch, limit=1)
    release = threading.Event()
    held = threading.Event()
    launcher = _Launcher()

    def holding(argv, timeout_s):
        if argv[3] == "job-0":
            held.set()
            assert release.wait(10)
        return launcher(argv, timeout_s)

    paths = _write_set(tmp_path, 2)
    config = _config(tmp_path)

    def run(path, **kwargs):
        job = f"job-{paths.index(path)}"
        if job == "job-1":
            assert held.wait(10)
        sim_batch_observer.current_job_observer().on_job(job)
        sb.launch_job(config, job, runner=holding)
        return _fake_report(job_id=job)

    timer = threading.Timer(2.0, release.set)
    timer.start()
    try:
        report = sim_set.run_sim_set(
            paths, outdir=str(tmp_path / "out"), run=run, capacity_wait_s=0.5
        )
    finally:
        timer.cancel()
        release.set()
    assert report["requests"][1].get("error") is None
    assert "job-1" in launcher.jobs()
