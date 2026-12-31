"""An empty AWS CLI role credential cache file is named, not reported as a bare
hex key (issue #12289). Every command runs through the CLI against a stubbed
transport and a temporary home."""

from __future__ import annotations

import json

import pytest

from helpers.subprocess_fakes import fake_completed
from klayout_tools import sim_batch_transport
from klayout_tools.cli import main
from test_sim_batch import FAKE_BUCKET, _FakeRunner, _sim_report, _status
from test_sim_batch_async import _setup, _stderr_json

KEY = "0123456789abcdef0123456789abcdef01234567"
OTHER_KEY = "f" * 40
ENTRY = f"~/.aws/cli/cache/{KEY}.json"
SECRET = "not-a-real-secret"
HEALTHY = json.dumps({"Credentials": {"SecretAccessKey": SECRET}})

BARE_KEY = f"\naws: [ERROR]: '{KEY}'\n"
TRANSFER_TRACEBACK = (
    "Traceback (most recent call last):\n"
    '  File "s3transfer/futures.py", line 1, in result\n'
    f"KeyError: '{KEY}'\n"
    f"upload failed: ../netlist.sp to s3://{FAKE_BUCKET}/jobs/j/netlist.sp '{KEY}'\n"
)

# Each command, the call that fails, how the AWS CLI reports it there, and the
# code of the error envelope.
COMMANDS = {
    "submit-only": (
        ["--submit-only"],
        "/inputs",
        TRANSFER_TRACEBACK,
        "batch_launch_credentials",
    ),
    "submit-blocking": ([], "/inputs", TRANSFER_TRACEBACK, "batch_launch_credentials"),
    "job-status": (
        ["--job-status", "klt-sim-deadbeef"],
        "",
        BARE_KEY,
        "batch_launch_credentials",
    ),
    "list-jobs": (
        ["--list-jobs"],
        "status --json",
        BARE_KEY,
        "batch_fleet_status_unreadable",
    ),
}


@pytest.fixture
def cache(tmp_path, monkeypatch):
    """The role cache directory of a temporary effective home."""
    home = tmp_path / "home"
    directory = home / ".aws" / "cli" / "cache"
    directory.mkdir(parents=True)
    monkeypatch.setenv("HOME", str(home))
    return directory


@pytest.fixture
def retries(monkeypatch):
    """The waits of the batch transport's credential retry."""
    waits = []
    monkeypatch.setattr(sim_batch_transport, "sleep", waits.append)
    return waits


def _run(path, args, output="json"):
    return main(["sim", str(path), *args, "--format", output])


@pytest.mark.parametrize("command", COMMANDS)
def test_command_names_the_empty_entry(
    tmp_path, monkeypatch, capsys, cache, retries, command
):
    args, failing, stderr, code = COMMANDS[command]
    runner = _FakeRunner()
    runner.queue(failing, fake_completed(returncode=255, stderr=stderr))
    path = _setup(tmp_path, monkeypatch, runner)
    (cache / f"{KEY}.json").touch()

    assert _run(path, args) != 0

    message = _stderr_json(capsys)
    assert message["error"]["code"] == code
    text = message["error"]["message"]
    assert ENTRY in text
    assert f"mv {ENTRY} {ENTRY}.empty" in text
    assert "retry with the same AWS profile" in text
    assert "Traceback" not in text and "KeyError" not in text
    assert FAKE_BUCKET not in text and str(tmp_path / "home") not in text
    # No credential retry, nothing launched, and the file is left as it was.
    assert len(runner.argvs_matching(failing)) == 1 and retries == []
    assert not runner.argvs_matching("launch")
    assert (cache / f"{KEY}.json").read_bytes() == b""
    if failing == "/inputs":
        assert not runner.argvs_matching("/job.json")


@pytest.mark.parametrize("command", COMMANDS)
def test_text_output_names_the_empty_entry(
    tmp_path, monkeypatch, capsys, cache, command
):
    args, failing, stderr, _ = COMMANDS[command]
    runner = _FakeRunner()
    runner.queue(failing, fake_completed(returncode=255, stderr=stderr))
    path = _setup(tmp_path, monkeypatch, runner)
    (cache / f"{KEY}.json").touch()

    assert _run(path, args, "text") != 0

    text = capsys.readouterr().err
    assert ENTRY in text and "retry with the same AWS profile" in text
    assert "Traceback" not in text


def test_launch_failure_names_the_entry_and_is_not_repeated(
    tmp_path, monkeypatch, capsys, cache, retries
):
    runner = _FakeRunner()
    runner.queue("--apply", fake_completed(returncode=1, stderr=BARE_KEY))
    path = _setup(tmp_path, monkeypatch, runner)
    (cache / f"{KEY}.json").touch()

    assert _run(path, ["--submit-only"]) != 0

    error = _stderr_json(capsys)["error"]
    assert error["code"] == "batch_launch_credentials"
    assert ENTRY in error["message"]
    assert len(runner.argvs_matching("--apply")) == 1 and retries == []


@pytest.mark.parametrize("state", ["healthy", "absent", "unrelated-empty"])
@pytest.mark.parametrize("command", ["submit-only", "job-status", "list-jobs"])
def test_no_diagnosis_without_the_matching_empty_entry(
    tmp_path, monkeypatch, capsys, cache, command, state
):
    args, _, stderr, _ = COMMANDS[command]
    runner = _FakeRunner()
    runner.default = fake_completed(returncode=255, stderr=stderr)
    path = _setup(tmp_path, monkeypatch, runner)
    if state == "healthy":
        (cache / f"{KEY}.json").write_text(HEALTHY, encoding="utf-8")
    elif state == "unrelated-empty":
        (cache / f"{OTHER_KEY}.json").touch()

    assert _run(path, args) != 0

    error = _stderr_json(capsys)["error"]
    assert error.get("code") != "batch_launch_credentials"
    assert "role cache" not in error["message"]
    assert KEY in error["message"]  # the AWS CLI's own report, as before
    assert SECRET not in error["message"]


@pytest.mark.parametrize("command", ["submit-only", "job-status", "list-jobs"])
def test_unrelated_failure_keeps_its_handling(
    tmp_path, monkeypatch, capsys, cache, command
):
    args = COMMANDS[command][0]
    runner = _FakeRunner()
    stderr = "An error occurred (SlowDown) when calling the PutObject operation"
    runner.default = fake_completed(returncode=255, stderr=stderr)
    path = _setup(tmp_path, monkeypatch, runner)
    (cache / f"{KEY}.json").touch()

    assert _run(path, args) != 0

    error = _stderr_json(capsys)["error"]
    assert "SlowDown" in error["message"] and "role cache" not in error["message"]


class _CliWithRoleCache(_FakeRunner):
    """Fails every call the way the AWS CLI does while the entry is empty."""

    def __init__(self, entry) -> None:
        super().__init__()
        self.entry = entry

    def __call__(self, argv, timeout_s):
        if self.entry.stat().st_size == 0:
            self.calls.append(list(argv))
            return fake_completed(returncode=255, stderr=BARE_KEY)
        return super().__call__(argv, timeout_s)


def _destination(argv):
    return [argv[argv.index(flag) + 1] for flag in ("--profile", "--region")]


@pytest.mark.parametrize("command", COMMANDS)
def test_replacing_the_entry_lets_the_command_succeed(
    tmp_path, monkeypatch, capsys, cache, command
):
    args = COMMANDS[command][0]
    entry = cache / f"{KEY}.json"
    entry.touch()
    runner = _CliWithRoleCache(entry)
    path = _setup(tmp_path, monkeypatch, runner)
    inventory = {
        "observed_at": "2026-11-24T12:00:00Z",
        "instances": [],
        "instance_count": 0,
        "instance_cap": 10,
        "vcpus_in_use": 0,
        "vcpu_budget": 96,
    }
    runner.default = fake_completed(
        json.dumps(inventory) if command == "list-jobs" else _status("done")
    )
    runner.outputs = {"report.json": _sim_report()}

    assert _run(path, args) != 0
    assert ENTRY in _stderr_json(capsys)["error"]["message"]
    refused = _destination(runner.calls[-1])
    runner.calls.clear()
    entry.write_text(HEALTHY, encoding="utf-8")

    # 4: the blocking run collects a report that declares no measurements.
    assert _run(path, args) == (4 if command == "submit-blocking" else 0)

    assert runner.calls
    assert all(_destination(c) == refused for c in runner.calls if "--profile" in c)
    assert len(runner.argvs_matching("--apply")) == command.startswith("submit")
