"""The batch worker capture when the selected `ngspice` is a launcher script
(issue #11664).

`worker_environment.simulator.binary_sha256` is the digest of the file the
worker's `shutil.which` selected, which may be a `#!/bin/sh` launcher rather
than the simulator. The capture program -- the stdlib-only template in
`sim_batch_contract_worker_capture.py`, which inlines the same
`_ngspice_launcher` reader the client's probe uses -- now also says what the
file is and hashes the launcher's target; the client re-validates and bounds
that account in `_bounded_simulator`, and `_worker_engine_build` carries it
onto an off-host report under the same agreement rule as the digest.
"""

from __future__ import annotations

import hashlib
import json
import subprocess
import sys
from pathlib import Path

import pytest

from helpers.subprocess_fakes import fake_completed
from klayout_tools import (
    sim,
    sim_batch,
    sim_batch_contract_worker,
    sim_batch_worker_engine_build,
)
from test_sim_batch import _run_capture_program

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


def _capture_of(tmp_path, body: str) -> dict:
    return _run_capture_program(tmp_path, ngspice_script=body)["simulator"]


_SCRIPT, _CLIENT, _WORKER = "c" * 64, "a" * 64, "b" * 64


def _launcher_build(target_sha256: str | None, *, script: str = _SCRIPT) -> dict:
    return {
        "version_banner": "ngspice-47",
        "binary_sha256": script,
        "binary_kind": "launcher",
        "launcher_target_sha256": target_sha256,
    }


def _binary_build(sha256: str) -> dict:
    return {
        "version_banner": "ngspice-47",
        "binary_sha256": sha256,
        "binary_kind": "binary",
    }


# --------------------------------------------------------------------------- #
# The worker capture
# --------------------------------------------------------------------------- #


def _capture_of(tmp_path, body: str) -> dict:
    return _run_capture_program(tmp_path, ngspice_script=body)["simulator"]


def test_the_worker_capture_names_a_launcher_and_hashes_its_target(tmp_path):
    target = _executable(tmp_path / "ngspice-47p1/bin/ngspice", _TARGET)

    captured = _capture_of(
        tmp_path, f'#!/bin/sh\nSPICE_LIB_DIR=/opt/x\nexec "{target}" "$@"\n'
    )

    assert captured["binary_kind"] == "launcher"
    assert captured["launcher_target"] == str(target)
    assert captured["launcher_target_sha256"] == _sha(_TARGET)
    assert captured["binary_sha256"] == _sha(
        f'#!/bin/sh\nSPICE_LIB_DIR=/opt/x\nexec "{target}" "$@"\n'.encode()
    )


def test_the_worker_capture_reads_a_plain_exec_as_a_launcher_of_unknown(tmp_path):
    captured = _capture_of(tmp_path, "#!/bin/sh\nprintf 'ngspice-46 build A\\n'\n")

    assert captured["binary_kind"] == "launcher"
    assert captured["launcher_target"] is None
    assert captured["launcher_target_sha256"] is None


def test_the_worker_capture_names_a_non_script_a_binary(tmp_path):
    plain = tmp_path / "wbin"
    plain.mkdir()
    (plain / "ngspice").write_bytes(_TARGET)
    (plain / "ngspice").chmod(0o755)
    out = tmp_path / "worker_environment.json"
    subprocess.run(
        [
            sys.executable,
            "-I",
            "-c",
            sim_batch._WORKER_CAPTURE_PROGRAM,
            str(out),
            "",
            "sky130A",
            "0",
        ],
        env={"PATH": f"{plain}:/usr/bin:/bin"},
        check=True,
        capture_output=True,
        timeout=60,
    )
    captured = json.loads(out.read_text())["simulator"]

    assert captured["binary_kind"] == "binary"
    assert captured["binary_sha256"] == _sha(_TARGET)
    assert "launcher_target" not in captured


def test_collected_worker_environment_keeps_the_launcher_account(tmp_path):
    target = _executable(tmp_path / "ngspice-47p1/bin/ngspice", _TARGET)
    captured = _capture_of(tmp_path, f'#!/bin/sh\nexec "{target}" "$@"\n')
    (tmp_path / "worker_environment.json").write_text(
        json.dumps({"schema": 1, "simulator": captured})
    )

    simulator = sim_batch._read_worker_environment(
        str(tmp_path), {"engine": "ngspice"}
    )["simulator"]

    assert simulator["binary_kind"] == "launcher"
    assert simulator["launcher_target"] == str(target)
    assert simulator["launcher_target_sha256"] == _sha(_TARGET)


@pytest.mark.parametrize(
    ("raw", "kept"),
    [
        (
            {
                "binary_kind": "launcher",
                "launcher_target": "relative/path",
                "launcher_target_sha256": "a" * 64,
            },
            {
                "binary_kind": "launcher",
                "launcher_target": None,
                "launcher_target_sha256": "a" * 64,
            },
        ),
        (
            {
                "binary_kind": "launcher",
                "launcher_target": "/abs",
                "launcher_target_sha256": "A" * 64,
            },
            {
                "binary_kind": "launcher",
                "launcher_target": "/abs",
                "launcher_target_sha256": "a" * 64,
            },
        ),
        (
            {
                "binary_kind": "launcher",
                "launcher_target": "/abs",
                "launcher_target_sha256": "bad",
            },
            {
                "binary_kind": "launcher",
                "launcher_target": "/abs",
                "launcher_target_sha256": None,
            },
        ),
        ({"binary_kind": "wrapper"}, {}),
        ({"binary_kind": None}, {}),
        ({"launcher_target": "/abs", "launcher_target_sha256": "a" * 64}, {}),
    ],
    ids=[
        "relative-target",
        "case",
        "malformed-digest",
        "unknown-kind",
        "null-kind",
        "orphan-keys",
    ],
)
def test_client_side_revalidation_bounds_the_launcher_account(raw, kept):
    simulator = sim_batch_contract_worker._bounded_simulator(
        {"binary_sha256": "c" * 64, "version_banner": "ngspice-47", **raw},
        {"engine": "ngspice"},
    )

    assert {
        k: v for k, v in simulator.items() if k.startswith(("binary_kind", "launcher"))
    } == kept


def test_a_launcher_account_without_a_digest_is_dropped():
    """Xyce requests and `--omit-binary-digest` captures hash nothing, so
    nothing may claim a kind beside no digest."""
    simulator = sim_batch_contract_worker._bounded_simulator(
        {"binary_kind": "launcher", "launcher_target": "/abs"}, {"engine": "xyce"}
    )

    assert "binary_kind" not in simulator and "launcher_target" not in simulator


def test_worker_engine_build_agrees_on_the_launcher_account():
    members = [
        {
            "worker_environment": {
                "capture": "ok",
                "simulator": {
                    **_launcher_build("a" * 64),
                    "launcher_target": "/opt/a/bin/ngspice",
                },
            }
        },
        {
            "worker_environment": {
                "capture": "ok",
                "simulator": {
                    **_launcher_build("A" * 64),
                    "launcher_target": "/opt/a/bin/ngspice",
                },
            }
        },
    ]

    build = sim_batch_worker_engine_build._worker_engine_build(
        [m["worker_environment"]["simulator"] for m in members]
    )

    assert build["binary_kind"] == "launcher"
    assert build["launcher_target"] == "/opt/a/bin/ngspice"
    assert build["launcher_target_sha256"] == "a" * 64
    assert build["probe"] == "ok"


def test_sharded_launchers_with_different_targets_disagree():
    members = [_launcher_build("a" * 64), _launcher_build("b" * 64)]

    build = sim_batch_worker_engine_build._worker_engine_build(members)

    assert build["launcher_target_sha256"] is None
    assert build["probe"] == "disagreement"


def test_a_member_without_a_kind_leaves_the_kind_unsaid():
    build = sim_batch_worker_engine_build._worker_engine_build(
        [_binary_build("a" * 64), {"binary_sha256": "a" * 64}]
    )

    assert build["binary_kind"] is None and build["binary_sha256"] == "a" * 64
