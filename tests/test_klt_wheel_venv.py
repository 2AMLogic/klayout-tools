"""Offline tests for `scripts/_klt_wheel_venv.py`, the shipped ``klt`` wheel's
throwaway venv shared by the gf180 single-pin live check (#9202) and the
sky130 SRAM SPEF benchmark (#9372).

The installer runs two subprocesses -- ``venv``, then ``pip install`` -- and
nothing here does: every command is recorded and answered in place, so what
is pinned is the venv path, the pip command line with and without the
wheel's KLayout pin, the log tails and the failure, the same at both call
sites. The pin reader is exercised here and through each driver's own test
file.
"""

from __future__ import annotations

import ast
import importlib.util
import subprocess
import sys
import zipfile
from itertools import chain, repeat
from pathlib import Path

import pytest

SCRIPTS_DIR = Path(__file__).parent.parent / "scripts"


def _load(name: str):
    if name in sys.modules:  # another test module already imported it
        return sys.modules[name]
    spec = importlib.util.spec_from_file_location(name, SCRIPTS_DIR / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


venv = _load("_klt_wheel_venv")


def _wheel(directory: Path, build_info: str = "KLAYOUT_VERSION_EXPECTED = '0.30.14'\n"):
    directory.mkdir(parents=True, exist_ok=True)
    wheel = directory / "klayout_tools-0.whl"
    with zipfile.ZipFile(wheel, "w") as archive:
        archive.writestr("klayout_tools/_build_info.py", build_info)
    return wheel


class _Recorder:
    """``subprocess.run`` as the installer sees it: every command recorded,
    answered with the next of ``codes`` (then success) and long,
    distinguishable output."""

    def __init__(self, codes=()):
        self.commands: list[list[str]] = []
        self.codes = chain(codes, repeat(0))

    def __call__(self, command, *, capture_output, text):
        assert (capture_output, text) == (True, True)
        self.commands.append(command)
        return subprocess.CompletedProcess(
            command, next(self.codes), stdout="O" * 2000, stderr="E" * 2000
        )


def _install(monkeypatch, codes=()):
    recorder = _Recorder(codes)
    monkeypatch.setattr(venv.subprocess, "run", recorder)
    return recorder


def test_a_pinned_wheel_installs_with_its_klayout_pin(tmp_path, monkeypatch):
    wheel = _wheel(tmp_path / "dist")
    target = tmp_path / "work" / ".venv-after"
    log: list[str] = []
    recorder = _install(monkeypatch)

    python = venv.ensure_klt_venv(wheel, target, log)

    assert python == target / "bin" / "python"
    assert target.parent.is_dir()
    assert recorder.commands == [
        [sys.executable, "-m", "venv", str(target)],
        [
            str(target / "bin" / "python"),
            "-m",
            "pip",
            "install",
            "--quiet",
            str(wheel),
            "klayout==0.30.14",
        ],
    ]
    assert log == [
        f"$ {' '.join(command)}\n" + "O" * 1500 + "E" * 1500
        for command in recorder.commands
    ]


def test_a_wheel_without_a_pin_installs_no_klayout_pin(tmp_path, monkeypatch):
    wheel = _wheel(tmp_path / "dist", "GIT_COMMIT = None\n")
    recorder = _install(monkeypatch)

    venv.ensure_klt_venv(wheel, tmp_path / "work" / ".venv-control", [])

    assert recorder.commands[1][-2:] == ["--quiet", str(wheel)]


def test_only_an_existing_venv_is_rebuilt(tmp_path, monkeypatch):
    """A venv an earlier run left is removed first, so its interpreter is
    this run's; a directory that is not one is left alone."""
    stale = tmp_path / "stale"
    (stale / "bin").mkdir(parents=True)
    (stale / "bin" / "python").write_text("")
    other = tmp_path / "other"
    other.mkdir()
    _install(monkeypatch)

    venv.ensure_klt_venv(_wheel(tmp_path / "dist"), stale, [])
    venv.ensure_klt_venv(_wheel(tmp_path / "dist"), other, [])

    assert not stale.exists()
    assert other.is_dir()


@pytest.mark.parametrize(
    "codes, failed_at",
    [((1,), "venv"), ((0, 1), "pip")],
)
def test_a_failed_subprocess_stops_the_install_with_its_log(
    tmp_path, monkeypatch, codes, failed_at
):
    target = tmp_path / "work" / ".venv-after"
    log: list[str] = []
    recorder = _install(monkeypatch, codes)

    with pytest.raises(RuntimeError, match="cannot install the shipped klt wheel"):
        venv.ensure_klt_venv(_wheel(tmp_path / "dist"), target, log)

    assert len(recorder.commands) == len(codes)
    assert recorder.commands[-1][2] == failed_at
    assert log == [
        f"$ {' '.join(command)}\n" + "O" * 1500 + "E" * 1500
        for command in recorder.commands
    ]


def test_the_module_is_standard_library_only():
    """A driver imports it under the job interpreter before its venv exists,
    where nothing but the standard library is guaranteed."""
    tree = ast.parse((SCRIPTS_DIR / "_klt_wheel_venv.py").read_text())
    imported = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            imported.add(node.module.split(".")[0])

    assert imported <= set(sys.stdlib_module_names)
