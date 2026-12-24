"""An unsharded ``batch`` sweep finished by more than one job (issue #10546).

The last job's receipt covers only its own corners, so the completion record
must hold the whole sweep, and only for the request that produced it.
"""

import json

import pytest

from klayout_tools import sim, sim_batch_complete, sim_batch_shards, sim_checkpoint
from klayout_tools.cli import main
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


def test_partial_corners_of_another_request_are_not_completed_or_replayed(
    partial_unsharded_resume, capsys
):
    """The request changes between the partial job and the completing one. The
    fingerprint omits ``ngspice_init``, so only the recorded request tells the
    three checkpointed corners from ones graded under the new setting."""
    fleet, request, _, resume = partial_unsharded_resume
    edit_options(request, ngspice_init=["set numdgt=8"])
    capsys.readouterr()

    completed = resume()
    assert "discarded 3 checkpointed corner(s)" in capsys.readouterr().err
    assert completed["environment"]["resume"]["resumed_corners"] == 0
    assert len(fleet.grades) == 4
    assert all("set numdgt=8" in lines for lines in fleet.inits.values())
    assert len(fleet.argvs_matching("launch", "--apply")) == 2

    fleet.grades.clear()
    assert resume()["corners"] == completed["corners"]
    assert not fleet.grades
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
    """A checkpoint written before it named its request is reused, as before,
    but nothing can vouch for its corners: the next resume runs them again."""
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
    completed = {"c0": {"corner_id": "c0", "diagnostics": [{"code": "timeout"}]}}
    checkpoint.completed = dict(completed)
    checkpoint.worker_models_lib = {"c0": _OLD}

    sim_batch_shards.drop_stopped_corners(completed, checkpoint)

    assert not completed
    assert not checkpoint.completed
    assert not checkpoint.worker_models_lib
