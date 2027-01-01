"""A spent capacity budget can recover in the same pass (#12554)."""

from __future__ import annotations

from concurrent import futures
from threading import Event
from unittest.mock import Mock

import pytest

import test_sim_batch_capacity_retry as corners
import test_sim_decks_split_capacity as decks
from helpers.subprocess_fakes import fake_completed
from klayout_tools import sim_batch as sb
from klayout_tools import sim_batch_headroom, sim_batch_launch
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
