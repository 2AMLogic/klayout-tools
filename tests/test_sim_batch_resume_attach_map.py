"""The shard map a ``--resume`` run leaves behind stays readable by ``--attach``
(issue #8440).

Resume harvests the finished shards and re-splits the outstanding units into
new shards, so the map it writes must still list the harvested shards: a later
``--attach <map> [--collect-partial]`` is given the *original* request and must
find a job for every unit it can, however the completed shards were scattered.
The map is exercised through ``run_sim`` itself -- a partial first run, a
``--resume`` that is itself left unfinished (a run that finishes deletes its
map), then the attach -- never a hand-built map.
"""

from __future__ import annotations

import hashlib
import json
from types import SimpleNamespace

import pytest

from helpers.subprocess_fakes import fake_completed
from klayout_tools import sim
from klayout_tools import sim_batch as sb
from klayout_tools import sim_batch_shard_map as sbm
from test_sim_batch import (
    _batch_request,
    _capture,
    _corner_points,
    _FakeRunner,
    _install_fake_batch_transport,
    _launches,
    _sim_report,
    _split_runner,
    _status,
    _write_body,
    _write_request,
    uploaded_request_of,
)
from test_sim_batch_async import _attach_shards, _submit_shards
from test_sim_batch_shard_attach import _lost
from test_sim_batch_shard_map_truncate import FINGERPRINT, _prior_map, _read

pytestmark = pytest.mark.usefixtures("bare_name_ngspice_resolution")

UNITS = 12
HOSTS = 6  # two-unit shards: shard i holds units 2i and 2i + 1
TEMPERATURES = list(range(10, 10 + UNITS))
UNIT_IDS = [f"default/1.800V/{t}C" for t in TEMPERATURES]

CONTIGUOUS = (3, 4, 5)  # shards 0..2 complete: the front of the map
SCATTERED = (1, 4)  # shards 0, 2, 3, 5 complete: interleaved with the rest
PATTERNS = pytest.mark.parametrize(
    "failing_shards", [CONTIGUOUS, SCATTERED], ids=["contiguous", "scattered"]
)


def _shard_units(*shards):
    return {unit for shard in shards for unit in UNIT_IDS[2 * shard : 2 * shard + 2]}


def _digest(ids):
    return hashlib.sha256(json.dumps(list(ids)).encode("utf-8")).hexdigest()


def _unfinished(report):
    """The unit ids a report shows as not passed."""
    return {c["corner_id"] for c in report["corners"] if c["status"] != "pass"}


def _fleet(tmp_path, monkeypatch, **request_overrides):
    """A run_sim-level sharded batch run over ``UNITS`` units / ``HOSTS`` hosts
    against the fake S3 transport, sharing one artifacts dir. ``failing`` holds
    the unit ids whose shard job reports ``failed``; ``pinned`` forces a job id
    to a remote state; ``holder`` is the oracle for which job last received
    each unit."""
    runner = _FakeRunner()
    runner.default = fake_completed(_status("done"))
    _install_fake_batch_transport(monkeypatch, runner=runner)
    inner = sb._run_subprocess
    world = SimpleNamespace(
        runner=runner,
        failing=set(),
        pinned={},
        failed_jobs=set(),
        holder={},
        submitted=[],
    )

    def _transport(argv, timeout_s):
        captured = uploaded_request_of(argv)
        if captured is not None:
            document, job_id = captured
            points = sim._corner_points_from_wire(document["_explicit_points"])
            ids = [point.corner_id for point in points]
            runner.outputs_by_job[job_id] = {
                "report.json": _sim_report(points=points),
                "worker_environment.json": _capture(cpu_model=job_id),
            }
            world.submitted.append(ids)
            world.holder.update({unit: job_id for unit in ids})
            if world.failing & set(ids):
                world.failed_jobs.add(job_id)
        joined = " ".join(argv)
        if joined.endswith("status.json -"):
            for job_id, state in world.pinned.items():
                if job_id in joined:
                    return fake_completed(_status(state))
            if any(job_id in joined for job_id in world.failed_jobs):
                return fake_completed(_status("failed", exit_code="1"))
        return inner(argv, timeout_s)

    monkeypatch.setattr(sb, "_run_subprocess", _transport)
    _write_body(tmp_path)
    request = _batch_request(
        tmp_path,
        corners={"supply_v": {"vdd": [1.8]}, "temperature_c": TEMPERATURES},
        **request_overrides,
    )
    path = _write_request(tmp_path, request)
    artifacts = tmp_path / "artifacts"
    world.request_path = path
    world.map_path = artifacts / sb.BATCH_SHARDS_FILENAME
    world.read_map = lambda: json.loads(world.map_path.read_text())
    world.run = lambda **kw: sim.run_sim(
        str(path), artifacts_dir=str(artifacts), **{"hosts": HOSTS, **kw}
    )
    world.holder_jobs = lambda ids: {world.holder[unit] for unit in ids}
    return world


def _resumed_with_unfinished(
    tmp_path, monkeypatch, failing_shards, *, submit_first=False
):
    """A first run whose ``failing_shards`` jobs fail, then a ``--resume`` that
    completes every outstanding unit but the first and last: their
    replacement jobs fail, so the run ends unfinished and keeps its map.
    ``submit_first`` makes the first run a ``--submit-only``, whose map records
    the request identity."""
    world = _fleet(tmp_path, monkeypatch)
    world.failing = _shard_units(*failing_shards)
    first = world.run(submit_only=submit_first)
    if not submit_first:
        assert _unfinished(first) == world.failing
    outstanding = sorted(world.failing)
    world.unfinished = {outstanding[0], outstanding[-1]}
    world.failing = set(world.unfinished)
    resumed = world.run(resume=True)
    assert _unfinished(resumed) == world.unfinished
    world.failing = set()
    return world


@PATTERNS
@pytest.mark.parametrize("submit_first", [False, True], ids=["blocking", "submit-only"])
def test_submit_receipt_identifies_the_original_units_of_each_resumed_job(
    tmp_path, monkeypatch, failing_shards, submit_first
):
    world = _resumed_with_unfinished(
        tmp_path, monkeypatch, failing_shards, submit_first=submit_first
    )
    before = {row["job_id"]: row["units"] for row in world.read_map()["shards"]}
    launches = len(_launches(world.runner))
    receipt = world.run(submit_only=True)
    assert {row["job_id"] for row in receipt["shards"]} == set(before)
    for row in receipt["shards"]:
        start = row["unit_start"]
        assert UNIT_IDS[start : start + row["unit_count"]] == before[row["job_id"]]
    # Each returned job ID also attaches alone, to the units its row records.
    world.failed_jobs.clear()  # the fleet finishes every job
    for job_id, units in before.items():
        report = world.run(attach_job_id=job_id, hosts=1)
        assert [c["corner_id"] for c in report["corners"]] == units
        expected_temps = [TEMPERATURES[UNIT_IDS.index(unit)] for unit in units]
        assert [row["temperature_c"] for row in report["corners"]] == expected_temps
        assert not _unfinished(report)
    assert len(_launches(world.runner)) == launches


def test_submit_refuses_a_resumed_job_that_spans_disjoint_ranges(tmp_path, monkeypatch):
    world = _fleet(tmp_path, monkeypatch)
    world.failing = _shard_units(1, 3, 5)
    world.run(submit_only=True)
    world.run(resume=True, hosts=2)
    rows = world.read_map()["shards"]
    assert rows[0]["units"] == [UNIT_IDS[i] for i in (2, 3, 6)]
    before, calls = world.map_path.read_bytes(), len(world.runner.calls)

    with pytest.raises(sim.SimError, match="not a contiguous slice") as err:
        world.run(submit_only=True)
    assert err.value.code == "submit_only_unsupported"
    assert world.map_path.read_bytes() == before
    assert all("get-object" in argv for argv in world.runner.calls[calls:])


@pytest.mark.parametrize("case", ["changed-setting", "resumed", "older-client"])
def test_submit_refuses_a_map_whose_job_settings_it_cannot_verify(
    tmp_path, monkeypatch, case
):
    """Worker settings are outside the fingerprint, so a digest must match."""
    world = _fleet(tmp_path, monkeypatch)
    world.failing = _shard_units(1)
    assert _unfinished(world.run()) == world.failing
    assert "request_sha256" not in world.read_map()
    if case in {"changed-setting", "resumed"}:
        request = json.loads(world.request_path.read_text())
        request.setdefault("options", {})["retry_on_convergence_error"] = True
        world.request_path.write_text(json.dumps(request))
    if case == "resumed":
        world.run(resume=True)
        assert "dispatch_request_sha256" not in world.read_map()
    elif case == "older-client":
        document = world.read_map()
        del document["dispatch_request_sha256"]
        world.map_path.write_text(json.dumps(document))
    before, calls = world.map_path.read_bytes(), len(world.runner.calls)

    with pytest.raises(sim.SimError, match="cannot verify that the jobs") as err:
        world.run(submit_only=True)

    assert err.value.code == sb.BATCH_SHARD_MANIFEST_CODE
    assert world.map_path.read_bytes() == before
    assert all("get-object" in argv for argv in world.runner.calls[calls:])


@PATTERNS
def test_the_resumed_map_lists_every_unit_once_with_valid_digests(
    tmp_path, monkeypatch, failing_shards
):
    world = _resumed_with_unfinished(tmp_path, monkeypatch, failing_shards)

    document = world.read_map()

    assert document["schema_version"] == 1
    shards = document["shards"]
    assert [entry["index"] for entry in shards] == list(range(len(shards)))
    assert document["hosts"] == len(shards)
    units = [unit for entry in shards for unit in entry["units"]]
    assert sorted(units) == sorted(UNIT_IDS)
    assert all(entry["units_sha256"] == _digest(entry["units"]) for entry in shards)
    # The first run's finished shards are still listed, as collected.
    collected = {u for e in shards if e["state"] == "collected" for u in e["units"]}
    assert collected == set(UNIT_IDS) - world.unfinished


@PATTERNS
def test_collect_partial_attach_recovers_exactly_the_completed_units(
    tmp_path, monkeypatch, failing_shards
):
    world = _resumed_with_unfinished(tmp_path, monkeypatch, failing_shards)
    unfinished_jobs = world.holder_jobs(world.unfinished)
    world.pinned = {job: "running" for job in unfinished_jobs}
    submissions, launches = len(world.submitted), len(_launches(world.runner))

    report = world.run(attach_job_id=str(world.map_path), collect_partial=True)

    corners = report["corners"]
    assert [c["corner_id"] for c in corners] == UNIT_IDS
    assert {c["corner_id"] for c in _lost(corners)} == world.unfinished
    assert {c["corner_id"] for c in corners if c["status"] == "pass"} == (
        set(UNIT_IDS) - world.unfinished
    )
    remote = report["environment"]["remote"]
    assert {s["job_id"] for s in remote["unfinished_shards"]} == unfinished_jobs
    assert len(world.submitted) == submissions
    assert len(_launches(world.runner)) == launches


@PATTERNS
def test_plain_attach_of_a_fully_completed_resumed_map_recovers_the_full_report(
    tmp_path, monkeypatch, failing_shards
):
    world = _resumed_with_unfinished(tmp_path, monkeypatch, failing_shards)
    world.failed_jobs.clear()  # the two unfinished replacement jobs now finish
    submissions, launches = len(world.submitted), len(_launches(world.runner))

    report = world.run(attach_job_id=str(world.map_path))

    assert [c["corner_id"] for c in report["corners"]] == UNIT_IDS
    assert [c["status"] for c in report["corners"]] == ["pass"] * UNITS
    assert len(world.submitted) == submissions
    assert len(_launches(world.runner)) == launches


@PATTERNS
def test_a_second_resume_dispatches_only_what_is_still_outstanding(
    tmp_path, monkeypatch, failing_shards
):
    """The first resume was left unfinished. The next resume re-collects
    nothing already complete, submits exactly the units still outstanding,
    and (being unfinished itself) leaves a map that is still attachable."""
    world = _resumed_with_unfinished(tmp_path, monkeypatch, failing_shards)
    first_stuck, second_stuck = sorted(world.unfinished)
    complete_jobs = world.holder_jobs(set(UNIT_IDS) - world.unfinished)
    world.failing = {second_stuck}
    world.submitted.clear()
    calls_before = len(world.runner.calls)

    resumed = world.run(resume=True)

    assert sorted(world.submitted) == [[first_stuck], [second_stuck]]
    assert _unfinished(resumed) == {second_stuck}
    touched = " ".join(" ".join(argv) for argv in world.runner.calls[calls_before:])
    assert not [job for job in complete_jobs if job in touched]
    document = world.read_map()
    units = [unit for entry in document["shards"] for unit in entry["units"]]
    assert sorted(units) == sorted(UNIT_IDS)
    assert document["hosts"] == len(document["shards"])
    world.pinned = {world.holder[second_stuck]: "running"}
    attached = world.run(attach_job_id=str(world.map_path), collect_partial=True)
    assert {c["corner_id"] for c in _lost(attached["corners"])} == {second_stuck}
    assert [c["corner_id"] for c in attached["corners"]] == UNIT_IDS


# --- the manifest and the attach grouping, one layer down --------------------


def _resume_10_with_3_collected(tmp_path):
    path = tmp_path / sb.BATCH_SHARDS_FILENAME
    points = _prior_map(path, ["collected"] * 3 + ["pending"] * 7)
    manifest = sb._ShardManifest.open(str(tmp_path), FINGERPRINT, 7, resume=True)
    shards = [[point] for point in points[3:]]
    sb._prerecord_shards(manifest, shards, retain=True)
    return path, points, manifest


def test_a_10_shard_map_with_3_collected_resumed_as_7_lists_all_10(tmp_path):
    path, points, _ = _resume_10_with_3_collected(tmp_path)

    document = _read(path)

    assert document["hosts"] == 10
    assert [e["index"] for e in document["shards"]] == list(range(10))
    # The seven dispatched shards first, then the three harvested ones.
    assert [e["units"] for e in document["shards"]] == [
        [p.corner_id] for p in points[3:] + points[:3]
    ]
    assert [e["job_id"] for e in document["shards"][7:]] == [
        f"klt-sim-prior-{i}" for i in range(3)
    ]
    assert {e["state"] for e in document["shards"][7:]} == {"collected"}
    assert not {f"klt-sim-prior-{i}" for i in range(3, 10)} & {
        e["job_id"] for e in document["shards"][:7]
    }


def test_the_unlaunched_count_ignores_the_retained_entries(tmp_path):
    path = tmp_path / sb.BATCH_SHARDS_FILENAME
    points = _prior_map(path, ["submitted", "collected", "pending"])
    manifest = sb._ShardManifest.open(str(tmp_path), FINGERPRINT, 1, resume=True)
    sb._prerecord_shards(manifest, [[points[2]]], retain=True)
    assert _read(path)["shards"][1]["state"] == "submitted"

    assert manifest.unlaunched() == 0


def test_a_second_resume_of_the_written_map_rewrites_it_unchanged(tmp_path):
    path, points, _ = _resume_10_with_3_collected(tmp_path)
    before = _read(path)
    manifest = sb._ShardManifest.open(str(tmp_path), FINGERPRINT, 7, resume=True)
    shards = [[point] for point in points[3:]]

    sb._prerecord_shards(manifest, shards, retain=True)
    manifest.flush()

    assert _read(path) == before


def test_a_prior_entry_whose_units_fail_their_digest_is_not_retained(tmp_path):
    path = tmp_path / sb.BATCH_SHARDS_FILENAME
    points = _prior_map(path, ["collected"] * 3 + ["pending"] * 7)
    document = _read(path)
    document["shards"][1]["units"] = ["not-the-recorded-unit"]
    path.write_text(json.dumps(document))
    manifest = sb._ShardManifest.open(str(tmp_path), FINGERPRINT, 7, resume=True)
    shards = [[point] for point in points[3:]]

    sb._prerecord_shards(manifest, shards, retain=True)

    kept = _read(path)
    assert kept["hosts"] == 9
    assert "klt-sim-prior-1" not in {e["job_id"] for e in kept["shards"]}


def test_a_prior_entry_sharing_a_unit_with_a_dispatched_shard_is_dropped(tmp_path):
    path = tmp_path / sb.BATCH_SHARDS_FILENAME
    points = _prior_map(path, ["collected"] * 3 + ["pending"] * 7)
    manifest = sb._ShardManifest.open(str(tmp_path), FINGERPRINT, 8, resume=True)
    shards = [[point] for point in points[2:]]  # re-dispatches a collected unit

    sb._prerecord_shards(manifest, shards, retain=True)

    document = _read(path)
    units = [u for e in document["shards"] for u in e["units"]]
    assert sorted(units) == sorted({p.corner_id for p in points})
    assert document["hosts"] == len(document["shards"]) == 10
    assert "klt-sim-prior-2" not in {e["job_id"] for e in document["shards"]}


def _prior_entries(tmp_path, states):
    path = tmp_path / sb.BATCH_SHARDS_FILENAME
    points = _prior_map(path, states)
    return points, {str(e["index"]): e for e in _read(path)["shards"]}


def test_attach_groups_a_plain_map_exactly_as_the_hosts_slices(tmp_path):
    points, prior = _prior_entries(tmp_path, ["launched"] * 4)

    assert sbm.recorded_shards(prior, points, 4) == [[p] for p in points]


def test_attach_slices_a_map_without_recorded_units_by_hosts(tmp_path):
    points, prior = _prior_entries(tmp_path, ["launched"] * 4)
    for entry in prior.values():
        del entry["units"]

    assert sbm.recorded_shards(prior, points, 4) == [[p] for p in points]


def test_attach_ignores_an_entry_at_or_beyond_hosts(tmp_path):
    points, prior = _prior_entries(tmp_path, ["launched"] * 4)

    groups = sbm.recorded_shards(prior, points, 3)

    assert groups == [[points[0]], [points[1]], [points[2]], [points[3]]]


def test_attach_groups_an_unusable_entry_s_units_as_one_trailing_lost_group(tmp_path):
    points, prior = _prior_entries(tmp_path, ["launched"] * 4)
    prior["1"]["units"] = [points[0].corner_id]  # fails the digest
    prior["2"]["units"] = [points[2].corner_id, "tt_9.999_99"]  # unknown unit

    groups = sbm.recorded_shards(prior, points, 4)

    assert groups == [[points[0]], [], [], [points[3]], [points[1], points[2]]]


def test_attach_never_gives_two_shards_the_same_unit(tmp_path):
    points, prior = _prior_entries(tmp_path, ["launched"] * 3)
    twin = {**prior["0"], "index": 1, "job_id": "klt-sim-twin"}
    prior["1"] = twin

    groups = sbm.recorded_shards(prior, points, 3)

    assert groups == [[points[0]], [], [points[2]], [points[1]]]


def test_in_request_order_leaves_a_contiguous_merge_alone_and_sorts_a_scattered_one():
    points = _corner_points(4)
    corners = [{"corner_id": p.corner_id} for p in points]
    contiguous = [points[:2], points[2:]]
    scattered = [[points[2], points[0]], [points[3], points[1]]]
    shuffled = [corners[2], corners[0], corners[3], corners[1]]

    assert sbm.in_request_order(corners, points, contiguous) is corners
    assert sbm.in_request_order(shuffled, points, scattered) == corners
    # A merge that does not hold one corner per unit is left as it came.
    assert sbm.in_request_order(shuffled[:3], points, scattered) == shuffled[:3]


def test_recorded_units_accepts_only_a_digest_checked_non_empty_string_list(tmp_path):
    points, prior = _prior_entries(tmp_path, ["launched"] * 2)
    entry = prior["0"]

    assert sbm.recorded_units(entry) == [points[0].corner_id]
    for bad in (None, [], "unit", [7], [points[0].corner_id, 7]):
        assert sbm.recorded_units({**entry, "units": bad}) is None
    assert sbm.recorded_units({k: v for k, v in entry.items() if k != "units"}) is None


def test_attach_reports_an_entry_failing_its_digest_lost_and_keeps_request_order(
    tmp_path, monkeypatch
):
    """A map whose entry 1 lists tampered units: its three units are covered by
    no usable entry, so they are reported lost (never launched or guessed at),
    while the other shards are collected and the report stays in request order."""
    runner, _ = _split_runner(monkeypatch)
    monkeypatch.delenv(sb.MAX_JOB_SECONDS_ENV, raising=False)
    request, payload = _submit_shards(tmp_path)
    document = json.loads(open(payload["manifest_path"]).read())
    document["shards"][1]["units"] = ["tampered"]
    open(payload["manifest_path"], "w").write(json.dumps(document))
    launches = len(runner.argvs_matching("launch"))

    corners, _, _ = _attach_shards(tmp_path, request, payload["manifest_path"])

    # The fake worker names its corners `tt_1.800_N`, not the request's own ids,
    # so the order is checked by position: the lost units' real ids sit at 4..6.
    assert [c["corner_id"] for c in corners] == [
        f"tt/1.800V/{i}C" if i in (4, 5, 6) else f"tt_1.800_{i}" for i in range(10)
    ]
    lost = _lost(corners)
    assert [c["corner_id"] for c in lost] == [f"tt/1.800V/{i}C" for i in (4, 5, 6)]
    assert all(
        "no job for shard" in d["message"]
        for c in lost
        for d in c["diagnostics"]
        if d["code"] == "lost_shard"
    )
    assert [c["status"] for c in corners if c not in lost] == ["pass"] * 7
    assert len(runner.argvs_matching("launch")) == launches
