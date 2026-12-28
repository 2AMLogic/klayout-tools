"""``environment.ngspice_init.observed`` across ``--resume`` (issue #11663).

A resumed ``batch`` report's ``environment.remote`` need not name the job that
produced every corner: a shard whose units are all checkpointed is not read
again, and an unsharded run keeps only the last job's block. The workers behind
those reused corners still count, both in ``observed`` and in the no-init
warning, on the finishing run and on a later replay of its completion record.
Fake S3 transport only: no cloud call and no engine run.
"""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

import test_sim_batch_resume_models_lib as cut_off
from klayout_tools import sim, sim_batch_complete, sim_batch_reuse
from klayout_tools.cli import main
from klayout_tools.sim_checkpoint_file import _Checkpoint
from test_sim_batch import _status, fake_completed
from test_sim_batch_unsharded_resume import (
    partial_unsharded_resume,  # noqa: F401 -- a fixture, used by name
)
from test_sim_spiceinit import _sha

pytestmark = pytest.mark.usefixtures(
    "real_build_identity_git", "bare_name_ngspice_resolution"
)

NONE = {"source": "none", "lines": None, "sha256": None}
HOME = {"source": "home", "lines": None, "sha256": _sha("set wnflag=1\n")}
_KEY = sim_batch_reuse.RECORDED_NGSPICE_INIT


def _cut_off(tmp_path, monkeypatch, first, *, resume):
    """:func:`cut_off._cut_off_run` with each job's worker reporting
    ``observed["block"]`` as it stood when the job was uploaded (``None``: a
    worker that records no observation)."""
    observed = {"block": first}
    inner = cut_off._worker_report

    def report(ids, image):
        document = json.loads(inner(ids, image))
        if observed["block"] is not None:
            document["environment"]["ngspice_init"] = observed["block"]
        return json.dumps(document)

    monkeypatch.setattr(cut_off, "_worker_report", report)
    run, _, _, artifacts = cut_off._cut_off_run(
        tmp_path, monkeypatch, models=cut_off._FORMS["pdk_relative"], resume=resume
    )
    return run, observed, artifacts


def _observed_and_warnings(report: dict, capsys) -> tuple[object, int]:
    err = capsys.readouterr().err
    return (
        report["environment"]["ngspice_init"]["observed"],
        err.count("read no init file"),
    )


def _drop_evidence(path) -> None:
    """Rewrite ``path`` as a record written before observations were kept."""
    document = json.loads(path.read_bytes())
    assert document.pop(_KEY)
    path.write_text(json.dumps(document))


@pytest.mark.parametrize("resume", [True, False], ids=["checkpoint", "shard-map"])
@pytest.mark.parametrize(
    "first,second,expected,warnings",
    [
        (NONE, HOME, None, 1),
        (HOME, NONE, None, 1),
        (None, HOME, None, 0),
        (HOME, HOME, HOME, 0),
        (NONE, NONE, NONE, 1),
    ],
    ids=["none-then-home", "home-then-none", "unobserved", "home", "none"],
)
def test_sharded_resume_counts_the_workers_of_reused_corners(
    tmp_path, monkeypatch, capsys, resume, first, second, expected, warnings
):
    run, observed, _ = _cut_off(tmp_path, monkeypatch, first, resume=resume)
    observed["block"] = second
    capsys.readouterr()

    completed = run()
    assert completed["passed"] == 4
    assert _observed_and_warnings(completed, capsys) == (expected, warnings)
    # The completion record replays the same judgement.
    assert _observed_and_warnings(run(), capsys) == (expected, warnings)


def test_checkpoint_without_observations_leaves_the_aggregate_null(
    tmp_path, monkeypatch, capsys
):
    run, _, artifacts = _cut_off(tmp_path, monkeypatch, HOME, resume=True)
    _drop_evidence(artifacts / "checkpoint.json")
    capsys.readouterr()

    completed = run()
    assert completed["passed"] == 4
    assert _observed_and_warnings(completed, capsys) == (None, 0)


@pytest.mark.parametrize(
    "finishing_worker, warnings", [(HOME, 0), (NONE, 1)], ids=["home", "none"]
)
def test_local_replacements_drop_batch_init_evidence(
    tmp_path, monkeypatch, capsys, finishing_worker, warnings
):
    run, observed, artifacts = _cut_off(tmp_path, monkeypatch, NONE, resume=True)
    path = artifacts / "checkpoint.json"
    original = json.loads(path.read_bytes())
    assert original[_KEY] == dict.fromkeys(original["completed"], NONE)
    home = tmp_path / "local-home"
    home.mkdir()
    (home / ".spiceinit").write_text("set wnflag=1\n")
    engine = tmp_path / "local-ngspice"
    engine.write_text(
        "#!/bin/sh\n"
        'if [ "$1" = "--version" ]; then echo "** ngspice-46"; exit 0; fi\n'
        'while [ "$1" != "-o" ]; do shift; done\n'
        'printf "vout = 0.4\\n" > "$2"\n'
    )
    engine.chmod(0o755)

    class LocalInterrupted(Exception):
        pass

    record = _Checkpoint.record

    def stop_after_two(checkpoint, corner_id, report, version):
        assert checkpoint.worker_ngspice_init == {}
        assert checkpoint.worker_models_lib == {}
        record(checkpoint, corner_id, report, version)
        if len(checkpoint.completed) == 2:
            raise LocalInterrupted

    with monkeypatch.context() as local:
        local.setenv("HOME", str(home))
        local.setenv("KLT_NGSPICE_BINARY", str(engine))
        local.setattr(_Checkpoint, "record", stop_after_two)
        with pytest.raises(LocalInterrupted):
            sim.run_sim(
                str(tmp_path / "request.json"),
                artifacts_dir=str(artifacts),
                backend="local",
                resume=True,
            )

    replaced = json.loads(path.read_bytes())
    assert set(replaced["completed"]) == set(original["completed"])
    assert replaced["engine_identity"]["ngspice_binary"] == str(engine)
    assert [
        row["measurements"][0]["value"] for row in replaced["completed"].values()
    ] == [0.4, 0.4]
    observed["block"] = finishing_worker
    capsys.readouterr()
    completed = run()
    assert completed["passed"] == 4
    assert _observed_and_warnings(completed, capsys) == (None, warnings)
    assert _KEY not in replaced


def test_completion_record_without_observations_replays_as_null(
    tmp_path, monkeypatch, capsys
):
    run, _, artifacts = _cut_off(tmp_path, monkeypatch, HOME, resume=True)
    assert run()["environment"]["ngspice_init"]["observed"] == HOME
    _drop_evidence(artifacts / sim_batch_complete.COMPLETE_FILENAME)
    capsys.readouterr()

    assert _observed_and_warnings(run(), capsys) == (None, 0)


def test_unsharded_resume_does_not_borrow_the_finishing_jobs_observation(
    partial_unsharded_resume,  # noqa: F811
    tmp_path,
    monkeypatch,
    capsys,
):
    fleet, request, local, _ = partial_unsharded_resume
    # The finishing worker finds no init file; the interrupted one reported
    # nothing at all for its three corners.
    home = tmp_path / "worker-home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    fleet.default = fake_completed(_status("done"))
    fleet.keep_report = True
    argv = ["sim", str(request), "--resume", "-o", str(local)]
    capsys.readouterr()

    for _ in ("the completing run", "the offline replay"):
        assert main(argv) == 0
        report = json.loads((local / "report.json").read_bytes())
        remote = report["environment"]["remote"]
        assert remote["worker_environment"]["ngspice_init"] == NONE
        assert len(remote["corner_ids"]) == 1
        assert _observed_and_warnings(report, capsys) == (None, 1)
    assert len(fleet.argvs_matching("launch", "--apply")) == 2


def test_recorded_evidence_counts_even_when_a_current_job_names_the_corner():
    # A collected job can list a corner it never ran, one an earlier job did.
    remote = {
        "job_id": "klt-sim-later",
        "corner_ids": ["a", "b"],
        "worker_environment": {"ngspice_init": HOME},
    }
    checkpoint = SimpleNamespace(worker_ngspice_init={"a": NONE})
    reused = {corner_id: {"corner_id": corner_id} for corner_id in ("a", "b", "c")}
    assert sim_batch_reuse.reused_ngspice_init(reused, remote, checkpoint) == [
        NONE,
        None,
    ]


def test_recorded_observations_are_bounded_again():
    tampered = {**HOME, "lines": ["private home content"], "path": "/home/x"}
    document = {_KEY: {"a": tampered, "b": {"source": "/home/x/.spiceinit"}}}
    assert sim_batch_reuse.recorded_ngspice_init(document) == {"a": HOME}
    assert sim_batch_reuse.recorded_ngspice_init({_KEY: ["a"]}) == {}


@pytest.mark.parametrize("backend", ["local", "batch"])
def test_rerecording_without_an_observation_drops_the_earlier_one(tmp_path, backend):
    checkpoint = _Checkpoint(str(tmp_path / "checkpoint.json"), "fingerprint")
    corners = [("a", {"corner_id": "a"}), ("b", {"corner_id": "b"})]
    checkpoint.record_many(corners, "46", worker_ngspice_init={"a": HOME, "b": NONE})
    if backend == "local":
        corner_id, report = corners[0]
        checkpoint.record(corner_id, report, "46")
    else:
        checkpoint.record_many(corners[:1], "46", worker_ngspice_init={"a": None})

    assert checkpoint.worker_ngspice_init == {"b": NONE}
    written = json.loads((tmp_path / "checkpoint.json").read_bytes())
    assert written[_KEY] == {"b": NONE}
