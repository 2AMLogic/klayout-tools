"""What a batch set learns while it settles a timed-out paid launch (#12638).

The inventory and status reads that follow the timeout can outlast the launch
budget. The real CLI runs against a fake fleet."""

import json
import subprocess
import threading
from pathlib import Path
from types import SimpleNamespace

import jsonschema
import pytest

from helpers.subprocess_fakes import fake_completed
from klayout_tools import sim_set, sim_set_runtime
from klayout_tools.cli import main
from klayout_tools.sim_batch_observer import FleetAllocations, current_job_observer
from test_sim_batch import _CAPACITY_REFUSAL, _config, _status, job_id_of
from test_sim_batch_fleet_status import AT, instance, inventory
from test_sim_set_shard_grace import _FakeClock
from test_sim_set_stall_retry import SET_SCHEMA_PATH, _fast_scan, _shards
from test_sim_set_withdrawal import _NoStatusFleet
from test_sim_set_withdrawal_races import _setup

BUDGET_S = 600
_MISSING = fake_completed(returncode=1, stderr="NoSuchKey")


class _TimedOutLaunch(_NoStatusFleet):
    """The first paid launch times out, before the member is abandoned or after.

    ``probe`` is the status read that settles it: ``None`` for a missing status,
    ``"blocked"`` for one that outlasts the set, or a state, after which the next
    read blocks instead."""

    def __init__(self, clock, *, probe, after_stall=False):
        super().__init__()
        self.clock = clock
        self.probe = probe
        self.after_stall = after_stall
        self.jobs = []
        self.reads = 0
        self.abandoned = threading.Event()
        self.ended = threading.Event()

    def __call__(self, argv, timeout):
        if "launch" in argv and "--apply" in argv:
            self.jobs.append(argv[3])
            if len(self.jobs) == 1:
                if self.after_stall:
                    self.clock.now += BUDGET_S + 1
                    assert self.abandoned.wait(10)
                raise subprocess.TimeoutExpired(argv, timeout)
        if argv[-2].endswith("/status.json") and job_id_of(argv[-2]) in self.jobs[:1]:
            return self._first_status()
        if argv[1:3] == ["status", "--json"] or len(self.jobs) < 2:
            return super().__call__(argv, timeout)
        return super(_NoStatusFleet, self).__call__(argv, timeout)

    def _first_status(self):
        if current_job_observer() is None:  # the slot watcher
            self.clock.now += BUDGET_S + 1
            return _MISSING
        self.reads += 1
        if self.reads == 1 and self.probe != "blocked":
            return fake_completed(_status(self.probe)) if self.probe else _MISSING
        for _ in range(1000):
            if self.ended.wait(0.02):
                break
            if self.probe != "done":  # which admits a job with its own budget
                self.clock.now += BUDGET_S + 1
        return fake_completed(_status("cancelled"))


def _observe_finish(monkeypatch, fleet):
    finish = sim_set_runtime._MemberScheduler._finish

    def observe_finish(scheduler, index, code, message):
        finish(scheduler, index, code, message)
        fleet.abandoned.set()

    monkeypatch.setattr(sim_set_runtime._MemberScheduler, "_finish", observe_finish)


def _run_cli(tmp_path, monkeypatch, capsys, fleet, *flags, budget=True):
    """Two single-job requests on one slot."""
    path = _setup(tmp_path, monkeypatch, fleet, poll_timeout=5000)
    sibling = tmp_path / "sibling.json"
    sibling.write_text((tmp_path / "request.json").read_text())
    _fast_scan(monkeypatch, fleet.clock)
    monkeypatch.setattr(sim_set_runtime, "time", SimpleNamespace(monotonic=fleet.clock))
    _observe_finish(monkeypatch, fleet)
    out = tmp_path / "out"
    report = out / "set.json"
    wait = ["--wait-for-capacity", str(BUDGET_S)] if budget else []
    try:
        main(
            [
                "sim", "--batch-set", path, str(sibling), "-o", str(out),
                "--max-in-flight", "1", *wait, "--report-out", str(report),
                "--format", "text", *flags,
            ]
        )  # fmt: skip
    finally:
        fleet.ended.set()
    envelope = json.loads(report.read_text())
    jsonschema.validate(envelope, json.loads(SET_SCHEMA_PATH.read_text()))
    manifest = json.loads((out / sim_set.MANIFEST_FILENAME).read_text())
    for entry, row in zip(envelope["requests"], manifest["requests"], strict=True):
        assert row["job_ids"] == entry["job_ids"]
        assert row["job_id"] == entry["job_id"]
    return *envelope["requests"], capsys.readouterr().out


def _assert_status_check_only(job, text, *entries):
    for entry in entries:
        assert entry["error"]["code"] == "not_launched", entry
        assert f"--job-status {job}" in entry["error"]["message"]
        assert "still pending" not in entry["error"]["message"]
    assert "--cancel" not in text


@pytest.mark.parametrize("after_stall", [False, True], ids=["before", "after"])
def test_blocked_probe_does_not_suspend_the_launch_budget(
    tmp_path, monkeypatch, capsys, after_stall
):
    """The job may still start, so its slot admits no second paid launch."""
    fleet = _TimedOutLaunch(_FakeClock(), probe="blocked", after_stall=after_stall)
    first, second, text = _run_cli(tmp_path, monkeypatch, capsys, fleet)
    (job,) = fleet.jobs
    assert first["job_ids"] == [job] and second["job_ids"] == []
    assert _shards(first) == {job: "pending"}
    _assert_status_check_only(job, text, first, second)


@pytest.mark.parametrize("flags", [(), ("--capacity-retries", "1")])
def test_unconfirmed_launch_keeps_its_id_and_its_slot(
    tmp_path, monkeypatch, capsys, flags
):
    """The reads ended within the budget and found nothing."""
    fleet = _TimedOutLaunch(_FakeClock(), probe=None)
    first, second, text = _run_cli(tmp_path, monkeypatch, capsys, fleet, *flags)
    (job,) = fleet.jobs
    assert first["error"]["code"] == "batch_launch_unknown"
    assert first["job_ids"] == [job] and first["job_id"] == job
    assert second["error"]["code"] == "not_launched" and second["job_ids"] == []
    assert f"--job-status {job}" in second["error"]["message"]
    assert "--cancel" not in second["error"]["message"]


def test_without_a_budget_an_unconfirmed_launch_does_not_end_the_queue(
    tmp_path, monkeypatch, capsys
):
    """Nothing would bound the wait for its slot."""
    fleet = _TimedOutLaunch(_FakeClock(), probe=None)
    first, second, _ = _run_cli(tmp_path, monkeypatch, capsys, fleet, budget=False)
    assert first["error"]["code"] == "batch_launch_unknown"
    assert [first["job_id"], second["job_id"]] == fleet.jobs
    assert second["error"] is None and second["report"]


@pytest.mark.parametrize("state", ["done", "running", "interrupted"])
def test_state_read_while_settling_a_launch_is_reported(
    tmp_path, monkeypatch, capsys, state
):
    """The next read blocks, so this one is all the set sees of the job. Only a
    job that ended frees the slot, with its output still uncollected."""
    fleet = _TimedOutLaunch(_FakeClock(), probe=state, after_stall=True)
    first, second, text = _run_cli(tmp_path, monkeypatch, capsys, fleet)
    job, *replacements = fleet.jobs
    assert first["job_ids"] == [job] and _shards(first) == {job: state}
    assert first["report"] is None and first["expected_report"]
    (shard,) = first["shards"]
    assert shard["interrupted_observations"] == (state == "interrupted")
    assert f"shard {job}: {state}" in text
    if state == "done":
        assert second["error"] is None and second["job_ids"] == replacements
        _assert_status_check_only(job, text, first)
    else:
        assert not replacements and second["job_ids"] == []
        _assert_status_check_only(job, text, first, second)


def test_one_interruption_seen_by_the_probe_and_the_poll_counts_once():
    tracker = sim_set_runtime._ShardTracker()
    tracker.on_job("job")
    for state in ("interrupted", "interrupted", "running", "interrupted"):
        tracker.on_state("job", state)
    assert tracker.summary(None)[0]["interrupted_observations"] == 2
    tracker.on_job("late")
    tracker.close()
    tracker.on_launch_timeout("late", "interrupted")
    assert tracker.held_job() == "late"
    tracker.on_state("late", "interrupted")
    assert tracker.summary(None)[1]["interrupted_observations"] == 1


class _SiblingInventory(_NoStatusFleet):
    """The fleet refuses A and lets it be withdrawn. Its replacement B stays in
    the paid launch until the set ends. Meanwhile the sibling's own pending job
    makes it read the inventory, which lists an instance for B."""

    def __init__(self):
        super().__init__()
        self.jobs = []  # A, then B
        self.sibling = None
        self.sibling_launched = threading.Event()
        self.listed = threading.Event()
        self.launching = threading.Event()
        self.abandoned = threading.Event()
        self.ended = threading.Event()

    def __call__(self, argv, timeout):
        observer = current_job_observer()
        by_sibling = observer is not None and observer.label.endswith("sibling.json")
        if "launch" in argv and "--apply" in argv:
            return self._launch(argv[3], by_sibling)
        if argv[1:3] == ["status", "--json"]:
            rows = []
            if by_sibling:
                assert self.launching.wait(10)
                rows = [instance("i", job, AT) for job in (self.jobs[1], self.sibling)]
                self.listed.set()
            return fake_completed(json.dumps(inventory(*rows)))
        if argv[-2].endswith("/status.json"):
            if job_id_of(argv[-2]) != self.sibling:
                return _MISSING
            over = self.listed.is_set() and self.abandoned.is_set()
            return fake_completed(_status("done" if over else "pending"))
        return super(_NoStatusFleet, self).__call__(argv, timeout)

    def _launch(self, job, by_sibling):
        if by_sibling:
            self.sibling = job
            self.sibling_launched.set()
            return fake_completed()
        if job not in self.jobs:
            self.jobs.append(job)
        if len(self.jobs) == 1:
            # Launches run one at a time after a refusal, and B never returns.
            assert self.sibling_launched.wait(10)
            return fake_completed(returncode=75, stderr=_CAPACITY_REFUSAL)
        self.launching.set()
        assert self.ended.wait(20)
        return fake_completed(returncode=1, stderr="stopped")


@pytest.mark.parametrize("region", [None, "us-west-2"], ids=["same", "different"])
def test_a_job_listed_by_a_sibling_is_not_offered_for_cancellation(
    tmp_path, monkeypatch, region
):
    """B's own worker is blocked, so only the sibling saw the instance. A
    listing from another region says nothing about B."""
    fleet = _SiblingInventory()
    path = Path(_setup(tmp_path, monkeypatch, fleet, poll_timeout=10))
    request = json.loads(path.read_text())
    if region:
        request["batch"]["region"] = region
    sibling = tmp_path / "sibling.json"
    sibling.write_text(json.dumps(request))
    _observe_finish(monkeypatch, fleet)
    try:
        envelope = sim_set.run_sim_set(
            [str(path), str(sibling)],
            outdir=str(tmp_path / "out"),
            max_in_flight=2,
            capacity_wait_s=0.15,
            capacity_retries=1,
            sleep=lambda _: None,
        )
    finally:
        fleet.ended.set()
    first, second = envelope["requests"]
    withdrawn, job = fleet.jobs
    assert second["error"] is None and second["job_ids"] == [fleet.sibling]
    assert _shards(first) == {withdrawn: "cancelled", job: "pending"}
    assert first["error"]["code"] == "not_launched"
    message = first["error"]["message"]
    assert f"--job-status {job}" in message
    assert ("confirmed an allocation" in message) is (region is None)
    assert (f"--cancel {job}" in message) is (region is not None)


def test_snapshot_does_not_wait_for_a_siblings_allocation_record(tmp_path):
    """Recording a sighting writes files under the inventory lock."""
    config = _config(tmp_path)
    allocations = FleetAllocations()
    owner, peer = (
        sim_set_runtime._ShardTracker(inventory=allocations) for _ in range(2)
    )
    owner.on_job("late")
    owner.on_inventory(config, set())
    writing, release = threading.Event(), threading.Event()

    def write():
        writing.set()
        assert release.wait(20)

    allocations.when_listed(config, "late", write)
    writer = threading.Thread(target=peer.on_inventory, args=(config, {"late"}))
    snapshots = []
    reader = threading.Thread(target=lambda: snapshots.append(owner.snapshot()))
    writer.start()
    try:
        assert writing.wait(10)
        reader.start()
        reader.join(10)
        assert snapshots and "confirmed an allocation" in snapshots[0].evidence("late")
    finally:
        release.set()
        writer.join(10)
        reader.join(10)
