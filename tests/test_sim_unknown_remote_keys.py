"""Issue #12019: an unknown key under ``request.remote`` is warned about by name
on dry runs and real submissions, and the batch job-ceiling message offers
``batch.max_units_per_job`` beside ``remote.hosts``. Split from
`test_sim_batch.py` (size ratchet, #2766); reuses its transport fakes."""

from __future__ import annotations

import json
import re
import subprocess
import sys
from pathlib import Path

import pytest

import klayout_tools
from klayout_tools import sim
from klayout_tools import sim_batch as sb
from klayout_tools.cli import main
from klayout_tools.sim_corner_keys import KNOWN_REMOTE_KEYS, remote_key_warnings
from klayout_tools.sim_errors import REMOTE_NUMBER_FIELDS
from test_sim_batch import (
    _assess,
    _batch_request,
    _FakeRunner,
    _install_fake_batch_transport,
    _sim_report,
    _status,
    _write_body,
    _write_request,
    fake_completed,
)
from test_sim_decks import deck_request

_MISPLACED_CAP = (
    "unknown request key 'remote.max_units_per_job' (ignored by klt sim); "
    "the per-job unit cap is 'batch.max_units_per_job' (or --max-units-per-job)"
)


@pytest.fixture(autouse=True)
def _no_host_fleet_config(monkeypatch):
    """A fleet worker exports these and CI does not, so each request here
    must carry its own batch config."""
    for name in (
        sim.BACKEND_ENV,
        sb.MAX_JOB_SECONDS_ENV,
        sb.PROVISION_SCRIPT_ENV,
        sb.BUCKET_ENV,
        sb.REGION_ENV,
        sb.PROFILE_ENV,
    ):
        monkeypatch.delenv(name, raising=False)


def _request(tmp_path: Path, **overrides) -> str:
    _write_body(tmp_path)
    return str(_write_request(tmp_path, _batch_request(tmp_path, **overrides)))


def _fleet(monkeypatch) -> _FakeRunner:
    runner = _FakeRunner()
    runner.default = fake_completed(_status("done"))
    runner.outputs = {"report.json": _sim_report()}
    return _install_fake_batch_transport(monkeypatch, runner=runner)


def test_dry_run_names_the_misplaced_cap(tmp_path, capsys):
    path = _request(tmp_path, remote={"max_units_per_job": 3})

    report = sim.run_sim(path, dry_run=True)

    assert report["status"] == "valid"
    assert report["warnings"] == [_MISPLACED_CAP]
    assert f"klt sim: warning: {_MISPLACED_CAP}" in capsys.readouterr().err


def test_real_submission_names_the_misplaced_cap(tmp_path, capsys, monkeypatch):
    runner = _fleet(monkeypatch)
    path = _request(tmp_path, remote={"max_units_per_job": 3})

    # Exit 4 is `not_checked`: the request declares no measurements.
    assert main(["sim", path, "--format", "json"]) == 4

    captured = capsys.readouterr()
    assert json.loads(captured.out)["corner_count"] == 1
    assert captured.err.count(f"klt sim: warning: {_MISPLACED_CAP}") == 1
    assert runner.calls  # warned, not refused: the job still ran


@pytest.mark.parametrize("backend", ["local", "remote", "batch"])
def test_other_unknown_keys_are_named_on_every_backend(tmp_path, capsys, backend):
    path = _request(tmp_path, remote={"regoin": "us-east-1", "zzz": 1})

    report = sim.run_sim(path, backend=backend, dry_run=True)

    expected = [
        "unknown request key 'remote.regoin' (ignored by klt sim); "
        "did you mean 'remote.region'?",
        "unknown request key 'remote.zzz' (ignored by klt sim)",
    ]
    assert report["warnings"] == expected
    err = capsys.readouterr().err
    for message in expected:
        assert f"klt sim: warning: {message}" in err


def test_stderr_line_escapes_a_control_character_in_the_key(tmp_path, capsys):
    path = _request(tmp_path, remote={"a\x1b[31m\nb": 1})

    report = sim.run_sim(path, dry_run=True)

    assert "remote.a\x1b[31m\nb" in report["warnings"][0]  # JSON keeps the key
    assert r"remote.a\x1b[31m\nb" in capsys.readouterr().err


def test_deck_list_request_is_warned_too(tmp_path, capsys):
    request = deck_request(tmp_path, backend="local", remote={"max_units_per_job": 1})
    path = _write_request(tmp_path, request)

    sim.run_sim(str(path), dry_run=True)

    assert f"klt sim: warning: {_MISPLACED_CAP}" in capsys.readouterr().err


@pytest.mark.parametrize("remote", [None, {}, [], "hosts"])
def test_absent_or_non_object_remote_adds_nothing(remote):
    assert remote_key_warnings({"remote": remote}) == []


_EVERY_KNOWN_KEY = {
    "ami_manifest": "/opt/klt/manifest.json",
    "hosts": 1,
    "key_name": "fake-key",
    "launcher_cidr": "203.0.113.4/32",
    "launcher_cidrs": ["203.0.113.5/32"],
    "max_hourly_cost_usd": 5.0,
    "provider": "aws",
    "region": "us-east-1",
    "security_group_id": "sg-0123",
    "spot": True,
    "ssh_key_path": "/fake/key.pem",
    "ssh_ready_timeout_s": 60,
    "ssh_timeout_s": 60,
    "ssh_user": "ubuntu",
    "subnet_id": "subnet-0123",
}


@pytest.mark.parametrize("backend", ["remote", "batch"])
def test_no_known_key_warns_on_a_dry_run(tmp_path, capsys, backend):
    assert _EVERY_KNOWN_KEY.keys() == KNOWN_REMOTE_KEYS
    path = _request(tmp_path, remote=_EVERY_KNOWN_KEY)

    report = sim.run_sim(path, backend=backend, dry_run=True)

    assert report["warnings"] == []
    assert "unknown request key" not in capsys.readouterr().err


def test_no_known_key_warns_on_a_batch_submission(tmp_path, capsys, monkeypatch):
    _fleet(monkeypatch)

    sim.run_sim(_request(tmp_path, remote=_EVERY_KNOWN_KEY))

    assert "unknown request key" not in capsys.readouterr().err


def test_known_keys_are_the_keys_the_source_reads():
    """A new ``request.remote`` read that skips ``KNOWN_REMOTE_KEYS`` would warn
    on a working request. ``provider`` is documented but never read."""
    source = "".join(
        path.read_text() for path in Path(klayout_tools.__file__).parent.rglob("*.py")
    )
    read = set(
        re.findall(
            r'(?:remote_spec|\(request\.get\("remote"\) or \{\}\))'
            r'(?:\.get\(|\[)\s*"(\w+)"',
            source,
        )
    )
    assert {"hosts", "region", "ssh_timeout_s", "launcher_cidrs"} <= read
    assert read | set(REMOTE_NUMBER_FIELDS) | {"provider"} == KNOWN_REMOTE_KEYS


def test_ceiling_message_offers_the_unit_cap_beside_hosts(tmp_path):
    message = _assess(tmp_path, units=63, timeout_s=120.0)["warning"]

    assert "request.remote.hosts to at least 3" in message
    assert "request.batch.max_units_per_job (--max-units-per-job)" in message
    assert "to at most 29" in message
    assert "under job_ceiling_check" not in message


def test_ceiling_message_under_enforce_names_the_mode_the_cap_needs(tmp_path):
    message = _assess(tmp_path, units=63, timeout_s=120.0, job_ceiling_check="enforce")[
        "warning"
    ]

    assert 'to at most 29 under job_ceiling_check "warn" or "split"' in message


def test_following_the_offered_cap_clears_the_warning(tmp_path):
    corners = {"temperature_c": list(range(63))}
    options = {"timeout_s": 120}
    over = sim.run_sim(
        _request(tmp_path, corners=corners, options=options), dry_run=True
    )
    cap = over["job_ceiling"]["max_units_per_job"]
    assert f"to at most {cap}" in over["job_ceiling"]["warning"]

    batch = _batch_request(tmp_path)["batch"] | {"max_units_per_job": cap}
    capped = sim.run_sim(
        _request(tmp_path, corners=corners, options=options, batch=batch),
        dry_run=True,
    )["job_ceiling"]

    assert capped["exceeds_ceiling"] is False
    assert capped["split"] is True
    assert "warning" not in capped


@pytest.mark.parametrize("check", ["warn", "enforce", "split"])
def test_ceiling_message_offers_no_split_when_one_unit_is_too_long(tmp_path, check):
    assessment = _assess(tmp_path, units=4, timeout_s=4000.0, job_ceiling_check=check)
    message = assessment["warning"]

    assert "No remote.hosts value fits" in message
    assert "max_units_per_job" not in message
    assert "max-units-per-job" not in message


_ONE_JOB_CAP = (
    "unknown request key 'remote.max_units_per_job' (ignored by klt sim); "
    "a batch command list runs as one job, so no per-job unit cap applies to it"
)


def _commands_request(tmp_path: Path, **overrides) -> dict:
    """A two-unit command list: the batch backend submits it as one job."""
    units = [{"id": unit, "argv": ["true"]} for unit in ("u1", "u2")]
    return {"backend": "batch", "commands": units, **overrides}


def _outputs_missing(monkeypatch) -> _FakeRunner:
    """A job that is launched and finishes, but leaves no ``report.json``."""
    runner = _fleet(monkeypatch)
    runner.outputs = {}
    return runner


def _envelope(err: str) -> dict:
    """The error envelope that ends ``err``, behind any batch progress lines
    (``docs/json-contract.md``, "Error shape")."""
    assert "klt sim: warning:" not in err  # carried by the envelope instead
    return json.loads(err[0 if err.startswith("{") else err.rindex("\n{") + 1 :])


def test_error_envelope_after_launch_keeps_the_misplaced_cap(
    tmp_path, capsys, monkeypatch
):
    runner = _outputs_missing(monkeypatch)
    path = _request(
        tmp_path,
        corners={"temperature_c": [27, 85]},
        remote={"max_units_per_job": 1},
    )
    saved = tmp_path / "saved.json"

    argv = ["sim", path, "--format", "json", "--report-out", str(saved)]
    assert main(argv) == 1

    envelope = _envelope(capsys.readouterr().err)
    assert envelope["error"]["code"] == "batch_outputs_missing"
    assert envelope["error"]["warnings"] == [_MISPLACED_CAP]
    assert json.loads(saved.read_text()) == envelope
    assert runner.calls


def test_unwritable_report_out_keeps_the_misplaced_cap(tmp_path, capsys, monkeypatch):
    _fleet(monkeypatch)
    path = _request(tmp_path, remote={"max_units_per_job": 1})
    unwritable = tmp_path / "no-such-dir" / "report.json"

    argv = ["sim", path, "--format", "json", "--report-out", str(unwritable)]
    assert main(argv) == 1

    error = _envelope(capsys.readouterr().err)["error"]
    assert error["message"].startswith("could not write report to")
    assert error["warnings"] == [_MISPLACED_CAP]


def test_text_format_prints_the_line_ahead_of_the_error(tmp_path, capsys, monkeypatch):
    _outputs_missing(monkeypatch)
    path = _request(tmp_path, remote={"max_units_per_job": 1})

    assert main(["sim", path]) == 1

    err = capsys.readouterr().err
    assert err.count(f"klt sim: warning: {_MISPLACED_CAP}") == 1


def test_retained_warnings_do_not_reach_the_next_invocation(tmp_path, capsys):
    path = _request(tmp_path, remote={"max_units_per_job": 1})
    assert main(["sim", path, "--dry-run", "--format", "json"]) == 0
    capsys.readouterr()

    assert main(["sim", str(tmp_path / "missing.json"), "--format", "json"]) == 1

    assert "warnings" not in json.loads(capsys.readouterr().err)["error"]


@pytest.mark.parametrize("form", ["corners", "decks", "commands"])
def test_batch_set_dry_run_names_the_misplaced_cap(tmp_path, capsys, form):
    remote = {"max_units_per_job": 3}
    expected = _MISPLACED_CAP
    if form == "corners":
        _write_body(tmp_path)
        request = _batch_request(tmp_path, remote=remote)
    elif form == "decks":
        batch = _batch_request(tmp_path)["batch"]
        request = deck_request(tmp_path, backend="batch", batch=batch, remote=remote)
    else:
        request = _commands_request(tmp_path, remote=remote)
        expected = _ONE_JOB_CAP
    path = str(_write_request(tmp_path, request))

    argv = ["sim", "--batch-set", path, "--dry-run", "--format", "json"]
    assert main(argv) == 0

    captured = capsys.readouterr()
    plan = json.loads(captured.out)["requests"][0]["plan"]
    assert plan["warnings"] == [expected]
    assert captured.err.count(f"klt sim: warning: {expected}") == 1


def test_command_list_hint_offers_no_cap():
    request = {"commands": [], "remote": {"max_units_per_job": 1}}

    assert remote_key_warnings(request) == [_ONE_JOB_CAP]


_QUIET_DRY_RUN = """
import sys
from klayout_tools import sim

assert "klayout_tools.cli" not in sys.modules
assert sim.run_sim(sys.argv[1], dry_run=True)["status"] == "valid"
assert "klayout_tools.cli" not in sys.modules
"""


@pytest.mark.parametrize("extra", [{}, {"remote": {"hosts": 1}}])
def test_quiet_library_dry_run_does_not_load_the_cli(tmp_path, extra):
    """A fresh process: importing ``cli`` costs seconds and over 100 MiB."""
    _write_body(tmp_path)
    request = {
        "backend": "local",
        "netlist": "body.spice",
        "analysis": {"kind": "tran", "args": "1n 1u"},
        **extra,
    }
    path = str(_write_request(tmp_path, request))

    run = subprocess.run(
        [sys.executable, "-c", _QUIET_DRY_RUN, path], capture_output=True, text=True
    )

    assert run.returncode == 0, run.stderr
