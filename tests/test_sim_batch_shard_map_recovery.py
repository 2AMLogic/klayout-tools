"""Recovery at the persisted shard-map boundary, using the in-process fleet."""

import json
from pathlib import Path

import pytest

from helpers.subprocess_fakes import fake_completed
from klayout_tools import sim_batch as sb
from klayout_tools import sim_batch_shard_map as sbm
from test_sim_batch import _corner_points, _launches, _split_runner
from test_sim_batch_async import _attach_shards, _submit_shards
from test_sim_batch_resume_attach_map import CONTIGUOUS, UNIT_IDS, _fleet, _shard_units
from test_sim_batch_shard_attach import _lost
from test_sim_batch_shard_map_truncate import FINGERPRINT, _prior_map


@pytest.mark.parametrize("partial", [False, True])
@pytest.mark.parametrize("damage", ["stale_tail", "mixed"])
def test_attach_only_contacts_jobs_with_verified_units(
    tmp_path, monkeypatch, partial, damage
):
    runner, _ = _split_runner(monkeypatch)
    monkeypatch.delenv(sb.MAX_JOB_SECONDS_ENV, raising=False)
    request, payload = _submit_shards(tmp_path)
    path = Path(payload["manifest_path"])
    document = json.loads(path.read_text())
    if damage == "stale_tail":
        document["hosts"] = 2
        damaged = document["shards"][2]
        if not partial:
            damaged["state"] = "submitted"
            runner.queue(
                f"{damaged['job_id']}/status.json -", fake_completed("", returncode=1)
            )
        expected_lost = range(7, 10)
    else:
        del document["shards"][0]["units"]
        damaged = document["shards"][1]
        damaged["units"] = ["invalid"]
        expected_lost = range(4, 7)
    path.write_text(json.dumps(document))
    start = len(runner.calls)
    launches = len(_launches(runner))

    corners, _, _ = _attach_shards(
        tmp_path, request, str(path), collect_partial=partial
    )

    assert all(damaged["job_id"] not in " ".join(argv) for argv in runner.calls[start:])
    assert len(_launches(runner)) == launches
    assert [c["corner_id"] for c in _lost(corners)] == [
        f"tt/1.800V/{i}C" for i in expected_lost
    ]
    assert len(corners) == 10
    assert sum(c["status"] == "pass" for c in corners) == 10 - len(expected_lost)


def test_first_resume_write_publishes_the_entire_plan(tmp_path, monkeypatch):
    path = tmp_path / sb.BATCH_SHARDS_FILENAME
    points = _prior_map(path, ["collected"] * 3 + ["pending"] * 7)
    manifest = sb._ShardManifest.open(str(tmp_path), FINGERPRINT, 7, resume=True)
    write = sb._write_batch_receipt

    def stop_after_publish(path, receipt):
        write(path, receipt)
        raise KeyboardInterrupt

    monkeypatch.setattr(sb, "_write_batch_receipt", stop_after_publish)
    with pytest.raises(KeyboardInterrupt):
        sb._prerecord_shards(manifest, [[p] for p in points[3:]], retain=True)

    document = json.loads(path.read_text())
    entries = document["shards"]
    assert document["hosts"] == len(entries) == 10
    assert [e["units"] for e in entries] == [
        [p.corner_id] for p in points[3:] + points[:3]
    ]
    assert all(sbm.recorded_units(e) == e["units"] for e in entries)
    assert [e["job_id"] for e in entries[7:]] == [
        f"klt-sim-prior-{i}" for i in range(3)
    ]


@pytest.mark.usefixtures("bare_name_ngspice_resolution")
def test_legacy_resume_preserves_completed_jobs_for_partial_attach(
    tmp_path, monkeypatch
):
    world = _fleet(tmp_path, monkeypatch)
    world.failing = _shard_units(*CONTIGUOUS)
    world.run()
    document = world.read_map()
    completed = {}
    for entry in document["shards"]:
        units = entry.pop("units")
        if entry["state"] == "collected":
            completed[entry["job_id"]] = units
    assert len(completed) == 3
    world.map_path.write_text(json.dumps(document))

    world.run(resume=True)

    entries = world.read_map()["shards"]
    assert sorted(u for e in entries for u in e["units"]) == sorted(UNIT_IDS)
    assert {
        e["job_id"]: e["units"] for e in entries if e["job_id"] in completed
    } == completed
    submissions = len(world.submitted)
    world.pinned = {job: "running" for job in world.holder_jobs(world.failing)}
    report = world.run(attach_job_id=str(world.map_path), collect_partial=True)
    assert {c["corner_id"] for c in _lost(report["corners"])} == world.failing
    assert len(world.submitted) == submissions


def test_repeated_unit_with_matching_digest_is_unusable():
    a, b = _corner_points(2)
    entry = {
        "index": 0,
        "units": [a.corner_id] * 2,
        "units_sha256": sb._units_digest([a, a]),
    }
    assert sbm.recorded_units(entry) is None
    assert sbm.completed_entries({"0": entry}, [[b]]) == []
    assert sbm.recorded_shards({"0": entry}, [a, b], 1) == [[], [a, b]]
