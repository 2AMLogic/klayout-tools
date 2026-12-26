"""Paid launches and uploads when a raised-host resume cannot verify a receipt."""

from __future__ import annotations

import json

import pytest

from helpers.subprocess_fakes import INPUTS_UPLOAD_ARGV, fake_completed
from klayout_tools import sim, sim_batch_receipt, sim_batch_resume_receipt
from klayout_tools import sim_batch as sb
from klayout_tools.sim_batch_history import _utc
from test_sim_batch import _launches
from test_sim_batch_resume_receipt_fleet import (
    _abandoned_first_run,
    _codes,
    _edited,
    _receipt_fleet_fixture,
)

pytestmark = pytest.mark.usefixtures("bare_name_ngspice_resolution")


@pytest.mark.parametrize(
    ("state", "operation", "response", "diagnostic"),
    [
        (
            "running",
            "head-object",
            fake_completed("", 255, "An error occurred (SlowDown)"),
            "SlowDown",
        ),
        ("running", "/status.json -", fake_completed("{}"), "unknown state"),
        (
            "done",
            "/outputs/",
            fake_completed("", 255, "An error occurred (SlowDown)"),
            "SlowDown",
        ),
    ],
    ids=["throttled-job-lookup", "missing-status-state", "throttled-collection"],
)
def test_inconclusive_reattach_preserves_the_job(
    tmp_path, monkeypatch, state, operation, response, diagnostic
):
    fixture = _receipt_fleet_fixture(tmp_path, monkeypatch)
    job = _abandoned_first_run(fixture)
    path = fixture.artifacts / sb.BATCH_RECEIPT_FILENAME
    original = path.read_bytes()
    if state == "done":
        fixture.states[job] = state
    uploads = fixture.runner.argvs_matching(INPUTS_UPLOAD_ARGV)
    for _ in range(2):
        fixture.runner.queue(operation, response)
        with pytest.raises(sim.SimError, match=job) as error:
            fixture.run(resume=True, hosts=2)
        assert diagnostic in str(error.value)
        assert fixture.runner.argvs_matching(INPUTS_UPLOAD_ARGV) == uploads
        assert [argv[3] for argv in _launches(fixture.runner)] == [job]
        assert path.read_bytes() == original
        assert not (fixture.artifacts / sb.BATCH_SHARDS_FILENAME).exists()

    fixture.states[job] = "done"
    report = fixture.run(resume=True, hosts=2)
    assert all(c["status"] == "pass" for c in report["corners"])
    assert len(_launches(fixture.runner)) == 1


def _legacy_run(tmp_path, monkeypatch, *, old_hosts=None):
    fixture = _receipt_fleet_fixture(tmp_path, monkeypatch)
    submitted = _edited(fixture.request, {"batch": {"max_units_per_job": 4}})
    if old_hosts is not None:
        submitted = _edited(submitted, {"remote": {"hosts": old_hosts}})
    fixture.rewrite(submitted)
    # The base writer stored only the exact request digest alongside the
    # ordered units, netlist and closure. Run the rest of submission normally.
    with monkeypatch.context() as patch:
        patch.setattr(
            sim_batch_resume_receipt,
            "request_digests",
            lambda req: {
                "request_sha256": sim_batch_receipt.receipt_request_sha256(req)
            },
        )
        job = _abandoned_first_run(fixture)
    path = fixture.artifacts / sb.BATCH_RECEIPT_FILENAME
    receipt = json.loads(path.read_text())
    assert receipt["request_sha256"] == sim_batch_receipt.receipt_request_sha256(
        submitted
    )
    assert "units_request_sha256" not in receipt
    return fixture, submitted, job, path


@pytest.mark.parametrize("old_hosts", [None, 1], ids=["implicit-host", "explicit-host"])
def test_legacy_receipt_keeps_unchanged_cap_when_hosts_are_raised(
    tmp_path, monkeypatch, old_hosts
):
    fixture, submitted, job, path = _legacy_run(
        tmp_path, monkeypatch, old_hosts=old_hosts
    )
    fixture.rewrite(_edited(submitted, {"remote": {"hosts": 2}}))
    uploads = fixture.runner.argvs_matching(INPUTS_UPLOAD_ARGV)
    report = fixture.run(resume=True)
    assert _codes(report["corners"]) == {"batch_poll_timeout"}
    remote = report["environment"]["remote"]
    assert remote["fleet"][0]["job_id"] == job
    assert remote["run"]["observed_launched_jobs"] == 1
    assert remote["run"]["first_launch"] == _utc(
        json.loads(path.read_text())["launched_at"]
    )
    assert fixture.runner.argvs_matching(INPUTS_UPLOAD_ARGV) == uploads
    assert [argv[3] for argv in _launches(fixture.runner)] == [job]


def test_ambiguous_legacy_cap_waits_until_the_recorded_job_finishes(
    tmp_path, monkeypatch
):
    fixture, submitted, job, path = _legacy_run(tmp_path, monkeypatch)
    fixture.rewrite(_edited(submitted, {"batch": {"max_units_per_job": 2}}))
    original = path.read_bytes()
    uploads = fixture.runner.argvs_matching(INPUTS_UPLOAD_ARGV)
    for unreadable in (False, True):
        if unreadable:
            fixture.unreadable.add(job)
        with pytest.raises(sim.SimError, match=job) as error:
            fixture.run(resume=True)
        assert error.value.code == sb.BATCH_SHARD_MANIFEST_CODE
        assert fixture.runner.argvs_matching(INPUTS_UPLOAD_ARGV) == uploads
        assert [argv[3] for argv in _launches(fixture.runner)] == [job]
        assert path.read_bytes() == original
        assert not (fixture.artifacts / sb.BATCH_SHARDS_FILENAME).exists()

    fixture.unreadable.clear()
    fixture.states[job] = fixture.fleet.default_state = "done"
    report = fixture.run(resume=True)
    assert all(c["status"] == "pass" for c in report["corners"])
    replacements = [argv[3] for argv in _launches(fixture.runner)[1:]]
    assert len(replacements) == 2
    assert sorted(unit for j in replacements for unit in fixture.uploads[j]) == sorted(
        fixture.ids
    )
