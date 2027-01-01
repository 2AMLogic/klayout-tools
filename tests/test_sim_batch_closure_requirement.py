"""``options.require_model_library_closure`` (issue #12406): a request can
require a batch runner able to report ``environment.model_library_closure``.

No ``aws``, S3 or fleet job: the fake transport and stubbed image pointer of
``tests/test_sim_batch.py``.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from helpers.subprocess_fakes import fake_completed
from klayout_tools import sim
from klayout_tools import sim_batch as sb
from klayout_tools import sim_model_closure_requirement as requirement
from klayout_tools.sim_batch_contract_preflight import (
    _mandatory_feature_probe_shell,
    runner_preflight_script,
)
from test_sim_batch import (
    _batch_request,
    _FakeRunner,
    _image,
    _install_fake_batch_transport,
    _pin_client_version,
    _publish_manifest,
    _sim_report,
    _status,
    _write_body,
    _write_request,
)

FEATURE = "options.require_model_library_closure"
REQUIRE = {"require_model_library_closure": True}
CLIENT = "0.10.18.dev1+gabc1234"
OLD = "0.10.16"
CAPABLE = "0.10.17"


def _submit(
    tmp_path,
    monkeypatch,
    image_version: str | None,
    *,
    options=REQUIRE,
    batch=None,
    report_environment=None,
    **run_kwargs,
):
    """``run_sim`` on a one-corner batch request against a fake transport.
    Returns ``(runner, report_or_error)``."""
    _pin_client_version(monkeypatch, CLIENT)
    images = [_image(klt_version=image_version)] if image_version else [_image()]
    _publish_manifest(tmp_path, monkeypatch, images)
    runner = _FakeRunner()
    runner.default = fake_completed(_status("done"))
    runner.outputs = {
        "report.json": _sim_report(**(report_environment or {})),
        "runner_identity.json": json.dumps(
            {"runner_klt_version": image_version, "client_klt_version": CLIENT}
        ),
    }
    _install_fake_batch_transport(monkeypatch, runner=runner)
    _write_body(tmp_path)
    request = _batch_request(
        tmp_path,
        corners={"supply_v": {"vdd": [1.8]}, "temperature_c": [27]},
        options=dict(options),
    )
    request["batch"].update(batch or {})
    path = _write_request(tmp_path, request)
    try:
        # A blocking single-unit batch request stays batch: `backend` is explicit.
        outcome = sim.run_sim(
            str(path), artifacts_dir=str(tmp_path / "out"), **run_kwargs
        )
    except sim.SimError as exc:
        outcome = exc
    return runner, outcome


def test_the_option_is_a_mandatory_runner_feature():
    assert sb._request_features({"options": REQUIRE}) == [FEATURE]
    assert FEATURE in sb._MANDATORY_RUNNER_FEATURES
    for quiet in ({}, {"options": {}}, {"options": {requirement.OPTION: False}}):
        assert sb._request_features(quiet) == []


@pytest.mark.parametrize("value", ["true", 1, None, []])
def test_a_non_boolean_is_refused_rather_than_read_as_off(
    tmp_path, monkeypatch, value
):
    runner, error = _submit(
        tmp_path, monkeypatch, CAPABLE, options={requirement.OPTION: value}
    )
    assert isinstance(error, sim.SimError) and "must be a boolean" in str(error)
    assert runner.calls == []


@pytest.mark.parametrize("check", ["enforce", "warn"])
@pytest.mark.parametrize("dry_run", [False, True], ids=["submit", "dry-run"])
def test_an_old_image_refuses_before_upload_or_launch(
    tmp_path, monkeypatch, check, dry_run
):
    runner, error = _submit(
        tmp_path,
        monkeypatch,
        OLD,
        batch={"runner_version_check": check},
        dry_run=dry_run,
    )
    assert isinstance(error, sim.SimError)
    assert error.code == "batch_runner_feature_unsupported"
    assert FEATURE in str(error)
    assert runner.calls == []


def test_a_capable_image_is_accepted_and_reported_supported(tmp_path, monkeypatch):
    runner, report = _submit(
        tmp_path,
        monkeypatch,
        CAPABLE,
        report_environment={"model_library_closure": []},
    )
    assert runner.calls
    remote = report["environment"]["remote"]
    assert remote["runner_request_features"] == {
        "required": [FEATURE],
        "missing": [],
        "status": "supported",
    }
    assert remote["runner_model_library_closure_status"] == "observed"


def test_without_the_requirement_an_old_runner_runs_and_reads_unreported(
    tmp_path, monkeypatch
):
    runner, report = _submit(tmp_path, monkeypatch, OLD, options={})
    assert runner.calls
    remote = report["environment"]["remote"]
    assert remote["runner_model_library_closure"] is None
    assert remote["runner_model_library_closure_status"] == "unreported"
    assert "runner_request_features" not in remote


# --- the worker preflight ------------------------------------------------- #


def _worker_klt(tmp_path: Path, version: str, environment: dict) -> dict:
    """An environment whose ``klt`` reports ``version`` and writes a report with
    ``environment``; ``launched`` marks a job that got past the preflight."""
    worker = tmp_path / "klt"
    worker.write_text(
        "#!/bin/sh\n"
        f'if [ "$1" = "--version" ]; then echo "klt {version}"; exit 0; fi\n'
        f"echo '{json.dumps({'environment': environment})}'\n"
    )
    worker.chmod(0o755)
    return {
        **os.environ,
        "PATH": f"{tmp_path}{os.pathsep}{os.environ['PATH']}",
        "EDA_OUTPUT_DIR": str(tmp_path),
        "TMPDIR": str(tmp_path),
    }


@pytest.mark.parametrize("enforce", [True, False], ids=["enforce", "warn"])
@pytest.mark.parametrize(
    ("version", "environment", "runs"),
    [
        # A dev build sharing the release segment, without and with the field.
        ("0.10.17.dev3+gabc", {"engine": "ngspice"}, False),
        ("0.10.17.dev3+gabc", {"model_library_closure": None}, True),
        # Older, and unreadable, whatever the CLI would have written.
        (OLD, {"model_library_closure": []}, False),
        ("unknown", {"model_library_closure": []}, False),
    ],
    ids=["dev-without", "dev-with", "old", "unreadable"],
)
def test_worker_preflight_requires_the_capability(
    tmp_path, version, environment, runs, enforce
):
    env = _worker_klt(tmp_path, version, environment)
    script = runner_preflight_script(
        CLIENT,
        enforce=enforce,
        required_features=tuple(sb._request_features({"options": REQUIRE})),
    )
    result = subprocess.run(
        ["bash", "-c", script + ' touch "$EDA_OUTPUT_DIR/launched"'],
        env=env,
        capture_output=True,
        text=True,
    )
    # `enforce` also rejects a version it cannot pin; either way nothing runs.
    assert (tmp_path / "launched").exists() is runs
    assert result.returncode == (0 if runs else 87)
    if not runs:
        assert FEATURE in result.stderr
        envelope = json.loads((tmp_path / "report.json").read_text())
        assert envelope["error"]["code"] == "batch_runner_feature_unsupported"


def test_this_worker_passes_its_own_probe():
    shell = f"rv={CAPABLE}; " + _mandatory_feature_probe_shell((FEATURE,))
    proc = subprocess.run(
        ["bash", "-c", shell + 'printf "[%s]" "$mmiss"'],
        env={
            **os.environ,
            "PATH": f"{Path(sys.executable).parent}{os.pathsep}{os.environ['PATH']}",
        },
        capture_output=True,
        text=True,
        check=True,
    )
    assert proc.stdout == "[]"


# --- runs that never observe a closure ------------------------------------ #

_UNOBSERVABLE = [
    pytest.param({"decks": [{"name": "d"}]}, "deck-list", id="deck-list"),
    pytest.param({"commands": [{"id": "c"}]}, "command-list", id="command-list"),
    pytest.param(
        {"netlist": "body.spice", "analysis": {}, "engine": "xyce"}, "xyce", id="xyce"
    ),
]


@pytest.mark.parametrize(("body", "named"), _UNOBSERVABLE)
@pytest.mark.parametrize("dry_run", [False, True], ids=["submit", "dry-run"])
def test_request_shapes_without_an_observation_are_refused(
    tmp_path, monkeypatch, body, named, dry_run
):
    runner = _install_fake_batch_transport(monkeypatch, runner=_FakeRunner())
    path = _write_request(
        tmp_path, {**body, "backend": "batch", "options": dict(REQUIRE)}
    )
    with pytest.raises(sim.SimError, match=named):
        sim.run_sim(str(path), dry_run=dry_run, artifacts_dir=str(tmp_path / "out"))
    assert runner.calls == []


def test_set_preflight_refuses_a_deck_member(tmp_path):
    from klayout_tools.sim_batch_plan import preflight_batch_request

    path = _write_request(
        tmp_path, {"decks": [{"name": "d"}], "options": dict(REQUIRE)}
    )
    with pytest.raises(sim.SimError, match="deck-list"):
        preflight_batch_request(str(path))


@pytest.mark.parametrize("dry_run", [False, True], ids=["submit", "dry-run"])
def test_the_ssh_remote_backend_is_refused_before_launch(
    tmp_path, monkeypatch, dry_run
):
    def _never(*args, **kwargs):
        raise AssertionError("no instance may be launched")

    monkeypatch.setattr(sim, "RemoteLauncher", _never)
    _write_body(tmp_path)
    path = _write_request(
        tmp_path,
        {
            "netlist": "body.spice",
            "analysis": {"kind": "tran", "args": "1n 1u"},
            "backend": "remote",
            "options": dict(REQUIRE),
        },
    )
    with pytest.raises(sim.SimError, match='SSH "remote" backend'):
        sim.run_sim(str(path), dry_run=dry_run, artifacts_dir=str(tmp_path / "out"))


def test_a_local_dry_run_accepts_the_requirement(tmp_path):
    _write_body(tmp_path)
    path = _write_request(
        tmp_path,
        {
            "netlist": "body.spice",
            "analysis": {"kind": "tran", "args": "1n 1u"},
            "options": dict(REQUIRE),
        },
    )
    report = sim.run_sim(str(path), backend="local", dry_run=True)
    assert report["status"] == "valid"
