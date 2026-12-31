"""``--capacity-retries`` on by default for a sharded request, end to end
through ``--batch-set`` (issue #9725).

Split from ``test_sim_batch_capacity_retry.py`` to keep it under the
file-size ceiling; the fake fleet and fixtures are imported from there and
from ``test_sim_batch``.
"""

from __future__ import annotations

import json
import threading
from pathlib import Path

import pytest

from helpers.subprocess_fakes import fake_completed
from klayout_tools import sim_batch as sb
from klayout_tools import sim_set
from klayout_tools import sim_set_runtime as rt
from test_sim_batch import (
    FAKE_BUCKET,
    _batch_request,
    _FakeClock,
    _install_fake_batch_transport,
    _SbTime,
    _sim_report,
    _status,
    _write_body,
    _write_request,
)
from test_sim_batch_capacity_retry import _NO_CAPACITY, _fleet, _LaunchAwareRunner

_REFUSED = 2
_WAIT_S = 10.0


def _one_unit_per_shard_set(tmp_path, monkeypatch, *, retries):
    """Run a one-member set shaped like the issue's: three units split into
    three one-unit shards, the first two launches refused for capacity, and
    no ``--capacity-retries`` on the set."""
    runner = _LaunchAwareRunner()
    runner.default = fake_completed(_status("done"))
    runner.outputs = {"report.json": _sim_report(corner_ids=("tt_1.800_0",))}
    _install_fake_batch_transport(monkeypatch, runner=runner)
    monkeypatch.setattr(sim_set, "SET_POLL_INTERVAL_S", 0.01)
    sleeps: list[float] = []
    monkeypatch.setattr(sb, "_abortable_sleep", lambda abort: sleeps.append)
    _write_body(tmp_path)
    request = _batch_request(tmp_path)
    request["corners"] = {"temperature_c": [25, 27, 39]}
    if retries is not None:
        request["batch"]["capacity_retries"] = retries
    for _ in range(_REFUSED):
        runner.queue("launch", fake_completed(returncode=1, stderr=_NO_CAPACITY))
    out = tmp_path / "out"
    paths = [str(_write_request(tmp_path, request))]
    envelope = sim_set.run_sim_set(paths, outdir=str(out), max_units_per_job=1)
    (entry,) = envelope["requests"]
    report = json.loads(Path(entry["report"]).read_text())
    manifest = json.loads((out / sim_set.MANIFEST_FILENAME).read_text())
    return runner, sleeps, entry, report, manifest


@pytest.mark.parametrize(
    ("retries", "lost", "sleeps"),
    [(None, 0, [5.0]), (0, _REFUSED, [])],
    ids=["default", "opt-out"],
)
def test_a_sharded_member_recovers_refused_shards_unless_it_opts_out(
    tmp_path, monkeypatch, retries, lost, sleeps
):
    runner, seen_sleeps, entry, report, manifest = _one_unit_per_shard_set(
        tmp_path, monkeypatch, retries=retries
    )

    lost_count = sum(
        bool(c["diagnostics"]) and c["diagnostics"][0]["code"] == "lost_shard"
        for c in report["corners"]
    )
    assert lost_count == lost
    assert report["errored"] == lost
    assert report["passed"] == 3 - lost
    assert sum(shard["last_state"] == "done" for shard in entry["shards"]) == 3 - lost
    assert seen_sleeps == sleeps
    assert len(runner.argvs_matching("launch")) == 5 - lost
    # The set's own re-submit stays off: the member ran once either way.
    assert [member["attempts"] for member in manifest["requests"]] == [1]


class _SetClock:
    """One injected clock for a set member and the scheduler watching it
    (issue #9883). Only the member's own waits move it, so however long the
    host stalls a thread, no shard doing its fake fleet's work can look
    pending past its launch budget. A wait also ends only once the scheduler
    has completed a stall scan that began at the clock's new reading, so the
    scans this scenario exists for happen on every run."""

    def __init__(self, unrefused: int) -> None:
        self.clock = _FakeClock()
        self.scans = 0
        self.capacity = threading.Event()
        self._unrefused = unrefused
        self._left_pending: set[str] = set()
        self._settled = threading.Event()
        self._scanned = threading.Condition()
        self._scanned_at = 0.0

    def refused(self) -> bool:
        """The fleet's answer to the refused job's next launch: the shards
        that launch fine have left ``pending`` first (the clock must not move
        while one of them is still pending), then capacity stays out until
        the client re-attaches to this job, which only the retry pass does."""
        self._settled.wait(_WAIT_S)
        return not self.capacity.is_set()

    def observed(self, job_id: str, state: str) -> None:
        """Note a shard's observed state: once ``unrefused`` shards have left
        ``pending``, the clock may move."""
        if state != "pending":
            self._left_pending.add(job_id)
            if len(self._left_pending) == self._unrefused:
                self._settled.set()

    def sleep(self, seconds: float) -> None:
        """The member's wait: ``seconds`` pass on the clock, then the
        scheduler gets its scan in first."""
        self.clock.sleep(seconds)
        with self._scanned:
            if not self._scanned.wait_for(
                lambda: self._scanned_at >= self.clock.now, timeout=_WAIT_S
            ):
                raise TimeoutError(
                    f"the set scheduler did not scan for stalled members at "
                    f"{self.clock.now:g}s on the set clock"
                )

    def install(self, monkeypatch) -> None:
        """Put the member's fleet and the scheduler's trackers on this clock,
        and count the scheduler's stall scans. A sleep seen through the fleet
        module stays off the clock: the member's own waits arrive through
        ``_abortable_sleep``, while a thread an earlier test abandoned still
        reaches ``time.sleep`` there and must not move this clock."""
        set_clock = self
        tracker, scan = rt._ShardTracker, rt._MemberScheduler._scan_stalled

        class _Tracker(tracker):
            def __init__(self, *, inventory) -> None:
                super().__init__(clock=set_clock.clock.monotonic, inventory=inventory)

            def on_state(self, job_id: str, state: str) -> None:
                super().on_state(job_id, state)
                set_clock.observed(job_id, state)

        def _scan(scheduler) -> None:
            seen = set_clock.clock.now
            scan(scheduler)
            with set_clock._scanned:
                set_clock.scans += 1
                set_clock._scanned_at = max(set_clock._scanned_at, seen)
                set_clock._scanned.notify_all()

        fleet_time = _SbTime(self.clock)
        fleet_time.sleep = lambda seconds: None
        monkeypatch.setattr(rt, "_ShardTracker", _Tracker)
        monkeypatch.setattr(rt._MemberScheduler, "_scan_stalled", _scan)
        monkeypatch.setattr(sb, "time", fleet_time)
        monkeypatch.setattr(sb, "_abortable_sleep", lambda abort: self.sleep)


def _cli_one_unit_per_shard_set(
    tmp_path,
    monkeypatch,
    capsys,
    flags,
    *,
    refusals=0,
    set_clock: _SetClock | None = None,
    stubborn=False,
):
    """``klt sim --batch-set`` over a three-unit, one-unit-per-shard member,
    through the real CLI. ``refusals`` queues that many launch refusals.
    ``set_clock`` (installed by the caller) keeps the first launched job
    refused until the capacity-retry pass re-attaches to it: the fleet is out
    of capacity until then, so the launch budget always runs out on a
    refusal."""
    from klayout_tools.cli import main

    runner = _LaunchAwareRunner()
    runner.default = fake_completed(_status("done"))
    runner.outputs = {"report.json": _sim_report(corner_ids=("tt_1.800_0",))}
    _install_fake_batch_transport(monkeypatch, runner=runner)
    monkeypatch.setattr(sim_set, "SET_POLL_INTERVAL_S", 0.01)
    sleeps: list[float] = []
    if set_clock is None:
        monkeypatch.setattr(sb, "_abortable_sleep", lambda abort: sleeps.append)
    else:
        sleeps = set_clock.clock.sleeps
        transport = sb._run_subprocess

        def _transport(argv, timeout_s):
            if "head-object" in argv and any(a.endswith("/job.json") for a in argv):
                set_clock.capacity.set()
            return transport(argv, timeout_s)

        monkeypatch.setattr(sb, "_run_subprocess", _transport)
        runner.flaky_count, runner.refuse_while = 1, set_clock.refused
    if stubborn:
        runner.stubborn_message = _NO_CAPACITY
        (tmp_path / "batch-fleet.env").write_text(
            f"BATCH_JOB_BUCKET={FAKE_BUCKET}\nBATCH_JOBS_PREFIX=jobs\n"
        )
        runner.queue("cancel", fake_completed(returncode=1, stderr="nothing to cancel"))
    _write_body(tmp_path)
    request = _batch_request(tmp_path)
    request["corners"] = {"temperature_c": [25, 27, 39]}
    for _ in range(refusals):
        runner.queue("launch", fake_completed(returncode=1, stderr=_NO_CAPACITY))
    path = str(_write_request(tmp_path, request))
    argv = ["sim", "--batch-set", path, "--max-units-per-job", "1", *flags]
    code = main([*argv, "-o", str(tmp_path / "out"), "--format", "json"])
    envelope = json.loads(capsys.readouterr().out)
    (entry,) = envelope["requests"]
    report = json.loads(Path(entry["report"]).read_text()) if entry["report"] else None
    return code, runner, sleeps, entry, report


def test_a_set_member_waiting_out_a_refusal_is_not_stalled_while_a_retry_is_due(
    tmp_path, monkeypatch, capsys
):
    """A shard whose launch budget ran out on a capacity refusal is awaiting
    its retry pass, not stalled: the set must not finalize the member as
    ``not_launched`` while that pass can still recover it (issue #9725).

    The member and its scheduler share an injected clock (issue #9883): the
    refusal outlasts the budget by construction, and the scheduler is made to
    scan for stalled members after the budget is spent and again during the
    retry backoff, whatever the host is doing to the threads."""
    set_clock = _SetClock(unrefused=2)
    set_clock.install(monkeypatch)
    code, runner, seen_sleeps, entry, report = _cli_one_unit_per_shard_set(
        tmp_path,
        monkeypatch,
        capsys,
        ["--wait-for-capacity", "0.5"],
        set_clock=set_clock,
    )

    assert entry["error"] is None
    assert entry["status"] == "not_checked"  # no measurement checks, no verdict
    assert report["passed"] == 3
    assert report["errored"] == 0
    # ``not_checked`` (no measurement checks) exits 4 by design; the point is
    # that the member's own report is in the aggregate, not ``report: null``.
    assert code == entry["exit_code"]
    assert sum(shard["last_state"] == "done" for shard in entry["shards"]) == 3
    assert seen_sleeps == [0.25, sim_set.CAPACITY_RETRY_BACKOFF_S]
    assert len(runner.argvs_matching("launch")) == 5
    assert set_clock.scans >= len(seen_sleeps)


def _lost_corners(report):
    return sum(
        bool(c["diagnostics"]) and c["diagnostics"][0]["code"] == "lost_shard"
        for c in report["corners"]
    )


@pytest.mark.parametrize(
    ("flags", "lost", "launches", "sleeps"),
    [
        ([], 0, 5, [5.0]),
        (["--capacity-retries", "0"], _REFUSED, 3, []),
    ],
    ids=["omitted", "explicit-zero"],
)
def test_an_explicit_cli_zero_opts_a_set_member_out_of_the_retry_passes(
    tmp_path, monkeypatch, capsys, flags, lost, launches, sleeps
):
    """``--capacity-retries 0`` on ``--batch-set`` is not the omitted flag:
    the CLI's own single-pass opt-out reaches the sharded member too
    (issue #9725), as the request file's ``capacity_retries: 0`` does."""
    code, runner, seen_sleeps, entry, report = _cli_one_unit_per_shard_set(
        tmp_path, monkeypatch, capsys, flags, refusals=_REFUSED
    )

    assert _lost_corners(report) == lost
    assert report["errored"] == lost
    assert report["passed"] == 3 - lost
    assert seen_sleeps == sleeps
    assert len(runner.argvs_matching("launch")) == launches
    assert code == entry["exit_code"]


@pytest.mark.parametrize(
    ("flags", "launches", "sleeps"),
    [([], 6, [5.0, 10.0, 20.0]), (["--capacity-retries", "1"], 4, [5.0])],
    ids=["default-three", "explicit-one"],
)
def test_an_explicit_cli_count_is_the_set_members_number_of_passes(
    tmp_path, monkeypatch, capsys, flags, launches, sleeps
):
    """One shard stays refused for good: the run makes exactly as many retry
    passes as the CLI asked for, not the request default."""
    _, runner, seen_sleeps, entry, report = _cli_one_unit_per_shard_set(
        tmp_path, monkeypatch, capsys, flags, stubborn=True
    )

    assert seen_sleeps == sleeps
    assert len(runner.argvs_matching("launch")) == launches
    if flags:
        # The explicit count also enables the set's whole-member retry; its
        # withdrawal was refused, so no replacement consumes fleet capacity.
        assert (
            report is None
            and entry["error"]["code"] == "batch_cancel_nothing_to_cancel"
        )
        assert entry["job_ids"] == [runner._stubborn_job]
        assert len(runner.argvs_matching("cancel")) == 1
    else:
        assert _lost_corners(report) == 1 and entry["error"] is None


@pytest.mark.parametrize(
    ("retries", "waited_s"), [(0, 15.0), (None, 95.0)], ids=["off", "default"]
)
def test_the_added_wait_of_the_default_passes_under_a_concurrency_cap(
    tmp_path, monkeypatch, retries, waited_s
):
    """Three shards refused for good, ``max_concurrent_jobs: 1``,
    ``capacity_wait_s: 10``. Under a cap each shard has its own wait budget,
    and a pass re-launches its shards one wave at a time, so the default's
    three passes add ``5 + 10 + 20`` s of backoff plus three waves of three
    10 s budgets each: at most 125 s, not three budgets (the figure the docs
    and the changelog state, issue #9725). With refusals that take no time,
    each shard backs off for half of its budget and keeps the other half for
    its last attempt to answer (issue #12243)."""

    def refused_for_good(runner):
        runner.flaky_count, runner.refuse_while = 3, lambda: True

    clock = _FakeClock()
    _, _, (corners, _, _) = _fleet(
        tmp_path,
        monkeypatch,
        hosts=3,
        retries=retries,
        wait_s=10,
        max_concurrent=1,
        clock=clock,
        setup=refused_for_good,
    )

    assert all(corner["diagnostics"] for corner in corners)
    assert clock.now == waited_s


def test_a_job_awaiting_its_capacity_retry_is_not_stalled_until_it_launches():
    from klayout_tools.sim_set_runtime import _ShardTracker

    now = [0.0]
    tracker = _ShardTracker(clock=lambda: now[0])
    tracker.on_job("job-1")
    tracker.on_awaiting_retry("job-1", True)
    now[0] = 100.0

    assert tracker.stalled_job(10.0) is None
    assert tracker.pending_job() == "job-1"  # still pending, just not stalled
    tracker.on_awaiting_retry("job-1", False)  # launched: its window restarts
    assert tracker.stalled_job(10.0) is None
    now[0] = 111.0
    assert tracker.stalled_job(10.0) == "job-1"
    assert "awaiting_retry" not in tracker.summary(None)[0]
    tracker.on_awaiting_retry("unknown-job", True)  # never raises


def test_a_run_without_retry_passes_has_no_retry_to_await():
    from klayout_tools.sim_batch_observer import (
        JobObserver,
        observe_batch_jobs,
        retry_observer,
    )

    observer = JobObserver("member", on_awaiting_retry=lambda *_: None)
    with observe_batch_jobs(observer):
        assert retry_observer(3) is observer
        assert retry_observer(0).on_awaiting_retry is None
    assert retry_observer(0) is None
