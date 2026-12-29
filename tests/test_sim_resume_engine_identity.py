"""A local ``--resume`` must not splice corners from two ngspice engines
(issue #10329).

The checkpoint's fingerprint covers the request, not the executable that ran
it, so a sweep interrupted under one ``ngspice`` and resumed under another
reused the first engine's corners while reporting the second's path. The
checkpoint now records the resolved executable, and only its own corners are
reused.

Split from ``test_sim_resume_include_closure.py`` to stay under the per-file
size ratchet; the shared divider helpers are imported from there.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
from pathlib import Path
from types import SimpleNamespace

import pytest

from helpers.subprocess_fakes import fake_completed
from klayout_tools import sim, sim_resume_engine
from klayout_tools.sim_checkpoint_file import INIT_KEYED
from test_sim_resume_include_closure import (
    _interrupt_after_first_record,
    _Interrupted,
    _local_request,
    _vout,
    _write_divider,
    needs_ngspice,
)

_REAL_NGSPICE = shutil.which("ngspice")

IDENTITY = {
    "ngspice_binary": "/opt/ngspice/bin/ngspice",
    "binary_sha256": "a" * 64,
    "version_banner": "** ngspice-47 : Circuit level simulation program",
}


def _write_checkpoint(tmp_path, identity) -> str:
    path = tmp_path / "checkpoint.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    document = {
        "fingerprint": "fp",
        "engine_version": "47",
        "completed": {"c0": {"corner_id": "c0", "status": "pass"}},
        INIT_KEYED: True,
    }
    if identity is not None:
        document["engine_identity"] = identity
    path.write_text(json.dumps(document))
    return str(path)


@pytest.mark.parametrize(
    "stored",
    [
        None,
        {},
        {**IDENTITY, "ngspice_binary": "/usr/bin/ngspice"},
        {**IDENTITY, "binary_sha256": "b" * 64},
        {**IDENTITY, "version_banner": "** ngspice-46 : older build"},
        {**IDENTITY, "binary_sha256": None},
        {**IDENTITY, "version_banner": None},
    ],
)
def test_no_recorded_corner_survives_another_engine(tmp_path, stored):
    """No ``stored`` record names the resolving executable: ``None`` was
    written before #10329, ``{}`` proves nothing, and each other one differs
    in a field or could not read one."""
    path = _write_checkpoint(tmp_path, stored)

    reused, version, checkpoint = sim.restore_checkpoint(
        path, "fp", engine_identity=IDENTITY
    )

    assert reused == {} and version is None and checkpoint.completed == {}
    assert checkpoint.discarded_corners == 1
    assert checkpoint.recorded_engine_identity == stored


def test_matching_engine_resumes_and_keeps_its_record(tmp_path):
    path = _write_checkpoint(tmp_path, IDENTITY)

    reused, version, checkpoint = sim.restore_checkpoint(
        path, "fp", engine_identity=IDENTITY
    )
    checkpoint.record("c1", {"corner_id": "c1", "status": "pass"}, "47")

    assert set(reused) == {"c0"} and version == "47"
    assert checkpoint.discarded_corners == 0
    assert json.loads(Path(path).read_text())["engine_identity"] == IDENTITY


@pytest.mark.parametrize("field", ["binary_sha256", "version_banner"])
@pytest.mark.parametrize("complete_record", [True, False])
def test_missing_probe_field_prevents_reuse(tmp_path, field, complete_record):
    partial = {**IDENTITY, field: None}
    path = _write_checkpoint(tmp_path, IDENTITY if complete_record else partial)

    reused, version, checkpoint = sim.restore_checkpoint(
        path, "fp", engine_identity=partial
    )

    assert reused == {} and version is None
    assert checkpoint.discarded_corners == 1


def test_without_an_engine_identity_the_fingerprint_alone_decides(tmp_path):
    path = _write_checkpoint(tmp_path, None)

    assert set(sim.restore_checkpoint(path, "fp")[0]) == {"c0"}
    assert sim.restore_checkpoint(path, "other", engine_identity=IDENTITY)[0] == {}


@pytest.mark.parametrize(
    "text", ["{not json", '{"fingerprint": "fp", "completed": []}']
)
def test_an_unreadable_checkpoint_reuses_and_discards_nothing(tmp_path, text):
    """A corrupt file has no corners to set aside on the engine's account."""
    path = tmp_path / "checkpoint.json"
    path.write_text(text)

    reused, version, checkpoint = sim.restore_checkpoint(
        str(path), "fp", engine_identity=IDENTITY
    )

    assert reused == {} and version is None
    assert checkpoint.discarded_corners == 0


def test_local_engine_identity_is_the_resolved_executable(tmp_path, monkeypatch):
    binary = tmp_path / "ngspice"
    binary.write_bytes(b"#!/bin/sh\nexit 0\n")
    monkeypatch.setattr(
        sim.subprocess,
        "run",
        lambda cmd, **kw: fake_completed(IDENTITY["version_banner"] + "\n\n"),
    )

    identity = sim_resume_engine.local_engine_identity(str(binary))

    assert identity == {
        "ngspice_binary": str(binary),
        "binary_sha256": hashlib.sha256(b"#!/bin/sh\nexit 0\n").hexdigest(),
        "version_banner": IDENTITY["version_banner"],
        # A ``#!`` file is a launcher; this one execs nothing klt can read.
        "launcher_target": None,
        "launcher_chain_sha256": None,
    }
    assert sim_resume_engine.local_engine_identity(None) is None


def test_a_failed_probe_leaves_its_field_unread(tmp_path, monkeypatch):
    binary = tmp_path / "ngspice"
    binary.write_bytes(b"#!")
    monkeypatch.setattr(
        sim.subprocess, "run", lambda cmd, **kw: fake_completed("", returncode=1)
    )

    assert sim_resume_engine.local_engine_identity(str(binary)) == {
        "ngspice_binary": str(binary),
        "binary_sha256": hashlib.sha256(b"#!").hexdigest(),
        "version_banner": None,
        "launcher_target": None,
        "launcher_chain_sha256": None,
    }


def _run(backend: str, engine: str) -> SimpleNamespace:
    return SimpleNamespace(
        backend=backend, engine=engine, ngspice_binary="/opt/ngspice", request={}
    )


@pytest.mark.parametrize(
    ("backend", "engine"),
    [("batch", "ngspice"), ("remote", "ngspice"), ("local", "xyce")],
)
def test_only_a_local_ngspice_sweep_answers_for_its_engine(
    tmp_path, monkeypatch, backend, engine, capsys
):
    """Off-host and xyce resumes keep the fingerprint as their only test: a
    checkpoint that names no executable is still reused, silently."""
    path = _write_checkpoint(tmp_path, None)
    monkeypatch.setattr(
        sim_resume_engine, "local_engine_identity", lambda binary: IDENTITY
    )

    reused, _, checkpoint = sim_resume_engine.open_resume_checkpoint(
        path, True, lambda: "fp", _run(backend, engine)
    )

    assert set(reused) == {"c0"}
    assert checkpoint.engine_identity is None
    assert capsys.readouterr().err == ""


@pytest.mark.parametrize(
    ("stored", "description"),
    [
        (None, "an executable the checkpoint does not record"),
        ({**IDENTITY, "version_banner": 46}, "ngspice-? sha256 aaaaaaaaaaaa"),
        (
            {**IDENTITY, "version_banner": ["ngspice-46"]},
            "ngspice-? sha256 aaaaaaaaaaaa",
        ),
        ({**IDENTITY, "binary_sha256": 123}, "ngspice-47 sha256 ?"),
        ({**IDENTITY, "binary_sha256": ["bad digest"]}, "ngspice-47 sha256 ?"),
        (
            {**IDENTITY, "ngspice_binary": ["/bad/path"]},
            "? ngspice-47 sha256 aaaaaaaaaaaa",
        ),
    ],
)
def test_a_local_ngspice_sweep_announces_the_checkpoint_it_sets_aside(
    tmp_path, monkeypatch, capsys, stored, description
):
    path = _write_checkpoint(tmp_path, stored)
    monkeypatch.setattr(
        sim_resume_engine, "local_engine_identity", lambda binary: IDENTITY
    )

    reused, _, checkpoint = sim_resume_engine.open_resume_checkpoint(
        path, True, lambda: "fp", _run("local-parallel", "ngspice")
    )

    assert reused == {} and checkpoint.engine_identity is IDENTITY
    notice = capsys.readouterr().err
    assert "discarded 1 checkpointed corner(s)" in notice
    assert description in notice.split(";")[0]


@pytest.mark.parametrize(
    ("field", "recorded", "recorded_half"),
    [
        (
            "ngspice_binary",
            "/opt/\x1b[31mngspice\r\n\x9bklt sim: error: forged line",
            "recorded under /opt/\\x1b[31mngspice\\r\\n\\x9bklt sim: error: forged line"
            f" ngspice-47 sha256 {'a' * 12}",
        ),
        (
            "binary_sha256",
            "\x1b[2J\x07" + "b" * 7,
            f"recorded under {IDENTITY['ngspice_binary']} ngspice-47 "
            f"sha256 \\x1b[2J\\x07{'b' * 7}",
        ),
        (
            "ngspice_binary",
            "/opt/" + "p" * 1_000_000,
            f"recorded under /opt/{'p' * 292}... ngspice-47 sha256 {'a' * 12}",
        ),
        (
            "version_banner",
            "ngspice-" + "9" * 5_000,
            f"recorded under {IDENTITY['ngspice_binary']} ngspice-{'9' * 297}..."
            f" sha256 {'a' * 12}",
        ),
    ],
)
def test_a_forged_engine_identity_prints_as_one_bounded_line(
    tmp_path, monkeypatch, capsys, field, recorded, recorded_half
):
    """A checkpoint file is whoever wrote it: its recorded path, digest and
    banner reach stderr as escapes, cut to 300 characters, on one line, and
    every corner is still re-run (#10359)."""
    path = _write_checkpoint(tmp_path, {**IDENTITY, field: recorded})
    monkeypatch.setattr(
        sim_resume_engine, "local_engine_identity", lambda binary: IDENTITY
    )

    reused, _, checkpoint = sim_resume_engine.open_resume_checkpoint(
        path, True, lambda: "fp", _run("local-parallel", "ngspice")
    )

    resolved = (
        f"{IDENTITY['ngspice_binary']} ngspice-47 sha256 "
        f"{IDENTITY['binary_sha256'][:12]}"
    )
    assert reused == {} and checkpoint.discarded_corners == 1
    assert capsys.readouterr().err == (
        "klt sim: notice: --resume discarded 1 checkpointed corner(s) "
        f"{recorded_half}; {resolved} resolves now -- re-running every corner\n"
    )


def test_without_resume_no_checkpoint_is_opened(monkeypatch):
    monkeypatch.setattr(
        sim_resume_engine, "restore_checkpoint", lambda *a, **kw: pytest.fail("opened")
    )

    opened = sim_resume_engine.open_resume_checkpoint(
        "checkpoint.json", None, lambda: "fp", _run("local", "ngspice")
    )

    assert opened == ({}, None, None)


def _write_wrapper(path: Path, body: str) -> Path:
    """An executable ``ngspice`` stand-in that delegates to the real one."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f'#!/bin/sh\n{body}\nexec "{_REAL_NGSPICE}" "$@"\n')
    path.chmod(0o755)
    return path


def _select(monkeypatch, request: Path, binary: Path, source: str) -> None:
    """Make ``binary`` the executable the resolver settles on through ``source``."""
    if source == "env":
        monkeypatch.setenv("KLT_NGSPICE_BINARY", str(binary))
    elif source == "option":
        document = json.loads(request.read_text())
        document["options"]["ngspice_binary"] = str(binary)
        request.write_text(json.dumps(document))
    else:
        monkeypatch.delenv("KLT_NGSPICE_BINARY", raising=False)
        monkeypatch.setenv("PATH", f"{binary.parent}{os.pathsep}{os.environ['PATH']}")


def _partial_checkpoint(tmp_path, monkeypatch, select) -> tuple[Path, Path]:
    """Interrupt the divider after its first record, under ``select``'s engine."""
    _write_divider(tmp_path)
    request = _local_request(tmp_path)
    select(request)
    artifacts = tmp_path / "results"
    with monkeypatch.context() as patch:
        _interrupt_after_first_record(patch)
        with pytest.raises(_Interrupted):
            sim.run_sim(str(request), artifacts_dir=str(artifacts), resume=True)
    return request, artifacts


def _resume(request: Path, artifacts: Path) -> dict:
    return sim.run_sim(str(request), artifacts_dir=str(artifacts), resume=True)


def _resumed(report: dict) -> int:
    return report["environment"]["resume"]["resumed_corners"]


@needs_ngspice
@pytest.mark.parametrize("source", ["path", "option", "env"])
def test_another_executable_at_the_same_version_reruns_every_corner(
    tmp_path, monkeypatch, source
):
    first = _write_wrapper(tmp_path / "first" / "ngspice", "# build A")
    second = _write_wrapper(tmp_path / "second" / "ngspice", "# build B")
    request, artifacts = _partial_checkpoint(
        tmp_path, monkeypatch, lambda r: _select(monkeypatch, r, first, source)
    )
    control = tmp_path / "control"
    shutil.copytree(artifacts, control)
    recorded = json.loads((artifacts / "checkpoint.json").read_text())
    assert recorded["engine_identity"]["ngspice_binary"] == str(first)

    _select(monkeypatch, request, second, source)
    resumed = _resume(request, artifacts)
    _select(monkeypatch, request, first, source)
    kept = _resume(request, control)

    assert _resumed(resumed) == 0
    assert resumed["environment"]["ngspice_binary"] == str(second)
    assert _resumed(kept) == 1
    assert _vout(resumed) == _vout(kept) == pytest.approx([0.5, 0.6, 0.7], abs=1e-5)
    assert resumed["status"] == kept["status"] == "pass"


@needs_ngspice
def test_another_engine_version_reruns_every_corner(tmp_path, monkeypatch, capsys):
    """The engine replaced beneath an unchanged wrapper: the same executable
    path and bytes, another ``--version`` banner."""
    banner = tmp_path / "banner"
    banner.write_text("** ngspice-46 : old build\n")
    stable = _write_wrapper(
        tmp_path / "bin" / "ngspice",
        f'if [ "$1" = --version ]; then cat "{banner}"; exit 0; fi',
    )
    request, artifacts = _partial_checkpoint(
        tmp_path, monkeypatch, lambda r: _select(monkeypatch, r, stable, "env")
    )
    control = tmp_path / "control"
    shutil.copytree(artifacts, control)

    banner.write_text("** ngspice-47 : new build\n")
    resumed = _resume(request, artifacts)
    banner.write_text("** ngspice-46 : old build\n")
    kept = _resume(request, control)

    assert _resumed(resumed) == 0
    assert _resumed(kept) == 1
    assert _vout(resumed) == _vout(kept) == pytest.approx([0.5, 0.6, 0.7], abs=1e-5)
    notice = capsys.readouterr().err
    assert "discarded 1 checkpointed corner(s)" in notice
    assert "ngspice-46" in notice and "ngspice-47" in notice


@needs_ngspice
def test_version_change_behind_a_launcher_with_no_banner(tmp_path, monkeypatch):
    """The simulation reports its version even though the launcher rejects --version."""
    version = tmp_path / "simulation-version"
    version.write_text("ngspice-42\n")
    launcher = _write_wrapper(
        tmp_path / "ngspice",
        f'if [ "$1" = --version ]; then exit 2; fi\ncat "{version}"',
    )
    request, artifacts = _partial_checkpoint(
        tmp_path, monkeypatch, lambda r: _select(monkeypatch, r, launcher, "env")
    )
    saved = json.loads((artifacts / "checkpoint.json").read_text())
    assert len(saved["completed"]) == 1
    assert saved["engine_version"] == "42"
    assert saved["engine_identity"]["version_banner"] is None
    assert saved["engine_identity"]["binary_sha256"]

    version.write_text("ngspice-47\n")
    resumed = _resume(request, artifacts)

    assert resumed["environment"]["engine_version"] == "47"
    assert _resumed(resumed) == 0
    assert resumed["status"] == "pass"
    assert _vout(resumed) == pytest.approx([0.5, 0.6, 0.7], abs=1e-5)


@needs_ngspice
def test_replaced_executable_at_the_same_path_reruns_every_corner(
    tmp_path, monkeypatch
):
    """A rebuilt wrapper at the same path: same version banner, other bytes."""
    binary = _write_wrapper(tmp_path / "bin" / "ngspice", "# build A")
    request, artifacts = _partial_checkpoint(
        tmp_path, monkeypatch, lambda r: _select(monkeypatch, r, binary, "env")
    )
    control = tmp_path / "control"
    shutil.copytree(artifacts, control)

    _write_wrapper(binary, "# build B")
    resumed = _resume(request, artifacts)
    _write_wrapper(binary, "# build A")
    kept = _resume(request, control)

    assert _resumed(resumed) == 0
    assert _resumed(kept) == 1
    assert _vout(resumed) == _vout(kept) == pytest.approx([0.5, 0.6, 0.7], abs=1e-5)


@needs_ngspice
def test_checkpoint_without_an_engine_on_record_is_rerun_in_full(
    tmp_path, monkeypatch, capsys
):
    """Written before #10329: its fingerprint still matches, but nothing says
    which executable produced its corners."""
    request, artifacts = _partial_checkpoint(tmp_path, monkeypatch, lambda r: None)
    control = tmp_path / "control"
    shutil.copytree(artifacts, control)
    path = artifacts / "checkpoint.json"
    document = json.loads(path.read_text())
    del document["engine_identity"]
    path.write_text(json.dumps(document))

    resumed = _resume(request, artifacts)
    kept = _resume(request, control)

    assert _resumed(resumed) == 0
    assert _resumed(kept) == 1
    assert _vout(resumed) == _vout(kept) == pytest.approx([0.5, 0.6, 0.7], abs=1e-5)
    assert "does not record" in capsys.readouterr().err
