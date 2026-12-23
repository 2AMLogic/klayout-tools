"""Regressions for credential handling in Batch dispatch and collection."""

from __future__ import annotations

import json
import subprocess
from unittest.mock import Mock

import pytest

from helpers.subprocess_fakes import fake_completed
from klayout_tools import (
    sim,
    sim_batch_observer,
    sim_batch_reattach,
    sim_batch_resume,
    sim_batch_transport,
    sim_decks_split,
)
from klayout_tools import sim_batch as sb
from test_sim_batch import (
    _batch_request,
    _FakeRunner,
    _receipt_job_kwargs,
    _shard_resume_fixture,
    _sim_report,
    _status,
    _unlaunch,
    _write_body,
    _write_request,
)
from test_sim_batch_launch_credentials import (
    _install_recording_subprocess,
    _sharded_request,
)
from test_sim_decks_batch_split import _request as _deck_request
from test_sim_decks_batch_split import _run as _run_decks

_IMDS_STDERR = (
    "aws: [ERROR]: Error when retrieving credentials from Ec2InstanceMetadata: "
    "No credentials found in credential_source referenced in profile "
    "batch-runner-submit"
)


def _fail_retrieval(runner, operation, count=1):
    for _ in range(count):
        runner.queue(operation, fake_completed(returncode=255, stderr=_IMDS_STDERR))


@pytest.fixture
def runner(monkeypatch):
    fake = _FakeRunner()
    monkeypatch.setattr(sb, "_run_subprocess", fake)
    monkeypatch.setattr(sim_batch_transport, "sleep", fake.sleep)
    return fake


@pytest.mark.parametrize("operation", ["/inputs", "/job.json", "/outputs/"])
def test_single_job_retries_only_the_failed_transfer(tmp_path, runner, operation):
    runner.default = fake_completed(_status("done"))
    runner.outputs = {"report.json": _sim_report()}
    _fail_retrieval(runner, operation)
    registered = []
    observer = sim_batch_observer.JobObserver(
        label=None, on_job=lambda job: registered.append((job, len(runner.calls)))
    )
    with sim_batch_observer.observe_batch_jobs(observer):
        corners, _, remote = sb._run_batch_job(**_receipt_job_kwargs(tmp_path, runner))

    assert corners[0]["status"] == "pass" and remote["state"] == "done"
    first, second = runner.argvs_matching(operation)
    assert first == second
    assert first[1:5] == [
        "--region",
        "us-east-1",
        "--profile",
        sb.DEFAULT_BATCH_PROFILE,
    ]
    assert runner.sleeps == [1]
    (launch,) = runner.argvs_matching("launch", "--apply")
    assert launch[launch.index("--job") + 1] == "job-1"
    launch_index = runner.calls.index(launch)
    assert registered == [("job-1", launch_index)]
    assert runner.calls[launch_index - 1] == runner.argvs_matching("/job.json")[-1]
    assert launch_index < runner.calls.index(runner.argvs_matching("/outputs/")[0])


@pytest.mark.parametrize("operation", ["/inputs", "/job.json"])
def test_exhausted_upload_never_publishes_or_launches(tmp_path, runner, operation):
    _fail_retrieval(runner, operation, 3)
    registered = []
    observer = sim_batch_observer.JobObserver(label=None, on_job=registered.append)
    with (
        sim_batch_observer.observe_batch_jobs(observer),
        pytest.raises(sb.BatchError) as error,
    ):
        sb._run_batch_job(**_receipt_job_kwargs(tmp_path, runner))

    assert error.value.code == sb.BATCH_LAUNCH_CREDENTIALS_CODE
    assert len(runner.argvs_matching(operation)) == 3 and runner.sleeps == [1, 2]
    assert not registered and not runner.argvs_matching("launch")
    if operation == "/inputs":
        assert not runner.argvs_matching("/job.json")
    assert not (tmp_path / "artifacts" / sb.BATCH_RECEIPT_FILENAME).exists()


@pytest.mark.parametrize(
    "operation, code",
    [
        ("head-object", "batch_launch_credentials"),
        ("/status.json", "batch_launch_credentials"),
        ("/outputs/", "batch_collect_credentials"),
    ],
)
def test_failed_reattach_cannot_authorize_a_replacement(
    tmp_path, runner, operation, code
):
    runner.default = fake_completed(_status("done"))
    _fail_retrieval(runner, operation, 3)
    kwargs = _receipt_job_kwargs(
        tmp_path, runner, attach=True, launch_if_unlaunched=True
    )
    with pytest.raises(sb.BatchError) as error:
        sim_batch_reattach._try_reattach_job(
            lambda: sb._run_batch_job(**kwargs), job_id="job-1"
        )
    assert error.value.code == code
    assert not runner.argvs_matching("--apply") and not runner.argvs_matching("/inputs")


def test_reattach_resubmission_notice_reports_the_download_failure(
    tmp_path, runner, capsys
):
    runner.default = fake_completed(_status("done"))
    runner.queue(
        "/outputs/", fake_completed(returncode=1, stderr="NoSuchKey: lost outputs")
    )
    kwargs = _receipt_job_kwargs(tmp_path, runner, attach=True)
    result = sim_batch_reattach._try_reattach_job(
        lambda: sb._run_batch_job(**kwargs), job_id="job-1"
    )
    assert result is None
    notice = capsys.readouterr().err.split("cannot re-attach batch job")[-1]
    assert "job-1" in notice and "NoSuchKey: lost outputs" in notice
    assert "submitting the request again" in notice and "--attach" not in notice


@pytest.mark.parametrize("deck_list", [False, True], ids=["corners", "decks"])
def test_failed_download_identifies_completed_job(
    tmp_path, monkeypatch, runner, deck_list
):
    runner.default = fake_completed(_status("done"))
    _fail_retrieval(runner, "/outputs/", 3)
    monkeypatch.setattr(sb, "new_job_id", lambda: "job-1")
    if deck_list:
        request = _deck_request(tmp_path, count=1)
    else:
        _write_body(tmp_path)
        request = _batch_request(tmp_path)
    path = str(_write_request(tmp_path, request))
    outdir = str(tmp_path / "out")
    with pytest.raises(sim.SimError) as error:
        sim.run_sim(path, artifacts_dir=outdir)
    assert error.value.code == "batch_collect_credentials"
    message = str(error.value)
    assert (
        "done" in message
        and "klt sim <request> --backend batch --attach job-1" in message
    )
    assert "batch-runner-submit" not in message
    assert len(runner.argvs_matching("--apply")) == 1
    assert len(runner.argvs_matching("/outputs/")) == 3 and runner.sleeps == [1, 2]
    runner.calls.clear()
    if deck_list:
        runner.queue("/inputs/request.json", fake_completed(json.dumps(request)))
        report = json.dumps(
            {"mode": "decks", "units": [{"id": "d0", "status": "pass"}]}
        )
    else:
        report = _sim_report()
    runner.outputs = {"report.json": report}
    _fail_retrieval(runner, "/outputs/")
    collected = sim.run_sim(path, attach_job_id="job-1", artifacts_dir=outdir)
    units = collected["units"] if deck_list else collected["corners"]
    assert [unit["status"] for unit in units] == ["pass"]
    assert not runner.argvs_matching("--apply")
    assert not runner.argvs_matching("/inputs", "--recursive")
    first, second = runner.argvs_matching("/outputs/")
    assert first == second


@pytest.mark.parametrize(
    "stderr, code",
    [
        ("The config profile (invalid) could not be found", "batch_launch_credentials"),
        (
            "CredentialRetrievalError: An error occurred (AccessDenied) when calling "
            "the AssumeRole operation: Access Denied",
            "batch_launch_credentials",
        ),
        ("An error occurred (AccessDenied) when calling the PutObject operation", None),
        (
            "CredentialRetrievalError: Error when retrieving credentials from "
            "custom-process: /bin/sh: helper: command not found",
            "batch_launch_credentials",
        ),
        (
            "CredentialRetrievalError: An error occurred (UnauthorizedException) "
            "when calling the GetRoleCredentials operation: Session is invalid",
            "batch_launch_credentials",
        ),
    ],
)
def test_permanent_upload_failure_stops_immediately(tmp_path, runner, stderr, code):
    runner.default = fake_completed(returncode=255, stderr=stderr)
    with pytest.raises(sb.BatchError) as error:
        sb._run_batch_job(**_receipt_job_kwargs(tmp_path, runner))
    assert error.value.code == code
    assert len(runner.calls) == 1 and runner.sleeps == []


@pytest.mark.parametrize("operation", ["/inputs", "/job.json"])
def test_upload_rechecks_admission_after_backoff(tmp_path, runner, operation):
    from klayout_tools.sim_errors import ShardDispatchClosed

    def admit():
        if runner.sleeps:
            raise ShardDispatchClosed("dispatch closed during backoff")

    _fail_retrieval(runner, operation)
    observer = sim_batch_observer.JobObserver(label=None, admit_dispatch=admit)
    with (
        sim_batch_observer.observe_batch_jobs(observer),
        pytest.raises(ShardDispatchClosed),
    ):
        sb._run_batch_job(**_receipt_job_kwargs(tmp_path, runner))
    assert len(runner.argvs_matching(operation)) == 1
    assert not runner.argvs_matching("--apply")


def test_resume_credential_failure_launches_only_the_recorded_job(
    tmp_path, monkeypatch
):
    runner, fleet, manifest_path = _shard_resume_fixture(tmp_path, monkeypatch)
    fleet()
    job_id = _unlaunch(manifest_path, 1, "submitted")
    runner.calls.clear()
    runner.queue(f"{job_id}/status.json", fake_completed(returncode=1))
    runner.queue(
        f"launch --job {job_id} --apply",
        fake_completed(returncode=255, stderr="Unable to locate credentials"),
    )

    corners, _, environment = fleet(resume=True)

    assert [argv[3] for argv in runner.argvs_matching("launch", "--apply")] == [job_id]
    assert not runner.argvs_matching("/inputs", "--recursive")
    assert [corner["status"] for corner in corners] == [
        "pass",
        "pass",
        "error",
        "error",
    ]
    for corner in corners[2:]:
        (diagnostic,) = corner["diagnostics"]
        assert diagnostic["code"] == "batch_launch_credentials"
        assert corner["engine_exit_code"] is None and corner["runtime_s"] == 0.0
        assert sim_batch_resume._is_unrun_batch_corner(corner)
    assert environment["fleet"][1] is None
    entry = json.loads(manifest_path.read_text())["shards"][1]
    assert entry["job_id"] == job_id and entry["collected_at"] is None


@pytest.mark.parametrize(
    ("overrides", "expected"),
    [({}, ("10", "10")), ({"timeout": "25", "attempts": "4"}, ("25", "4"))],
)
def test_split_decks_use_sharded_metadata_env(
    tmp_path, monkeypatch, overrides, expected
):
    keys = {
        "timeout": "AWS_METADATA_SERVICE_TIMEOUT",
        "attempts": "AWS_METADATA_SERVICE_NUM_ATTEMPTS",
    }
    for option, key in keys.items():
        monkeypatch.delenv(key, raising=False)
        if option in overrides:
            monkeypatch.setenv(key, overrides[option])
    monkeypatch.setenv("AWS_PROFILE", "caller-profile")
    request = _deck_request(
        tmp_path, count=2, max_units_per_job=1, profile="deck-profile"
    )

    record = Mock(return_value=fake_completed())
    real_run = subprocess.run

    def run(argv, **kwargs):
        if argv[0] in ("aws", request["batch"]["provision_script_path"]):
            return record(argv, **kwargs)
        return real_run(argv, **kwargs)

    def collect(_config, _job_id, worker, **_kwargs):
        return {
            "status": "pass",
            "units": [{"id": unit["id"], "status": "pass"} for unit in worker["decks"]],
            # The real collector always reports the job's own block.
            "environment": {"remote": {"provider": "aws-batch-fleet"}},
        }

    monkeypatch.setattr(subprocess, "run", run)
    monkeypatch.setattr(sim_decks_split.sim_decks_collect, "collect", collect)
    report = _run_decks(tmp_path, request)

    assert report["passed"] == 2
    uploads = [call for call in record.call_args_list if "cp" in call.args[0]]
    launches = [call for call in record.call_args_list if "--apply" in call.args[0]]
    assert len(uploads) == 4 and len(launches) == 2
    for call in [*uploads, *launches]:
        argv, env = call.args[0], call.kwargs["env"]
        assert env is not None
        assert tuple(env[key] for key in keys.values()) == expected
        assert env["AWS_PROFILE"] == "caller-profile"
        assert argv[argv.index("--profile") + 1] == "deck-profile"


@pytest.mark.parametrize(
    "stderr",
    [
        'Could not connect to the endpoint URL: "http://[fd00:ec2::254]/latest/api/token"',
        "IMDSv2 token request failed",
        "Failed to retrieve credentials from the EC2 instance metadata service",
        "Failed to get an IMDSv2 token",
        "Unable to reach IMDS.",
    ],
)
def test_metadata_operation_failures_keep_the_imds_diagnostic(stderr):
    assert sim_batch_transport._classify_credential_reason(stderr) == "imds"


@pytest.mark.parametrize(
    "uri",
    [
        "s3://imds-artifacts/job.json",
        "s3://sim-artifacts/instance-metadata/latest/api/token",
        "arn:aws:s3:::sim-artifacts/169.254.169.254/job.json",
    ],
)
def test_resource_names_do_not_make_access_denied_a_credential_failure(uri):
    stderr = f"An error occurred (AccessDenied) when calling PutObject on {uri}"
    assert sim_batch_transport._classify_credential_reason(stderr) is None
    assert sim_batch_transport._classify_launch_failure(stderr, 1) is None


@pytest.mark.parametrize(
    "key",
    ["expiredtoken", "authfailure", "profilenotfound", "nocredentialserror", "run 1"],
)
@pytest.mark.parametrize(
    ("error", "expected"),
    [
        (
            "An error occurred (AccessDenied) when calling the PutObject operation: "
            "Access Denied",
            None,
        ),
        (
            "An error occurred (ExpiredToken) when calling the PutObject operation: "
            "Request rejected",
            "expired_or_invalid",
        ),
        ("Unable to locate credentials", "unresolvable"),
        ("[Errno 13] Permission denied", None),
    ],
)
def test_upload_and_launch_classify_the_diagnostic_after_the_transfer_paths(
    key, error, expected
):
    stderr = (
        f"upload failed: ./inputs/top deck.cir to "
        f"s3://artifacts/{key}/top deck.cir {error}"
    )
    assert sim_batch_transport._classify_credential_reason(stderr) == expected
    code = "batch_launch_credentials" if expected else None
    assert sim_batch_transport._classify_launch_failure(stderr, 1) == code


@pytest.mark.parametrize(
    ("stderr", "expected"),
    [
        ("fatal error: Unable to locate credentials", "unresolvable"),
        (
            "botocore.exceptions.CredentialRetrievalError: provider timed out",
            "retrieval",
        ),
        (
            "No credentials found in credential_source referenced in profile test",
            "retrieval",
        ),
        (
            "download failed: s3://example/job/report file to ./out/report file "
            + _IMDS_STDERR,
            "imds",
        ),
        ("launch: botocore.exceptions.ProfileNotFound: staging", "profile"),
        ("aws: [ERROR]: The provided token has expired", "expired_or_invalid"),
        (
            "An error occurred (AccessDenied): arn:aws:s3:::files/ExpiredToken",
            None,
        ),
        (
            "An error occurred (AccessDenied) when calling the PutObject operation: "
            "Error when retrieving credentials from custom-process",
            None,
        ),
        (
            "botocore.exceptions.CredentialRetrievalError: Error when retrieving "
            "credentials from custom-process: An error occurred (ExpiredToken)",
            "expired_or_invalid",
        ),
        ("launch: cannot open /tmp/NoCredentialsError", None),
        (
            "An error occurred (UnauthorizedException) when calling "
            "the GetObject operation",
            None,
        ),
        ("helper: command not found", None),
    ],
)
def test_wrapped_aws_diagnostics(stderr, expected):
    assert sim_batch_transport._classify_credential_reason(stderr) == expected


_PROCESS_ERROR = (
    "Error when retrieving credentials from custom-process: An error occurred "
    "(AccessDenied) when calling the GetSecretValue operation: Access Denied"
)


@pytest.mark.parametrize(
    ("upload_error", "launch_error", "remedy"),
    [
        (_PROCESS_ERROR, _PROCESS_ERROR, "Verify the AWS profile and credentials"),
        (
            "Credentials were refreshed, but the refreshed credentials "
            "are still expired.",
            "An error occurred (InvalidIdentityToken) when calling the "
            "AssumeRoleWithWebIdentity operation: Token rejected",
            "Refresh the credentials for the configured AWS profile",
        ),
        (
            "An error occurred (AccessDenied) when calling the AssumeRole "
            "operation: Access Denied",
            "An error occurred (AccessDenied) when calling the "
            "AssumeRoleWithWebIdentity operation: Access Denied",
            "Check the configured AWS profile, role trust policy, and permissions",
        ),
    ],
    ids=[
        "nested-provider-error",
        "expired-refresh-and-rejected-web-identity",
        "role-assumption-denied",
    ],
)
def test_sharded_report_keeps_provider_stderr_out_of_failed_corners(
    tmp_path, monkeypatch, upload_error, launch_error, remedy
):
    _write_body(tmp_path)
    sentinel = "private-provider-stderr"
    _install_recording_subprocess(
        monkeypatch,
        fail_upload_shard=1,
        upload_stderr=(
            f"upload failed: job.json to s3://artifacts/job.json {upload_error}\n"
            f"{sentinel}"
        ),
        fail_launch_shard=2,
        launch_stderr=f"fatal error: {launch_error}\n{sentinel}",
        lost_launch_shard=3,
        lost_stderr=(
            "An error occurred (AccessDenied) when calling the PutObject operation: "
            "Access Denied"
        ),
    )
    request = _write_request(tmp_path, _sharded_request(tmp_path, hosts=4))
    report = sim.run_sim(
        str(request), backend="batch", artifacts_dir=str(tmp_path / "out")
    )

    healthy, upload, launch, s3_denial = report["corners"]
    assert healthy["status"] == "pass"
    for corner in (upload, launch):
        (diagnostic,) = corner["diagnostics"]
        assert diagnostic["code"] == "batch_launch_credentials"
        assert remedy in diagnostic["message"]
        assert "--resume" in diagnostic["message"]
    (diagnostic,) = s3_denial["diagnostics"]
    assert diagnostic["code"] == "lost_shard"
    assert "PutObject operation: Access Denied" in diagnostic["message"]
    assert sentinel not in json.dumps(report)
