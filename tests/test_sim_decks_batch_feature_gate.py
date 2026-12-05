"""Issue #9032: a deck-list batch job gets the two request-feature consumers
the corner job already had -- the runner-side feature gate in its job
command, and the report-level ``diagnostics[]`` entry for a fleet runner
that predates a registry feature the request uses.

Lives beside ``tests/test_sim_decks.py`` rather than inside it: that module
sits at its file-size ratchet ceiling. The fake fleet is the same one
(``test_sim_decks._FakeFleet``): no test here touches AWS, SSH or S3.
"""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

import test_sim_decks
from klayout_tools import remote_transport
from klayout_tools import sim_batch as sb
from klayout_tools.sim_batch_contract_preflight import _feature_gate_shell
from test_sim_decks import (
    _FakeFleet,
    _publish_runner,
    batch_deck_request,
    install_fake_batch,
    run_local,
    write_stub_engine,
)

#: A test-local registry row, so the tests depend on no released deck-usable
#: row (``decks[] options.ngspice_init`` is #9024's, still open). It is keyed
#: on a deck id, which no released or planned row detects on.
PROBE = "deck_gate_probe"
PROBE_ID = "uses_deck_gate_probe"
#: The release that first ships the probe, the image that predates it, and a
#: client that has it (same minor, so the version gate stays out of the way).
PROBE_RELEASE = (0, 9, 1)
IMAGE = "0.9.0"
CLIENT = "0.9.2"


def _uses_probe(request: dict) -> bool:
    return any(str(d.get("id", "")).startswith(PROBE_ID) for d in request["decks"])


def _register_probe(monkeypatch):
    monkeypatch.setitem(
        sb._RUNNER_REQUEST_FEATURES, PROBE, (PROBE_RELEASE, _uses_probe)
    )


def _predating(monkeypatch):
    """The probe row, a published image that predates it and a client that
    has it: the pre-launch check's ``warn`` diagnostic case."""
    _register_probe(monkeypatch)
    _publish_runner(monkeypatch, IMAGE)
    monkeypatch.setattr(sb._provenance, "klt_version", lambda: CLIENT)


def _probe_request(tmp_path) -> dict:
    """A deck list whose first unit uses the probe feature."""
    request = batch_deck_request(tmp_path)
    request["decks"][0]["id"] = PROBE_ID
    return request


def _warn(request: dict) -> dict:
    request["batch"]["runner_version_check"] = "warn"
    return request


def _fake_fleet(monkeypatch) -> _FakeFleet:
    return install_fake_batch(
        monkeypatch, _FakeFleet({"state": "done", "exit_code": "0"})
    )


def _unknown_image(monkeypatch):
    """The probe row under an unknown published image: the pre-launch check
    defers to the runner and nothing refuses (the probe is not mandatory)."""
    _register_probe(monkeypatch)
    _publish_runner(monkeypatch, None)
    monkeypatch.setattr(sb._provenance, "klt_version", lambda: CLIENT)


def _fleet_naming_runner() -> _FakeFleet:
    """A fake fleet whose collected outputs name the runner ``IMAGE``."""
    fleet = _FakeFleet({"state": "done", "exit_code": "0"})
    collect = fleet.collect

    def collect_with_identity(config, job_id, local_dir, **kwargs):
        collect(config, job_id, local_dir, **kwargs)
        Path(local_dir, sb.BATCH_RUNNER_IDENTITY_FILENAME).write_text(
            json.dumps({"runner_klt_version": IMAGE}), encoding="utf-8"
        )

    fleet.collect = collect_with_identity
    return fleet


def _worker_request(spec) -> dict:
    return json.loads(next(i.content for i in spec.inputs if i.label == "request"))


def _ungated_command(spec) -> str:
    """The deck job command composed without a feature gate: the oracle for
    "a request using no registry feature is byte-identical"."""
    worker = _worker_request(spec)
    models = [i.staged_name for i in spec.inputs if i.label.startswith("model ")]
    return (
        sb._job_stderr_capture_prefix()
        + sb.runner_preflight_script(
            sb._provenance.klt_version(),
            enforce=True,
            capture=sb._worker_capture_command(worker, models),
        )
        + sb._deck_preflight_lines()
        + f'klt sim "$EDA_INPUT_DIR/{remote_transport.REMOTE_REQUEST_FILENAME}"'
        " --backend local-parallel --format json"
        f' --outdir "$EDA_OUTPUT_DIR/{sb.BATCH_ARTIFACTS_DIRNAME}"'
        f' > "$EDA_OUTPUT_DIR/{sb.BATCH_REPORT_FILENAME}"'
    )


def test_job_command_gates_exactly_the_registry_features_the_request_uses(
    tmp_path, monkeypatch
):
    _register_probe(monkeypatch)
    write_stub_engine(tmp_path)
    fleet = _fake_fleet(monkeypatch)

    run_local(tmp_path, _probe_request(tmp_path), outdir="probe")
    assert sb._request_features(_worker_request(fleet.spec)) == [PROBE]
    assert _feature_gate_shell((PROBE,), sb._provenance.klt_version()) in fleet.spec.cmd

    run_local(tmp_path, batch_deck_request(tmp_path), outdir="plain")
    assert sb._request_features(_worker_request(fleet.spec)) == []
    assert "fmiss" not in fleet.spec.cmd
    assert sb.BATCH_RUNNER_FEATURE_CODE not in fleet.spec.cmd
    assert fleet.spec.cmd == _ungated_command(fleet.spec)


def _run_job_command(tmp_path: Path, command: str, runner: str):
    """``bash -c <command>`` with a fake runner ``klt`` that answers
    ``--version`` and, for anything else, records that ``klt sim`` ran."""
    bash = shutil.which("bash")
    if bash is None:
        pytest.skip("bash not available")
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir(exist_ok=True)
    reached = tmp_path / "klt-sim-ran"
    klt = bin_dir / "klt"
    klt.write_text(
        f'#!/bin/sh\nif [ "$1" = "--version" ]; then echo "klt {runner}"; exit 0; fi\n'
        f'touch "{reached}"; echo \'{{"corners": []}}\'\n',
        encoding="utf-8",
    )
    klt.chmod(0o755)
    out_dir = tmp_path / "eda-out"
    out_dir.mkdir(exist_ok=True)
    proc = subprocess.run(
        [bash, "-c", command],
        env={
            "PATH": f"{bin_dir}:/usr/bin:/bin",
            "EDA_OUTPUT_DIR": str(out_dir),
            "EDA_INPUT_DIR": str(tmp_path),
        },
        cwd=tmp_path,
        capture_output=True,
        text=True,
        check=False,
    )
    return proc, out_dir, reached


@pytest.mark.parametrize(("runner", "predates"), [(IMAGE, True), (CLIENT, False)])
def test_deck_job_command_refuses_a_runner_predating_the_feature(
    tmp_path, monkeypatch, runner, predates
):
    """The gate composes into the deck command as live shell: a runner that
    predates the feature is refused by name before ``klt sim``; one that has
    it reaches ``klt sim``."""
    _register_probe(monkeypatch)
    monkeypatch.setattr(sb._provenance, "klt_version", lambda: CLIENT)
    write_stub_engine(tmp_path)
    fleet = _fake_fleet(monkeypatch)
    run_local(tmp_path, _probe_request(tmp_path), outdir="out")

    proc, out_dir, reached = _run_job_command(tmp_path, fleet.spec.cmd, runner)
    if not predates:
        assert proc.returncode == 0, proc.stderr
        assert reached.exists()
        return
    assert proc.returncode == sb._BATCH_PREFLIGHT_REJECT_EXIT, proc.stderr
    assert not reached.exists()
    error = json.loads((out_dir / sb.BATCH_REPORT_FILENAME).read_text())["error"]
    assert error["code"] == sb.BATCH_RUNNER_FEATURE_CODE
    assert PROBE in error["message"]


def test_ngspice_init_deck_job_is_gated_by_the_released_row(tmp_path, monkeypatch):
    """The row #9024 released is the first real feature the deck gate acts
    on: with the published image unknown the pre-launch check defers to the
    runner, and a `0.9.0` runner that would drop the lines is refused by
    name before ``klt sim``."""
    monkeypatch.setattr(sb._provenance, "klt_version", lambda: "0.9.2")
    _publish_runner(monkeypatch, None)
    write_stub_engine(tmp_path)
    fleet = _fake_fleet(monkeypatch)
    request = batch_deck_request(tmp_path)
    request["options"]["ngspice_init"] = ["set ngbehavior=hsa"]
    run_local(tmp_path, request)

    proc, out_dir, reached = _run_job_command(tmp_path, fleet.spec.cmd, "0.9.0")
    assert proc.returncode == sb._BATCH_PREFLIGHT_REJECT_EXIT, proc.stderr
    assert not reached.exists()
    error = json.loads((out_dir / sb.BATCH_REPORT_FILENAME).read_text())["error"]
    assert error["code"] == sb.BATCH_RUNNER_FEATURE_CODE
    assert "decks[] options.ngspice_init" in error["message"]


def test_warn_submit_report_carries_the_prelaunch_diagnostic(tmp_path, monkeypatch):
    _predating(monkeypatch)
    write_stub_engine(tmp_path)
    _fake_fleet(monkeypatch)
    report = run_local(tmp_path, _warn(_probe_request(tmp_path)), outdir="out")

    assert report["status"] == "pass"
    (diagnostic,) = report["diagnostics"]
    assert diagnostic["code"] == sb.BATCH_RUNNER_FEATURE_PREDATED_CODE
    assert diagnostic["severity"] == "warning"
    assert diagnostic["source"] == "manifest"
    assert diagnostic["features"] == [PROBE]
    assert diagnostic["runner_klt_version"] == IMAGE
    assert diagnostic["client_klt_version"] == CLIENT
    assert PROBE in diagnostic["message"]
    # Lifted, as a corner report lifts it -- not left under ``remote`` too.
    assert "request_feature_diagnostic" not in report["environment"]["remote"]

    plain = run_local(tmp_path, _warn(batch_deck_request(tmp_path)), outdir="plain")
    assert plain["status"] == "pass"
    assert "diagnostics" not in plain


def test_report_carries_the_post_run_runner_diagnostic(tmp_path, monkeypatch):
    """Under an unknown published image the collected identity file names a
    runner that predates the feature."""
    _unknown_image(monkeypatch)
    write_stub_engine(tmp_path)
    install_fake_batch(monkeypatch, _fleet_naming_runner())
    report = run_local(tmp_path, _probe_request(tmp_path), outdir="out")

    (diagnostic,) = report["diagnostics"]
    assert diagnostic["code"] == sb.BATCH_RUNNER_FEATURE_PREDATED_CODE
    assert diagnostic["source"] == "runner"
    assert diagnostic["features"] == [PROBE]
    assert diagnostic["runner_klt_version"] == IMAGE
    assert "request_feature_diagnostic" not in report["environment"]["remote"]


def test_submit_only_payload_carries_the_prelaunch_diagnostic(tmp_path, monkeypatch):
    _predating(monkeypatch)
    write_stub_engine(tmp_path)
    async_flow = test_sim_decks.TestBatchAsync
    async_flow.install(monkeypatch, _FakeFleet({"state": "done"}))

    submitted = async_flow.run(
        tmp_path, _warn(_probe_request(tmp_path)), submit_only=True
    )
    assert submitted["status"] == "submitted"
    assert [d["source"] for d in submitted["diagnostics"]] == ["manifest"]

    plain = async_flow.run(
        tmp_path, _warn(batch_deck_request(tmp_path)), submit_only=True
    )
    assert plain["status"] == "submitted"
    assert "diagnostics" not in plain


def test_attach_does_not_recompute_the_prelaunch_diagnostic(tmp_path, monkeypatch):
    """``--attach`` has no pre-launch: the collected job's own evidence is
    hoisted, and a published image that predates the feature today does not
    put a ``manifest`` entry on the attached report."""
    _predating(monkeypatch)
    write_stub_engine(tmp_path)
    async_flow = test_sim_decks.TestBatchAsync
    async_flow.install(monkeypatch, _FakeFleet({"state": "done", "exit_code": "0"}))
    request = _warn(_probe_request(tmp_path))
    submitted = async_flow.run(tmp_path, request, submit_only=True)
    assert submitted["diagnostics"][0]["source"] == "manifest"

    attached = async_flow.run(tmp_path, request, attach_job_id=submitted["job_id"])
    assert attached["status"] == "pass"
    assert "diagnostics" not in attached


def test_attach_lifts_the_job_s_own_runner_diagnostic(tmp_path, monkeypatch):
    """The other half of the ``--attach`` contract: with no image published
    the submit has no pre-launch finding, and the attached report carries the
    entry the job's own identity file names."""
    _unknown_image(monkeypatch)
    write_stub_engine(tmp_path)
    async_flow = test_sim_decks.TestBatchAsync
    async_flow.install(monkeypatch, _fleet_naming_runner())
    request = _probe_request(tmp_path)
    submitted = async_flow.run(tmp_path, request, submit_only=True)
    assert "diagnostics" not in submitted

    attached = async_flow.run(tmp_path, request, attach_job_id=submitted["job_id"])
    (diagnostic,) = attached["diagnostics"]
    assert diagnostic["source"] == "runner"
    assert diagnostic["runner_klt_version"] == IMAGE
