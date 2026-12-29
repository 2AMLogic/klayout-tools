"""One paid launch at a time once the fleet has refused one for capacity
(issues #11274, #11975).

Every ``launch --apply`` takes a reservation of the fleet's largest instance
type before the provisioner reads the inventory, and every other launch counts
that hold, so the threads of one ``klt`` process -- a ``--batch-set``'s
members, a request's shards -- refused one another.
:class:`klayout_tools.sim_batch_launch.LaunchGate` is process-wide and held by
:func:`klayout_tools.sim_batch.launch_job` around the launch command alone.
"""

from __future__ import annotations

import subprocess
import threading
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import TimeoutError as FutureTimeout

import pytest

from helpers.subprocess_fakes import fake_completed
from klayout_tools import sim_batch as sb
from klayout_tools import sim_batch_launch, sim_batch_observer, sim_set
from klayout_tools.sim_batch_capacity import CapacityWaitObserved
from klayout_tools.sim_batch_contract import BatchClientInterrupted
from klayout_tools.sim_batch_refusal import refusal_fields
from klayout_tools.sim_batch_transport import BATCH_RESERVATION_UNCONFIRMED_CODE
from klayout_tools.sim_errors import ShardDispatchClosed, SimError
from test_sim_batch import (
    _CAP_REFUSAL,
    _CAPACITY_REFUSAL,
    _VCPU_REFUSAL,
    FAKE_BUCKET,
    _config,
    _corner_points,
    _fake_report,
    _FakeClock,
    _FakeRunner,
    _measurements_spec,
    _provision_script,
    _SbTime,
    _sim_report,
    _status,
    _write_body,
    _write_set,
)
from test_sim_batch_capacity_exit import PROFILE_REFUSAL

JOBS = [f"job-{index}" for index in range(4)]
GATE = "shared_vcpu_budget"
OTHER_LIMITS = ("spot_pools", "profile_vcpu_slice", "instance_cap", "unidentified")
#: Each refusal as the provisioner prints it, by limit: ``(exit status, stderr)``.
_REFUSED = {
    "spot_pools": (1, _CAPACITY_REFUSAL),
    GATE: (1, _VCPU_REFUSAL),
    "profile_vcpu_slice": (75, PROFILE_REFUSAL),
    "instance_cap": (75, _CAP_REFUSAL),
    "unidentified": (75, "error: try again later"),
}
_LAUNCHED = "launched 1 instance(s) for job {job}\n"


def _refusal(limit: str) -> subprocess.CompletedProcess[str]:
    status, stderr = _REFUSED[limit]
    return fake_completed(returncode=status, stderr=stderr)


class _Fleet(_FakeRunner):
    """Four jobs' ``launch --apply`` calls, answered by attempt.

    Each job's first launch waits until every job's first launch is in
    flight, and is then refused for ``limit`` (``None``: it succeeds). Each
    job's second launch waits for the optional ``release`` event or barrier,
    then is refused again (``"refuse"``) or succeeds after ``hold_s``; the first of
    those that succeed runs alone and the others wait until all are in
    flight. Every later launch succeeds at once. ``peak`` is, per attempt,
    the most launches in flight at one time before the first success (which
    reopens the gate) and ``after`` the same from then on; ``events`` lists
    every start and end, in order.
    """

    def __init__(self, limit, second, *, hold_s=0.0, release=None) -> None:
        super().__init__()
        self.default = fake_completed(_status("done"))
        self.outputs = {"report.json": _sim_report()}
        self._limit = limit
        self._second = second
        self._hold_s = hold_s
        self._release = release
        self._first = threading.Barrier(len(JOBS), timeout=10)
        self._rest = threading.Barrier(len(JOBS) - 1, timeout=10)
        self._lock = threading.Lock()
        self._in_flight = 0
        self._alone, self._succeeded = True, False
        self._attempts: dict[str, int] = {}
        self.peak: dict[int, int] = {}
        self.after: dict[int, int] = {}
        self.order: list[tuple[int, str]] = []
        self.events: list[tuple[str, int, str]] = []

    def __call__(self, argv, timeout_s):
        if "--apply" not in argv:
            return super().__call__(argv, timeout_s)
        job = argv[argv.index("--job") + 1]
        with self._lock:
            attempt = self._attempts.get(job, 0) + 1
            self._attempts[job] = attempt
            self._in_flight += 1
            counts = self.after if self._succeeded else self.peak
            counts[attempt] = max(counts.get(attempt, 0), self._in_flight)
            self.order.append((attempt, job))
            self.events.append(("start", attempt, job))
        try:
            if attempt == 1:
                self._first.wait()
                if self._limit is not None:
                    return _refusal(self._limit)
            elif attempt == 2:
                if self._release is not None:
                    self._release.wait(10)
                if self._second == "succeed" and not self._solo():
                    self._rest.wait()
                else:
                    time.sleep(self._hold_s)
                if self._second == "refuse":
                    return _refusal(self._limit)
            with self._lock:
                self._succeeded = True
            return fake_completed(_LAUNCHED.format(job=job))
        finally:
            with self._lock:
                self._in_flight -= 1
                self.events.append(("end", attempt, job))

    def _solo(self) -> bool:
        """Whether this is the first second launch, which runs alone."""
        with self._lock:
            first, self._alone = self._alone, False
            return first


def _launch_all(config, fleet):
    """``launch_job`` for every job at once, each on its own clock: each
    job's result, or the ``BatchError`` that ended its launch."""
    clocks = {job: _FakeClock() for job in JOBS}

    def launch(job):
        clock = clocks[job]
        seams = dict(sleep=clock.sleep, monotonic=clock.monotonic, jitter=lambda: 1.0)
        try:
            return sb.launch_job(config, job, runner=fleet, **seams)
        except sb.BatchError as exc:
            return exc

    with ThreadPoolExecutor(max_workers=len(JOBS)) as pool:
        results = dict(zip(JOBS, pool.map(launch, JOBS), strict=True))
    return results, clocks


#: A budget that allows exactly one re-launch after a 30 s backoff.
_ONE_RETRY = dict(capacity_wait_s=30.0, image_profile="sim")


def test_launches_run_one_at_a_time_after_a_shared_budget_refusal(tmp_path):
    fleet = _Fleet(GATE, "refuse", hold_s=0.1)
    results, clocks = _launch_all(_config(tmp_path, **_ONE_RETRY), fleet)

    # Together until the fleet refused the shared budget, then one at a time.
    assert fleet.peak == {1: 4, 2: 1}
    # Every job still got both of its attempts, with the same refusal.
    assert Counter(fleet.order) == Counter(
        (attempt, job) for job in JOBS for attempt in (1, 2)
    )
    for job in JOBS:
        error = results[job]
        assert isinstance(error, sb.BatchError) and error.code == "batch_no_capacity"
        assert refusal_fields(error)["limit"] == GATE
        assert "exhausted after 2 launch attempt(s)" in str(error)
        assert clocks[job].sleeps == [30.0]


@pytest.mark.parametrize("limit", (GATE, *OTHER_LIMITS))
def test_a_successful_launch_opens_the_gate_again(tmp_path, limit):
    fleet = _Fleet(limit, "succeed", hold_s=0.1)
    results, clocks = _launch_all(_config(tmp_path, **_ONE_RETRY), fleet)

    # The first re-launch ran alone, and its success opened the gate: the
    # other three were then in flight together (each waits for the other two).
    assert fleet.peak == {1: 4, 2: 1} and fleet.after == {2: 3}
    again = [event for event in fleet.events if event[1] == 2]
    assert again[1] == ("end", 2, again[0][2])
    for job in JOBS:
        assert results[job] == CapacityWaitObserved(
            waited_s=30.0, attempts=1, allocated=True
        )
        assert clocks[job].sleeps == [30.0]


def test_without_a_refusal_launches_run_together(tmp_path):
    fleet = _Fleet(None, "succeed")
    results, clocks = _launch_all(_config(tmp_path, **_ONE_RETRY), fleet)

    assert fleet.peak == {1: 4} and len(fleet.order) == 4
    for job in JOBS:
        assert results[job] == CapacityWaitObserved(allocated=True)
        assert clocks[job].sleeps == []


@pytest.mark.parametrize("limit", OTHER_LIMITS)
def test_every_capacity_limit_closes_the_gate(tmp_path, limit):
    fleet = _Fleet(limit, "refuse", hold_s=0.05)
    results, clocks = _launch_all(_config(tmp_path, **_ONE_RETRY), fleet)

    assert fleet.peak == {1: 4, 2: 1}
    for job in JOBS:
        error = results[job]
        assert isinstance(error, sb.BatchError)
        assert error.code == (
            "batch_concurrency_cap" if limit == "instance_cap" else "batch_no_capacity"
        )
        assert refusal_fields(error)["limit"] == limit
        assert clocks[job].sleeps == [30.0]


def test_a_requests_shards_launch_one_at_a_time_after_a_refusal(tmp_path, monkeypatch):
    fleet = _Fleet(GATE, "refuse", hold_s=0.05)
    clock = _FakeClock()
    monkeypatch.setattr(sb, "_run_subprocess", fleet)
    monkeypatch.setattr(sb, "time", _SbTime(clock))
    monkeypatch.setattr(sb.random, "random", lambda: 1.0)
    monkeypatch.setattr(sb, "_abortable_sleep", lambda abort: clock.sleep)

    corners, _, environment = sb._run_batch_fleet(
        corner_points=_corner_points(4),
        netlist_path=str(_write_body(tmp_path)),
        timeout_s=30.0,
        keep_artifacts=False,
        want_waveforms=False,
        artifacts_dir=str(tmp_path / "artifacts"),
        request={
            "netlist": "body.spice",
            "batch": {
                "bucket": FAKE_BUCKET,
                "provision_script_path": str(_provision_script(tmp_path)),
                "poll_interval_s": 0.0,
                "capacity_wait_s": 600,
            },
        },
        hosts=4,
        measurements_spec=_measurements_spec(),
        shard_fingerprint="fp-11274",
    )

    # Re-launches ran one at a time, the first that succeeded included.
    assert fleet.peak == {1: 4, 2: 1, 3: 1}
    assert all(not corner.get("diagnostics") for corner in corners)
    # Two refusals each, waited out as before: the report's wait is unchanged.
    assert [entry["capacity_wait"] for entry in environment["fleet"]] == [
        {"requested_s": 600.0, "source": "request", "waited_s": 90.0, "attempts": 2}
    ] * 4


def test_a_backoff_sleep_holds_no_launch(tmp_path):
    """A member refused for the shared budget sleeps before its retry; the
    gate is not held around that sleep."""
    backoff = threading.Event()
    first_launch = threading.Event()

    class _Runner(_FakeRunner):
        def __call__(self, argv, timeout_s):
            if "--apply" not in argv:
                return super().__call__(argv, timeout_s)
            self.calls.append(list(argv))
            job = argv[argv.index("--job") + 1]
            first_launch.set()
            if job == "job-sleeping" and not backoff.is_set():
                return _refusal(GATE)
            return fake_completed(_LAUNCHED.format(job=job))

    runner = _Runner()
    config = _config(tmp_path, capacity_wait_s=600.0, image_profile="sim")
    pool = ThreadPoolExecutor(max_workers=1)
    try:
        sleeping = pool.submit(
            sb.launch_job, config, "job-sleeping", runner=runner, sleep=backoff.wait
        )
        assert first_launch.wait(10), "the launch that closes the gate never ran"
        assert not sleeping.done() and len(runner.argvs_matching("--apply")) == 1
        # Another member launches while the first still sleeps.
        assert sb.launch_job(config, "job-other", runner=runner).allocated
        assert not sleeping.done() and len(runner.argvs_matching("--apply")) == 2
    finally:
        backoff.set()
    assert sleeping.result(timeout=10).attempts == 1
    pool.shutdown(wait=True)
    assert _jobs_launched(runner) == ["job-sleeping", "job-other", "job-sleeping"]


def _jobs_launched(runner):
    """The job id of every paid launch the fake saw, in order."""
    return [argv[argv.index("--job") + 1] for argv in runner.argvs_matching("--apply")]


def _still_running(future, seconds=0.2) -> bool:
    """Whether ``future`` has not finished after ``seconds``."""
    try:
        future.result(timeout=seconds)
    except FutureTimeout:
        return True
    return False


def _fast_gate(monkeypatch, poll_s=0.01):
    """A fresh launch gate that admits a queued launch again every ``poll_s``."""
    monkeypatch.setattr(
        sim_batch_launch, "_launch_gate", sim_batch_launch.LaunchGate(poll_s, len(JOBS))
    )


class _Held(_FakeRunner):
    """A fleet that refuses ``job-refused`` for the shared budget, keeps
    ``job-holder``'s launch in flight until ``release`` is set and then raises
    ``failure`` (``None``: it succeeds), and launches every other job."""

    def __init__(self, release, failure=None) -> None:
        super().__init__()
        self.release = release
        self.failure = failure
        self.holding = threading.Event()

    def __call__(self, argv, timeout_s):
        if "--apply" not in argv:
            return super().__call__(argv, timeout_s)
        self.calls.append(list(argv))
        job = argv[argv.index("--job") + 1]
        if job == "job-refused":
            return _refusal(GATE)
        if job == "job-holder":
            self.holding.set()
            self.release.wait(10)
            if self.failure is not None:
                raise self.failure
        return fake_completed(_LAUNCHED.format(job=job))


def _closed_gate(tmp_path, runner):
    """A config whose launch gate a shared-budget refusal has closed."""
    config = _config(tmp_path, image_profile="sim")
    with pytest.raises(sb.BatchError) as refused:
        sb.launch_job(config, "job-refused", runner=runner)
    assert refusal_fields(refused.value)["limit"] == GATE
    assert sim_batch_launch._launch_gate.closed
    return config


@pytest.mark.parametrize(
    ("failure", "ended"),
    [
        (subprocess.TimeoutExpired(["launch"], 900), sb.BatchError),
        (OSError("launch could not be spawned"), sb.BatchError),
        (KeyboardInterrupt(), KeyboardInterrupt),
        (
            BatchClientInterrupted("client terminated", job_id="", signum=2),
            BatchClientInterrupted,
        ),
    ],
    ids=["timeout", "spawn error", "keyboard interrupt", "client interrupt"],
)
def test_a_failed_timed_out_or_interrupted_launch_releases_the_gate(
    tmp_path, monkeypatch, failure, ended
):
    _fast_gate(monkeypatch)
    released = threading.Event()
    runner = _Held(released, failure)
    config = _closed_gate(tmp_path, runner)

    with ThreadPoolExecutor(max_workers=2) as pool:
        holder = pool.submit(sb.launch_job, config, "job-holder", runner=runner)
        assert runner.holding.wait(10)
        waiter = pool.submit(sb.launch_job, config, "job-waiter", runner=runner)
        # The waiter queues behind the holder's launch.
        assert _still_running(waiter)
        assert _jobs_launched(runner) == ["job-refused", "job-holder"]
        released.set()
        with pytest.raises(ended):
            holder.result(timeout=10)
        assert waiter.result(timeout=10).allocated
    # The failure neither held nor opened the gate: the waiter's success did.
    assert not sim_batch_launch._launch_gate.closed
    assert _jobs_launched(runner) == ["job-refused", "job-holder", "job-waiter"]


def test_an_interrupted_waiter_leaves_the_gate_without_launching(tmp_path, monkeypatch):
    """A launch queued at the gate is admitted again while it waits, so a
    client that was interrupted abandons it there: no launch, and no
    ``launching`` phase for a launch that never started."""
    _fast_gate(monkeypatch)
    aborted = threading.Event()
    waited = threading.Event()
    released = threading.Event()
    phases: list[str] = []
    runner = _Held(released)
    config = _closed_gate(tmp_path, runner)

    def abort() -> None:
        waited.set()  # first called once the launch has waited at the gate
        if aborted.is_set():
            raise BatchClientInterrupted("client interrupted", job_id="", signum=2)

    with ThreadPoolExecutor(max_workers=2) as pool:
        holder = pool.submit(sb.launch_job, config, "job-holder", runner=runner)
        assert runner.holding.wait(10)
        waiter = pool.submit(
            sb.launch_job,
            config,
            "job-waiter",
            runner=runner,
            on_phase=phases.append,
            abort=abort,
        )
        assert waited.wait(10) and _still_running(waiter, 0.05)
        aborted.set()
        with pytest.raises(BatchClientInterrupted):
            waiter.result(timeout=10)
        # It left while the holder's launch was still in flight.
        assert not released.is_set() and not holder.done()
        released.set()
        assert holder.result(timeout=10).allocated
    assert _jobs_launched(runner) == ["job-refused", "job-holder"]
    assert phases == []


def test_a_set_member_abandoned_at_the_gate_never_launches(tmp_path, monkeypatch):
    """``--batch-set`` ends a job that stayed ``pending`` past its budget as
    ``not_launched``. A member queued at the gate is such a job: the set
    closes it, and it leaves the queue without launching."""
    monkeypatch.setattr(sim_set, "SET_POLL_INTERVAL_S", 0.01)
    _fast_gate(monkeypatch, poll_s=0.02)
    release = threading.Event()
    fleet = _Fleet(GATE, "succeed", release=release)
    paths = _write_set(tmp_path, 4)
    config = _config(tmp_path, capacity_wait_s=3600.0, image_profile="sim")
    gone: list[str] = []
    all_gone = threading.Event()

    def run(path, **kwargs):
        job = f"job-{paths.index(path)}"
        sim_batch_observer.current_job_observer().on_job(job)
        try:
            sb.launch_job(config, job, runner=fleet, sleep=lambda seconds: None)
        except SimError as exc:
            assert not release.is_set() and isinstance(exc, ShardDispatchClosed)
            gone.append(job)
            if len(gone) == 3:
                all_gone.set()
            raise
        return _fake_report(job_id=job)

    try:
        report = sim_set.run_sim_set(
            paths, outdir=str(tmp_path / "out"), run=run, capacity_wait_s=0.05
        )
        # The three queued members left before the launch they waited on ended.
        assert all_gone.wait(10)
    finally:
        release.set()
    assert [entry["error"]["code"] for entry in report["requests"]] == [
        "not_launched"
    ] * 4
    assert Counter(job for attempt, job in fleet.order if attempt == 1) == Counter(JOBS)
    # Only the member that held the gate launched again.
    assert Counter(job for attempt, job in fleet.order if attempt == 2) == Counter(
        [job for job in JOBS if job not in gone]
    )
    assert fleet.peak[2] == 1


@pytest.mark.parametrize("refusal", ["batch_no_capacity", "batch_concurrency_cap"])
def test_the_gate_closes_on_a_capacity_code_alone(refusal):
    gate = sim_batch_launch.LaunchGate()
    for code in (None, BATCH_RESERVATION_UNCONFIRMED_CODE, refusal):
        assert not gate.closed and not gate.held
        with pytest.raises(sb.BatchError):
            with gate.hold():
                raise sb.BatchError("failed", code=code)
    # A failure that is no refusal leaves a closed gate closed, and releases it.
    with pytest.raises(KeyboardInterrupt):
        with gate.hold():
            raise KeyboardInterrupt
    assert gate.closed and not gate.held
    # The report-only command's success does not reopen it; a paid one does.
    with gate.hold(paid=False):
        assert gate.held
    assert gate.closed
    with gate.hold():
        assert gate.held
    assert not gate.closed
