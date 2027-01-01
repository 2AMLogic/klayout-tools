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
scripts are not on ``PATH`` still resolves. Only a copy with the RECORD digest
is the installed one; anything else is an error, never a silent fallback.
"""

from __future__ import annotations

import base64
import hashlib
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


class _BrokenInstall(Exception):
    pass


def _find() -> str | None:
    return _native.find_installed_binary("klt-wave-native", "klt-wave", _BrokenInstall)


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


def _record_digest(content: bytes) -> str:
    """A RECORD digest field, as `pip` and `uv` write it."""
    digest = hashlib.sha256(content).digest()
    return "sha256=" + base64.urlsafe_b64encode(digest).rstrip(b"=").decode()


class _FakeDist:
    """A distribution installed under ``site_packages`` whose RECORD lists
    ``files`` (``None`` when there is no RECORD at all), each with the digest
    of what :func:`_touch_binary` writes."""

    def __init__(self, site_packages, files):
        self._site = site_packages
        self._files = files

    def read_text(self, filename):
        assert filename == "RECORD"
        if self._files is None:
            return None
        digest = _record_digest(b"#!/bin/sh\n")
        return "".join(f"{path},{digest},10\n" for path in self._files)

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
    assert _find() == executable


def _install_three_copies(monkeypatch, tmp_path, *, recorded: str):
    """A real dist-info under ``<tmp>/lib/python3.12/site-packages``, so
    `importlib.metadata` treats it as it would, beside three different
    executables: in the interpreter's scripts directory (``<tmp>/bin``), in
    the site-packages' own ``bin/``, and where `pip install --target`'s
    ``../../bin/<name>`` entry literally points (``<tmp>/lib/bin``)."""
    site_packages = tmp_path / "lib" / "python3.12" / "site-packages"
    dist_info = site_packages / _DIST_INFO
    dist_info.mkdir(parents=True)
    (dist_info / "METADATA").write_text("Name: klt-wave-native\nVersion: 0.1.0\n")
    monkeypatch.syspath_prepend(str(site_packages))
    scripts = tmp_path / "bin"
    monkeypatch.setattr(_native.sysconfig, "get_path", lambda *_a, **_k: str(scripts))
    copies = {
        "scripts": scripts,
        "own": site_packages / "bin",
        "literal": tmp_path / "lib" / "bin",
    }
    for label, directory in copies.items():
        copies[label] = _touch_binary(directory, "", "klt-wave")
        Path(copies[label]).write_text(label)

    def write_record(digest_of: str | None, digest: str = "") -> None:
        if digest_of is not None:
            digest = _record_digest(Path(copies[digest_of]).read_bytes())
        (dist_info / "RECORD").write_text(f"{recorded},{digest},9\n")

    return copies, write_record


@pytest.mark.parametrize(
    ("recorded", "installed"),
    [
        # `pip install --target`: the script is in the target's own `bin/`.
        ("../../bin/klt-wave", "own"),
        # An ordinary reinstall over it, which leaves that `bin/` behind.
        (_RECORDED_BY_UV, "scripts"),
    ],
    ids=["pip-target", "reinstall-over-pip-target"],
)
def test_installed_binary_is_the_copy_with_the_recorded_digest(
    tmp_path, monkeypatch, recorded, installed
):
    copies, write_record = _install_three_copies(
        monkeypatch, tmp_path, recorded=recorded
    )
    write_record(installed)
    found = _find()
    assert found == copies[installed]


@pytest.mark.parametrize(
    "digest",
    ["", "sha256=not-this-file", "nosuchalgorithm=abc"],
    ids=["no-digest", "no-match", "unknown-algorithm"],
)
def test_installed_binary_rejects_every_copy_without_the_recorded_digest(
    tmp_path, monkeypatch, digest
):
    """Several copies, none vouched for: e.g. a binary patched after
    installation. No order of preference says which one is right."""
    copies, write_record = _install_three_copies(
        monkeypatch, tmp_path, recorded="../../bin/klt-wave"
    )
    write_record(None, digest)
    with pytest.raises(_BrokenInstall, match="--force-reinstall") as excinfo:
        _find()
    assert all(path in str(excinfo.value) for path in copies.values())


def test_installed_binary_rejects_the_only_copy_of_another_installation(
    tmp_path, monkeypatch
):
    """`pip install --target` run a second time without `--upgrade` skips the
    existing `bin/`: the target's own script is never written, and the one
    copy left belongs to the interpreter's environment."""
    copies, write_record = _install_three_copies(
        monkeypatch, tmp_path, recorded="../../bin/klt-wave"
    )
    Path(copies["own"]).unlink()
    Path(copies["literal"]).unlink()
    write_record(None, _record_digest(b"the build that was skipped"))
    with pytest.raises(_BrokenInstall, match="--upgrade --target") as excinfo:
        _find()
    assert copies["scripts"] in str(excinfo.value)


def test_installed_binary_accepts_an_absolute_recorded_location(tmp_path, monkeypatch):
    """`pip` has recorded scripts as absolute paths; `locate_file` returns
    those unchanged."""
    executable = _touch_binary(tmp_path / "prefix", "bin", "klt-wave")
    _fake_environment(monkeypatch, tmp_path, files=[executable])
    assert _find() == executable


def test_installed_binary_falls_back_to_scripts_dir_on_a_stale_record(
    tmp_path, monkeypatch
):
    """A venv moved after installation leaves absolute RECORD paths pointing
    at the old location; the interpreter's scripts directory still has it."""
    scripts, _ = _fake_environment(
        monkeypatch, tmp_path, files=["/old/venv/bin/klt-wave"]
    )
    executable = _touch_binary(scripts, "", "klt-wave")
    assert _find() == executable


def test_installed_binary_without_a_record_vouches_for_nothing(tmp_path, monkeypatch):
    scripts, _ = _fake_environment(monkeypatch, tmp_path, files=None)
    _touch_binary(scripts, "", "klt-wave")
    with pytest.raises(_BrokenInstall):
        _find()


def test_installed_binary_found_in_user_scripts_dir(tmp_path, monkeypatch):
    _, user = _fake_environment(monkeypatch, tmp_path, files=[_RECORDED_BY_UV])
    executable = _touch_binary(user, "", "klt-wave")
    assert _find() == executable


def test_installed_binary_user_dir_skipped_when_user_site_disabled(
    tmp_path, monkeypatch
):
    """`importlib.metadata` cannot see a user-site distribution when the
    user site is disabled, so its scripts directory is not searched either."""
    _, user = _fake_environment(
        monkeypatch, tmp_path, files=[_RECORDED_BY_UV], user_site=False
    )
    _touch_binary(user, "", "klt-wave")
    with pytest.raises(_BrokenInstall, match="other copies: none"):
        _find()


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
    assert _find() is None


def test_installed_binary_missing_from_an_installed_wheel_is_an_error(
    tmp_path, monkeypatch
):
    """Not ``None``: the wheel is installed, so "not installed" would send the
    user the wrong way."""
    _fake_environment(monkeypatch, tmp_path, files=[_RECORDED_BY_UV])
    with pytest.raises(_BrokenInstall, match="klt-wave-native is installed in"):
        _find()


def test_installed_binary_uses_exe_suffix_on_windows(tmp_path, monkeypatch):
    scripts, _ = _fake_environment(
        monkeypatch, tmp_path, files=["../../../Scripts/klt-wave.exe"]
    )
    executable = _touch_binary(scripts, "", "klt-wave.exe")
    monkeypatch.setattr(_native.os, "name", "nt")
    assert _find() == executable
