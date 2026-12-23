"""Per-corner time limits on an unsharded sweep finished across jobs."""

import json

import pytest

from helpers.subprocess_fakes import fake_completed
from klayout_tools.cli import main
from test_sim_batch import _status
from test_sim_batch_corner_recovery import edit_options, setup_job

pytestmark = pytest.mark.usefixtures("bare_name_ngspice_resolution")


@pytest.mark.parametrize("timed_out_temp", [27, 24], ids=["final-job", "partial-job"])
def test_resume_retries_a_timed_out_corner_with_its_higher_limit(
    tmp_path, monkeypatch, timed_out_temp
):
    fleet, request = setup_job(
        tmp_path, monkeypatch, temps=range(24, 28), keep=False, backend="local"
    )
    local = tmp_path / "client"
    grade = fleet.grade

    def grade_with_timeout(**kwargs):
        corner, version = grade(**kwargs)
        if corner["temperature_c"] == timed_out_temp and kwargs["timeout_s"] < 900:
            corner["measurements"][0].update(status="error", value=None, margin=None)
            corner.update(
                runtime_s=kwargs["timeout_s"],
                status="error",
                diagnostics=[
                    dict(
                        code="timeout", severity="error", message="time limit exceeded"
                    )
                ],
            )
        return corner, version

    def resume(expected_exit):
        fleet.grades.clear()
        assert (
            main(["sim", str(request), "--resume", "-o", str(local)]) == expected_exit
        )
        return json.loads((local / "report.json").read_bytes())

    monkeypatch.setattr(fleet, "grade", grade_with_timeout)
    fleet.interrupt_at = 27
    first = resume(4)
    assert "batch_job_timeout" in [
        d["code"] for d in first["corners"][-1]["diagnostics"]
    ]
    if timed_out_temp == 24:
        assert "timeout" in [d["code"] for d in first["corners"][0]["diagnostics"]]
    fleet.interrupt_at = None
    fleet.keep_report = True
    fleet.default = fake_completed(_status("done"))

    completed = resume(4)
    subset = {27, timed_out_temp}
    assert {c["temperature_c"] for c in fleet.grades.values()} == subset
    timed_out = [c for c in completed["corners"] if c["status"] == "error"]
    assert [c["temperature_c"] for c in timed_out] == [timed_out_temp]
    assert "timeout" in [d["code"] for d in timed_out[0]["diagnostics"]]
    assert resume(4)["corners"] == completed["corners"]
    assert not fleet.grades
    assert len(fleet.argvs_matching("launch", "--apply")) == 2

    edit_options(request, timeout_s=900)
    retried = resume(0)
    assert retried["passed"] == 4
    assert {c["temperature_c"] for c in fleet.grades.values()} == subset
    assert len(fleet.argvs_matching("launch", "--apply")) == 3
    assert resume(0)["corners"] == retried["corners"]
    assert not fleet.grades
    assert len(fleet.argvs_matching("launch", "--apply")) == 3
