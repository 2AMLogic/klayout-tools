"""`environment.engine_build` on an off-host `klt sim` report (issue #5566).

Split out of `tests/test_sim.py` / `tests/test_sim_batch.py` (size ratchet,
#2766). Before this fix an `engine_host: "worker"` report paired a
worker-sourced `environment.engine_version` with the *submitting client's*
`engine_build` banner, so one report could name two different ngspice
versions as "the engine that ran this" -- the gap #3110 left when it made
`ngspice_binary` the worker's.

Every test here is offline: the batch end-to-end case drives
`sim.run_sim(..., backend="batch")` against `test_sim_batch`'s fake command
runner and a faked worker capture, and the rest call `apply_engine_host`
directly. No fleet job is submitted and no real `ngspice` is probed.
"""

from __future__ import annotations

import hashlib
import json
import os
import subprocess

import pytest

from helpers.subprocess_fakes import fake_completed
from klayout_tools import sim, sim_batch
from test_sim_batch import (
    _batch_request,
    _capture,
    _FakeRunner,
    _install_fake_batch_transport,
    _run_capture_program,
    _sim_report,
    _status,
    _write_body,
    _write_request,
)

# The submitting client's own `ngspice --version`: a *different* major from
# the worker's, which is the only case where the distinction is visible.
_CLIENT_BANNER = "ngspice-47 : client build\nfeatures: fftw"
# What `_capture()` reports as the worker's banner.
_WORKER_BANNER = "ngspice-46 build A\nfeatures: osdi"

# The submitter's probe of a binary the kernel runs itself (issue #11664):
# its digest is the simulator's, so there is no launcher to speak of.
_NO_LAUNCHER = {
    "binary_kind": "binary",
    "launcher_target": None,
    "launcher_target_sha256": None,
}
_CLIENT_BUILD = {
    "version_banner": _CLIENT_BANNER,
    "binary_sha256": "d" * 64,
    "probe": "ok",
    "reason": None,
    **_NO_LAUNCHER,
}
# What a worker capture that says nothing about its executable contributes:
# an older capture, so no `binary_kind`.
_UNSAID = {"binary_kind": None, "launcher_target": None, "launcher_target_sha256": None}


# --------------------------------------------------------------------------- #
# End to end over a faked batch run
# --------------------------------------------------------------------------- #


def _pin_client_probe(monkeypatch, banner=_CLIENT_BANNER):
    """Pin the submitter's own `--version` banner; everything else that calls
    `subprocess.run` in `sim` is left alone."""
    inner = sim.subprocess.run

    def fake_run(cmd, **kwargs):
        if "--version" in cmd:
            return fake_completed(banner)
        return inner(cmd, **kwargs)

    monkeypatch.setattr(sim.subprocess, "run", fake_run)


def _batch_report(tmp_path, monkeypatch, **capture_overrides):
    runner = _FakeRunner()
    runner.default = fake_completed(_status("done"))
    runner.outputs = {
        # The runner's own report: `engine_version` 46, the worker's.
        "report.json": _sim_report(),
        "worker_environment.json": _capture(**capture_overrides),
    }
    _install_fake_batch_transport(monkeypatch, runner=runner)
    _write_body(tmp_path)
    _pin_client_probe(monkeypatch)
    return sim.run_sim(str(_write_request(tmp_path, _batch_request(tmp_path))))


def test_batch_engine_build_is_the_workers_and_the_client_probe_is_kept(
    tmp_path, monkeypatch
):
    """The whole defect in one report: client ngspice-47, runner report 46,
    worker capture's banner 46."""
    environment = _batch_report(tmp_path, monkeypatch)["environment"]

    assert environment["engine_host"] == "worker"
    assert environment["engine_version"] == "46"  # already the worker's
    assert environment["engine_build"] == {
        "version_banner": _WORKER_BANNER,
        # The worker capture carries no digest, and the client's would
        # describe the wrong machine.
        "binary_sha256": None,
        "probe": "ok",
        "reason": None,
        **_UNSAID,
    }
    # The submitter's probe is kept verbatim; its binary path is not kept at all.
    client = environment["client_engine_build"]
    assert client["version_banner"] == _CLIENT_BANNER
    assert client["probe"] == "ok"
    # ... and the comparison still contrasts the two, unchanged in value.
    comparison = environment["remote"]["worker_environment"]["engine_build_comparison"]
    assert comparison["status"] == "mismatch" and comparison["warning"]


def test_batch_matching_builds_still_compare_match(tmp_path, monkeypatch):
    """A client whose banner equals the worker's: `engine_build` is the
    worker's either way, and the comparison says `match`."""
    runner = _FakeRunner()
    runner.default = fake_completed(_status("done"))
    runner.outputs = {
        "report.json": _sim_report(),
        "worker_environment.json": _capture(),
    }
    _install_fake_batch_transport(monkeypatch, runner=runner)
    _write_body(tmp_path)
    _pin_client_probe(monkeypatch, _WORKER_BANNER)

    environment = sim.run_sim(str(_write_request(tmp_path, _batch_request(tmp_path))))[
        "environment"
    ]

    assert environment["engine_build"]["version_banner"] == _WORKER_BANNER
    assert environment["client_engine_build"]["version_banner"] == _WORKER_BANNER
    assert environment["remote"]["worker_environment"]["engine_build_comparison"] == {
        "status": "match"
    }


# --------------------------------------------------------------------------- #
# `apply_engine_host` directly
# --------------------------------------------------------------------------- #


def _banner_block(capture, banner=None, probe=None):
    simulator = (
        {"version_banner": banner, "version_probe": probe} if capture == "ok" else None
    )
    return {"worker_environment": {"capture": capture, "simulator": simulator}}


def _offhost(remote, *, backend="batch", client_build=_CLIENT_BUILD):
    environment = {
        "ngspice_binary": "/home/me/ngspice",
        "engine_build": dict(client_build) if client_build else client_build,
        "remote": remote,
    }
    sim.apply_engine_host(environment, backend=backend)
    return environment


def test_worker_banner_wins_and_carries_no_client_digest():
    environment = _offhost(_banner_block("ok", _WORKER_BANNER, "ok"))
    assert environment["engine_build"] == {
        "version_banner": _WORKER_BANNER,
        "binary_sha256": None,
        "probe": "ok",
        "reason": None,
        **_UNSAID,
    }
    assert environment["client_engine_build"] == _CLIENT_BUILD


@pytest.mark.parametrize(
    "remote",
    [_banner_block("absent"), _banner_block("malformed"), {}, None, "nonsense", []],
)
def test_without_a_worker_capture_the_banner_is_null_not_the_clients(remote):
    build = _offhost(remote)["engine_build"]
    assert build["version_banner"] is None and build["binary_sha256"] is None
    assert build["probe"] == "absent" and build["reason"]


def test_ssh_remote_backend_reports_null_rather_than_the_clients():
    """The SSH `remote` backend writes no worker capture at all (#3110)."""
    environment = _offhost(None, backend="remote")
    assert environment["engine_build"]["version_banner"] is None
    assert environment["client_engine_build"] == _CLIENT_BUILD


@pytest.mark.parametrize("probe", ["timeout", "error", "exit_1", "unavailable"])
def test_a_failed_worker_probe_carries_the_workers_own_code(probe):
    build = _offhost(_banner_block("ok", None, probe))["engine_build"]
    assert build["version_banner"] is None
    assert build["probe"] == probe and probe in build["reason"]


def test_a_blank_banner_claiming_ok_is_reported_as_error():
    """`probe: "ok"` with no banner is the case the client-side probe calls
    `"error"` -- never `"ok"` next to a null banner."""
    build = _offhost(_banner_block("ok", "   \n ", "ok"))["engine_build"]
    assert build["version_banner"] is None
    assert build["probe"] == "error" and build["reason"]


def test_sharded_fleet_agreement_and_disagreement():
    agree = {"fleet": [_banner_block("ok", _WORKER_BANNER, "ok")] * 2}
    mixed = {
        "fleet": [
            _banner_block("ok", _WORKER_BANNER, "ok"),
            _banner_block("ok", "ngspice-45 other", "ok"),
        ]
    }
    partial = {
        "fleet": [_banner_block("ok", _WORKER_BANNER, "ok"), _banner_block("absent")]
    }
    for remote, expected in ((agree, _WORKER_BANNER), (mixed, None), (partial, None)):
        build = _offhost(remote)["engine_build"]
        assert build["version_banner"] == expected
        assert build["probe"] == ("ok" if expected else "disagreement")


@pytest.mark.parametrize(
    "codes", [("timeout", "error"), ("error", "exit_1", "timeout"), ("ok", "timeout")]
)
def test_sharded_members_failing_the_probe_differently_are_not_reported_absent(codes):
    """Issue #6260: each member recorded a concrete reason, so the report must
    not read as "no worker capture at all" (`probe: "absent"`) and must name
    every code, in sorted order, regardless of member order."""
    fleet = [_banner_block("ok", None, code) for code in codes]
    for members in (fleet, fleet[::-1]):
        build = _offhost({"fleet": members})["engine_build"]
        assert build["version_banner"] is None and build["binary_sha256"] is None
        assert build["probe"] == "error"
        listed = ", ".join(repr(code) for code in sorted(codes))
        assert listed in build["reason"]


def test_sharded_members_failing_the_probe_identically_keep_the_single_code():
    remote = {"fleet": [_banner_block("ok", None, "timeout")] * 2}
    build = _offhost(remote)["engine_build"]
    assert build["probe"] == "timeout" and "'timeout'" in build["reason"]


@pytest.mark.parametrize("codes", [("timeout", "timeout"), ("error", "timeout")])
def test_different_digests_preserve_the_reason_for_a_missing_banner(codes):
    fleet = [_banner_block("ok", None, code) for code in codes]
    expected = _offhost({"fleet": fleet})["engine_build"]
    for member, digest in zip(fleet, ("a" * 64, "b" * 64), strict=True):
        member["worker_environment"]["simulator"]["binary_sha256"] = digest
    assert _offhost({"fleet": fleet})["engine_build"] == expected


def test_whitespace_only_difference_between_shards_still_agrees():
    remote = {
        "fleet": [
            _banner_block("ok", _WORKER_BANNER, "ok"),
            _banner_block("ok", f"  {_WORKER_BANNER}\n", "ok"),
        ]
    }
    assert _offhost(remote)["engine_build"]["version_banner"] == _WORKER_BANNER


def test_xyce_keeps_a_null_build_and_gains_no_worker_banner():
    environment = _offhost(_banner_block("ok", _WORKER_BANNER, "ok"), client_build=None)
    assert environment["engine_build"] is None
    assert environment["client_engine_build"] is None


def test_a_local_report_is_byte_identical_to_before():
    environment = {
        "ngspice_binary": "/usr/bin/ngspice",
        "engine_build": dict(_CLIENT_BUILD),
    }
    sim.apply_engine_host(environment, backend="local")
    assert environment == {
        "ngspice_binary": "/usr/bin/ngspice",
        "engine_build": _CLIENT_BUILD,
        "engine_host": "local",
    }


def test_a_report_without_a_submitter_probe_gains_the_workers_build_alone():
    """A deck-list report probes no submitter binary, so there is nothing to
    relocate (issue #11629): `apply_engine_host` adds the worker's build and
    invents no `client_engine_build`."""
    environment = {
        "ngspice_binary": "/home/me/ngspice",
        "remote": _banner_block("ok", _WORKER_BANNER, "ok"),
    }
    sim.apply_engine_host(environment, backend="batch")
    assert environment["engine_build"] == {
        "version_banner": _WORKER_BANNER,
        "binary_sha256": None,
        "probe": "ok",
        "reason": None,
        **_UNSAID,
    }
    assert "client_engine_build" not in environment
    assert environment["ngspice_binary"] is None  # #3110 behaviour unchanged


def test_worker_capture_hashes_the_selected_executable(tmp_path, monkeypatch):
    script = "#!/bin/sh\nprintf 'ngspice-46 build A\\n'\n"
    captured = _run_capture_program(tmp_path, ngspice_script=script)
    digest = hashlib.sha256(script.encode()).hexdigest()
    assert captured["simulator"]["binary_sha256"] == digest
    monkeypatch.setattr(sim, "_probe_engine_build", lambda _: dict(_CLIENT_BUILD))
    environment = _batch_report(tmp_path, monkeypatch, simulator=captured["simulator"])[
        "environment"
    ]
    assert environment["engine_build"]["binary_sha256"] == digest
    assert environment["client_engine_build"] == _CLIENT_BUILD


@pytest.mark.parametrize("bad", ["a" * 65, "a" * 10000, "g" * 64, 123, None])
def test_invalid_worker_binary_digest_is_unavailable(tmp_path, monkeypatch, bad):
    environment = _batch_report(
        tmp_path,
        monkeypatch,
        simulator={"binary_sha256": bad, "version_banner": _WORKER_BANNER},
    )["environment"]
    worker = environment["remote"]["worker_environment"]
    assert worker["simulator"].get("binary_sha256") is None
    assert environment["engine_build"]["binary_sha256"] is None
    assert environment["engine_build"]["version_banner"] == _WORKER_BANNER


@pytest.mark.parametrize(
    ("digests", "expected", "probe"),
    [
        (["a" * 64, "A" * 64], "a" * 64, "ok"),
        (["a" * 64, "b" * 64], None, "disagreement"),
        (["a" * 64, None], None, "ok"),
    ],
)
def test_sharded_worker_binary_digest_requires_agreement(digests, expected, probe):
    members = []
    for digest in digests:
        member = _banner_block("ok", _WORKER_BANNER, "ok")
        if digest is not None:
            member["worker_environment"]["simulator"]["binary_sha256"] = digest
        members.append(member)
    build = _offhost({"fleet": members})["engine_build"]
    assert build["binary_sha256"] == expected
    assert build["probe"] == probe
    assert build["version_banner"] == _WORKER_BANNER


@pytest.mark.parametrize("request_payload", [{"engine": "xyce"}])
def test_xyce_batch_preserves_the_simulator_capture_without_a_digest(
    tmp_path, request_payload
):
    executable = tmp_path / "ngspice"
    executable.write_text("#!/bin/sh\necho ngspice-46\n")
    executable.chmod(0o755)
    request_payload = {
        **request_payload,
        "options": {"ngspice_binary": str(executable)},
    }
    subprocess.run(
        ["sh", "-c", sim_batch._worker_capture_command(request_payload)],
        env={**os.environ, "EDA_OUTPUT_DIR": str(tmp_path)},
        check=True,
    )
    capture_path = tmp_path / "worker_environment.json"
    capture = json.loads(capture_path.read_text())
    assert capture["simulator"]["version_probe"] == "ok"
    assert "binary_sha256" not in capture["simulator"]
    capture["simulator"]["binary_sha256"] = "f" * 64
    capture_path.write_text(json.dumps(capture))
    collected = sim_batch._read_worker_environment(str(tmp_path), request_payload)
    assert "binary_sha256" not in collected["simulator"]
