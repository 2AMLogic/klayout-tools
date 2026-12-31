"""Fleet allocation changes at withdrawal, reattachment and member completion."""

import json
import threading
from pathlib import Path

import pytest

from helpers.subprocess_fakes import fake_completed
from klayout_tools import (
    sim_batch,
    sim_batch_capacity_retry,
    sim_batch_shard_map,
    sim_set,
)
from klayout_tools.sim_batch_observer import FleetAllocations, current_job_observer
from test_sim_batch import _CAPACITY_REFUSAL, _config, _FakeClock
from test_sim_batch_fleet_status import AT, instance, inventory
from test_sim_set_withdrawal import _NoStatusFleet
from test_sim_set_withdrawal_races import _clocked_polls, _ResumedBootFleet, _setup


def test_sighting_after_owner_returns_survives_another_invocation(
    tmp_path, monkeypatch
):
    clock = _FakeClock()
    fleet = _ResumedBootFleet(False, clock)
    first = Path(_setup(tmp_path, monkeypatch, fleet, poll_timeout=0.3))
    second = tmp_path / "second.json"
    second.write_bytes(first.read_bytes())
    _clocked_polls(monkeypatch, clock)
    finished = threading.Event()
    sibling_launched = threading.Event()
    run_one = sim_set._run_one
    jobs = {}
    resuming = False
    sightings = []

    def run_member(index, *args, **kwargs):
        result = run_one(index, *args, **kwargs)
        if index == 0:
            finished.set()
        return result

    def transport(argv, timeout):
        if argv[1] == "launch" and "--apply" in argv:
            member = Path(current_job_observer().label).stem
            jobs[member] = argv[3]
            if member == "second":
                sibling_launched.set()
        if argv[-2].endswith("/status.json"):
            job = argv[-2].split("/")[-2]
            if not resuming:
                ready = finished if job == jobs.get("second") else sibling_launched
                assert ready.wait(5)
            error = (
                "AccessDenied"
                if not resuming and job == jobs.get("request")
                else "NoSuchKey"
            )
            return fake_completed(returncode=1, stderr=error)
        if argv[1:3] == ["status", "--json"]:
            rows = []
            if not resuming:
                assert finished.is_set()
                sightings.append(jobs["request"])
                rows = [instance(f"i-{name}", job, AT) for name, job in jobs.items()]
            return fake_completed(json.dumps(inventory(*rows)))
        return fleet(argv, timeout)

    monkeypatch.setattr(sim_set, "_run_one", run_member)
    monkeypatch.setattr(sim_batch, "_run_subprocess", transport)
    out = tmp_path / "out"
    options = dict(
        outdir=str(out), capacity_wait_s=0.05, capacity_retries=1, sleep=lambda _: None
    )
    sim_set.run_sim_set([str(first), str(second)], max_in_flight=2, **options)
    assert sightings and not fleet.cancelled
    receipt = json.loads((out / "request/batch-receipt.json").read_text())
    assert receipt["poll_timed_out"] and receipt["allocation_confirmed"]
    launches = fleet.argvs_matching("launch", "--apply")
    assert len(launches) == 2
    resuming = True
    resumed = sim_set.run_sim_set([str(first)], resume=True, **options)
    assert resumed["requests"][0]["job_ids"] == [receipt["job_id"]]
    assert not fleet.cancelled and fleet.argvs_matching("launch", "--apply") == launches


def test_callback_registered_before_the_sighting_waits_and_runs_once(tmp_path):
    config = _config(tmp_path)
    allocations = FleetAllocations()
    delivered = []
    allocations.when_listed(config, "booting", lambda: delivered.append("booting"))
    assert delivered == []
    assert allocations.observe(config, {"booting"}) == frozenset({"booting"})
    assert delivered == ["booting"]
    allocations.observe(config, {"booting", "peer"})
    assert delivered == ["booting"]


def test_callback_registered_after_the_sighting_runs_immediately(tmp_path):
    config = _config(tmp_path)
    allocations = FleetAllocations()
    assert allocations.observe(config, {"booting"}) == frozenset({"booting"})
    delivered = []
    allocations.when_listed(config, "booting", lambda: delivered.append("booting"))
    assert delivered == ["booting"]
    allocations.observe(config, {"booting", "peer"})
    assert delivered == ["booting"]


def test_inner_retry_attaches_to_a_listed_shard_without_a_paid_launch(
    tmp_path, monkeypatch
):
    clock = _FakeClock()
    fleet = _ResumedBootFleet(False, clock)
    path = Path(_setup(tmp_path, monkeypatch, fleet, poll_timeout=0.3))
    request = json.loads(path.read_text())
    request["corners"] = {"temperature_c": [27, 50]}
    request["batch"].update(max_units_per_job=1, max_concurrent_jobs=1)
    path.write_text(json.dumps(request))
    _clocked_polls(monkeypatch, clock)
    monkeypatch.setattr(sim_batch, "_abortable_sleep", lambda _: clock.sleep)
    fleet.queue("launch --job", fake_completed(returncode=75, stderr=_CAPACITY_REFUSAL))
    retry_jobs = []
    run_pass = sim_batch_capacity_retry._run_pass

    def sight_then_run_pass(batch, *args):
        refused, _ = fleet.argvs_matching("launch", "--apply")
        retry_jobs.append(refused[3])
        batch.job_observer.on_inventory(batch.config, {refused[3]})
        return run_pass(batch, *args)

    def transport(argv, timeout):
        if retry_jobs and argv[-2].endswith(f"/{retry_jobs[0]}/status.json"):
            return fake_completed(returncode=1, stderr="NoSuchKey")
        return fleet(argv, timeout)

    monkeypatch.setattr(sim_batch_capacity_retry, "_run_pass", sight_then_run_pass)
    monkeypatch.setattr(sim_batch, "_run_subprocess", transport)
    out = tmp_path / "out"
    sim_set.run_sim_set(
        [str(path)], outdir=str(out), capacity_retries=1, member_capacity_retries=1
    )
    (job,) = retry_jobs
    assert len(fleet.argvs_matching("launch", "--apply")) == 2
    assert not fleet.cancelled
    rows = json.loads((out / "request" / sim_batch.BATCH_SHARDS_FILENAME).read_text())[
        "shards"
    ]
    assert any(row["job_id"] == job and row["allocation_confirmed"] for row in rows)


@pytest.mark.parametrize(
    "supports_withdrawal", [True, False], ids=["allocated", "old-fleet"]
)
def test_job_starting_after_the_final_read_survives_withdrawal(
    tmp_path, monkeypatch, supports_withdrawal
):
    fleet = _NoStatusFleet()
    fleet.queue("launch --job", fake_completed(returncode=75, stderr=_CAPACITY_REFUSAL))
    path = _setup(tmp_path, monkeypatch, fleet)
    inventory_read = False
    running = False

    def transport(argv, timeout):
        nonlocal inventory_read, running
        if argv[1:3] == ["status", "--json"]:
            inventory_read = True
            return fake_completed(json.dumps(inventory()))
        if argv[-2].endswith("/status.json"):
            # The caller sees pending, but admission wins before its next command.
            running = inventory_read
            return fake_completed('{"state":"pending"}')
        if argv[1] == "cancel-queued":
            assert running
            fleet.calls.append(list(argv))
            reason = (
                "job already allocated"
                if supports_withdrawal
                else "unknown command: cancel-queued"
            )
            return fake_completed(returncode=1, stderr=reason)
        if argv[1] == "cancel":
            running = False
        return fleet(argv, timeout)

    monkeypatch.setattr(sim_batch, "_run_subprocess", transport)
    out = tmp_path / "out"
    result = sim_set.run_sim_set(
        [path], outdir=str(out), capacity_retries=1, sleep=lambda _: None
    )
    (launch,) = fleet.argvs_matching("launch", "--apply")
    (entry,) = result["requests"]
    job = launch[3]
    assert running and fleet.argvs_matching("cancel-queued", job)
    assert entry["job_ids"] == [job] and "capacity_retries" not in entry
    assert entry["error"]["code"] == "batch_cancel_failed"
    assert json.loads((out / sim_set.MANIFEST_FILENAME).read_text())["requests"][0][
        "job_ids"
    ] == [job]


def test_late_shard_sighting_merges_into_current_map(tmp_path):
    path = tmp_path / sim_batch.BATCH_SHARDS_FILENAME
    original = sim_batch_shard_map.pending_entry(0, "old", "units")
    path.write_text(json.dumps({"shards": [original]}))
    # Another run kept the old ID at a different index and replaced its former row.
    replacement = sim_batch_shard_map.pending_entry(0, "new", "other")
    retained = {**original, "index": 1, "state": "collected", "collected_at": "prior"}
    path.write_text(json.dumps({"shards": [replacement, retained], "hosts": 2}))

    sim_batch_shard_map.confirm_finished_allocation(str(path), "old", sharded=True)

    assert json.loads(path.read_text()) == {
        "hosts": 2,
        "shards": [replacement, {**retained, "allocation_confirmed": True}],
    }
