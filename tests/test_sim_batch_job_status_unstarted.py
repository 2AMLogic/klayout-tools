"""``klt sim --job-status``: never-started diagnostic (#5332), in JSON
and in text (#11989)."""

from __future__ import annotations

import json
import shlex
import subprocess
from datetime import UTC, datetime, timedelta

import pytest

from helpers.subprocess_fakes import fake_completed
from klayout_tools import sim
from klayout_tools import sim_batch_async as sba
from klayout_tools.cli import main, sim_job_status
from test_sim_batch import (
    FAKE_BUCKET,
    _batch_request,
    _FakeRunner,
    _install_fake_batch_transport,
    _provision_script,
    _status,
    _write_request,
)
from test_sim_batch_async import _poll_never_launched


def _failed_read(code, operation="HeadObject"):
    """A ``status.json`` download the AWS CLI fails with error ``code``."""
    return fake_completed(
        returncode=1,
        stderr=f"fatal error: An error occurred ({code}) when calling the "
        f"{operation} operation: refused",
    )


def _queue_missing_status(runner):
    """The object is absent for the status read and for its confirmation."""
    runner.queue("status.json", _failed_read("404"))
    runner.queue("status.json", _failed_read("404"))


_OWN_STORE = f"BATCH_JOB_BUCKET={FAKE_BUCKET}\nBATCH_JOBS_PREFIX=jobs\n"


def _owned_request(tmp_path):
    """A batch request whose job store is the one its provisioner reads."""
    request = _batch_request(tmp_path)
    _provision_script(tmp_path, fleet_env=_OWN_STORE)
    return request


def _pending_with_job_age(tmp_path, monkeypatch, written, now):
    runner = _FakeRunner()
    _queue_missing_status(runner)
    runner.queue("head-object", fake_completed(json.dumps({"LastModified": written})))
    _install_fake_batch_transport(monkeypatch, runner=runner)
    return sba.read_job_status(_batch_request(tmp_path), "klt-sim-deadbeef", now=now)


def test_job_status_reports_never_started_past_provision_slack(tmp_path, monkeypatch):
    now = datetime(2026, 11, 11, 12, 0, tzinfo=UTC)
    status = _pending_with_job_age(
        tmp_path, monkeypatch, "2026-11-11T10:00:00+00:00", now
    )

    assert status["state"] == "pending"
    assert status["never_started"] is True
    assert status["unstarted_seconds"] == 7200
    assert "never started" in status["diagnostic"]


def test_job_status_pending_within_provision_slack_has_no_diagnostic(
    tmp_path, monkeypatch
):
    now = datetime(2026, 11, 11, 12, 0, tzinfo=UTC)
    status = _pending_with_job_age(
        tmp_path, monkeypatch, "2026-11-11T11:50:00+00:00", now
    )

    assert status["state"] == "pending"
    assert "never_started" not in status
    assert "diagnostic" not in status


def _job_status_text(tmp_path, monkeypatch, capsys, *, age_s, status_text=None):
    """Stdout of a text ``klt sim --job-status`` read of a job whose
    ``job.json`` is ``age_s`` old, with ``status_text`` as its ``status.json``
    (none when ``None``)."""
    now = datetime(2026, 11, 11, 12, 0, tzinfo=UTC)
    written = (now - timedelta(seconds=age_s)).isoformat()
    runner = _FakeRunner()
    if status_text:
        runner.queue("status.json", fake_completed(status_text))
    else:
        _queue_missing_status(runner)
    runner.queue("head-object", fake_completed(json.dumps({"LastModified": written})))
    _install_fake_batch_transport(monkeypatch, runner=runner)
    path = _write_request(tmp_path, _owned_request(tmp_path))
    real = sim_job_status.read_job_status
    monkeypatch.setattr(
        sim_job_status,
        "read_job_status",
        lambda request, job_id, **kwargs: real(request, job_id, now=now, **kwargs),
    )

    assert main(["sim", str(path), "--job-status", "klt-sim-deadbeef"]) == 0
    return capsys.readouterr().out


def test_job_status_text_shows_the_never_started_verdict(tmp_path, monkeypatch, capsys):
    out = _job_status_text(tmp_path, monkeypatch, capsys, age_s=7200)

    assert "job: klt-sim-deadbeef  state: pending" in out
    assert "never_started: True" in out
    assert "unstarted_seconds: 7200" in out
    assert "diagnostic: klt sim: batch job klt-sim-deadbeef has no runner report" in out
    assert "\ncancel_command: KLT_BATCH_PROVISION_SCRIPT=" in out
    assert "request.json --cancel klt-sim-deadbeef\n" in out
    # Age is the only evidence, so the message says how to check.
    assert "may still be waiting for capacity" in out
    assert "\nlist_command: KLT_BATCH_PROVISION_SCRIPT=" in out
    assert "request.json --list-jobs --format json\n" in out
    # A missing report does not show that nothing booted.
    assert "no instance has booted" not in out
    assert "its instances" in out
    assert "waiting: true" in out
    assert "still waiting, but" not in out


@pytest.mark.parametrize(
    "age_s, status_text",
    [
        (600, None),
        (7200, _status("pending")),
        (7200, _status("running")),
        (7200, _status("done")),
    ],
    ids=["young", "pending-record", "running", "done"],
)
def test_job_status_text_has_no_never_started_wording(
    tmp_path, monkeypatch, capsys, age_s, status_text
):
    out = _job_status_text(
        tmp_path, monkeypatch, capsys, age_s=age_s, status_text=status_text
    )

    assert "job: klt-sim-deadbeef  state: " in out
    assert "never_started" not in out
    assert "never started" not in out
    assert "unstarted_seconds" not in out
    assert "diagnostic" not in out
    assert "_command:" not in out


def test_attach_never_started_note_says_it_is_still_waiting(tmp_path, capsys):
    err = _poll_never_launched(
        tmp_path, capsys, unstarted_grace_s=30.0, timeout_s=200.0
    )

    assert "still waiting, but it may never run" in err
    assert "klt sim --list-jobs --format json" in err
    assert "KLT_BATCH_PROFILE=" in err and "KLT_BATCH_REGION=us-east-1" in err
    assert "no instance has booted" not in err
    assert "--cancel" not in err


@pytest.mark.parametrize(
    "reads",
    [
        [_failed_read("404"), _failed_read("SlowDown", "GetObject")],
        [_failed_read("SlowDown", "GetObject"), fake_completed(_status("pending"))],
        [_failed_read("404"), subprocess.TimeoutExpired("aws", 60.0)],
    ],
    ids=["unconfirmed", "throttled-then-pending-record", "confirmation-timed-out"],
)
def test_job_status_inconclusive_read_gives_no_never_started_verdict(
    tmp_path, monkeypatch, capsys, reads
):
    now = datetime(2026, 11, 11, 12, 0, tzinfo=UTC)
    runner = _FakeRunner()
    for read in reads:
        runner.queue("status.json", read)
    head = json.dumps({"LastModified": "2026-11-11T10:00:00+00:00"})
    runner.queue("head-object", fake_completed(head))
    _install_fake_batch_transport(monkeypatch, runner=runner)

    status = sba.read_job_status(_batch_request(tmp_path), "klt-sim-deadbeef", now=now)

    assert status["state"] == "pending"
    assert "never_started" not in status
    assert "unstarted_seconds" not in status
    assert "diagnostic" not in status


@pytest.mark.parametrize(
    "read",
    [
        _failed_read("SlowDown", "GetObject"),
        _failed_read("AccessDenied"),
        fake_completed("", returncode=1),
        fake_completed("{not json"),
        subprocess.TimeoutExpired("aws", 15.0),
    ],
    ids=["throttled", "denied", "silent-failure", "malformed", "hung"],
)
def test_job_status_unreadable_status_is_an_error_not_pending(
    tmp_path, monkeypatch, read
):
    """Issue #12243: an existing job.json does not make an unread status
    ``pending``, however old the job is."""
    runner = _FakeRunner()
    runner.queue("status.json", read)
    runner.queue("status.json", read)
    head = json.dumps({"LastModified": "2026-11-11T10:00:00+00:00"})
    runner.queue("head-object", fake_completed(head))
    _install_fake_batch_transport(monkeypatch, runner=runner)

    with pytest.raises(sim.SimError) as err:
        sba.read_job_status(_batch_request(tmp_path), "klt-sim-deadbeef")

    assert err.value.code == "batch_status_unreadable"
    assert "job.json exists, so the job was submitted" in str(err.value)
    assert "does not show the job is pending or never started" in str(err.value)
    assert len(runner.argvs_matching("status.json")) == 2
    assert runner.argvs_matching("launch") == []


@pytest.mark.parametrize("state", ["running", "done"])
@pytest.mark.parametrize("first_failure", ["404", "SlowDown"])
def test_job_status_reports_the_record_the_confirmation_read_returns(
    tmp_path, monkeypatch, first_failure, state
):
    now = datetime(2026, 11, 11, 12, 0, tzinfo=UTC)
    runner = _FakeRunner()
    runner.queue("status.json", _failed_read(first_failure, "GetObject"))
    runner.queue("status.json", fake_completed(_status(state)))
    head = json.dumps({"LastModified": "2026-11-11T10:00:00+00:00"})
    runner.queue("head-object", fake_completed(head))
    _install_fake_batch_transport(monkeypatch, runner=runner)

    status = sba.read_job_status(_batch_request(tmp_path), "klt-sim-deadbeef", now=now)

    assert status["state"] == state
    assert status["terminal"] is (state == "done")
    assert status["instance"]["instance_type"] == "c7i.4xlarge"
    assert "never_started" not in status


def _replay(command, monkeypatch, *extra):
    """Run one printed ``VAR=value ... klt sim ...`` command."""
    words = shlex.split(command)
    with monkeypatch.context() as shell:
        while words[0] != "klt":
            shell.setenv(*words.pop(0).split("=", 1))
        main([*words[1:], *extra])


def _never_started_read(monkeypatch, capsys, argv, *, reads=1):
    """The JSON payload (and, with ``reads=2``, the text output) of a
    ``--job-status`` of an old job with no ``status.json``."""
    runner = _FakeRunner()
    head = json.dumps({"LastModified": "2020-01-01T00:00:00+00:00"})
    for _ in range(reads):
        _queue_missing_status(runner)
        runner.queue("head-object", fake_completed(head))
    _install_fake_batch_transport(monkeypatch, runner=runner)

    assert main([*argv, "--format", "json"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert main(argv) == 0
    return runner, payload, capsys.readouterr().out


def _printed(out, name):
    lines = [line for line in out.splitlines() if line.startswith(f"{name}: ")]
    return lines[0].removeprefix(f"{name}: ") if lines else None


@pytest.mark.parametrize("selected_by", ["request", "environment", "no-request-file"])
def test_job_status_printed_commands_reach_the_same_fleet(
    tmp_path, monkeypatch, capsys, selected_by
):
    scripts = {}
    for name in ("selected", "default"):
        (tmp_path / name).mkdir()
        script = _provision_script(tmp_path / name, fleet_env=_OWN_STORE)
        scripts[name] = str(script)
    selected = {
        "PROVISION_SCRIPT": scripts["selected"],
        "PROFILE": "selected-profile",
        "REGION": "eu-west-1",
    }
    defaults = {
        "PROVISION_SCRIPT": scripts["default"],
        "PROFILE": "default-profile",
        "REGION": "us-east-1",
    }
    request = _batch_request(tmp_path)
    request["batch"] = {"poll_interval_s": 0.0}
    if selected_by == "request":
        request["batch"] |= {
            "provision_script_path": selected["PROVISION_SCRIPT"],
            "profile": selected["PROFILE"],
            "region": selected["REGION"],
        }
    for key, value in (defaults if selected_by == "request" else selected).items():
        monkeypatch.setenv(f"KLT_BATCH_{key}", value)
    path = [] if selected_by == "no-request-file" else [str(tmp_path / "request.json")]
    if path:
        _write_request(tmp_path, request)

    argv = ["sim", *path, "--job-status", "klt-sim-deadbeef"]
    runner, payload, out = _never_started_read(monkeypatch, capsys, argv, reads=2)

    # The JSON envelope may be committed: nothing in it is local to this machine.
    assert payload["never_started"] is True
    assert "`klt sim --cancel klt-sim-deadbeef`" in payload["diagnostic"]
    serialized = json.dumps(payload)
    for local in (str(tmp_path), "KLT_BATCH_PRO", "selected-profile"):
        assert local not in serialized

    for key, value in defaults.items():
        monkeypatch.setenv(f"KLT_BATCH_{key}", value)
    runner.calls.clear()
    _replay(_printed(out, "list_command"), monkeypatch)
    capsys.readouterr()
    _replay(_printed(out, "cancel_command"), monkeypatch, "--format", "json")

    assert json.loads(capsys.readouterr().out)["job_uri"] == payload["job_uri"]
    fleet = ["--profile", "selected-profile", "--region", "eu-west-1"]
    calls = [call for call in runner.calls if call[0] in scripts.values()]
    assert calls == [
        [scripts["selected"], "status", "--json", *fleet],
        [scripts["selected"], "cancel", "klt-sim-deadbeef", "--apply", *fleet],
    ]


@pytest.mark.parametrize(
    "batch, environment",
    [
        ({"bucket": "example-selected-bucket"}, {}),
        ({"jobs_prefix": "selected-jobs"}, {}),
        (None, {"KLT_BATCH_JOB_BUCKET": "example-selected-bucket"}),
    ],
    ids=["request-bucket", "request-prefix", "environment-without-request"],
)
def test_job_status_offers_no_cancel_for_a_store_the_provisioner_does_not_read(
    tmp_path, monkeypatch, capsys, batch, environment
):
    script = str(_provision_script(tmp_path, fleet_env=_OWN_STORE))
    monkeypatch.setenv("KLT_BATCH_PROVISION_SCRIPT", script)
    for key, value in environment.items():
        monkeypatch.setenv(key, value)
    path = []
    if batch is not None:
        request = _batch_request(tmp_path)
        request["batch"] = batch
        _provision_script(tmp_path, fleet_env=_OWN_STORE)
        path = [str(tmp_path / "request.json")]
        _write_request(tmp_path, request)

    argv = ["sim", *path, "--job-status", "klt-sim-deadbeef"]
    _, payload, out = _never_started_read(monkeypatch, capsys, argv, reads=2)

    assert "selected" in payload["job_uri"]
    assert "no cancel command is offered" in payload["diagnostic"]
    assert "--cancel klt-sim-deadbeef" not in payload["diagnostic"] + out
    assert _printed(out, "cancel_command") is None
    assert _printed(out, "list_command") is not None
