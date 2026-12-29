"""Grace windows for new shards of an abandoned batch member, and the
job-registration and worker-claim races around an abandoned member
(issue #8567)."""

import json
import os
import threading

import pytest

from klayout_tools import sim_set, sim_set_runtime
from klayout_tools.sim_batch_observer import current_job_observer
from klayout_tools.sim_set_runtime import (
    _Manifest,
    _MemberScheduler,
    _ShardTracker,
    _unfinished_entry,
)
from test_sim_batch import _fake_report
from test_sim_set_stall_retry import queued_probe  # noqa: F401


class _FakeClock:
    """Injectable monotonic clock for scheduler unit tests (issue #6324)."""

    def __init__(self, start: float = 1000.0) -> None:
        self.now = start

    def __call__(self) -> float:
        return self.now


def _scheduler(tmp_path, clock, members=2, run_member=None):
    paths = [f"/fake/req{i}.json" for i in range(members)]
    manifest = _Manifest(str(tmp_path / "set-manifest.json"), paths, paths)
    sched = _MemberScheduler(
        paths,
        manifest,
        launch_budget=10.0,
        poll_interval_s=0.01,
        run_member=run_member or (lambda index, tracker: {}),
    )
    sched.trackers = [_ShardTracker(clock=clock) for _ in sched.paths]
    return sched


def _abandon_first(sched, clock, job_id):
    """Scan-abandon member 0 the way ``_scan_stalled`` does at the first scan
    past its budget: the held job has been ``pending`` one full window."""
    tracker = sched.trackers[0]
    tracker.on_job(job_id)  # accepted at the clock's start
    clock.now += 10.5
    sched.abandoned.add(0)
    sched.abandoned_at[0] = clock.now
    sched.results[0] = {"index": 0}
    sched.pending = [1]


def test_termination_keeps_one_window_after_the_abandonment(tmp_path, monkeypatch):
    """Issue #6324: the job already held when its member is abandoned is
    stalled by its own ``since`` at that very moment, so the termination test
    must floor its window at the abandonment -- otherwise the documented one
    more ``--wait-for-capacity`` window after the abandonment collapses to
    zero and the remaining members are dropped on the abandonment scan."""
    clock = _FakeClock()
    monkeypatch.setattr(sim_set_runtime.time, "monotonic", clock)
    sched = _scheduler(tmp_path, clock)
    _abandon_first(sched, clock, "job-held")

    def admit():
        with sched.cond:
            sched._admit_replacements(10.0)

    admit()
    assert sched.pending == [1]  # inside the window: nothing terminated
    clock.now += 10.5  # one budget past the abandonment
    admit()
    assert sched.pending == []
    assert sched.results[1]["error"]["code"] == sim_set.NOT_LAUNCHED_CODE
    assert "job-held" in sched.results[1]["error"]["message"]
    assert sched.results[1]["job_ids"] == []


def test_new_shard_of_abandoned_member_gets_its_own_grace_window(tmp_path, monkeypatch):
    """Issue #6324 case 1: an abandoned multi-shard member's worker keeps
    submitting shards and each registers as ``pending``. A shard accepted long
    after the abandonment must not satisfy the termination test by inheritance
    -- it gets a full grace window from its own acceptance."""
    clock = _FakeClock()
    monkeypatch.setattr(sim_set_runtime.time, "monotonic", clock)
    sched = _scheduler(tmp_path, clock)
    tracker = sched.trackers[0]
    _abandon_first(sched, clock, "job-s1")
    tracker.on_state("job-s1", "running")  # the fleet eventually launched it
    clock.now = 1100.0  # long past the abandonment
    tracker.on_job("job-s2")  # the worker submitted the next shard

    def admit():
        with sched.cond:
            sched._admit_replacements(10.0)

    admit()
    assert sched.pending == [1]  # transient shard: no termination
    clock.now = 1110.5  # job-s2 pending past its own window
    admit()
    assert sched.pending == []
    assert sched.results[1]["error"]["code"] == sim_set.NOT_LAUNCHED_CODE
    assert "job-s2" in sched.results[1]["error"]["message"]


def test_termination_rearms_for_a_shard_accepted_after_the_gate_reopens(
    tmp_path, monkeypatch
):
    """Issue #6324 case 2: once the held job launches, a later shard of the
    long-abandoned member going ``pending`` must get a full grace window
    instead of inheriting the already-expired one (zero grace)."""
    clock = _FakeClock()
    monkeypatch.setattr(sim_set_runtime.time, "monotonic", clock)
    sched = _scheduler(tmp_path, clock)
    tracker = sched.trackers[0]
    _abandon_first(sched, clock, "job-held")

    def admit():
        with sched.cond:
            sched._admit_replacements(10.0)

    clock.now = 1015.0  # halfway into the held job's post-abandonment window
    admit()
    assert sched.pending == [1]
    tracker.on_state("job-held", "running")  # launched: the gate reopens
    clock.now = 1200.0  # much later, a new shard of the abandoned member
    tracker.on_job("job-s2")
    admit()
    assert sched.pending == [1]  # full grace from 1200: nothing terminated
    clock.now = 1210.5
    admit()
    assert sched.pending == []
    assert "job-s2" in sched.results[1]["error"]["message"]


def _frozen_member(tmp_path, tracker, code=sim_set.NOT_LAUNCHED_CODE, recorded=()):
    """Finalize member 0 while ``tracker`` has seen a job the manifest has not
    recorded -- the stall landed between the tracker's sighting and the
    manifest write -- after ``recorded`` went through the real submit hook.
    Returns the manifest, the returned entry and the entry left on disk."""
    manifest = _Manifest(
        str(tmp_path / "set-manifest.json"), ["a.json"], [str(tmp_path)]
    )
    record = sim_set._record_job(manifest, 0)
    for job_id in recorded:
        record(job_id)
    entry = _unfinished_entry(0, "a.json", tracker, manifest, code, "stalled")
    on_disk = json.loads((tmp_path / "set-manifest.json").read_text())["requests"][0]
    return manifest, entry, on_disk


def test_unfinished_entry_keeps_a_job_the_manifest_never_recorded(tmp_path):
    """Issue #8567 race 1: the tracker saw the member's job before the
    manifest recorded it. The frozen entry and ``set-manifest.json`` must
    both still name it, with the recovery path a ``not_launched`` entry
    carries for a job it holds."""
    tracker = _ShardTracker()
    tracker.on_job("job-req0")
    _, entry, on_disk = _frozen_member(tmp_path, tracker)
    assert entry["job_ids"] == ["job-req0"]
    assert entry["job_id"] == "job-req0"
    assert entry["expected_report"] == os.path.join(
        str(tmp_path), sim_set.REPORT_FILENAME
    )
    assert [shard["job_id"] for shard in entry["shards"]] == ["job-req0"]
    assert on_disk["job_ids"] == ["job-req0"]
    assert on_disk["job_id"] == "job-req0"
    assert on_disk["error_code"] == sim_set.NOT_LAUNCHED_CODE


def test_unfinished_entry_keeps_a_shard_seen_only_through_its_state(tmp_path):
    """A shard first observed through ``on_state`` -- never announced through
    ``on_job`` -- is as much the member's job as an announced one."""
    tracker = _ShardTracker()
    tracker.on_state("job-shard", "running")
    _, entry, on_disk = _frozen_member(tmp_path, tracker)
    assert entry["job_ids"] == ["job-shard"]
    assert entry["job_id"] == "job-shard"
    assert on_disk["job_ids"] == ["job-shard"]
    assert on_disk["job_id"] == "job-shard"


def test_unfinished_entry_merges_tracker_ids_in_first_sight_order(tmp_path):
    """The manifest's own ids come first and the tracker's unseen ones follow
    in first-sight order; a second id withdraws the single ``job_id``. The
    freeze stays final: the abandoned worker's later writes are ignored, on
    disk as in memory."""
    tracker = _ShardTracker()
    tracker.on_job("job-s1")
    tracker.on_job("job-s2")
    manifest, entry, on_disk = _frozen_member(tmp_path, tracker, recorded=["job-s1"])
    assert entry["job_ids"] == ["job-s1", "job-s2"]
    assert entry["job_id"] is None
    assert on_disk["job_ids"] == ["job-s1", "job-s2"]
    assert on_disk["job_id"] is None
    frozen = dict(on_disk)
    manifest.update(0, status="done", job_id="job-late")
    manifest.append_job(0, "job-late")
    assert manifest.job_ids(0) == ["job-s1", "job-s2"]
    reread = json.loads((tmp_path / "set-manifest.json").read_text())["requests"][0]
    assert reread == frozen


def test_interrupted_unfinished_entry_keeps_tracker_ids_without_recovery_path(
    tmp_path,
):
    """An interrupted member keeps its job ids the same way; only a
    ``not_launched`` entry carries ``expected_report``."""
    tracker = _ShardTracker()
    tracker.on_job("job-1")
    _, entry, on_disk = _frozen_member(
        tmp_path, tracker, code=sim_set.SET_INTERRUPTED_CODE
    )
    assert entry["job_ids"] == ["job-1"] and entry["job_id"] == "job-1"
    assert "expected_report" not in entry
    assert on_disk["job_ids"] == ["job-1"]


def test_on_job_records_the_id_before_the_tracker_ages_it(tmp_path, monkeypatch):
    """Issue #8567 race 1, at its source: ``_on_job`` writes the id into the
    manifest before the tracker starts its launch budget, so no stall between
    the two can leave the tracker (and the shard rows) naming a job the
    manifest dropped."""
    manifest = _Manifest(
        str(tmp_path / "set-manifest.json"), ["a.json"], [str(tmp_path)]
    )
    tracker = _ShardTracker()
    recorded_when_first_aged: list[list[str]] = []
    age = tracker.on_job

    def spying_age(job_id: str) -> None:
        recorded_when_first_aged.append(manifest.job_ids(0))
        age(job_id)

    monkeypatch.setattr(tracker, "on_job", spying_age)

    def run(path, **kwargs):
        current_job_observer().on_job("job-req0")
        return _fake_report(job_id="job-req0")

    sim_set._run_one(
        0, "a.json", str(tmp_path / "a"), run, {}, manifest=manifest, tracker=tracker
    )
    assert recorded_when_first_aged == [["job-req0"]]


def test_spawn_claims_the_member_before_its_thread_runs(tmp_path):
    """Issue #8567 race 2: ``_spawn`` claims the next member under ``cond``
    itself, so by the time ``run`` has spawned its workers every initial
    member is ``started`` and a replacement spawn drains ``pending`` at once.
    The workers cannot claim here -- the test holds ``cond`` -- so a thread
    left to claim on entry would leave every member unstarted."""
    sched = _scheduler(tmp_path, _FakeClock(), members=5)
    with sched.cond:
        for _ in range(2):
            sched._spawn()
        assert sched.started == {0, 1}
        assert sched.pending == [2, 3, 4]
        sched._spawn()
        assert sched.started == {0, 1, 2}
        assert sched.pending == [3, 4]


def test_spawned_but_not_yet_run_worker_keeps_its_member_out_of_the_tail(
    tmp_path, monkeypatch
):
    """Issue #8567 race 2, through the gate: with ``max_in_flight=2``, member
    0's job stalls past its launch budget and the post-abandonment grace
    window while worker 1 has been spawned but has yet to run its member. The
    gate must see member 1 as live (claimed, no result) and leave the tail
    alone instead of sweeping member 1 into it; member 0's entry still names
    the held job its tracker alone saw."""
    clock = _FakeClock()
    monkeypatch.setattr(sim_set_runtime.time, "monotonic", clock)
    registered = threading.Event()
    release = threading.Event()
    gate = threading.Event()

    def run_member(index, tracker):
        if index == 1:
            gate.wait(30)
        elif index == 0:
            tracker.on_job("job-held")
            registered.set()
            release.wait(30)
        return {}

    sched = _scheduler(tmp_path, clock, members=5, run_member=run_member)
    try:
        with sched.cond:
            for _ in range(2):
                sched._spawn()
            assert sched.started == {0, 1}
            assert sched.pending == [2, 3, 4]
        assert registered.wait(5)
        with sched.cond:
            clock.now += 10.5
            sched._scan_stalled()
            assert 0 in sched.abandoned
            assert sched.results[0]["job_ids"] == ["job-held"]
            clock.now += 10.5
            sched._scan_stalled()
            assert 1 in sched.started and sched.results[1] is None
            assert sched.pending == [2, 3, 4]
            assert all(result is None for result in sched.results[1:])
    finally:
        gate.set()
        release.set()


def test_interrupt_during_the_initial_spawn_marks_every_member_interrupted(
    tmp_path, monkeypatch
):
    """A ``KeyboardInterrupt`` landing on the set's own thread while it is
    still spawning -- the loop runs under ``cond`` -- releases the lock and
    converts every unfinished member to ``set_interrupted``, one entry each."""
    release = threading.Event()

    def run_member(index, tracker):
        release.wait(30)
        return {}

    sched = _scheduler(tmp_path, _FakeClock(), members=3, run_member=run_member)

    def interrupted_spawn():
        sched._spawn()
        raise KeyboardInterrupt

    monkeypatch.setattr(sched, "_spawn", interrupted_spawn)
    try:
        results = sched.run(3)
    finally:
        release.set()
    assert [entry["index"] for entry in results] == [0, 1, 2]
    assert [entry["error"]["code"] for entry in results] == [
        sim_set.SET_INTERRUPTED_CODE
    ] * 3
    assert sched.stopping


def test_scan_holds_a_stalled_member_for_its_retries_then_gives_up(
    tmp_path, monkeypatch
):
    """Issue #9993 at the scheduler: with a ``--capacity-retries`` pass to
    spend, a member whose job stalls is held for its worker instead of being
    ended ``not_launched``. Once the worker has not taken the request for the
    grace window, the member ends as before and can no longer be re-submitted."""
    clock = _FakeClock()
    monkeypatch.setattr(sim_set_runtime.time, "monotonic", clock)
    sched = _scheduler(tmp_path, clock, members=1)
    sched.capacity_retries = 1
    tracker = sched.trackers[0]
    tracker.on_job("job-stuck")
    clock.now += 10.5

    with sched.cond:
        assert sched._next_index() == 0
        sched._scan_stalled()
        assert sched.results == [None] and sched.abandoned == set()
        clock.now += sim_set_runtime.STALL_RETRY_GRACE_S - 0.5
        sched._scan_stalled()
        assert sched.results == [None]
        clock.now += 1.0
        sched._scan_stalled()
    (entry,) = sched.results
    assert entry["error"]["code"] == sim_set.NOT_LAUNCHED_CODE
    assert "klt sim --cancel job-stuck" in entry["error"]["message"]
    assert "capacity_retries" not in entry
    assert tracker.capacity_retry(1, "launch_refusal") == ([], None)


def test_a_job_that_launches_after_the_request_ends_the_hold(tmp_path, monkeypatch):
    """Issue #9993: a job the scan asked to retry that launches after all
    leaves the member running on; the request is dropped, so a later stall of
    the same member is asked for afresh."""
    clock = _FakeClock()
    monkeypatch.setattr(sim_set_runtime.time, "monotonic", clock)
    sched = _scheduler(tmp_path, clock, members=1)
    sched.capacity_retries = 1
    tracker = sched.trackers[0]
    tracker.on_job("job-late")
    clock.now += 10.5

    with sched.cond:
        assert sched._next_index() == 0
        sched._scan_stalled()
        assert sched.results == [None]
        tracker.on_state("job-late", "running")
        clock.now += 5000.0
        sched._scan_stalled()
        assert sched.results == [None]
        tracker.on_job("job-next")
        clock.now += 10.5
        sched._scan_stalled()
        assert sched.results == [None]
        # A new stall gets its own hold, but cannot replace a live sibling.
        assert tracker.capacity_retry(1, "launch_refusal") == ([], None)
        tracker.on_state("job-late", "done")
    assert tracker.capacity_retry(1, "launch_refusal") == (["job-next"], 1)


def test_a_launch_after_the_hold_invalidates_the_timeout_retry():
    clock = _FakeClock()
    tracker = _ShardTracker(clock=clock)
    tracker.on_job("slow")
    clock.now += 10.5
    assert tracker.scan_stall(10.0, 900.0, 1).held
    tracker.on_state("slow", "running")
    tracker.on_job("new-pending")
    assert tracker.capacity_retry(1, "poll_timeout") == ([], None)
    tracker.on_state("slow", "done")
    assert tracker.capacity_retry(1, "poll_timeout") == ([], None)


def test_one_scan_crossing_the_launch_deadline_keeps_the_retry(tmp_path):
    # Job registration, followed by clock readings on either side of the deadline.
    times = iter([0.0, 9.999999, 10.000001])
    sched = _scheduler(tmp_path, lambda: next(times), members=1)
    sched.capacity_retries = 1
    sched.trackers[0].on_job("stuck")
    with sched.cond:
        sched._next_index()
        sched._scan_stalled()
        assert sched.results == [None]
        sched._scan_stalled()
        assert sched.results == [None]
    assert sched.trackers[0].capacity_retry(1, "poll_timeout") == (["stuck"], 1)


@pytest.mark.usefixtures("queued_probe")
def test_closing_during_capacity_backoff_prevents_the_next_run(tmp_path, monkeypatch):
    in_backoff = threading.Event()
    release = threading.Event()
    worker_done = threading.Event()
    runs = []

    def run(path, **kwargs):
        runs.append(path)
        current_job_observer().on_job("stuck")
        raise sim_set.SimError("full", code="batch_no_capacity")

    def sleep(seconds):
        in_backoff.set()
        assert release.wait(5)

    def run_member(index, tracker):
        try:
            return sim_set._run_one(
                index,
                sched.paths[index],
                str(tmp_path),
                run,
                {},
                manifest=sched.manifest,
                capacity_retries=1,
                sleep=sleep,
                tracker=tracker,
                cancel=lambda *_: None,
            )
        finally:
            worker_done.set()

    sched = _scheduler(tmp_path, _FakeClock(), members=1, run_member=run_member)

    def interrupt_in_backoff():
        assert in_backoff.wait(5)
        raise KeyboardInterrupt

    monkeypatch.setattr(sched, "_scan_stalled", interrupt_in_backoff)
    try:
        (entry,) = sched.run(1)
    finally:
        release.set()
        assert worker_done.wait(5)
    assert runs == sched.paths
    assert entry["error"]["code"] == sim_set.SET_INTERRUPTED_CODE
    assert "capacity_retries" not in entry
    assert entry["job_ids"] == ["stuck"]
    manifest = json.loads((tmp_path / "set-manifest.json").read_text())
    assert manifest["requests"][0]["attempts"] == 1


def test_reported_refusal_preserves_a_live_sibling_and_the_queued_job():
    tracker = _ShardTracker()
    tracker.on_job("queued")
    tracker.on_state("live", "running")
    assert tracker.capacity_retry(1, "reported_refusal") == ([], None)
    assert tracker.outstanding_jobs == ["queued"]
    tracker.on_state("queued", "cancelled")
    assert tracker.held_job() == "live"
    tracker.on_state("live", "done")
    assert tracker.held_job() is None
