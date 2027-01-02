"""Split-deck shard dispatch and withdrawal under a batch-set launch budget."""

import json
import threading
from contextlib import contextmanager

import pytest

from helpers.batch_memory_fakes import deck_fleet_read
from helpers.subprocess_fakes import (
    fake_completed,
    job_upload_of,
    stub_subprocess_run,
)
from klayout_tools import sim_batch as sb
from klayout_tools import (
    sim_batch_observer,
    sim_batch_unstarted,
    sim_set,
    sim_set_runtime,
)
from klayout_tools.cli import main
from klayout_tools.sim_batch_cancel import withdrawal_state
from test_sim_batch import _config, _FakeClock, _status, job_id_of
from test_sim_batch_fleet_status import AT, instance, inventory
from test_sim_decks import write_request, write_stub_engine
from test_sim_decks_batch_split import _install, _MultiFleet, _request
from test_sim_set_stall_retry import BUDGET_S, _fast_scan, _shards


@pytest.mark.parametrize("count", [1, 2], ids=["single", "split"])
@pytest.mark.parametrize("allocated", [True, False], ids=["allocated", "pending"])
def test_deck_launch_budget_without_retries(tmp_path, monkeypatch, count, allocated):
    """The default set must collect allocated jobs even before status arrives."""
    polling = set()
    lock = threading.Lock()
    past_budget = threading.Event()
    scanned = threading.Event()
    finished = threading.Event()
    launches = []
    fleet = _MultiFleet()
    launch, poll = sb.launch_job, sb.poll_status
    _install(monkeypatch, fleet)
    monkeypatch.setattr(sb, "launch_job", launch)
    monkeypatch.setattr(sb, "poll_status", poll)
    original = sim_set_runtime._ShardTracker
    run_one = sim_set._run_one

    class Tracker(original):
        def __init__(self, *, inventory):
            self.now = 0.0
            super().__init__(lambda: self.now, inventory=inventory)

        def scan_stall(self, *args):
            self.now = 2 * BUDGET_S if past_budget.is_set() else 0.0
            result = super().scan_stall(*args)
            if self.now:
                scanned.set()
            return result

    def member(*args, **kwargs):
        try:
            return run_one(*args, **kwargs)
        finally:
            finished.set()

    def transport(argv, timeout):
        if argv[1] == "launch" and "--apply" in argv:
            job_id = argv[3]
            launches.append(job_id)
            summary = f"launched 1 instance(s) for job {job_id}\n" if allocated else ""
            return fake_completed(summary)
        if argv[-2].endswith("/status.json"):
            with lock:
                polling.add(argv[-2].split("/")[-2])
                if len(polling) == count:
                    past_budget.set()
            assert scanned.wait(5)
            return fake_completed(
                _status("done") if allocated else '{"state":"pending"}'
            )
        assert argv[1] != "cancel"
        return deck_fleet_read(argv, fleet.specs)

    monkeypatch.setattr(sim_set_runtime, "_ShardTracker", Tracker)
    monkeypatch.setattr(sim_set, "_run_one", member)
    monkeypatch.setattr(sim_set, "SET_POLL_INTERVAL_S", 0.01)
    monkeypatch.setattr(sb, "_run_subprocess", transport)
    write_stub_engine(tmp_path)
    request = _request(
        tmp_path,
        count=count,
        max_units_per_job=1,
        poll_interval_s=0.01,
        poll_timeout_s=0.5,
    )
    path = write_request(tmp_path, request)
    result = sim_set.run_sim_set(
        [str(path)], outdir=str(tmp_path / "out"), capacity_wait_s=BUDGET_S
    )
    assert finished.wait(5)
    (entry,) = result["requests"]
    assert scanned.is_set()
    assert len(launches) == count
    assert set(entry["job_ids"]) == set(launches)
    assert "capacity_retries" not in entry
    if allocated:
        assert entry["status"] == "pass" and entry["error"] is None, entry
        assert entry["report"]
        assert _shards(entry) == dict.fromkeys(launches, "done")
    else:
        assert entry["error"]["code"] == "not_launched"
        assert entry["report"] is None
        assert _shards(entry) == dict.fromkeys(launches, "pending")


def _refusal_timing(monkeypatch, scheduler_first):
    tracker_cls = sim_set_runtime._ShardTracker
    held = _fast_scan(monkeypatch)
    scan = tracker_cls.scan_stall

    def scan_initial_stall(tracker, *args):
        # Only the scan-first case needs a stall hold. The admission gate still
        # runs on every scan, including after a withdrawal fails.
        if scheduler_first and not held.is_set():
            return scan(tracker, *args)
        return None

    monkeypatch.setattr(tracker_cls, "scan_stall", scan_initial_stall)
    return lambda: held.wait(5) if scheduler_first else not held.is_set()


class _RefusingSplitFleet(_MultiFleet):
    def __init__(self, refusal, second_job, refusal_due):
        super().__init__()
        self.refusal = refusal
        self.second_job = second_job
        self.refusal_due = refusal_due
        self.events = []
        self.refused = []
        self.cancelled = []
        self.inventory_reads = 0

    def submit(self, config, job_id, spec, **kwargs):
        self.events.append(("submit", job_id))
        super().submit(config, job_id, spec, **kwargs)

    def launch(self, config, job_id, **kwargs):
        if len(self.refused) < 2:
            assert self.refusal_due()
            self.refused.append(job_id)
            raise sb.BatchError("fleet at capacity", code=self.refusal)

    def transport(self, argv, timeout):
        if argv[1:3] == ["status", "--json"]:
            self.inventory_reads += 1
            if self.second_job == "listed_sibling" and self.inventory_reads == 1:
                # B is being probed, but only A has an instance at this instant.
                assert self.events[-1] == ("confirm", self.refused[1])
                rows = inventory(
                    instance("i-first", self.refused[0], AT),
                    instance("i-other", "unrelated", AT),
                )
                return fake_completed(json.dumps(rows))
            return fake_completed(json.dumps(inventory()))
        if argv[1] == "cancel-queued":
            job_id = argv[2]
            self.events.append(("cancel", job_id))
            if self.second_job == "cancel_refused" and self.cancelled:
                return fake_completed(returncode=1, stderr="withdrawal refused")
            self.cancelled.append(job_id)
            if self.second_job == "starts_during_cancel":
                self.statuses[self.refused[1]] = {"state": "running"}
            return fake_completed(json.dumps({"job_id": job_id, "state": "cancelled"}))
        if argv[-2].endswith("/status.json"):
            job_id = argv[-2].split("/")[-2]
            if job_id in self.refused:
                self.events.append(("confirm", job_id))
                state = self.statuses.get(job_id, {"state": "pending"})
                return fake_completed(json.dumps(state))
            return fake_completed(json.dumps(self.status))
        return deck_fleet_read(argv, self.specs)


@pytest.mark.parametrize(
    "scheduler_first", [False, True], ids=["worker-first", "scan-first"]
)
@pytest.mark.parametrize(
    "refusal, second_job",
    [
        ("batch_no_capacity", "pending"),
        ("batch_no_capacity", "listed_sibling"),
        ("batch_concurrency_cap", "cancel_refused"),
        ("batch_no_capacity", "starts_during_cancel"),
    ],
)
def test_split_capacity_report_withdraws_pending_shards_before_admission(
    tmp_path, monkeypatch, refusal, second_job, scheduler_first
):
    refusal_due = _refusal_timing(monkeypatch, scheduler_first)
    fleet = _RefusingSplitFleet(refusal, second_job, refusal_due)
    poll = sb.poll_status
    _install(monkeypatch, fleet)
    monkeypatch.setattr(sb, "poll_status", poll)
    monkeypatch.setattr(sb, "_run_subprocess", fleet.transport)
    write_stub_engine(tmp_path)
    split = _request(tmp_path, count=2, max_units_per_job=1, max_concurrent_jobs=1)
    paths = [
        str(write_request(tmp_path, split, "split.json")),
        str(write_request(tmp_path, _request(tmp_path, count=1), "next.json")),
    ]
    (tmp_path / "batch-fleet.env").write_text(
        "BATCH_JOB_BUCKET=fake-bucket\nBATCH_JOBS_PREFIX=jobs\n"
    )
    sleeps = []
    envelope = sim_set.run_sim_set(
        paths,
        outdir=str(tmp_path / "out"),
        capacity_wait_s=BUDGET_S,
        max_in_flight=1,
        capacity_retries=1,
        sleep=sleeps.append,
    )

    refused, cancelled, events = fleet.refused, fleet.cancelled, fleet.events
    first, second = envelope["requests"]
    assert len(refused) == 2, first["error"]
    if second_job == "listed_sibling":
        assert fleet.inventory_reads >= 1 and not cancelled and not sleeps
        assert [job for op, job in events if op == "submit"] == refused
        assert set(first["job_ids"]) == set(refused)
        assert _shards(first) == {refused[0]: "launched", refused[1]: "pending"}
        shard_map = tmp_path / "out/split" / sb.BATCH_SHARDS_FILENAME
        allocated = [
            row["job_id"]
            for row in json.loads(shard_map.read_text())["shards"]
            if row.get("allocation_confirmed")
        ]
        assert allocated == refused[:1]
        assert "capacity_retries" not in first
        return
    first_cancel = events.index(("cancel", refused[0]))
    assert {job for op, job in events[:first_cancel] if op == "confirm"} == set(refused)
    submissions = [job for op, job in events if op == "submit"]
    if second_job != "pending":
        assert cancelled == refused[:1] and submissions == refused
        if second_job == "starts_during_cancel":
            assert ("confirm", refused[1]) in events[first_cancel + 1 :]
            assert ("cancel", refused[1]) not in events
        assert first["job_ids"] == refused[1:] and "capacity_retries" not in first
        last_state = "running" if second_job == "starts_during_cancel" else "pending"
        assert _shards(first) == {refused[0]: "cancelled", refused[1]: last_state}
        assert second["error"]["code"] == "not_launched" and not second["job_ids"]
        message = second["error"]["message"]
        assert f"--job-status {refused[1]}" in message
        assert ("--cancel" in message) == (last_state == "pending")
        manifest_path = tmp_path / "out" / sim_set.MANIFEST_FILENAME
        manifest = json.loads(manifest_path.read_text())
        assert refused[1] in manifest["requests"][0]["job_ids"]
        assert sleeps == []
    else:
        assert cancelled == refused and sleeps == [sim_set.CAPACITY_RETRY_BACKOFF_S]
        assert second["status"] == first["status"] == "pass", (first, second)
        assert first["capacity_retries"] == 1 and len(first["job_ids"]) == 2
        assert submissions == refused + first["job_ids"] + second["job_ids"]
        assert events.index(("cancel", refused[-1])) < events.index(
            ("submit", first["job_ids"][0])
        )
        assert all(_shards(first)[job] == "cancelled" for job in refused)


def test_pending_poll_remembers_a_sibling_after_it_disappears_from_inventory(tmp_path):
    clock = _FakeClock()
    tracker = sim_set._ShardTracker(clock.monotonic)
    for job_id in ("a", "b"):
        tracker.on_job(job_id)
    clock.sleep(1.0)
    snapshots = iter([inventory(instance("i-a", "a", AT)), inventory()])

    def transport(argv, timeout):
        if argv[1:3] == ["status", "--json"]:
            return fake_completed(json.dumps(next(snapshots)))
        return fake_completed(_status("pending"))

    observer = tracker.observer("request", tracker.on_job, 1, BUDGET_S)
    config = _config(tmp_path)
    with sim_batch_observer.observe_batch_jobs(observer):
        sim_batch_unstarted._pending_poll_interval(config, "b", "pending", transport)
    tracker.on_state("a", "pending")
    assert withdrawal_state(config, "a", transport, tracker.on_inventory) is None
    assert tracker.capacity_retry(1, "poll_timeout", BUDGET_S) == ([], None)
    assert tracker.outstanding_jobs == ["a", "b"]


def _pause_split_worker(monkeypatch, blocked_at, release):
    blocked = threading.Event()
    mark = sb._ShardManifest.mark
    scan = sim_set_runtime._ShardTracker.scan_stall

    def pause(stage):
        if stage == blocked_at:
            blocked.set()
            assert release.wait(5)

    def mark_phase(manifest, index, state):
        mark(manifest, index, state)
        if state == "launching":
            pause("phase")

    def scan_while_paused(tracker, *args):
        return scan(tracker, *args) if blocked.is_set() else None

    monkeypatch.setattr(sim_set_runtime._ShardTracker, "scan_stall", scan_while_paused)
    monkeypatch.setattr(sb._ShardManifest, "mark", mark_phase)
    return pause


@pytest.mark.parametrize(
    "retries, blocked_at",
    [(0, "launch"), (1, "launch"), (1, "staged"), (0, "phase"), (1, "phase")],
)
def test_queued_split_shard_never_submits_after_set_returns(
    tmp_path, monkeypatch, capsys, retries, blocked_at
):
    release = threading.Event()
    finished = threading.Event()
    uploads = []
    launches = []
    run_one = sim_set._run_one
    notify_staged = sim_batch_observer.notify_staged
    pause = _pause_split_worker(monkeypatch, blocked_at, release)

    def staged(job_id):
        notify_staged(job_id)
        pause("staged")

    def member(*args, **kwargs):
        try:
            return run_one(*args, **kwargs)
        finally:
            finished.set()

    def transport(argv, timeout):
        if argv[1] == "launch":
            launches.append(argv[3])
            pause("launch")
            return fake_completed(returncode=75, stderr="capacity refused")
        if "--only-show-errors" in argv:
            if pair := job_upload_of(argv):
                uploads.append(job_id_of(pair[1]))
            return fake_completed()
        return deck_fleet_read(argv, {})

    monkeypatch.setattr(sim_batch_observer, "notify_staged", staged)
    monkeypatch.setattr(sim_set, "_run_one", member)
    monkeypatch.setattr(sim_set, "SET_POLL_INTERVAL_S", 0.005)
    monkeypatch.setattr(sim_set_runtime, "STALL_RETRY_GRACE_S", BUDGET_S)
    monkeypatch.setattr(sb, "_run_subprocess", transport)
    write_stub_engine(tmp_path)
    split = _request(tmp_path, count=2, max_units_per_job=1, max_concurrent_jobs=1)
    path = write_request(tmp_path, split)
    out = tmp_path / "out"
    try:
        code = main(
            [
                "sim",
                "--batch-set",
                str(path),
                "-o",
                str(out),
                "--format",
                "json",
                "--wait-for-capacity",
                str(BUDGET_S),
                "--capacity-retries",
                str(retries),
            ]
        )
        (entry,) = json.loads(capsys.readouterr().out)["requests"]
        assert code == 4 and entry["error"]["code"] == "not_launched"
        assert len(entry["job_ids"]) == 1 and "capacity_retries" not in entry
        assert launches == (uploads if blocked_at == "launch" else [])
    finally:
        release.set()
        assert finished.wait(5)
    if blocked_at == "phase":
        shard_map = next(out.rglob(sb.BATCH_SHARDS_FILENAME))
        assert json.loads(shard_map.read_text())["shards"][0]["state"] == "submitted"
    assert uploads == entry["job_ids"]
    assert launches == (uploads if blocked_at == "launch" else [])
    manifest = json.loads((out / sim_set.MANIFEST_FILENAME).read_text())
    assert manifest["requests"][0]["job_ids"] == uploads


@pytest.mark.parametrize("retries", [0, 1])
@pytest.mark.parametrize("in_flight", ["inputs", "job.json"])
def test_closure_during_upload_accounts_for_every_published_job(
    tmp_path, monkeypatch, capsys, retries, in_flight
):
    """The scheduler's stall scan stays closed until one shard's upload is
    parked at ``in_flight`` and the other shard's launch transport has recorded
    its job id (#10094), so the member closes only after that launch is
    admitted however slowly the runner gets there."""
    release = threading.Event()
    both_uploading = threading.Barrier(2, timeout=5)
    blocked = threading.Event()
    launch_recorded = threading.Event()
    finished = threading.Event()
    published = []
    launches = []
    run_one = sim_set._run_one
    scan = sim_set_runtime._ShardTracker.scan_stall

    def member(*args, **kwargs):
        try:
            return run_one(*args, **kwargs)
        finally:
            finished.set()

    def scan_after_launch(tracker, *args):
        return scan(tracker, *args) if launch_recorded.is_set() else None

    def transport(argv, timeout):
        if argv[1] == "launch":
            launches.append(argv[3])
            assert blocked.wait(5)
            launch_recorded.set()
            assert release.wait(5)
            return fake_completed(returncode=75, stderr="capacity refused")
        if "--only-show-errors" in argv:
            dest = argv[argv.index("cp") + 2]
            job, name = dest.split("/")[-2:]
            if name == in_flight and both_uploading.wait() == 1:
                blocked.set()
                assert release.wait(5)
            if name == "job.json":
                published.append(job)
            return fake_completed()
        return deck_fleet_read(argv, {})

    monkeypatch.setattr(sim_set_runtime._ShardTracker, "scan_stall", scan_after_launch)
    monkeypatch.setattr(sim_set, "_run_one", member)
    monkeypatch.setattr(sim_set, "SET_POLL_INTERVAL_S", 0.005)
    monkeypatch.setattr(sim_set_runtime, "STALL_RETRY_GRACE_S", BUDGET_S)
    monkeypatch.setattr(sb, "_run_subprocess", transport)
    write_stub_engine(tmp_path)
    path = write_request(tmp_path, _request(tmp_path, count=2, max_units_per_job=1))
    out = tmp_path / "out"
    try:
        code = main(
            [
                "sim",
                "--batch-set",
                str(path),
                "-o",
                str(out),
                "--format",
                "json",
                "--wait-for-capacity",
                str(BUDGET_S),
                "--capacity-retries",
                str(retries),
            ]
        )
        (entry,) = json.loads(capsys.readouterr().out)["requests"]
        assert code == 4 and entry["error"]["code"] == "not_launched"
        assert blocked.is_set() and len(published) == len(launches) == 1
        frozen = (out / sim_set.MANIFEST_FILENAME).read_bytes()
    finally:
        release.set()
        assert finished.wait(5)
    assert len(launches) == 1
    assert len(published) == (1 if in_flight == "inputs" else 2)
    assert set(entry["job_ids"]) == set(published)
    assert json.loads(frozen)["requests"][0]["job_ids"] == entry["job_ids"]
    assert (out / sim_set.MANIFEST_FILENAME).read_bytes() == frozen


def test_paid_launch_rechecks_admission_after_waiting_for_a_subprocess_slot(
    monkeypatch,
):
    tracker = sim_set_runtime._ShardTracker()
    observer = sim_batch_observer.JobObserver(
        "request", admit_dispatch=tracker.admit_dispatch
    )
    spawns = []

    @contextmanager
    def occupied_slot():
        tracker.close()
        yield

    monkeypatch.setattr(sb, "_SPAWN_SEMAPHORE", occupied_slot())
    stub_subprocess_run(monkeypatch, lambda argv, **_: spawns.append(argv))
    with (
        sim_batch_observer.observe_batch_jobs(observer),
        pytest.raises(sim_set.SimError, match="closed before shard dispatch"),
    ):
        sb._run_subprocess(["provision", "launch", "--job", "staged", "--apply"], 1)
    assert spawns == []
