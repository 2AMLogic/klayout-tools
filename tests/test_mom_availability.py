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


def test_help_reports_missing_extension_with_setup_route(monkeypatch, capsys):
    _make_missing(monkeypatch)
    monkeypatch.setattr(mom_cmd, "identity", lambda: {"git_commit": COMMIT})
    out = _mom_help(capsys)
    assert f"{MODULE}: unavailable (not importable by {sys.executable})" in out
    assert "ModuleNotFoundError" in out
    assert "cargo/rustc" in out
    assert (
        f"'klt-mom-native @ git+https://github.com/2AMLogic/klayout-tools@{COMMIT}"
        "#subdirectory=native/mom'"
    ) in out
    assert "Building the native extension" in out
    assert "Traceback" not in out


@pytest.mark.parametrize(
    "has_pip, installer",
    [(True, "{python} -m pip install"), (False, "uv pip install --python {python}")],
)
def test_install_command_targets_the_running_interpreter(
    monkeypatch, has_pip, installer
):
    monkeypatch.setattr(sys, "executable", "/opt/my tools/bin/python")
    monkeypatch.setattr(
        importlib.util, "find_spec", lambda name: object() if has_pip else None
    )
    monkeypatch.setattr(mom_cmd, "identity", lambda: {"git_commit": None})
    command = mom_cmd._install_command()
    assert command.startswith(installer.format(python="'/opt/my tools/bin/python'"))
    # With no recorded commit the source is unpinned rather than "@None".
    assert shlex.split(command)[-1] == (
        "klt-mom-native @ git+https://github.com/2AMLogic/klayout-tools"
        "#subdirectory=native/mom"
    )


def test_help_survives_an_unloadable_extension(tmp_path):
    """A shared object the dynamic loader rejects, in a real interpreter."""
    suffix = importlib.machinery.EXTENSION_SUFFIXES[0]
    (tmp_path / f"{MODULE}{suffix}").write_bytes(b"not a shared object")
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
