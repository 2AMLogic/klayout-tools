"""The ``job.json`` existence probe behind ``--attach`` and shard-resume
reconciliation (issue #5613): one ``head-object`` probe where a 404 means "no
such job" and every other failure is a transport error, never "never
submitted". Kept apart from test_sim_batch.py, which sits at its size ceiling."""

from __future__ import annotations

import json
import subprocess

import pytest

from helpers.subprocess_fakes import fake_completed
from klayout_tools import sim, sim_batch_reattach, sim_batch_transport
from klayout_tools import sim_batch as sb
from test_sim_batch import (
    _attach,
    _config,
    _FakeRunner,
    _poll_with_clock,
    _receipt_job_kwargs,
    _split_runner,
    _status,
)
from test_sim_batch_async import _launch_dies_on, _submit_shards

_ACCESS_DENIED = (
    "An error occurred (AccessDenied) when calling the HeadObject operation: "
    "Access Denied"
)
_THROTTLED = (
    "An error occurred (SlowDown) when calling the HeadObject operation "
    "(reached max retries: 4): Please reduce your request rate."
)
_EXPIRED = "An error occurred (ExpiredToken): The provided token has expired."
_EXPIRED_GET_OBJECT = (
    "An error occurred (ExpiredToken) when calling the GetObject operation"
)


@pytest.fixture
def runner(monkeypatch):
    fake = _FakeRunner()
    monkeypatch.setattr(sim_batch_transport, "sleep", fake.sleep)
    return fake


@pytest.mark.parametrize("stderr", [_ACCESS_DENIED, _THROTTLED])
def test_attach_reports_a_non_404_probe_failure_as_a_transport_error(tmp_path, stderr):
    runner = _FakeRunner()
    runner.queue("job.json", fake_completed(returncode=255, stderr=stderr))

    with pytest.raises(sb.BatchError) as excinfo:
        _attach(tmp_path, runner)

    assert stderr in str(excinfo.value)
    assert "never submitted" not in str(excinfo.value)
    assert excinfo.value.code != sb.BATCH_UNKNOWN_JOB_CODE
    assert runner.argvs_matching("status.json") == []
    assert runner.argvs_matching("launch") == []


def test_attach_reports_expired_probe_credentials_with_a_refresh_hint(tmp_path):
    runner = _FakeRunner()
    runner.queue("job.json", fake_completed(returncode=255, stderr=_EXPIRED))

    with pytest.raises(sb.BatchError) as excinfo:
        _attach(tmp_path, runner)

    assert excinfo.value.code == sb.BATCH_LAUNCH_CREDENTIALS_CODE
    message = str(excinfo.value)
    assert "Refresh the credentials for the configured AWS profile" in message
    assert _EXPIRED not in message
    assert "never submitted" not in message
    assert runner.argvs_matching("status.json") == []
    assert runner.argvs_matching("launch") == []


def test_expired_credentials_on_prelaunch_status_probe_stop_reattach(tmp_path, runner):
    runner.queue(
        "/status.json", fake_completed(returncode=255, stderr=_EXPIRED_GET_OBJECT)
    )
    kwargs = _receipt_job_kwargs(
        tmp_path, runner, attach=True, launch_if_unlaunched=True
    )
    with pytest.raises(sb.BatchError) as error:
        sim_batch_reattach._try_reattach_job(
            lambda: sb._run_batch_job(**kwargs), job_id="job-1"
        )
    assert error.value.code == sb.BATCH_LAUNCH_CREDENTIALS_CODE
    assert len(runner.argvs_matching("/status.json")) == 1
    assert not runner.argvs_matching("--apply") and not runner.argvs_matching("/inputs")


@pytest.fixture(
    params=[
        "Error when retrieving credentials from Ec2InstanceMetadata",
        _EXPIRED_GET_OBJECT,
    ],
    ids=["imds", "expired"],
)
def failed_read(request):
    return fake_completed(returncode=255, stderr=request.param)


def test_poll_retries_credential_read_on_its_own_clock(tmp_path, runner, failed_read):
    runner.queue("status.json", fake_completed(_status("running")))
    runner.queue("status.json", failed_read)
    runner.queue("status.json", fake_completed(_status("done")))
    result = _poll_with_clock(tmp_path, runner, poll_timeout_s=20)
    assert result["state"] == "done"
    assert len(runner.argvs_matching("status.json")) == 3 and runner.sleeps == []


def test_unreadable_poll_preserves_interrupted_clock(tmp_path, runner, failed_read):
    runner.queue("status.json", fake_completed(_status("interrupted")))
    runner.queue("status.json", failed_read)
    runner.queue("status.json", failed_read)
    runner.queue("status.json", fake_completed(_status("interrupted")))
    with pytest.raises(sb.BatchJobInterrupted) as error:
        _poll_with_clock(tmp_path, runner, interrupted_grace_s=20)
    assert error.value.last_state == "interrupted" and error.value.interrupted_s == 30
    assert len(runner.argvs_matching("status.json")) == 4 and runner.sleeps == []


def test_persistent_credential_failure_respects_poll_timeout(
    tmp_path, runner, failed_read
):
    runner.default = failed_read
    with pytest.raises(sb.BatchPollTimeout) as error:
        _poll_with_clock(tmp_path, runner, poll_timeout_s=20)
    assert error.value.last_state is None
    assert len(runner.argvs_matching("status.json")) == 3 and runner.sleeps == []


@pytest.mark.parametrize(
    "stderr",
    [
        "404",
        "404 Not Found",
        "NoSuchKey",
        "aws: [ERROR]: An error occurred (404) when calling the HeadObject operation "
        "(reached max retries: 0): Not Found",
        "An error occurred (NotFound) when calling the HeadObject operation: Not Found",
        "An error occurred (404) when calling the HeadObject operation: Not Found",
        "An error occurred (NoSuchKey) when calling the HeadObject operation",
    ],
)
def test_attach_still_reports_a_404_as_an_unknown_job(tmp_path, stderr):
    runner = _FakeRunner()
    runner.queue("job.json", fake_completed(returncode=254, stderr=stderr))

    with pytest.raises(sb.BatchError, match="never submitted") as excinfo:
        _attach(tmp_path, runner)

    assert excinfo.value.code == sb.BATCH_UNKNOWN_JOB_CODE


@pytest.mark.parametrize("job_id", ["a" * 32, "a" * 12 + "404" + "a" * 17])
def test_job_id_in_connection_error_does_not_imply_a_missing_object(tmp_path, job_id):
    detail = (
        "aws: [ERROR]: Connect timeout on endpoint URL: "
        f'"http://127.0.0.1:8080/example/jobs/{job_id}/job.json"'
    )
    runner = _FakeRunner()
    runner.queue("job.json", fake_completed(returncode=255, stderr=detail))
    with pytest.raises(sb.BatchError) as error:
        sb.job_exists(_config(tmp_path), job_id, runner=runner)
    assert detail in str(error.value)


def test_job_exists_uses_the_service_code_even_when_detail_mentions_a_missing_key(
    tmp_path,
):
    detail = "An error occurred (403) when calling the HeadObject operation: Not Found"
    runner = _FakeRunner()
    runner.queue("job.json", fake_completed(returncode=254, stderr=detail))
    with pytest.raises(sb.BatchError) as error:
        sb.job_exists(_config(tmp_path), "job-1", runner=runner)
    assert detail in str(error.value)


def test_job_exists_probes_with_head_object_not_a_body_download(tmp_path):
    runner = _FakeRunner()

    assert sb.job_exists(_config(tmp_path), "job-1", runner=runner) is True

    (argv,) = runner.calls
    assert argv[argv.index("s3api") + 1] == "head-object"
    assert argv[argv.index("--key") + 1] == "jobs/job-1/job.json"
    assert "cp" not in argv


def test_job_exists_probe_is_bounded_to_a_metadata_lookup(tmp_path):
    seen: list[float] = []

    def run(argv, timeout_s):
        seen.append(timeout_s)
        return fake_completed()

    sb.job_exists(_config(tmp_path), "job-1", runner=run)

    assert seen == [60.0]


@pytest.mark.parametrize("stdout", ["", "not json", "[1, 2]"])
def test_job_exists_counts_any_successful_head_as_existing(tmp_path, stdout):
    runner = _FakeRunner()
    runner.default = fake_completed(stdout)

    assert sb.job_exists(_config(tmp_path), "job-1", runner=runner) is True


@pytest.mark.parametrize(
    "error",
    [subprocess.TimeoutExpired(cmd="aws", timeout=60.0), OSError("aws not found")],
)
def test_job_exists_raises_on_a_probe_timeout_or_spawn_failure(tmp_path, error):
    runner = _FakeRunner()
    runner.queue("job.json", error)

    with pytest.raises(sb.BatchError, match="job.json"):
        sb.job_exists(_config(tmp_path), "job-1", runner=runner)


def test_shard_resume_does_not_resubmit_a_pending_shard_on_a_throttled_probe(
    tmp_path, monkeypatch
):
    """A throttled ``job.json`` probe is no evidence the upload never happened:
    treating it as absent would mint a second, billed submission."""
    _split_runner(monkeypatch)
    monkeypatch.delenv(sb.MAX_JOB_SECONDS_ENV, raising=False)
    _launch_dies_on(monkeypatch, nth=2)
    with pytest.raises(sim.SimError):
        _submit_shards(tmp_path)
    path = tmp_path / "artifacts" / sb.BATCH_SHARDS_FILENAME
    before = json.loads(path.read_text())["shards"]
    assert [e["state"] for e in before] == ["launched", "submitted", "pending"]

    monkeypatch.undo()
    runner, _ = _split_runner(monkeypatch)
    monkeypatch.delenv(sb.MAX_JOB_SECONDS_ENV, raising=False)
    submits: list[str] = []
    real_submit = sb.submit_job

    def _spy(config, job_id, spec, **kwargs):
        submits.append(job_id)
        return real_submit(config, job_id, spec, **kwargs)

    monkeypatch.setattr(sb, "submit_job", _spy)
    runner.queue("job.json", fake_completed(returncode=254, stderr=_THROTTLED))

    with pytest.raises(sim.SimError, match="SlowDown") as excinfo:
        _submit_shards(tmp_path)

    assert "never submitted" not in str(excinfo.value)
    assert submits == []
    # Shard 1 is legitimately launched on the way; the pending shard is untouched.
    after = json.loads(path.read_text())["shards"]
    assert after[2] == before[2]
    assert after[2]["state"] == "pending"
