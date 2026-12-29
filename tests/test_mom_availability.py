"""``klt mom --help`` reports whether the solver can run here (issue #11806).

Needs no Rust toolchain and no built extension: each availability state is
simulated, so this runs the same with or without ``klt_mom_native`` installed.
"""

from __future__ import annotations

import importlib.machinery
import importlib.util
import json
import os
import shlex
import subprocess
import sys
from pathlib import Path
from types import ModuleType

import klayout.db as kdb
import pytest

import klayout_tools
from klayout_tools.cli import main, mom_cmd

MODULE = "klt_mom_native"
COMMIT = "0123456789abcdef0123456789abcdef01234567"


def _mom_help(capsys) -> str:
    with pytest.raises(SystemExit) as exit_info:
        main(["mom", "--help"])
    assert exit_info.value.code == 0
    captured = capsys.readouterr()
    assert captured.err == ""
    assert "usage: klt mom" in captured.out
    return captured.out


def _make_missing(monkeypatch):
    # `None` in sys.modules makes the import raise ModuleNotFoundError.
    monkeypatch.setitem(sys.modules, MODULE, None)


def test_help_reports_importable_extension(monkeypatch, capsys):
    monkeypatch.setitem(sys.modules, MODULE, ModuleType(MODULE))
    out = _mom_help(capsys)
    assert f"{MODULE}: available (importable by {sys.executable})" in out
    assert "unavailable" not in out
    assert "pip install" not in out


@pytest.mark.parametrize(
    "has_pip, installer",
    [
        (True, "'/opt/my tools/bin/python' -m pip install --force-reinstall"),
        (
            False,
            "uv pip install --python '/opt/my tools/bin/python'"
            " --reinstall-package klt-mom-native",
        ),
    ],
)
def test_help_reports_missing_extension_with_pinned_setup(
    monkeypatch, capsys, has_pip, installer
):
    _make_missing(monkeypatch)
    monkeypatch.setattr(sys, "executable", "/opt/my tools/bin/python")
    monkeypatch.setattr(
        importlib.util, "find_spec", lambda name: object() if has_pip else None
    )
    monkeypatch.setattr(mom_cmd, "identity", lambda: {"git_commit": COMMIT})
    out = _mom_help(capsys)
    requirement = (
        f"klt-mom-native @ git+https://github.com/2AMLogic/klayout-tools@{COMMIT}"
        "#subdirectory=native/mom"
    )
    assert f"{MODULE}: unavailable (not importable by {sys.executable})" in out
    assert "ModuleNotFoundError" in out
    assert "cargo/rustc" in out
    assert f"    {installer} {shlex.quote(requirement)}\n" in out
    assert "Building the native extension" in out
    assert "Traceback" not in out


def test_help_points_to_matching_archive_without_a_recorded_commit(monkeypatch, capsys):
    _make_missing(monkeypatch)
    monkeypatch.setattr(importlib.util, "find_spec", lambda name: object())
    monkeypatch.setattr(mom_cmd, "identity", lambda: {"git_commit": None})
    out = _mom_help(capsys)
    assert "no recorded source commit" in out
    assert "from the root of the source archive used to build it" in out
    python = shlex.quote(sys.executable)
    assert f"    {python} -m pip install --force-reinstall ./native/mom\n" in out
    assert "git+" not in out


def test_help_recommends_reinstalling_an_unloadable_extension(tmp_path):
    """Leave distribution metadata in place when the loader rejects the binary."""
    suffix = importlib.machinery.EXTENSION_SUFFIXES[0]
    binary = tmp_path / f"{MODULE}{suffix}"
    binary.write_bytes(b"not a shared object")
    dist_info = tmp_path / "klt_mom_native-0.1.0.dist-info"
    dist_info.mkdir()
    (dist_info / "METADATA").write_text(
        "Metadata-Version: 2.1\nName: klt-mom-native\nVersion: 0.1.0\n"
    )
    (dist_info / "RECORD").write_text(
        f"{binary.name},,\n{dist_info.name}/METADATA,,\n{dist_info.name}/RECORD,,\n"
    )
    source = str(Path(klayout_tools.__file__).parents[1])
    result = subprocess.run(
        [sys.executable, "-m", "klayout_tools.cli", "mom", "--help"],
        env={**os.environ, "PYTHONPATH": os.pathsep.join([str(tmp_path), source])},
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    assert f"{MODULE}: unavailable" in result.stdout
    assert "ImportError" in result.stdout
    assert (
        " -m pip install --force-reinstall " in result.stdout
        or " --reinstall-package klt-mom-native " in result.stdout
    )
    assert "Traceback" not in result.stdout + result.stderr


def test_building_the_parser_does_not_probe(monkeypatch):
    monkeypatch.setattr(mom_cmd, "solver_status", lambda: pytest.fail("probed"))
    assert main(["version"]) == 0


def test_solve_without_extension_still_exits_one(monkeypatch, tmp_path, capsys):
    _make_missing(monkeypatch)
    layout = kdb.Layout()
    cell = layout.create_cell("TOP")
    cell.shapes(layout.layer(1, 0)).insert(kdb.Box(0, 0, 1000, 1000))
    gds = tmp_path / "plate.gds"
    layout.write(str(gds))
    spec = tmp_path / "plate.mom.json"
    spec.write_text(
        json.dumps(
            {
                "background_permittivity": 1.0,
                "stackup": [{"layer": "1/0", "conductor": "p", "z0_um": 0, "z1_um": 0}],
            }
        )
    )
    assert main(["mom", str(gds), str(spec), "--format", "json"]) == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    message = json.loads(captured.err)["error"]["message"]
    assert f"the {MODULE} extension is not installed" in message
    assert "klt mom --help" in message
