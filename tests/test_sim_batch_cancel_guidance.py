"""The text guidance ``klt sim --cancel`` prints for instances the fleet could
not terminate: the request-aware inventory command (issue #9169) and the
capacity-release warning with its fleet captain or administrator handoff
(issue #9724).

Split from ``test_sim_batch_cancel.py`` to keep that module under the
per-file size ceiling.
"""

from __future__ import annotations

import json
import shlex

import pytest

from helpers.subprocess_fakes import fake_completed
from klayout_tools import sim_batch as sb
from klayout_tools.cli import main
from test_sim_batch import (
    FAKE_BUCKET,
    _FakeRunner,
    _install_fake_batch_transport,
    _provision_script,
)
from test_sim_batch_async import _setup
from test_sim_batch_fleet_status import inventory
from test_sim_job_status_requestless import _requestless_batch_env

JOB = "klt-sim-deadbeef"
INSTANCES = ("i-0fake", "i-0other1")

_CANCELLED_STDOUT = (
    f"== cancel job {JOB} (us-east-1) ==\n"
    f"      terminating i-0fake\n"
    f"cancelled job {JOB}: 1 instance(s) terminated; "
    f"s3://{FAKE_BUCKET}/jobs/{JOB}/ left in place\n"
)
_UNTERMINATED = [f"WARNING: could not terminate {i}" for i in INSTANCES]
_JOB_STORE = f"BATCH_JOB_BUCKET={FAKE_BUCKET}\nBATCH_JOBS_PREFIX=jobs\n"
_HEADER = [
    f"cancelled: {JOB}",
    f"job: s3://{FAKE_BUCKET}/jobs/{JOB}  (s3 prefix left in place)",
    *(f"warning: {line}" for line in _UNTERMINATED),
]
_IDS = ", ".join(INSTANCES)


@pytest.fixture(autouse=True)
def fleet_job_store(tmp_path):
    (tmp_path / "batch-fleet.env").write_text(_JOB_STORE)


def _unterminated(runner: _FakeRunner) -> _FakeRunner:
    """A fleet cancel that wrote its record but terminated nothing it named."""
    runner.default = fake_completed(_CANCELLED_STDOUT, stderr="\n".join(_UNTERMINATED))
    return runner


def _inventory_line(command: str, fleet: str) -> str:
    """The closing guidance line: the inventory command, then the handoff."""
    return (
        f"Check `{command}`. If an instance is still listed and you need the "
        f"capacity, give a fleet captain or administrator the job ID {JOB}, "
        f"the instance IDs {_IDS} and the {fleet}, and ask for an authorized "
        "cancel."
    )


def _assert_capacity_warning(guidance: list[str], command: str, fleet: str) -> None:
    """The record is cancelled, the capacity is not, and only an authorized
    cancel can end that: three statements, in that order."""
    assert guidance == [
        "The job is marked cancelled, but the fleet could not terminate "
        f"{_IDS}. The job's cancellation record is written, but its capacity "
        "is not released.",
        "A running instance keeps counting against the fleet's shared vCPU "
        "budget until it leaves the fleet's active inventory, and klt has no "
        "reliable estimate for when that happens.",
        _inventory_line(command, fleet),
    ]


def _run_printed_inventory(guidance: str, monkeypatch) -> None:
    words = shlex.split(guidance.split("`")[1])
    cli = words.index("klt")
    with monkeypatch.context() as env:
        for assignment in words[:cli]:
            name, value = assignment.split("=", 1)
            env.setenv(name, value)
        assert main([*words[cli + 1 :], "--format", "json"]) == 0


def test_cancel_warning_guidance_repeats_the_request_file(
    tmp_path, monkeypatch, capsys
):
    """``--list-jobs`` takes the fleet profile and region from a request, so
    the inventory command must repeat the request ``--cancel`` ran with: a bare
    ``klt sim --list-jobs`` would query the default fleet instead. The handoff
    names that same fleet."""
    runner = _unterminated(_FakeRunner())
    request = json.loads(_setup(tmp_path, monkeypatch, runner).read_text())
    request["batch"].update(profile="fleet-west", region="eu-west-1")
    path = tmp_path / "my request.json"
    path.write_text(json.dumps(request))

    assert main(["sim", str(path), "--cancel", JOB, "--format", "text"]) == 0
    out = capsys.readouterr().out
    lines = out.splitlines()
    assert lines[: len(_HEADER)] == _HEADER
    command = (
        "KLT_BATCH_PROFILE=fleet-west KLT_BATCH_REGION=eu-west-1 "
        f"klt sim {shlex.quote(str(path))} --list-jobs"
    )
    _assert_capacity_warning(
        lines[len(_HEADER) :], command, "fleet profile fleet-west, region eu-west-1"
    )
    assert "manually terminate" not in out
    fleet = ["--profile", "fleet-west", "--region", "eu-west-1"]
    assert runner.argvs_matching("cancel")[0][-4:] == fleet

    # Running the printed command reads the fleet the cancel just used.
    runner.calls.clear()
    runner.default = fake_completed(json.dumps(inventory()))
    _run_printed_inventory(lines[-1], monkeypatch)
    assert runner.calls[0][-4:] == fleet


def test_cancel_warning_guidance_is_requestless_and_json_neutral(
    tmp_path, monkeypatch, capsys
):
    """The inventory command and handoff name the fleet resolved from the
    ``KLT_BATCH_*`` environment even without a request. The JSON envelope
    keeps its fields and the guidance costs no further fleet call."""
    runner = _unterminated(_FakeRunner())
    _install_fake_batch_transport(monkeypatch, runner=runner)
    _requestless_batch_env(tmp_path, monkeypatch)
    monkeypatch.setenv(sb.PROFILE_ENV, "fleet-env")

    assert main(["sim", "--cancel", JOB, "--format", "text"]) == 0
    out = capsys.readouterr().out
    lines = out.splitlines()
    assert lines[: len(_HEADER)] == _HEADER
    _assert_capacity_warning(
        lines[len(_HEADER) :],
        "KLT_BATCH_PROFILE=fleet-env KLT_BATCH_REGION=us-east-1 klt sim --list-jobs",
        "fleet profile fleet-env, region us-east-1",
    )
    # One cancel invocation only, on the fleet the handoff names: no
    # inventory read and no polling.
    assert runner.calls == [
        [
            str(_provision_script(tmp_path)),
            "cancel",
            JOB,
            "--apply",
            "--profile",
            "fleet-env",
            "--region",
            "us-east-1",
        ]
    ]
    assert len(runner.argvs_matching("cancel")) == 1

    assert main(["sim", "--cancel", JOB, "--format", "json"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["state"] == "cancelled"
    assert payload["region"] == "us-east-1"
    assert payload["warnings"] == _UNTERMINATED
    assert payload["unterminated_instances"] == list(INSTANCES)
    assert len(runner.calls) == 2


def _stub_fleet_config_change(tmp_path, monkeypatch, next_config, warnings):
    _requestless_batch_env(tmp_path, monkeypatch, bucket=None)
    monkeypatch.delenv(sb.PROFILE_ENV, raising=False)
    monkeypatch.delenv(sb.REGION_ENV)
    config = tmp_path / "batch-fleet.env"
    config.write_text(
        _JOB_STORE + "BATCH_SUBMIT_PROFILE=fleet-a\nBATCH_REGION=us-east-1\n"
    )

    calls = []

    def provision(argv, _timeout_s):
        calls.append(argv)
        if argv[1] == "status":
            return fake_completed(json.dumps(inventory()))
        assert argv[1:4] == ["cancel", JOB, "--apply"]
        config.write_text(next_config)
        return fake_completed(_CANCELLED_STDOUT, stderr="\n".join(warnings))

    monkeypatch.setattr(sb, "_run_subprocess", provision)
    return calls


def test_cancel_handoff_and_inventory_use_invoked_fleet_after_config_change(
    tmp_path, monkeypatch, capsys
):
    calls = _stub_fleet_config_change(
        tmp_path,
        monkeypatch,
        _JOB_STORE + "BATCH_SUBMIT_PROFILE=fleet-b\nBATCH_REGION=eu-west-1\n",
        _UNTERMINATED,
    )

    assert main(["sim", "--cancel", JOB, "--format", "text"]) == 0
    guidance = capsys.readouterr().out.splitlines()[-1]
    assert "fleet profile fleet-a, region us-east-1" in guidance
    _run_printed_inventory(guidance, monkeypatch)
    assert (
        calls[0][-4:]
        == calls[1][-4:]
        == ["--profile", "fleet-a", "--region", "us-east-1"]
    )


@pytest.mark.parametrize("warnings", [[], _UNTERMINATED], ids=["clean", "warning"])
def test_cancel_json_succeeds_when_fleet_loses_bucket(
    tmp_path, monkeypatch, capsys, warnings
):
    _stub_fleet_config_change(
        tmp_path, monkeypatch, "BATCH_JOBS_PREFIX=jobs\n", warnings
    )

    assert main(["sim", "--cancel", JOB, "--format", "json"]) == 0
    expected = {
        "schema_version": 1,
        "job_id": JOB,
        "state": "cancelled",
        "bucket": FAKE_BUCKET,
        "region": "us-east-1",
        "job_uri": f"s3://{FAKE_BUCKET}/jobs/{JOB}",
    }
    if warnings:
        expected.update(warnings=warnings, unterminated_instances=list(INSTANCES))
    assert json.loads(capsys.readouterr().out) == expected


def test_cancel_nothing_to_cancel_text_stays_the_plain_refusal(
    tmp_path, monkeypatch, capsys
):
    """A refused cancel has no instance to hand off, so its text keeps the
    plain message: the capacity guidance belongs to the warning shape only."""
    runner = _FakeRunner()
    runner.queue(
        "cancel",
        fake_completed(
            "",
            returncode=1,
            stderr=(
                f"error: job {JOB} has no pending or running instance in "
                "fleet eda-batch -- nothing to cancel, nothing written\n"
            ),
        ),
    )
    runner.queue("status.json", fake_completed('{"state":"cancelled"}'))
    _install_fake_batch_transport(monkeypatch, runner=runner)
    _requestless_batch_env(tmp_path, monkeypatch)

    assert main(["sim", "--cancel", JOB, "--format", "text"]) == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "nothing to cancel" in captured.err
    assert "fleet captain" not in captured.err
    assert "capacity" not in captured.err


@pytest.mark.parametrize(
    "header", [f"== cancel job {JOB} (eu-west-1) ==\n", ""], ids=["reported", "unknown"]
)
def test_cancel_warning_uses_provisioner_region_when_reported(
    tmp_path, monkeypatch, capsys, header
):
    runner = _FakeRunner()
    runner.default = fake_completed(header, stderr="\n".join(_UNTERMINATED))
    runner.queue("status --json", fake_completed(json.dumps(inventory())))
    _install_fake_batch_transport(monkeypatch, runner=runner)
    _requestless_batch_env(tmp_path, monkeypatch)
    monkeypatch.delenv(sb.REGION_ENV)
    monkeypatch.setenv(sb.PROFILE_ENV, "fleet-a")
    (tmp_path / "batch-fleet.env").write_text(
        _JOB_STORE + "FLEET_LOCATION=eu-west-1\nBATCH_REGION=$FLEET_LOCATION\n"
    )

    assert main(["sim", "--cancel", JOB, "--format", "text"]) == 0
    guidance = capsys.readouterr().out.splitlines()[-1]
    assert runner.calls[0][-2:] == ["--profile", "fleet-a"]
    if header:
        assert "fleet profile fleet-a, region eu-west-1" in guidance
        _run_printed_inventory(guidance, monkeypatch)
        assert json.loads(capsys.readouterr().out)["jobs"] == []
        assert runner.calls[-1][-4:] == [
            "--profile",
            "fleet-a",
            "--region",
            "eu-west-1",
        ]
    else:
        assert "confirm the fleet region" in guidance
        assert "KLT_BATCH_REGION='<confirmed-region>'" in guidance

    assert main(["sim", "--cancel", JOB, "--format", "json"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["region"] is None
    assert payload["unterminated_instances"] == list(INSTANCES)
