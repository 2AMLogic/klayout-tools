"""The `klt-wave-native` wheel behind `klt wave` (issue #11114): how
`klayout_tools/wave.py` finds the binary an installed wheel provides, and
the packaging facts that keep the wheel, the crate and the
`klayout-tools[wave]` extra in step.

`native/wave/` is a standalone binary crate packaged with maturin
`bindings = "bin"`: its wheel has no module to import and simply installs
the `klt-wave` executable into the environment's scripts directory.

- **Lookup order**: `wave.py::_binary_path()` prefers a checkout cargo
  build, then falls back to the installed wheel's executable (resolved
  through the distribution's own record, never `PATH` alone, since a
  `uvx`/`uv tool` environment does not link a dependency's scripts onto
  `PATH`), and with neither raises a `WaveError` naming both remedies.
- **Packaging**: `native/wave/pyproject.toml` is a bin wheel named and
  versioned like the crate, the `wave` extra's pin tracks that version, and
  the wheel carries the repository's license and attribution along with
  the upstream license texts for the FST reader and writer.
"""

from __future__ import annotations

import hashlib
import importlib.metadata
import re
from pathlib import Path

import pytest

from klayout_tools import wave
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


@pytest.mark.parametrize("has_manifest", [False, True], ids=["installed", "checkout"])
def test_binary_path_with_redirected_target_and_wheel(
    monkeypatch, tmp_path, has_manifest
):
    """Only a wrapper running from a checkout may use CARGO_TARGET_DIR."""
    crate = tmp_path / "native" / "wave"
    crate.mkdir(parents=True)
    if has_manifest:
        (crate / "Cargo.toml").touch()
    monkeypatch.setattr(wave, "_WAVE_CRATE_DIR", str(crate))

    target = tmp_path / "shared-target"
    cargo_binary = target / "debug" / "klt-wave"
    cargo_binary.parent.mkdir(parents=True)
    cargo_binary.touch()
    monkeypatch.setenv("CARGO_TARGET_DIR", str(target))

    venv = tmp_path / "venv"
    site_packages = venv / "lib" / "python3.12" / "site-packages"
    dist_info = site_packages / "klt_wave_native-0.1.0.dist-info"
    dist_info.mkdir(parents=True)
    (dist_info / "METADATA").write_text(
        "Metadata-Version: 2.1\nName: klt-wave-native\nVersion: 0.1.0\n"
    )
    (dist_info / "RECORD").write_text("../../../bin/klt-wave,,\n")
    monkeypatch.syspath_prepend(str(site_packages))
    wheel_binary = venv / "bin" / "klt-wave"
    wheel_binary.parent.mkdir()
    wheel_binary.touch()

    assert wave._binary_path() == str(cargo_binary if has_manifest else wheel_binary)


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


@pytest.mark.parametrize(
    ("filename", "upstream_sha256"),
    [
        (
            "LICENSE-fst-reader",
            "c34cebd3f2d9a3a6aa405584dca875f0ef521bb1513cd9feb2bef1edf126713d",
        ),
        (
            "LICENSE-fst-writer",
            "838f73831b25e903b178538f8ec9bae583e448d0b89603ec50f3e84480501be4",
        ),
    ],
)
def test_installed_wheel_contains_fst_license(filename, upstream_sha256):
    """Match LICENSE from the locked fst-reader 0.17.1 and fst-writer 0.3.2."""
    try:
        dist = importlib.metadata.distribution("klt-wave-native")
    except importlib.metadata.PackageNotFoundError:
        pytest.skip("klt-wave-native wheel is not installed")
    license_text = dist.read_text(f"licenses/{filename}")
    assert license_text is not None, f"wheel is missing {filename}"
    assert hashlib.sha256(license_text.encode("utf-8")).hexdigest() == upstream_sha256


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
