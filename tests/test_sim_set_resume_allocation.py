"""Allocation evidence that a resumed corner request needs before withdrawal."""

import json
from pathlib import Path

import pytest

from helpers.subprocess_fakes import fake_completed
from klayout_tools import sim, sim_batch, sim_batch_resume, sim_set
from test_sim_batch import _CAPACITY_REFUSAL, _FakeClock
from test_sim_batch_fleet_status import AT, instance, inventory
from test_sim_set_withdrawal_races import _clocked_polls, _ResumedBootFleet, _setup


class _InventoryOnce(_ResumedBootFleet):
    def __init__(self, clock):
        super().__init__(False, clock)
        self.listed = False

    def __call__(self, argv, timeout_s):
        if argv[1:3] == ["status", "--json"] and not self.listed:
            self.listed = True
            (launch,) = self.argvs_matching("launch", "--apply")
            self.calls.append(list(argv))
            return fake_completed(
                json.dumps(inventory(instance("i-boot", launch[3], AT)))
            )
        return super().__call__(argv, timeout_s)


@pytest.mark.parametrize(
    "poll_interval", [0.01, 0.3], ids=["during-poll", "after-timeout"]
)
def test_resume_remembers_instance_seen_only_in_prior_inventory(
    tmp_path, monkeypatch, poll_interval
):
    clock = _FakeClock()
    fleet = _InventoryOnce(clock)
    path = _setup(tmp_path, monkeypatch, fleet, poll_timeout=0.3)
    request = json.loads(Path(path).read_text())
    request["batch"]["poll_interval_s"] = poll_interval
    Path(path).write_text(json.dumps(request))
    _clocked_polls(monkeypatch, clock)
    options = dict(
        outdir=str(tmp_path / "out"), capacity_wait_s=0.05, capacity_retries=1
    )
    prior = sim_set.run_sim_set([path], **options)
    assert (
        fleet.listed and prior["requests"][0]["shards"][0]["last_state"] == "launched"
    )
    receipt = json.loads((tmp_path / "out/request/batch-receipt.json").read_text())
    assert receipt["allocation_confirmed"] is True and receipt["poll_timed_out"]
    # Even a second full timeout with no visible instance must preserve the job.
    resumed = sim_set.run_sim_set([path], resume=True, **options)
    assert fleet.argvs_matching("cancel") == []
    assert len(fleet.argvs_matching("launch", "--apply")) == 1
    assert len(fleet.argvs_matching("/job.json", "--only-show-errors")) == 1
    assert resumed["requests"][0]["job_ids"] == prior["requests"][0]["job_ids"]
    assert "capacity_retries" not in resumed["requests"][0]


class _BootingShards(_ResumedBootFleet):
    def __init__(self, clock, refuse_once):
        super().__init__(True, clock)
        self.refuse_once = refuse_once
        self.refused = set()

    def __call__(self, argv, timeout_s):
        if argv[1] == "launch" and self.refuse_once and argv[3] not in self.refused:
            self.calls.append(list(argv))
            self.refused.add(argv[3])
            return fake_completed(returncode=75, stderr=_CAPACITY_REFUSAL)
        if (
            argv[-2].endswith("/status.json")
            and argv[-2].split("/")[-2] not in self.cancelled
        ):
            self.calls.append(list(argv))
            return self.status_read
        return super().__call__(argv, timeout_s)


@pytest.mark.parametrize(
    "submit_only", [False, True], ids=["shard-retry", "submit-only"]
)
def test_resume_keeps_confirmed_shards_while_inventory_is_empty(
    tmp_path, monkeypatch, submit_only
):
    clock = _FakeClock()
    fleet = _BootingShards(clock, refuse_once=not submit_only)
    path = Path(_setup(tmp_path, monkeypatch, fleet, poll_timeout=0.3))
    _clocked_polls(monkeypatch, clock)
    monkeypatch.setattr(sim_batch, "_abortable_sleep", lambda _abort: clock.sleep)
    monkeypatch.setattr(sim_batch_resume, "_STATUS_READ_BACKOFF_S", 0)
    request = json.loads(path.read_text())
    request["corners"] = {"temperature_c": [27, 50]}
    request["batch"].update(max_units_per_job=1, max_concurrent_jobs=1)
    path.write_text(json.dumps(request))
    out = tmp_path / "out"
    directory = out / "request"
    sim.run_sim(
        str(path),
        artifacts_dir=str(directory),
        submit_only=submit_only,
        **({} if submit_only else {"capacity_retries": 1}),
    )
    shard_map = json.loads((directory / sim_batch.BATCH_SHARDS_FILENAME).read_text())
    jobs = {row["job_id"] for row in shard_map["shards"]}
    launches = fleet.argvs_matching("launch", "--apply")
    assert len(jobs) == 2
    assert len(launches) == (2 if submit_only else 4)
    assert all(row["state"] == "launched" for row in shard_map["shards"])

    resumed = sim_set.run_sim_set(
        [str(path)],
        outdir=str(out),
        resume=True,
        capacity_wait_s=0.05,
        capacity_retries=1,
        sleep=lambda _: None,
    )
    assert fleet.argvs_matching("cancel") == []
    assert fleet.argvs_matching("launch", "--apply") == launches
    assert len(fleet.argvs_matching("/job.json", "--only-show-errors")) == len(jobs)
    assert set(resumed["requests"][0]["job_ids"]) == jobs
    assert "capacity_retries" not in resumed["requests"][0]
    assert all(row["allocation_confirmed"] for row in shard_map["shards"])


def test_resume_reuses_the_allocated_single_job_from_submit_only(tmp_path, monkeypatch):
    clock = _FakeClock()
    fleet = _ResumedBootFleet(True, clock)
    path = _setup(tmp_path, monkeypatch, fleet)
    _clocked_polls(monkeypatch, clock)
    out = tmp_path / "out"
    directory = out / "request"
    payload = sim.run_sim(path, artifacts_dir=str(directory), submit_only=True)
    receipt = json.loads((directory / sim_batch.BATCH_RECEIPT_FILENAME).read_text())
    fleet.done_at = clock.monotonic() + 0.2
    resumed = sim_set.run_sim_set(
        [path], outdir=str(out), resume=True, capacity_wait_s=0.05, capacity_retries=1
    )
    job_id = payload["job_id"]
    assert [argv[3] for argv in fleet.argvs_matching("launch", "--apply")] == [job_id]
    assert fleet.argvs_matching("cancel") == []
    (entry,) = resumed["requests"]
    assert entry["job_ids"] == [job_id] and entry["error"] is None
    assert "capacity_retries" not in entry
    assert receipt["allocation_confirmed"] is True and receipt["job_id"] == job_id
    assert receipt["unit_count"] == payload["unit_count"] == 1
    assert receipt["units_sha256"] == sim_batch._ids_digest(["default/novdd/27C"])


@pytest.mark.parametrize("sharded", [True, False], ids=["shard-map", "receipt"])
def test_inventory_evidence_cannot_be_transferred_to_a_replacement(tmp_path, sharded):
    from klayout_tools import sim_batch_observer, sim_batch_receipt

    path = tmp_path / "receipt.json"
    tracker = sim_set._ShardTracker()
    shard = None
    if sharded:
        manifest = sim_batch._ShardManifest(str(path), "fingerprint", 1)
        manifest.record(0, "old", "units")
        shard = (manifest, 0)

    with sim_batch_observer.observe_batch_jobs(
        tracker.observer("request", tracker.on_job, 1, 1)
    ):
        sim_batch_receipt.bind_allocation_record("old", str(path), shard)
        if sharded:
            manifest.record(0, "new", "units")
            manifest.mark(0, "launched")
        else:
            path.write_text(json.dumps({"job_id": "new"}))
        replacement = path.read_bytes()
        tracker.on_state("old", sim_batch_observer.INSTANCE_LISTED_STATE)
        if not sharded:
            sim_batch_receipt.update_poll_receipt(
                str(path), {"job_id": "old"}, poll_timed_out=True
            )
        assert path.read_bytes() == replacement
        sim_batch_receipt.bind_allocation_record("new", str(path), shard)
        tracker.on_state("new", sim_batch_observer.INSTANCE_LISTED_STATE)

    if sharded:
        assert sim_batch_receipt.shard_confirms_allocation(shard, "new")
        assert not sim_batch_receipt.shard_confirms_allocation(shard, "old")
    else:
        assert sim_batch_receipt.receipt_confirms_allocation(str(path), "new")
