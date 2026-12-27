"""``--resume`` retries the corners a finished batch job skipped (issue #10602)."""

import json

import pytest

from helpers.subprocess_fakes import fake_completed
from klayout_tools import sim
from klayout_tools.cli import main
from test_sim_batch import _status
from test_sim_batch_corner_recovery import setup_job

pytestmark = pytest.mark.usefixtures("bare_name_ngspice_resolution")


@pytest.mark.parametrize("hosts", [1, 2], ids=["unsharded", "sharded"])
@pytest.mark.parametrize("code", ["budget_exceeded", "orphaned"])
def test_resume_retries_only_the_skipped_corner(tmp_path, monkeypatch, hosts, code):
    fleet, request = setup_job(
        tmp_path, monkeypatch, temps=range(24, 28), keep=False, backend="local"
    )
    fleet.keep_report = True
    # The simulated workers share one process and patch its engine runner.
    spec = json.loads(request.read_bytes())
    spec["batch"]["max_concurrent_jobs"] = 1
    spec["options"]["wall_clock_budget_s"] = 60
    request.write_text(json.dumps(spec))
    local = tmp_path / "client"
    argv = ["sim", str(request), "--resume", "--hosts", str(hosts), "-o", str(local)]
    grade = fleet.grade

    def skip_last_corner(*, point, measurements_spec, **kwargs):
        if point.temperature_c == 27:
            return sim._unrun_corner_report(point, measurements_spec, code), None
        return grade(point=point, measurements_spec=measurements_spec, **kwargs)

    fleet.default = fake_completed(_status("done", exit_code="4"))
    with monkeypatch.context() as first_run:
        first_run.setattr(fleet, "grade", skip_last_corner)
        assert main(argv) == 4
    first = json.loads((local / "report.json").read_bytes())["corners"]
    assert first[-1]["diagnostics"][0]["code"] == code
    assert len(fleet.argvs_matching("launch", "--apply")) == hosts
    checkpoint = json.loads((local / "checkpoint.json").read_bytes())
    assert set(checkpoint["completed"]) == {c["corner_id"] for c in first[:-1]}

    spec["options"]["wall_clock_budget_s"] = 6000
    request.write_text(json.dumps(spec))
    fleet.default = fake_completed(_status("done"))
    fleet.grades.clear()
    assert main(argv) == 0
    resumed = json.loads((local / "report.json").read_bytes())
    assert len(fleet.argvs_matching("launch", "--apply")) == hosts + 1
    assert list(fleet.grades) == [first[-1]["corner_id"]]
    assert resumed["corners"][:-1] == first[:-1]
    assert resumed["passed"] == 4

    fleet.grades.clear()
    assert main(argv) == 0
    replay = json.loads((local / "report.json").read_bytes())
    assert replay["corners"] == resumed["corners"]
    assert replay["environment"]["resume"]["resumed_corners"] == 4
    assert not fleet.grades
    assert len(fleet.argvs_matching("launch", "--apply")) == hosts + 1
