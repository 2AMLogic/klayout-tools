"""What a ``--resume`` submits in place of a shard whose ``job.json`` is gone,
and where a shard it holds back sits in ``environment.remote.fleet[]``
(issue #10605). Fake transport only."""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from helpers.subprocess_fakes import fake_completed
from klayout_tools import sim
from klayout_tools import sim_batch as sb
from klayout_tools import sim_batch_shard_map as sbm
from test_sim_batch import _config, _launches
from test_sim_batch_resume_running_shard import UNREADABLE, _abandoned, _Fleet, _unit

_THROTTLED = (
    "An error occurred (SlowDown) when calling the HeadObject operation "
    "(reached max retries: 4): Please reduce your request rate."
)
_EXPIRED = "An error occurred (ExpiredToken): The provided token has expired."


def _abandoned_pair(tmp_path, monkeypatch, *, check=None):
    """Four units on two hosts, both shards launched and left behind. Returns
    the fleet, the shard to lose, its sibling and the ``timeout_seconds`` of
    every ``job.json`` uploaded from here on."""
    fleet = _Fleet(tmp_path, monkeypatch, units=4, hosts=2)
    if check is not None:
        request = json.loads(fleet.path.read_text())
        request["batch"]["job_ceiling_check"] = check
        fleet.path.write_text(json.dumps(request))
    _abandoned(fleet)
    missing, sibling = fleet.read_map()["shards"]
    fleet.absent.add(missing["job_id"])
    return fleet, missing, sibling, _uploaded_bounds(monkeypatch)


def _uploaded_bounds(monkeypatch):
    bounds: list[int] = []
    inner = sb._run_subprocess

    def transport(argv, timeout_s):
        if "cp" in argv:
            source, destination = argv[argv.index("cp") + 1 : argv.index("cp") + 3]
            if destination.endswith("/job.json") and os.path.isfile(source):
                bounds.append(json.loads(Path(source).read_text())["timeout_seconds"])
        return inner(argv, timeout_s)

    monkeypatch.setattr(sb, "_run_subprocess", transport)
    return bounds


def _assessed(report):
    ceiling = report["environment"]["remote"]["job_ceiling"]
    return ceiling["job_unit_count"], ceiling["job_bound_s"]


@pytest.mark.usefixtures("bare_name_ngspice_resolution")
def test_missing_shards_are_regrouped_when_resuming_with_fewer_hosts(
    tmp_path, monkeypatch
):
    fleet = _Fleet(tmp_path, monkeypatch, units=6, hosts=3)
    _abandoned(fleet)
    fleet.absent.update(entry["job_id"] for entry in fleet.read_map()["shards"])
    bounds = _uploaded_bounds(monkeypatch)
    fleet.hosts = 2

    report = fleet.run(resume=True)

    assert sorted(fleet.submitted[3:]) == [
        [_unit(0), _unit(1), _unit(2)],
        [_unit(3), _unit(4), _unit(5)],
    ]
    assert len(_launches(fleet.runner)) == 5
    assert bounds == [480, 480]
    assert _assessed(report) == (3, 480)
    assert report["environment"]["remote"]["job_ceiling"]["effective_hosts"] == 2


@pytest.mark.usefixtures("bare_name_ngspice_resolution")
@pytest.mark.parametrize("limit", ["ceiling", "unit-cap"])
def test_missing_shard_with_no_status_is_sized_before_submission(
    tmp_path, monkeypatch, limit
):
    fleet, missing, _, bounds = _abandoned_pair(
        tmp_path, monkeypatch, check="enforce" if limit == "ceiling" else None
    )
    fleet.scripts[missing["job_id"]] = [UNREADABLE]
    options = {}
    if limit == "ceiling":
        monkeypatch.setenv("KLT_BATCH_MAX_JOB_SECONDS", "300")
    else:
        options["max_units_per_job"] = 1

    report = fleet.run(resume=True, **options)

    assert [c["status"] for c in report["corners"]] == ["pass"] * 4
    assert sorted(fleet.submitted[2:]) == [[unit] for unit in missing["units"]]
    assert bounds == [240, 240]
    assert _assessed(report) == (1, 240)


@pytest.mark.usefixtures("bare_name_ngspice_resolution")
@pytest.mark.parametrize("limit", ["warn", "enforce", "split", "unit-cap"])
def test_a_late_404_cannot_submit_a_job_over_the_current_limits(
    tmp_path, monkeypatch, limit
):
    fleet, missing, _, bounds = _abandoned_pair(
        tmp_path, monkeypatch, check=None if limit == "unit-cap" else limit
    )
    job = missing["job_id"]
    fleet.scripts[job] = ["running", "done"]
    options = {}
    if limit == "unit-cap":
        options["max_units_per_job"] = 1
    else:
        monkeypatch.setenv("KLT_BATCH_MAX_JOB_SECONDS", "300")

    report = fleet.run(resume=True, **options)

    assert bounds == []
    assert len(_launches(fleet.runner)) == 2
    for corner in report["corners"][:2]:
        (diagnostic,) = corner["diagnostics"]
        assert diagnostic["code"] == "lost_shard"
        assert job in diagnostic["message"]
        assert "after planning" in diagnostic["message"]
    assert fleet.entry(job)["units"] == missing["units"]

    fleet.scripts[job] = ["done"]
    report = fleet.run(resume=True, **options)

    assert [c["status"] for c in report["corners"]] == ["pass"] * 4
    assert bounds == [240, 240]


@pytest.mark.usefixtures("bare_name_ngspice_resolution")
def test_replacement_that_fits_stays_one_job_and_is_the_reported_bound(
    tmp_path, monkeypatch
):
    fleet, missing, _, bounds = _abandoned_pair(tmp_path, monkeypatch)

    report = fleet.run(resume=True)

    assert fleet.submitted[2:] == [missing["units"]]
    assert bounds == [360]
    assert _assessed(report) == (2, 360)


@pytest.mark.usefixtures("bare_name_ngspice_resolution")
@pytest.mark.parametrize("check", [None, "enforce", "split"])
def test_replacement_over_the_ceiling_is_split_like_the_plan(
    tmp_path, monkeypatch, check
):
    fleet, missing, _, bounds = _abandoned_pair(tmp_path, monkeypatch, check=check)
    monkeypatch.setenv("KLT_BATCH_MAX_JOB_SECONDS", "300")

    report = fleet.run(resume=True)

    assert [c["status"] for c in report["corners"]] == ["pass"] * 4
    assert sorted(fleet.submitted[2:]) == [[unit] for unit in missing["units"]]
    assert bounds == [240, 240]
    assert _assessed(report) == (1, 240)


@pytest.mark.usefixtures("bare_name_ngspice_resolution")
def test_replacement_over_the_unit_cap_is_split(tmp_path, monkeypatch):
    fleet, missing, _, bounds = _abandoned_pair(tmp_path, monkeypatch)

    fleet.run(resume=True, max_units_per_job=1)

    assert sorted(fleet.submitted[2:]) == [[unit] for unit in missing["units"]]
    assert bounds == [240, 240]


@pytest.mark.usefixtures("bare_name_ngspice_resolution")
def test_unit_cap_adds_a_job_beside_a_running_sibling(tmp_path, monkeypatch):
    fleet, missing, sibling, bounds = _abandoned_pair(tmp_path, monkeypatch)
    fleet.scripts[sibling["job_id"]] = ["running", "done"]

    report = fleet.run(resume=True, max_units_per_job=1)

    assert [c["status"] for c in report["corners"]] == ["pass"] * 4
    assert sorted(fleet.submitted[2:]) == [[unit] for unit in missing["units"]]
    assert bounds == [240, 240]


def _uneven_map(tmp_path, monkeypatch, *, check, **overrides):
    """A retained map of four units: a running one-unit shard beside a
    three-unit one whose job is gone, under a two-unit ceiling."""
    monkeypatch.setenv("KLT_BATCH_MAX_JOB_SECONDS", "360")
    points = [sim.CornerPoint("tt", {"vdd": 1.8}, temp) for temp in range(4)]
    entries = []
    for index, units in enumerate([points[:1], points[1:]]):
        ids = [point.corner_id for point in units]
        entries.append(
            {
                "index": index,
                "job_id": f"klt-sim-prior-{index}",
                "units": ids,
                "units_sha256": sb._ids_digest(ids),
                "state": "launched",
            }
        )
    document = {
        "schema_version": 1,
        "fingerprint": "fp",
        "hosts": 2,
        "shards": entries,
        "probed": {"klt-sim-prior-0": "running"},
        "missing_jobs": ["klt-sim-prior-1"],
    }
    (tmp_path / sb.BATCH_SHARDS_FILENAME).write_text(json.dumps(document))
    manifest = sb._ShardManifest.open(str(tmp_path), "fp", 2, resume=True)
    config = _config(
        tmp_path, job_ceiling_check=check, max_job_seconds=360, **overrides
    )
    ceiling = sb.assess_job_ceiling(
        unit_count=4, per_unit_timeout_s=120.0, config=config, hosts=2
    )

    def shards(hosts=2):
        return sbm.fleet_shards(manifest, points, hosts, False, config, 120.0, ceiling)

    return points, ceiling, shards


def test_enforce_refuses_a_job_the_running_shards_leave_no_host_to_split(
    tmp_path, monkeypatch
):
    points, ceiling, shards = _uneven_map(tmp_path, monkeypatch, check="enforce")
    planned = dict(ceiling)

    with pytest.raises(sim.SimError) as error:
        shards()

    assert error.value.code == sb.BATCH_JOB_CEILING_CODE
    assert "set remote.hosts to at least 3" in str(error.value)
    assert 'under job_ceiling_check "warn" or "split"' in str(error.value)
    assert ceiling == planned
    assert shards(hosts=3) == [points[:1], points[1:3], points[3:]]


def test_warn_reports_the_bound_of_a_job_larger_than_planned(tmp_path, monkeypatch):
    points, ceiling, shards = _uneven_map(tmp_path, monkeypatch, check="warn")

    assert shards() == [points[:1], points[1:]]
    assert (ceiling["job_unit_count"], ceiling["job_bound_s"]) == (3, 480)
    assert ceiling["exceeds_ceiling"] is True
    assert ceiling["recommended_hosts"] == 3
    assert "set remote.hosts to at least 3" in ceiling["warning"]
    assert "request.batch.max_units_per_job (--max-units-per-job)" in ceiling["warning"]
    assert "--resume would submit a job of 3 units" in ceiling["warning"]


def test_the_offered_unit_cap_clears_the_resume_warning(tmp_path, monkeypatch):
    points, ceiling, shards = _uneven_map(
        tmp_path, monkeypatch, check="warn", max_units_per_job=2
    )

    assert shards() == [points[:1], points[1:3], points[3:]]
    assert ceiling["exceeds_ceiling"] is False
    assert "warning" not in ceiling


@pytest.mark.usefixtures("bare_name_ngspice_resolution")
@pytest.mark.parametrize("unreadable", [(0,), (0, 1)], ids=["one", "both"])
def test_shard_held_by_the_harvest_keeps_its_fleet_slot(
    tmp_path, monkeypatch, unreadable
):
    fleet = _Fleet(tmp_path, monkeypatch, units=4, hosts=2)
    _abandoned(fleet)
    jobs = [entry["job_id"] for entry in fleet.read_map()["shards"]]
    for index in unreadable:
        fleet.runner.queue(
            f"{jobs[index]}/job.json",
            fake_completed(returncode=254, stderr=_THROTTLED),
        )

    report = fleet.run(resume=True)

    remote = report["environment"]["remote"]
    assert [entry and entry["job_id"] for entry in remote["fleet"]] == [
        None if index in unreadable else job for index, job in enumerate(jobs)
    ]
    assert remote["unrun_units"] == 2 * len(unreadable)
    assert remote["resumable"] is True
    assert len(_launches(fleet.runner)) == 2


@pytest.mark.usefixtures("bare_name_ngspice_resolution")
def test_expired_credentials_read_the_same_for_running_and_finished_shards(
    tmp_path, monkeypatch
):
    """The finished shard is looked up by the harvest, the running one by
    dispatch."""
    fleet = _Fleet(tmp_path, monkeypatch, units=4, hosts=2)
    _abandoned(fleet)
    finished, running = (entry["job_id"] for entry in fleet.read_map()["shards"])
    fleet.scripts[running] = ["running", "done"]
    for job in (finished, running):
        fleet.runner.queue(
            f"{job}/job.json", fake_completed(returncode=254, stderr=_EXPIRED)
        )

    report = fleet.run(resume=True)

    for index, corner in enumerate(report["corners"]):
        assert corner["corner_id"] == _unit(index)
        (diagnostic,) = corner["diagnostics"]
        assert diagnostic["code"] == sb.BATCH_LAUNCH_CREDENTIALS_CODE
    assert len(_launches(fleet.runner)) == 2


@pytest.mark.usefixtures("bare_name_ngspice_resolution")
def test_every_lost_shard_keeps_its_fleet_slot_across_harvest_and_dispatch(
    tmp_path, monkeypatch
):
    fleet = _Fleet(tmp_path, monkeypatch, units=6, hosts=3)
    _abandoned(fleet)
    collected, finished, running = (
        entry["job_id"] for entry in fleet.read_map()["shards"]
    )
    fleet.scripts[running] = ["running", "done"]
    for job in (finished, running):
        fleet.runner.queue(
            f"{job}/job.json", fake_completed(returncode=254, stderr=_THROTTLED)
        )

    report = fleet.run(resume=True)

    assert [c["diagnostics"][0]["code"] for c in report["corners"][2:]] == [
        "lost_shard"
    ] * 4
    remote = report["environment"]["remote"]
    assert remote["capacity_retry_passes"] == {"0": 0}
    assert [entry and entry["job_id"] for entry in remote["fleet"]] == [
        collected,
        None,
        None,
    ]
    assert {entry["job_id"] for entry in fleet.read_map()["shards"]} == {
        collected,
        finished,
        running,
    }
    assert [c["status"] for c in fleet.run(resume=True)["corners"]] == ["pass"] * 6
    assert len(_launches(fleet.runner)) == 3


@pytest.mark.usefixtures("bare_name_ngspice_resolution")
def test_a_held_running_job_keeps_its_host_slot(tmp_path, monkeypatch):
    """The harvest cannot look the job up, then reads it ``running``: it holds
    one of the two hosts, so the two missing shards share the other."""
    fleet = _Fleet(tmp_path, monkeypatch, units=6, hosts=3)
    _abandoned(fleet)
    held, *gone = fleet.read_map()["shards"]
    fleet.scripts[held["job_id"]] = [UNREADABLE] * 3 + ["running"]
    fleet.runner.queue(
        f"{held['job_id']}/job.json",
        fake_completed(returncode=254, stderr=_THROTTLED),
    )
    fleet.absent.update(entry["job_id"] for entry in gone)
    bounds = _uploaded_bounds(monkeypatch)
    fleet.hosts = 2

    report = fleet.run(resume=True)

    assert fleet.submitted[3:] == [[_unit(index) for index in range(2, 6)]]
    assert bounds == [600]
    assert _assessed(report) == (4, 600)
    assert [c["status"] for c in report["corners"]] == ["error"] * 2 + ["pass"] * 4

    fleet.scripts.clear()
    assert [c["status"] for c in fleet.run(resume=True)["corners"]] == ["pass"] * 6
    assert len(_launches(fleet.runner)) == 4


@pytest.mark.usefixtures("bare_name_ngspice_resolution")
def test_late_404s_stay_within_the_hosts_of_the_resume(tmp_path, monkeypatch):
    """Three jobs read ``running`` and are gone at dispatch, under two hosts:
    one job each would be three, so the next resume regroups them."""
    fleet = _Fleet(tmp_path, monkeypatch, units=6, hosts=3)
    _abandoned(fleet)
    for entry in fleet.read_map()["shards"]:
        fleet.absent.add(entry["job_id"])
        fleet.scripts[entry["job_id"]] = ["running", "done"]
    bounds = _uploaded_bounds(monkeypatch)
    fleet.hosts = 2

    report = fleet.run(resume=True)

    assert bounds == []
    assert len(_launches(fleet.runner)) == 3
    for corner in report["corners"]:
        (diagnostic,) = corner["diagnostics"]
        assert "after planning" in diagnostic["message"]
        assert "remote.hosts" in diagnostic["message"]

    fleet.scripts.clear()
    report = fleet.run(resume=True)

    assert [c["status"] for c in report["corners"]] == ["pass"] * 6
    assert bounds == [480, 480]
    assert len(_launches(fleet.runner)) == 5


@pytest.mark.usefixtures("bare_name_ngspice_resolution")
def test_an_admitted_late_replacement_is_the_reported_bound(tmp_path, monkeypatch):
    fleet, missing, _, bounds = _abandoned_pair(tmp_path, monkeypatch)
    fleet.scripts[missing["job_id"]] = ["running", "done"]

    report = fleet.run(resume=True)

    assert fleet.submitted[2:] == [missing["units"]]
    assert bounds == [360]
    assert _assessed(report) == (2, 360)


@pytest.mark.usefixtures("bare_name_ngspice_resolution")
def test_the_host_cap_does_not_count_a_held_job_twice(tmp_path, monkeypatch):
    """Two units are outstanding under four hosts. Two hosts are held, so two
    are free, though the dispatch itself is capped to two hosts."""
    fleet = _Fleet(tmp_path, monkeypatch, units=6, hosts=3)
    _abandoned(fleet)
    first, second, gone = (entry["job_id"] for entry in fleet.read_map()["shards"])
    for held in (first, second):
        fleet.scripts[held] = [UNREADABLE] * 3 + ["running"]
        fleet.runner.queue(
            f"{held}/job.json", fake_completed(returncode=254, stderr=_THROTTLED)
        )
    fleet.absent.add(gone)
    monkeypatch.setenv("KLT_BATCH_MAX_JOB_SECONDS", "300")
    bounds = _uploaded_bounds(monkeypatch)
    fleet.hosts = 4

    fleet.run(resume=True)

    assert sorted(fleet.submitted[3:]) == [[_unit(4)], [_unit(5)]]
    assert bounds == [240, 240]


@pytest.mark.usefixtures("bare_name_ngspice_resolution")
def test_late_single_unit_replacement_over_the_ceiling_warns(
    tmp_path, monkeypatch, capsys
):
    fleet = _Fleet(tmp_path, monkeypatch, units=2, hosts=2)
    _abandoned(fleet)
    job = fleet.job(_unit(0))
    fleet.scripts[job] = ["running", "done"]
    fleet.absent.add(job)
    monkeypatch.setenv("KLT_BATCH_MAX_JOB_SECONDS", "200")

    report = fleet.run(resume=True)

    assert fleet.submitted[2:] == [[_unit(0)]]
    ceiling = report["environment"]["remote"]["job_ceiling"]
    assert _assessed(report) == (1, 240)
    assert ceiling["exceeds_ceiling"] is True
    assert ceiling["warning"] in capsys.readouterr().err
