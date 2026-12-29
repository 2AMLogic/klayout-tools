"""``--resume`` submits the units of a cancelled corner shard again (#11999).

A shard job read ``cancelled`` was held for ever: every ``--resume`` reported
its units lost, so cancelling a job that never started did not free them. It is
now replaced once the fleet inventory lists no instance for it. Every test goes
through ``run_sim`` against the fake S3 transport: nothing calls the cloud.
"""

from __future__ import annotations

import json

import pytest

from helpers.subprocess_fakes import fake_completed
from klayout_tools import sim_batch as sb
from klayout_tools import sim_batch_launch_record, sim_batch_observer
from test_sim_batch import _launches
from test_sim_batch_fleet_status import AT, instance, inventory
from test_sim_batch_resume_running_shard import UNREADABLE, _abandoned, _Fleet, _unit

pytestmark = pytest.mark.usefixtures("bare_name_ngspice_resolution")

#: How the map records the shard whose job is then cancelled.
_ROWS = {
    "launched": {},
    # A paid launch that timed out with nothing to confirm it.
    "unconfirmed": {
        "state": "launching",
        "launch_outcome_unknown": True,
        "launched_at": None,
    },
    # Refused for capacity past the wait budget: never launched.
    "submitted": {
        "state": "submitted",
        "launch_started_at": None,
        "launched_at": None,
    },
}


class _Cloud:
    """Two shards of two units, both left behind by their client, plus the
    fleet inventory: ``listed`` names the jobs it shows an instance for."""

    def __init__(self, tmp_path, monkeypatch, row="launched"):
        self.fleet = _Fleet(tmp_path, monkeypatch, units=4, hosts=2)
        self.listed: list[str] = []
        self.inventory_readable = True
        inner = sb._run_subprocess

        def transport(argv, timeout_s):
            if "status --json" not in " ".join(argv):
                return inner(argv, timeout_s)
            if not self.inventory_readable:
                return fake_completed(returncode=1, stderr="Access denied")
            rows = [instance(f"i-{job}", job, AT) for job in self.listed]
            return fake_completed(json.dumps(inventory(*rows)))

        monkeypatch.setattr(sb, "_run_subprocess", transport)
        monkeypatch.setattr(sim_batch_launch_record, "_ATTACH_UNSTARTED_GRACE_S", 0)
        _abandoned(self.fleet)
        self.collected = self.fleet.job(_unit(0))
        self.job = self.fleet.job(_unit(2))
        document = self.fleet.read_map()
        for entry in document["shards"]:
            if entry["job_id"] == self.job:
                entry.update(_ROWS[row])
        self.fleet.map_path.write_text(json.dumps(document))
        self.launches = len(_launches(self.fleet.runner))
        if row == "submitted":
            # A sibling still running keeps the dispatch from re-splitting these
            # units, so it would otherwise re-attach to the job it recorded.
            self.fleet.scripts[self.collected] = ["running", "running", "done"]

    def cancel(self):
        self.fleet.scripts[self.job] = ["cancelled"]

    def new_launches(self):
        return [argv[3] for argv in _launches(self.fleet.runner)[self.launches :]]

    def resume(self):
        return self.fleet.run(resume=True)


def _lost_messages(report):
    lost = [c for c in report["corners"] if c["status"] != "pass"]
    assert [c["corner_id"] for c in lost] == [_unit(2), _unit(3)]
    return {d["message"] for c in lost for d in c["diagnostics"]}


def _assert_replaced(cloud, report):
    assert [c["status"] for c in report["corners"]] == ["pass"] * 4
    (replacement,) = cloud.new_launches()
    assert replacement not in (cloud.job, cloud.collected)
    # Only the cancelled shard's units were submitted again.
    assert cloud.fleet.submitted[2:] == [[_unit(2), _unit(3)]]
    jobs = [entry["job_id"] for entry in report["environment"]["remote"]["fleet"]]
    assert replacement in jobs and cloud.job not in jobs


@pytest.mark.parametrize("row", list(_ROWS))
def test_resume_replaces_a_cancelled_shard_job(tmp_path, monkeypatch, capsys, row):
    cloud = _Cloud(tmp_path, monkeypatch, row)
    cloud.cancel()

    report = cloud.resume()

    _assert_replaced(cloud, report)
    # The harvest plans a launched shard; the dispatch finds a submitted one.
    notice = (
        f"cannot re-attach batch job {cloud.job} (job {cloud.job} was cancelled"
        if row == "submitted"
        else f"(job {cloud.job}): cancelled; planning a replacement"
    )
    assert notice in capsys.readouterr().err
    # A further resume has nothing left to submit.
    cloud.resume()
    assert len(cloud.new_launches()) == 1


def test_a_submitted_job_found_cancelled_is_reported_to_the_observer(
    tmp_path, monkeypatch
):
    """A batch set tracks an attached job as pending until told its state, and
    this one is never polled."""
    cloud = _Cloud(tmp_path, monkeypatch, "submitted")
    cloud.cancel()
    states: list[tuple[str, str]] = []
    observer = sim_batch_observer.JobObserver(
        "request.json",
        lambda job_id: None,
        lambda job_id, state: states.append((job_id, state)),
        lambda job_id, error: None,
    )

    with sim_batch_observer.observe_batch_jobs(observer):
        _assert_replaced(cloud, cloud.resume())

    assert (cloud.job, "cancelled") in states


def test_an_unconfirmed_job_is_held_until_its_cancel_takes(tmp_path, monkeypatch):
    """A refused or failed cancel writes no marker, so the job is still held;
    the diagnostic names the command that frees it."""
    cloud = _Cloud(tmp_path, monkeypatch, "unconfirmed")
    cloud.fleet.scripts[cloud.job] = [UNREADABLE]

    for _ in range(2):
        (message,) = _lost_messages(cloud.resume())
        assert f"`klt sim <request> --cancel {cloud.job}`" in message
        assert "then repeat --resume" in message
        assert cloud.new_launches() == []

    cloud.cancel()
    _assert_replaced(cloud, cloud.resume())


@pytest.mark.parametrize("why", ["listed", "inventory unreadable"])
def test_a_cancelled_job_that_may_have_an_instance_is_held(tmp_path, monkeypatch, why):
    """``cancelled`` is only a marker: an instance the cancel could not
    terminate keeps running, so its units are not paid for twice."""
    cloud = _Cloud(tmp_path, monkeypatch)
    cloud.cancel()
    if why == "listed":
        cloud.listed.append(cloud.job)
    else:
        cloud.inventory_readable = False

    (message,) = _lost_messages(cloud.resume())

    assert f"job {cloud.job} was cancelled, but the fleet inventory" in message
    assert "so it was not replaced" in message
    assert cloud.new_launches() == []

    cloud.listed.clear()
    cloud.inventory_readable = True
    _assert_replaced(cloud, cloud.resume())


def test_resume_replaces_only_the_cancelled_shard_without_an_instance(
    tmp_path, monkeypatch
):
    cloud = _Cloud(tmp_path, monkeypatch)
    cloud.cancel()
    sibling = cloud.collected
    cloud.fleet.scripts[sibling] = ["cancelled"]
    cloud.listed.append(cloud.job)

    (message,) = _lost_messages(cloud.resume())

    assert f"job {cloud.job} was cancelled, but the fleet inventory" in message
    (replacement,) = cloud.new_launches()
    assert replacement not in (sibling, cloud.job)
    assert cloud.fleet.submitted[2:] == [[_unit(0), _unit(1)]]
    assert cloud.fleet.entry(cloud.job)["state"] == "launched"

    cloud.listed.clear()
    report = cloud.resume()

    assert [c["status"] for c in report["corners"]] == ["pass"] * 4
    assert len(cloud.new_launches()) == 2
    assert cloud.fleet.submitted[2:] == [[_unit(0), _unit(1)], [_unit(2), _unit(3)]]


def test_a_job_cancelled_during_this_runs_own_launch_is_not_submitted_again(
    tmp_path, monkeypatch
):
    """Only a cancel already there when ``--resume`` comes to launch the job
    is replaced; one that lands after that first read stops it, as asked."""
    cloud = _Cloud(tmp_path, monkeypatch, "submitted")
    cloud.fleet.scripts[cloud.job] = [UNREADABLE, "cancelled"]

    (message,) = _lost_messages(cloud.resume())

    assert f"job {cloud.job} was cancelled" in message
    assert cloud.new_launches() == [cloud.job]
    assert cloud.fleet.submitted[2:] == []
