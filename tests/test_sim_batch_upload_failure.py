"""The opt-in local record of a batch upload that failed before launch (issue
#12372, `src/klayout_tools/sim_batch_upload_failure.py`). Every test injects
the fake command runner from `test_sim_batch.py`; nothing here reaches `aws`
or S3."""

from __future__ import annotations

import json
import re
import subprocess
from datetime import datetime
from pathlib import Path

import pytest

from helpers.subprocess_fakes import fake_completed
from klayout_tools import _batch_common, sim_batch_transport
from klayout_tools import sim_batch_launch_process as launch_process
from klayout_tools import sim_batch_upload_failure as failure
from klayout_tools.cli import main
from klayout_tools.sim_batch_contract import BatchClientInterrupted, BatchError
from klayout_tools.sim_batch_ledger import LEDGER_ENV, LEDGER_FILENAME
from test_sim_batch import (
    _batch_request,
    _FakeRunner,
    _install_fake_batch_transport,
    _write_body,
    _write_request,
)

_PROFILE_STDERR = "The config profile (nope) could not be found"
_RETRIEVAL_STDERR = "CredentialRetrievalError: provider timed out"
_UNCLASSIFIED_STDERR = "upload failed: Connection was closed"


@pytest.fixture
def records(tmp_path, monkeypatch):
    """The enabled handoff directory, and an enabled publication ledger."""
    directory = tmp_path / "failures"
    ledger = tmp_path / "ledger"
    directory.mkdir()
    ledger.mkdir()
    monkeypatch.setenv(failure.FAILURE_DIR_ENV, str(directory))
    monkeypatch.setenv(LEDGER_ENV, str(ledger))
    return directory


@pytest.fixture
def runner(monkeypatch):
    fake = _FakeRunner()
    _install_fake_batch_transport(monkeypatch, runner=fake)
    monkeypatch.setattr(sim_batch_transport, "sleep", fake.sleep)
    monkeypatch.setattr(
        _batch_common, "make_job_id", lambda kind: f"klt-{kind}-0123456789ab"
    )
    return fake


def _submit(tmp_path, capsys, **request_overrides):
    """``klt sim --backend batch --submit-only``: exit code and stderr."""
    _write_body(tmp_path)
    path = _write_request(tmp_path, _batch_request(tmp_path, **request_overrides))
    argv = ["sim", str(path), "--backend", "batch", "--submit-only"]
    code = main([*argv, "-o", str(tmp_path / "out"), "--format", "json"])
    return code, capsys.readouterr().err


def _error(stderr):
    return json.loads(stderr[stderr.index("{") :])["error"]


def _read(directory: Path) -> list[dict]:
    path = directory / failure.FAILURE_FILENAME
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text().splitlines()]


def _queue(runner, operation, stderr, count=1):
    for _ in range(count):
        runner.queue(operation, fake_completed(returncode=255, stderr=stderr))


def _attempts(runner):
    """Input copies, job document copies and launcher calls made."""
    return tuple(
        len(runner.argvs_matching(needle))
        for needle in ("/inputs", "/job.json", "--apply")
    )


def _published(tmp_path):
    path = tmp_path / "ledger" / LEDGER_FILENAME
    return len(path.read_text().splitlines()) if path.exists() else 0


@pytest.mark.parametrize(
    ("operation", "stderr", "count", "stage", "reason", "attempts"),
    [
        ("/inputs", _PROFILE_STDERR, 1, "inputs", "missing_profile", (1, 0, 0)),
        ("/job.json", _PROFILE_STDERR, 1, "job_document", "missing_profile", (1, 1, 0)),
        (
            "/inputs",
            _RETRIEVAL_STDERR,
            3,
            "inputs",
            "credential_retrieval_failed",
            (3, 0, 0),
        ),
        (
            "/job.json",
            _RETRIEVAL_STDERR,
            3,
            "job_document",
            "credential_retrieval_failed",
            (1, 3, 0),
        ),
        ("/inputs", _UNCLASSIFIED_STDERR, 1, "inputs", "transfer_failed", (1, 0, 0)),
    ],
    ids=[
        "inputs-missing-profile",
        "job-document-missing-profile",
        "inputs-retries-exhausted",
        "job-document-retries-exhausted",
        "inputs-unclassified",
    ],
)
def test_failed_upload_writes_one_record(
    tmp_path, capsys, records, runner, operation, stderr, count, stage, reason, attempts
):
    _queue(runner, operation, stderr, count)

    code, _ = _submit(tmp_path, capsys)

    assert code == 1
    assert _attempts(runner) == attempts
    assert _published(tmp_path) == 0
    (record,) = _read(records)
    assert set(record) == {"schema_version", "failed_at", "job_id", "stage", "reason"}
    assert record["schema_version"] == 1
    assert (record["stage"], record["reason"]) == (stage, reason)
    datetime.strptime(record["failed_at"], "%Y-%m-%dT%H:%M:%SZ")
    # The ID the transfer used: the destination of the copy that failed.
    destination = f"/jobs/{record['job_id']}/"
    assert destination in " ".join(runner.argvs_matching(operation)[-1])


@pytest.mark.parametrize("operation", ["/inputs", "/job.json"])
def test_successful_retry_records_nothing(tmp_path, capsys, records, runner, operation):
    _queue(runner, operation, _RETRIEVAL_STDERR)

    code, _ = _submit(tmp_path, capsys)

    assert code == 0
    assert _attempts(runner) == ((2, 1, 1) if operation == "/inputs" else (1, 2, 1))
    assert _published(tmp_path) == 1
    assert _read(records) == []


def test_launcher_failure_records_nothing(tmp_path, capsys, records, runner):
    runner.queue("--apply", fake_completed(returncode=76, stderr="limit reached"))

    code, stderr = _submit(tmp_path, capsys)

    assert code == 1
    assert _error(stderr)["code"] == "batch_launch_attempts_exhausted"
    assert _attempts(runner) == (1, 1, 1)
    assert _published(tmp_path) == 1
    assert _read(records) == []


@pytest.mark.parametrize("value", [None, "  "], ids=["unset", "blank"])
def test_disabled_handoff_writes_nothing(
    tmp_path, monkeypatch, capsys, records, runner, value
):
    if value is None:
        monkeypatch.delenv(failure.FAILURE_DIR_ENV)
    else:
        monkeypatch.setenv(failure.FAILURE_DIR_ENV, value)
    monkeypatch.chdir(tmp_path)
    _queue(runner, "/inputs", _PROFILE_STDERR)

    code, _ = _submit(tmp_path, capsys)

    assert code == 1
    assert list(tmp_path.rglob(failure.FAILURE_FILENAME)) == []


@pytest.mark.parametrize("operation", ["/inputs", "/job.json"])
@pytest.mark.parametrize("obstacle", ["missing", "file", "record_is_a_directory"])
def test_unwritable_destination_leaves_the_error_unchanged(
    tmp_path, monkeypatch, capsys, records, runner, operation, obstacle
):
    _queue(runner, operation, _PROFILE_STDERR)
    expected = _submit(tmp_path, capsys)
    assert len(_read(records)) == 1

    destination = tmp_path / "unwritable"
    if obstacle == "file":
        destination.write_text("")
    elif obstacle == "record_is_a_directory":
        (destination / failure.FAILURE_FILENAME).mkdir(parents=True)
    monkeypatch.setenv(failure.FAILURE_DIR_ENV, str(destination))
    _queue(runner, operation, _PROFILE_STDERR)

    assert _submit(tmp_path, capsys) == expected
    assert expected[0] == 1
    assert _error(expected[1])["code"] == "batch_launch_credentials"
    assert len(_read(records)) == 1


def test_record_carries_no_run_text(tmp_path, monkeypatch, capsys, records, runner):
    sentinel = "S3NTINEL"
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", f"{sentinel}-secret")
    workdir = tmp_path / f"{sentinel}-path"
    workdir.mkdir()
    request = _batch_request(workdir)
    request["batch"].update(bucket=f"{sentinel}-bucket", profile=f"{sentinel}-profile")
    (workdir / "body.spice").write_text(
        f"* {sentinel}-netlist\nVdd vdd 0 DC 1.0\nR1 vdd out 1k\n"
    )
    path = _write_request(workdir, request)
    _queue(
        runner,
        "/job.json",
        f"upload failed: ./{sentinel}/job.json to s3://{sentinel}-bucket/job.json "
        f"The config profile ({sentinel}-profile) could not be found\n"
        f"aws_secret_access_key={sentinel}-secret\ncommand: {sentinel}-command",
    )

    argv = ["sim", str(path), "--backend", "batch", "--submit-only"]
    assert main([*argv, "--format", "json"]) == 1

    # The sentinels did reach the failing command.
    command = " ".join(runner.argvs_matching("/job.json")[0])
    assert f"{sentinel}-bucket" in command and f"{sentinel}-profile" in command
    text = (records / failure.FAILURE_FILENAME).read_text()
    assert len(text.splitlines()) == 1
    assert sentinel.lower() not in text.lower()
    assert "s3:" not in text and "/" not in text


@pytest.mark.parametrize(
    ("stderr", "reason"),
    [
        (_PROFILE_STDERR, "missing_profile"),
        ("The provided token has expired", "credentials_expired_or_invalid"),
        (
            "An error occurred (AccessDenied) when calling the AssumeRole operation",
            "role_assumption_denied",
        ),
        (
            "Error when retrieving credentials from custom-process: x: not found",
            "credential_process_missing",
        ),
        ("IMDSv2 token request failed", "instance_metadata_unavailable"),
        (_RETRIEVAL_STDERR, "credential_retrieval_failed"),
        ("Unable to locate credentials", "credentials_unresolved"),
        (_UNCLASSIFIED_STDERR, "transfer_failed"),
    ],
)
def test_reason_vocabulary(tmp_path, capsys, records, runner, stderr, reason):
    _queue(runner, "/inputs", stderr, 3)

    _submit(tmp_path, capsys)

    assert [record["reason"] for record in _read(records)] == [reason]


@pytest.mark.parametrize(
    ("raised", "reason"),
    [
        (subprocess.TimeoutExpired("aws", 1), "timeout"),
        (FileNotFoundError("aws"), "spawn_failed"),
    ],
)
def test_transfer_that_does_not_exit(tmp_path, capsys, records, runner, raised, reason):
    runner.queue("/job.json", raised)

    code, _ = _submit(tmp_path, capsys)

    assert code == 1
    (record,) = _read(records)
    assert (record["stage"], record["reason"]) == ("job_document", reason)


def test_every_reason_is_documented():
    text = (Path(__file__).parents[1] / "docs" / "cli" / "sim.md").read_text()
    section = text[text.index("| The upload failed because |") :]
    section = section[: section.index("\n\n")]
    documented = set(re.findall(r"^\| `([a-z_]+)` \|", section, re.MULTILINE))
    assert documented == {
        *failure._CREDENTIAL_REASONS.values(),
        "timeout",
        "spawn_failed",
        "transfer_failed",
    }


def test_interrupted_client_records_nothing(records, monkeypatch):
    with (
        pytest.raises(BatchClientInterrupted),
        failure.recording("job-1", failure.INPUTS_STAGE),
    ):
        raise BatchClientInterrupted("stopped", job_id="job-1", signum=2)
    # A stopped run kills its supervised transfer, which then exits non-zero.
    monkeypatch.setattr(launch_process, "stop_requested", lambda: True)
    with (
        pytest.raises(BatchError),
        failure.recording("job-1", failure.INPUTS_STAGE),
    ):
        raise BatchError("aws s3 cp failed (exit -15)")

    assert _read(records) == []


def test_a_value_that_is_not_a_job_id_is_not_written(records):
    with (
        pytest.raises(BatchError),
        failure.recording("not/a job id", failure.INPUTS_STAGE),
    ):
        raise BatchError("failed")

    assert _read(records) == []
