"""`options.initial_state` on the Verilog-bench path (issue #9111).

A self-checking marker bench runs a gate-level netlist from a defined
power-up state with no cocotb port. The fixture is the issue's own: a 2-bit
register of UDP flops wired to hold its own output, so it stays `x` forever
unless the power-up state is driven. Needs only `iverilog`/`vvp`.
"""

from __future__ import annotations

import hashlib
import json
import subprocess
from pathlib import Path

import pytest

from helpers.tool_probes import SKIP_NO_ICARUS as needs_icarus
from klayout_tools import functional_verification_verilog_top as fvt
from klayout_tools.cli import main
from klayout_tools.functional_verification import (
    FunctionalVerificationError,
    run_functional_verification,
)
from klayout_tools.functional_verification_check import (
    check_functional_verification_report,
)
from test_functional_verification_check import _check, _forbid_simulation

CELLS = """\
`timescale 1ns/1ps
primitive udp_dff (q, d, clk);
    output q; reg q;
    input d, clk;
    table
       0 (01) : ? : 0 ;
       1 (01) : ? : 1 ;
       ? (?0) : ? : - ;
       ? (1x) : ? : - ;
       * ?    : ? : - ;
    endtable
endprimitive
module DFF (input D, input CLK, output Q);
    udp_dff u (Q, D, CLK);
endmodule
"""

NETLIST = """\
module dut (clk, q);
    input clk;
    output [1:0] q;
    DFF r0 (.D(q[0]), .CLK(clk), .Q(q[0]));
    DFF r1 (.D(q[1]), .CLK(clk), .Q(q[1]));
endmodule
"""

#: The issue's bench, verbatim.
TB = """\
`timescale 1ns/1ps
module tb;
    reg clk = 0;
    wire [1:0] q;
    dut u_dut (.clk(clk), .q(q));
    always #5 clk = ~clk;
    initial begin
        repeat (4) @(posedge clk);
        #1;
        if (^q === 1'bx) $display("tb: FAIL q=%b", q);
        else             $display("tb: PASS q=%b", q);
        $finish;
    end
endmodule
"""

#: The same bench plus a caller plusarg naming the one power-up value it
#: refuses (seed 1 gives `q=11`, seed 2 `q=10`).
TB_REJECT = (
    TB.replace("    wire [1:0] q;\n", "    wire [1:0] q;\n    reg [1:0] reject;\n")
    .replace(
        "        repeat (4) @(posedge clk);\n",
        '        if ($value$plusargs("reject=%b", reject)) ;\n'
        "        repeat (4) @(posedge clk);\n",
    )
    .replace("if (^q === 1'bx)", "if (^q === 1'bx || q === reject)")
)

TB_TWO_DUTS = """\
`timescale 1ns/1ps
module tb;
    reg clk = 0;
    wire [1:0] qa, qb;
    dut u_a (.clk(clk), .q(qa));
    dut u_b (.clk(clk), .q(qb));
    always #5 clk = ~clk;
    initial begin
        repeat (4) @(posedge clk);
        #1;
        if (^qb === 1'bx) $display("tb: FAIL q=%b", qb);
        else              $display("tb: PASS q=%b", qb);
        $finish;
    end
endmodule
"""

TB_WRAPPED = """\
`timescale 1ns/1ps
module wrap (clk, q);
    input clk;
    output [1:0] q;
    dut u_inner (.clk(clk), .q(q));
endmodule
module tb;
    reg clk = 0;
    wire [1:0] q;
    wrap u_wrap (.clk(clk), .q(q));
    always #5 clk = ~clk;
    initial begin
        repeat (4) @(posedge clk);
        #1;
        if (^q === 1'bx) $display("tb: FAIL q=%b", q);
        else             $display("tb: PASS q=%b", q);
        $finish;
    end
endmodule
"""

#: The DUT inside an unnamed `generate` conditional: Icarus elaborates it as
#: `tb.genblk1.u_dut`, a name the source never spells.
TB_GENERATE = TB.replace(
    "    dut u_dut (.clk(clk), .q(q));\n",
    "    generate if (1) dut u_dut (.clk(clk), .q(q)); endgenerate\n",
)

#: The DUT under an escaped instance name.
TB_ESCAPED = TB.replace("dut u_dut (", r"dut \u.dut (")

ENABLE_CELLS = (
    CELLS
    + """\
module DFFDE (input D, input DE, input CLK, output Q);
    udp_dff u (Q, D, CLK);
endmodule
"""
)

ENABLE_NETLIST = """\
module dut (clk, de, q);
    input clk;
    input de;
    output [1:0] q;
    DFFDE r0 (.D(q[0]), .DE(de), .CLK(clk), .Q(q[0]));
    DFFDE r1 (.D(q[1]), .DE(de), .CLK(clk), .Q(q[1]));
endmodule
"""

SEEDED = {"mode": "random", "seeds": [1, 2], "netlist": "netlist.v", "clock": "clk"}
ABSENT = {"path": None, "scope": "absent", "sha256": None}


def _request(
    tmp_path: Path,
    *,
    initial_state=SEEDED,
    cells=CELLS,
    netlist=NETLIST,
    bench=TB,
    **testbench,
) -> str:
    """The issue's request, staged into ``tmp_path``: ``testbench`` keyword
    arguments extend its ``testbench`` block, the file arguments replace a
    fixture file, and ``initial_state=None`` drops ``options`` altogether."""
    (tmp_path / "cells.v").write_text(cells)
    (tmp_path / "netlist.v").write_text(netlist)
    (tmp_path / "tb.v").write_text(bench)
    doc = {
        "schema": "klt.functional_verification.request/1",
        "engine": "icarus",
        "sources": ["netlist.v", "cells.v", "tb.v"],
        "hdl_toplevel": "dut",
        "testbench": {
            "verilog_top": "tb",
            "pass_marker": "tb: PASS",
            "fail_marker": "tb: FAIL",
            **testbench,
        },
        "options": {} if initial_state is None else {"initial_state": initial_state},
    }
    path = tmp_path / "request.json"
    path.write_text(json.dumps(doc))
    return str(path)


def _artifact(tmp_path: Path, name: str) -> Path:
    return tmp_path / ".klt" / "functional-verification" / name


def _transcript(tmp_path: Path, name: str = "test_icarus.log") -> str:
    return _artifact(tmp_path, name).read_text()


class _SimulatorSpy:
    """The real ``subprocess.run``, recording every ``iverilog``/``vvp`` argv."""

    def __init__(self):
        self.argvs: list[list[str]] = []
        self._real = subprocess.run

    def __call__(self, cmd, **kwargs):
        # `iverilog -V` / `vvp -V` are the version probes, not runs.
        if (
            isinstance(cmd, list)
            and cmd[0] in ("iverilog", "vvp")
            and cmd[1:2] != ["-V"]
        ):
            self.argvs.append(cmd)
        return self._real(cmd, **kwargs)


def _spy_simulator(monkeypatch) -> _SimulatorSpy:
    spy = _SimulatorSpy()
    monkeypatch.setattr(fvt.subprocess, "run", spy)
    return spy


# -- the issue's request ------------------------------------------------------


@needs_icarus
def test_control_without_initial_state_still_fails_from_x(tmp_path):
    report = run_functional_verification(_request(tmp_path, initial_state=None))

    assert report["status"] == "fail"
    assert "tb: FAIL q=xx" in _transcript(tmp_path)
    assert report["environment"]["initial_state"] is None
    assert not _artifact(tmp_path, "klt_initial_state.v").exists()


@needs_icarus
def test_issue_request_exits_0(tmp_path, capsys):
    request = _request(tmp_path)

    assert main(["functional-verification", request, "--format", "json"]) == 0

    assert json.loads(capsys.readouterr().out)["status"] == "pass"


@needs_icarus
def test_seeded_bench_is_built_once_and_run_once_per_seed(tmp_path, monkeypatch):
    spy = _spy_simulator(monkeypatch)

    report = run_functional_verification(_request(tmp_path))

    assert report["status"] == "pass"
    assert (report["test_count"], report["passed_count"], report["failed_count"]) == (
        2,
        2,
        0,
    )
    assert [t["initial_state_seed"] for t in report["tests"]] == [1, 2]
    assert {t["status"] for t in report["tests"]} == {"passed"}
    assert [cmd[0] for cmd in spy.argvs] == ["iverilog", "vvp", "vvp"]
    assert "+klt_init_seed=1" in spy.argvs[1]
    assert "+klt_init_seed=2" in spy.argvs[2]
    first, second = (
        _transcript(tmp_path, f"test_icarus_init_seed{s}.log") for s in (1, 2)
    )
    assert "tb: PASS q=11" in first
    assert "tb: PASS q=10" in second
    state = report["environment"]["initial_state"]
    assert (state["mode"], state["seeds"], state["clock"]) == ("random", [1, 2], "clk")
    assert (state["state_elements"], state["d_nets"]) == (2, 2)
    assert (
        state["netlist"]["sha256"]
        == "sha256:" + hashlib.sha256((tmp_path / "netlist.v").read_bytes()).hexdigest()
    )
    assert state["runs"] == [
        {"seed": 1, "status": "pass", "results_xml": ABSENT},
        {"seed": 2, "status": "pass", "results_xml": ABSENT},
    ]
    # As on the cocotb path, the top-level evidence fields describe the first run.
    first_log = _artifact(tmp_path, "test_icarus_init_seed1.log")
    assert report["environment"]["results_xml"] == ABSENT
    assert report.local_paths["results_xml"] is None
    assert report.local_paths["test_log"] == str(first_log)
    assert (
        report["environment"]["test_log"]["sha256"]
        == "sha256:" + hashlib.sha256(first_log.read_bytes()).hexdigest()
    )
    assert not _artifact(tmp_path, "test_icarus.log").exists()
    # The shim drives the DUT where it sits inside the bench, never `dut.*`.
    shim = _artifact(tmp_path, "klt_initial_state.v").read_text()
    assert "force tb.u_dut.r0.D = klt_bit_0;" in shim
    assert "force tb.u_dut.r1.D = klt_bit_1;" in shim
    assert "@(negedge tb.u_dut.clk);" in shim
    assert "release tb.u_dut.r1.D;" in shim
    assert "-s" in spy.argvs[0] and "klt_initial_state" in spy.argvs[0]


@needs_icarus
def test_a_failing_later_seed_exits_3_with_one_pass_and_one_failure(tmp_path, capsys):
    request = _request(tmp_path, bench=TB_REJECT, plusargs=["+reject=10"])

    assert main(["functional-verification", request, "--format", "json"]) == 3

    report = json.loads(capsys.readouterr().out)
    assert report["status"] == "fail"
    assert (report["passed_count"], report["failed_count"]) == (1, 1)
    assert [t["status"] for t in report["tests"]] == ["passed", "failed"]
    assert [t["initial_state_seed"] for t in report["tests"]] == [1, 2]
    assert (
        report["tests"][1]["error_message"]
        == "fail_marker 'tb: FAIL' found in the transcript"
    )
    assert [
        run["status"] for run in report["environment"]["initial_state"]["runs"]
    ] == ["pass", "fail"]
    # The caller's plusarg reaches every seed's run and is echoed alone.
    assert report["environment"]["plusargs"] == ["+reject=10"]
    assert "tb: PASS q=11" in _transcript(tmp_path, "test_icarus_init_seed1.log")
    assert "tb: FAIL q=10" in _transcript(tmp_path, "test_icarus_init_seed2.log")


@needs_icarus
def test_x_mode_is_one_unseeded_run(tmp_path, monkeypatch):
    spy = _spy_simulator(monkeypatch)

    report = run_functional_verification(
        _request(
            tmp_path,
            initial_state={"mode": "x", "netlist": "netlist.v"},
            plusargs=["+klt_init_seed=5"],
        )
    )

    assert [cmd[0] for cmd in spy.argvs] == ["iverilog", "vvp"]
    assert spy.argvs[1][2:] == ["+klt_init_seed=5"]  # Only the caller supplies a seed.
    saved = tmp_path / "report.json"
    saved.write_text(json.dumps(report))
    assert (
        check_functional_verification_report(
            str(saved), str(tmp_path / "request.json")
        )["status"]
        == "match"
    )
    assert report["test_count"] == 1
    assert "initial_state_seed" not in report["tests"][0]
    # On this hold-register bench an unknown power-up state is the FAIL marker.
    assert report["status"] == "fail"
    assert "tb: FAIL q=xx" in _transcript(tmp_path)
    assert report.local_paths["test_log"] == str(_artifact(tmp_path, "test_icarus.log"))
    state = report["environment"]["initial_state"]
    assert (state["mode"], state["seeds"], state["runs"]) == ("x", [], [])
    assert (
        "force tb.u_dut.r0.D = 1'bx;"
        in _artifact(tmp_path, "klt_initial_state.v").read_text()
    )


@needs_icarus
def test_seeded_report_passes_the_offline_check(tmp_path, monkeypatch, capsys):
    request = _request(tmp_path)
    assert main(["functional-verification", request, "--format", "json"]) == 0
    report = tmp_path / "report.json"
    report.write_text(capsys.readouterr().out)
    _forbid_simulation(monkeypatch)

    assert _check(request, report, capsys, 0) == {}


# -- honest limits carry over unchanged ---------------------------------------


@needs_icarus
def test_enable_flop_is_still_refused_naming_the_instance(tmp_path, monkeypatch):
    spy = _spy_simulator(monkeypatch)

    with pytest.raises(
        FunctionalVerificationError,
        match=r"cannot drive 2 state element\(s\): r0 \(DFFDE: enable_cell\)",
    ):
        run_functional_verification(
            _request(tmp_path, cells=ENABLE_CELLS, netlist=ENABLE_NETLIST)
        )

    assert spy.argvs == []
    assert not _artifact(tmp_path, "build_icarus.log").exists()


# Each explicit path drives the DUT whose output the marker bench observes.
HARD_TO_FIND_DUT = [
    pytest.param(TB_TWO_DUTS, "tb.u_b", id="two_duts"),
    pytest.param(
        TB_TWO_DUTS.replace("u_b (", r"\u.b ("), "tb.\\u.b ", id="mixed_escaped"
    ),
    pytest.param(
        TB_TWO_DUTS.replace("u_b (", "u_b[0:0] ("), "tb.u_b[0]", id="mixed_array"
    ),
    pytest.param(TB_WRAPPED, "tb.u_wrap.u_inner", id="wrapped"),
    pytest.param(TB_GENERATE, "tb.genblk1.u_dut", id="generate_region"),
    pytest.param(
        TB.replace("dut u_dut", "if (1) dut u_dut"),
        "tb.genblk1.u_dut",
        id="implicit_generate",
    ),
    pytest.param(TB_ESCAPED, "tb.\\u.dut ", id="escaped_name"),
    pytest.param(
        TB.replace("u_dut (", r"\always ("), "tb.\\always ", id="escaped_keyword"
    ),
]


@pytest.mark.parametrize("bench, path", HARD_TO_FIND_DUT)
def test_dut_instance_is_required_when_the_dut_is_not_the_one_plain_instance(
    tmp_path, bench, path
):
    with pytest.raises(
        FunctionalVerificationError, match=r"requires testbench\.dut_instance"
    ):
        run_functional_verification(_request(tmp_path, bench=bench))
    assert not _artifact(tmp_path, "build_icarus.log").exists()


@needs_icarus
@pytest.mark.parametrize("bench, path", HARD_TO_FIND_DUT)
def test_dut_instance_drives_the_dut_it_names(tmp_path, bench, path):
    report = run_functional_verification(
        _request(tmp_path, bench=bench, dut_instance=path)
    )

    assert report["status"] == "pass"
    shim = _artifact(tmp_path, "klt_initial_state.v").read_text()
    assert f"@(negedge {path}.clk);" in shim


@needs_icarus
def test_inference_uses_only_active_declarations(tmp_path):
    bench = TB.replace("dut u_dut", "`ifdef ENABLE_DUT\n    dut u_dut").replace(
        ".q(q));", ".q(q));\n`endif"
    )
    request = Path(_request(tmp_path, bench=bench))
    with pytest.raises(
        FunctionalVerificationError, match=r"requires testbench\.dut_instance"
    ):
        run_functional_verification(str(request))
    assert not _artifact(tmp_path, "build_icarus.log").exists()

    doc = json.loads(request.read_text())
    doc["options"]["source_defines"] = {"tb.v": {"ENABLE_DUT": None}}
    request.write_text(json.dumps(doc))
    assert run_functional_verification(str(request))["status"] == "pass"


def test_reserved_seed_plusarg_is_refused_before_any_build(tmp_path):
    request = _request(tmp_path, plusargs=["+tag=ok", "+klt_init_seed=7"])

    with pytest.raises(
        FunctionalVerificationError,
        match=r"request.testbench.plusargs\[1\] uses the klt-reserved name "
        "'klt_init_seed'",
    ):
        run_functional_verification(request)

    assert not (tmp_path / ".klt").exists()
