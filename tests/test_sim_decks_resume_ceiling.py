"""The budget ceiling on a ``--resume`` of a ``batch`` deck list that finds
recorded jobs (issues #10357, #10669). No cloud call is made."""

from __future__ import annotations

from pathlib import Path

import pytest

from klayout_tools import sim
from klayout_tools import sim_batch as sb
from test_sim_decks_resume_running_job import (
    IDS,
    _request,
    _run,
    _statuses,
    install_fleet,
)


@pytest.fixture
def fleet(monkeypatch, tmp_path_factory):
    return install_fleet(monkeypatch, tmp_path_factory.mktemp("uploads"))


def _over_ceiling(tmp_path: Path, monkeypatch) -> None:
    (tmp_path / "batch-fleet.env").write_text("BATCH_MAX_JOB_SECONDS=3600\n")
    monkeypatch.setenv(sb.MAX_JOB_SECONDS_ENV, "7200")


@pytest.mark.parametrize("batch", [{}, {"max_units_per_job": 2}])
def test_an_over_ceiling_budget_does_not_stop_an_ended_job_being_collected(
    tmp_path, fleet, monkeypatch, batch
):
    """Issue #10357: collecting a job that ended is not a submission."""
    path = _request(tmp_path, **batch)
    fleet.decks = {"d0": "running", "d3": "running"}
    _run(path, resume=False)
    fleet.new_jobs()

    _over_ceiling(tmp_path, monkeypatch)
    fleet.decks = {}
    assert _statuses(_run(path)) == dict.fromkeys(IDS, "pass")
    assert fleet.new_jobs() == []


@pytest.mark.parametrize("batch", [{}, {"max_units_per_job": 2}])
def test_an_over_ceiling_budget_refuses_a_resume_that_would_wait_on_a_job(
    tmp_path, fleet, monkeypatch, batch
):
    """Issue #10357: a job still running leaves its decks to be dispatched."""
    path = _request(tmp_path, **batch)
    fleet.decks = {"d3": "running"}
    _run(path, resume=False)
    fleet.new_jobs()

    _over_ceiling(tmp_path, monkeypatch)
    with pytest.raises(sim.SimError) as err:
        _run(path)
    assert err.value.code == "batch_image_profile_invalid"
    assert fleet.new_jobs() == []
