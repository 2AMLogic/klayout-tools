"""The `klt-wave-native` wheel behind `klt wave` (issue #11114): how
`klayout_tools/wave.py` finds the binary an installed wheel provides, and
the packaging facts that keep the wheel, the crate and the
`klayout-tools[wave]` extra in step.

`native/wave/` is a standalone binary crate packaged with maturin
`bindings = "bin"`: its wheel has no module to import and simply installs
the `klt-wave` executable into the environment's scripts directory. Two
tiers, no binary needed:

- **Lookup order**: `wave.py::_binary_path()` prefers a checkout cargo
  build, then falls back to the installed wheel's executable (resolved
  through the distribution's own record, never `PATH` alone, since a
  `uvx`/`uv tool` environment does not link a dependency's scripts onto
  `PATH`), and with neither raises a `WaveError` naming both remedies.
- **Packaging**: `native/wave/pyproject.toml` is a bin wheel named and
  versioned like the crate, the `wave` extra's pin tracks that version, and
  the license files the wheel ships (`LICENSE`, `LICENSE-APACHE`, `NOTICE`)
  restate the repository's own -- the crate ports Apache-2.0 code, so the
  distributed wheel must carry the attribution and the license text.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from klayout_tools import _native, wave
from klayout_tools.wave import WaveError

REPO_ROOT = Path(__file__).resolve().parent.parent
WAVE_DIR = REPO_ROOT / "native" / "wave"


# ---------------------------------------------------------------------------
# Lookup order (issue #11114)
# ---------------------------------------------------------------------------


def test_binary_path_error_names_the_wave_extra_and_the_wheel(monkeypatch):
    """With no binary at all, the error names both remedies (issue #11114):
    the `klayout-tools[wave]` extra that installs the prebuilt
    `klt-wave-native` wheel, for a `pip`/`uvx` user, and the checkout
    `cargo build` recipe."""
    monkeypatch.setattr(wave.os.path, "isfile", lambda _path: False)
    with pytest.raises(WaveError) as excinfo:
        wave._binary_path()
    message = str(excinfo.value)
    assert "klt-wave-native" in message
    assert "pip install 'klayout-tools[wave]'" in message
    assert 'uvx --from "klayout-tools[wave]"' in message
    assert "Linux x86_64 and macOS arm64" in message
    assert "`cargo build --release` inside native/wave/" in message


def test_binary_path_prefers_a_checkout_cargo_build(monkeypatch):
    """Lookup order (issue #11114): a checkout cargo build wins over the
    installed wheel, so a developer's own build is the one that runs."""
    calls = []
    monkeypatch.setattr(
        wave,
        "find_cargo_binary",
        lambda crate_dir, name: (
            calls.append((crate_dir, name))
            or "/src/native/wave/target/release/klt-wave"
        ),
    )
    monkeypatch.setattr(
        wave,
        "find_installed_binary",
        lambda *_args: pytest.fail("the installed wheel must not be consulted"),
    )
    assert wave._binary_path() == "/src/native/wave/target/release/klt-wave"
    assert calls == [(wave._WAVE_CRATE_DIR, "klt-wave")]


def test_binary_path_falls_back_to_the_wheel_binary(monkeypatch):
    """No checkout build -> the `klt-wave-native` wheel's executable, asked
    for by its distribution name and the crate's own `[[bin]]` name."""
    monkeypatch.setattr(wave, "find_cargo_binary", lambda *_args: None)
    calls = []
    monkeypatch.setattr(
        wave,
        "find_installed_binary",
        lambda *args: calls.append(args) or "/env/bin/klt-wave",
    )
    assert wave._binary_path() == "/env/bin/klt-wave"
    assert calls == [("klt-wave-native", "klt-wave")]


def test_binary_path_falls_back_to_the_wheel_binary_for_real(monkeypatch, tmp_path):
    """The real lookup functions end to end (issue #11114's "find the
    installed binary when there is no checkout build"): no crate directory
    at all, a `klt-wave-native` distribution installed the way `uv` records
    it (RECORD rewritten to `../../../bin/klt-wave`), and that executable
    present in the venv's scripts directory -- the state a `pip`/`uvx`
    install of `klayout-tools[wave]` is in."""
    monkeypatch.setattr(wave, "_WAVE_CRATE_DIR", str(tmp_path / "no-such-crate"))
    # A `CARGO_TARGET_DIR` set for the session would still expose a cargo build.
    monkeypatch.delenv("CARGO_TARGET_DIR", raising=False)
    site_packages = tmp_path / "venv" / "lib" / "python3.12" / "site-packages"

    class _Dist:
        files = ["../../../bin/klt-wave", "klt_wave_native-0.1.0.dist-info/METADATA"]

        def locate_file(self, path):
            return site_packages / str(path)

    monkeypatch.setattr(
        _native.importlib.metadata, "distribution", lambda _name: _Dist()
    )
    monkeypatch.setattr(
        _native.sysconfig,
        "get_path",
        lambda *_a, **_k: pytest.fail(
            "the recorded location should have been enough, no scripts-dir scan"
        ),
    )
    executable = tmp_path / "venv" / "bin" / "klt-wave"
    executable.parent.mkdir(parents=True)
    executable.write_text("#!/bin/sh\n", encoding="utf-8")
    assert wave._binary_path() == str(executable)


# ---------------------------------------------------------------------------
# Packaging: the `klt-wave-native` wheel and the `wave` extra
# ---------------------------------------------------------------------------


def _load_toml(path: Path) -> dict:
    tomllib = pytest.importorskip("tomllib")
    return tomllib.loads(path.read_text(encoding="utf-8"))


def _crate_version() -> str:
    """`native/wave/Cargo.toml`'s `[package] version`."""
    cargo = (WAVE_DIR / "Cargo.toml").read_text(encoding="utf-8")
    match = re.search(r'^version = "([^"]+)"$', cargo, flags=re.MULTILINE)
    assert match, "native/wave/Cargo.toml has no [package] version"
    return match.group(1)


def test_wave_wheel_is_a_bin_wheel_named_and_versioned_like_the_crate():
    """`publish-native.yml`'s `plan` job reads the wheel's version from
    `native/wave/pyproject.toml` and requires the `klt-<crate>-native-v<X>`
    tag to equal it, so it may not drift from the crate's own."""
    project = _load_toml(WAVE_DIR / "pyproject.toml")
    assert project["project"]["name"] == "klt-wave-native"
    assert project["project"]["version"] == _crate_version()
    # The executable ships in the wheel's `scripts/`; there is no
    # `klt_wave_native` module to import.
    assert project["tool"]["maturin"]["bindings"] == "bin"


def test_wave_extra_pin_tracks_the_crate_version():
    """`klayout-tools[wave]` pins the wheel line the crate is on
    (`>=<crate version>,<next minor>`), resolved from `native/wave/` in a
    checkout -- the same shape the `yield` extra uses."""
    root = _load_toml(REPO_ROOT / "pyproject.toml")
    version = _crate_version()
    major, minor, _patch = version.split(".")
    assert root["project"]["optional-dependencies"]["wave"] == [
        f"klt-wave-native>={version},<{major}.{int(minor) + 1}"
    ]
    assert root["tool"]["uv"]["sources"]["klt-wave-native"] == {"path": "native/wave"}


def test_wave_wheel_ships_the_repository_license():
    """The wheel auto-includes `LICENSE`/`LICENSE-APACHE`/`NOTICE` from the
    crate root (maturin's license-file globs). `LICENSE` is a byte-exact copy
    of the repository's own; a diverging edit to either must be deliberate."""
    assert (WAVE_DIR / "LICENSE").read_bytes() == (REPO_ROOT / "LICENSE").read_bytes()


def test_wave_wheel_ships_the_apache_license_text():
    """The crate ports Apache-2.0 `bwave` code (see `NOTICE`), so the
    distributed wheel carries the license text itself, not just a URL."""
    apache = (WAVE_DIR / "LICENSE-APACHE").read_text(encoding="utf-8")
    assert (
        "                                 Apache License\n"
        "                           Version 2.0, January 2004\n"
        "                        http://www.apache.org/licenses/\n"
    ) in apache
    assert "   APPENDIX: How to apply the Apache License to your work.\n" in apache
    assert apache.rstrip().endswith("limitations under the License.")


def test_wave_wheel_notice_restates_the_root_notice_attribution():
    """Every attributed line of the crate's `NOTICE` (the indented
    attribution block) is copied verbatim from the repository-root `NOTICE`,
    so the two cannot state different credits or source commits."""
    root_notice = (REPO_ROOT / "NOTICE").read_text(encoding="utf-8").splitlines()
    crate_notice = (WAVE_DIR / "NOTICE").read_text(encoding="utf-8").splitlines()
    attributed = [line for line in crate_notice if line.startswith("  ")]
    assert attributed, "native/wave/NOTICE has no indented attribution block"
    drifted = [line for line in attributed if line not in root_notice]
    assert not drifted, f"lines absent from the root NOTICE: {drifted}"
    assert "native/wave/ (klt-wave-native)" in (REPO_ROOT / "NOTICE").read_text(
        encoding="utf-8"
    )
