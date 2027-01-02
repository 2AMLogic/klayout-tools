"""cocotb version preflight with an importable runner and no simulator."""

import json
import sys
import tomllib
from pathlib import Path
from types import SimpleNamespace

import pytest

from helpers.cocotb_fakes import FakeCocotbRunner
from klayout_tools import functional_verification as fv
from klayout_tools.cli import main
from klayout_tools.functional_verification_tools import COCOTB_SPEC
from test_functional_verification import (
    _RESULTS_XML_WITH_SKIP,
    _base_request,
    _sdf_request,
    _setup_inputs,
    _write_proposals,
    _write_request,
)


def test_runtime_range_matches_functional_verification_extra():
    project = Path(__file__).resolve().parents[1] / "pyproject.toml"
    extras = tomllib.loads(project.read_text())["project"]["optional-dependencies"]
    assert f"cocotb{COCOTB_SPEC}" in extras["functional-verification"]


@pytest.fixture
def runner(monkeypatch):
    fake = FakeCocotbRunner(_RESULTS_XML_WITH_SKIP)
    module = SimpleNamespace(get_runner=lambda engine: fake)
    monkeypatch.setitem(sys.modules, "cocotb_tools", SimpleNamespace(runner=module))

    def unexpected(*args, **kwargs):
        pytest.fail("reached a simulator probe before rejecting cocotb")

    monkeypatch.setattr(fv, "_check_icarus_python_runtime", unexpected)
    monkeypatch.setattr(fv, "_engine_version", unexpected)
    monkeypatch.setattr(fv, "_check_required_tool", unexpected)
    return fake


@pytest.mark.parametrize("version", ["2.0.1", "2.1.0rc1", "2.2.0", "2.10.0"])
def test_unsupported_version_precedes_even_sdf_probes(
    tmp_path, monkeypatch, runner, version
):
    monkeypatch.setitem(sys.modules, "cocotb", SimpleNamespace(__version__=version))
    with pytest.raises(fv.FunctionalVerificationError) as exc:
        fv.run_functional_verification(_sdf_request(tmp_path))

    assert exc.value.code == "missing_optional_dependency"
    assert version in str(exc.value)
    assert runner.build_kwargs is None and runner.test_kwargs is None


def test_mutations_reject_unsupported_cocotb_before_tool_probe(
    tmp_path, monkeypatch, runner
):
    _setup_inputs(tmp_path)
    request = _write_request(
        tmp_path / "request.json",
        _base_request(requires_tools=[{"name": "iverilog", "version": "13.0"}]),
    )
    proposals = _write_proposals(
        tmp_path / "proposals.json", {"scope": ["gcd.v"], "proposals": []}
    )
    monkeypatch.setitem(sys.modules, "cocotb", SimpleNamespace(__version__="2.0.1"))
    output = tmp_path / "out"

    with pytest.raises(fv.FunctionalVerificationError) as exc:
        fv.run_functional_verification_with_mutations(request, proposals, str(output))

    assert exc.value.code == "missing_optional_dependency"
    assert "2.0.1" in str(exc.value)
    assert runner.build_kwargs is None and runner.test_kwargs is None
    assert not output.exists()


@pytest.mark.parametrize("fmt", ["json", "text"])
def test_unsupported_version_cli(tmp_path, monkeypatch, capsys, runner, fmt):
    _setup_inputs(tmp_path)
    request = _write_request(tmp_path / "request.json", _base_request())
    monkeypatch.setitem(sys.modules, "cocotb", SimpleNamespace(__version__="2.0.1"))

    assert main(["functional-verification", request, "--format", fmt]) == 1
    output = capsys.readouterr()
    assert output.out == ""
    message = output.err
    if fmt == "json":
        error = json.loads(output.err)["error"]
        assert error["code"] == "missing_optional_dependency"
        message = error["message"]
    assert "cocotb 2.0.1" in message
    assert ">=2.1.0,<2.2" in message
    assert sys.executable in message
    assert "klayout-tools[functional-verification]" in message
    assert "uv sync --extra functional-verification" in message
    assert runner.build_kwargs is None and runner.test_kwargs is None


@pytest.mark.parametrize("version", ["2.1.0", "2.1.1", "2.1.0+local", "unknown", None])
def test_supported_or_unreadable_version_runs(tmp_path, monkeypatch, runner, version):
    _setup_inputs(tmp_path)
    request = _write_request(tmp_path / "request.json", _base_request())
    cocotb = (
        SimpleNamespace() if version is None else SimpleNamespace(__version__=version)
    )
    monkeypatch.setitem(sys.modules, "cocotb", cocotb)
    monkeypatch.setattr(fv, "_check_icarus_python_runtime", lambda *args: None)
    monkeypatch.setattr(fv, "_engine_version", lambda engine: "13.0")

    report = fv.run_functional_verification(request)

    assert runner.build_kwargs is not None and runner.test_kwargs is not None
    assert report["environment"]["cocotb_version"] == version
