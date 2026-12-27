"""Regroup a reclaimed shard after its replacement was deferred at dispatch."""

from __future__ import annotations

import json

import pytest

from helpers.subprocess_fakes import fake_completed
from test_sim_batch import _launches
from test_sim_batch_resume_replacement import _THROTTLED, _assessed, _uploaded_bounds
from test_sim_batch_resume_running_shard import _abandoned, _codes, _Fleet, _unit

pytestmark = pytest.mark.usefixtures("bare_name_ngspice_resolution")


@pytest.mark.parametrize("limit", ["unit-cap", "split", "enforce", "warn"])
def test_later_resume_splits_a_shard_still_interrupted(tmp_path, monkeypatch, limit):
    fleet = _Fleet(tmp_path, monkeypatch, units=4, hosts=2)
    options = {}
    if limit == "unit-cap":
        options["max_units_per_job"] = 1
    else:
        request = json.loads(fleet.path.read_text())
        request["batch"]["job_ceiling_check"] = limit
        fleet.path.write_text(json.dumps(request))
    _abandoned(fleet)
    if limit != "unit-cap":
        monkeypatch.setenv("KLT_BATCH_MAX_JOB_SECONDS", "300")
    reclaimed = fleet.job(_unit(0))
    fleet.scripts[reclaimed] = ["interrupted"]
    bounds = _uploaded_bounds(monkeypatch)

    deferred = fleet.run(resume=True, **options)

    assert _codes(deferred) == {"lost_shard"}
    assert bounds == []
    assert fleet.entry(reclaimed)["units"] == [_unit(0), _unit(1)]

    recovered = fleet.run(resume=True, **options)

    assert [c["status"] for c in recovered["corners"]] == ["pass"] * 4
    assert sorted(fleet.submitted[2:]) == [[_unit(0)], [_unit(1)]]
    assert bounds == [240, 240]
    assert _assessed(recovered) == (1, 240)
    assert len(_launches(fleet.runner)) == 4


@pytest.mark.parametrize("hosts", [1, 2])
def test_reclaimed_shards_share_the_hosts_of_the_resume(tmp_path, monkeypatch, hosts):
    fleet = _Fleet(tmp_path, monkeypatch, units=6, hosts=3)
    _abandoned(fleet)
    for entry in fleet.read_map()["shards"]:
        fleet.scripts[entry["job_id"]] = ["interrupted"]
    fleet.hosts = hosts

    assert _codes(fleet.run(resume=True)) == {"lost_shard"}
    assert len(_launches(fleet.runner)) == 3

    report = fleet.run(resume=True)

    assert [c["status"] for c in report["corners"]] == ["pass"] * 6
    assert sorted(fleet.submitted[3:]) == [
        [_unit(i) for i in range(start, start + 6 // hosts)]
        for start in range(0, 6, 6 // hosts)
    ]
    assert len(_launches(fleet.runner)) == 3 + hosts


def test_deferred_replacement_rechecks_original_job(tmp_path, monkeypatch):
    fleet = _Fleet(tmp_path, monkeypatch, units=4, hosts=2)
    _abandoned(fleet)
    job = fleet.job(_unit(0))
    fleet.scripts[job] = ["interrupted"]
    options = {"resume": True, "max_units_per_job": 1}
    assert _codes(fleet.run(**options)) == {"lost_shard"}

    fleet.runner.queue(
        f"/{job}/job.json", fake_completed(returncode=254, stderr=_THROTTLED)
    )
    assert _codes(fleet.run(**options)) == {"lost_shard"}
    assert fleet.entry(job)["units"] == [_unit(0), _unit(1)]

    fleet.scripts[job] = ["running", "done"]
    report = fleet.run(**options)
    assert [c["status"] for c in report["corners"]] == ["pass"] * 4
    assert len(_launches(fleet.runner)) == 2


@pytest.mark.parametrize("recovered", ["running", "interrupted"])
def test_deferred_job_with_a_missing_contract_uses_its_current_status(
    tmp_path, monkeypatch, recovered
):
    fleet = _Fleet(tmp_path, monkeypatch, units=4, hosts=2)
    _abandoned(fleet)
    job = fleet.job(_unit(0))
    options = {"resume": True, "max_units_per_job": 1}
    fleet.scripts[job] = ["interrupted"]
    assert _codes(fleet.run(**options)) == {"lost_shard"}

    fleet.absent.add(job)
    fleet.scripts[job] = [recovered]
    report = fleet.run(**options)

    if recovered == "running":
        assert _codes(report) == {"lost_shard"}
        assert len(_launches(fleet.runner)) == 2
        assert fleet.entry(job)["units"] == [_unit(0), _unit(1)]
    else:
        assert [c["status"] for c in report["corners"]] == ["pass"] * 4
        assert sorted(fleet.submitted[2:]) == [[_unit(0)], [_unit(1)]]


def test_recovery_observed_on_partial_attach_restarts_the_grace(tmp_path, monkeypatch):
    fleet = _Fleet(tmp_path, monkeypatch, units=4, hosts=2)
    _abandoned(fleet)
    job = fleet.job(_unit(0))
    options = {"resume": True, "max_units_per_job": 1}
    fleet.scripts[job] = ["interrupted"]
    assert _codes(fleet.run(**options)) == {"lost_shard"}

    fleet.scripts[job] = ["running"]
    fleet.run(attach_job_id=str(fleet.map_path), collect_partial=True)
    # The job is interrupted again, but the fleet finishes it within this grace.
    fleet.scripts[job] = ["interrupted", "interrupted", "done"]
    assert _codes(fleet.run(**options)) == set()
    assert len(_launches(fleet.runner)) == 2
