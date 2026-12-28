"""What a ``--resume`` of a recorded ``batch`` job may conclude before it pays
for replacements (issue #10663): completed units survive a regrouped request,
and a failed collection, an unidentified older receipt or an incomplete report
never passes as evidence that nothing ran. End to end through ``run_sim``
against the fake transport, counting paid launches.
"""

from __future__ import annotations

import json

import pytest

from helpers.subprocess_fakes import fake_completed
from klayout_tools import sim
from klayout_tools import sim_batch as sb
from klayout_tools import sim_batch_corner_recovery as recovery
from test_sim_batch import _launches, _sim_report, _status
from test_sim_batch_corner_recovery import setup_job
from test_sim_batch_resume_receipt_fleet import (
    _abandoned_first_run,
    _codes,
    _edited,
    _receipt_fleet_fixture,
)

pytestmark = pytest.mark.usefixtures("bare_name_ngspice_resolution")


def _ceiling_killed_job(tmp_path, monkeypatch):
    """One job whose worker recorded all three units, abandoned while running
    and since killed at the job ceiling. The real record reader collects it."""
    fleet, path = setup_job(tmp_path, monkeypatch, temps=(27, 28, 29))
    request = json.loads(path.read_bytes())
    request["batch"]["poll_timeout_s"] = 0.05
    path.write_text(json.dumps(request))
    killed = fleet.default
    fleet.default = fake_completed(_status("running"))
    artifacts = tmp_path / "client"

    def run(**kwargs):
        return sim.run_sim(str(path), artifacts_dir=str(artifacts), **kwargs)

    assert _codes(run()["corners"]) == {"batch_poll_timeout"}
    fleet.default = killed
    receipt = artifacts / sb.BATCH_RECEIPT_FILENAME
    return fleet, run, path, request, receipt


@pytest.mark.parametrize(
    ("edit", "flags"),
    [
        ({}, {"hosts": 2}),
        ({"remote": {"hosts": 2}}, {}),
        ({}, {"max_units_per_job": 2}),
        ({"batch": {"max_units_per_job": 2}}, {}),
    ],
    ids=["hosts-flag", "remote.hosts", "max-units-flag", "max_units_per_job"],
)
def test_regrouping_keeps_the_units_a_killed_job_completed(
    tmp_path, monkeypatch, edit, flags
):
    """The worker signed its records with the submitted request's digest."""
    fleet, run, path, request, _ = _ceiling_killed_job(tmp_path, monkeypatch)
    path.write_text(json.dumps(_edited(request, edit)))

    report = run(resume=True, **flags)

    assert len(_launches(fleet)) == 1
    assert [c["status"] for c in report["corners"]] == ["pass"] * 3
    (entry,) = report["environment"]["remote"]["fleet"]
    assert entry["recovered_corners"] == 3


@pytest.mark.parametrize("failure", ["download", "install"])
def test_uncollected_units_of_a_killed_job_are_not_replaced(
    tmp_path, monkeypatch, failure
):
    fleet, run, _, _, receipt = _ceiling_killed_job(tmp_path, monkeypatch)
    job = json.loads(receipt.read_bytes())["job_id"]
    original = receipt.read_bytes()

    def disk_full(*args, **kwargs):
        raise OSError("No space left on device")

    with monkeypatch.context() as patch:
        if failure == "download":
            fleet.queue(
                f"/{job}/outputs/",
                fake_completed("", 255, "An error occurred (SlowDown)"),
            )
            reason = "SlowDown"
        else:
            patch.setattr(recovery, "_install", disk_full)
            reason = "No space left on device"
        with pytest.raises(sim.SimError, match=f"{job}.*{reason}"):
            run(resume=True, hosts=2)

    assert len(_launches(fleet)) == 1
    assert receipt.read_bytes() == original
    assert not (receipt.parent / sb.BATCH_SHARDS_FILENAME).exists()
    report = run(resume=True, hosts=2)
    assert [c["status"] for c in report["corners"]] == ["pass"] * 3
    assert len(_launches(fleet)) == 1


#: The fields a receipt written before #7208 had: no unit identity.
_OLD_RECEIPT_FIELDS = (
    "job_id",
    "jobs_prefix",
    "region",
    "profile",
    "launched_at",
    "request_sha256",
    "netlist_sha256",
    "unit_count",
    "state",
)


@pytest.mark.parametrize("seen", ["running", "unreadable"])
def test_an_older_receipt_refuses_shards_while_its_job_may_run(
    tmp_path, monkeypatch, seen
):
    fixture = _receipt_fleet_fixture(tmp_path, monkeypatch)
    job = _abandoned_first_run(fixture)
    path = fixture.artifacts / sb.BATCH_RECEIPT_FILENAME
    receipt = json.loads(path.read_text())
    path.write_text(
        json.dumps({k: receipt[k] for k in _OLD_RECEIPT_FIELDS if k in receipt})
    )
    if seen == "unreadable":
        fixture.unreadable.add(job)

    for _ in range(2):
        with pytest.raises(sim.SimError, match=f"{job} may still be running"):
            fixture.run(resume=True, hosts=2)
        assert len(_launches(fixture.runner)) == 1
        assert not (fixture.artifacts / sb.BATCH_SHARDS_FILENAME).exists()

    fixture.unreadable.clear()
    fixture.states[job] = fixture.fleet.default_state = "done"
    report = fixture.run(resume=True, hosts=2)

    assert all(c["status"] == "pass" for c in report["corners"])
    shards = [argv[3] for argv in _launches(fixture.runner)[1:]]
    assert sorted(u for j in shards for u in fixture.uploads[j]) == sorted(fixture.ids)


def test_an_older_receipt_of_another_request_refuses_nothing(tmp_path, monkeypatch):
    fixture = _receipt_fleet_fixture(tmp_path, monkeypatch)
    _abandoned_first_run(fixture)
    path = fixture.artifacts / sb.BATCH_RECEIPT_FILENAME
    receipt = json.loads(path.read_text())
    path.write_text(
        json.dumps({k: receipt[k] for k in _OLD_RECEIPT_FIELDS if k in receipt})
    )
    fixture.rewrite(_edited(fixture.request, {"options": {"timeout_s": 7}}))

    fixture.run(resume=True, hosts=2)

    assert len(_launches(fixture.runner)) == 3


_ERROR_ENVELOPE = json.dumps(
    {"schema_version": 2, "error": {"command": "sim", "message": "worker failed"}}
)


def test_plain_resume_keeps_worker_ids_from_a_complete_report(tmp_path, monkeypatch):
    fixture = _receipt_fleet_fixture(tmp_path, monkeypatch)
    job = _abandoned_first_run(fixture)
    fixture.states[job] = "done"
    report = json.loads(_sim_report(corner_ids=fixture.ids))
    for row, temp in zip(report["corners"], [-40, 0, 27, 125], strict=True):
        row.update(corner_id=f"worker-{temp}", process=None, temperature_c=temp)
    fixture.runner.outputs_by_job[job] = {"report.json": json.dumps(report)}

    for _ in range(2):
        resumed = fixture.run(resume=True)
        assert len(_launches(fixture.runner)) == 1
        assert resumed["environment"]["remote"]["job_id"] == job
        assert [row["corner_id"] for row in resumed["corners"]] == [
            row["corner_id"] for row in report["corners"]
        ]


@pytest.mark.parametrize(
    ("kind", "reason"),
    [
        ("incomplete", "no result for 2 of 4"),
        ("disjoint", "no result for 4 of 4"),
        ("error-envelope", "worker failed"),
    ],
)
def test_a_done_job_without_every_corner_is_submitted_once(
    tmp_path, monkeypatch, capsys, kind, reason
):
    fixture = _receipt_fleet_fixture(tmp_path, monkeypatch)
    job = _abandoned_first_run(fixture)
    fixture.states[job] = fixture.fleet.default_state = "done"
    reports = {
        "incomplete": _sim_report(corner_ids=tuple(fixture.ids[:2])),
        "disjoint": _sim_report(corner_ids=("old-a", "old-b", "old-c", "old-d")),
        "error-envelope": _ERROR_ENVELOPE,
    }
    report = reports[kind]
    fixture.runner.outputs_by_job[job] = {"report.json": report}
    capsys.readouterr()

    for _ in range(2):
        resumed = fixture.run(resume=True, hosts=2)
        assert [c["corner_id"] for c in resumed["corners"]] == fixture.ids
        assert all(c["status"] == "pass" for c in resumed["corners"])
        assert len(_launches(fixture.runner)) == 3

    assert reason in capsys.readouterr().err


def test_attach_reports_an_incomplete_report_by_its_code(tmp_path, monkeypatch):
    fixture = _receipt_fleet_fixture(tmp_path, monkeypatch)
    job = _abandoned_first_run(fixture)
    fixture.states[job] = "done"
    points = sim.expand_corners(fixture.request["corners"], [])
    fixture.runner.outputs_by_job[job] = {"report.json": _sim_report(points=points[:2])}

    with pytest.raises(sim.SimError, match="no result for 2 of 4") as error:
        fixture.run(attach_job_id=job)

    assert error.value.code == "batch_report_invalid"


def test_attach_keeps_the_diagnosis_of_a_worker_error_envelope(tmp_path, monkeypatch):
    """An envelope echoes no options, so the stale-runner check must not
    replace the worker's own message."""
    fixture = _receipt_fleet_fixture(tmp_path, monkeypatch)
    fixture.request.setdefault("options", {})["ngspice_options"] = {"gminsteps": 0}
    fixture.rewrite(fixture.request)
    job = _abandoned_first_run(fixture)
    fixture.states[job] = "done"
    fixture.runner.outputs_by_job[job] = {"report.json": _ERROR_ENVELOPE}

    report = fixture.run(attach_job_id=job)

    assert [c["corner_id"] for c in report["corners"]] == fixture.ids
    assert _codes(report["corners"]) == {"batch_job_failed"}
    assert all(
        "worker failed" in c["diagnostics"][0]["message"] for c in report["corners"]
    )
