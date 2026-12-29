"""A local `--resume` behind a launcher script (issue #11664, on #10329).

`local_engine_identity` records the executable a checkpoint's corners ran
under, and `restore_checkpoint` reuses a corner only under the same one. For
a launcher whose `exec` can be read with certainty the identity now also
names the file the chain ends at and hashes every file along it, so a target
rebuilt behind an unchanged launcher -- with an identical banner -- is told
apart. A launcher that cannot be read still hides such a replacement, as
before; that case stays documented in `sim_resume_engine.py`.

The unit cases fake `--version`; the last test runs the real `ngspice` behind
two launchers.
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
from test_sim_resume_engine_identity import _write_checkpoint
from test_sim_resume_include_closure import (
    _interrupt_after_first_record,
    _Interrupted,
    _local_request,
    _vout,
    _write_divider,
    needs_ngspice,
)

_TARGET = b"\x7fELF\x02\x01\x01\x00" + b"\x00" * 8 + b"ngspice build A"
_BANNER = "** ngspice-47 : Circuit level simulation program"


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _executable(path: Path, data: bytes) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    path.chmod(0o755)
    return path


def _pair(tmp_path: Path, launcher_body: str | None = None) -> tuple[Path, Path]:
    """A stub launcher on disk beside the stub simulator it `exec`s."""
    target = _executable(tmp_path / "ngspice-47p1/bin/ngspice", _TARGET)
    body = launcher_body or (
        f'#!/bin/sh\nexport SPICE_LIB_DIR=/opt/spice\nexec "{target}" "$@"\n'
    )
    return _executable(tmp_path / "bin/ngspice", body.encode()), target


def _probe(monkeypatch, binary: Path) -> dict:
    monkeypatch.setattr(
        sim.subprocess, "run", lambda cmd, **kw: fake_completed(_BANNER + "\n")
    )
    return sim._probe_engine_build(str(binary))


_REAL_NGSPICE = shutil.which("ngspice")


# --------------------------------------------------------------------------- #
# Local --resume
# --------------------------------------------------------------------------- #


def _identity(monkeypatch, binary: Path) -> dict:
    return _probe(monkeypatch, binary) and sim_resume_engine.local_engine_identity(
        str(binary)
    )


def _pair_with_inner_wrapper(tmp_path: Path) -> tuple[Path, Path, Path]:
    """``outer`` -> ``inner`` -> ``target``: two launchers, then a binary."""
    outer, target = _pair(tmp_path)
    inner = _executable(
        tmp_path / "wrap/ngspice",
        f'#!/bin/sh\n# build A\nexec "{target}" "$@"\n'.encode(),
    )
    _executable(outer, f'#!/bin/sh\nexec "{inner}" "$@"\n'.encode())
    return outer, inner, target


def test_a_launcher_identity_hashes_every_file_in_its_chain(tmp_path, monkeypatch):
    outer, inner, target = _pair_with_inner_wrapper(tmp_path)

    identity = _identity(monkeypatch, outer)

    assert identity == {
        "ngspice_binary": str(outer),
        "binary_sha256": _sha(outer.read_bytes()),
        "version_banner": _BANNER,
        "launcher_target": str(target),
        "launcher_chain_sha256": [_sha(inner.read_bytes()), _sha(_TARGET)],
    }


def test_a_direct_binary_identity_is_unchanged(tmp_path, monkeypatch):
    """So a checkpoint written before #11664 under a plain binary still
    matches, and nothing is re-run for it."""
    target = _executable(tmp_path / "ngspice", _TARGET)

    assert _identity(monkeypatch, target) == {
        "ngspice_binary": str(target),
        "binary_sha256": _sha(_TARGET),
        "version_banner": _BANNER,
    }


def test_resume_discards_corners_recorded_under_another_target(tmp_path, monkeypatch):
    outer, inner, _ = _pair_with_inner_wrapper(tmp_path)
    before = _identity(monkeypatch, outer)
    path = _write_checkpoint(tmp_path, before)
    inner.write_bytes(inner.read_bytes().replace(b"# build A", b"# build B"))
    after = _identity(monkeypatch, outer)

    assert before["launcher_target"] == after["launcher_target"]
    assert before["binary_sha256"] == after["binary_sha256"]
    assert before["launcher_chain_sha256"] != after["launcher_chain_sha256"]

    reused, _, checkpoint = sim.restore_checkpoint(path, "fp", engine_identity=after)

    assert reused == {} and checkpoint.discarded_corners == 1
    assert checkpoint.recorded_engine_identity == before


def test_resume_keeps_corners_recorded_under_the_same_chain(tmp_path, monkeypatch):
    outer, _, _ = _pair_with_inner_wrapper(tmp_path)
    identity = _identity(monkeypatch, outer)
    path = _write_checkpoint(tmp_path, identity)

    reused, _, checkpoint = sim.restore_checkpoint(path, "fp", engine_identity=identity)

    assert set(reused) == {"c0"} and checkpoint.discarded_corners == 0


def test_a_determinable_chain_that_cannot_be_hashed_prevents_reuse(tmp_path):
    """The target was removed after the checkpoint: the path still reads the
    same, so the recorded identity matches -- and must not be trusted."""
    identity = {
        "ngspice_binary": "/bin/ngspice",
        "binary_sha256": "c" * 64,
        "version_banner": _BANNER,
        "launcher_target": "/opt/gone/bin/ngspice",
        "launcher_chain_sha256": None,
    }
    path = _write_checkpoint(tmp_path, identity)

    reused, _, checkpoint = sim.restore_checkpoint(path, "fp", engine_identity=identity)

    assert reused == {} and checkpoint.discarded_corners == 1


def test_a_target_that_cannot_be_opened_prevents_reuse_without_failing(
    tmp_path, monkeypatch
):
    """The target exists but will not open (mode 0o000): the chain still
    reads, its hash does not, and the identity comes back with the hash
    ``None`` instead of raising -- a ``--resume`` run is never failed for it."""
    launcher, target = _pair(tmp_path)
    target.chmod(0o000)
    if not os.access(target, os.R_OK):
        identity = _identity(monkeypatch, launcher)

        assert identity["launcher_target"] == str(target)
        assert identity["launcher_chain_sha256"] is None
        path = _write_checkpoint(tmp_path, identity)
        reused, _, checkpoint = sim.restore_checkpoint(
            path, "fp", engine_identity=identity
        )
        assert reused == {} and checkpoint.discarded_corners == 1
    else:
        pytest.skip("this user reads anything")


def test_a_launcher_that_cannot_be_read_resumes_on_its_own_digest_and_banner(
    tmp_path, monkeypatch
):
    """The documented remaining case: an unreadable launcher hides a
    replacement with an identical banner, as a wrapper always did."""
    launcher, _ = _pair(tmp_path, '#!/bin/sh\nexec "${REAL:-/opt/ngspice}" "$@"\n')
    identity = _identity(monkeypatch, launcher)
    assert identity["launcher_target"] is None
    assert identity["launcher_chain_sha256"] is None
    path = _write_checkpoint(tmp_path, identity)

    reused, _, checkpoint = sim.restore_checkpoint(path, "fp", engine_identity=identity)

    assert set(reused) == {"c0"} and checkpoint.discarded_corners == 0


def test_the_discard_notice_names_the_launcher_target_digest(
    tmp_path, monkeypatch, capsys
):
    outer, inner, _ = _pair_with_inner_wrapper(tmp_path)
    before = _identity(monkeypatch, outer)
    path = _write_checkpoint(tmp_path, before)
    inner.write_bytes(b"#!/bin/sh\n# build B\n")
    after = _identity(monkeypatch, outer)
    monkeypatch.setattr(
        sim_resume_engine, "local_engine_identity", lambda binary: after
    )

    sim_resume_engine.open_resume_checkpoint(
        path,
        True,
        lambda: "fp",
        SimpleNamespace(
            backend="local", engine="ngspice", ngspice_binary=str(outer), request={}
        ),
    )

    notice = capsys.readouterr().err
    target = before["launcher_chain_sha256"][-1][:12]
    assert (
        f"sha256 {before['binary_sha256'][:12]} (launcher of sha256 {target})" in notice
    )


@needs_ngspice
def test_a_rebuilt_target_behind_an_unchanged_launcher_reruns_every_corner(
    tmp_path, monkeypatch
):
    """The engine replaced beneath two unchanged-or-edited launchers whose
    banner never moves: the same resolved path, a different file along the
    chain, every corner re-run."""
    outer, inner, _ = _pair_with_inner_wrapper(tmp_path)
    real = _executable(
        tmp_path / "real/ngspice", f'#!/bin/sh\nexec "{_REAL_NGSPICE}" "$@"\n'.encode()
    )
    _executable(inner, f'#!/bin/sh\n# build A\nexec "{real}" "$@"\n'.encode())
    monkeypatch.setenv("KLT_NGSPICE_BINARY", str(outer))
    _write_divider(tmp_path)
    request = _local_request(tmp_path)
    artifacts = tmp_path / "results"
    with monkeypatch.context() as patch:
        _interrupt_after_first_record(patch)
        with pytest.raises(_Interrupted):
            sim.run_sim(str(request), artifacts_dir=str(artifacts), resume=True)
    control = tmp_path / "control"
    shutil.copytree(artifacts, control)
    recorded = json.loads((artifacts / "checkpoint.json").read_text())[
        "engine_identity"
    ]
    assert recorded["launcher_chain_sha256"][0] == _sha(inner.read_bytes())

    build_a = inner.read_bytes()
    _executable(inner, build_a.replace(b"# build A", b"# build B"))
    resumed = sim.run_sim(str(request), artifacts_dir=str(artifacts), resume=True)
    _executable(inner, build_a)
    kept = sim.run_sim(str(request), artifacts_dir=str(control), resume=True)

    assert resumed["environment"]["resume"]["resumed_corners"] == 0
    assert kept["environment"]["resume"]["resumed_corners"] == 1
    assert _vout(resumed) == _vout(kept) == pytest.approx([0.5, 0.6, 0.7], abs=1e-5)
    assert resumed["status"] == kept["status"] == "pass"
