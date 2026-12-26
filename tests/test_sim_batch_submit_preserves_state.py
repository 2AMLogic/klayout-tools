"""A refused ``--submit-only`` leaves a finished run's completion record, and a
shard map with a damaged job ID never reaches the launcher (issue #11253)."""

from __future__ import annotations

import json

import pytest

from klayout_tools import sim
from klayout_tools import sim_batch as sb
from klayout_tools import sim_batch_async as sba
from klayout_tools.cli import main
from klayout_tools.sim import SimError
from klayout_tools.sim_batch_complete import COMPLETE_FILENAME
from test_sim_batch import _split_runner
from test_sim_batch_async import _launch_dies_on
from test_sim_batch_async_hosts import _cli_error, _cli_request
from test_sim_batch_complete_resume import _complete_run

pytestmark = pytest.mark.usefixtures("bare_name_ngspice_resolution")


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
