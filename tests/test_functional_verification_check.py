"""A committed functional-verification report can be checked without simulation."""

import hashlib
import io
import json
import sys

import pytest

from klayout_tools import functional_verification as fv
from klayout_tools._digest import legacy_combined_content_hash
from klayout_tools.cli import main
from test_functional_verification import (
    _RESULTS_XML_WITH_FAILURE,
    _RESULTS_XML_WITH_SKIP,
    _base_request,
    _FakeRunner,
    _setup_inputs,
    _stub_runner,
    _write_request,
)
from test_functional_verification_verilog_top import _stage, needs_icarus


def _produce(request, capsys, *extra, expected_code=0):
    args = [
        "functional-verification",
        str(request),
        "--format",
        "json",
        *map(str, extra),
    ]
    assert main(args) == expected_code
    report = request.with_name("fv.json")
    report.write_text(capsys.readouterr().out)
    return report


def _forbid_simulation(monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("check mode reached simulator or tool setup")

    for name in (
        "_import_runner",
        "_check_icarus_python_runtime",
        "_cocotb_version",
        "_engine_version",
        "_prepare_output_dir",
        "_run_verilog_top",
        "_check_required_tool",
    ):
        monkeypatch.setattr(fv, name, forbidden)


def _check(request, report, capsys, expected_code, *extra):
    rc = main(
        [
            "functional-verification",
            str(request),
            "--check",
            str(report),
            "--format",
            "json",
            *map(str, extra),
        ]
    )
    output = capsys.readouterr()
    assert rc == expected_code, output
    if rc == 1:
        return json.loads(output.err)["error"]["message"]
    result = json.loads(output.out)
    assert (result["schema_version"], result["mode"], result["report"]) == (
        1,
        "check",
        str(report),
    )
    assert result["status"] == ("match" if rc == 0 else "drifted")
    return {c["field"]: c for c in result["checks"] if not c["match"]}


@pytest.fixture
def rtl(tmp_path, monkeypatch, capsys):
    _setup_inputs(tmp_path)
    (tmp_path / "util.v").write_text("module util; endmodule\n")
    request = tmp_path / "request.json"
    doc = _base_request(sources=["util.v", "gcd.v"], requires_tools=[{"name": "git"}])
    (tmp_path / "inc").mkdir()
    doc["options"]["includes"] = ["inc"]
    _write_request(request, doc)
    _stub_runner(monkeypatch, _FakeRunner(_RESULTS_XML_WITH_SKIP))
    report = _produce(request, capsys)
    _forbid_simulation(monkeypatch)
    return request, report


@pytest.mark.parametrize("legacy", [False, True], ids=["current", "legacy"])
def test_rtl_round_trip_and_drift(rtl, tmp_path, capsys, legacy):
    request, report = rtl
    original = json.loads(report.read_text())
    if legacy:
        sources = [
            str(tmp_path / name) for name in json.loads(request.read_text())["sources"]
        ]
        digest = legacy_combined_content_hash(sources)
        assert (
            digest is not None
            and digest != original["provenance"]["input"]["content_hash"]
        )
        original["provenance"]["input"]["content_hash"] = digest
        report.write_text(json.dumps(original))
    assert _check(request, report, capsys, 0, "--outdir", tmp_path / "unused") == {}
    assert not (tmp_path / "unused").exists()
    source = tmp_path / "util.v"
    source.write_bytes(b"// new RTL")
    drift = _check(request, report, capsys, 3)
    assert set(drift) == {
        "environment.sources[0].sha256",
        "provenance.input.content_hash",
    }
    change = drift["environment.sources[0].sha256"]
    assert change["expected"] == original["environment"]["sources"][0]["sha256"]
    assert change["actual"] == hashlib.sha256(source.read_bytes()).hexdigest()
    assert main(["functional-verification", str(request), "--check", str(report)]) == 3
    text = capsys.readouterr().out
    assert "[DRIFTED] environment.sources[0].sha256" in text
    assert change["expected"] in text and change["actual"] in text


@pytest.mark.parametrize("legacy", [False, True], ids=["pinned", "unpinned"])
def test_request_forms_relocation_and_option_drift(
    rtl, tmp_path, monkeypatch, capsys, legacy
):
    request, report = rtl
    doc = json.loads(request.read_text())
    base = tmp_path / "checkout"
    base.mkdir()
    for name in doc["sources"]:
        (tmp_path / name).rename(base / name)
    module = tmp_path / "test_gcd.py"
    if legacy:
        data = json.loads(report.read_text())
        del data["environment"]["testbench_module"]
        report.write_text(json.dumps(data))
        module.unlink()  # Older reports can still be checked without the bench.
    else:
        module.rename(base / module.name)
    reordered = json.dumps(doc, sort_keys=True, indent=3)
    monkeypatch.setattr(sys, "stdin", io.StringIO(reordered))
    for arg in (request, "-", reordered):
        assert _check(arg, report, capsys, 0, "--base-dir", base) == {}
    doc["options"]["random_seed"] = 7
    assert set(_check(json.dumps(doc), report, capsys, 3, "--base-dir", base)) == {
        "provenance.request_sha256"
    }


_FIRST_TEST = b"@cocotb.test()\nasync def first(dut):\n    assert dut.y.value == 1\n"
_SECOND_TEST = b"@cocotb.test()\nasync def second(dut):\n    assert dut.y.value == 0\n"
_MODULE_FIELD = "environment.testbench_module.sha256"


@pytest.mark.parametrize("failure", [False, True], ids=["pass", "fail"])
def test_module_bytes_are_checked_offline(tmp_path, monkeypatch, capsys, failure):
    _setup_inputs(tmp_path)
    request = tmp_path / "request.json"
    _write_request(request, _base_request())
    module = tmp_path / "test_gcd.py"
    original = b"import cocotb\n" + _FIRST_TEST + _SECOND_TEST
    module.write_bytes(original)
    results = _RESULTS_XML_WITH_FAILURE if failure else _RESULTS_XML_WITH_SKIP
    _stub_runner(monkeypatch, _FakeRunner(results))
    report = _produce(request, capsys, expected_code=3 if failure else 0)
    _forbid_simulation(monkeypatch)
    expected = hashlib.sha256(original).hexdigest()
    assert _check(request, report, capsys, 0) == {}
    for edited in (
        original.replace(b"assert dut.y.value == 1", b"assert True"),
        original.removesuffix(_SECOND_TEST),
    ):
        module.write_bytes(edited)
        actual = hashlib.sha256(edited).hexdigest()
        (change,) = _check(request, report, capsys, 3).values()
        assert (change["field"], change["expected"], change["actual"]) == (
            _MODULE_FIELD,
            expected,
            actual,
        )
        assert (
            main(["functional-verification", str(request), "--check", str(report)]) == 3
        )
        text = capsys.readouterr().out
        assert f"[DRIFTED] {_MODULE_FIELD}" in text
        assert expected in text and actual in text


def test_check_follows_first_module_in_relocated_search_path(
    tmp_path, monkeypatch, capsys
):
    base = tmp_path / "original"
    base.mkdir()
    _setup_inputs(base)
    request = tmp_path / "request.json"
    bench = {"module": "test_gcd", "search_path": ["$BENCH_DIR", "two"]}
    monkeypatch.setenv("BENCH_DIR", "one")
    _write_request(request, _base_request(testbench=bench))
    first = base / "one" / "test_gcd.py"
    second = base / "two" / "test_gcd.py"
    first.parent.mkdir()
    second.parent.mkdir()
    first.write_text("raise AssertionError('must not import the bench')\n")
    second.write_bytes(_SECOND_TEST)
    _stub_runner(monkeypatch, _FakeRunner(_RESULTS_XML_WITH_SKIP))
    report = _produce(request, capsys, "--base-dir", base)
    _forbid_simulation(monkeypatch)
    original = first.read_bytes()
    second.write_bytes(_FIRST_TEST)
    relocated = base.rename(tmp_path / "relocated")
    assert _check(request, report, capsys, 0, "--base-dir", relocated) == {}
    (relocated / "one" / "test_gcd.py").unlink()
    (change,) = _check(request, report, capsys, 3, "--base-dir", relocated).values()
    assert (change["field"], change["expected"], change["actual"]) == (
        _MODULE_FIELD,
        hashlib.sha256(original).hexdigest(),
        hashlib.sha256(_FIRST_TEST).hexdigest(),
    )
    (relocated / "two" / "test_gcd.py").write_bytes(original)
    assert _check(request, report, capsys, 0, "--base-dir", relocated) == {}


@pytest.mark.parametrize("pin", [None, {}, {"sha256": "bad"}, {"sha256": None}])
def test_present_module_pin_requires_valid_digest(rtl, capsys, pin):
    request, report = rtl
    data = json.loads(report.read_text())
    data["environment"]["testbench_module"] = pin
    report.write_text(json.dumps(data))
    assert _MODULE_FIELD in _check(request, report, capsys, 1)


def test_pinned_module_must_be_readable(rtl, capsys, monkeypatch):
    request, report = rtl
    module = request.with_name("test_gcd.py")
    real_open = open

    def deny_module(path, *args, **kwargs):
        if str(path) == str(module):
            raise PermissionError("unreadable test_gcd.py")
        return real_open(path, *args, **kwargs)

    monkeypatch.setattr("builtins.open", deny_module)
    assert "test_gcd.py" in _check(request, report, capsys, 1)
    module.unlink()
    assert "testbench module not found" in _check(request, report, capsys, 1)


def test_pinned_check_rejects_a_new_shadowing_package_without_importing(rtl, capsys):
    request, report = rtl
    package = request.parent / "test_gcd" / "__init__.py"
    package.parent.mkdir()
    package.write_text("raise AssertionError('must not import')\n")
    error = _check(request, report, capsys, 1)
    assert str(package) in error
    assert str(request.with_name("test_gcd.py")) in error


def test_reordered_sources_are_reported_even_with_same_aggregate(rtl, capsys):
    request, report = rtl
    doc = json.loads(request.read_text())
    doc["sources"].reverse()
    _write_request(request, doc)
    drift = _check(request, report, capsys, 3)
    assert set(drift) == {
        "provenance.request_sha256",
        "environment.sources[0].sha256",
        "environment.sources[1].sha256",
    }


@pytest.mark.parametrize("refresh_synthesis", [True, False])
def test_synthesized_netlist_compared_to_fv_pin(
    tmp_path, monkeypatch, capsys, refresh_synthesis
):
    _setup_inputs(tmp_path)
    netlist = tmp_path / "gcd.v"
    pinned = hashlib.sha256(netlist.read_bytes()).hexdigest()
    synth = {
        "hdl_toplevel": "gcd",
        "netlist_path": {"scope": "external", "path": None},
        "netlist_sha256": pinned,
    }
    synthesis_report = tmp_path / "synth.json"
    synthesis_report.write_text(json.dumps(synth))
    request = tmp_path / "request.json"
    _write_request(
        request,
        _base_request(
            sources=[],
            options={"from_synthesize": {"netlist": "gcd.v", "report": "synth.json"}},
        ),
    )
    _stub_runner(monkeypatch, _FakeRunner(_RESULTS_XML_WITH_SKIP))
    report = _produce(request, capsys)
    _forbid_simulation(monkeypatch)
    assert _check(request, report, capsys, 0) == {}
    netlist.write_bytes(b"// refreshed")
    actual = hashlib.sha256(netlist.read_bytes()).hexdigest()
    if refresh_synthesis:
        synth["netlist_sha256"] = actual
        synthesis_report.write_text(json.dumps(synth))
    drift = _check(request, report, capsys, 3)
    assert set(drift) == {
        "from_synthesize.netlist_sha256",
        "environment.sources[0].sha256",
    }
    assert drift["from_synthesize.netlist_sha256"]["expected"] == pinned
    assert drift["from_synthesize.netlist_sha256"]["actual"] == actual
    legacy = json.loads(report.read_text())
    del legacy["from_synthesize"]["netlist_sha256"]
    report.write_text(json.dumps(legacy))
    assert "from_synthesize.netlist_sha256" in _check(request, report, capsys, 1)


@needs_icarus
def test_verilog_top_sdf_uses_original_bytes_in_current_checkout(
    tmp_path, capsys, monkeypatch
):
    design = tmp_path / "original"
    design.mkdir()
    request = _stage(design, "request-sdf.json")
    report = _produce(request, capsys)
    assert "testbench_module" not in json.loads(report.read_text())["environment"]
    _forbid_simulation(monkeypatch)
    design.rename(tmp_path / "relocated")
    design = tmp_path / "relocated"
    request, report = design / request.name, design / report.name
    assert _check(request, report, capsys, 0) == {}
    sdf = design / "and2.sdf"
    pinned = hashlib.sha256(sdf.read_bytes()).hexdigest()
    sdf.write_bytes(sdf.read_bytes() + b"\n")
    (change,) = _check(request, report, capsys, 3).values()
    assert (change["field"], change["expected"], change["actual"]) == (
        "provenance.sdf_sha256",
        pinned,
        hashlib.sha256(sdf.read_bytes()).hexdigest(),
    )
    legacy = json.loads(report.read_text())
    del legacy["provenance"]["sdf_sha256"]
    report.write_text(json.dumps(legacy))
    assert "sdf_sha256" in _check(request, report, capsys, 1)


@pytest.mark.parametrize(
    "field", ["request_sha256", "content_hash", "sources", "sha256"]
)
def test_incomplete_or_malformed_pins_are_errors(rtl, capsys, field):
    request, report = rtl
    data = json.loads(report.read_text())
    if field == "request_sha256":
        del data["provenance"][field]
    elif field == "content_hash":
        data["provenance"]["input"][field] = "junk"
    elif field == "sources":
        data["environment"][field] = []
    else:
        del data["environment"]["sources"][1][field]
    report.write_text(json.dumps(data))
    assert field in _check(request, report, capsys, 1)


def test_malformed_documents_are_errors(rtl, capsys):
    request, report = rtl
    request.write_text("[]")
    assert "object" in _check(request, report, capsys, 1)
    _write_request(request, _base_request())
    report.write_text("{ malformed")
    assert "JSON" in _check(request, report, capsys, 1)


@pytest.mark.parametrize(
    "override,field",
    [
        ({"options": {"random_seed": "bad"}}, "random_seed"),
        ({"testbench": {}}, "testbench.module"),
        ({"requires_tools": ["iverilog"]}, "requires_tools"),
    ],
)
def test_invalid_request_fields_are_errors(rtl, capsys, override, field):
    request, report = rtl
    doc = json.loads(request.read_text())
    _write_request(request, {**doc, **override})
    assert field in _check(request, report, capsys, 1)
