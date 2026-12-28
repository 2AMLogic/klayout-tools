"""Install-hint and provenance for ``klt_yield_native`` (issue #5018).

Needs no built extension: the import and the distribution lookup are patched.
"""

from __future__ import annotations

import importlib
import importlib.metadata
import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from klayout_tools import _native, sim, yield_analysis, yield_sensitivity
from klayout_tools._native import load_native_extension, native_provenance
from klayout_tools.cli import main

ROOT = Path(__file__).resolve().parents[1]
EXAMPLES = ROOT / "examples" / "yield"


def _no_import(name: str, *args, **kwargs):
    raise ImportError(name)


def test_yield_error_names_extra_and_checkout_recipe(monkeypatch):
    monkeypatch.setattr(importlib, "import_module", _no_import)
    with pytest.raises(yield_analysis.YieldError) as err:
        yield_analysis._load_native()
    msg = str(err.value)
    assert "klayout-tools[yield]" in msg
    assert "uvx --from" in msg
    assert "maturin develop --release" in msg
    assert "uv sync --group yield" in msg


def test_sensitivity_error_names_extra(monkeypatch):
    monkeypatch.setattr(importlib, "import_module", _no_import)
    with pytest.raises(yield_sensitivity.SensitivityError) as err:
        yield_sensitivity._load_native()
    assert "klayout-tools[yield]" in str(err.value)


def test_callers_without_extra_keep_original_message(monkeypatch):
    monkeypatch.setattr(importlib, "import_module", _no_import)
    with pytest.raises(RuntimeError) as err:
        load_native_extension(
            "klt_mom_native", RuntimeError, "native/mom/", "pip install ./native/mom"
        )
    assert str(err.value) == (
        "the klt_mom_native extension is not installed -- from a repo "
        "checkout, run `maturin develop --release` inside native/mom/ "
        "(or `pip install ./native/mom`)"
    )


def test_native_provenance_version(monkeypatch):
    monkeypatch.setattr(importlib.metadata, "version", lambda name: "0.1.0")
    assert native_provenance("klt_yield_native", "klt-yield-native") == {
        "module": "klt_yield_native",
        "version": "0.1.0",
    }


def test_native_provenance_null_without_metadata(monkeypatch):
    def missing(name):
        raise importlib.metadata.PackageNotFoundError(name)

    monkeypatch.setattr(importlib.metadata, "version", missing)
    assert native_provenance("klt_yield_native", "klt-yield-native") == {
        "module": "klt_yield_native",
        "version": None,
    }


def test_yield_native_floor_matches_extra_and_crate():
    tomllib = pytest.importorskip("tomllib")
    project = tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]
    crate = ROOT / "native" / "yield"
    cargo = tomllib.loads((crate / "Cargo.toml").read_text())["package"]
    wheel = tomllib.loads((crate / "pyproject.toml").read_text())["project"]
    floor = ".".join(map(str, _native.YIELD_NATIVE_MIN_VERSION))
    ceiling = ".".join(map(str, _native.YIELD_NATIVE_MAX_VERSION))
    assert cargo["version"] == wheel["version"] == floor
    assert (
        f"klt-yield-native>={floor},<{ceiling}"
        in project["optional-dependencies"]["yield"]
    )


def _stub_yield_native(monkeypatch, module, installed):
    monkeypatch.setitem(sys.modules, "klt_yield_native", module)
    real_version = importlib.metadata.version

    def version(name):
        if name != "klt-yield-native":
            return real_version(name)
        if installed is None:
            raise importlib.metadata.PackageNotFoundError(name)
        return installed

    monkeypatch.setattr(importlib.metadata, "version", version)


@pytest.mark.parametrize("verb", ["yield", "yield-campaign", "yield-sensitivity"])
@pytest.mark.parametrize(
    "installed, found", [("0.1.0", "0.1.0"), (None, "unversioned")]
)
def test_yield_verbs_refuse_legacy_module_before_analysis(
    monkeypatch, tmp_path, capsys, verb, installed, found
):
    # The 0.1.0 wheel has distribution metadata but no __version__. No
    # analysis functions on the stub, so calling either would fail the test.
    _stub_yield_native(monkeypatch, SimpleNamespace(), installed)
    path = tmp_path / "request.json"
    if verb == "yield":
        # 0.1.0 silently drops the failing counts and passes the samples.
        mixed = json.loads((EXAMPLES / "count-criteria.json").read_text())
        mixed["measurements"].append(
            {
                "name": "vref",
                "samples": [1.19, 1.2, 1.21],
                "limits": {"min": 0, "target_sigma": 1},
            }
        )
        path.write_text(json.dumps(mixed))
    elif verb == "yield-campaign":
        path.write_text(
            json.dumps(
                {
                    "netlist": "body.spice",
                    "analysis": {"kind": "op"},
                    "monte_carlo": {"n": 300, "seed": 42},
                }
            )
        )
        # The refusal must come before a (possibly fleet-sized) dispatch.
        monkeypatch.setattr(sim, "run_sim", lambda *a, **k: pytest.fail("dispatched"))
    else:
        path = (
            ROOT / "examples" / "yield-sensitivity" / "dominant-mismatch-samples.json"
        )

    assert main([verb, str(path), "--format", "json"]) == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    error = json.loads(captured.err)["error"]
    assert error["command"] == verb
    assert "klt-yield-native>=0.2.0" in error["message"]
    assert found in error["message"]
    assert "pip install --upgrade" in error["message"]
    assert "uv sync --group yield" in error["message"]
    assert not (tmp_path / ".klt").exists()


@pytest.mark.parametrize(
    "version",
    [
        None,
        "0.1.9",
        "0.2.0-rc.1",
        "unknown",
        "0.3.0",
        "0.1.9+local.1",
        "0.3.0+local.1",
        "0.2.0-rc.1+local.1",
        "0.2.0+",
    ],
)
def test_yield_checks_loaded_binary_even_with_current_metadata(monkeypatch, version):
    _stub_yield_native(monkeypatch, SimpleNamespace(__version__=version), "0.2.0")
    with pytest.raises(yield_analysis.YieldError) as err:
        yield_analysis._load_native()
    assert (version or "unversioned") in str(err.value)


@pytest.mark.parametrize("version", ["0.2.1", "0.2.0+local.1", "0.2.0+g1a2b-dirty"])
def test_yield_report_records_loaded_version_without_metadata(monkeypatch, version):
    native = SimpleNamespace(
        __version__=version,
        analyze_yield_json=lambda request: '{"schema_version": 1, "measurements": []}',
    )
    _stub_yield_native(monkeypatch, native, None)
    report = yield_analysis.run_yield(str(EXAMPLES / "sim-report.json"))
    assert report["source"]["native"] == {
        "module": "klt_yield_native",
        "version": version,
    }
