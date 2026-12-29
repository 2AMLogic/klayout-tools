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
from pathlib import Path
from types import SimpleNamespace

import pytest

import test_sim_batch_resume_models_lib as cut_off
import test_sim_set_partial_capacity_retry as capacity
from klayout_tools import sim, sim_batch_complete, sim_batch_reuse, sim_set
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


def _recorded(document: dict) -> dict:
    return sim_batch_reuse.recorded_ngspice_init(document)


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
    assert _recorded(original) == dict.fromkeys(original["completed"], NONE)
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


def _local_engine(tmp_path, monkeypatch) -> None:
    """A local ngspice measuring 0.4 V, under a home init file of its own."""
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
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("KLT_NGSPICE_BINARY", str(engine))


def test_a_corner_a_job_skipped_is_not_credited_to_its_worker(
    tmp_path, monkeypatch, capsys
):
    inner = cut_off._worker_report
    skipped = cut_off._IDS[0]

    def report(ids, image):
        document = json.loads(inner(ids, image))
        document["environment"]["ngspice_init"] = HOME
        for corner in document["corners"]:
            if corner["corner_id"] == skipped:
                corner.update(status="error", measurements=[])
                corner["diagnostics"] = [
                    {"code": "budget_exceeded", "severity": "error", "message": "-"}
                ]
        return json.dumps(document)

    monkeypatch.setattr(cut_off, "_worker_report", report)
    cut_off._client_install(tmp_path, monkeypatch)
    request = cut_off._request(
        tmp_path,
        models=cut_off._FORMS["pdk_relative"],
        corners={"process": ["tt"], "temperature_c": cut_off._TEMPERATURES},
    )
    artifacts = str(tmp_path / "artifacts")
    cut_off._fake_fleet(monkeypatch, {"sha": cut_off._OLD, "vout": 0.5})
    sim.run_sim(str(request), artifacts_dir=artifacts, hosts=2)

    class LocalInterrupted(Exception):
        pass

    record = _Checkpoint.record

    def stop_after_one(checkpoint, corner_id, corner, version):
        record(checkpoint, corner_id, corner, version)
        raise LocalInterrupted

    with monkeypatch.context() as local:
        _local_engine(tmp_path, local)
        local.setattr(_Checkpoint, "record", stop_after_one)
        with pytest.raises(LocalInterrupted):
            sim.run_sim(
                str(request), artifacts_dir=artifacts, backend="local", resume=True
            )
    capsys.readouterr()

    for _ in ("the finishing run", "the offline replay"):
        completed = sim.run_sim(
            str(request), artifacts_dir=artifacts, hosts=2, resume=True
        )
        assert completed["passed"] == 4
        assert [c["measurements"][0]["value"] for c in completed["corners"]] == [
            0.4,
            0.5,
            0.5,
            0.5,
        ]
        assert _observed_and_warnings(completed, capsys) == (None, 0)


@pytest.mark.parametrize(
    "first_worker, observed, warnings",
    [(HOME, HOME, 0), (NONE, None, 1)],
    ids=["home", "none"],
)
def test_capacity_retry_keeps_the_observations_of_reused_corners(
    tmp_path, monkeypatch, capsys, first_worker, observed, warnings
):
    worker = dict(first_worker)  # read by the fake fleet as each job uploads
    path, _, jobs, _ = capacity._corner_fleet(
        tmp_path, monkeypatch, 1, worker_init=worker
    )
    request = json.loads(path.read_text())
    request["corners"]["temperature_c"] = [27, 28, 29, 30]
    path.write_text(json.dumps(request))
    out = tmp_path / "out"
    (directory,) = sim_set._request_dirs([str(path)], str(out))

    complete_report = capacity._sim_report

    def two_skipped(corner_ids, **environment):
        document = json.loads(complete_report(corner_ids, **environment))
        for corner in document["corners"][2:]:
            corner["status"] = "error"
            corner["diagnostics"] = [
                {"code": "budget_exceeded", "severity": "error", "message": "-"}
            ]
        return json.dumps(document)

    with monkeypatch.context() as first:
        first.setattr(capacity, "_sim_report", two_skipped)
        sim.run_sim(
            str(path), artifacts_dir=directory, backend="batch", resume=True, hosts=1
        )
    worker.clear()
    worker.update(HOME)
    capsys.readouterr()

    for attempt in ("the retried run", "the offline replay"):
        envelope = sim_set.run_sim_set(
            [str(path)],
            outdir=str(out),
            resume=True,
            capacity_wait_s=0,
            capacity_retries=1,
            member_capacity_retries=0,
            sleep=lambda _: None,
        )
        (entry,) = envelope["requests"]
        assert entry["error"] is None, (attempt, entry)
        report = json.loads(Path(entry["report"]).read_text())
        assert [unit["status"] for unit in report["corners"]] == ["pass"] * 4
        assert report["environment"]["ngspice_init"]["observed"] == observed
        assert capsys.readouterr().err.count("read no init file") == warnings
    assert len(jobs) == 4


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


def test_only_evidence_recorded_with_a_reused_result_counts():
    # A collected job can list a corner it skipped: "b" has no recorded
    # producer, whichever jobs name it.
    checkpoint = SimpleNamespace(worker_ngspice_init={"a": NONE})
    reused = {corner_id: {"corner_id": corner_id} for corner_id in ("a", "b")}
    assert sim_batch_reuse.reused_ngspice_init(reused, checkpoint) == [NONE, None]


def test_recorded_observations_are_bounded_again():
    tampered = {**HOME, "lines": ["private home content"], "path": "/home/x"}
    document = {
        _KEY: {
            "observations": [tampered, {"source": "/home/x/.spiceinit"}],
            "corners": {"a": 0, "b": 1, "c": 2, "d": -1, "e": "0"},
        }
    }
    assert _recorded(document) == {"a": HOME}
    for malformed in (["a"], {"a": HOME}, {"observations": [HOME], "corners": []}):
        assert _recorded({_KEY: malformed}) == {}


def test_each_distinct_observation_is_written_once(tmp_path):
    line = "set sourcepath = ( " + "x" * 1900 + " )"
    text = "".join(f"{line}\n" for _ in range(16))
    large = {"source": "request", "lines": [line] * 16, "sha256": _sha(text)}
    path = tmp_path / "checkpoint.json"
    checkpoint = _Checkpoint(str(path), "fingerprint")
    ids = [f"c{index}" for index in range(200)]
    # Two jobs that report equal observations, then one that differs.
    for chunk, block in ((ids[:80], large), (ids[80:199], dict(large))):
        checkpoint.record_many(
            [(cid, {"corner_id": cid}) for cid in chunk],
            "46",
            worker_ngspice_init=dict.fromkeys(chunk, block),
        )
    checkpoint.record_many([(ids[199], {})], "46", worker_ngspice_init={ids[199]: HOME})

    written = json.loads(path.read_bytes())
    assert written[_KEY]["observations"] == [large, HOME]
    assert path.stat().st_size < 2 * len(text)
    assert _recorded(written) == {**dict.fromkeys(ids[:199], large), ids[199]: HOME}


def test_replay_of_a_fresh_sharded_run_keeps_its_observation(
    tmp_path, monkeypatch, capsys
):
    inner = cut_off._worker_report

    def report(ids, image):
        document = json.loads(inner(ids, image))
        document["environment"]["ngspice_init"] = HOME
        return json.dumps(document)

    monkeypatch.setattr(cut_off, "_worker_report", report)
    cut_off._client_install(tmp_path, monkeypatch)
    request = cut_off._request(
        tmp_path,
        models=cut_off._FORMS["pdk_relative"],
        corners={"process": ["tt"], "temperature_c": cut_off._TEMPERATURES},
    )
    artifacts = str(tmp_path / "artifacts")
    cut_off._fake_fleet(monkeypatch, {"sha": cut_off._OLD, "vout": 0.5})
    first = sim.run_sim(str(request), artifacts_dir=artifacts, hosts=2)
    assert first["environment"]["ngspice_init"]["observed"] == HOME
    replay = sim.run_sim(str(request), artifacts_dir=artifacts, hosts=2, resume=True)
    assert _observed_and_warnings(replay, capsys) == (HOME, 0)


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
    assert _recorded(written) == {"b": NONE}
