"""A spent capacity budget can recover in the same pass (#12554)."""

from __future__ import annotations

import json
import os
import sys
from concurrent import futures
from contextlib import contextmanager
from threading import Event, current_thread, main_thread
from unittest.mock import Mock

import pytest

import test_sim_batch_capacity_retry as corners
import test_sim_decks_split_capacity as decks
from helpers.subprocess_fakes import fake_completed
from klayout_tools import sim_batch as sb
from klayout_tools import sim_batch_headroom, sim_batch_launch, sim_decks_reattach
from test_sim_batch import _VCPU_REFUSAL, _FakeClock
from test_sim_batch_capacity_provenance import _ShardRefusals
from test_sim_batch_capacity_retry import _NO_CAPACITY
from test_sim_decks_batch_split import _request, _run, _staged_ids


class _Run:
    """Keep shard 1 running until shard 0 is offered again. Only the launch
    backoffs and the dispatcher's waits for a free slot advance the clock."""

    def __init__(self, clock, monkeypatch):
        self.clock = clock
        self.running = Event()
        self.release = Event()
        self.attempts = []
        self.completed = []
        self.launches = []
        self.refuse_until = 0
        self.release_after = None
        self.refuse_first_wave = False
        self.interrupt = False
        self.message = _NO_CAPACITY
        self.indices = {}
        wait = futures.wait

        def tick(fs, timeout=None, **kwargs):
            if timeout and self.running.is_set() and not self.release.is_set():
                if self.interrupt:
                    self.release.set()
                    raise KeyboardInterrupt
                self.clock.sleep(timeout)
                timeout = 0
            return wait(fs, timeout=timeout, **kwargs)

        monkeypatch.setattr(futures, "wait", tick)

    def refuse(self, index, job):
        assert sim_batch_launch._launch_gate.held
        self.indices[job] = index
        self.attempts.append((index, job, self.clock.now, self.running.is_set()))
        if self.refuse_first_wave and self.clock.now == 0:
            return self.message
        if index == 0 and self.release_after is not None:
            attempts = sum(i == 0 for i, *_ in self.attempts)
            if attempts == self.release_after:
                self.release.set()
            if attempts <= self.release_after:
                return self.message
        if index == 0 and self.clock.now < self.refuse_until:
            return self.message
        self.launches.append((index, tuple(self.completed)))
        return None

    def install_poll(self, monkeypatch):
        poll = sb.poll_status

        def running(config, job_id, **kwargs):
            index = self.indices[job_id]
            if index == 1:
                self.running.set()
                assert self.release.wait(10)
                self.running.clear()
            if index == 0:
                self.release.set()
            status = poll(config, job_id, **kwargs)
            self.completed.append(index)
            return status

        monkeypatch.setattr(sb, "poll_status", running)


def _corner_run(tmp_path, monkeypatch, scenario, *, hosts, cap, wait_s, retries):
    class _Runner(_ShardRefusals):
        def __call__(self, argv, timeout_s):
            if "--apply" in argv:
                job = argv[argv.index("--job") + 1]
                refusal = scenario.refuse(self.index_of[job], job)
                if refusal:
                    self.calls.append(list(argv))
                    return fake_completed(returncode=1, stderr=refusal)
            return super().__call__(argv, timeout_s)

    monkeypatch.setattr(corners, "_LaunchAwareRunner", _Runner)
    scenario.install_poll(monkeypatch)
    runner, _, (rows, _, remote) = corners._fleet(
        tmp_path,
        monkeypatch,
        hosts=hosts,
        max_concurrent=cap,
        retries=retries,
        clock=scenario.clock,
        wait_s=wait_s,
    )
    assert len(runner.argvs_matching("/inputs", "--recursive")) == hosts
    if scenario.interrupt:
        assert rows[0]["diagnostics"][0]["code"] == "lost_shard"
        assert remote["unlaunched_shards"] == 1
    else:
        assert not any(corners._lost(rows))
        assert [row["job_id"] for row in rows] == [
            row["job_id"] for row in remote["fleet"]
        ]
    return remote


def _deck_run(tmp_path, monkeypatch, scenario, *, hosts, cap, wait_s, retries):
    fleet, clock = decks._fleet(monkeypatch)
    scenario.clock = clock
    scenario.install_poll(monkeypatch)
    upload = Mock(wraps=fleet.submit)
    monkeypatch.setattr(sb, "submit_job", upload)

    def refuse(job, attempt):
        (unit,) = _staged_ids(fleet.specs[job])
        return scenario.refuse(int(unit[1:]), job)

    fleet.launcher.refuse = refuse
    request = _request(
        tmp_path,
        count=hosts,
        max_units_per_job=1,
        max_concurrent_jobs=cap,
        capacity_wait_s=wait_s,
    )
    if retries is not None:
        request["batch"]["capacity_retries"] = retries
    report = _run(tmp_path, request)
    assert upload.call_count == hosts
    assert report["passed"] == hosts - int(scenario.interrupt)
    assert [u["id"] for u in report["units"]] == [f"d{i}" for i in range(hosts)]
    assert [s["index"] for s in decks._shards(report)] == list(range(hosts))
    return report["environment"]["remote"]


@pytest.mark.parametrize("run", [_corner_run, _deck_run])
@pytest.mark.parametrize(
    ("wait_s", "cap", "hosts"), [(0, None, 2), (10, None, 2), (10, 2, 3)]
)
def test_spent_budget_reoffers_while_running(
    tmp_path, monkeypatch, run, wait_s, cap, hosts
):
    scenario = _Run(_FakeClock(), monkeypatch)
    scenario.refuse_until = wait_s + 1
    remote = run(
        tmp_path, monkeypatch, scenario, hosts=hosts, cap=cap, wait_s=wait_s, retries=1
    )
    attempts = [a for a in scenario.attempts if a[0] == 0]
    assert attempts[-1][3], scenario.attempts
    assert [a[2] for a in attempts] == ([0, 10, 70] if wait_s else [0, 30])
    assert len({a[1] for a in attempts}) == 1
    assert remote["capacity_retry_passes"] == {str(i): 0 for i in range(hosts)}
    if cap:
        # The queued job launched and returned its slot before the reoffer.
        assert scenario.launches[-1] == (0, (2,))
        assert (
            max(n - len(done) for n, (_, done) in enumerate(scenario.launches, start=1))
            <= cap
        )


@pytest.mark.parametrize("run", [_corner_run, _deck_run])
def test_early_refusals_leave_the_full_recovery_after_siblings_finish(
    tmp_path, monkeypatch, run
):
    scenario = _Run(_FakeClock(), monkeypatch)
    # More early refusals than the default pass count. Capacity stays tight
    # through two ordinary passes and only the very last pass recovers it.
    scenario.release_after = 5
    scenario.refuse_until = 450 + 35
    remote = run(
        tmp_path, monkeypatch, scenario, hosts=2, cap=2, wait_s=0, retries=None
    )
    attempts = [a for a in scenario.attempts if a[0] == 0]
    assert [a[2] for a in attempts] == [0, 30, 90, 210, 450, 455, 465, 485]
    assert all(a[3] for a in attempts[1:5])
    assert not any(a[3] for a in attempts[5:])
    assert remote["capacity_retry_passes"] == {"0": 3, "1": 0}


@pytest.mark.parametrize("run", [_corner_run, _deck_run])
def test_early_offers_in_a_later_pass(tmp_path, monkeypatch, run):
    scenario = _Run(_FakeClock(), monkeypatch)
    scenario.refuse_first_wave = True
    scenario.refuse_until = 6
    remote = run(
        tmp_path, monkeypatch, scenario, hosts=2, cap=None, wait_s=0, retries=2
    )
    attempts = [a for a in scenario.attempts if a[0] == 0]
    assert [a[2] for a in attempts] == [0, 5, 35]
    assert attempts[-1][3]
    assert remote["capacity_retry_passes"] == {"0": 1, "1": 1}


@pytest.mark.parametrize("run", [_corner_run, _deck_run])
def test_early_offer_respects_headroom_floor_and_rechecks(tmp_path, monkeypatch, run):
    scenario = _Run(_FakeClock(), monkeypatch)
    scenario.refuse_until = 31
    scenario.message = _VCPU_REFUSAL
    reads = []

    def headroom(config, runner, within_s):
        reads.append(scenario.clock.now)
        return 32 if len(reads) == 2 else 31

    monkeypatch.setattr(sim_batch_headroom, "_vcpu_headroom", headroom)
    remote = run(tmp_path, monkeypatch, scenario, hosts=2, cap=2, wait_s=0, retries=1)
    assert reads == [60, 75]
    assert [a[2] for a in scenario.attempts if a[0] == 0] == [0, 30, 75]
    rows = remote.get("fleet") or remote["shards"]
    assert rows[0]["capacity_wait"]["attempts"] == 2
    assert rows[0]["capacity_wait"]["waited_s"] == 75


@pytest.mark.parametrize("run", [_corner_run, _deck_run])
def test_last_sibling_finishes_during_headroom_read(tmp_path, monkeypatch, run):
    scenario = _Run(_FakeClock(), monkeypatch)
    scenario.refuse_until = 31
    scenario.message = _VCPU_REFUSAL
    settled = Event()
    finish = sb._CapacityWatch.finished

    def finished(watch, index):
        finish(watch, index)
        if index == 1:
            settled.set()

    def headroom(config, runner, within_s):
        scenario.release.set()
        assert settled.wait(10)
        return 32

    monkeypatch.setattr(sb._CapacityWatch, "finished", finished)
    monkeypatch.setattr(sim_batch_headroom, "_vcpu_headroom", headroom)
    remote = run(tmp_path, monkeypatch, scenario, hosts=2, cap=2, wait_s=0, retries=1)
    # The read returned at 60 s, but the pass ended. The regular 5 s pause
    # follows, with no extra paid launch on the stale reading.
    assert [a[2] for a in scenario.attempts if a[0] == 0] == [0, 30, 65]
    assert remote["capacity_retry_passes"] == {"0": 1, "1": 0}


@pytest.mark.parametrize("run", [_corner_run, _deck_run])
def test_interrupt_during_early_backoff_preserves_the_submission(
    tmp_path, monkeypatch, run
):
    scenario = _Run(_FakeClock(), monkeypatch)
    scenario.refuse_until = 1
    scenario.interrupt = True
    remote = run(
        tmp_path, monkeypatch, scenario, hosts=2, cap=None, wait_s=0, retries=1
    )
    assert remote["interrupted"]
    assert remote["capacity_retry_passes"] == {"0": 0, "1": 0}
    assert len(scenario.attempts) == 2


@pytest.mark.parametrize("run", [_corner_run, _deck_run])
def test_early_refusal_describes_the_offer_not_a_new_wait_budget(
    tmp_path, monkeypatch, capsys, run
):
    scenario = _Run(_FakeClock(), monkeypatch)
    scenario.refuse_until = 71  # refuse at 0, 10 (budget spent) and 70 (early)
    run(tmp_path, monkeypatch, scenario, hosts=3, cap=2, wait_s=10, retries=1)
    first, early = [
        line
        for line in capsys.readouterr().err.splitlines()
        if "launch refused [" in line
    ]
    assert "capacity wait budget of 10s exhausted" in first
    assert "early retry" in early
    assert "wait budget" not in early


def test_runner_refusal_while_corner_retry_waits_for_a_spawn_slot(
    tmp_path, monkeypatch
):
    scenario = _Run(_FakeClock(), monkeypatch)
    scenario.install_poll(monkeypatch)
    observed = Event()
    observe = sb.FleetVersionRefusal.observe
    run = sb._run_subprocess

    def record(refusal, index, result):
        observe(refusal, index, result)
        if refusal.message:
            observed.set()

    def setup(runner):
        corners._refuse_version(runner)
        runner.counts[0] = 1
        scenario.indices = runner.index_of

        @contextmanager
        def spawn_slot(argv, slot):
            if (
                "--apply" in argv
                and runner.index_of[argv[3]] == 0
                and not runner.counts[0]
            ):
                # The retry has recorded "launching". Let shard 1 return exit 87
                # and publish the mismatch before the final admission check.
                scenario.release.set()
                assert observed.wait(10)
            yield

        monkeypatch.setattr(sb.sim_batch_owner, "spawn_slot", spawn_slot)
        monkeypatch.setattr(sb, "_run_subprocess", run)
        monkeypatch.setattr(
            sb.launch_process, "run", lambda argv, timeout, env: runner(argv, timeout)
        )

    monkeypatch.setattr(sb.FleetVersionRefusal, "observe", record)
    monkeypatch.setattr(corners, "_LaunchAwareRunner", _ShardRefusals)
    runner, _, (rows, _, remote) = corners._fleet(
        tmp_path,
        monkeypatch,
        hosts=2,
        max_concurrent=2,
        retries=1,
        clock=scenario.clock,
        setup=setup,
    )
    assert observed.is_set() and scenario.release.is_set()
    assert len(runner.argvs_matching("launch", "--apply")) == 2
    shards = json.loads(
        (tmp_path / "artifacts" / sb.BATCH_SHARDS_FILENAME).read_text()
    )["shards"]
    assert [s["state"] for s in shards] == ["submitted", "launched"]
    assert rows[0]["diagnostics"][0]["runner_code"] == sb.BATCH_RUNNER_MISMATCH_CODE
    assert remote["capacity_retry_passes"] == {"0": 0, "1": 0}


def test_deck_offer_leaves_room_for_a_worker_that_has_yet_to_acquire():
    slots = sim_decks_reattach.JobSlots(cap=4, followed=1, occupied=1)
    # Two slots free, but the second active future has yet to take its slot.
    assert slots.reserve_spare(active=2)
    assert not slots.reserve_spare(active=3)
    slots.release(lambda: True)  # the retry timed out while still running
    assert not slots.reserve_spare(active=2)
    slots.release()  # the followed job finished
    assert slots.reserve_spare(active=1)


@pytest.mark.parametrize("held", [1, 2])
def test_deck_retry_respects_slots_kept_after_poll_timeout(tmp_path, monkeypatch, held):
    """With two slots retained, d3 and d4 must get the last slot in turn.
    With one retained, d2 can retry as soon as d3 finishes while d1 runs."""
    fleet, clock = decks._fleet(monkeypatch)
    request = _request(
        tmp_path,
        count=3 + held,
        max_units_per_job=1,
        max_concurrent_jobs=3,
        capacity_wait_s=0,
        capacity_retries=1,
    )
    fleet.launcher.refuse = decks._refuse_shard(fleet, ["d2"], refusals=1)
    collecting, release, retried = Event(), Event(), Event()
    wait = futures.wait

    def poll(config, job_id, **kwargs):
        (unit,) = _staged_ids(fleet.specs[job_id])
        if unit in ("d0", "d1")[:held]:
            # Keep the initial three workers occupied until d2 is refused.
            assert fleet.settled[2].wait(10)
            fleet.statuses[job_id] = {"state": "running"}
            raise sb.BatchPollTimeout("still running", last_state="running")
        if unit == "d1":
            assert retried.wait(10)
        elif unit == "d2":
            retried.set()
        else:
            collecting.set()
            assert release.wait(10)
        return fleet.poll(config, job_id)

    def tick(fs, timeout=None, **kwargs):
        if len(fs) == 2 and clock.now == 0:
            assert collecting.wait(10)
            clock.sleep(30)
            timeout = 0
        elif clock.now >= 30:
            # The offer came due with all three slots occupied. Release one.
            release.set()
        return wait(fs, timeout=timeout, **kwargs)

    monkeypatch.setattr(sb, "poll_status", poll)
    monkeypatch.setattr(futures, "wait", tick)
    report = _run(tmp_path, request)
    assert report["passed"] == 3
    assert len(fleet.launcher.attempts) == 3 + held
    assert retried.is_set()
    counts = report["environment"]["remote"]["capacity_retry_passes"]
    assert counts["2"] == (1 if held == 2 else 0)


@pytest.mark.skipif(os.name != "posix", reason="POSIX process supervision")
def test_signal_stops_deck_offer_headroom_command(tmp_path, monkeypatch):
    scenario = _Run(_FakeClock(), monkeypatch)
    scenario.refuse_until = 61
    scenario.message = _VCPU_REFUSAL
    read = decks._Fleet.read
    run = sb._run_subprocess
    finished = tmp_path / "status-finished"

    def status(self, argv, timeout_s):
        if argv[1:3] != ["status", "--json"] or current_thread() is not main_thread():
            return read(self, argv, timeout_s)
        # Signal only the client. Without supervision this command keeps the
        # dispatcher blocked until it writes the marker and exits.
        scenario.interrupt = True
        command = (
            "import os, pathlib, signal, sys, time\n"
            "os.kill(int(sys.argv[1]), signal.SIGINT)\n"
            "time.sleep(3)\n"
            "pathlib.Path(sys.argv[2]).touch()\n"
        )
        try:
            return run(
                [sys.executable, "-c", command, str(os.getpid()), str(finished)],
                timeout_s,
            )
        finally:
            scenario.release.set()

    monkeypatch.setattr(decks._Fleet, "read", status)
    remote = _deck_run(
        tmp_path, monkeypatch, scenario, hosts=2, cap=2, wait_s=0, retries=1
    )
    assert remote["interrupted"]
    assert not finished.exists()
    assert remote["capacity_retry_passes"] == {"0": 0, "1": 0}
    assert [a[2] for a in scenario.attempts if a[0] == 0] == [0, 30]
