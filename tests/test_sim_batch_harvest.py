"""The ``--resume`` harvest collects a retained shard map concurrently (issue
#11772): at most ``HARVEST_MAX_CONCURRENT`` shards at a time, with the serial
harvest's result whatever order they complete in, and every collected shard
durable at once. Through ``harvest_resume_shards`` against the fake S3
transport; the same through ``run_sim`` lives in test_sim_batch_harvest_run.py,
and the harvest's skip notices and refusals in test_sim_batch_resume_harvest*.py.
"""

from __future__ import annotations

import json
import shutil
import threading
from pathlib import Path

import pytest

from helpers.subprocess_fakes import fake_completed, job_id_of
from klayout_tools import sim_batch as sb
from klayout_tools import sim_batch_harvest as sbh
from klayout_tools.sim_batch_errored_retry import SUPERSEDED_FIELD
from test_sim_batch import _corner_points, _status
from test_sim_batch_resume_harvest import _harvest, _harvest_fixture, _report_ids

pytestmark = pytest.mark.usefixtures("bare_name_ngspice_resolution")

#: Fields a harvest stamps with the wall clock, so two harvests of one map
#: differ in them and nothing else.
_CLOCKED = ("client_collected_at", "client_status_terminal_at", "collected_at")
_THROTTLED = (
    "An error occurred (SlowDown) when calling the HeadObject operation "
    "(reached max retries: 4): Please reduce your request rate."
)


class _Downloads:
    """Route every output download through ``hook``; the rest of the
    transport stays the fixture's. Tests swap ``hook`` between harvests."""

    def __init__(self, monkeypatch) -> None:
        inner = sb._run_subprocess
        self.hook = lambda _job: None

        def transport(argv, timeout_s):
            joined = " ".join(argv)
            if "outputs/" in joined and "--recursive" in joined:
                self.hook(job_id_of(joined))
            return inner(argv, timeout_s)

        monkeypatch.setattr(sb, "_run_subprocess", transport)


def _states(monkeypatch, states):
    """Answer each job's ``status.json`` from ``states``; a ``failed`` job
    failed its command (exit 1), as a real one does."""
    inner = sb._run_subprocess

    def transport(argv, timeout_s):
        joined = " ".join(argv)
        if joined.endswith("status.json -"):
            for job, state in states.items():
                if job in joined:
                    failed = {"exit_code": "1"} if state == "failed" else {}
                    return fake_completed(_status(state, **failed))
        return inner(argv, timeout_s)

    monkeypatch.setattr(sb, "_run_subprocess", transport)


def _without_clock(entry):
    """A ``fleet[]`` slot (``None`` for a held shard) or a map entry, with its
    wall-clock stamps dropped."""
    if entry is None:
        return None
    return {key: value for key, value in entry.items() if key not in _CLOCKED}


def test_every_done_shard_is_collected_at_once_and_returned_in_map_order(
    tmp_path, monkeypatch
):
    """Three done shards. Each download waits until all three are in flight,
    which a harvest one at a time could never satisfy, and the result still
    follows map order -- corners, ``fleet[]`` -- whatever order they complete
    in. Each shard is handed to ``on_collected`` with its map index as soon
    as it is collected."""
    runner, request, payload = _harvest_fixture(tmp_path, monkeypatch)
    jobs = [s["job_id"] for s in payload["shards"]]
    launches = len(runner.argvs_matching("launch"))
    barrier = threading.Barrier(len(jobs), timeout=30)
    downloads = _Downloads(monkeypatch)
    downloads.hook = lambda _job: barrier.wait()
    collected: list[int] = []

    corners, engine_version, environment = _harvest(
        tmp_path,
        request,
        on_collected=lambda result, _entry: collected.append(result[3]),
    )

    assert [corner["corner_id"] for corner in corners] == [
        f"tt_1.800_{index}" for index in range(10)
    ]
    assert engine_version == "46"
    assert [entry["job_id"] for entry in environment["fleet"]] == jobs
    assert [entry["resumed"] for entry in environment["fleet"]] == [True] * 3
    assert sorted(collected) == [0, 1, 2]
    document = json.loads(open(payload["manifest_path"]).read())
    assert [entry["state"] for entry in document["shards"]] == ["collected"] * 3
    assert len(runner.argvs_matching("launch")) == launches  # never launches


def test_on_collected_receives_the_shards_fleet_slot_and_nothing_for_a_skip(
    tmp_path, monkeypatch
):
    """``on_collected`` sees a collected shard's result with the job block
    its ``fleet[]`` slot holds; a shard left outstanding (running, unreadable,
    terminally failed) is not collected, so it is not recorded either."""
    runner, request, payload = _harvest_fixture(tmp_path, monkeypatch)
    jobs = [s["job_id"] for s in payload["shards"]]
    _states(monkeypatch, {jobs[1]: "running", jobs[2]: "failed"})
    monkeypatch.setattr(sbh, "_STATUS_READ_BACKOFF_S", 0.0)
    seen: list[tuple[str, int, dict | None]] = []

    def record(result, entry):
        job = entry["job_id"] if entry is not None else None
        seen.append((job, result[3], entry))

    corners, _, environment = _harvest(tmp_path, request, on_collected=record)

    assert {c["corner_id"] for c in corners if c["status"] == "pass"} == {
        f"tt_1.800_{index}" for index in range(4)
    }
    assert [(job, index) for job, index, _ in seen] == [(jobs[0], 0)]
    assert seen[0][2] == environment["fleet"][0]  # the very slot the merge keeps
    assert seen[0][2]["resumed"] is True


def test_concurrent_harvest_skips_a_superseded_job_with_a_contested_unit(
    tmp_path, monkeypatch
):
    runner, request, payload = _harvest_fixture(tmp_path, monkeypatch)
    path = Path(payload["manifest_path"])
    document = json.loads(path.read_text())
    old, *current = document["shards"]
    old[SUPERSEDED_FIELD] = "2026-12-29T00:00:00+00:00"
    path.write_text(json.dumps(document))
    launches = len(runner.argvs_matching("launch"))
    downloaded: list[str] = []
    _Downloads(monkeypatch).hook = downloaded.append

    corners, _, environment = _harvest(
        tmp_path, request, contested=frozenset({"tt_1.800_0"})
    )

    expected = [entry["job_id"] for entry in current]
    assert sorted(downloaded) == sorted(expected)
    assert [entry["job_id"] for entry in environment["fleet"]] == expected
    assert _report_ids(corners) == {f"tt_1.800_{i}" for i in range(4, 10)}
    assert json.loads(path.read_text())["shards"][0] == old
    assert len(runner.argvs_matching("launch")) == launches


@pytest.mark.parametrize("max_concurrent", [1, 2])
def test_collection_never_exceeds_max_concurrent(tmp_path, monkeypatch, max_concurrent):
    """At most ``max_concurrent`` downloads are in flight at once: the pool's
    width, never the shard count."""
    runner, request, _payload = _harvest_fixture(tmp_path, monkeypatch)
    inflight = {"now": 0, "peak": 0}
    release = threading.Event()

    def download(_job):
        inflight["now"] += 1
        inflight["peak"] = max(inflight["peak"], inflight["now"])
        release.wait(0.05)
        inflight["now"] -= 1

    downloads = _Downloads(monkeypatch)
    downloads.hook = download

    corners, _, _ = _harvest(tmp_path, request, max_concurrent=max_concurrent)

    assert inflight["peak"] <= max_concurrent
    assert len(corners) == 10


def test_a_stop_keeps_the_shards_collected_before_it(tmp_path, monkeypatch):
    """A collector that raises ends the harvest with that exception, as the
    serial loop's first failing shard did. Shards whose outputs were collected
    by then are already recorded -- ``on_collected`` saw them and the map
    stamps them ``collected`` -- so a harvest that resumes with them known
    downloads only the rest."""
    runner, request, payload = _harvest_fixture(tmp_path, monkeypatch)
    jobs = [s["job_id"] for s in payload["shards"]]
    started = threading.Barrier(3, timeout=30)  # every download has begun
    in_flight = threading.Event()
    monkeypatch.setattr(sbh, "_STATUS_READ_BACKOFF_S", 0.0)

    def download(job):
        started.wait()
        if job == jobs[1]:
            raise KeyboardInterrupt("client terminated")
        if job == jobs[2]:
            in_flight.wait(0.5)  # still downloading when the stop lands

    downloads = _Downloads(monkeypatch)
    downloads.hook = download
    recorded: list[int] = []
    harvest = dict(on_collected=lambda result, _entry: recorded.append(result[3]))

    with pytest.raises(KeyboardInterrupt):
        _harvest(tmp_path, request, **harvest)

    # The slow download finished on the way out, so it counts as collected.
    assert sorted(recorded) == [0, 2]
    document = json.loads(open(payload["manifest_path"]).read())
    assert [entry["state"] for entry in document["shards"]] == [
        "collected",
        "launched",
        "collected",
    ]

    downloaded: list[str] = []
    downloads.hook = downloaded.append
    corners, _, _ = _harvest(
        tmp_path,
        request,
        known=[
            point.corner_id
            for index, point in enumerate(_corner_points(10))
            if index not in (4, 5, 6)
        ],
        **harvest,
    )

    assert downloaded == [jobs[1]]
    assert _report_ids(corners) == {f"tt_1.800_{i}" for i in (4, 5, 6)}
    assert sorted(recorded) == [0, 1, 2]


@pytest.mark.parametrize(
    ("states", "throttled"),
    [
        ({1: "running"}, ()),
        ({1: "failed", 2: "interrupted"}, ()),
        ({0: "timeout", 2: "running"}, ()),
        ({}, (2,)),  # a failed lookup holds shard 2's units back
    ],
    ids=["running", "failed+interrupted", "timeout+running", "held"],
)
def test_the_concurrent_harvest_matches_the_serial_one(
    tmp_path, monkeypatch, states, throttled
):
    """Whatever each shard's remote state, a harvest eight wide returns what
    one shard at a time returns -- corners, engine version, ``fleet[]`` with
    its ``resumed`` flags and the ``None`` slot of a held shard -- and leaves
    the same map, probe record and replacement jobs, so the dispatch planned
    after it launches the same jobs."""
    runner, request, payload = _harvest_fixture(tmp_path, monkeypatch)
    jobs = [s["job_id"] for s in payload["shards"]]
    _states(monkeypatch, {jobs[index]: state for index, state in states.items()})
    for index in throttled:
        _throttled_lookup(monkeypatch, jobs[index])
    monkeypatch.setattr(sbh, "_STATUS_READ_BACKOFF_S", 0.0)
    widths = {"serial": 1, "concurrent": 8}
    artifacts = {}
    for width in widths:
        artifacts[width] = tmp_path / f"artifacts-{width}"
        shutil.copytree(tmp_path / "artifacts", artifacts[width])

    results = {
        width: _harvest(
            tmp_path, request, artifacts_dir=str(artifacts[width]), max_concurrent=size
        )
        for width, size in widths.items()
    }

    serial, concurrent = results["serial"], results["concurrent"]
    assert concurrent[0] == serial[0]
    assert concurrent[1] == serial[1]
    assert [_without_clock(entry) for entry in concurrent[2]["fleet"]] == [
        _without_clock(entry) for entry in serial[2]["fleet"]
    ]
    assert (None in serial[2]["fleet"]) == bool(throttled)
    left = _map(artifacts, "serial")["shards"]
    assert any(entry["state"] != "collected" for entry in left)
    assert _map(artifacts, "concurrent") == _map(artifacts, "serial")


def _map(artifacts, width):
    """The map a harvest left, without its wall-clock stamps."""
    document = json.loads((artifacts[width] / sb.BATCH_SHARDS_FILENAME).read_text())
    return {**document, "shards": [_without_clock(e) for e in document["shards"]]}


def _throttled_lookup(monkeypatch, job):
    """Make ``job``'s ``job.json`` lookup fail throttled, so the harvest holds
    its units back for this invocation (#10605)."""
    inner = sb._run_subprocess

    def transport(argv, timeout_s):
        if "head-object" in argv and f"jobs/{job}/job.json" in " ".join(argv):
            return fake_completed(returncode=254, stderr=_THROTTLED)
        return inner(argv, timeout_s)

    monkeypatch.setattr(sb, "_run_subprocess", transport)


def test_a_harvest_with_nothing_to_probe_writes_no_map(tmp_path, monkeypatch):
    """Every unit already known: nothing is probed or collected, so the map
    is not rewritten and nothing is handed to ``on_collected``."""
    runner, request, payload = _harvest_fixture(tmp_path, monkeypatch)
    before = open(payload["manifest_path"], "rb").read()
    seen: list[int] = []

    corners, engine_version, environment = _harvest(
        tmp_path,
        request,
        known=[point.corner_id for point in _corner_points(10)],
        on_collected=lambda result, _entry: seen.append(result[3]),
    )

    assert (corners, engine_version, environment) == ([], None, None)
    assert seen == []
    assert open(payload["manifest_path"], "rb").read() == before
    assert not runner.argvs_matching("status.json")
