"""The shard map a resumed sharded run rewrites keeps ``len(shards) ==
hosts`` (issue #8440). ``hosts`` is not identity on resume (issue #4821): the
outstanding units are re-split under the new count, so a prior entry at an
index ``>= hosts`` is a stale copy of units a new shard already covers. It
must not be written back, counted by ``unlaunched()``, or probed by
``--attach``."""

from __future__ import annotations

import json

from klayout_tools import sim_batch as sb
from test_sim_batch import (
    _corner_points,
    _split_runner,
)
from test_sim_batch_async import _attach_shards, _submit_shards
from test_sim_batch_shard_attach import _lost

FINGERPRINT = "fp-truncate"
STAMP = "2026-12-01T00:00:00+00:00"


def _prior_map(path, states):
    """Write a shard map of ``len(states)`` one-unit shards (``hosts`` equal
    to it) in the given per-index states, as an interrupted run leaves it.
    Return the unit points."""
    points = _corner_points(len(states))
    shards = []
    for index, (point, state) in enumerate(zip(points, states, strict=True)):
        stamps = {
            "submitted_at": None,
            "launch_started_at": None,
            "launched_at": None,
            "collected_at": None,
        }
        field = sb._ShardManifest._STATE_FIELDS.get(state)
        if field is not None:
            stamps[field] = STAMP
        shards.append(
            {
                "index": index,
                "job_id": f"klt-sim-prior-{index}",
                "units_sha256": sb._units_digest([point]),
                "units": [point.corner_id],
                "state": state,
                **stamps,
            }
        )
    path.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "fingerprint": FINGERPRINT,
                "hosts": len(states),
                "shards": shards,
            }
        )
    )
    return points


def _read(path):
    return json.loads(path.read_text())


def test_a_resumed_run_writes_only_the_dispatched_shards(tmp_path):
    """10 shards, 3 collected, resumed as 7 one-unit shards: the map has 7
    entries covering the 7 outstanding units, disjoint, with no prior tail."""
    path = tmp_path / sb.BATCH_SHARDS_FILENAME
    points = _prior_map(path, ["collected"] * 3 + ["pending"] * 7)
    manifest = sb._ShardManifest.open(str(tmp_path), FINGERPRINT, 7, resume=True)

    sb._prerecord_shards(manifest, [[point] for point in points[3:]])

    document = _read(path)
    assert document["hosts"] == 7
    assert len(document["shards"]) == 7
    assert [entry["index"] for entry in document["shards"]] == list(range(7))
    units = [unit for entry in document["shards"] for unit in entry["units"]]
    assert units == [point.corner_id for point in points[3:]]
    assert len(set(units)) == 7
    assert not {"klt-sim-prior-7", "klt-sim-prior-8", "klt-sim-prior-9"} & {
        entry["job_id"] for entry in document["shards"]
    }


def test_unlaunched_counts_only_shards_below_hosts(tmp_path):
    """A stale tail entry left ``submitted`` is not this run's unlaunched
    shard; one at an index ``< hosts`` still is."""
    path = tmp_path / sb.BATCH_SHARDS_FILENAME
    _prior_map(path, ["pending"] * 7 + ["submitted"] * 3)
    manifest = sb._ShardManifest.open(str(tmp_path), FINGERPRINT, 7, resume=True)

    assert manifest.unlaunched() == 0
    manifest.mark(1, "submitted")
    assert manifest.unlaunched() == 1


def test_a_legacy_map_with_a_stale_tail_is_repaired_on_flush(tmp_path):
    """A map the buggy client wrote (more entries than ``hosts``) is repaired
    by the next flush: the tail is dropped, nothing else is rewritten."""
    path = tmp_path / sb.BATCH_SHARDS_FILENAME
    _prior_map(path, ["pending"] * 10)
    legacy = _read(path)
    legacy["hosts"] = 7
    legacy["shards"][0]["job_id"] = "klt-sim-new-0"
    legacy["shards"][6]["state"] = "collected"
    path.write_text(json.dumps(legacy))
    manifest = sb._ShardManifest.open(str(tmp_path), FINGERPRINT, 7, resume=True)

    manifest.flush()

    document = _read(path)
    assert document["hosts"] == 7
    assert document["shards"] == legacy["shards"][:7]
    assert {k: v for k, v in document.items() if k != "shards"} == {
        k: v for k, v in legacy.items() if k != "shards"
    }


def test_entries_below_hosts_this_run_has_not_reached_are_carried_forward(
    tmp_path,
):
    """The second-interruption contract of ``_flush_locked``: a shard this run
    has not reached keeps the prior run's mapping."""
    path = tmp_path / sb.BATCH_SHARDS_FILENAME
    _prior_map(path, ["pending"] * 10)
    before = _read(path)
    manifest = sb._ShardManifest.open(str(tmp_path), FINGERPRINT, 10, resume=True)

    manifest.mark(0, "collected")
    manifest.flush()

    document = _read(path)
    assert len(document["shards"]) == 10
    assert document["shards"][0]["state"] == "collected"
    assert document["shards"][1:] == before["shards"][1:]


def test_hosts_equal_to_the_prior_count_leaves_the_map_unchanged(tmp_path):
    path = tmp_path / sb.BATCH_SHARDS_FILENAME
    _prior_map(path, ["pending"] * 10)
    before = _read(path)
    manifest = sb._ShardManifest.open(str(tmp_path), FINGERPRINT, 10, resume=True)

    manifest.flush()

    assert _read(path) == before


def test_hosts_above_the_prior_count_adds_the_new_indices(tmp_path):
    path = tmp_path / sb.BATCH_SHARDS_FILENAME
    _prior_map(path, ["pending"] * 5)
    points = _corner_points(8)
    manifest = sb._ShardManifest.open(str(tmp_path), FINGERPRINT, 8, resume=True)

    sb._prerecord_shards(manifest, [[point] for point in points])

    document = _read(path)
    assert document["hosts"] == 8
    assert [entry["index"] for entry in document["shards"]] == list(range(8))
    assert [entry["job_id"] for entry in document["shards"][:5]] == [
        f"klt-sim-prior-{index}" for index in range(5)
    ]
    new_ids = {entry["job_id"] for entry in document["shards"][5:]}
    assert len(new_ids) == 3
    assert not new_ids & {f"klt-sim-prior-{index}" for index in range(5)}


def test_a_map_with_a_hole_sorts_and_writes_without_error(tmp_path):
    """An empty shard is never pre-recorded, so the indices need not be
    contiguous; the map still sorts numerically and keeps ``hosts``."""
    path = tmp_path / sb.BATCH_SHARDS_FILENAME
    _prior_map(path, ["pending"] * 3)
    points = _corner_points(7)
    shards = [
        [points[0]],
        [points[1]],
        [points[2]],
        [points[3]],
        [points[4]],
        [],
        [points[5]],
    ]
    manifest = sb._ShardManifest.open(str(tmp_path), FINGERPRINT, 7, resume=True)

    sb._prerecord_shards(manifest, shards)

    document = _read(path)
    assert document["hosts"] == 7
    assert [entry["index"] for entry in document["shards"]] == [0, 1, 2, 3, 4, 6]


def test_attach_collect_partial_ignores_a_stale_tail_and_rewrites_the_map(
    tmp_path, monkeypatch
):
    """``--attach <map> --collect-partial`` reads ``hosts`` from the map and
    iterates exactly that many shards, so a stale tail beyond it is never
    probed; the attach's own flushes drop it from the file."""
    _split_runner(monkeypatch)
    monkeypatch.delenv(sb.MAX_JOB_SECONDS_ENV, raising=False)
    request, payload = _submit_shards(tmp_path)
    path = payload["manifest_path"]
    document = json.loads(open(path).read())
    assert document["hosts"] == 3
    document["shards"].append(
        {**document["shards"][2], "index": 3, "job_id": "klt-sim-stale-3"}
    )
    open(path, "w").write(json.dumps(document))

    corners, _, environment = _attach_shards(
        tmp_path, request, path, collect_partial=True
    )

    assert len(corners) == 10
    assert _lost(corners) == []
    assert "unfinished_shards" not in environment
    assert [entry["job_id"] for entry in environment["fleet"]] == [
        shard["job_id"] for shard in payload["shards"]
    ]
    after = json.loads(open(path).read())
    assert after["hosts"] == 3
    assert [entry["index"] for entry in after["shards"]] == [0, 1, 2]
    assert "klt-sim-stale-3" not in {entry["job_id"] for entry in after["shards"]}
