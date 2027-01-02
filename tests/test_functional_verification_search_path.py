"""Cocotb search order and entry module selection (#5797, #12505)."""

from __future__ import annotations

import hashlib
import importlib
import json
import os
import py_compile
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from helpers.tool_probes import SKIP_NO_COCOTB, SKIP_NO_ICARUS
from klayout_tools import functional_verification as fv
from klayout_tools import functional_verification_cocotb_import as imports
from klayout_tools.functional_verification import (
    FunctionalVerificationError,
    run_functional_verification,
)
from test_functional_verification import (
    _MUTATION_BASELINE_XML,
    _TESTBENCH,
    _base_request,
    _FakeRunner,
    _setup_inputs,
    _stub_runner,
    _write,
    _write_mutation_proposals,
    _write_mutation_request,
    _write_request,
)


def test_testbench_search_path_list_first_hit_wins_and_returns_all(tmp_path):
    a, b = tmp_path / "a", tmp_path / "b"
    a.mkdir()
    b.mkdir()
    _write(b / "test_gcd.py", _TESTBENCH)
    target = fv._resolve_testbench(
        {"module": "test_gcd", "search_path": ["a", str(b), "a", "./a"]},
        str(tmp_path),
    )
    assert target.module == "test_gcd"
    assert target.module_path == str(b.resolve() / "test_gcd.py")
    # duplicates collapse to first occurrence; order preserved
    assert target.module_dirs == [str(a.resolve()), str(b.resolve())]
    assert (
        fv.resolve_testbench_search_dirs(["a", "b"], str(tmp_path), "test_gcd")
        == target.module_dirs
    )


def test_search_path_entries_expand_unless_checking_a_legacy_report(
    tmp_path, monkeypatch
):
    shared = tmp_path / "shared"
    shared.mkdir()
    _write(shared / "test_gcd.py", _TESTBENCH)
    monkeypatch.setenv("KLT_BENCH_DIR", str(shared))
    bench = {"module": "test_gcd", "search_path": ["$KLT_BENCH_DIR", "helpers"]}
    assert fv._resolve_testbench(bench, str(tmp_path)).module_dirs == [
        str(shared),
        str(tmp_path / "helpers"),
    ]

    monkeypatch.delenv("KLT_BENCH_DIR")
    target = fv._resolve_testbench(bench, str(tmp_path), require_module=False)
    assert target.module_dirs == ["$KLT_BENCH_DIR", "helpers"]
    assert target.module_path is None
    with pytest.raises(FunctionalVerificationError, match="KLT_BENCH_DIR"):
        fv._resolve_testbench(bench, str(tmp_path))


def test_testbench_search_path_single_entry_list_equals_string(tmp_path):
    shared = tmp_path / "shared"
    shared.mkdir()
    _write(shared / "test_gcd.py", _TESTBENCH)
    as_str = fv._resolve_testbench(
        {"module": "test_gcd", "search_path": "shared"}, str(tmp_path)
    )
    as_list = fv._resolve_testbench(
        {"module": "test_gcd", "search_path": ["shared"]}, str(tmp_path)
    )
    assert as_str == as_list


def test_testbench_search_path_list_missing_module_names_every_dir(tmp_path):
    (tmp_path / "a").mkdir()
    (tmp_path / "b").mkdir()
    with pytest.raises(FunctionalVerificationError) as exc:
        fv._resolve_testbench(
            {"module": "test_gcd", "search_path": ["a", "b"]}, str(tmp_path)
        )
    msg = str(exc.value)
    assert msg.index(str(tmp_path / "a")) < msg.index(str(tmp_path / "b"))
    assert "request.testbench.search_path" in msg


@pytest.mark.parametrize("bad", [[], [""], ["ok", 7], 7, "", {"a": 1}])
def test_testbench_search_path_shape_rejected(tmp_path, bad):
    with pytest.raises(
        FunctionalVerificationError,
        match="search_path must be a non-empty string or a non-empty array",
    ):
        fv._resolve_testbench({"module": "test_gcd", "search_path": bad}, str(tmp_path))


def test_env_pythonpath_rejected_naming_search_path():
    with pytest.raises(FunctionalVerificationError, match="testbench.search_path"):
        fv._resolve_env({"PYTHONPATH": "/x"})


@pytest.mark.parametrize("multiple", [False, True])
def test_run_test_inserts_all_dirs_in_order_and_restores_sys_path(tmp_path, multiple):
    seen = {}

    class _Runner:
        def test(self, **_kw):
            seen["path"] = list(sys.path)

    present = str(tmp_path / "present")
    dirs = ["/d0", present, "/d1"] if multiple else [present]
    sys.path.append(present)
    before = list(sys.path)
    try:
        fv._run_test(
            _Runner(),
            engine="icarus",
            module="m",
            module_dirs=dirs,
            hdl_toplevel="t",
            testcase=None,
            random_seed=None,
            build_dir="b",
            test_dir="t",
            results_xml="r",
            timescale=("1ns", "1ps"),
            parameters={},
            log_path=str(tmp_path / "l"),
        )
        assert seen["path"][: len(dirs)] == dirs
        assert seen["path"].count(present) == 1
        assert sys.path == before
    finally:
        sys.path.remove(present)


@SKIP_NO_COCOTB
@SKIP_NO_ICARUS
def test_simulator_imports_the_pinned_file_ahead_of_ambient_path(tmp_path, monkeypatch):
    _setup_inputs(tmp_path)
    bench = {"module": "test_gcd", "search_path": "bench"}
    selected = tmp_path / "bench"
    selected.mkdir()
    other = tmp_path / "other"
    other.mkdir()
    source = "import cocotb\n@cocotb.test()\nasync def selected(dut):\n    pass\n"
    entry = selected / "test_gcd.py"
    entry.write_text(source)
    (other / entry.name).write_text(source.replace("selected", "shadow"))
    monkeypatch.syspath_prepend(str(selected))
    monkeypatch.syspath_prepend(str(other))
    request = _write_request(tmp_path / "request.json", _base_request(testbench=bench))

    report = run_functional_verification(request)

    assert [test["name"] for test in report["tests"]] == ["selected"]
    pin = report["environment"]["testbench_module"]
    assert pin["sha256"] == hashlib.sha256(entry.read_bytes()).hexdigest()


_PASSING_BENCH = "import cocotb\n@cocotb.test()\nasync def passed(dut):\n    pass\n"


def test_observer_preserves_startup_hooks_and_requires_fresh_evidence(
    tmp_path, monkeypatch
):
    entry = tmp_path / "bench.py"
    entry.write_text("# an entry file\n")
    results = tmp_path / "results.xml"
    pin = imports.ModulePin(
        "bench", str(entry), hashlib.sha256(entry.read_bytes()).hexdigest()
    )
    monkeypatch.setenv("COCOTB_TEST_MODULES", "bench")
    monkeypatch.setenv("PYGPI_USERS", "startup:record")
    monkeypatch.setenv("_KLT_COCOTB_IMPORT", "user value")

    class RegressionManager:
        def start_regression(self):
            # The evidence must already be on disk when the first test runs.
            (record,) = tmp_path.glob(".klt-cocotb-import-*")
            assert json.loads(record.read_text()) == pin._asdict()
            results.write_text("results")

    def load_entry():
        assert os.environ["PYGPI_USERS"] == "startup:record"
        assert os.environ["_KLT_COCOTB_IMPORT"] == "user value"
        assert "cocotb.regression" not in sys.modules
        regression = SimpleNamespace(RegressionManager=RegressionManager)
        monkeypatch.setitem(sys.modules, "cocotb.regression", regression)
        for _ in range(2):
            pygpi.importlib.import_module("cocotb.regression")
        spec = importlib.util.spec_from_file_location("bench", entry)
        monkeypatch.setitem(sys.modules, "bench", importlib.util.module_from_spec(spec))
        RegressionManager().start_regression()

    monkeypatch.delitem(sys.modules, "cocotb.regression", raising=False)
    pygpi = SimpleNamespace(load_entry=load_entry)
    monkeypatch.setitem(sys.modules, "pygpi.entry", pygpi)
    env = {"PYGPI_USERS": "overridden:hook"}
    with pin.verify_import(env, str(results)) as check:
        imports.observe_entry()
        assert not check.verified
    assert check.verified
    assert os.environ["PYGPI_USERS"] == "startup:record"
    assert os.environ["_KLT_COCOTB_IMPORT"] == "user value"
    # The bench is now loaded, as it would be after a Python startup hook.
    with pytest.raises(FunctionalVerificationError, match="already imported"):
        with pin.verify_import(env, str(results)) as check:
            with pytest.raises(ImportError, match="Cannot verify"):
                imports.observe_entry()
    assert not check.verified
    with pin.verify_import(env, str(results)) as check:
        pass
    assert not check.verified
    with pytest.raises(FunctionalVerificationError, match="could not verify"):
        with pin.verify_import(env, str(results)):
            results.write_text("results without an observation")


@SKIP_NO_COCOTB
@SKIP_NO_ICARUS
def test_pytest_pythonpath_cannot_substitute_a_passing_bench(tmp_path, monkeypatch):
    monkeypatch.setenv("COCOTB_REWRITE_ASSERTION_FILES", "*.py")
    _setup_inputs(tmp_path)
    bench = {"module": "test_gcd", "search_path": ["bench"]}
    request = _write_request(tmp_path / "request.json", _base_request(testbench=bench))
    entry = tmp_path / "bench" / "test_gcd.py"
    other = tmp_path / "other" / "test_gcd.py"
    entry.parent.mkdir()
    other.parent.mkdir()
    entry.write_text(_PASSING_BENCH.replace("    pass", "    assert False"))
    other.write_text(_PASSING_BENCH)
    (tmp_path / "pytest.ini").write_text("[pytest]\npythonpath = other\n")

    with pytest.raises(FunctionalVerificationError) as exc:
        run_functional_verification(request)
    assert str(entry) in str(exc.value)
    assert str(other) in str(exc.value)


@SKIP_NO_COCOTB
@SKIP_NO_ICARUS
def test_mutant_must_import_the_baseline_file_even_if_bytes_match(
    tmp_path, monkeypatch
):
    monkeypatch.setenv("COCOTB_REWRITE_ASSERTION_FILES", "*.py")
    request = _write_mutation_request(tmp_path)
    proposals = _write_mutation_proposals(tmp_path, indices=(1,))
    output = tmp_path / "out"
    mutants = output / "mutants"
    other = mutants / "other" / "test_dut.py"
    other.parent.mkdir(parents=True)
    (mutants / "pytest.ini").write_text("[pytest]\npythonpath = other\n")
    entry = tmp_path / "test_dut.py"
    entry.write_text(_PASSING_BENCH)
    other.write_bytes(entry.read_bytes())

    with pytest.raises(FunctionalVerificationError, match="import mismatch") as exc:
        fv.run_functional_verification_with_mutations(request, proposals, str(output))
    assert str(entry) in str(exc.value)
    assert str(other) in str(exc.value)
    assert not list(output.rglob(".klt-cocotb-import-*"))


@SKIP_NO_COCOTB
@SKIP_NO_ICARUS
@pytest.mark.parametrize(
    "destination", ["'test_gcd.py'", "__file__"], ids=["shadow", "edit"]
)
def test_each_process_must_run_the_same_entry_file(tmp_path, destination):
    _setup_inputs(tmp_path)
    bench = {"module": "test_gcd", "runs": [{}, {}]}
    request = _write_request(tmp_path / "request.json", _base_request(testbench=bench))
    entry = tmp_path / "test_gcd.py"
    entry.write_text(
        "from pathlib import Path\n"
        "import cocotb\n"
        "from cocotb.triggers import Timer\n"
        "@cocotb.test()\n"
        "async def replace_bench(dut):\n"
        "    await Timer(1, unit='ns')\n"
        f"    Path({destination}).write_text({_PASSING_BENCH!r})\n"
    )
    with pytest.raises(FunctionalVerificationError) as exc:
        run_functional_verification(request)
    assert str(entry) in str(exc.value)
    assert "runs[1]" in str(exc.value)


@SKIP_NO_COCOTB
@SKIP_NO_ICARUS
def test_imported_test_does_not_change_the_entry_pin(tmp_path):
    _setup_inputs(tmp_path)
    entry = tmp_path / "test_gcd.py"
    entry.write_text("from helpers_for_gcd import passed\n")
    (tmp_path / "helpers_for_gcd.py").write_text(_PASSING_BENCH)
    request = _write_request(tmp_path / "request.json", _base_request())
    report = run_functional_verification(request)
    assert report["status"] == "pass"
    assert [test["name"] for test in report["tests"]] == ["passed"]
    assert (
        report["environment"]["testbench_module"]["sha256"]
        == hashlib.sha256(entry.read_bytes()).hexdigest()
    )


@SKIP_NO_COCOTB
@SKIP_NO_ICARUS
@pytest.mark.parametrize("preloaded", [False, True])
def test_same_size_edit_cannot_run_cached_bytecode_under_the_new_pin(
    tmp_path, preloaded
):
    _setup_inputs(tmp_path)
    entry = tmp_path / "test_gcd.py"
    entry.write_text(_PASSING_BENCH)
    stamp = entry.stat().st_mtime_ns
    py_compile.compile(
        str(entry),
        doraise=True,
        invalidation_mode=py_compile.PycInvalidationMode.TIMESTAMP,
    )
    entry.write_text(_PASSING_BENCH.replace("passed", "edited"))
    os.utime(entry, ns=(stamp, stamp))
    request = _write_request(
        tmp_path / "request.json",
        _base_request(env={"COCOTB_REWRITE_ASSERTION_FILES": ""}),
    )
    if preloaded:
        (tmp_path / "sitecustomize.py").write_text("import test_gcd\n")
        with pytest.raises(FunctionalVerificationError, match="already imported"):
            run_functional_verification(request)
        return
    report = run_functional_verification(request)
    assert [test["name"] for test in report["tests"]] == ["edited"]


@SKIP_NO_COCOTB
@SKIP_NO_ICARUS
def test_hung_shadow_bench_cannot_kill_a_mutant(tmp_path, monkeypatch):
    request = _write_mutation_request(tmp_path)
    proposals = _write_mutation_proposals(tmp_path, indices=(1,))
    output = tmp_path / "out"
    mutants = output / "mutants"
    other = mutants / "other" / "test_dut.py"
    other.parent.mkdir(parents=True)
    (mutants / "pytest.ini").write_text("[pytest]\npythonpath = other\n")
    (tmp_path / "test_dut.py").write_text(_PASSING_BENCH)
    marker = tmp_path / "shadow-ran"
    other.write_text(
        "import time\nfrom pathlib import Path\n"
        + _PASSING_BENCH.replace(
            "    pass", f"    Path({str(marker)!r}).touch()\n    time.sleep(150)"
        )
    )
    # Long enough to start the simulator. Crediting the hang would pass.
    monkeypatch.setattr(fv, "DEFAULT_MUTATION_TIMEOUT_S", 30)

    with pytest.raises(FunctionalVerificationError, match="import mismatch") as exc:
        fv.run_functional_verification_with_mutations(request, proposals, str(output))
    assert str(other) in str(exc.value)
    assert not marker.exists()


def test_timeout_without_a_verified_bench_is_not_a_kill(tmp_path, monkeypatch):
    request = _write_mutation_request(tmp_path)
    proposals = _write_mutation_proposals(tmp_path, indices=(1,))

    class HungBuild(_FakeRunner):
        def build(self, **kwargs):
            super().build(**kwargs)
            if "mutants" in Path(kwargs["build_dir"]).parts:
                time.sleep(999)

    _stub_runner(monkeypatch, HungBuild(_MUTATION_BASELINE_XML))
    monkeypatch.setattr(fv, "DEFAULT_MUTATION_TIMEOUT_S", 0.5)
    with pytest.raises(
        FunctionalVerificationError, match="rejected .* timed out .* before the sim"
    ):
        fv.run_functional_verification_with_mutations(request, proposals)


@pytest.mark.parametrize("shadow", ["test_gcd/__init__.py", "out/test_gcd.py"])
def test_shadowed_entry_refused_before_build(tmp_path, monkeypatch, shadow):
    _setup_inputs(tmp_path)
    request = _write_request(tmp_path / "request.json", _base_request())
    conflict = tmp_path / shadow
    conflict.parent.mkdir()
    conflict.write_text("raise AssertionError('must not import')\n")
    monkeypatch.setattr(fv, "_import_runner", lambda: pytest.fail("reached runner"))

    with pytest.raises(FunctionalVerificationError) as exc:
        run_functional_verification(request, output_dir=str(tmp_path / "out"))
    assert str(conflict) in str(exc.value)
    assert str(tmp_path / "test_gcd.py") in str(exc.value)


def test_mutant_working_directory_cannot_shadow_baseline_bench(tmp_path, monkeypatch):
    request = _write_mutation_request(tmp_path)
    proposals = _write_mutation_proposals(tmp_path, indices=(1,))
    _stub_runner(monkeypatch, _FakeRunner(_MUTATION_BASELINE_XML))
    output = tmp_path / "out"
    conflict = output / "mutants" / "mutant_1" / "test_dut.py"
    conflict.parent.mkdir(parents=True)
    conflict.write_text(_TESTBENCH)
    with pytest.raises(FunctionalVerificationError) as exc:
        fv.run_functional_verification_with_mutations(request, proposals, str(output))
    assert str(conflict) in str(exc.value)


@pytest.mark.parametrize("name", ["test_a,test_b", " test_a ", "pkg.test_a"])
def test_literal_filename_must_represent_one_top_level_import(tmp_path, name):
    _setup_inputs(tmp_path)
    (tmp_path / f"{name}.py").write_text(_TESTBENCH)
    request = _write_request(
        tmp_path / "request.json", _base_request(testbench={"module": name})
    )
    with pytest.raises(FunctionalVerificationError, match="one top-level"):
        run_functional_verification(request)


def test_bench_directory_must_survive_pythonpath_serialization(tmp_path):
    _setup_inputs(tmp_path)
    directory = tmp_path / f"one{os.pathsep}two"
    directory.mkdir()
    (directory / "test_gcd.py").write_text(_TESTBENCH)
    bench = {"module": "test_gcd", "search_path": directory.name}
    request = _write_request(tmp_path / "request.json", _base_request(testbench=bench))
    with pytest.raises(FunctionalVerificationError, match="PYTHONPATH separator"):
        run_functional_verification(request)


_SPLIT_BENCH_RTL = """module counter(input clk, input rst, output reg [3:0] q);
  always @(posedge clk) if (rst) q <= 0; else q <= q + 1;
endmodule
"""
_SPLIT_BENCH_HELPER = "def expected_after(n):\n    return n % 16\n"
_SPLIT_BENCH_TB = """import cocotb
from cocotb.clock import Clock
from cocotb.triggers import RisingEdge
from bench_helpers import expected_after


@cocotb.test()
async def test_counts(dut):
    cocotb.start_soon(Clock(dut.clk, 10, unit="ns").start())
    dut.rst.value = 1
    await RisingEdge(dut.clk)
    await RisingEdge(dut.clk)
    dut.rst.value = 0
    for _ in range(3):
        await RisingEdge(dut.clk)
    await RisingEdge(dut.clk)
    assert int(dut.q.value) == expected_after(3)
"""


@SKIP_NO_COCOTB
@SKIP_NO_ICARUS
def test_integration_search_path_list_two_directory_bench(tmp_path, monkeypatch):
    """Issue #5797: a bench split across two directories runs from the request
    alone (no ambient PYTHONPATH); listing only the first entry fails."""
    monkeypatch.delenv("PYTHONPATH", raising=False)
    (tmp_path / "bench").mkdir()
    (tmp_path / "lib").mkdir()
    _write(tmp_path / "counter.v", _SPLIT_BENCH_RTL)
    _write(tmp_path / "bench" / "test_counter.py", _SPLIT_BENCH_TB)
    _write(tmp_path / "lib" / "bench_helpers.py", _SPLIT_BENCH_HELPER)

    def _request(name, search_path):
        return _write_request(
            tmp_path / name,
            {
                "sources": ["counter.v"],
                "hdl_toplevel": "counter",
                "engine": "icarus",
                "testbench": {"module": "test_counter", "search_path": search_path},
            },
        )

    report = run_functional_verification(_request("ok.json", ["bench", "lib"]))
    assert report["status"] == "pass"
    assert report["test_count"] == 1

    with pytest.raises(FunctionalVerificationError):
        run_functional_verification(_request("bad.json", ["bench"]))
