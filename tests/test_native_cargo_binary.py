"""Locating cargo-built native binaries (`klt-techmap`, `klt-wave`) wherever
cargo put them -- issue #3189.

Cargo builds into ``<crate>/target`` only by default: ``CARGO_TARGET_DIR``
or a cargo config's ``build.target-dir`` redirect it, and a hardcoded
``<crate>/target/...`` then reported a built binary as missing.

Also covered: the wheel-installed form of such a binary (issue #11114) --
the ``klt-wave-native`` maturin ``bindings = "bin"`` wheel is nothing but
the executable, which the installer moves into an environment's scripts
directory. ``find_installed_binary`` takes the installed RECORD's location
for it (installers rewrite that entry: ``uv`` a relative
``../../../bin/<name>``, ``pip`` a relative or absolute path) and otherwise
scans the scripts directories, so a ``uvx`` environment whose dependency
scripts are not on ``PATH`` still resolves.
"""

from __future__ import annotations

import importlib.metadata
import os
from pathlib import Path

import pytest

from klayout_tools import _native


@pytest.fixture(autouse=True)
def _isolated(monkeypatch):
    monkeypatch.delenv("CARGO_TARGET_DIR", raising=False)
    cached = _native._cargo_reported_target_dir
    cached.cache_clear()
    yield
    cached.cache_clear()


def _touch_binary(target_dir: Path, profile: str, name: str = "klt-x") -> str:
    path = target_dir / profile / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("#!/bin/sh\n")
    return str(path)


def _no_cargo_metadata(monkeypatch, reported: str | None = None) -> None:
    monkeypatch.setattr(_native, "_cargo_reported_target_dir", lambda _crate: reported)


def test_crate_local_release_preferred_over_debug(tmp_path, monkeypatch):
    _no_cargo_metadata(monkeypatch)
    crate = tmp_path / "crate"
    _touch_binary(crate / "target", "debug")
    release = _touch_binary(crate / "target", "release")
    assert _native.find_cargo_binary(str(crate), "klt-x") == release


def test_cargo_target_dir_env_is_honoured(tmp_path, monkeypatch):
    _no_cargo_metadata(monkeypatch)
    crate = tmp_path / "crate"
    crate.mkdir()
    shared = tmp_path / "shared-target"
    debug = _touch_binary(shared, "debug")
    monkeypatch.setenv("CARGO_TARGET_DIR", str(shared))
    assert _native.find_cargo_binary(str(crate), "klt-x") == debug


def test_relative_cargo_target_dir_resolves_against_the_crate(tmp_path, monkeypatch):
    _no_cargo_metadata(monkeypatch)
    crate = tmp_path / "crate"
    crate.mkdir()
    debug = _touch_binary(tmp_path / "out", "debug")
    monkeypatch.setenv("CARGO_TARGET_DIR", os.path.join("..", "out"))
    assert _native.find_cargo_binary(str(crate), "klt-x") == os.path.normpath(debug)


def test_cargo_config_target_dir_found_via_cargo_metadata(tmp_path, monkeypatch):
    crate = tmp_path / "crate"
    crate.mkdir()
    configured = tmp_path / "configured-target"
    release = _touch_binary(configured, "release")
    _no_cargo_metadata(monkeypatch, reported=str(configured))
    assert _native.find_cargo_binary(str(crate), "klt-x") == release


def test_missing_everywhere_returns_none(tmp_path, monkeypatch):
    _no_cargo_metadata(monkeypatch, reported=str(tmp_path / "nowhere"))
    assert _native.find_cargo_binary(str(tmp_path), "klt-x") is None


def test_cargo_metadata_absent_cargo_is_none(tmp_path, monkeypatch):
    monkeypatch.setattr(_native.shutil, "which", lambda _name: None)
    assert _native._cargo_reported_target_dir(str(tmp_path)) is None


def test_cargo_metadata_parses_target_directory(tmp_path, monkeypatch):
    class _Completed:
        returncode = 0
        stdout = '{"target_directory": "/somewhere/target", "packages": []}'

    monkeypatch.setattr(_native.shutil, "which", lambda _name: "/bin/cargo")
    monkeypatch.setattr(_native.subprocess, "run", lambda *_a, **_k: _Completed())
    assert _native._cargo_reported_target_dir(str(tmp_path)) == "/somewhere/target"


# ---------------------------------------------------------------------------
# Wheel-installed binaries (issue #11114): the `klt-wave-native` bin wheel
# ---------------------------------------------------------------------------

_DIST_INFO = "klt_wave_native-0.1.0.dist-info/"
_RECORDED_BY_UV = "../../../bin/klt-wave"


class _FakeDist:
    """A distribution installed under ``site_packages`` whose RECORD lists
    ``files`` (``None`` when there is no RECORD at all)."""

    def __init__(self, site_packages, files):
        self._site = site_packages
        self.files = files

    def locate_file(self, path):
        return self._site / str(path)


def _fake_environment(monkeypatch, tmp_path, *, files, user_site=True):
    """Pretend ``klt-wave-native`` is installed into ``<tmp>/venv`` the way
    ``uv`` lays it out (the distribution under ``lib/python3.12/site-packages``)
    with the given RECORD ``files``, that the interpreter's scripts directory
    is ``<tmp>/venv/bin`` and the user scheme's is ``<tmp>/userbin`` (only
    consulted when ``user_site``). Returns both scripts directories."""
    venv = tmp_path / "venv"
    scripts, user = venv / "bin", tmp_path / "userbin"

    def _distribution(name):
        if name != "klt-wave-native":
            raise importlib.metadata.PackageNotFoundError(name)
        return _FakeDist(venv / "lib" / "python3.12" / "site-packages", files)

    def _get_path(_name, scheme=None):
        return user if scheme else scripts

    monkeypatch.setattr(_native.importlib.metadata, "distribution", _distribution)
    monkeypatch.setattr(_native.site, "ENABLE_USER_SITE", user_site)
    monkeypatch.setattr(_native.sysconfig, "get_path", _get_path)
    return scripts, user


def test_installed_binary_follows_the_recorded_location(tmp_path, monkeypatch):
    scripts, _ = _fake_environment(
        monkeypatch,
        tmp_path,
        files=[_DIST_INFO + "METADATA", _RECORDED_BY_UV],
    )
    executable = _touch_binary(scripts, "", "klt-wave")
    assert _native.find_installed_binary("klt-wave-native", "klt-wave") == executable


def test_installed_binary_prefers_a_pip_target_trees_own_script(tmp_path, monkeypatch):
    """`pip install --target T` puts the script in `T/bin/` but records it as
    `../../bin/<name>`, relative to `T`. Both the path that names literally
    and the interpreter's scripts directory belong to other installations.
    A real dist-info, so `importlib.metadata` treats RECORD as it would."""
    target = tmp_path / "outer" / "inner" / "target"
    dist_info = target / _DIST_INFO
    dist_info.mkdir(parents=True)
    (dist_info / "METADATA").write_text("Name: klt-wave-native\nVersion: 0.1.0\n")
    (dist_info / "RECORD").write_text("../../bin/klt-wave,,\n")
    monkeypatch.syspath_prepend(str(target))
    scripts = tmp_path / "venv" / "bin"
    monkeypatch.setattr(_native.sysconfig, "get_path", lambda *_a, **_k: str(scripts))
    _touch_binary(scripts, "", "klt-wave")
    _touch_binary(tmp_path / "outer" / "bin", "", "klt-wave")
    executable = _touch_binary(target / "bin", "", "klt-wave")
    assert _native.find_installed_binary("klt-wave-native", "klt-wave") == executable


def test_installed_binary_accepts_an_absolute_recorded_location(tmp_path, monkeypatch):
    """`pip` has recorded scripts as absolute paths; `locate_file` returns
    those unchanged."""
    _fake_environment(monkeypatch, tmp_path, files=["/opt/prefix/bin/klt-wave"])
    monkeypatch.setattr(
        _native.os.path, "isfile", lambda path: path == "/opt/prefix/bin/klt-wave"
    )
    assert (
        _native.find_installed_binary("klt-wave-native", "klt-wave")
        == "/opt/prefix/bin/klt-wave"
    )


def test_installed_binary_falls_back_to_scripts_dir_on_a_stale_record(
    tmp_path, monkeypatch
):
    """A venv moved after installation leaves absolute RECORD paths pointing
    at the old location; the interpreter's scripts directory still has it."""
    scripts, _ = _fake_environment(
        monkeypatch, tmp_path, files=["/old/venv/bin/klt-wave"]
    )
    executable = _touch_binary(scripts, "", "klt-wave")
    assert _native.find_installed_binary("klt-wave-native", "klt-wave") == executable


def test_installed_binary_without_a_record_scans_scripts_dir(tmp_path, monkeypatch):
    scripts, _ = _fake_environment(monkeypatch, tmp_path, files=None)
    executable = _touch_binary(scripts, "", "klt-wave")
    assert _native.find_installed_binary("klt-wave-native", "klt-wave") == executable


def test_installed_binary_found_in_user_scripts_dir(tmp_path, monkeypatch):
    _, user = _fake_environment(monkeypatch, tmp_path, files=[])
    executable = _touch_binary(user, "", "klt-wave")
    assert _native.find_installed_binary("klt-wave-native", "klt-wave") == executable


def test_installed_binary_user_dir_skipped_when_user_site_disabled(
    tmp_path, monkeypatch
):
    """`importlib.metadata` cannot see a user-site distribution when the
    user site is disabled, so its scripts directory is not searched either."""
    _, user = _fake_environment(monkeypatch, tmp_path, files=[], user_site=False)
    _touch_binary(user, "", "klt-wave")
    assert _native.find_installed_binary("klt-wave-native", "klt-wave") is None


def test_installed_binary_none_when_distribution_absent(tmp_path, monkeypatch):
    scripts, _ = _fake_environment(
        monkeypatch, tmp_path, files=[_DIST_INFO + "METADATA"]
    )
    _touch_binary(scripts, "", "klt-wave")
    monkeypatch.setattr(
        _native.importlib.metadata,
        "distribution",
        lambda _name: (_ for _ in ()).throw(
            importlib.metadata.PackageNotFoundError("klt-wave-native")
        ),
    )
    # A stray executable on disk is not enough: the wheel must be installed.
    assert _native.find_installed_binary("klt-wave-native", "klt-wave") is None


def test_installed_binary_none_when_executable_is_missing(tmp_path, monkeypatch):
    _fake_environment(monkeypatch, tmp_path, files=[_RECORDED_BY_UV])
    assert _native.find_installed_binary("klt-wave-native", "klt-wave") is None


def test_installed_binary_uses_exe_suffix_on_windows(tmp_path, monkeypatch):
    scripts, _ = _fake_environment(
        monkeypatch, tmp_path, files=["../../../Scripts/klt-wave.exe"]
    )
    executable = _touch_binary(scripts, "", "klt-wave.exe")
    monkeypatch.setattr(_native.os, "name", "nt")
    assert _native.find_installed_binary("klt-wave-native", "klt-wave") == executable
