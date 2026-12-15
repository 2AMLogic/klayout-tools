"""Regressions for credential handling in sharded Batch dispatch."""

from __future__ import annotations

import json
import subprocess
from unittest.mock import Mock

import pytest

from helpers.subprocess_fakes import fake_completed
from klayout_tools import sim, sim_batch_resume, sim_batch_transport, sim_decks_split
from test_sim_batch import _shard_resume_fixture, _unlaunch, _write_body, _write_request
from test_sim_batch_launch_credentials import (
    _install_recording_subprocess,
    _sharded_request,
)
from test_sim_decks_batch_split import _request as _deck_request
from test_sim_decks_batch_split import _run as _run_decks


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
            result = record(argv, **kwargs)
            if argv[-1] == "-" and argv[-2].endswith("/status.json"):
                return fake_completed(
                    returncode=1,
                    stderr=(
                        "An error occurred (NoSuchKey) when calling the "
                        "GetObject operation"
                    ),
                )
            return result
        return real_run(argv, **kwargs)

    def collect(_config, _job_id, worker, **_kwargs):
        return {
            "status": "pass",
            "units": [{"id": unit["id"], "status": "pass"} for unit in worker["decks"]],
        }

    monkeypatch.setattr(subprocess, "run", run)
    monkeypatch.setattr(sim_decks_split.sim_decks_collect, "collect", collect)
    report = _run_decks(tmp_path, request)

    assert report["passed"] == 2
    uploads = [
        call for call in record.call_args_list if "--only-show-errors" in call.args[0]
    ]
    status_reads = [
        call
        for call in record.call_args_list
        if call.args[0][-1] == "-" and call.args[0][-2].endswith("/status.json")
    ]
    launches = [call for call in record.call_args_list if "--apply" in call.args[0]]
    assert len(uploads) == 4 and len(status_reads) == len(launches) == 2
    for call in [*uploads, *status_reads, *launches]:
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
    assert sim_batch_transport._classify_upload_failure(stderr, 1) is None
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
    assert sim_batch_transport._classify_upload_failure(stderr, 1) == code
    assert sim_batch_transport._classify_launch_failure(stderr, 1) == code


@pytest.mark.parametrize(
    ("stderr", "expected"),
    [
        ("fatal error: Unable to locate credentials", "unresolvable"),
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
            "unresolvable",
        ),
        ("launch: cannot open /tmp/NoCredentialsError", None),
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
