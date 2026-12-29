"""Issue #11810: an Icarus transcript keeps every line whole.

``vvp``'s stdout, its stderr and, on the cocotb path, cocotb's embedded Python
all write one file. Redirected stdout is block-buffered and stderr is not, so
a stderr record (``VPI error: Could not insert intermodpath!``) landed inside
whichever stdout line straddled a buffer boundary. A split head line is one
the SDF gate does not read.

Every Icarus run is now given ``vvp -i``, and a cocotb run
``PYTHONUNBUFFERED=1`` as well. The real-simulator tests here force the splice
without depending on path lengths: a bench line longer than any stdio buffer
leaves its tail buffered on the old code, and the record written next lands in
front of that tail.

A writer can still leave a line open in front of a diagnostic (``$write``,
``print(end="")``, a helper process). The SDF scan reads ``klt``'s own
diagnostics behind it, and ``klt`` adds no output of its own to the transcript.
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from helpers.cocotb_fakes import FakeCocotbRunner as _FakeRunner
from helpers.tool_probes import SKIP_NO_COCOTB, SKIP_NO_ICARUS
from klayout_tools import functional_verification as fv
from klayout_tools import functional_verification_verilog_top as fvt
from klayout_tools.functional_verification import (
    FunctionalVerificationError,
    run_functional_verification,
)
from klayout_tools.functional_verification_base import _unbuffered_test_kwargs
from test_functional_verification import (
    _RESULTS_XML_WITH_SKIP,
    _base_request,
    _setup_inputs,
    _stub_runner,
    _write,
    _write_request,
)
from test_functional_verification_sdf_ifnone_edge import _request as _edge_request
from test_functional_verification_sdf_ifnone_edge import _stage as _stage_edge
from test_functional_verification_sdf_internal_bit_select import _DUT_V, _sdf_text
from test_functional_verification_sdf_vpi_intermodpath import _INTERLEAVED_RECORD

_VPI_HEAD = "VPI error: Could not insert intermodpath!"

#: Longer than a stdio buffer and not a multiple of one, so a block-buffered
#: stdout writes part of the line and holds the rest.
_LONG = 300_001
_LONG_LINE = "a" * _LONG


def _transcript(report) -> list[str]:
    return Path(report.local_paths["test_log"]).read_text().splitlines()


# --------------------------------------------------------------------------- #
# What each path asks of the simulator
# --------------------------------------------------------------------------- #


def test_cocotb_run_asks_for_an_unbuffered_transcript(tmp_path, monkeypatch):
    _setup_inputs(tmp_path)
    request = _write_request(tmp_path / "request.json", _base_request())
    runner = _stub_runner(monkeypatch, _FakeRunner(_RESULTS_XML_WITH_SKIP))

    report = run_functional_verification(request)

    assert runner.test_kwargs["test_args"] == ["-i"]
    assert runner.test_kwargs["extra_env"] == {"PYTHONUNBUFFERED": "1"}
    # The build step runs no `vvp`, and the echo stays the request's own `env`.
    assert "test_args" not in runner.build_kwargs
    assert report["environment"]["env"] == {}


def test_request_env_keeps_its_own_pythonunbuffered(tmp_path, monkeypatch):
    _setup_inputs(tmp_path)
    env = {"PYTHONUNBUFFERED": "", "MY_VAR": "1"}
    request = _write_request(tmp_path / "request.json", _base_request(env=env))
    runner = _stub_runner(monkeypatch, _FakeRunner(_RESULTS_XML_WITH_SKIP))

    report = run_functional_verification(request)

    assert runner.test_kwargs["extra_env"] == env
    assert report["environment"]["env"] == env


def test_verilator_is_given_no_vvp_option():
    assert _unbuffered_test_kwargs("verilator", {"MY_VAR": "1"}) == {
        "test_args": [],
        "extra_env": {"MY_VAR": "1"},
    }
    assert _unbuffered_test_kwargs("verilator", None)["extra_env"] == {}


def test_verilog_bench_runs_vvp_unbuffered(tmp_path, monkeypatch):
    argvs = []

    def fake_run(cmd, **kwargs):
        argvs.append(cmd)
        return subprocess.CompletedProcess(cmd, 0)

    monkeypatch.setattr(fvt.subprocess, "run", fake_run)
    spec = {"test_log": str(tmp_path / "test.log"), "plusargs": ["+go"]}

    fvt._run_bench("sim.vvp", spec, str(tmp_path))

    # A `vvp` option, so ahead of the compiled design; plusargs follow it.
    assert argvs == [["vvp", "-i", "sim.vvp", "+go"]]


# --------------------------------------------------------------------------- #
# A diagnostic behind a line another writer left open
# --------------------------------------------------------------------------- #

_OWN_SDF = "/runs/a b/klt_sdf_safe.sdf"
_OWN_ERROR = f"SDF ERROR: {_OWN_SDF}:7: Unable to match ModPath B -> Z in tb.u_buf"
_OWN_BENIGN = f"SDF WARNING: {_OWN_SDF}:3: TIMINGCHECK not supported."
_PORT1 = "port1 = Y, port1_has_index = 0, port1_bit_index = 0"
_PORT2 = "port2 = A, port2_has_index = 0, port2_bit_index = 0"


_OWN_SHIM = "/runs/a b/klt_sdf_annotate.v"


def _scan_own(tmp_path, text):
    log = _write(tmp_path / "test.log", text)
    return fv._scan_sdf_diagnostics(log, own_paths=[_OWN_SDF, _OWN_SHIM])


@pytest.mark.parametrize("before", ["progress 249", "5.00ns INFO     cocotb "])
def test_scan_reads_an_own_diagnostic_behind_an_open_line(tmp_path, before):
    text = f"{before}{_OWN_ERROR}\n{before}{_OWN_BENIGN}\n"

    assert _scan_own(tmp_path, text) == ([_OWN_ERROR], {"timingcheck": 1})


def test_scan_reads_the_last_own_diagnostic_on_a_line(tmp_path):
    """The simulator's write is the one that ends the line: a bench quoting an
    exempt warning without a newline does not exempt the error behind it."""
    assert _scan_own(tmp_path, f"{_OWN_BENIGN}{_OWN_ERROR}\n") == ([_OWN_ERROR], {})


def test_scan_reads_an_annotation_call_warning_split_after_its_head(tmp_path):
    """Icarus writes this one in two calls, head first."""
    head = f"SDF WARNING: {_OWN_SHIM}:7:"

    text = f'progress{head} \nUnable to open SDF file "x". Skipping this annotation.\n'

    assert _scan_own(tmp_path, text) == ([head], {})


@pytest.mark.parametrize(
    "quoted",
    [
        "SDF ERROR: route.sdf:7: Unable to match ModPath B -> Z",
        "SDF WARNING: /archive/klt_sdf_annotate.v:7: Unable to open SDF file",
        "SDF ERROR: /archive/klt_sdf_safe.sdf:7: Unable to match ModPath B -> Z",
    ],
)
def test_scan_ignores_quoted_text_naming_another_file(tmp_path, quoted):
    """Only this run's exact paths count, not a file of the same name."""
    assert _scan_own(tmp_path, f"previous run reported {quoted}\n") == ([], {})


def test_scan_reads_a_record_behind_unterminated_output(tmp_path):
    text = f"progress {_VPI_HEAD}\n\t{_PORT1}\n\t{_PORT2}\n"

    assert _scan_own(tmp_path, text) == (
        [f"{_VPI_HEAD} ({_PORT1}; {_PORT2})"],
        {},
    )


@pytest.mark.parametrize("following", ["", "PASS\n", f"\t{_PORT2}\n"])
def test_scan_ignores_a_quoted_head_without_the_port1_line(tmp_path, following):
    assert _scan_own(tmp_path, f"saw {_VPI_HEAD}\n{following}") == ([], {})


@pytest.mark.parametrize("shim_warning", [False, True])
def test_gate_refuses_a_lone_diagnostic_among_concurrent_output(
    tmp_path, monkeypatch, shim_warning
):
    """Public entry point: one VPI-only record, or one warning naming the
    generated module, between benign warnings."""
    _stage_edge(tmp_path)
    _write(tmp_path / "route.sdf", _UNMATCHED_IOPATH_SDF)
    out = tmp_path / ".klt" / "functional-verification"
    record = _INTERLEAVED_RECORD
    if shim_warning:
        record = f"progress SDF WARNING: {out / 'klt_sdf_annotate.v'}:7: bad call\n"
    benign = "SDF WARNING: route.sdf:3: TIMINGCHECK not supported.\n" * 200
    log = benign + record + benign
    runner = _FakeRunner(_RESULTS_XML_WITH_SKIP, extra_test_log=log)
    _stub_runner(monkeypatch, runner)

    with pytest.raises(FunctionalVerificationError) as refused:
        run_functional_verification(
            _edge_request(tmp_path, "request.json", {"file": "route.sdf"})
        )

    assert "1 diagnostic(s)" in str(refused.value)


# --------------------------------------------------------------------------- #
# Real simulator
# --------------------------------------------------------------------------- #

_BENCH_V = """\
`timescale 1ns/1ns
module tb;
  reg in = 0;
  wire o1, o2, o3, o4, o5, o6, o7, o8;
  dut dut(.in(in), .out1(o1), .out2(o2), .out3(o3), .out4(o4),
          .out5(o5), .out6(o6), .out7(o7), .out8(o8));
  initial begin
    $display("%s", {{{long}{{"a"}}}});
    {before}
    $sdf_annotate("{sdf}", dut);
    #15 $display("PASS");
    $finish;
  end
endmodule
"""


def _run_rejecting_bench(tmp_path, before=""):
    """A real run of a bench that calls ``$sdf_annotate`` itself, after
    ``before``, on a design with four rejected ``INTERCONNECT`` entries."""
    _write(tmp_path / "dut.v", _DUT_V)
    sdf = _write(tmp_path / "route.sdf", _sdf_text())
    bench = _BENCH_V.format(long=_LONG, before=before, sdf=sdf)
    _write(tmp_path / "tb.v", bench)
    request = {
        "engine": "icarus",
        "sources": ["dut.v", "tb.v"],
        "hdl_toplevel": "dut",
        "testbench": {"verilog_top": "tb", "pass_marker": "PASS"},
        "options": {"build_args": ["-gspecify", "-ginterconnect"]},
    }
    request_path = _write(tmp_path / "request.json", json.dumps(request))
    return run_functional_verification(request_path)


@SKIP_NO_ICARUS
def test_real_icarus_verilog_bench_keeps_every_diagnostic_whole(tmp_path):
    """The first rejection is written right after a long ``$display`` line, so
    a block-buffered run glues its head onto that line and the scan reads one
    rejection fewer."""
    report = _run_rejecting_bench(tmp_path)

    assert report["status"] == "pass"
    lines = _transcript(report)
    assert lines[0] == _LONG_LINE
    assert lines.count(_VPI_HEAD) == 4
    assert sum(line.startswith("SDF ERROR: ") for line in lines) == 4
    actionable, _ = fv._scan_sdf_diagnostics(report.local_paths["test_log"])
    assert sum(d.startswith(_VPI_HEAD) for d in actionable) == 4
    assert len(actionable) == 8


@SKIP_NO_ICARUS
def test_real_icarus_rejection_after_an_unterminated_write_counts(tmp_path):
    report = _run_rejecting_bench(tmp_path, before='$write("progress ");')

    assert f"progress {_VPI_HEAD}" in _transcript(report)
    actionable, _ = fv._scan_sdf_diagnostics(report.local_paths["test_log"])
    assert sum(d.startswith(_VPI_HEAD) for d in actionable) == 4


_STREAMS_V = """\
`timescale 1ns/1ns
module klt_streams(input wire a);
  initial begin
    $display("%s", {{{long}{{"a"}}}});
    // 32'h8000_0002 is Verilog's descriptor for stderr.
    $fdisplay(32'h80000002, "VPI error: Could not insert intermodpath!");
    $display("SIM-END");
  end
endmodule
"""

_PYTHON_TB = """\
import os

import cocotb
from cocotb.triggers import Timer


@cocotb.test()
async def test_streams(dut):
    print("PY-PRINT")
    os.write(2, b"PY-STDERR\\n")
    await Timer(1, unit="ns")
"""


@SKIP_NO_COCOTB
@SKIP_NO_ICARUS
def test_real_icarus_cocotb_run_keeps_both_writers_in_order(tmp_path, monkeypatch):
    """Both stdout writers inside ``vvp`` are unbuffered: C's ``$display`` and
    the embedded Python's ``print`` each reach the file before the stderr
    write that follows it. Buffered, either one would arrive after."""
    monkeypatch.delenv("PYTHONUNBUFFERED", raising=False)
    _write(tmp_path / "dut.v", _STREAMS_V.format(long=_LONG))
    _write(tmp_path / "test_streams.py", _PYTHON_TB)
    request = {
        "engine": "icarus",
        "sources": ["dut.v"],
        "hdl_toplevel": "klt_streams",
        "testbench": {"module": "test_streams"},
        "options": {"timescale": ["1ns", "1ns"]},
    }
    request_path = _write(tmp_path / "request.json", json.dumps(request))

    report = run_functional_verification(request_path)

    assert report["status"] == "pass", report["tests"]
    lines = _transcript(report)
    start = lines.index(_LONG_LINE)
    assert lines[start : start + 3] == [_LONG_LINE, _VPI_HEAD, "SIM-END"]
    assert lines.index("PY-PRINT") + 1 == lines.index("PY-STDERR")


# --------------------------------------------------------------------------- #
# The SDF gate, behind unterminated output
# --------------------------------------------------------------------------- #


#: `klt_buf` has no pin `B`: one ordinary `SDF ERROR:` line and nothing else,
#: so the gate has only that line to refuse on.
_UNMATCHED_IOPATH_SDF = """\
(DELAYFILE
  (SDFVERSION "3.0")
  (DESIGN "edge_top")
  (DIVIDER .)
  (TIMESCALE 1ns)
  (CELL
    (CELLTYPE "klt_buf")
    (INSTANCE u_buf)
    (DELAY (ABSOLUTE
      (IOPATH B Z (1:1:1) (1:1:1))
    ))
  )
)
"""

_PARTIAL_PRINT_TB = """\
import cocotb
from cocotb.triggers import Timer


@cocotb.test()
async def test_partial_print(dut):
    print("progress", end="")
    await Timer(1, unit="ns")
"""

_PARTIAL_WRITE_V = """\
`timescale 1ns/1ns
module tb;
  reg a = 0, b = 0, s = 0;
  wire y, m, w;
  edge_top dut(.a(a), .b(b), .s(s), .y(y), .m(m), .w(w));
  initial begin
    $write("progress");
    #15 $display("PASS");
    $finish;
  end
endmodule
"""


def _assert_sdf_gate_refuses(tmp_path, request_path):
    with pytest.raises(FunctionalVerificationError) as refused:
        run_functional_verification(request_path)
    assert "Unable to match ModPath B -> Z" in str(refused.value)


@SKIP_NO_COCOTB
@SKIP_NO_ICARUS
def test_real_icarus_sdf_gate_refuses_behind_an_unterminated_print(
    tmp_path, monkeypatch
):
    """The test's partial line is in the file before `$sdf_annotate` runs."""
    monkeypatch.delenv("PYTHONUNBUFFERED", raising=False)
    _stage_edge(tmp_path, testbench=_PARTIAL_PRINT_TB)
    _write(tmp_path / "route.sdf", _UNMATCHED_IOPATH_SDF)

    _assert_sdf_gate_refuses(
        tmp_path, _edge_request(tmp_path, "request.json", {"file": "route.sdf"})
    )


def _edge_bench_request(tmp_path, bench, sdf_text, **markers):
    """A Verilog-bench request running ``bench`` on the `edge_top` netlist."""
    _stage_edge(tmp_path)
    _write(tmp_path / "route.sdf", sdf_text)
    _write(tmp_path / "tb.v", bench)
    request = {
        "engine": "icarus",
        # The bench first: its `timescale carries to the two files after it.
        "sources": ["tb.v", "edge_top.v", "cells.v"],
        "hdl_toplevel": "edge_top",
        "testbench": {"verilog_top": "tb", "dut_instance": "tb.dut", **markers},
        "options": {"sdf": {"file": "route.sdf"}},
    }
    return _write(tmp_path / "request.json", json.dumps(request))


@SKIP_NO_ICARUS
def test_real_icarus_sdf_gate_refuses_behind_an_unterminated_write(tmp_path):
    _assert_sdf_gate_refuses(
        tmp_path,
        _edge_bench_request(
            tmp_path, _PARTIAL_WRITE_V, _UNMATCHED_IOPATH_SDF, pass_marker="PASS"
        ),
    )


#: A helper's ``print`` writes its text and its newline separately; here the
#: annotation is certain to fall between the two.
_HELPER_TB = """\
import os

import cocotb
from cocotb.triggers import Timer


@cocotb.test()
async def test_helper_output(dut):
    os.system("printf 'progress 249'")
    await Timer(1, unit="ns")
"""


@SKIP_NO_COCOTB
@SKIP_NO_ICARUS
def test_real_icarus_sdf_gate_refuses_behind_a_helper_process_line(tmp_path):
    _stage_edge(tmp_path, testbench=_HELPER_TB)
    _write(tmp_path / "route.sdf", _UNMATCHED_IOPATH_SDF)

    _assert_sdf_gate_refuses(
        tmp_path, _edge_request(tmp_path, "request.json", {"file": "route.sdf"})
    )


_FAILING_CHECK_V = """\
`timescale 1ns/1ns
module tb;
  reg a = 0, b = 0, s = 0;
  wire y, m, w;
  edge_top dut(.a(a), .b(b), .s(s), .y(y), .m(m), .w(w));
  initial begin
    $write("self check: ");
    #5 $display("FAIL");
    $display("saw SDF WARNING: /archive/klt_sdf_annotate.v:7: Unable to open");
    $display("DONE");
    $finish;
  end
endmodule
"""


@SKIP_NO_ICARUS
def test_real_icarus_silent_annotation_keeps_a_bench_marker_whole(tmp_path):
    """An annotation with nothing to report adds nothing between the two
    halves of ``fail_marker``, and a quoted warning from another run's module
    is not this run's."""
    request = _edge_bench_request(
        tmp_path,
        _FAILING_CHECK_V,
        _UNMATCHED_IOPATH_SDF.replace("IOPATH B Z", "IOPATH A Z"),
        pass_marker="DONE",
        fail_marker="self check: FAIL",
    )

    report = run_functional_verification(request)

    assert report["environment"]["sdf"]["annotated"] is True
    assert "self check: FAIL" in _transcript(report)
    assert report["status"] == "fail"
