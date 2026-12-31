"""The shard plan a ``--resume`` dispatch builds (issue #10613), one layer
under ``run_sim``: which prior shards keep their recorded job, how the plan
lists them, and how the map carries what the harvest read. The same behaviour
end to end lives in test_sim_batch_resume_running_shard.py."""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from helpers.subprocess_fakes import fake_completed
from klayout_tools import sim_batch as sb
from klayout_tools import sim_batch_resume_map as sbrm
from klayout_tools import sim_batch_shard_map as sbm
from test_sim_batch import _config, _corner_points
from test_sim_batch_resume_harvest import _harvest, _harvest_fixture
from test_sim_batch_shard_map_truncate import _prior_map

WAITED = "2026-12-01T00:00:00+00:00"
#: Stands, in the table below, for a shard the harvest did not read.
UNPROBED = object()


@pytest.mark.parametrize(
    ("state", "observed", "attached"),
    [
        ("pending", "running", False),
        ("submitted", None, False),
        ("collected", "running", False),
        ("launching", None, True),
        ("launching", "running", True),
        ("launched", None, True),
        ("launched", "running", True),
        ("launched", "interrupted", True),
        ("launched", "failed", False),
        ("launched", "done", False),
        ("launched", UNPROBED, False),
        ("launching", UNPROBED, False),
        (None, None, True),
    ],
)
def test_a_shard_is_kept_while_its_job_may_still_be_running(state, observed, attached):
    """``observed`` is what the harvest read (``None``: unreadable;
    ``UNPROBED``: it did not read this shard). A ``launching`` shard counts
    like a ``launched`` one: its job is launched again under its own id or
    polled (#11574), never replaced."""
    entry = {
        "job_id": "klt-sim-prior-0",
        "state": state,
        "units": ["tt_1.800_0"],
        "units_sha256": sb._ids_digest(["tt_1.800_0"]),
    }
    probed = {} if observed is UNPROBED else {"klt-sim-prior-0": observed}

    kept = sbm.attached(entry, probed)

    assert kept is attached


def test_the_plan_keeps_running_shards_and_splits_only_the_rest(tmp_path):
    """Shard 0 is harvested, shards 1 and 2 may still run, shard 3 failed:
    the two running shards come first, and the failed job's unit is the only
    one split again."""
    path = tmp_path / sb.BATCH_SHARDS_FILENAME
    points = _prior_map(path, ["collected", "launched", "launched", "launched"])
    manifest = sb._ShardManifest.open(str(tmp_path), "fp-truncate", 4, resume=True)
    manifest.probed = {
        "klt-sim-prior-1": "running",
        "klt-sim-prior-2": None,
        "klt-sim-prior-3": "failed",
    }

    shards = sbm.fleet_shards(manifest, points[1:], 4, False)

    assert [[p.corner_id for p in group] for group in shards] == [
        [point.corner_id] for point in points[1:]
    ]
    assert manifest.hosts == 3  # the plan's count: one listed shard per job


def test_the_plan_lists_more_shards_than_hosts_when_it_must(tmp_path):
    """``--hosts`` was lowered while every shard runs: none can be dropped, so
    the map counts them all and the units left over take one job."""
    path = tmp_path / sb.BATCH_SHARDS_FILENAME
    points = _prior_map(path, ["launched", "launched", "failed"])
    manifest = sb._ShardManifest.open(str(tmp_path), "fp-truncate", 2, resume=True)
    manifest.probed = {"klt-sim-prior-0": "running", "klt-sim-prior-1": "interrupted"}

    shards = sbm.fleet_shards(manifest, points, 2, False)

    assert [[p.corner_id for p in group] for group in shards] == [
        [point.corner_id] for point in points
    ]
    assert manifest.hosts == 3


def test_a_kept_group_keeps_its_job_id_at_its_new_index(tmp_path):
    """A shard kept with its job is matched to it by its units, not by
    position: shard 2's units, dispatched first, still run under its job."""
    path = tmp_path / sb.BATCH_SHARDS_FILENAME
    points = _prior_map(path, ["collected", "launched", "launched"])
    manifest = sb._ShardManifest.open(str(tmp_path), "fp-truncate", 2, resume=True)
    probed = {"klt-sim-prior-1": "running", "klt-sim-prior-2": "interrupted"}

    reusable, pending = sbm.dispatch_entries(
        manifest.prior, [[points[2]], [points[1]]], probed
    )

    assert reusable == {
        "0": {**manifest.prior["2"], "index": 0},
        "1": {**manifest.prior["1"], "index": 1},
    }
    assert pending == {}


def test_an_entry_that_may_not_be_running_is_matched_by_position_only(tmp_path):
    """Only a shard kept with its job moves between indices: an entry that
    never launched, or was collected, is reused at its own index alone."""
    path = tmp_path / sb.BATCH_SHARDS_FILENAME
    points = _prior_map(path, ["collected", "pending"])
    manifest = sb._ShardManifest.open(str(tmp_path), "fp-truncate", 1, resume=True)

    reusable, pending = sbm.dispatch_entries(manifest.prior, [[points[1]]], {})

    assert reusable == {}
    assert list(pending) == ["0"] and pending["0"]["state"] == "pending"
    assert pending["0"]["job_id"] != "klt-sim-prior-1"


def test_without_a_probe_record_the_plan_splits_as_it_always_did(tmp_path):
    """No harvest ran before this dispatch (nothing was probed): nothing says
    which jobs are alive, so the outstanding units are split under ``hosts``
    and matched by position, as before."""
    path = tmp_path / sb.BATCH_SHARDS_FILENAME
    points = _prior_map(path, ["collected", "launched", "launched"])
    manifest = sb._ShardManifest.open(str(tmp_path), "fp-truncate", 2, resume=True)

    shards = sbm.fleet_shards(manifest, points[1:], 2, False)

    assert shards == [points[1:2], points[2:3]]
    assert manifest.hosts == 2


def test_a_group_with_a_wait_stamp_from_an_earlier_client_keeps_its_job(tmp_path):
    """Before #11574 a ``launching`` shard a resume had waited out
    (``unstarted_waited_at``) took a new job the next time its status could
    not be read. The stamp no longer counts: the shard keeps its job."""
    path = tmp_path / sb.BATCH_SHARDS_FILENAME
    points = _prior_map(path, ["collected", "launching"])
    manifest = sb._ShardManifest.open(str(tmp_path), "fp-truncate", 1, resume=True)
    stamped = {**manifest.prior["1"], "unstarted_waited_at": WAITED}

    reusable, pending = sbm.dispatch_entries(
        {"1": stamped}, [[points[1]]], {"klt-sim-prior-1": None}
    )

    assert reusable == {"0": {**stamped, "index": 0, "units": [points[1].corner_id]}}
    assert pending == {}


def test_the_manifest_reads_the_harvests_probe_record_and_drops_it_on_write(tmp_path):
    path = tmp_path / sb.BATCH_SHARDS_FILENAME
    _prior_map(path, ["launched", "launched"])
    document = json.loads(path.read_text())
    document[sbm.PROBED_KEY] = {"klt-sim-prior-0": "running", "klt-sim-prior-1": None}
    path.write_text(json.dumps(document))

    manifest = sb._ShardManifest.open(str(tmp_path), "fp-truncate", 2, resume=True)

    assert manifest.probed == {"klt-sim-prior-0": "running", "klt-sim-prior-1": None}
    manifest.flush()
    assert sbm.PROBED_KEY not in json.loads(path.read_text())


def test_a_malformed_probe_record_is_ignored(tmp_path):
    path = tmp_path / sb.BATCH_SHARDS_FILENAME
    _prior_map(path, ["launched"])
    document = json.loads(path.read_text())
    document[sbm.PROBED_KEY] = "running"
    path.write_text(json.dumps(document))

    manifest = sb._ShardManifest.open(str(tmp_path), "fp-truncate", 1, resume=True)

    assert manifest.probed == {}


def test_the_harvest_leaves_its_probe_record_in_the_map(tmp_path, monkeypatch):
    runner, request, payload = _harvest_fixture(tmp_path, monkeypatch)
    jobs = [s["job_id"] for s in payload["shards"]]
    inner = sb._run_subprocess

    def unreadable(argv, timeout_s):
        joined = " ".join(argv)
        if joined.endswith("status.json -") and jobs[0] in joined:
            return fake_completed("", returncode=1, stderr="404 Not Found")
        return inner(argv, timeout_s)

    monkeypatch.setattr(sb, "_run_subprocess", unreadable)

    _harvest(tmp_path, request)

    document = json.loads(open(payload["manifest_path"]).read())
    assert document[sbm.PROBED_KEY] == {
        jobs[0]: None,
        jobs[1]: "done",
        jobs[2]: "done",
    }


def test_a_wait_stamp_from_an_earlier_client_is_cleared_once_launched(tmp_path):
    """No resume writes ``unstarted_waited_at`` any more, and a stamp an
    earlier client left goes when the job is seen launched, like the doubt
    about a timed-out launch."""
    path = tmp_path / sb.BATCH_SHARDS_FILENAME
    _prior_map(path, ["launching"])
    document = json.loads(path.read_text())
    document["shards"][0].update(
        unstarted_waited_at=WAITED, launch_outcome_unknown=True
    )
    path.write_text(json.dumps(document))
    manifest = sb._ShardManifest.open(str(tmp_path), "fp-truncate", 1, resume=True)

    manifest.mark(0, "launched")

    (entry,) = json.loads(path.read_text())["shards"]
    assert (entry["state"], entry["job_id"]) == ("launched", "klt-sim-prior-0")
    assert entry["unstarted_waited_at"] is None
    assert entry["launch_outcome_unknown"] is None
    assert "unstarted_waited_at" not in sbm.pending_entry(0, "klt-sim-new", "d")


def test_fleet_shards_without_a_retained_map_splits_as_before():
    points = _corner_points(5)
    empty = sb._ShardManifest("unused", "fp", 2)

    assert sbm.fleet_shards(None, points, 2, False) == [points[:3], points[3:]]
    assert sbm.fleet_shards(empty, points, 2, False) == [points[:3], points[3:]]
    assert sbm.fleet_shards(None, points, 2, True) == [points[:3], points[3:]]


def test_the_units_left_over_are_split_under_the_hosts_the_kept_shards_leave(tmp_path):
    path = tmp_path / sb.BATCH_SHARDS_FILENAME
    points = _prior_map(path, ["launched"] + ["failed"] * 4)
    manifest = sb._ShardManifest.open(str(tmp_path), "fp-truncate", 3, resume=True)
    manifest.probed = {"klt-sim-prior-0": "running"}

    shards = sbm.fleet_shards(manifest, points, 3, False)

    assert shards == [points[:1], points[1:3], points[3:]]
    assert manifest.hosts == 3


@pytest.mark.parametrize("second", ["repeats", "names-a-finished-unit"])
def test_an_entry_the_plan_cannot_keep_is_passed_over(tmp_path, second):
    """Two attached entries: the later one repeats the first one's unit, or
    names a unit that is not outstanding. Its other unit is dispatched."""
    path = tmp_path / sb.BATCH_SHARDS_FILENAME
    points = _prior_map(path, ["launched", "launched", "launched"])
    manifest = sb._ShardManifest.open(str(tmp_path), "fp-truncate", 2, resume=True)
    del manifest.prior["2"]
    shared = points[0] if second == "repeats" else points[2]
    units = [shared.corner_id, points[1].corner_id]
    manifest.prior["1"].update(units=units, units_sha256=sb._ids_digest(units))
    manifest.probed = {"klt-sim-prior-0": "running", "klt-sim-prior-1": "running"}

    kept, rest = sbm.kept_groups(manifest.prior, manifest.probed, points[:2])

    assert (kept, rest) == ([points[:1]], points[1:2])


@pytest.mark.parametrize(
    ("wanted", "recorded"), [(slice(0, 2), True), (slice(0, 1), False)]
)
def test_one_job_left_takes_the_fleet_path_only_for_a_shard_it_covers(
    tmp_path, wanted, recorded
):
    path = tmp_path / sb.BATCH_SHARDS_FILENAME
    points = _prior_map(path, ["collected", "launched"])
    document = json.loads(path.read_text())
    document[sbm.PROBED_KEY] = {"klt-sim-prior-1": "running"}
    path.write_text(json.dumps(document))
    checkpoint = SimpleNamespace(fingerprint="fp-truncate")

    answer = sbrm.resumes_a_recorded_shard(
        str(tmp_path), None, checkpoint, points[wanted]
    )

    assert answer is recorded


@pytest.mark.parametrize("resume", [False, True])
def test_a_run_without_a_shard_map_to_resume_never_resolves_the_fingerprint(
    tmp_path, resume
):
    """Fingerprinting reads every input, so an unsharded run must not pay for
    it: not on a first run beside an old map, nor on a resume without one."""
    points = _corner_points(1)
    if not resume:
        _prior_map(tmp_path / sb.BATCH_SHARDS_FILENAME, ["launched"])

    def unwanted():
        raise AssertionError("the fingerprint was resolved")

    checkpoint = object() if resume else None

    assert not sbrm.resumes_a_recorded_shard(
        str(tmp_path), unwanted, checkpoint, points
    )


def test_a_missing_shards_outstanding_units_stay_in_one_group(tmp_path):
    path = tmp_path / sb.BATCH_SHARDS_FILENAME
    points = _prior_map(path, ["launched"] * 3)
    manifest = sb._ShardManifest.open(str(tmp_path), "fp-truncate", 3, resume=True)
    entry = manifest.prior["1"]
    units = [point.corner_id for point in points]
    entry.update(units=units, units_sha256=sb._ids_digest(units))
    manifest.replacement_jobs = frozenset({entry["job_id"]})

    assert sbm.fleet_shards(manifest, points[1:], 2, False) == [points[1:]]


def test_a_missing_group_gives_up_its_slot_if_the_other_units_would_exceed_the_ceiling(
    tmp_path,
):
    path = tmp_path / sb.BATCH_SHARDS_FILENAME
    points = _prior_map(path, ["launched"] + ["failed"] * 5)
    manifest = sb._ShardManifest.open(str(tmp_path), "fp-truncate", 2, resume=True)
    manifest.replacement_jobs = frozenset({manifest.prior["0"]["job_id"]})
    config = _config(tmp_path, job_ceiling_check="enforce", max_job_seconds=480)

    assert sbm.fleet_shards(manifest, points, 2, False, config, 120.0) == [
        points[:3],
        points[3:],
    ]


@pytest.mark.parametrize("field", ["missing_jobs", sbm.REPLACEMENT_JOBS_KEY])
def test_an_invalid_replacement_jobs_record_refuses_resume(tmp_path, field):
    path = tmp_path / sb.BATCH_SHARDS_FILENAME
    _prior_map(path, ["launched"])
    document = json.loads(path.read_text())
    document[field] = {"klt-sim-prior-0": False}
    path.write_text(json.dumps(document))

    with pytest.raises(sb.SimError, match=f"{field} must be a list") as error:
        sb._ShardManifest.open(str(tmp_path), "fp-truncate", 1, resume=True)
    assert error.value.code == sb.BATCH_SHARD_MANIFEST_CODE
