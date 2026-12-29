"""`engine_build` when the located `ngspice` is a launcher script (issue
#11664): the local probe and the client/worker comparison.

`environment.engine_build.binary_sha256` is the digest of the file the
resolved path names, and on many hosts that file is a small `#!/bin/sh`
launcher that `exec`s the simulator from a versioned directory. The digest
then identifies the launcher, not the build, and stays put across rebuilds
of the binary behind it -- while `version_banner`, obtained by running the
launcher, comes from the binary. The probe now says which of the two the
file is (`binary_kind`) and, when the launcher's `exec` can be read with
certainty, names and hashes the file it ends at; the comparison reads each
side's simulator digest, never a launcher's script.

Every case here is a stub launcher plus a separate stub target whose hashes
are computed independently; `--version` is faked, so nothing executes. The
reader itself is `tests/test_ngspice_launcher.py`.
"""

from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path

import pytest

from helpers.subprocess_fakes import fake_completed
from klayout_tools import ngspice_build, sim, sim_batch
from klayout_tools.sim_batch_worker_engine_build import portable_batch_report
from test_sim import _engine_build_request, _stub_subprocess_run
from test_sim_engine_build_host import _batch_report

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


# --------------------------------------------------------------------------- #
# The local probe
# --------------------------------------------------------------------------- #


def test_a_launcher_is_named_and_its_target_hashed(tmp_path, monkeypatch):
    launcher, target = _pair(tmp_path)

    build = _probe(monkeypatch, launcher)

    assert build == {
        "version_banner": _BANNER,
        # Unchanged in meaning: the file the resolved path names.
        "binary_sha256": _sha(launcher.read_bytes()),
        "probe": "ok",
        "reason": None,
        "binary_kind": "launcher",
        "launcher_target": str(target),
        "launcher_target_sha256": _sha(_TARGET),
    }
    assert build["binary_sha256"] != build["launcher_target_sha256"]


def test_rebuilding_the_target_behind_an_unchanged_launcher_moves_the_digest(
    tmp_path, monkeypatch
):
    launcher, target = _pair(tmp_path)
    before = _probe(monkeypatch, launcher)

    target.write_bytes(_TARGET.replace(b"build A", b"build B"))
    after = _probe(monkeypatch, launcher)

    assert after["binary_sha256"] == before["binary_sha256"]
    assert after["launcher_target"] == before["launcher_target"]
    assert after["launcher_target_sha256"] != before["launcher_target_sha256"]
    assert after["launcher_target_sha256"] == _sha(target.read_bytes())


@pytest.mark.parametrize("via_symlink", [False, True])
def test_a_binary_executed_directly_reports_as_before(
    tmp_path, monkeypatch, via_symlink
):
    """A binary -- reached through a symlink or not -- keeps `binary_sha256`
    exactly as before, and nothing claims a launcher."""
    target = _executable(tmp_path / "ngspice-47p1/bin/ngspice", _TARGET)
    binary = target
    if via_symlink:
        binary = tmp_path / "bin/ngspice"
        binary.parent.mkdir()
        binary.symlink_to(target)

    build = _probe(monkeypatch, binary)

    assert build["binary_sha256"] == _sha(_TARGET)
    assert build["binary_kind"] == "binary"
    assert build["launcher_target"] is None
    assert build["launcher_target_sha256"] is None


@pytest.mark.parametrize(
    "body",
    [
        '#!/bin/sh\nexec "${REAL:-/opt/ngspice}" "$@"\n',
        "#!/bin/sh\nif [ -x /opt/a ]; then exec /opt/a; else exec /opt/b; fi\n",
        '#!/bin/sh\nexec ngspice-47p1 "$@"\n',
        "#!/usr/bin/env python3\nimport os\nos.execv('/opt/ngspice', ['ngspice'])\n",
    ],
    ids=["variable", "conditional", "path-lookup", "python"],
)
def test_an_unreadable_target_is_unknown_and_the_probe_still_succeeds(
    tmp_path, monkeypatch, body
):
    launcher, _ = _pair(tmp_path, body)

    build = _probe(monkeypatch, launcher)

    assert build["probe"] == "ok" and build["reason"] is None
    assert build["version_banner"] == _BANNER
    assert build["binary_kind"] == "launcher"
    assert build["launcher_target"] is None
    assert build["launcher_target_sha256"] is None


def test_a_determinable_target_that_cannot_be_hashed_is_named_without_a_digest(
    tmp_path, monkeypatch
):
    launcher = _executable(
        tmp_path / "bin/ngspice", b'#!/bin/sh\nexec "/opt/removed/bin/ngspice" "$@"\n'
    )

    build = _probe(monkeypatch, launcher)

    assert build["launcher_target"] == "/opt/removed/bin/ngspice"
    assert build["launcher_target_sha256"] is None
    assert build["probe"] == "ok"


def test_a_missing_executable_has_no_digest_and_no_kind(monkeypatch, tmp_path):
    build = _probe(monkeypatch, tmp_path / "gone")

    assert build["binary_sha256"] is None and build["binary_kind"] is None
    assert build["launcher_target"] is None
    assert build["launcher_target_sha256"] is None


def test_a_local_report_carries_the_launcher_account(tmp_path, monkeypatch):
    launcher, target = _pair(tmp_path)
    _stub_subprocess_run(monkeypatch)
    request = _engine_build_request(tmp_path)
    document = json.loads(request.read_text())
    document["options"] = {"ngspice_binary": str(launcher)}
    request.write_text(json.dumps(document))

    build = sim.run_sim(str(request))["environment"]["engine_build"]

    assert build["binary_kind"] == "launcher"
    assert build["launcher_target"] == str(target)
    assert build["launcher_target_sha256"] == _sha(_TARGET)
    assert build["binary_sha256"] == _sha(launcher.read_bytes())


# --------------------------------------------------------------------------- #
# Reading the simulator's digest
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    ("build", "expected"),
    [
        ({"binary_sha256": "a" * 64}, "a" * 64),
        ({"binary_sha256": "A" * 64, "binary_kind": "binary"}, "a" * 64),
        (
            {
                "binary_sha256": "a" * 64,
                "binary_kind": "launcher",
                "launcher_target_sha256": "B" * 64,
            },
            "b" * 64,
        ),
        ({"binary_sha256": "a" * 64, "binary_kind": "launcher"}, None),
        (
            {
                "binary_sha256": "a" * 64,
                "binary_kind": "launcher",
                "launcher_target_sha256": "short",
            },
            None,
        ),
        ({"binary_sha256": "g" * 64}, None),
        ({}, None),
        (None, None),
    ],
    ids=[
        "legacy-capture",
        "binary",
        "launcher",
        "launcher-unknown",
        "launcher-malformed",
        "malformed",
        "empty",
        "none",
    ],
)
def test_simulator_digest_is_the_target_for_a_launcher_and_the_file_otherwise(
    build, expected
):
    assert ngspice_build.simulator_digest(build) == expected


# --------------------------------------------------------------------------- #
# Client/worker comparison
# --------------------------------------------------------------------------- #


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


def test_a_client_launcher_and_a_worker_binary_compare_by_the_target():
    """Before: `mismatch`, the launcher's script against the worker's binary."""
    comparison = sim_batch._compare_engine_builds(
        _binary_build(_CLIENT), _launcher_build(_CLIENT)
    )

    assert comparison == {"status": "match", "digest": "match"}


def test_a_client_launcher_of_another_build_is_a_mismatch():
    comparison = sim_batch._compare_engine_builds(
        _binary_build(_WORKER), _launcher_build(_CLIENT)
    )

    assert comparison == {"status": "match", "digest": "mismatch"}


def test_the_same_launcher_script_hides_two_builds_no_longer():
    """Before: `match`, both scripts being the same file."""
    comparison = sim_batch._compare_engine_builds(
        _launcher_build(_WORKER), _launcher_build(_CLIENT)
    )

    assert comparison == {"status": "match", "digest": "mismatch"}
    same = sim_batch._compare_engine_builds(
        _launcher_build(_CLIENT), _launcher_build(_CLIENT)
    )
    assert same == {"status": "match", "digest": "match"}


@pytest.mark.parametrize("side", ["worker", "client"])
def test_a_launcher_whose_target_is_unknown_gets_no_digest_verdict(side):
    """Not `match`, not `mismatch`: the script's hash is never the basis."""
    builds = {
        "worker": _binary_build(_SCRIPT),
        "client": _launcher_build(None),
    }
    comparison = sim_batch._compare_engine_builds(builds["worker"], builds["client"])

    assert comparison == {"status": "match"}


def test_a_legacy_capture_beside_a_launcher_gets_no_digest_verdict():
    """An older worker capture names no kind, so its digest is its file's --
    which may be the same launcher script."""
    legacy = {"version_banner": "ngspice-47", "binary_sha256": _SCRIPT}

    comparison = sim_batch._compare_engine_builds(legacy, _launcher_build(None))

    assert comparison == {"status": "match"}


def test_batch_report_compares_a_client_launcher_by_its_target(tmp_path, monkeypatch):
    launcher, target = _pair(tmp_path)
    client_build = _probe(monkeypatch, launcher)
    monkeypatch.setattr(sim, "_probe_engine_build", lambda _: dict(client_build))
    environment = _batch_report(
        tmp_path,
        monkeypatch,
        simulator={
            "version_banner": _BANNER,
            "binary_sha256": _sha(_TARGET),
            "binary_kind": "binary",
        },
    )["environment"]

    client = environment["client_engine_build"]
    assert client["binary_kind"] == "launcher"
    # #9187: an off-host report carries no client path -- the digest stays.
    assert client["launcher_target"] is None
    assert client["launcher_target_sha256"] == _sha(_TARGET)
    assert str(tmp_path) not in json.dumps(environment)
    comparison = environment["remote"]["worker_environment"]["engine_build_comparison"]
    assert comparison == {"status": "match", "digest": "match"}


# --------------------------------------------------------------------------- #
# --portable-paths and klt pdk osdi
# --------------------------------------------------------------------------- #


def test_portable_paths_reduces_a_local_launcher_target_to_its_basename():
    report = {
        "environment": {
            "engine_host": "local",
            "ngspice_binary": "/home/me/bin/ngspice",
            "engine_build": {
                **_launcher_build("a" * 64),
                "launcher_target": "/opt/ngspice-47p1/bin/ngspice",
            },
        }
    }

    environment = portable_batch_report(report, enabled=True)["environment"]

    assert environment["ngspice_binary"] == "ngspice"
    assert environment["engine_build"]["launcher_target"] == "ngspice"
    assert environment["engine_build"]["launcher_target_sha256"] == "a" * 64


def test_portable_paths_leaves_an_off_host_launcher_target_alone():
    report = {
        "environment": {
            "engine_host": "worker",
            "engine_build": {
                **_launcher_build("a" * 64),
                "launcher_target": "/opt/ngspice/bin/ngspice",
            },
        }
    }

    environment = portable_batch_report(report, enabled=True)["environment"]

    assert environment["engine_build"]["launcher_target"] == "/opt/ngspice/bin/ngspice"


def test_osdi_load_probe_says_its_digest_covers_a_launcher(
    tmp_path, monkeypatch, capsys
):
    """The OSDI probe's stand-in ngspice is a `#!python` script: a launcher
    whose target klt cannot read, so `binary_sha256` is named as the
    script's and no simulator digest is claimed."""
    from klayout_tools.cli import main
    from test_pdk_osdi import install

    variant = install(tmp_path)
    binary = tmp_path / "ngspice"
    binary.write_text(
        f"""#!{sys.executable}
import sys
from pathlib import Path
if '--version' in sys.argv:
 print('ngspice-46 test build'); sys.exit(0)
print('default : A simulator independent device loaded with OSDI')
deck = Path(sys.argv[-1]).read_text()
if 'pre_osdi' not in deck: sys.exit(0)
model = Path('model.osdi').read_text()
print(model.split('.')[0] + ' : A simulator independent device loaded with OSDI')
"""
    )
    binary.chmod(0o755)
    monkeypatch.setenv("PATH", str(tmp_path))

    assert (
        main(
            [
                "pdk",
                "osdi",
                "--pdk",
                "ihp-sg13g2",
                "--pdk-root",
                str(variant),
                "--load-probe",
                "--format",
                "json",
            ]
        )
        == 0
    )
    report = json.loads(capsys.readouterr().out)

    assert report["load_probe"]["engine_build"] == {
        "binary_sha256": _sha(binary.read_bytes()),
        "binary_kind": "launcher",
        "launcher_target": None,
        "launcher_target_sha256": None,
    }
    assert report["load_probe"]["engine_version"] == "46"
