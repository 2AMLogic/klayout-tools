"""Slots kept by jobs that may still run: what frees one, the wait they add to
the retry passes, and how a deck left without one is reported (#12554)."""

from __future__ import annotations

import json
from concurrent import futures
from threading import current_thread

import pytest

import test_sim_batch_capacity_retry as corners
import test_sim_decks_split_capacity as decks
from helpers.subprocess_fakes import fake_completed
from klayout_tools import sim_batch as sb
from klayout_tools.sim_batch_capacity_retry import CapacityRetryPasses
from test_sim_batch import _FakeClock
from test_sim_batch_capacity_live_jobs import _intercept, _Outliving, _SiblingStops
from test_sim_batch_capacity_offers import _corner_run, _deck_run, _Run
from test_sim_batch_fleet_status import AT, instance, inventory


class _Unseen(_Run):
    """The client stops waiting for shard 2's job, which left no status and no
    ``job.json``, while shard 1 runs. ``listing`` answers the inventory read of
    its slot check. The job is gone only if ``gone``."""

    def __init__(self, monkeypatch, listing, gone):
        super().__init__(_FakeClock(), monkeypatch)
        self.refuse_until = 1
        self.unfinished = 1
        self.listing, self.gone = listing, gone
        self.checker = None
        self.checks = 0
        wait = futures.wait

        def tick(fs, timeout=None, **kwargs):
            if timeout is None and self.clock.now >= 30 and len(fs) == 1:
                self.release.set()  # the offer is due, but found no slot
            return wait(fs, timeout=timeout, **kwargs)

        monkeypatch.setattr(futures, "wait", tick)

    def install_poll(self, monkeypatch):
        super().install_poll(monkeypatch)
        poll = sb.poll_status

        def gives_up(config, job_id, **kwargs):
            if self.indices[job_id] != 2:
                return poll(config, job_id, **kwargs)
            assert self.running.wait(10)
            self.checker = current_thread()
            if self.gone:
                self.completed.append(2)
            raise sb.BatchPollTimeout("still running", last_state="running")

        monkeypatch.setattr(sb, "poll_status", gives_up)
        monkeypatch.setattr(
            sb, "job_exists", lambda config, job_id, **kwargs: self.indices[job_id] != 2
        )

    def answer(self, argv, timeout_s):
        if self.checker is not current_thread():
            return None
        status = next((a for a in argv if a.endswith("/status.json")), None)
        if status and self.indices.get(status.split("/")[-2]) == 2:
            return fake_completed(returncode=1, stderr="NoSuchKey")
        if argv[1:3] == ["status", "--json"]:
            self.checker = None
            self.checks += 1
            return self.listing
        return None


@pytest.mark.parametrize("run", [_corner_run, _deck_run])
@pytest.mark.parametrize(
    ("listing", "gone"),
    [
        (fake_completed(returncode=1, stderr="throttled"), False),
        (fake_completed(json.dumps(inventory(instance("i-1", None, AT)))), False),
        (fake_completed(json.dumps(inventory())), True),
    ],
    ids=["unreadable", "instance-without-a-job-id", "not-listed"],
)
def test_only_an_inventory_without_the_job_frees_the_slot_of_one_with_no_files(
    tmp_path, monkeypatch, run, listing, gone
):
    scenario = _Unseen(monkeypatch, listing, gone)
    _intercept(monkeypatch, scenario, scenario.answer)
    remote = run(tmp_path, monkeypatch, scenario, hosts=3, cap=2, wait_s=0, retries=1)
    assert scenario.checks == 1
    live = [n - len(done) for n, (_, done) in enumerate(scenario.launches, start=1)]
    assert len(live) == 3 and max(live) == 2, scenario.launches
    # A freed slot takes the early offer. A kept one leaves it to the next pass.
    at = [a[2] for a in scenario.attempts if a[0] == 0]
    assert at == ([0, 30] if gone else [0, 35])
    assert remote["capacity_retry_passes"] == {"0": int(not gone), "1": 0, "2": 0}


def test_a_refused_deck_left_without_a_slot_is_reported_as_submitted(
    tmp_path, monkeypatch
):
    scenario = _SiblingStops(
        monkeypatch, sb.BatchPollTimeout("still running", last_state="running")
    )
    scenario.refuse_until = 1
    scenario.unfinished = 2
    scenario.release.set()
    running = fake_completed(json.dumps({"state": "running"}))
    _intercept(
        monkeypatch,
        scenario,
        lambda argv, timeout_s: (
            running if scenario.gave_up and scenario.reads_sibling(argv) else None
        ),
    )
    _deck_run(tmp_path, monkeypatch, scenario, hosts=2, cap=1, wait_s=0, retries=1)
    assert [index for index, _ in scenario.launches] == [1]
    (diagnostic,) = scenario.report["units"][0]["diagnostics"]
    assert diagnostic["code"] == "batch_concurrency_held"
    assert diagnostic["message"].startswith("submitted but not launched: ")
    (shard_map,) = tmp_path.rglob(sb.BATCH_SHARDS_FILENAME)
    mapped = json.loads(shard_map.read_text())["shards"][0]["state"]
    assert decks._shards(scenario.report)[0]["state"] == mapped == "submitted"


def test_a_kept_slot_serializes_the_waits_of_the_retry_passes(tmp_path, monkeypatch):
    """The worst case of ``docs/cli/sim.md``: two shards refused for good share
    the one slot that a job outliving its poll leaves of a cap of two."""
    clock = _FakeClock()
    fleet = _Outliving(3, 0, 0)
    fleet.counts = {1: float("inf"), 2: float("inf")}
    fleet.outlived.add(0)
    begun = []
    begin = CapacityRetryPasses.begin

    def poll(config, job_id, **kwargs):
        raise sb.BatchPollTimeout("still running", last_state="running")

    def note(passes, *args):
        begun.append(clock.now)
        begin(passes, *args)

    monkeypatch.setattr(corners, "_LaunchAwareRunner", lambda: fleet)
    monkeypatch.setattr(CapacityRetryPasses, "begin", note)
    _, _, (rows, _, remote) = corners._fleet(
        tmp_path,
        monkeypatch,
        hosts=3,
        max_concurrent=2,
        retries=None,
        wait_s=10,
        clock=clock,
        setup=lambda runner: monkeypatch.setattr(sb, "poll_status", poll),
    )
    assert corners._lost(rows) == [True] * 3
    assert remote["capacity_retry_passes"] == {"0": 0, "1": 3, "2": 3}
    assert clock.now - begun[0] == 35 + 6 * 10
