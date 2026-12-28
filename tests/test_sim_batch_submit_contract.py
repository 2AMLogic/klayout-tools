"""A ``--submit-only`` retry keeps one receipt to one set of execution settings
and staged inputs, and reads uploaded contracts through the checked transport
(issue #11253)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from helpers.subprocess_fakes import fake_completed, job_upload_of
from klayout_tools import sim_batch as sb
from klayout_tools import sim_batch_submit_plan as plan
from klayout_tools import sim_batch_transport
from klayout_tools.cli import main
from test_sim_batch import _split_runner, _write_staged_models, job_id_of
from test_sim_batch_async import _launch_dies_on
from test_sim_batch_async_hosts import _cli_error, _cli_request
from test_sim_batch_fleet_netlist import _shard_transport
from test_sim_batch_submit_preserves_state import _serve_uploaded_contracts

pytestmark = pytest.mark.usefixtures("bare_name_ngspice_resolution")


def _dispatched(runner, since: int) -> list[list[str]]:
    """The uploads and paid launches made after call ``since``."""
    return [
        argv
        for argv in runner.calls[since:]
        if "--apply" in argv or argv[-1] == "--only-show-errors"
    ]


def _launched_jobs(runner) -> list[str]:
    return [
        argv[argv.index("--job") + 1]
        for argv in runner.argvs_matching("launch", "--apply")
    ]


@pytest.mark.parametrize("interrupted_at", ["upload", "launch"])
@pytest.mark.parametrize(
    ("knob", "original", "revised", "field"),
    [
        ("capacity", "on-demand", "spot", "capacity"),
        ("image_profile", "simlong", "sim", "image_profile"),
        ("runner_version_check", "warn", "enforce", "cmd"),
        ("job_timeout_s", 900, 1800, "timeout_seconds"),
    ],
)
def test_a_retry_cannot_revise_the_settings_of_uploaded_jobs(
    tmp_path, capsys, monkeypatch, interrupted_at, knob, original, revised, field
):
    """``upload`` leaves one launched job and a shard that never uploaded;
    ``launch`` leaves the second shard uploaded and unlaunched."""
    runner, _ = _split_runner(monkeypatch)
    uploaded = _serve_uploaded_contracts(monkeypatch)
    monkeypatch.setattr(sb, "job_exists", lambda config, job, **kwargs: job in uploaded)
    monkeypatch.delenv(sb.MAX_JOB_SECONDS_ENV, raising=False)
    request, cli = _cli_request(tmp_path)
    (tmp_path / "batch-fleet.env").write_text("BATCH_SIMLONG_MAX_JOB_SECONDS=7200\n")
    request["batch"][knob] = original
    Path(cli[1]).write_text(json.dumps(request))
    submit = [*cli, "--submit-only", "--max-concurrent-jobs", "2"]
    with monkeypatch.context() as interrupted:
        if interrupted_at == "launch":
            _launch_dies_on(interrupted, nth=2)
        else:
            submit_job = sb.submit_job

            def first_upload_only(*args, **kwargs):
                if uploaded:
                    raise sb.BatchError("interrupted before second upload")
                submit_job(*args, **kwargs)

            interrupted.setattr(sb, "submit_job", first_upload_only)
        assert main([*submit, "--max-units-per-job", "2"]) == 1
    capsys.readouterr()
    path = tmp_path / "out" / sb.BATCH_SHARDS_FILENAME
    before, calls = path.read_bytes(), len(runner.calls)
    jobs = [entry["job_id"] for entry in json.loads(before)["shards"]]

    # Raising the split size alone is admissible, so it rides along.
    retry = [*submit, "--max-units-per-job", "4"]
    request["batch"][knob] = revised
    Path(cli[1]).write_text(json.dumps(request))
    assert main(retry) == 1
    error = _cli_error(capsys)
    assert error["code"] == sb.BATCH_SHARD_MANIFEST_CODE
    assert f"changes job.json field(s) {field}," in error["message"]
    assert path.read_bytes() == before
    assert _dispatched(runner, calls) == []

    request["batch"][knob] = original
    Path(cli[1]).write_text(json.dumps(request))
    assert main(retry) == 0
    receipt = json.loads(capsys.readouterr().out)
    assert [shard["job_id"] for shard in receipt["shards"]] == jobs
    assert _launched_jobs(runner) == jobs
    # Existing jobs retain the original digest. A job uploaded on the retry
    # gets its new request digest and its slot in the recovered two-shard plan.
    original_digest = json.loads(before)["request_sha256"]
    assert original_digest != receipt["request_sha256"]
    for argv in runner.calls:
        if pair := job_upload_of(argv):
            index = jobs.index(job_id_of(pair[1]))
            digest = (
                receipt["request_sha256"]
                if index == 1 and interrupted_at == "upload"
                else original_digest
            )
            assert argv[argv.index("--metadata") + 1] == (
                f"request-sha256={digest},unit-count=2,shard-index={index},shard-count=2"
            )


@pytest.mark.parametrize("state", ["submitted", "pending"])
@pytest.mark.parametrize("body", ["", '{"cmd": "tr'], ids=["empty", "truncated"])
def test_a_retry_uploads_again_a_never_launched_job_with_no_usable_document(
    tmp_path, capsys, monkeypatch, state, body
):
    runner, _ = _split_runner(monkeypatch)
    uploaded = _serve_uploaded_contracts(monkeypatch)
    monkeypatch.setattr(sb, "job_exists", lambda config, job, **kwargs: job in uploaded)
    monkeypatch.delenv(sb.MAX_JOB_SECONDS_ENV, raising=False)
    _, cli = _cli_request(tmp_path)
    submit = [*cli, "--submit-only", "--hosts", "2", "--max-concurrent-jobs", "2"]
    with monkeypatch.context() as interrupted:
        _launch_dies_on(interrupted, nth=2)
        assert main(submit) == 1
    capsys.readouterr()
    path = tmp_path / "out" / sb.BATCH_SHARDS_FILENAME
    document = json.loads(path.read_text())
    assert [s["state"] for s in document["shards"]] == ["launched", "submitted"]
    document["shards"][1]["state"] = state
    path.write_text(json.dumps(document))
    jobs = [entry["job_id"] for entry in document["shards"]]
    original, uploaded[jobs[1]] = uploaded[jobs[1]], body
    calls = len(runner.calls)

    assert main(submit) == 0

    captured = capsys.readouterr()
    assert [s["job_id"] for s in json.loads(captured.out)["shards"]] == jobs
    assert "uploading it again" in captured.err
    assert json.loads(uploaded[jobs[1]]) == json.loads(original)
    republished = [
        job_id_of(pair[1])
        for argv in _dispatched(runner, calls)
        if (pair := job_upload_of(argv))
    ]
    assert republished == [jobs[1]]
    assert _launched_jobs(runner)[-1] == jobs[1]


def test_a_revised_retry_refuses_a_launched_job_with_no_usable_document(
    tmp_path, capsys, monkeypatch
):
    runner, _ = _split_runner(monkeypatch)
    uploaded = _serve_uploaded_contracts(monkeypatch)
    monkeypatch.delenv(sb.MAX_JOB_SECONDS_ENV, raising=False)
    request, cli = _cli_request(tmp_path)
    submit = [*cli, "--submit-only", "--hosts", "2", "--max-concurrent-jobs", "2"]
    assert main(submit) == 0
    capsys.readouterr()
    path = tmp_path / "out" / sb.BATCH_SHARDS_FILENAME
    before, calls = path.read_bytes(), len(runner.calls)
    uploaded[json.loads(before)["shards"][0]["job_id"]] = ""
    request["batch"]["capacity"] = "on-demand"
    Path(cli[1]).write_text(json.dumps(request))

    assert main(submit) == 1

    error = _cli_error(capsys)
    assert error["code"] == sb.BATCH_SHARD_MANIFEST_CODE
    assert "its job.json is not a JSON object" in error["message"]
    assert "retry once" not in error["message"]
    assert path.read_bytes() == before
    assert _dispatched(runner, calls) == []


@pytest.mark.parametrize("persistent", [False, True], ids=["transient", "persistent"])
def test_a_retry_reads_uploaded_contracts_with_credential_retries(
    tmp_path, capsys, monkeypatch, persistent
):
    runner, _ = _split_runner(monkeypatch)
    _serve_uploaded_contracts(monkeypatch)
    monkeypatch.delenv(sb.MAX_JOB_SECONDS_ENV, raising=False)
    monkeypatch.setattr(sim_batch_transport, "sleep", lambda seconds: None)
    _, cli = _cli_request(tmp_path)
    submit = [*cli, "--submit-only", "--hosts", "2", "--max-concurrent-jobs", "2"]
    with monkeypatch.context() as interrupted:
        _launch_dies_on(interrupted, nth=2)
        assert main(submit) == 1
    capsys.readouterr()
    path = tmp_path / "out" / sb.BATCH_SHARDS_FILENAME
    before, calls = path.read_bytes(), len(runner.calls)
    job_id = json.loads(before)["shards"][1]["job_id"]
    transport, reads = sb._run_subprocess, []

    def no_credentials(argv, timeout_s):
        if " ".join(argv).endswith("/job.json -"):
            reads.append(job_id_of(argv[-2]))
            if persistent or len(reads) == 1:
                return fake_completed(
                    returncode=255,
                    stderr=(
                        "Error when retrieving credentials from imds: Read "
                        "timeout on endpoint URL: "
                        '"http://169.254.169.254/latest/meta-data/"'
                    ),
                )
        return transport(argv, timeout_s)

    monkeypatch.setattr(sb, "_run_subprocess", no_credentials)

    assert main(submit) == (1 if persistent else 0)

    assert set(reads) == {job_id} and len(reads) > 1
    if persistent:
        assert _cli_error(capsys)["code"] == sb.BATCH_LAUNCH_CREDENTIALS_CODE
        assert path.read_bytes() == before
        assert _dispatched(runner, calls) == []
    else:
        assert _launched_jobs(runner)[-1] == job_id


@pytest.mark.parametrize("rows", ["recorded", "legacy", "fresh"])
def test_an_edit_between_two_input_reads_never_splits_model_revisions(
    tmp_path, capsys, monkeypatch, rows
):
    """``recorded`` retries a plan that holds both input digests, ``legacy``
    one whose unuploaded row has none, and ``fresh`` has no plan yet."""
    runner, uploads = _shard_transport(monkeypatch)
    request, cli = _cli_request(tmp_path, split=True)
    _write_staged_models(tmp_path)
    request["models"] = {"lib": "models/top.lib"}
    request["corners"]["process"] = ["tt"]
    request["options"]["stage_model_inputs"] = True
    Path(cli[1]).write_text(json.dumps(request))
    submit = [*cli, "--submit-only", "--max-concurrent-jobs", "2"]
    monkeypatch.setenv(sb.MAX_JOB_SECONDS_ENV, "360")
    monkeypatch.setattr(sb, "job_exists", lambda config, job, **kwargs: job in uploads)
    model = tmp_path / "models" / "shared.spice"
    model_bytes = model.read_bytes()
    path = tmp_path / "out" / sb.BATCH_SHARDS_FILENAME
    if rows != "fresh":
        with monkeypatch.context() as interrupted:
            submit_job = sb.submit_job

            def first_upload_only(*args, **kwargs):
                if uploads:
                    raise sb.BatchError("interrupted before second upload")
                submit_job(*args, **kwargs)

            interrupted.setattr(sb, "submit_job", first_upload_only)
            assert main(submit) == 1
        capsys.readouterr()
        if rows == "legacy":
            document = json.loads(path.read_text())
            del document["shards"][1]["inputs_sha256"]
            path.write_text(json.dumps(document))
    before = path.read_bytes() if path.exists() else None
    calls = len(runner.calls)

    with monkeypatch.context() as edited:
        seal = plan.seal_shard_inputs

        def seal_then_edit(spec):
            sealed = seal(spec)
            model.write_bytes(b".param shared=2\n")
            return sealed

        edited.setattr(plan, "seal_shard_inputs", seal_then_edit)
        assert main(submit) == 1
    error = _cli_error(capsys)
    assert error["code"] == sb.BATCH_SHARD_MANIFEST_CODE
    assert "cannot verify the staged inputs" in error["message"]
    assert (path.read_bytes() if path.exists() else None) == before
    assert _dispatched(runner, calls) == []

    model.write_bytes(model_bytes)
    assert main(submit) == 0
    jobs = [s["job_id"] for s in json.loads(capsys.readouterr().out)["shards"]]
    assert [uploads[job][1]["shared.spice"] for job in jobs] == [model_bytes] * 2
