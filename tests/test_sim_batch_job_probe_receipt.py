"""A failed ``job.json`` lookup on the resume paths that start from the submit
receipt: following it with a raised host count (issue #10663) and launching a
job that never got an instance (issue #10567). Neither may pay for a job."""

from __future__ import annotations

import pytest

from helpers.subprocess_fakes import fake_completed
from klayout_tools import sim, sim_batch_job_lookup
from klayout_tools import sim_batch as sb
from test_sim_batch import _launches
from test_sim_batch_resume_receipt_fleet import (
    _abandoned_first_run,
    _receipt_fleet_fixture,
    unstarted_receipt,  # noqa: F401 - pytest fixture
)

pytestmark = pytest.mark.usefixtures("bare_name_ngspice_resolution")


def _throttle_lookups(monkeypatch) -> None:
    inner = sb._run_subprocess

    def transport(argv, timeout_s):
        if "head-object" in argv and any(a.endswith("job.json") for a in argv):
            return fake_completed(
                "",
                254,
                "An error occurred (SlowDown) when calling the HeadObject "
                "operation: Please reduce your request rate.",
            )
        return inner(argv, timeout_s)

    monkeypatch.setattr(sb, "_run_subprocess", transport)


def test_raised_host_resume_launches_nothing_when_the_lookup_fails(
    tmp_path, monkeypatch
):
    fixture = _receipt_fleet_fixture(tmp_path, monkeypatch)
    recorded = _abandoned_first_run(fixture)
    receipt_path = fixture.artifacts / sb.BATCH_RECEIPT_FILENAME
    receipt = receipt_path.read_text()
    _throttle_lookups(monkeypatch)

    with pytest.raises(sim.SimError) as error:
        fixture.run(resume=True, hosts=2)

    assert error.value.code == sim_batch_job_lookup.BATCH_JOB_LOOKUP_FAILED_CODE
    assert recorded in str(error.value)
    assert len(_launches(fixture.runner)) == 1
    assert set(fixture.uploads) == {recorded}
    assert receipt_path.read_text() == receipt
    assert not (fixture.artifacts / sb.BATCH_SHARDS_FILENAME).exists()


@pytest.mark.parametrize("hosts", [None, 2], ids=["one-job", "raised-hosts"])
def test_unstarted_launch_is_not_launched_when_the_lookup_fails(
    unstarted_receipt,  # noqa: F811
    monkeypatch,
    hosts,
):
    run, fleet, artifacts, receipt_path, _ = unstarted_receipt
    receipt = receipt_path.read_text()
    _throttle_lookups(monkeypatch)

    with pytest.raises(sim.SimError) as error:
        run(resume=True, hosts=hosts)

    assert error.value.code == sim_batch_job_lookup.BATCH_JOB_LOOKUP_FAILED_CODE
    assert fleet.paid == []
    assert receipt_path.read_text() == receipt
    assert not (artifacts / sb.BATCH_SHARDS_FILENAME).exists()
