"""Request-less ``klt sim --job-status`` (issue #5810): bucket, region, and
profile resolve from the ``KLT_BATCH_*`` environment and the fleet config,
so a status read needs no positional request file. Split out of
``test_sim_batch_async.py`` to keep that file at its file-size ceiling --
the request-form tests stay there."""

from __future__ import annotations

import io
import json
import subprocess
import sys

import pytest

from helpers.subprocess_fakes import fake_completed
from klayout_tools import sim_batch as sb
from klayout_tools import sim_batch_async as sba
from klayout_tools import sim_batch_transport
from klayout_tools.cli import main
from test_sim_batch import (
    FAKE_BUCKET,
    _FakeRunner,
    _install_fake_batch_transport,
    _provision_script,
    _status,
)
from test_sim_batch_async import _setup, _stderr_json

# --------------------------------------------------------------------------- #
# --job-status without a request file (issue #5810): bucket/region/profile
# resolve from the KLT_BATCH_* environment and the fleet config.
# --------------------------------------------------------------------------- #


def _requestless_batch_env(tmp_path, monkeypatch, *, bucket=FAKE_BUCKET):
    """Env-resolution for a request-less ``--job-status``: the fleet stub as
    the provision script (no ``batch-fleet.env`` beside it) plus the bucket
    and region a request would otherwise carry."""
    monkeypatch.setenv(sb.PROVISION_SCRIPT_ENV, str(_provision_script(tmp_path)))
    if bucket is None:
        monkeypatch.delenv(sb.BUCKET_ENV, raising=False)
    else:
        monkeypatch.setenv(sb.BUCKET_ENV, bucket)
    monkeypatch.setenv(sb.REGION_ENV, "us-east-1")


def test_cli_job_status_without_request_matches_the_request_form(
    tmp_path, monkeypatch, capsys
):
    runner = _FakeRunner()
    runner.default = fake_completed(_status("done"))
    _install_fake_batch_transport(monkeypatch, runner=runner)
    path = _setup(tmp_path, monkeypatch, runner)

    assert (
        main(["sim", str(path), "--job-status", "klt-sim-deadbeef", "--format", "json"])
        == 0
    )
    with_request = json.loads(capsys.readouterr().out)

    _requestless_batch_env(tmp_path, monkeypatch)
    assert main(["sim", "--job-status", "klt-sim-deadbeef", "--format", "json"]) == 0
    without_request = json.loads(capsys.readouterr().out)

    assert without_request == with_request
    assert without_request["state"] == "done"
    # A status read launches nothing, whatever resolved the config.
    assert runner.argvs_matching("launch") == []


def test_cli_job_status_without_request_unknown_job_exits_1_with_code(
    tmp_path, monkeypatch, capsys
):
    runner = _FakeRunner()
    runner.queue("status.json", fake_completed("", returncode=1))
    runner.queue("head-object", fake_completed("", returncode=254, stderr="Not Found"))
    _install_fake_batch_transport(monkeypatch, runner=runner)
    _requestless_batch_env(tmp_path, monkeypatch)

    code = main(["sim", "--job-status", "klt-sim-nope", "--format", "json"])

    assert code == 1
    error = _stderr_json(capsys)["error"]
    assert error["code"] == sba.BATCH_JOB_NOT_FOUND_CODE
    # A missing object is not a credential failure: one read, never replayed.
    assert len(runner.argvs_matching("status.json")) == 1


_IMDS_TIMEOUT = fake_completed(
    returncode=255,
    stderr=(
        "Error when retrieving credentials from Ec2InstanceMetadata: Read timeout "
        'on endpoint URL: "http://169.254.169.254/latest/meta-data/iam/'
        'security-credentials/"'
    ),
)


def _credential_runner(tmp_path, monkeypatch, *status_reads):
    """A transport whose first ``status.json`` reads are ``status_reads``, and
    the backoff the client slept between them (issue #10485)."""
    runner = _FakeRunner()
    for read in status_reads:
        runner.queue("status.json", read)
    waits: list[float] = []
    monkeypatch.setattr(sim_batch_transport, "sleep", waits.append)
    _install_fake_batch_transport(monkeypatch, runner=runner)
    _requestless_batch_env(tmp_path, monkeypatch)
    return runner, waits


def test_cli_job_status_replays_a_transient_credential_lookup(
    tmp_path, monkeypatch, capsys
):
    runner, waits = _credential_runner(
        tmp_path, monkeypatch, _IMDS_TIMEOUT, fake_completed(_status("done"))
    )

    assert main(["sim", "--job-status", "klt-sim-deadbeef", "--format", "json"]) == 0

    payload = json.loads(capsys.readouterr().out)
    assert payload["state"] == "done" and payload["terminal"] is True
    assert waits == [1.0] and len(runner.argvs_matching("status.json")) == 2
    # The state is status.json's own: one head-object for the submit token
    # (#10745), and nothing launched.
    assert len(runner.argvs_matching("head-object")) == 1
    assert runner.argvs_matching("launch") == []


def test_cli_job_status_reports_a_persistent_credential_failure_as_one(
    tmp_path, monkeypatch, capsys
):
    runner, waits = _credential_runner(tmp_path, monkeypatch, *[_IMDS_TIMEOUT] * 3)

    code = main(["sim", "--job-status", "klt-sim-deadbeef", "--format", "json"])

    captured = capsys.readouterr()
    error = json.loads(captured.err[captured.err.index("{") :])["error"]
    assert code == 1 and error["code"] == "batch_launch_credentials"
    assert "(status.json)" in error["message"]
    assert "AWS_METADATA_SERVICE_TIMEOUT" in error["message"]
    # Neither "pending" nor "not found": no state is printed and the job.json
    # probe that tells those two apart never runs on an unreadable status.
    assert captured.out == "" and runner.argvs_matching("head-object") == []
    assert waits == [1.0, 2.0] and len(runner.argvs_matching("status.json")) == 3


def test_cli_job_status_without_request_invalid_job_id(tmp_path, monkeypatch, capsys):
    runner = _FakeRunner()
    _install_fake_batch_transport(monkeypatch, runner=runner)
    _requestless_batch_env(tmp_path, monkeypatch)

    code = main(["sim", "--job-status", "../escape", "--format", "json"])

    assert code == 1
    error = _stderr_json(capsys)["error"]
    assert error["code"] == sba.BATCH_JOB_ID_INVALID_CODE
    assert runner.calls == []


def test_cli_job_status_without_request_and_without_bucket_is_the_bucket_error(
    tmp_path, monkeypatch, capsys
):
    """No request file and no bucket in the environment or fleet config: the
    existing job-bucket error (naming all three sources), not the argparse
    'request required' usage error."""
    runner = _FakeRunner()
    _install_fake_batch_transport(monkeypatch, runner=runner)
    _requestless_batch_env(tmp_path, monkeypatch, bucket=None)

    code = main(["sim", "--job-status", "klt-sim-deadbeef", "--format", "json"])

    assert code == 1
    error = _stderr_json(capsys)["error"]
    assert "requires a job bucket" in error["message"]
    assert sb.BUCKET_ENV in error["message"]
    assert runner.calls == []


def test_cli_job_status_without_request_keeps_the_flag_conflicts(
    tmp_path, monkeypatch, capsys
):
    runner = _FakeRunner()
    _install_fake_batch_transport(monkeypatch, runner=runner)
    _requestless_batch_env(tmp_path, monkeypatch)

    assert (
        main(
            [
                "sim",
                "--job-status",
                "klt-sim-deadbeef",
                "--pdk-root",
                str(tmp_path),
                "--format",
                "json",
            ]
        )
        == 2
    )
    error = _stderr_json(capsys)["error"]
    assert "--pdk-root has no effect with --job-status" in error["message"]
    assert runner.calls == []


def test_request_is_still_required_without_job_status(capsys):
    """A bare ``klt sim`` (and ``--op-lint``, which needs the request
    document) is still a usage error naming the missing request."""
    assert main(["sim"]) == 2
    assert "arguments are required: request" in capsys.readouterr().err

    assert main(["sim", "--op-lint"]) == 2
    assert "arguments are required: request" in capsys.readouterr().err


_JOB_ID = "klt-sim-deadbeef"
_IDENTITY = f"s3://{FAKE_BUCKET}/jobs/{_JOB_ID}/outputs/runner_identity.json"
_RECORDED = fake_completed(
    '{"runner_klt_version": "0.10.9", "client_klt_version": "0.11.0"}'
)


@pytest.fixture
def status_runner(tmp_path, monkeypatch):
    _requestless_batch_env(tmp_path, monkeypatch)
    runner = _install_fake_batch_transport(monkeypatch, runner=_FakeRunner())
    runner.queue("head-object", fake_completed('{"Metadata":{"submit-token":"abc"}}'))
    return runner


def _read_status(capsys):
    assert main(["sim", "--job-status", _JOB_ID, "--format", "json"]) == 0
    captured = capsys.readouterr()
    payload = json.loads(captured.out)
    assert payload["schema_version"] == 1
    assert payload["submit_token"] == "abc"
    return payload, captured.err


@pytest.mark.parametrize(("state", "code"), [("done", "0"), ("failed", "87")])
def test_terminal_status_reads_runner_version_without_report(
    status_runner, capsys, state, code
):
    status_runner.queue("status.json", fake_completed(_status(state, exit_code=code)))
    status_runner.queue(_IDENTITY, _RECORDED)

    status, err = _read_status(capsys)

    assert (status["state"], status["exit_code"]) == (state, code)
    assert status["runner_klt_version"] == "0.10.9"
    assert err == ""
    assert len(status_runner.argvs_matching(_IDENTITY, "cp")) == 1
    assert status_runner.argvs_matching("report.json") == []


def test_status_text_shows_the_runner_version(status_runner, capsys):
    status_runner.queue("status.json", fake_completed(_status("done")))
    status_runner.queue(_IDENTITY, _RECORDED)

    assert main(["sim", "--job-status", _JOB_ID, "--format", "text"]) == 0
    assert "runner_klt_version: 0.10.9" in capsys.readouterr().out.splitlines()


@pytest.mark.parametrize(
    "answer",
    [
        fake_completed(
            returncode=1, stderr="fatal error: An error occurred (404): Not Found"
        ),
        fake_completed("broken json"),
        fake_completed("[]"),
        fake_completed('{"client_klt_version": "0.11.0"}'),
        fake_completed('{"runner_klt_version": null}'),
        fake_completed('{"runner_klt_version": 10}'),
        fake_completed('{"runner_klt_version": "  "}'),
        fake_completed(r'{"runner_klt_version": "\ud800"}'),
        fake_completed(r'{"runner_klt_version": "0.10.9\nextra line"}'),
    ],
)
def test_status_omits_unrecorded_runner_version(status_runner, capsys, answer):
    status_runner.queue("status.json", fake_completed(_status("done")))
    status_runner.queue(_IDENTITY, answer)

    status, err = _read_status(capsys)

    assert status["state"] == "done"
    assert "runner_klt_version" not in status
    assert err == ""


@pytest.mark.parametrize("version", [r"\ud800", r"\udc80", r"0.10.9\nextra line"])
def test_status_text_survives_an_unprintable_runner_version(
    status_runner, monkeypatch, version
):
    """``json.loads`` accepts an escaped lone surrogate that stdout cannot
    encode. ``capsys`` would hide that, so print to a real UTF-8 stream."""
    status_runner.queue("status.json", fake_completed(_status("done")))
    status_runner.queue(
        _IDENTITY, fake_completed(f'{{"runner_klt_version": "{version}"}}')
    )
    raw = io.BytesIO()
    stdout = io.TextIOWrapper(raw, encoding="utf-8", errors="surrogateescape")
    monkeypatch.setattr(sys, "stdout", stdout)

    assert main(["sim", "--job-status", _JOB_ID, "--format", "text"]) == 0

    stdout.flush()
    lines = raw.getvalue().decode("utf-8").splitlines()
    assert lines[0] == f"job: {_JOB_ID}  state: done"
    assert "submit_token: abc" in lines
    assert lines[-1] == "instance: c7i.4xlarge (spot, us-east-1)"
    assert not any("runner_klt_version" in line for line in lines)
    assert "extra line" not in lines


@pytest.mark.parametrize(
    "failure",
    [
        fake_completed(returncode=1, stderr=f"AccessDenied on {_IDENTITY}"),
        fake_completed(returncode=1, stderr=f"Throttling on {_IDENTITY}"),
        subprocess.TimeoutExpired(["aws", "s3", "cp", _IDENTITY, "-"], 10),
        OSError(f"could not read {_IDENTITY}"),
        sb.BatchError(f"failed to read {_IDENTITY}"),
    ],
)
def test_failed_identity_read_warns_and_keeps_status(status_runner, capsys, failure):
    status_runner.queue("status.json", fake_completed(_status("failed", exit_code="4")))
    status_runner.queue("outputs/report.json", fake_completed('{"status":"error"}'))
    status_runner.queue(_IDENTITY, failure)

    status, err = _read_status(capsys)

    assert status["state"] == "failed"
    assert status["exit_reason"]["exit_code"] == 4
    assert "runner_klt_version" not in status
    assert "warning" in err and "runner_identity.json" in err and _JOB_ID in err
    assert FAKE_BUCKET not in err


def test_runner_identity_read_propagates_interruption(status_runner):
    status_runner.queue("status.json", fake_completed(_status("done")))
    status_runner.queue(
        _IDENTITY, sb.BatchClientInterrupted("stopped", job_id=_JOB_ID, signum=2)
    )

    with pytest.raises(sb.BatchClientInterrupted):
        sba.read_job_status({}, _JOB_ID)


@pytest.mark.parametrize("state", ["pending", "running"])
def test_nonterminal_status_skips_runner_identity(status_runner, capsys, state):
    answer = (
        fake_completed(returncode=1, stderr="NoSuchKey")
        if state == "pending"
        else fake_completed(_status(state))
    )
    status_runner.queue("status.json", answer)

    status, err = _read_status(capsys)

    assert status["state"] == state
    assert "runner_klt_version" not in status
    assert err == ""
    assert status_runner.argvs_matching("runner_identity.json") == []
