"""An unsharded ``batch`` sweep finished by more than one job (issue #10546).

The last job's receipt covers only its own corners, so the completion record
must hold the whole sweep, and only for the request that produced it.
"""

import json
import os
from pathlib import Path

import pytest

from helpers.subprocess_fakes import fake_completed
from klayout_tools import (
    sim,
    sim_batch,
    sim_batch_complete,
    sim_batch_shards,
    sim_checkpoint,
)
from klayout_tools.cli import main
from test_sim_batch import _status
from test_sim_batch_corner_recovery import setup_job
from test_sim_batch_resume_models_lib import _FORMS, _IDS, _NEW, _OLD, _cut_off_run

pytestmark = pytest.mark.usefixtures("bare_name_ngspice_resolution")


@pytest.fixture
def partial_unsharded_resume(tmp_path, monkeypatch):
    fleet, request = setup_job(
        tmp_path, monkeypatch, temps=range(24, 28), keep=False, backend="local"
    )
    # The client adds a measurement warning to each corner. A cached report
    # must keep it exactly once, including across repeated resumes.
    spec = json.loads(request.read_bytes())
    spec["analysis"] = {"kind": "dc", "args": "Vdd 0 1 0.1"}
    spec["measurements"] = [{"name": "peak", "spice": ".meas dc peak FIND v(out) AT=2"}]
    request.write_text(json.dumps(spec))
    local = tmp_path / "client"

    def resume():
        assert main(["sim", str(request), "--resume", "-o", str(local)]) == 4
        return json.loads((local / "report.json").read_bytes())

    fleet.interrupt_at = 27
    assert [c["status"] for c in resume()["corners"]] == [
        "pass",
        "pass",
        "pass",
        "error",
    ]
    assert len(fleet.argvs_matching("launch", "--apply")) == 1
    fleet.interrupt_at = None
    fleet.grades.clear()
    return fleet, request, local, resume


def test_resume_rereports_unsharded_timeout_without_a_third_job(
    partial_unsharded_resume,
):
    fleet, _, _, resume = partial_unsharded_resume
    completed = resume()
    assert completed["status"] == "error"
    assert completed["passed"] == 4
    assert list(fleet.grades) == [completed["corners"][-1]["corner_id"]]
    assert len(fleet.argvs_matching("launch", "--apply")) == 2
    fleet.grades.clear()
    resumed = resume()
    assert len(fleet.argvs_matching("launch", "--apply")) == 2
    assert not fleet.grades
    assert resumed["corners"] == completed["corners"]
    assert resumed["status"] == completed["status"]
    assert resumed["environment"]["remote"] == completed["environment"]["remote"]
    assert resumed["environment"]["resume"]["resumed_corners"] == 4


def _deny_removal(monkeypatch, target):
    remove = os.remove

    def deny(path, *args, **kwargs):
        if Path(path) == target:
            raise PermissionError(f"cannot remove {target.name}")
        return remove(path, *args, **kwargs)

    monkeypatch.setattr(os, "remove", deny)


def test_fresh_run_requires_old_completion_record_to_be_removed(
    tmp_path, monkeypatch, capsys
):
    fleet, request = setup_job(tmp_path, monkeypatch, temps=range(24, 28))
    local = tmp_path / "client"
    argv = ["sim", str(request), "-o", str(local)]
    fleet.keep_report = True
    fleet.default = fake_completed(_status("done"))
    assert main([*argv, "--hosts", "2"]) == 0
    record = local / sim_batch_complete.COMPLETE_FILENAME
    before = record.read_bytes()
    capsys.readouterr()

    fleet.keep_report = False
    fleet.default = fake_completed(_status("timeout", exit_code="124"))
    with monkeypatch.context() as patch:
        _deny_removal(patch, record)
        assert main(argv) == 1
    assert str(record) in capsys.readouterr().err
    assert record.read_bytes() == before
    assert len(fleet.argvs_matching("launch", "--apply")) == 2

    assert main(argv) == 4
    assert not record.exists()
    assert main([*argv, "--resume"]) == 4
    assert len(fleet.argvs_matching("launch", "--apply")) == 3


def test_full_checkpoint_recovers_whole_job_timeout_on_every_resume(
    tmp_path, monkeypatch
):
    fleet, request = setup_job(tmp_path, monkeypatch, temps=range(24, 28))
    local = tmp_path / "client"
    argv = ["sim", str(request), "--resume", "-o", str(local)]
    checkpoint = local / "checkpoint.json"
    with monkeypatch.context() as patch:
        _deny_removal(patch, checkpoint)
        assert main(argv) == 4
    first = json.loads((local / "report.json").read_text())
    assert first["passed"] == len(json.loads(checkpoint.read_text())["completed"]) == 4
    job = first["environment"]["remote"]["job_id"]
    fleet.grades.clear()

    for _ in range(2):
        assert main(argv) == 4
        again = json.loads((local / "report.json").read_text())
        assert again["environment"]["remote"]["state"] == "timeout"
        assert again["environment"]["remote"]["job_id"] == job
        assert again["corners"] == first["corners"]
        assert not (local / sim_batch_complete.COMPLETE_FILENAME).exists()
    assert not fleet.grades
    assert len(fleet.argvs_matching("launch", "--apply")) == 1


@pytest.mark.parametrize(
    ("field", "invalid"),
    [
        ("image_profile", "typo"),
        ("max_launch_attempts", 0),
        ("poll_interval_s", -1),
        ("poll_timeout_s", -1),
    ],
)
def test_cached_run_validates_batch_request_offline(
    partial_unsharded_resume, monkeypatch, capsys, field, invalid
):
    fleet, request, local, _ = partial_unsharded_resume
    fleet.default = fake_completed(_status("done"))
    fleet.keep_report = True
    argv = ["sim", str(request), "--resume", "-o", str(local)]
    assert main(argv) == 0
    record = local / sim_batch_complete.COMPLETE_FILENAME
    before = record.read_bytes()
    monkeypatch.setattr(
        sim_batch,
        "resolve_batch_config",
        lambda *a, **kw: pytest.fail("offline replay resolved fleet configuration"),
    )
    assert main(argv) == 0
    spec = json.loads(request.read_text())
    spec["batch"][field] = invalid
    request.write_text(json.dumps(spec))
    capsys.readouterr()
    assert main(argv) == 1
    assert f"batch.{field}" in capsys.readouterr().err
    assert record.read_bytes() == before
    assert len(fleet.argvs_matching("launch", "--apply")) == 2


@pytest.mark.parametrize("change", ["request", "netlist"])
def test_unsharded_completion_refuses_changed_inputs(partial_unsharded_resume, change):
    fleet, request, local, resume = partial_unsharded_resume
    resume()
    if change == "request":
        spec = json.loads(request.read_bytes())
        spec["options"]["ngspice_init"] = ["set numdgt=8"]
        request.write_text(json.dumps(spec))
    else:
        netlist = request.with_name("body.spice")
        netlist.write_text(netlist.read_text().replace("1k", "2k"))

    with pytest.raises(sim.SimError) as exc:
        sim.run_sim(str(request), artifacts_dir=str(local), resume=True)
    assert exc.value.code == "resume_fingerprint_mismatch"
    assert len(fleet.argvs_matching("launch", "--apply")) == 2


def edit_options(request, **options):
    spec = json.loads(request.read_bytes())
    spec["options"].update(options)
    request.write_text(json.dumps(spec))


@pytest.fixture
def legacy_unsharded_probe_record(partial_unsharded_resume, monkeypatch):
    fleet, request, local, resume = partial_unsharded_resume
    fleet.keep_report = True
    fleet.default = fake_completed(_status("done", exit_code="4"))

    def skip(*, point, measurements_spec, **kwargs):
        return sim._unrun_corner_report(
            point, measurements_spec, "timeout_budget_unreachable"
        ), None

    with monkeypatch.context() as old_client:
        # This writer treated probe-skipped corners as finished on a subset run.
        old_client.setattr(sim, "_split_unrun", lambda corners: (0, []))
        old_client.setattr(sim_batch_shards, "stopped_by_limit", lambda corner: False)
        old_client.setattr(fleet, "grade", skip)
        report = resume()

    record = json.loads((local / sim_batch_complete.COMPLETE_FILENAME).read_bytes())
    assert record["corners"] == report["corners"]
    assert [c["status"] for c in record["corners"]] == ["pass"] * 3 + ["error"]
    assert "fleet" not in record["remote"]
    assert len(fleet.argvs_matching("launch", "--apply")) == 2
    return fleet, request, local, record


@pytest.mark.parametrize("explicit_points", [True, False])
def test_resume_legacy_single_job_probe_skip(
    legacy_unsharded_probe_record, explicit_points
):
    fleet, request, local, record = legacy_unsharded_probe_record
    if not explicit_points:
        # An unsplit job can receive axes to expand instead of an explicit list.
        submitted = fleet.root / record["remote"]["job_id"] / "inputs" / "request.json"
        inputs = json.loads(submitted.read_bytes())
        (point,) = inputs.pop("_explicit_points")
        inputs["corners"] = {"temperature_c": [point["temperature_c"]]}
        submitted.write_text(json.dumps(inputs))
    argv = ["sim", str(request), "--resume", "-o", str(local)]
    report = local / "report.json"
    assert main(argv) == 4
    unchanged = json.loads(report.read_bytes())
    assert unchanged["corners"] == record["corners"]
    assert unchanged["environment"]["remote"]["job_id"] == record["remote"]["job_id"]
    assert len(fleet.argvs_matching("launch", "--apply")) == 2

    edit_options(request, timeout_s=999)
    fleet.default = fake_completed(_status("done"))
    assert main(argv) == 0
    recovered = json.loads(report.read_bytes())
    corners = recovered["corners"]
    assert corners[:-1] == record["corners"][:-1]
    assert corners[-1]["status"] == "pass"
    assert list(fleet.grades) == [record["corners"][-1]["corner_id"]]
    jobs = [job["job_id"] for job in recovered["environment"]["remote"]["fleet"]]
    assert jobs == [record["remote"]["job_id"], list(fleet.contracts)[-1]]
    assert len(set(jobs)) == 2

    assert main(argv) == 0
    assert json.loads(report.read_bytes())["corners"] == corners
    assert len(fleet.argvs_matching("launch", "--apply")) == 3


@pytest.mark.parametrize("invalid_points", [False, True], ids=["missing", "malformed"])
def test_legacy_probe_skip_without_unit_evidence_names_the_job(
    legacy_unsharded_probe_record, capsys, invalid_points
):
    fleet, request, local, record = legacy_unsharded_probe_record
    job = record["remote"]["job_id"]
    del record["remote"]["corner_ids"]  # Older records did not carry these.
    (local / sim_batch_complete.COMPLETE_FILENAME).write_text(json.dumps(record))
    submitted = fleet.root / job / "inputs" / "request.json"
    inputs = json.loads(submitted.read_bytes())
    if invalid_points:
        inputs["_explicit_points"] = "unreadable"
    else:
        del inputs["_explicit_points"]
    submitted.write_text(json.dumps(inputs))

    capsys.readouterr()
    assert main(["sim", str(request), "--resume", "-o", str(local)]) == 1
    err = capsys.readouterr().err
    assert job in err and "_explicit_points" in err
    assert len(fleet.argvs_matching("launch", "--apply")) == 2


def test_orphaned_legacy_corner_can_retry_without_the_old_request(
    legacy_unsharded_probe_record,
):
    fleet, request, local, record = legacy_unsharded_probe_record
    record["corners"][-1]["diagnostics"].append(
        {"code": "orphaned", "severity": "error", "message": "launcher exited"}
    )
    (local / sim_batch_complete.COMPLETE_FILENAME).write_text(json.dumps(record))
    # A transferred completion record can outlive both the receipt and inputs.
    (local / sim_batch.BATCH_RECEIPT_FILENAME).unlink()
    (fleet.root / record["remote"]["job_id"] / "inputs" / "request.json").unlink()
    fleet.default = fake_completed(_status("done"))

    assert main(["sim", str(request), "--resume", "-o", str(local)]) == 0
    assert list(fleet.grades) == [record["corners"][-1]["corner_id"]]
    assert len(fleet.argvs_matching("launch", "--apply")) == 3


def test_partial_corners_of_another_request_are_not_completed_or_replayed(
    partial_unsharded_resume, capsys
):
    """The request changes between the partial job and the completing one. The
    fingerprint omits ``retry_on_convergence_error``, so only the recorded
    request tells the three checkpointed corners from ones graded under the new
    setting."""
    fleet, request, _, resume = partial_unsharded_resume
    edit_options(request, retry_on_convergence_error={"reltol": 0.01})
    capsys.readouterr()

    completed = resume()
    assert "discarded 3 checkpointed corner(s)" in capsys.readouterr().err
    assert completed["environment"]["resume"]["resumed_corners"] == 0
    assert len(fleet.grades) == 4
    assert len(fleet.argvs_matching("launch", "--apply")) == 2

    fleet.grades.clear()
    assert resume()["corners"] == completed["corners"]
    assert not fleet.grades
    assert len(fleet.argvs_matching("launch", "--apply")) == 2


def test_partial_corners_run_under_other_init_lines_are_not_loaded(
    partial_unsharded_resume,
):
    """The fingerprint keys ``ngspice_init``, so the checkpoint does not match."""
    fleet, request, _, resume = partial_unsharded_resume
    edit_options(request, ngspice_init=["set numdgt=8"])

    completed = resume()
    assert completed["environment"]["resume"]["resumed_corners"] == 0
    assert len(fleet.grades) == 4
    assert all("set numdgt=8" in lines for lines in fleet.inits.values())
    assert len(fleet.argvs_matching("launch", "--apply")) == 2


def test_execution_only_change_still_reuses_partial_and_completed_corners(
    partial_unsharded_resume,
):
    """Raising a timeout is why a cut-off sweep is resumed; it must not pay for
    the finished corners again."""
    fleet, request, _, resume = partial_unsharded_resume
    edit_options(request, timeout_s=900)
    completed = resume()
    assert list(fleet.grades) == [completed["corners"][-1]["corner_id"]]
    edit_options(request, timeout_s=1800, keep_artifacts=True)
    assert resume()["corners"] == completed["corners"]
    assert len(fleet.argvs_matching("launch", "--apply")) == 2


def test_partial_corners_that_name_no_request_leave_no_completion_record(
    partial_unsharded_resume,
):
    """A checkpoint that does not name its request is reused, as before, but
    nothing can vouch for its corners: the next resume runs them again."""
    fleet, _, local, resume = partial_unsharded_resume
    checkpoint = local / "checkpoint.json"
    document = json.loads(checkpoint.read_bytes())
    del document["request_sha256"]
    checkpoint.write_text(json.dumps(document))

    assert resume()["environment"]["resume"]["resumed_corners"] == 3
    assert not (local / sim_batch_complete.COMPLETE_FILENAME).exists()
    fleet.grades.clear()
    resume()
    assert len(fleet.grades) == 4


def test_unsharded_record_write_failure_keeps_checkpoint_and_receipt(
    partial_unsharded_resume, monkeypatch
):
    fleet, _, local, resume = partial_unsharded_resume
    checkpoint = local / "checkpoint.json"
    before = checkpoint.read_bytes()
    with monkeypatch.context() as patch:
        patch.setattr(sim_batch_complete, "_write", lambda *_: False)
        completed = resume()
    assert checkpoint.read_bytes() == before
    assert not (local / sim_batch_complete.COMPLETE_FILENAME).exists()

    retried = resume()
    assert retried["corners"] == completed["corners"]
    assert (
        retried["environment"]["remote"]["job_id"]
        == completed["environment"]["remote"]["job_id"]
    )
    assert len(fleet.argvs_matching("launch", "--apply")) == 2
    assert (local / sim_batch_complete.COMPLETE_FILENAME).is_file()
    assert not checkpoint.exists()


def test_completion_record_keeps_the_library_of_every_job(tmp_path, monkeypatch):
    """The final job's corners are not checkpointed, yet the record must name
    the worker library that ran them (issue #10653)."""
    run, image, submitted, artifacts = _cut_off_run(
        tmp_path, monkeypatch, models=_FORMS["pdk_relative"], resume=True
    )
    # Without the shard map this is an unsharded sweep with a partial checkpoint.
    (artifacts / "batch-shards.json").unlink()
    image.update(sha=_NEW)

    run(hosts=1)

    assert submitted == [_IDS[2:]]
    record = json.loads((artifacts / sim_batch_complete.COMPLETE_FILENAME).read_text())
    assert record["worker_models_lib_sha256"] == {
        **dict.fromkeys(_IDS[:2], _OLD),
        **dict.fromkeys(_IDS[2:], _NEW),
    }


def test_a_stopped_corner_is_dropped_with_its_library(tmp_path):
    """A retried corner must not inherit the library of the stopped attempt."""
    checkpoint = sim_checkpoint._Checkpoint(str(tmp_path / "checkpoint.json"), "fp")
    points = [sim.CornerPoint(None, {}, temp) for temp in (24, 27)]
    unit = points[0].corner_id
    completed = {unit: {"corner_id": unit, "diagnostics": [{"code": "timeout"}]}}
    checkpoint.completed = dict(completed)
    checkpoint.worker_models_lib = {unit: _OLD}

    sim_batch_shards.prepare_unsharded_checkpoint(completed, checkpoint, points)

    assert not completed
    assert not checkpoint.completed
    assert not checkpoint.worker_models_lib
