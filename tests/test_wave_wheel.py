"""The `klt-wave-native` wheel behind `klt wave` (issue #11114): how
`klayout_tools/wave.py` finds the binary an installed wheel provides, and
the packaging facts that keep the wheel, the crate and the
`klayout-tools[wave]` extra in step.

`native/wave/` is a standalone binary crate packaged with maturin
`bindings = "bin"`: its wheel has no module to import and simply installs
the `klt-wave` executable into the environment's scripts directory.

- **Lookup order**: `wave.py::_binary_path()` loaded from a checkout's
  `src/` prefers its cargo build; otherwise, or without one, it uses the
  installed wheel's executable (resolved
  through the distribution's own record, never `PATH` alone, since a
  `uvx`/`uv tool` environment does not link a dependency's scripts onto
  `PATH`), and with neither raises a `WaveError` naming both remedies.
- **Packaging**: `native/wave/pyproject.toml` is a bin wheel named and
  versioned like the crate, the `wave` extra's pin tracks that version, and
  the wheel carries the repository's license and attribution along with
  the license texts of every Cargo dependency linked into the executable.
"""

from __future__ import annotations

import base64
import hashlib
import importlib.metadata
import os
import re
import runpy
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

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
    monkeypatch.setattr(wave, "find_installed_binary", lambda *_args: None)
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
    assert calls == [("klt-wave-native", "klt-wave", WaveError)]


@pytest.mark.parametrize(
    ("package_parent", "has_manifest", "uses_cargo"),
    [("site-packages", False, False), ("src", True, True), ("vendor", True, False)],
    ids=["installed", "checkout", "vendored-inside-a-checkout"],
)
def test_binary_path_with_redirected_target_and_wheel(
    monkeypatch, tmp_path, package_parent, has_manifest, uses_cargo
):
    """Only a wrapper loaded from a checkout's `src/` may use
    CARGO_TARGET_DIR: a `pip install --target ./vendor` copy sees the same
    crate manifest but belongs to the installed wheel."""
    crate = tmp_path / "native" / "wave"
    crate.mkdir(parents=True)
    if has_manifest:
        (crate / "Cargo.toml").touch()
    monkeypatch.setattr(wave, "_WAVE_CRATE_DIR", str(crate))
    package = tmp_path / package_parent / "klayout_tools"
    monkeypatch.setattr(wave, "_PACKAGE_DIR", str(package))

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
    # The digest of the empty file `touch()` leaves below.
    digest = base64.urlsafe_b64encode(hashlib.sha256(b"").digest()).rstrip(b"=")
    (dist_info / "RECORD").write_text(
        f"../../../bin/klt-wave,sha256={digest.decode()},0\n"
    )
    monkeypatch.syspath_prepend(str(site_packages))
    wheel_binary = venv / "bin" / "klt-wave"
    wheel_binary.parent.mkdir()
    wheel_binary.touch()

    assert wave._binary_path() == str(cargo_binary if uses_cargo else wheel_binary)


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


def test_wave_wheel_cache_keys_cover_what_the_binary_is_built_from():
    """A checkout's `uv sync --extra wave` reuses its cached wheel until a
    `tool.uv.cache-keys` file changes, so a key miss means a stale binary."""
    keys = _load_toml(WAVE_DIR / "pyproject.toml")["tool"]["uv"]["cache-keys"]
    tracked = {path for key in keys for path in WAVE_DIR.glob(key["file"])}
    sources = {path for path in WAVE_DIR.glob("src/**/*") if path.is_file()}
    assert sources
    assert {WAVE_DIR / "Cargo.toml", WAVE_DIR / "Cargo.lock", *sources} <= tracked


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


@pytest.mark.skipif(shutil.which("bash") is None, reason="bash is not installed")
@pytest.mark.parametrize(("crate", "bindings"), [("yield", "pyo3"), ("wave", "bin")])
def test_native_wheel_plan_matches_python_floor(crate, bindings, monkeypatch, tmp_path):
    project = _load_toml(REPO_ROOT / "pyproject.toml")["project"]
    native = _load_toml(REPO_ROOT / "native" / crate / "pyproject.toml")["project"]
    assert native["requires-python"] == project["requires-python"]
    floor = project["requires-python"].removeprefix(">=")
    workflow = REPO_ROOT / ".github" / "workflows" / "publish-native.yml"
    jobs = yaml.safe_load(workflow.read_text(encoding="utf-8"))["jobs"]
    plan = jobs["plan"]
    script = next(step["run"] for step in plan["steps"] if step.get("id") == "plan")
    output = tmp_path / "output"
    monkeypatch.setenv("PATH", str(Path(sys.executable).parent), prepend=os.pathsep)
    monkeypatch.setenv("EVENT", "workflow_dispatch")
    monkeypatch.setenv("INPUT_CRATE", crate)
    monkeypatch.setenv("GITHUB_OUTPUT", str(output))
    subprocess.run(["bash", "-c", script], cwd=REPO_ROOT, check=True)

    planned = dict(line.split("=", 1) for line in output.read_text().splitlines())
    assert planned["bindings"] == bindings
    abi_tag = floor.replace(".", "")
    assert planned["maturin_args"] == (
        f"--features pyo3/abi3-py{abi_tag}" if bindings == "pyo3" else ""
    )
    assert plan["outputs"]["maturin_args"] == "${{ steps.plan.outputs.maturin_args }}"
    build = next(
        step for step in jobs["build"]["steps"] if step.get("name") == "Build wheel"
    )
    assert "${{ needs.plan.outputs.maturin_args }}" in build["with"]["args"]

    matrix = jobs["test-wheel"]["strategy"]["matrix"]["include"]
    assert {leg["target"] for leg in matrix if leg["python"] == floor} == {
        leg["target"] for leg in matrix
    }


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


def _third_party_licenses() -> str:
    """What the locked dependency graph says `LICENSE-THIRD-PARTY` holds."""
    script = REPO_ROOT / "scripts" / "gen_wave_third_party_licenses.py"
    return runpy.run_path(str(script))["generate"]()


@pytest.mark.skipif(shutil.which("cargo") is None, reason="cargo is not installed")
def test_third_party_licenses_match_the_linked_dependencies():
    committed = (WAVE_DIR / "LICENSE-THIRD-PARTY").read_text(encoding="utf-8")
    assert committed == _third_party_licenses(), (
        "stale: run python3 scripts/gen_wave_third_party_licenses.py"
    )
    # An MIT-only crate's copyright line must travel with the binary.
    assert "lz4_flex 0.14.2 (LICENSE)" in committed
    assert "Copyright (c) 2020 Pascal Seitz" in committed


def test_installed_wheel_notices_cover_the_linked_dependencies():
    """Run by `publish-native.yml` against the built wheel before publication.
    Needs no `cargo`: the test above ties the committed bundle to the
    dependency graph, and this one ties the wheel to that bundle."""
    try:
        dist = importlib.metadata.distribution("klt-wave-native")
    except importlib.metadata.PackageNotFoundError:
        pytest.skip("klt-wave-native wheel is not installed")
    packaged = dist.read_text("licenses/LICENSE-THIRD-PARTY")
    committed = (WAVE_DIR / "LICENSE-THIRD-PARTY").read_text(encoding="utf-8")
    assert packaged == committed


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
