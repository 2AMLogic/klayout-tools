"""`testbench.runs`: several (testcase, plusargs) runs on one build
(issue #11696).

Hermetic tiers: shape validation naming the entry before any build, the
refused combinations, the inheritance rule between the request-level
selectors and a run's own, a stubbed two-testcase x three-seed matrix (one
runner build, six test launches, per-run evidence), a failing entry, missing
results stale artifacts cannot replace, the unchanged legacy request, offline
`--check`, and the text output's attribution. A real Verilator smoke run
(``test_functional_verification_runs_live.py``) covers the process boundary.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

from helpers.cocotb_fakes import FakeCocotbRunner
from klayout_tools.cli import main
from klayout_tools.cli.functional_verification_cmd import _print_text
from klayout_tools.functional_verification import (
    FunctionalVerificationError,
    run_functional_verification,
    run_functional_verification_with_mutations,
)
from klayout_tools.functional_verification_check import (
    check_functional_verification_report,
)
from test_functional_verification import (
    _MUTATION_DUT_RTL,
    _RESULTS_XML_EMPTY,
    _RESULTS_XML_WITH_SKIP,
    _base_request,
    _setup_inputs,
    _stub_mutation_runner,
    _stub_runner,
    _write_mutation_proposals,
    _write_request,
)
from test_functional_verification_initial_state import MODELS, NETLIST
from test_functional_verification_verilog_top import _edit

_TESTS = ("test_a", "test_b")
_SEEDS = (1, 2, 3)
_PASS_XML = (
    '<testsuites name="results"><testsuite name="all">'
    '<property name="random_seed" value="1" />'
    '<testcase name="test_a" time="0.01" sim_time_ns="10.0" />'
    '<testcase name="test_b" time="0.01" sim_time_ns="10.0" />'
    "</testsuite></testsuites>\n"
)
_FAIL_XML = _PASS_XML.replace(
    '<testcase name="test_a" time="0.01" sim_time_ns="10.0" />',
    '<testcase name="test_a" time="0.01" sim_time_ns="10.0">'
    '<failure error_type="AssertionError" error_msg="seed broke it" /></testcase>',
)


def _example_runs() -> list[dict]:
    """The documented example: two testcases x three runtime seeds."""
    return [
        {
            "testcase": test,
            "plusargs": ["+verilator+rand+reset+2", f"+verilator+seed+{seed}"],
        }
        for test in _TESTS
        for seed in _SEEDS
    ]


def _expected() -> list[tuple]:
    return [(run["testcase"], run["plusargs"]) for run in _example_runs()]


def _request(tmp_path: Path, testbench: dict | None = None, **overrides) -> str:
    _setup_inputs(tmp_path)
    request = _base_request(testbench={"module": "test_gcd", "runs": _example_runs()})
    if testbench is not None:
        request["testbench"] = testbench
    request.update(overrides)
    return _write_request(tmp_path / "request.json", request)


class _MatrixRunner(FakeCocotbRunner):
    """Counts builds, records every test launch, and writes each run's
    ``results.xml`` from the tables keyed on ``(testcase, last plusarg)`` --
    so six runs of the same two testcases leave six distinct evidence files,
    and one entry alone can be made to fail or to crash. A key in
    ``withhold`` writes nothing (a crashed simulator); one in ``failing``
    writes a failing verdict."""

    def __init__(self, *, failing=(), withhold=(), xml=_PASS_XML):
        super().__init__(None)
        self.build_calls = 0
        self.test_calls: list[dict] = []
        self.failing = set(failing)
        self.withhold = set(withhold)
        self.xml = xml

    def build(self, **kwargs):
        self.build_calls += 1
        super().build(**kwargs)

    def test(self, **kwargs):
        self.test_calls.append(kwargs)
        super().test(**kwargs)
        key = (kwargs["testcase"], kwargs["plusargs"][-1] if kwargs["plusargs"] else "")
        if key in self.withhold:
            return
        Path(kwargs["results_xml"]).write_text(
            _FAIL_XML if key in self.failing else self.xml, encoding="utf-8"
        )


def _out(tmp_path: Path) -> Path:
    return tmp_path / ".klt" / "functional-verification"


# -- validation, before any build ---------------------------------------------


@pytest.mark.parametrize(
    "runs,match",
    [
        ("x", "request.testbench.runs must be a non-empty array"),
        ([], "request.testbench.runs must be a non-empty array"),
        ([1], r"request.testbench.runs\[0\] must be a JSON object"),
        ([{"name": "a"}], r"request.testbench.runs\[0\] has unknown key\(s\): name"),
        ([{}, {"name": "a"}], r"runs\[1\] has unknown key\(s\): name"),
        ([{"testcase": ""}], r"runs\[0\].testcase must be a non-empty string"),
        ([{"testcase": []}], r"runs\[0\].testcase array entries must be non-empty"),
        ([{"testcase": [1]}], r"runs\[0\].testcase array entries must be non-empty"),
        ([{"testcase": 5}], r"runs\[0\].testcase must be a string, an array"),
        ([{"plusargs": "+a"}], r"runs\[0\].plusargs must be an array of strings"),
        ([{"plusargs": ["a"]}], r"runs\[0\].plusargs\[0\] must start with '\+'"),
        ([{"plusargs": [""]}], r"runs\[0\].plusargs\[0\] must be a non-empty string"),
        (
            [{"plusargs": ["+klt_init_seed=1"]}],
            r"runs\[0\].plusargs\[0\] uses the klt-reserved name 'klt_init_seed'",
        ),
        ([{"env": []}], r"runs\[0\].env must be a JSON object"),
        ([{"env": {"A": 1}}], r"runs\[0\].env\['A'\] must be a string"),
        ([{"env": {"A=": "1"}}], r"runs\[0\].env keys must be non-empty strings"),
        ([{"env": {"PYTHONPATH": "x"}}], r"runs\[0\].env cannot set PYTHONPATH"),
    ],
)
def test_malformed_entries_name_the_entry_before_any_build(
    tmp_path, monkeypatch, runs, match
):
    request = _request(tmp_path, {"module": "test_gcd", "runs": runs})
    runner = _stub_runner(monkeypatch, _MatrixRunner())

    with pytest.raises(FunctionalVerificationError, match=match):
        run_functional_verification(request)

    assert (runner.build_calls, runner.test_calls) == (0, [])


@pytest.mark.parametrize(
    "overrides,match",
    [
        (
            {"options": {"initial_state": {"mode": "x", "netlist": "gcd.v"}}},
            "cannot be combined with options.initial_state",
        ),
        (
            {"options": {"trace": True, "timescale": ["1ns", "1ps"]}},
            "cannot be combined with options.trace",
        ),
        (
            {"engine": "verilator", "options": {"coverage": True}},
            "cannot be combined with options.coverage",
        ),
        (
            {"testbench": {"verilog_top": "tb", "runs": _example_runs()}},
            "request.testbench.runs applies to a cocotb testbench",
        ),
        (
            {"testbench": {"command": {"argv": ["true"]}, "runs": _example_runs()}},
            "testbench.command cannot be combined with other testbench fields",
        ),
    ],
)
def test_unsupported_combinations_are_refused_before_the_build(
    tmp_path, monkeypatch, overrides, match
):
    request = _request(tmp_path, **overrides)
    runner = _stub_runner(monkeypatch, _MatrixRunner())

    with pytest.raises(FunctionalVerificationError, match=match):
        run_functional_verification(request)

    assert (runner.build_calls, runner.test_calls) == (0, [])


def test_mutations_refuse_a_run_list_before_the_baseline(tmp_path, monkeypatch):
    request = _request(tmp_path, sources=["dut.v"], hdl_toplevel="dut")
    Path(request).with_name("dut.v").write_text(_MUTATION_DUT_RTL, encoding="utf-8")
    proposals = _write_mutation_proposals(tmp_path)
    runner = _stub_mutation_runner(monkeypatch, _MatrixRunner())

    with pytest.raises(FunctionalVerificationError, match="runs.*--mutations"):
        run_functional_verification_with_mutations(request, proposals)

    assert (runner.build_calls, runner.test_calls) == (0, [])


# -- the inheritance rule -------------------------------------------------------


def test_request_level_selectors_are_defaults_an_entry_replaces_wholesale(
    tmp_path, monkeypatch
):
    """A run inherits `testbench.testcase` / `testbench.plusargs` when it omits
    the key; a key present replaces the request-level value for that run alone
    (`null` = no filter / no plusargs); `env` is laid over `request.env`."""
    request = _request(
        tmp_path,
        {
            "module": "test_gcd",
            "testcase": "test_a",
            "plusargs": ["+base=1"],
            "runs": [
                {},
                {"testcase": None, "plusargs": None},
                {"plusargs": ["+x=2"], "env": {"B": "2"}},
            ],
        },
        env={"A": "1"},
    )
    runner = _stub_runner(monkeypatch, _MatrixRunner())

    report = run_functional_verification(request)

    effective = [
        ("test_a", ["+base=1"], {"A": "1"}),
        (None, [], {"A": "1"}),
        ("test_a", ["+x=2"], {"A": "1", "B": "2"}),
    ]
    # The launch also carries the Icarus transcript default (issue #11810),
    # which no run's echoed `env` below repeats.
    assert [
        (c["testcase"], c["plusargs"], c["extra_env"]) for c in runner.test_calls
    ] == [
        (testcase, plusargs, {"PYTHONUNBUFFERED": "1", **env})
        for testcase, plusargs, env in effective
    ]
    assert [c["test_args"] for c in runner.test_calls] == [["-i"]] * 3
    assert [
        (r["testcase"], r["plusargs"], r["env"]) for r in report["environment"]["runs"]
    ] == (effective)
    assert report["environment"]["plusargs"] == ["+base=1"]
    assert report["environment"]["env"] == {"A": "1"}


# -- the matrix: one build, six launches, per-run evidence ----------------------


def test_stubbed_matrix_builds_once_and_launches_six_processes(tmp_path, monkeypatch):
    request = _request(tmp_path)
    runner = _stub_runner(monkeypatch, _MatrixRunner())
    (tmp_path / ".git").mkdir()

    report = run_functional_verification(request)

    assert runner.build_calls == 1
    assert len(runner.test_calls) == 6
    assert [(c["testcase"], c["plusargs"]) for c in runner.test_calls] == _expected()
    out = _out(tmp_path)
    assert [Path(c["results_xml"]).name for c in runner.test_calls] == [
        f"results_icarus_run{i}.xml" for i in range(6)
    ]
    assert [Path(c["log_file"]).name for c in runner.test_calls] == [
        f"test_icarus_run{i}.log" for i in range(6)
    ]
    assert not (out / "results_icarus.xml").exists()

    runs = report["environment"]["runs"]
    assert [r["index"] for r in runs] == list(range(6))
    assert [(r["testcase"], r["plusargs"]) for r in runs] == _expected()
    for i, run in enumerate(runs):
        prefix = ".klt/functional-verification/"
        assert (run["status"], run["passed_count"], run["failed_count"]) == (
            "pass",
            2,
            0,
        )
        assert run["results_xml"]["path"] == f"{prefix}results_icarus_run{i}.xml"
        assert run["test_log"]["path"] == f"{prefix}test_icarus_run{i}.log"
        digest = hashlib.sha256(
            (out / f"results_icarus_run{i}.xml").read_bytes()
        ).hexdigest()
        assert run["results_xml"]["sha256"] == f"sha256:{digest}"
    assert [t["run_index"] for t in report["tests"]] == [
        i for i in range(6) for _ in _TESTS
    ]
    assert [t["name"] for t in report["tests"]][:2] == list(_TESTS)
    assert (report["test_count"], report["passed_count"], report["failed_count"]) == (
        12,
        12,
        0,
    )
    assert report["status"] == "pass"
    assert report["environment"]["results_xml"] == runs[0]["results_xml"]
    assert report["environment"]["plusargs"] == []
    assert report["environment"]["env"] == {}
    assert report.local_paths["results_xml"] == str(out / "results_icarus_run0.xml")


def test_a_failing_entry_still_lets_the_others_produce_evidence(tmp_path, monkeypatch):
    request = _request(tmp_path)
    runner = _stub_runner(
        monkeypatch, _MatrixRunner(failing={("test_a", "+verilator+seed+2")})
    )

    report = run_functional_verification(request)

    assert len(runner.test_calls) == 6
    assert (report["test_count"], report["passed_count"], report["failed_count"]) == (
        12,
        11,
        1,
    )
    runs = report["environment"]["runs"]
    assert [r["status"] for r in runs] == [
        "pass",
        "fail",
        "pass",
        "pass",
        "pass",
        "pass",
    ]
    assert (runs[1]["passed_count"], runs[1]["failed_count"]) == (1, 1)
    failed = [t for t in report["tests"] if t["status"] == "failed"]
    assert [(t["name"], t["run_index"]) for t in failed] == [("test_a", 1)]
    assert failed[0]["error_message"] == "seed broke it"
    for i in range(6):
        assert (_out(tmp_path) / f"results_icarus_run{i}.xml").is_file()
    assert main(["functional-verification", request, "--format", "json"]) == 3


def test_missing_results_cannot_be_replaced_by_stale_artifacts(tmp_path, monkeypatch):
    """A leftover per-run (or legacy) results file from a prior invocation
    is removed before each run; a run that then writes nothing fails the
    request naming its entry rather than passing on the stale file."""
    out = _out(tmp_path)
    out.mkdir(parents=True)
    for name in [
        "results_icarus.xml",
        *(f"results_icarus_run{i}.xml" for i in range(6)),
    ]:
        (out / name).write_text(_PASS_XML, encoding="utf-8")
    request = _request(tmp_path)
    runner = _stub_runner(
        monkeypatch, _MatrixRunner(withhold={("test_a", "+verilator+seed+3")})
    )

    with pytest.raises(
        FunctionalVerificationError, match=r"request.testbench.runs\[2\]: .*results"
    ):
        run_functional_verification(request)

    assert len(runner.test_calls) == 6
    assert not (out / "results_icarus.xml").exists()
    assert not (out / "results_icarus_run2.xml").exists()
    assert (out / "results_icarus_run5.xml").is_file()


def test_a_run_with_zero_tests_names_the_entry(tmp_path, monkeypatch):
    request = _request(tmp_path)
    _stub_runner(monkeypatch, _MatrixRunner(xml=_RESULTS_XML_EMPTY))

    with pytest.raises(
        FunctionalVerificationError,
        match=r"request.testbench.runs\[0\]: testbench module 'test_gcd' "
        "registered no tests",
    ):
        run_functional_verification(request)


# -- legacy requests -------------------------------------------------------------


@pytest.mark.parametrize(
    "testbench", [{"module": "test_gcd"}, {"module": "test_gcd", "runs": None}]
)
def test_a_request_without_a_run_list_is_unchanged(tmp_path, monkeypatch, testbench):
    request = _request(tmp_path, testbench)
    runner = _stub_runner(monkeypatch, FakeCocotbRunner(_RESULTS_XML_WITH_SKIP))

    report = run_functional_verification(request)

    assert report["environment"]["runs"] is None
    assert all("run_index" not in t for t in report["tests"])
    assert runner.test_kwargs["plusargs"] == []
    assert report.local_paths["results_xml"].endswith("results_icarus.xml")


def test_the_initial_state_seed_sweep_keeps_its_own_report(tmp_path, monkeypatch):
    for name, text in (
        ("models.v", MODELS),
        ("net.v", NETLIST),
        ("test_gcd.py", "# stub\n"),
    ):
        (tmp_path / name).write_text(text, encoding="utf-8")
    request = _write_request(
        tmp_path / "request.json",
        {
            "engine": "icarus",
            "sources": ["models.v", "net.v"],
            "hdl_toplevel": "top",
            "testbench": {"module": "test_gcd"},
            "options": {
                "initial_state": {"mode": "random", "seeds": [3, 4], "netlist": "net.v"}
            },
        },
    )
    runner = _stub_runner(monkeypatch, _MatrixRunner())

    report = run_functional_verification(request)

    assert len(runner.test_calls) == 2
    assert report["environment"]["runs"] is None
    assert [r["seed"] for r in report["environment"]["initial_state"]["runs"]] == [3, 4]
    assert all("run_index" not in t for t in report["tests"])


# -- offline `--check` -----------------------------------------------------------


def test_check_validates_run_entries_offline(tmp_path, monkeypatch):
    request = _request(tmp_path)
    _stub_runner(monkeypatch, _MatrixRunner())
    report = run_functional_verification(request)
    report_path = tmp_path / "fv.json"
    report_path.write_text(json.dumps(report), encoding="utf-8")

    result = check_functional_verification_report(str(report_path), request)
    assert result["status"] == "match"

    _edit(Path(request), **{"testbench.runs": [{"testcase": ""}]})
    with pytest.raises(FunctionalVerificationError, match=r"runs\[0\].testcase"):
        check_functional_verification_report(str(report_path), request)

    _edit(Path(request), **{"testbench.runs": _example_runs(), "options.trace": True})
    with pytest.raises(FunctionalVerificationError, match="options.trace"):
        check_functional_verification_report(str(report_path), request)


# -- text output -----------------------------------------------------------------


def test_text_output_attributes_each_test_and_run_to_its_run(capsys):
    run = {
        "index": 0,
        "testcase": None,
        "plusargs": ["+verilator+seed+1"],
        "status": "pass",
        "passed_count": 2,
        "failed_count": 0,
        "skipped_count": 0,
    }
    failing = {
        **run,
        "index": 1,
        "testcase": ["test_a", "test_b"],
        "plusargs": [],
        "status": "fail",
        "passed_count": 1,
        "failed_count": 1,
    }
    test = {"name": "test_a", "status": "passed", "sim_time_ns": 10.0}
    _print_text(
        {
            "engine": "icarus",
            "environment": {"engine_version": "13.0", "runs": [run, failing]},
            "hdl_toplevel": "gcd",
            "testbench": "test_gcd",
            "status": "fail",
            "test_count": 4,
            "passed_count": 3,
            "failed_count": 1,
            "skipped_count": 0,
            "tests": [
                {**test, "run_index": 0},
                {**test, "status": "failed", "run_index": 1},
            ],
            "coverage": None,
        }
    )
    lines = capsys.readouterr().out.splitlines()

    assert "[passed] test_a  run: 0  10.0 ns" in lines
    assert "[failed] test_a  run: 1  10.0 ns" in lines
    assert (
        "run[0]: pass  passed: 2  failed: 0  skipped: 0  testcase: *  "
        "plusargs: +verilator+seed+1"
    ) in lines
    assert (
        "run[1]: fail  passed: 1  failed: 1  skipped: 0  testcase: test_a,test_b  "
        "plusargs: "
    ) in lines
