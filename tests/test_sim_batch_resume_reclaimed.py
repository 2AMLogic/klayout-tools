"""Replace a reclaimed shard in one ``--resume``, regrouped under the current
limits (issue #12247), and after a replacement deferred at dispatch. Fake
transport only."""

from __future__ import annotations

import json

import pytest

from helpers.subprocess_fakes import fake_completed
from klayout_tools import sim_batch_observer
from test_sim_batch import _launches
from test_sim_batch_resume_replacement import _THROTTLED, _assessed, _uploaded_bounds
from test_sim_batch_resume_running_shard import (
    UNREADABLE,
    _abandoned,
    _codes,
    _Fleet,
    _unit,
)

pytestmark = pytest.mark.usefixtures("bare_name_ngspice_resolution")

_EXPIRED = "interrupted_grace_expired_at"
_ONE_UNIT = {"resume": True, "max_units_per_job": 1}


def _set_batch(fleet, **knobs):
    request = json.loads(fleet.path.read_text())
    request["batch"].update(knobs)
    fleet.path.write_text(json.dumps(request))


def _passed(report):
    """Every unit of the request, once and in order, passed."""
    corners = report["corners"]
    assert [c["corner_id"] for c in corners] == [_unit(i) for i in range(len(corners))]
    return [c["status"] for c in corners] == ["pass"] * len(corners)


def _deferred(fleet, job):
    """A job reclaimed only after the harvest read it running: the dispatch is
    grouped by then, so it defers the replacement it cannot admit."""
    fleet.scripts[job] = ["running", "interrupted"]
    assert _codes(fleet.run(**_ONE_UNIT)) == {"lost_shard"}
    assert fleet.entry(job)[_EXPIRED]


@pytest.mark.parametrize("limit", ["unit-cap", "split", "enforce", "warn"])
def test_one_resume_splits_a_shard_still_interrupted(tmp_path, monkeypatch, limit):
    fleet = _Fleet(tmp_path, monkeypatch, units=4, hosts=2)
    options = {"resume": True}
    if limit == "unit-cap":
        options["max_units_per_job"] = 1
    else:
        _set_batch(fleet, job_ceiling_check=limit)
    _abandoned(fleet)
    if limit != "unit-cap":
        monkeypatch.setenv("KLT_BATCH_MAX_JOB_SECONDS", "300")
    reclaimed, sibling = fleet.job(_unit(0)), fleet.job(_unit(2))
    assert not fleet.entry(reclaimed).get(_EXPIRED)
    bounds = _uploaded_bounds(monkeypatch)
    replaced: list[str] = []
    monkeypatch.setattr(sim_batch_observer, "report_replaced_job", replaced.append)
    # The replacements outlast this resume, so the map it leaves can be read.
    fleet.default = ["running"]
    fleet.scripts = {reclaimed: ["interrupted"], sibling: ["done"]}

    first = fleet.run(**options)

    assert _codes(first) == {"batch_poll_timeout"}
    assert fleet.grace_waits == [30.0]
    assert replaced == [reclaimed]
    assert sorted(fleet.submitted[2:]) == [[_unit(0)], [_unit(1)]]
    assert bounds == [240, 240]
    assert _assessed(first) == (1, 240)
    assert len(_launches(fleet.runner)) == 4
    entries = fleet.read_map()["shards"]
    assert sorted(unit for e in entries for unit in e["units"]) == [
        _unit(i) for i in range(4)
    ]
    for entry in entries:
        assert {fleet.holder[unit] for unit in entry["units"]} == {entry["job_id"]}
    assert reclaimed not in [e["job_id"] for e in entries]

    fleet.default, fleet.scripts = ["done"], {}

    assert _passed(fleet.run(**options))
    assert len(_launches(fleet.runner)) == 4


@pytest.mark.parametrize("hosts", [1, 2])
def test_reclaimed_shards_share_the_hosts_of_the_resume(tmp_path, monkeypatch, hosts):
    fleet = _Fleet(tmp_path, monkeypatch, units=6, hosts=3)
    _abandoned(fleet)
    for entry in fleet.read_map()["shards"]:
        fleet.scripts[entry["job_id"]] = ["interrupted"]
    fleet.hosts = hosts

    assert _passed(fleet.run(resume=True))
    assert sorted(fleet.submitted[3:]) == [
        [_unit(i) for i in range(start, start + 6 // hosts)]
        for start in range(0, 6, 6 // hosts)
    ]
    assert len(_launches(fleet.runner)) == 3 + hosts


@pytest.mark.parametrize(
    "script",
    [
        ["interrupted", "done"],
        ["interrupted", "running", "done"],
        # Seen recovered by the read that follows the contract check.
        ["interrupted", "interrupted", "done"],
        ["interrupted", "interrupted", "running", "done"],
        # A status that cannot be read, before and after that check.
        ["interrupted", *[UNREADABLE] * 3, "running", "done"],
        ["interrupted", "interrupted", *[UNREADABLE] * 3, "running", "done"],
    ],
)
def test_an_interrupted_job_that_is_not_confirmed_keeps_its_id(
    tmp_path, monkeypatch, script
):
    fleet = _Fleet(tmp_path, monkeypatch, units=4, hosts=2)
    _abandoned(fleet)
    fleet.scripts[fleet.job(_unit(0))] = script

    assert _passed(fleet.run(**_ONE_UNIT))
    assert len(_launches(fleet.runner)) == 2


@pytest.mark.parametrize("lookup", ["throttled", "gone"])
def test_a_failed_job_lookup_launches_nothing(tmp_path, monkeypatch, lookup):
    fleet = _Fleet(tmp_path, monkeypatch, units=4, hosts=2)
    _abandoned(fleet)
    job = fleet.job(_unit(0))
    fleet.scripts[job] = ["interrupted"]
    if lookup == "gone":
        fleet.absent.add(job)
    else:
        fleet.runner.queue(
            f"/{job}/job.json", fake_completed(returncode=254, stderr=_THROTTLED)
        )

    assert _codes(fleet.run(**_ONE_UNIT)) == {"lost_shard"}
    assert len(_launches(fleet.runner)) == 2
    assert fleet.entry(job)["units"] == [_unit(0), _unit(1)]


def test_a_disabled_grace_keeps_waiting_on_the_interrupted_job(tmp_path, monkeypatch):
    fleet = _Fleet(tmp_path, monkeypatch, units=4, hosts=2)
    _set_batch(fleet, interrupted_grace_s=0)
    _abandoned(fleet)
    job = fleet.job(_unit(0))
    fleet.scripts[job] = ["interrupted"]

    assert _codes(fleet.run(**_ONE_UNIT)) == {"batch_poll_timeout"}
    assert fleet.grace_waits == []
    assert len(_launches(fleet.runner)) == 2


def test_deferred_replacement_rechecks_original_job(tmp_path, monkeypatch):
    fleet = _Fleet(tmp_path, monkeypatch, units=4, hosts=2)
    _abandoned(fleet)
    job = fleet.job(_unit(0))
    _deferred(fleet, job)

    fleet.scripts[job] = ["interrupted"]
    fleet.runner.queue(
        f"/{job}/job.json", fake_completed(returncode=254, stderr=_THROTTLED)
    )
    assert _codes(fleet.run(**_ONE_UNIT)) == {"lost_shard"}
    assert fleet.entry(job)["units"] == [_unit(0), _unit(1)]

    fleet.scripts[job] = ["running", "done"]
    assert _passed(fleet.run(**_ONE_UNIT))
    assert len(_launches(fleet.runner)) == 2


@pytest.mark.parametrize("recovered", ["running", "interrupted"])
def test_deferred_job_with_a_missing_contract_uses_its_current_status(
    tmp_path, monkeypatch, recovered
):
    fleet = _Fleet(tmp_path, monkeypatch, units=4, hosts=2)
    _abandoned(fleet)
    job = fleet.job(_unit(0))
    _deferred(fleet, job)

    fleet.absent.add(job)
    fleet.scripts[job] = [recovered]
    report = fleet.run(**_ONE_UNIT)

    if recovered == "running":
        assert _codes(report) == {"lost_shard"}
        assert len(_launches(fleet.runner)) == 2
        assert fleet.entry(job)["units"] == [_unit(0), _unit(1)]
    else:
        assert _passed(report)
        assert sorted(fleet.submitted[2:]) == [[_unit(0)], [_unit(1)]]


def test_recovery_observed_on_partial_attach_restarts_the_grace(tmp_path, monkeypatch):
    fleet = _Fleet(tmp_path, monkeypatch, units=4, hosts=2)
    _abandoned(fleet)
    job = fleet.job(_unit(0))
    _deferred(fleet, job)

    fleet.scripts[job] = ["running"]
    fleet.run(attach_job_id=str(fleet.map_path), collect_partial=True)
    # The job is interrupted again, but the fleet finishes it within this grace.
    fleet.scripts[job] = ["interrupted", "interrupted", "done"]
    assert _codes(fleet.run(**_ONE_UNIT)) == set()
    assert len(_launches(fleet.runner)) == 2
