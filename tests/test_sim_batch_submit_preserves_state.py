"""A refused ``--submit-only`` leaves a finished run's completion record, and a
shard map with a damaged job ID never reaches the launcher (issue #11253). A
retry also never launches an uploaded job over its assessed bound, and a map
with ambiguous rows is refused before ``--resume`` can rewrite it."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from helpers.batch_status_fakes import missing_until_launched
from helpers.subprocess_fakes import fake_completed, job_upload_of
from klayout_tools import sim, sim_batch_transport
from klayout_tools import sim_batch as sb
from klayout_tools import sim_batch_async as sba
from klayout_tools.cli import main
from klayout_tools.sim import SimError
from klayout_tools.sim_batch_complete import COMPLETE_FILENAME
from test_sim_batch import _split_runner, _write_staged_models, job_id_of
from test_sim_batch_async import _launch_dies_on
from test_sim_batch_async_hosts import _cli_error, _cli_request
from test_sim_batch_complete_resume import _complete_run
from test_sim_batch_corner_recovery import setup_job
from test_sim_batch_resume_attach_map import _fleet

pytestmark = pytest.mark.usefixtures("bare_name_ngspice_resolution")


@pytest.mark.parametrize("partial", [False, True], ids=["all-reused", "mixed"])
@pytest.mark.parametrize("collect", ["attach", "resume"])
def test_split_size_retry_recovers_the_results_of_each_uploaded_job(
    tmp_path, monkeypatch, partial, collect
):
    fleet, request = setup_job(
        tmp_path, monkeypatch, temps=(27, 30, 35, 40), keep=False
    )
    # The mixed plan has a job that was never launched, so has no status.
    monkeypatch.setattr(
        sb, "_run_subprocess", missing_until_launched(sb._run_subprocess)
    )
    local = str(tmp_path / "client")
    manifest = Path(local, sb.BATCH_SHARDS_FILENAME)
    submit_job = sb.submit_job

    def stop_after_first(*args, **kwargs):
        if fleet.contracts:
            raise sb.BatchError("stopped before second upload")
        submit_job(*args, **kwargs)

    def submit(split_size):
        return sim.run_sim(
            str(request),
            artifacts_dir=local,
            submit_only=True,
            max_units_per_job=split_size,
            max_concurrent_jobs=2,
        )

    with monkeypatch.context() as first:
        if partial:
            first.setattr(sb, "submit_job", stop_after_first)
            with pytest.raises(SimError, match="stopped before second upload"):
                submit(2)
        else:
            submit(2)
    original_ids = [row["job_id"] for row in json.loads(manifest.read_text())["shards"]]
    monkeypatch.setattr(
        sb, "job_exists", lambda config, job, **kwargs: job in fleet.contracts
    )

    retried = submit(4)
    assert [row["job_id"] for row in retried["shards"]] == original_ids
    assert list(fleet.contracts) == original_ids
    assert len(fleet.argvs_matching("launch", "--apply")) == 2

    collection = (
        {"attach_job_id": str(manifest)} if collect == "attach" else {"resume": True}
    )
    report = sim.run_sim(
        str(request), artifacts_dir=local, max_units_per_job=4, **collection
    )

    assert [c["status"] for c in report["corners"]] == ["pass", "fail", "pass", "pass"]
    assert list(fleet.contracts) == original_ids
    assert len(fleet.argvs_matching("launch", "--apply")) == 2


@pytest.mark.parametrize("refusal", ["cap", "staging"])
def test_a_refused_submit_keeps_the_record_and_the_free_resume(
    tmp_path, monkeypatch, refusal
):
    fleet, path, artifacts, _ = _complete_run(tmp_path, monkeypatch)
    record = artifacts / COMPLETE_FILENAME
    before, launches = record.read_bytes(), fleet.launches()
    fleet.uploads.clear()

    with monkeypatch.context() as refused:
        if refusal == "staging":

            def unstageable(*args, **kwargs):
                raise SimError("unstageable include", code="unstageable")

            refused.setattr(sba, "fleet_netlist", unstageable)
        with pytest.raises(SimError) as exc:
            sim.run_sim(
                path,
                artifacts_dir=str(artifacts),
                submit_only=True,
                max_concurrent_jobs=1 if refusal == "cap" else 6,
            )
    assert exc.value.code == (
        "submit_only_concurrency_cap" if refusal == "cap" else "unstageable"
    )
    assert record.read_bytes() == before
    assert fleet.uploads == [] and fleet.launches() == launches

    resumed = sim.run_sim(path, artifacts_dir=str(artifacts), resume=True)
    assert resumed["status"] == "pass"
    assert fleet.uploads == [] and fleet.launches() == launches


@pytest.mark.parametrize("edit_at", [1, 2], ids=["first-copy", "later-copy"])
def test_changed_upload_copy_keeps_the_record_and_the_free_resume(
    tmp_path, monkeypatch, edit_at
):
    def with_staged_models():
        _write_staged_models(tmp_path)
        path = tmp_path / "req.json"
        request = json.loads(path.read_text())
        request["models"] = {"lib": "models/top.lib"}
        request["corners"] = {"process": ["tt"]}
        request["options"] = {"stage_model_inputs": True}
        path.write_text(json.dumps(request))

    fleet, path, artifacts, _ = _complete_run(
        tmp_path, monkeypatch, prepare=with_staged_models
    )
    record = artifacts / COMPLETE_FILENAME
    before, launches = record.read_bytes(), fleet.launches()
    fleet.uploads.clear()
    model = tmp_path / "models" / "shared.spice"
    original_model = model.read_bytes()
    materialize = sim_batch_transport.stage_job_inputs
    copies = 0

    def edit_before_copy(spec, staging):
        nonlocal copies
        copies += 1
        if copies == edit_at:
            model.write_text(".param shared=2\n")
        return materialize(spec, staging)

    with monkeypatch.context() as edited:
        edited.setattr(sim_batch_transport, "stage_job_inputs", edit_before_copy)
        with pytest.raises(SimError, match="changed after it was checked") as error:
            sim.run_sim(
                path,
                artifacts_dir=str(artifacts),
                submit_only=True,
                max_concurrent_jobs=6,
            )

    assert error.value.code == sb.BATCH_SHARD_MANIFEST_CODE
    assert record.read_bytes() == before
    assert not (artifacts / sb.BATCH_SHARDS_FILENAME).exists()
    assert fleet.uploads == [] and fleet.launches() == launches

    model.write_bytes(original_model)
    resumed = sim.run_sim(path, artifacts_dir=str(artifacts), resume=True)
    assert resumed["status"] == "pass"
    assert resumed["environment"]["resume"]["resumed_corners"] == 30
    assert fleet.uploads == [] and fleet.launches() == launches


@pytest.mark.parametrize("units_per_job", [5, 30], ids=["sharded", "one-job"])
def test_an_admitted_submit_drops_the_superseded_record(
    tmp_path, monkeypatch, units_per_job
):
    fleet, path, artifacts, _ = _complete_run(tmp_path, monkeypatch)
    # The corner-echoing wrapper reads shard uploads only; a submit needs none.
    monkeypatch.setattr(sb, "_run_subprocess", fleet.transport)

    receipt = sim.run_sim(
        path,
        artifacts_dir=str(artifacts),
        submit_only=True,
        max_units_per_job=units_per_job,
        max_concurrent_jobs=6,
    )

    assert receipt["status"] == "submitted"
    assert not (artifacts / COMPLETE_FILENAME).exists()


@pytest.mark.parametrize("operation", ["--submit-only", "--resume", "--attach"])
@pytest.mark.parametrize(
    "job_id",
    [None, "", 17, "two words", "klt-sim-0\n"],
    ids=["null", "empty", "number", "space", "newline"],
)
def test_cli_refuses_a_damaged_recorded_job_id(
    tmp_path, capsys, monkeypatch, job_id, operation
):
    runner, _ = _split_runner(monkeypatch)
    _, cli = _cli_request(tmp_path, split=True)
    submit = [*cli, "--submit-only", "--max-concurrent-jobs", "2"]
    monkeypatch.setenv(sb.MAX_JOB_SECONDS_ENV, "360")
    with monkeypatch.context() as interrupted:
        _launch_dies_on(interrupted, nth=2)
        assert main(submit) == 1
    capsys.readouterr()
    path = tmp_path / "out" / sb.BATCH_SHARDS_FILENAME
    document = json.loads(path.read_text())
    assert [s["state"] for s in document["shards"]][0] == "launched"
    document["shards"][1]["job_id"] = job_id
    path.write_text(json.dumps(document))
    before, calls = path.read_bytes(), len(runner.calls)

    monkeypatch.setenv(sb.MAX_JOB_SECONDS_ENV, "600")
    argv = {
        "--submit-only": submit,
        "--resume": [*cli, "--resume"],
        "--attach": [*cli, "--attach", str(path)],
    }[operation]
    assert main(argv) == 1

    error = _cli_error(capsys)
    assert error["code"] == sb.BATCH_SHARD_MANIFEST_CODE
    assert "invalid recorded job ID" in error["message"]
    assert path.read_bytes() == before
    assert all("get-object" in argv for argv in runner.calls[calls:])


def _serve_uploaded_contracts(monkeypatch):
    """Answer each ``job.json`` read with what that job uploaded, as S3 does."""
    transport = sb._run_subprocess
    uploaded: dict[str, str] = {}

    def serve(argv, timeout_s):
        joined = " ".join(argv)
        if pair := job_upload_of(argv):
            source, key = pair
            uploaded[job_id_of(key)] = Path(source).read_text()
        result = transport(argv, timeout_s)
        if joined.endswith("/job.json -") and job_id_of(argv[-2]) in uploaded:
            return fake_completed(uploaded[job_id_of(argv[-2])])
        return result

    monkeypatch.setattr(sb, "_run_subprocess", serve)
    return uploaded


@pytest.mark.parametrize("state", ["submitted", "pending"])
def test_a_retry_never_launches_an_uploaded_job_over_its_assessed_bound(
    tmp_path, capsys, monkeypatch, state
):
    runner, _ = _split_runner(monkeypatch)
    uploaded = _serve_uploaded_contracts(monkeypatch)
    request, cli = _cli_request(tmp_path)
    original = {"job_timeout_s": 900, "job_ceiling_check": "enforce"}
    request["batch"].update(original)
    Path(cli[1]).write_text(json.dumps(request))
    submit = [*cli, "--submit-only", "--hosts", "2", "--max-concurrent-jobs", "2"]
    monkeypatch.setenv(sb.MAX_JOB_SECONDS_ENV, "1800")
    with monkeypatch.context() as interrupted:
        _launch_dies_on(interrupted, nth=2)
        assert main(submit) == 1
    capsys.readouterr()
    path = tmp_path / "out" / sb.BATCH_SHARDS_FILENAME
    document = json.loads(path.read_text())
    assert [s["state"] for s in document["shards"]] == ["launched", "submitted"]
    # ``pending``: killed between the job.json upload and the map update.
    document["shards"][1]["state"] = state
    path.write_text(json.dumps(document))
    job_id = document["shards"][1]["job_id"]
    before, calls = path.read_bytes(), len(runner.calls)

    def refused():
        assert main(submit) == 1
        assert path.read_bytes() == before
        assert not [
            argv
            for argv in runner.calls[calls:]
            if "--apply" in argv or argv[-1] == "--only-show-errors"
        ]
        return _cli_error(capsys)

    request["batch"]["job_timeout_s"] = 120
    Path(cli[1]).write_text(json.dumps(request))
    monkeypatch.setenv(sb.MAX_JOB_SECONDS_ENV, "240")
    error = refused()
    assert error["code"] == sb.BATCH_JOB_CEILING_CODE
    assert "900s job bound" in error["message"]
    assert "at most 120s" in error["message"]

    request["batch"].update(original)
    Path(cli[1]).write_text(json.dumps(request))
    monkeypatch.setenv(sb.MAX_JOB_SECONDS_ENV, "1800")
    contract, uploaded[job_id] = uploaded[job_id], '{"cmd": "true"}'
    error = refused()
    assert error["code"] == sb.BATCH_SHARD_MANIFEST_CODE
    assert "cannot verify the uploaded job bound" in error["message"]
    assert "states no positive timeout_seconds" in error["message"]

    uploaded[job_id] = contract
    assert main(submit) == 0
    assert json.loads(capsys.readouterr().out)["shards"][1]["job_id"] == job_id
    launched = runner.argvs_matching("launch", "--apply")[-1]
    assert launched[launched.index("--job") + 1] == job_id


@pytest.mark.parametrize("field", ["index", "job_id"])
def test_resume_refuses_ambiguous_rows_before_it_harvests(tmp_path, monkeypatch, field):
    world = _fleet(tmp_path, monkeypatch)
    world.run(submit_only=True)
    document = world.read_map()
    document["shards"][1][field] = document["shards"][0][field]
    world.map_path.write_text(json.dumps(document))
    before = world.map_path.read_bytes()

    with pytest.raises(SimError, match="duplicate shard") as exc:
        world.run(resume=True)

    assert exc.value.code == sb.BATCH_SHARD_MANIFEST_CODE
    assert world.map_path.read_bytes() == before
