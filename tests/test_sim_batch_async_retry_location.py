"""A ``--submit-only`` retry reuses a shard map's jobs only at the batch job
location they were submitted to (issue #11253)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from helpers.subprocess_fakes import fake_completed
from klayout_tools import sim_batch as sb
from klayout_tools.cli import main
from klayout_tools.sim_batch_shards import SUBMIT_ONLY_CONCURRENCY_CAP_CODE
from test_sim_batch import FAKE_BUCKET, _split_runner
from test_sim_batch_async import _launch_dies_on
from test_sim_batch_async_hosts import _cli_error, _cli_request


@pytest.fixture(autouse=True)
def _fleet(monkeypatch):
    for name in (sb.MAX_JOB_SECONDS_ENV, sb.PROVISION_SCRIPT_ENV, sb.BUCKET_ENV):
        monkeypatch.delenv(name, raising=False)
    return _split_runner(monkeypatch)


@pytest.mark.parametrize(
    ("variable", "moved"),
    [
        ("BATCH_JOBS_PREFIX", "jobs-after"),
        (sb.PROFILE_ENV, "another-profile"),
    ],
    ids=["jobs-prefix", "profile"],
)
def test_cli_retry_refuses_a_changed_job_location(
    tmp_path, _fleet, capsys, monkeypatch, variable, moved
):
    runner, _ = _fleet
    _, cli = _cli_request(tmp_path, split=True)
    submit = [*cli, "--submit-only", "--max-concurrent-jobs", "4"]
    fleet_env = tmp_path / "batch-fleet.env"
    fleet_env.write_text('BATCH_JOBS_PREFIX="jobs-before"\n')
    monkeypatch.delenv(sb.PROFILE_ENV, raising=False)
    monkeypatch.setenv(sb.MAX_JOB_SECONDS_ENV, "360")
    with monkeypatch.context() as interrupted:
        _launch_dies_on(interrupted, nth=2)
        assert main(submit) == 1
    capsys.readouterr()
    path = tmp_path / "out" / sb.BATCH_SHARDS_FILENAME
    before, calls = path.read_bytes(), len(runner.calls)

    with monkeypatch.context() as elsewhere:
        if variable == sb.PROFILE_ENV:
            elsewhere.setenv(variable, moved)
        else:
            fleet_env.write_text(f'{variable}="{moved}"\n')
        assert main(submit) == 1
    error = _cli_error(capsys)
    assert error["code"] == sb.BATCH_SHARD_MANIFEST_CODE
    assert "location differs from the map" in error["message"]
    assert path.read_bytes() == before
    assert all("get-object" in argv for argv in runner.calls[calls:])

    fleet_env.write_text('BATCH_JOBS_PREFIX="jobs-before"\n')
    assert main(submit) == 0
    retried = json.loads(capsys.readouterr().out)
    assert retried["jobs_prefix"] == "jobs-before"
    assert [s["job_id"] for s in retried["shards"]] == [
        s["job_id"] for s in json.loads(before)["shards"]
    ]


@pytest.mark.parametrize("pinned", [True, False], ids=["explicit", "from-environment"])
def test_retry_of_a_map_without_a_bucket_identity_confirms_the_bucket(
    tmp_path, _fleet, capsys, monkeypatch, pinned
):
    """Older maps omitted the bucket: an explicit request pins it, otherwise an
    original job must be found where the retry resolves."""
    runner, _ = _fleet
    _, cli = _cli_request(tmp_path, include_batch=pinned)
    monkeypatch.setenv(
        sb.PROVISION_SCRIPT_ENV, str(tmp_path / "batch-fleet-provision.sh")
    )
    monkeypatch.setenv(sb.BUCKET_ENV, FAKE_BUCKET)
    submit = [*cli, "--submit-only", "--hosts", "2"]
    assert main(submit) == 0
    path = Path(json.loads(capsys.readouterr().out)["manifest_path"])
    document = json.loads(path.read_text())
    assert FAKE_BUCKET not in path.read_text()
    del document["bucket_sha256"]
    path.write_text(json.dumps(document))
    before = path.read_bytes()

    monkeypatch.setattr(sb, "job_exists", lambda *args, **kwargs: False)
    assert main(submit) == (0 if pinned else 1)
    if pinned:
        return
    assert "cannot verify the bucket" in _cli_error(capsys)["message"]
    assert path.read_bytes() == before

    def _unreadable(*args, **kwargs):
        raise sb.BatchError("head failed", code="batch_launch_failed")

    monkeypatch.setattr(sb, "job_exists", _unreadable)
    assert main(submit) == 1
    assert "cannot verify jobs" in _cli_error(capsys)["message"]
    assert path.read_bytes() == before


def test_retry_checks_the_cap_before_probing_a_legacy_bucket(
    tmp_path, _fleet, capsys, monkeypatch
):
    runner, _ = _fleet
    _, cli = _cli_request(tmp_path, include_batch=False)
    monkeypatch.setenv(
        sb.PROVISION_SCRIPT_ENV, str(tmp_path / "batch-fleet-provision.sh")
    )
    monkeypatch.setenv(sb.BUCKET_ENV, FAKE_BUCKET)
    submit = [*cli, "--submit-only", "--hosts", "4"]

    def stop_before_upload(*args, **kwargs):
        raise sb.BatchError("submission interrupted before upload")

    with monkeypatch.context() as interrupted:
        interrupted.setattr(sb, "submit_job", stop_before_upload)
        assert main(submit) == 1
    capsys.readouterr()
    path = tmp_path / "out" / sb.BATCH_SHARDS_FILENAME
    document = json.loads(path.read_bytes())
    del document["bucket_sha256"]
    assert [s["state"] for s in document["shards"]] == ["pending"] * 4
    path.write_text(json.dumps(document))
    before, calls = path.read_bytes(), len(runner.calls)

    for _ in range(4):
        runner.queue(
            "head-object",
            fake_completed(
                returncode=254,
                stderr=(
                    "An error occurred (404) when calling the HeadObject operation: "
                    "Not Found"
                ),
            ),
        )
    assert main([*submit, "--max-concurrent-jobs", "1"]) == 1
    error = _cli_error(capsys)
    assert error["code"] == SUBMIT_ONLY_CONCURRENCY_CAP_CODE
    assert "4 batch jobs" in error["message"]
    assert "batch.max_concurrent_jobs = 1" in error["message"]
    assert all("get-object" in argv for argv in runner.calls[calls:])
    assert path.read_bytes() == before

    assert main([*submit, "--max-concurrent-jobs", "4"]) == 1
    assert "cannot verify the bucket" in _cli_error(capsys)["message"]
    assert len(runner.argvs_matching("head-object")) == 4
    assert path.read_bytes() == before


@pytest.mark.parametrize("operation", ["--resume", "--attach"])
def test_collection_refuses_a_moved_bucket_before_using_the_shard_map(
    tmp_path, _fleet, capsys, monkeypatch, operation
):
    runner, _ = _fleet
    _, cli = _cli_request(tmp_path, include_batch=False)
    monkeypatch.setenv(
        sb.PROVISION_SCRIPT_ENV, str(tmp_path / "batch-fleet-provision.sh")
    )
    monkeypatch.setenv(sb.BUCKET_ENV, FAKE_BUCKET)
    submit = [*cli, "--hosts", "2", "--submit-only"]
    assert main(submit) == 0
    receipt = json.loads(capsys.readouterr().out)
    path = Path(receipt["manifest_path"])
    before, calls = path.read_bytes(), len(runner.calls)

    monkeypatch.setenv(sb.BUCKET_ENV, "replacement-bucket")
    collect = ["--attach", str(path)] if operation == "--attach" else ["--resume"]
    assert main([*cli, "--hosts", "2", *collect]) == 1
    error = _cli_error(capsys)
    assert error["code"] == sb.BATCH_SHARD_MANIFEST_CODE
    assert "location differs" in error["message"]
    assert path.read_bytes() == before
    assert all("get-object" in argv for argv in runner.calls[calls:])

    monkeypatch.setenv(sb.BUCKET_ENV, FAKE_BUCKET)
    assert main(submit) == 0
    assert json.loads(capsys.readouterr().out)["shards"] == receipt["shards"]
    assert all("get-object" in argv for argv in runner.calls[calls:])


def test_resume_cannot_pin_a_legacy_maps_bucket_with_an_unverified_request(
    tmp_path, capsys, monkeypatch
):
    request, cli = _cli_request(tmp_path)
    assert main([*cli, "--hosts", "2", "--submit-only"]) == 0
    path = Path(json.loads(capsys.readouterr().out)["manifest_path"])
    document = json.loads(path.read_bytes())
    for key in ("request_sha256", "request_sections", "bucket_sha256"):
        del document[key]
    path.write_text(json.dumps(document))
    before = path.read_bytes()

    request["batch"]["bucket"] = "replacement-bucket"
    Path(cli[1]).write_text(json.dumps(request))
    monkeypatch.setattr(sb, "job_exists", lambda config, job, *, runner=None: False)
    assert main([*cli, "--hosts", "2", "--resume"]) == 1
    assert "cannot verify the bucket" in _cli_error(capsys)["message"]
    assert path.read_bytes() == before
