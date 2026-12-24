"""Corners stopped by an execution limit on a sweep finished across jobs.

``request_sha256`` ignores ``timeout_s``, ``max_workers``, ``mem_per_worker_mb``
and ``fail_fast_probe``. That is right for a corner that finished, and wrong for
one that a limit stopped: changing the limit must run it again.
"""

import json
import os

import pytest

from helpers.subprocess_fakes import fake_completed
from klayout_tools import sim, sim_batch_complete
from klayout_tools.cli import main
from test_sim_batch import _status
from test_sim_batch_corner_recovery import setup_job
from test_sim_batch_unsharded_resume import edit_options

pytestmark = pytest.mark.usefixtures("bare_name_ngspice_resolution")


@pytest.fixture
def limited_sweep(tmp_path, monkeypatch):
    """Four corners on a fake fleet, and the ``--resume`` that runs them.
    ``fleet.limited`` maps a temperature to the code its corner stops with."""
    fleet, request = setup_job(
        tmp_path, monkeypatch, temps=range(24, 28), keep=False, backend="local"
    )
    local = tmp_path / "client"
    grade = fleet.grade
    fleet.limited = {}

    def grade_with_limit(**kwargs):
        corner, version = grade(**kwargs)
        code = fleet.limited.get(corner["temperature_c"])
        if code is not None:
            corner["measurements"][0].update(status="error", value=None, margin=None)
            corner.update(
                status="error",
                diagnostics=[dict(code=code, severity="error", message="stopped")],
            )
        return corner, version

    def resume(expected_exit, *extra):
        fleet.grades.clear()
        argv = ["sim", str(request), "--resume", "-o", str(local), *extra]
        assert main(argv) == expected_exit
        return json.loads((local / "report.json").read_bytes())

    monkeypatch.setattr(fleet, "grade", grade_with_limit)
    return fleet, request, local, resume


def _graded(fleet):
    return {corner["temperature_c"] for corner in fleet.grades.values()}


def _codes(corner):
    return [diagnostic["code"] for diagnostic in corner["diagnostics"]]


@pytest.mark.parametrize(
    "code,limited_temp,change",
    [
        pytest.param("timeout", 27, {"timeout_s": 900}, id="timeout-final-job"),
        pytest.param("timeout", 24, {"timeout_s": 900}, id="timeout-partial-job"),
        pytest.param("engine_killed", 27, {"max_workers": 1}, id="killed-pool-width"),
        pytest.param(
            "engine_killed", 27, {"mem_per_worker_mb": 512}, id="killed-memory-cap"
        ),
        pytest.param("engine_killed", 24, {"max_workers": 1}, id="killed-partial-job"),
        pytest.param(
            "timeout_budget_unreachable",
            27,
            {"fail_fast_probe": False},
            id="probe-abort",
        ),
    ],
)
def test_resume_retries_a_limited_corner_after_its_limit_changes(
    limited_sweep, code, limited_temp, change
):
    fleet, request, _, resume = limited_sweep
    if code == "timeout_budget_unreachable":
        edit_options(request, fail_fast_probe=True)
    fleet.limited = {limited_temp: code}
    fleet.interrupt_at = 27
    first = resume(4)
    assert "batch_job_timeout" in _codes(first["corners"][-1])
    if limited_temp == 24:
        assert code in _codes(first["corners"][0])
    fleet.interrupt_at = None
    fleet.keep_report = True
    fleet.default = fake_completed(_status("done"))

    completed = resume(4)
    subset = {27, limited_temp}
    assert _graded(fleet) == subset
    stopped = [c for c in completed["corners"] if c["status"] == "error"]
    assert [c["temperature_c"] for c in stopped] == [limited_temp]
    assert code in _codes(stopped[0])
    assert resume(4)["corners"] == completed["corners"]
    assert not fleet.grades
    assert len(fleet.argvs_matching("launch", "--apply")) == 2

    edit_options(request, **change)
    fleet.limited = {}
    retried = resume(0)
    assert retried["passed"] == 4
    assert _graded(fleet) == subset
    assert len(fleet.argvs_matching("launch", "--apply")) == 3
    assert resume(0)["corners"] == retried["corners"]
    assert not fleet.grades
    assert len(fleet.argvs_matching("launch", "--apply")) == 3


@pytest.mark.parametrize("code", ["timeout", "engine_killed"])
def test_sharded_sweep_with_a_limited_corner_still_leaves_its_record(
    limited_sweep, code
):
    """Its map is dropped on completion, so the record is all a resume has."""
    fleet, _, local, resume = limited_sweep
    real_runner = sim._run_corner_with_retry
    fleet.limited = {27: code}
    fleet.keep_report = True
    fleet.default = fake_completed(_status("done"))
    completed = resume(4, "--hosts", "2")
    # Both shards' workers patch this process; nothing may outlive them.
    assert sim._run_corner_with_retry is real_runner
    assert "KLT_BATCH_CORNER_IDENTITY" not in os.environ
    launches = len(fleet.argvs_matching("launch", "--apply"))
    assert (local / sim_batch_complete.COMPLETE_FILENAME).is_file()

    assert resume(4, "--hosts", "2")["corners"] == completed["corners"]
    assert not fleet.grades
    assert len(fleet.argvs_matching("launch", "--apply")) == launches
