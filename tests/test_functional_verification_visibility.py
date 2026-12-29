"""``options.public``: narrowing Verilator signal visibility to the top module
(issue #11911).

The stubbed tier checks what reaches ``Runner.build()`` and what the report
records. The live tier builds with real Verilator and asks, through VPI, which
signals a cocotb bench can still reach.
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest

from klayout_tools.cli import main
from klayout_tools.functional_verification import (
    FunctionalVerificationError,
    run_functional_verification,
    run_functional_verification_with_mutations,
)
from test_functional_verification import (
    _MUTATION_BASELINE_XML,
    _MUTATION_KILLED_XML,
    _RESULTS_XML_WITH_SKIP,
    SKIP_NO_COCOTB,
    _base_request,
    _ContentAwareFakeRunner,
    _FakeRunner,
    _setup_inputs,
    _stub_mutation_runner,
    _stub_runner,
    _write_mutation_proposals,
    _write_mutation_request,
    _write_request,
)

_TOP_ONLY = ["--no-public-flat-rw", "--public-depth", "1"]


def _run(tmp_path, monkeypatch, engine, **options):
    _setup_inputs(tmp_path)
    request_path = _write_request(
        tmp_path / "request.json", _base_request(engine=engine, options=options)
    )
    runner = _stub_runner(monkeypatch, _FakeRunner(_RESULTS_XML_WITH_SKIP))
    return runner, run_functional_verification(request_path)


@pytest.mark.parametrize("engine", ["icarus", "verilator"])
@pytest.mark.parametrize("public", [{}, {"public": "all"}])
def test_all_leaves_the_build_args_unchanged(tmp_path, monkeypatch, engine, public):
    runner, report = _run(
        tmp_path, monkeypatch, engine, build_args=["--assert"], **public
    )

    assert runner.build_kwargs["build_args"] == ["--assert"]
    assert report["environment"]["public"] == "all"


def test_top_narrows_verilator_ahead_of_the_callers_args(tmp_path, monkeypatch):
    runner, report = _run(
        tmp_path,
        monkeypatch,
        "verilator",
        public="top",
        build_args=["--assert", "--public-ignore", "--no-public-flat-rw"],
    )

    assert runner.build_kwargs["build_args"] == [
        *_TOP_ONLY,
        "--assert",
        "--public-ignore",
        "--no-public-flat-rw",
    ]
    assert report["environment"]["public"] == "top"


@pytest.mark.parametrize("flag", ["--no-public-flat-rw", "-no-public-flat-rw"])
def test_callers_own_narrowing_is_not_reported_as_all(tmp_path, monkeypatch, flag):
    runner, report = _run(tmp_path, monkeypatch, "verilator", build_args=[flag])

    assert runner.build_kwargs["build_args"] == [flag]
    assert report["environment"]["public"] == "custom"


@pytest.mark.parametrize("value", ["TOP", "none", "custom", "", None, True, ["top"]])
def test_an_invalid_value_is_rejected_before_any_build(tmp_path, monkeypatch, value):
    with pytest.raises(FunctionalVerificationError, match="options.public must be"):
        _run(tmp_path, monkeypatch, "verilator", public=value)

    assert not (tmp_path / ".klt").exists()


def test_an_invalid_value_is_exit_1(tmp_path, capsys):
    _setup_inputs(tmp_path)
    request_path = _write_request(
        tmp_path / "request.json",
        _base_request(engine="verilator", options={"public": "submodules"}),
    )

    exit_code = main(["functional-verification", request_path, "--format", "json"])

    assert exit_code == 1
    error = json.loads(capsys.readouterr().err)["error"]
    assert "options.public must be 'all' or 'top'" in error["message"]


def test_top_on_icarus_is_rejected_not_ignored(tmp_path, monkeypatch):
    with pytest.raises(
        FunctionalVerificationError, match="requires engine 'verilator'"
    ):
        _run(tmp_path, monkeypatch, "icarus", public="top")

    assert not (tmp_path / ".klt").exists()


@pytest.mark.parametrize(
    "build_args",
    [
        ["--public"],
        ["--public-flat-rw"],
        ["-public-flat-rw"],
        ["--public-depth", "3"],
        ["--public-params"],
    ],
)
def test_top_rejects_a_build_arg_that_widens_it_again(
    tmp_path, monkeypatch, build_args
):
    with pytest.raises(FunctionalVerificationError) as excinfo:
        _run(tmp_path, monkeypatch, "verilator", public="top", build_args=build_args)

    assert repr(build_args[0]) in str(excinfo.value)
    assert not (tmp_path / ".klt").exists()


class _BuildArgsLoggingRunner(_ContentAwareFakeRunner):
    """Mutant variants build in a forked child, so each build's args are
    appended to a file the parent can read back."""

    def __init__(self, log: Path):
        super().__init__(_MUTATION_BASELINE_XML, _MUTATION_KILLED_XML, "wire a = 9;")
        self.log = log

    def build(self, **kwargs):
        with open(self.log, "a", encoding="utf-8") as handle:
            handle.write(json.dumps(kwargs["build_args"]) + "\n")
        super().build(**kwargs)


def test_top_applies_to_the_baseline_and_every_mutant(tmp_path, monkeypatch):
    request_path = _write_mutation_request(tmp_path)
    request = json.loads(Path(request_path).read_text(encoding="utf-8"))
    request["engine"] = "verilator"
    request["options"]["public"] = "top"
    _write_request(Path(request_path), request)
    log = tmp_path / "build_args.jsonl"
    _stub_mutation_runner(monkeypatch, _BuildArgsLoggingRunner(log))

    report = run_functional_verification_with_mutations(
        request_path, _write_mutation_proposals(tmp_path)
    )

    builds = [json.loads(line) for line in log.read_text("utf-8").splitlines()]
    assert builds == [_TOP_ONLY] * 3  # the baseline, then two mutants
    assert report["environment"]["public"] == "top"


@pytest.mark.skipif(shutil.which("iverilog") is None, reason="iverilog not installed")
def test_a_verilog_bench_records_all(tmp_path):
    (tmp_path / "tb.v").write_text("module tb; initial $finish; endmodule\n")
    request_path = _write_request(
        tmp_path / "request.json",
        {
            "sources": ["tb.v"],
            "hdl_toplevel": "tb",
            "testbench": {"verilog_top": "tb"},
        },
    )

    report = run_functional_verification(request_path)

    assert report["environment"]["public"] == "all"


# --------------------------------------------------------------------------- #
# Live: real cocotb + Verilator
# --------------------------------------------------------------------------- #

_LIVE_RTL = """\
module leaf(input wire a, input wire b, output wire y);
  wire leaf_int;
  assign leaf_int = a & b;
  assign y = leaf_int;
endmodule

module top(input wire a, input wire b, output wire y);
  wire top_int;
  leaf u_leaf(.a(a), .b(b), .y(top_int));
  assign y = top_int;
endmodule
"""

_LIVE_BENCH = """\
import os

import cocotb
from cocotb.triggers import Timer


@cocotb.test()
async def visibility(dut):
    for a, b in ((1, 1), (1, 0), (0, 1)):
        dut.a.value = a
        dut.b.value = b
        await Timer(1, unit="ns")
        assert int(dut.y.value) == (a & b)
        assert int(dut.top_int.value) == (a & b)

    if os.environ["EXPECT_SUBMODULE"] == "1":
        assert int(dut.u_leaf.leaf_int.value) == 0
    else:
        leaf = getattr(dut, "u_leaf", None)
        assert getattr(leaf, "leaf_int", None) is None
"""


def _live(tmp_path, public, **options):
    (tmp_path / "top.v").write_text(_LIVE_RTL, encoding="utf-8")
    (tmp_path / "bench.py").write_text(_LIVE_BENCH, encoding="utf-8")
    request_path = _write_request(
        tmp_path / "request.json",
        {
            "engine": "verilator",
            "sources": ["top.v"],
            "hdl_toplevel": "top",
            "testbench": {"module": "bench"},
            "env": {"EXPECT_SUBMODULE": "0" if public == "top" else "1"},
            "options": {"public": public, **options},
        },
    )
    report = run_functional_verification(request_path)
    syms = tmp_path / ".klt/functional-verification/sim_build_verilator"
    generated = "".join(p.read_text("utf-8") for p in syms.glob("Vtop__Syms*.cpp"))
    return report, generated


@SKIP_NO_COCOTB
@pytest.mark.skipif(shutil.which("verilator") is None, reason="no verilator")
@pytest.mark.parametrize("public", ["all", "top"])
def test_live_verilator_visibility(tmp_path, public):
    report, generated = _live(tmp_path, public)

    assert report["status"] == "pass", report["tests"]
    assert report["environment"]["public"] == public
    assert 'varInsert("top_int"' in generated
    assert ('varInsert("leaf_int"' in generated) is (public == "all")


@SKIP_NO_COCOTB
@pytest.mark.skipif(
    shutil.which("verilator") is None or shutil.which("verilator_coverage") is None,
    reason="no verilator/verilator_coverage",
)
def test_live_verilator_top_with_coverage_and_trace(tmp_path):
    report, generated = _live(tmp_path, "top", coverage=True, trace=True)

    assert report["status"] == "pass", report["tests"]
    assert report["coverage"]["line_pct"] is not None
    assert report["trace"]["size_bytes"] > 0
    assert 'varInsert("leaf_int"' not in generated
