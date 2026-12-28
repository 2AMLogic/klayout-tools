"""``--resume`` retries the corners a finished batch job skipped.

Issues #10602 and #10998.
"""

import json

import pytest

from helpers.subprocess_fakes import fake_completed
from klayout_tools import sim, sim_batch_resume
from klayout_tools.cli import main
from test_sim_batch import _status
from test_sim_batch_corner_recovery import setup_job

pytestmark = pytest.mark.usefixtures("bare_name_ngspice_resolution")

WORKER_SKIP_CODES = ["budget_exceeded", "orphaned", "timeout_budget_unreachable"]
#: The option whose limit stopped each worker skip, as the rerun hint names it.
LIMIT_OPTION = {
    "budget_exceeded": "options.wall_clock_budget_s",
    "timeout_budget_unreachable": "options.timeout_s",
}
#: The retained state a rerun reads: the shard map of a sharded run, else the
#: checkpoint an unsharded one keeps.
STATE_FILENAME = {1: "checkpoint.json", 2: "batch-shards.json"}


def _skip_last_corner(fleet, code):
    """A worker that passes the first three corners and skips the fourth."""
    grade = fleet.grade

    def skip_last_corner(*, point, measurements_spec, **kwargs):
        if point.temperature_c == 27:
            return sim._unrun_corner_report(point, measurements_spec, code), None
        return grade(point=point, measurements_spec=measurements_spec, **kwargs)

    return skip_last_corner


def _skip_request(tmp_path, monkeypatch):
    fleet, request = setup_job(
        tmp_path, monkeypatch, temps=range(24, 28), keep=False, backend="local"
    )
    fleet.keep_report = True
    # The simulated workers share one process and patch its engine runner.
    spec = json.loads(request.read_bytes())
    spec["batch"]["max_concurrent_jobs"] = 1
    spec["options"]["wall_clock_budget_s"] = 60
    spec["options"]["timeout_s"] = 60
    request.write_text(json.dumps(spec))
    return fleet, request, spec


@pytest.mark.parametrize("hosts", [1, 2], ids=["unsharded", "sharded"])
@pytest.mark.parametrize("code", WORKER_SKIP_CODES)
def test_resume_retries_only_the_skipped_corner(
    tmp_path, monkeypatch, capsys, hosts, code
):
    fleet, request, spec = _skip_request(tmp_path, monkeypatch)
    local = tmp_path / "client"
    argv = ["sim", str(request), "--resume", "--hosts", str(hosts), "-o", str(local)]

    fleet.default = fake_completed(_status("done", exit_code="4"))
    with monkeypatch.context() as first_run:
        first_run.setattr(fleet, "grade", _skip_last_corner(fleet, code))
        assert main(argv) == 4
    report = json.loads((local / "report.json").read_bytes())
    first = report["corners"]
    assert first[-1]["diagnostics"][0]["code"] == code
    assert len(fleet.argvs_matching("launch", "--apply")) == hosts
    checkpoint = json.loads((local / "checkpoint.json").read_bytes())
    assert set(checkpoint["completed"]) == {c["corner_id"] for c in first[:-1]}

    # Issue #10998: the report says the run is incomplete and resumable, and
    # points at the state that is actually retained for the skipped corner.
    state = local / STATE_FILENAME[hosts]
    assert state.is_file()
    assert not (local / "batch-complete.json").exists()
    remote = report["environment"]["remote"]
    assert remote["resumable"] is True
    assert remote["unrun_units"] == 1
    assert remote["shard_map"] == str(state)
    # `corners_skipped` stays scoped to the budget and orphan skips.
    budget = report["environment"]["budget"]
    assert budget["corners_skipped"] == (
        0 if code == "timeout_budget_unreachable" else 1
    )
    err = capsys.readouterr().err
    assert err.count("rerun with --resume") == 1
    hint = next(line for line in err.splitlines() if "rerun with --resume" in line)
    assert f"1 unit(s) never ran (skipped by the worker: {code})" in hint
    assert str(state) in hint
    limit = LIMIT_OPTION.get(code)
    assert (f"raise {limit} and rerun" in hint) if limit else ("raise" not in hint)

    spec["options"]["wall_clock_budget_s"] = 6000
    spec["options"]["timeout_s"] = 600
    request.write_text(json.dumps(spec))
    fleet.default = fake_completed(_status("done"))
    fleet.grades.clear()
    capsys.readouterr()
    assert main(argv) == 0
    resumed = json.loads((local / "report.json").read_bytes())
    assert len(fleet.argvs_matching("launch", "--apply")) == hosts + 1
    assert list(fleet.grades) == [first[-1]["corner_id"]]
    assert resumed["corners"][:-1] == first[:-1]
    assert resumed["passed"] == 4
    assert "resumable" not in resumed["environment"]["remote"]
    assert "rerun with --resume" not in capsys.readouterr().err

    fleet.grades.clear()
    assert main(argv) == 0
    replay = json.loads((local / "report.json").read_bytes())
    assert replay["corners"] == resumed["corners"]
    assert replay["environment"]["resume"]["resumed_corners"] == 4
    assert not fleet.grades
    assert len(fleet.argvs_matching("launch", "--apply")) == hosts + 1


@pytest.mark.parametrize("hosts", [1, 2], ids=["unsharded", "sharded"])
def test_worker_skip_hint_needs_retained_state(tmp_path, monkeypatch, capsys, hosts):
    """Without ``--resume`` an unsharded run keeps neither a checkpoint nor a
    map, so no signal or hint names a rerun. A sharded run keeps its map
    (issue #3896), so the signal and the one hint point at it."""
    fleet, request, _ = _skip_request(tmp_path, monkeypatch)
    local = tmp_path / "client"
    fleet.default = fake_completed(_status("done", exit_code="4"))
    with monkeypatch.context() as first_run:
        first_run.setattr(fleet, "grade", _skip_last_corner(fleet, "budget_exceeded"))
        assert main(["sim", str(request), "--hosts", str(hosts), "-o", str(local)]) == 4

    report = json.loads((local / "report.json").read_bytes())
    remote = report["environment"]["remote"]
    err = capsys.readouterr().err
    assert report["corners"][-1]["diagnostics"][0]["code"] == "budget_exceeded"
    assert not (local / "checkpoint.json").exists()
    assert not (local / "batch-complete.json").exists()
    retained = hosts == 2
    assert (local / "batch-shards.json").exists() is retained
    assert ("resumable" in remote) is retained
    assert (err.count("rerun with --resume") == 1) is retained


def test_split_unrun_classifies_never_ran_corners():
    """Issue #10998: one worker-skip entry per skipped corner, whichever of
    the three codes reported it, apart from the synthesized batch ones."""

    def corner(*codes):
        return {"diagnostics": [{"code": code} for code in codes]}

    lost, skips = sim_batch_resume._split_unrun(
        [
            corner("example"),
            corner("budget_exceeded"),
            corner("orphaned"),
            corner("timeout_budget_unreachable"),
            corner("lost_shard"),
        ]
    )
    assert (lost, skips) == (
        1,
        ["budget_exceeded", "orphaned", "timeout_budget_unreachable"],
    )
    assert sim_batch_resume.WORKER_SKIP_CODES == frozenset(skips)
