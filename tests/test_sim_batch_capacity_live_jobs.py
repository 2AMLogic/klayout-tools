"""Early capacity offers beside live jobs, and signals during their reads (#12554)."""

from __future__ import annotations

import json
import os
import sys
from concurrent import futures
from threading import Event, current_thread, main_thread

import pytest

import test_sim_batch_capacity_retry as corners
import test_sim_decks_split_capacity as decks
from helpers.subprocess_fakes import fake_completed
from klayout_tools import sim_batch as sb
from test_sim_batch import _VCPU_REFUSAL, _FakeClock
from test_sim_batch_capacity_offers import _corner_run, _deck_run, _Run
from test_sim_batch_capacity_provenance import _ShardRefusals


class _LiveJobs(_ShardRefusals):
    """Count the jobs holding an instance. Shard 1 is refused once. Shard 0's
    poll gives up with its job in ``state`` while shard 2 runs."""

    state = "running"

    def __init__(self):
        super().__init__()
        self.counts[1] = 1
        self.live = set()
        self.peaks = []
        self.polling, self.gave_up, self.release = Event(), Event(), Event()

    def __call__(self, argv, timeout_s):
        result = super().__call__(argv, timeout_s)
        if "--apply" in argv and result.returncode == 0:
            self.live.add(self.index_of[argv[argv.index("--job") + 1]])
            self.peaks.append(len(self.live))
        path = next((a for a in argv if a.endswith("/status.json")), None)
        if path and self.index_of[path.split("/")[-2]] == 0:
            return fake_completed(json.dumps({"state": self.state}))
        return result

    def poll(self, config, job_id, **kwargs):
        index = self.index_of[job_id]
        if index == 0:
            assert self.polling.wait(10)
            if self.state == "done":  # just after the last status the poll saw
                self.live.discard(0)
            raise sb.BatchPollTimeout("still running", last_state="running")
        if index == 2:
            self.polling.set()
            assert self.release.wait(10)
        self.release.set()
        self.live.discard(index)
        return {"state": "done", "exit_code": "0"}


@pytest.mark.parametrize("state", ["running", "done"])
def test_corner_retry_counts_a_job_that_outlives_its_poll(tmp_path, monkeypatch, state):
    """Under a cap of two, refused shard 1 can only launch beside shard 2 if
    shard 0's job has really ended."""
    clock = _FakeClock()
    fleet = []
    finish = sb._CapacityWatch.finished
    wait = futures.wait

    def finished(watch, index):
        finish(watch, index)
        if index == 0:
            fleet[0].gave_up.set()

    def tick(fs, timeout=None, **kwargs):
        if timeout and fleet[0].gave_up.is_set() and not fleet[0].release.is_set():
            clock.sleep(timeout)
            timeout = 0
        elif clock.now >= 30 and len(fs) == 1:
            fleet[0].release.set()  # the offer came due, but shard 2 runs alone
        return wait(fs, timeout=timeout, **kwargs)

    def setup(runner):
        fleet.append(runner)
        monkeypatch.setattr(sb, "poll_status", runner.poll)

    monkeypatch.setattr(_LiveJobs, "state", state)
    monkeypatch.setattr(corners, "_LaunchAwareRunner", _LiveJobs)
    monkeypatch.setattr(sb._CapacityWatch, "finished", finished)
    monkeypatch.setattr(futures, "wait", tick)
    runner, _, (rows, _, remote) = corners._fleet(
        tmp_path,
        monkeypatch,
        hosts=3,
        max_concurrent=2,
        retries=1,
        clock=clock,
        setup=setup,
    )
    assert len(runner.peaks) == 3 and max(runner.peaks) == 2
    assert corners._lost(rows) == [True, False, False]
    passes = {"0": 0, "1": int(state == "running"), "2": 0}
    assert remote["capacity_retry_passes"] == passes


def _interrupt_client(scenario, run, marker, timeout_s):
    """Answer a fleet read with a real command that signals only the client.
    Unless a stop ends it, its caller is blocked until it writes ``marker``."""
    command = (
        "import os, pathlib, signal, sys, time\n"
        "os.kill(int(sys.argv[1]), signal.SIGINT)\n"
        "time.sleep(3)\n"
        "pathlib.Path(sys.argv[2]).touch()\n"
    )
    try:
        return run(
            [sys.executable, "-c", command, str(os.getpid()), str(marker)], timeout_s
        )
    finally:
        scenario.release.set()
        scenario.interrupt = True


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
        return _interrupt_client(scenario, run, finished, timeout_s)

    monkeypatch.setattr(decks._Fleet, "read", status)
    remote = _deck_run(
        tmp_path, monkeypatch, scenario, hosts=2, cap=2, wait_s=0, retries=1
    )
    assert remote["interrupted"]
    assert not finished.exists()
    assert remote["capacity_retry_passes"] == {"0": 0, "1": 0}
    assert [a[2] for a in scenario.attempts if a[0] == 0] == [0, 30]


@pytest.mark.skipif(os.name != "posix", reason="POSIX process supervision")
@pytest.mark.parametrize(
    ("run", "verb", "target", "nth"),
    [
        # The first read of its status describes the refusal.
        (_corner_run, "cp", "/status.json", 1),
        (_corner_run, "head-object", "/job.json", 1),
        (_corner_run, "cp", "/job.json", 1),
        (_corner_run, "cp", "/status.json", 2),
        (_deck_run, "cp", "/status.json", 1),
        (_deck_run, "status", "--json", 1),
    ],
)
def test_signal_stops_the_reads_between_a_refusal_and_its_early_retry(
    tmp_path, monkeypatch, capsys, run, verb, target, nth
):
    scenario = _Run(_FakeClock(), monkeypatch)
    scenario.refuse_until = 1
    subprocess_run = sb._run_subprocess
    marker = tmp_path / "read-finished"
    reads = []

    def interrupted_read(argv, timeout_s):
        refused = [job for index, job, *_ in scenario.attempts if index == 0]
        if (
            not refused
            or verb not in argv
            or not any(arg.endswith(target) for arg in argv)
            or not (target == "--json" or refused[0] in " ".join(argv))
        ):
            return None
        reads.append(current_thread())
        if len(reads) != nth:
            return None
        return _interrupt_client(scenario, subprocess_run, marker, timeout_s)

    scenario.read = interrupted_read
    fleet_read = decks._Fleet.read
    monkeypatch.setattr(
        decks._Fleet,
        "read",
        lambda self, argv, timeout_s: (
            interrupted_read(argv, timeout_s) or fleet_read(self, argv, timeout_s)
        ),
    )
    remote = run(tmp_path, monkeypatch, scenario, hosts=2, cap=2, wait_s=0, retries=1)
    assert len(reads) >= nth and main_thread() not in reads
    assert not marker.exists()
    assert remote["interrupted"]
    assert [a[2] for a in scenario.attempts if a[0] == 0] == [0]
    (shard_map,) = tmp_path.rglob(sb.BATCH_SHARDS_FILENAME)
    assert json.loads(shard_map.read_text())["shards"][0]["state"] == "submitted"
    err = capsys.readouterr().err
    assert "Cannot confirm" not in err and "cannot look up" not in err
