"""Issue #11859: ``environment.sdf.input_race``.

A clock buffer and one flop are the whole case: with the buffer's ``IOPATH``
annotated, the flop is clocked later than the port, so a bench that changes
``d`` on the port's rising edge has it sampled one cycle early. The offline
tests cover the SDF tracing and the report; the live ones run ``iverilog``
(cocotb too, when installed) on a PDK-free netlist.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from helpers.tool_probes import SKIP_NO_COCOTB, SKIP_NO_ICARUS
from klayout_tools.cli.functional_verification_cmd import _print_text
from klayout_tools.functional_verification import run_functional_verification
from klayout_tools.functional_verification_base import (
    SDF_BUILD_ARGS,
    _with_root_before_annotator,
)
from klayout_tools.functional_verification_sdf_input_race import (
    INPUT_RACE_LOG,
    INPUT_RACE_MODULE,
    INPUT_RACE_REASON,
    _clock_port,
    _read_netlist,
    _Sample,
    input_race_report,
    prepare_sdf_monitors,
)

_MODELS = """\
`timescale 1ns/1ps
module ckbuf (output X, input A);
  buf (X, A);
  specify (A => X) = (0, 0); endspecify
endmodule
module dffr (output reg Q, input CLK, input D, input RESET_B);
  always @(posedge CLK or negedge RESET_B)
    if (!RESET_B) Q <= 1'b0; else Q <= D;
  specify
    (posedge CLK => (Q : D)) = (0, 0);
    (negedge RESET_B => (Q : RESET_B)) = (0, 0);
  endspecify
endmodule
"""

# The escaped instance name is the shape a synthesis flow gives a register.
_DUT = """\
`timescale 1ns/1ps
module dut (clk, rst_n, d, q);
 input clk;
 input rst_n;
 input d;
 output q;
 wire clk_i;
 ckbuf cts (.A(clk), .X(clk_i));
 dffr \\ff[0] (.CLK(clk_i), .D(d), .RESET_B(rst_n), .Q(q));
endmodule
"""

_SDF = """\
(DELAYFILE
 (SDFVERSION "3.0")
 (DESIGN "dut")
 (DIVIDER .)
 (TIMESCALE 1ns)
 (CELL (CELLTYPE "dut") (INSTANCE)
  (DELAY (ABSOLUTE
    (INTERCONNECT clk cts.A (0.000))
    (INTERCONNECT cts.X ff\\[0\\].CLK (%(net)s))
    (INTERCONNECT d ff\\[0\\].D (0.000))
    (INTERCONNECT rst_n ff\\[0\\].RESET_B (0.000))
    (INTERCONNECT ff\\[0\\].Q q (0.000)))))
 (CELL (CELLTYPE "ckbuf") (INSTANCE cts)
  (DELAY (ABSOLUTE (IOPATH A X (%(tree)s) (%(tree)s)))))
 (CELL (CELLTYPE "dffr") (INSTANCE ff\\[0\\])
  (DELAY (ABSOLUTE (IOPATH CLK Q (0.200) (0.200))))
  (TIMINGCHECK
    (RECOVERY (posedge RESET_B) (posedge CLK) (0.1))
    (SETUPHOLD (posedge D) (posedge CLK) (0.1) (-0.02))
    (HOLD (negedge D) (posedge CLK) (-0.02))))
)
"""

# ``q`` must still read the old value just after the edge following (or on
# which) ``d`` changed, and the new one a cycle later.
_BENCH = """\
`timescale 1ns/1ps
module tb;
  reg clk = 0, rst_n = 0, d = 0;
  wire q;
  dut u_dut (.clk(clk), .rst_n(rst_n), .d(d), .q(q));
  always #5 clk = ~clk;
  initial begin
    @(negedge clk); rst_n = 1;
    @(%(edge)s clk); d <= 1;
    #1;
    if (q !== 1'b0) $display("TB FAIL early q=%%b", q);
    else begin
      @(posedge clk); #1;
      if (q !== 1'b1) $display("TB FAIL late q=%%b", q);
      else $display("TB PASS");
    end
    $finish;
  end
endmodule
"""

# Stimulus on the inactive edge; only the reset is asserted on a rising one.
_RESET_BENCH = """\
`timescale 1ns/1ps
module tb;
  reg clk = 0, rst_n = 0, d = 0;
  wire q;
  dut u_dut (.clk(clk), .rst_n(rst_n), .d(d), .q(q));
  always #5 clk = ~clk;
  initial begin
    @(negedge clk); rst_n = 1;
    @(negedge clk); d <= 1;
    @(negedge clk); if (q !== 1'b1) $display("TB FAIL q=%b", q);
    @(posedge clk); rst_n <= 0; d <= 0;
    #2; if (q === 1'b0) $display("TB PASS");
    $finish;
  end
endmodule
"""

_COCOTB_BENCH = """\
import cocotb
from cocotb.clock import Clock
from cocotb.triggers import FallingEdge, RisingEdge, Timer


@cocotb.test()
async def test_capture_takes_one_cycle(dut):
    dut.rst_n.value = 0
    dut.d.value = 0
    cocotb.start_soon(Clock(dut.clk, 10, unit="ns").start())
    await FallingEdge(dut.clk)
    dut.rst_n.value = 1
    await RisingEdge(dut.clk)
    dut.d.value = 1
    await Timer(1, unit="ns")
    assert dut.q.value == 0
"""


def _write(path: Path, text: str) -> str:
    path.write_text(text, encoding="utf-8")
    return str(path)


def _stage(
    tmp_path: Path,
    *,
    bench: str | None = None,
    tree: str = "0.300",
    net: str = "0.000",
    sdf: str = _SDF,
    **sdf_options: str,
) -> Path:
    """The netlist, its SDF and a Verilog ``bench`` (cocotb's when ``None``);
    returns the request path."""
    _write(tmp_path / "models.v", _MODELS)
    _write(tmp_path / "dut.v", _DUT)
    _write(tmp_path / "t.sdf", sdf % {"tree": tree, "net": net})
    request = {
        "schema": "klt.functional_verification.request/1",
        "engine": "icarus",
        "sources": ["models.v", "dut.v"],
        "hdl_toplevel": "dut",
        "options": {"sdf": {"file": "t.sdf", **sdf_options}},
    }
    if bench is None:
        _write(tmp_path / "test_dut.py", _COCOTB_BENCH)
        request["testbench"] = {"module": "test_dut"}
    else:
        _write(tmp_path / "tb.v", bench)
        request["sources"].append("tb.v")
        request["testbench"] = {
            "verilog_top": "tb",
            "dut_instance": "tb.u_dut",
            "pass_marker": "TB PASS",
            "fail_marker": "TB FAIL",
        }
    _write(tmp_path / "request.json", json.dumps(request))
    return tmp_path / "request.json"


def _run(request: Path) -> dict:
    return run_functional_verification(
        str(request), output_dir=str(request.parent / "out")
    )


_EXPECTED_PIN = {
    "instance": "ff\\[0\\]",
    "data_pin": "D",
    "clock_pin": "CLK",
    "clock_port": "clk",
}


# --------------------------------------------------------------------------- #
# Reading the SDF.
# --------------------------------------------------------------------------- #


def test_reads_pins_and_async_levels_whatever_the_limits(tmp_path: Path) -> None:
    text = """(DELAYFILE (DIVIDER /)
 (CELL (CELLTYPE "f") (INSTANCE u/ff)
  (TIMINGCHECK
    (HOLD (posedge D) (posedge CLK) (-0.5))
    (HOLD (negedge D) (posedge CLK) (-0.5))
    (SETUP D (negedge GATE) (0.1))
    (SETUP E CLK (0.1))
    (SETUPHOLD (posedge SE) (COND en (posedge CLK)) (0.1) (0.1))
    (RECOVERY (posedge RESET_B) (posedge CLK) (0.1))
    (REMOVAL (negedge SET) (posedge CLK) (0.1))
    (WIDTH (posedge CLK) (1.0)))))"""
    netlist = _read_netlist([_write(tmp_path / "t.sdf", text)])
    assert list(netlist.samples) == [
        ("u/ff", "D", "posedge", "CLK"),
        ("u/ff", "D", "negedge", "GATE"),
    ]
    assert netlist.held == {"u/ff": {("RESET_B", "1'b0"), ("SET", "1'b1")}}


def test_clock_is_traced_back_to_its_port(tmp_path: Path) -> None:
    text = """(DELAYFILE (DIVIDER .)
 (CELL (CELLTYPE "top") (INSTANCE)
  (DELAY (ABSOLUTE
    (INTERCONNECT clk b0.A (0.1))
    (INTERCONNECT b0.X b1.A (0.1))
    (INTERCONNECT b1.X ff.CLK (0.1))
    (INTERCONNECT mux.X muxed.CLK (0.1))
    (INTERCONNECT loop.X loop.A (0.1))
    (INTERCONNECT opaque.X blind.CLK (0.1)))))
 (CELL (CELLTYPE "buf") (INSTANCE b0)
  (DELAY (ABSOLUTE (IOPATH A X (0.1) (0.1)))))
 (CELL (CELLTYPE "buf") (INSTANCE b1)
  (DELAY (ABSOLUTE (IOPATH A X (0.1) (0.1)))))
 (CELL (CELLTYPE "mux") (INSTANCE mux)
  (DELAY (ABSOLUTE (IOPATH A0 X (0.1)) (IOPATH A1 X (0.1)))))
 (CELL (CELLTYPE "buf") (INSTANCE loop)
  (DELAY (ABSOLUTE (IOPATH (posedge A) X (0.1))))))"""
    netlist = _read_netlist([_write(tmp_path / "t.sdf", text)])
    assert _clock_port(netlist, "ff.CLK") == "clk"
    for untraceable in ("muxed.CLK", "loop.A", "blind.CLK", "absent.CLK"):
        assert _clock_port(netlist, untraceable) is None, untraceable


def test_a_monitor_root_is_elaborated_before_the_annotation_shim() -> None:
    args = _with_root_before_annotator([*SDF_BUILD_ARGS, "-T", "typ"], "watch")
    assert args == [
        "-gspecify",
        "-ginterconnect",
        "-s",
        "watch",
        "-s",
        "klt_sdf_annotate",
        "-T",
        "typ",
    ]
    assert _with_root_before_annotator(["-s"], "watch") == ["-s", "-s", "watch"]


# --------------------------------------------------------------------------- #
# Preparing the monitor and reporting from the transcripts.
# --------------------------------------------------------------------------- #


def _prepare(tmp_path: Path, sdf_text: str) -> tuple[dict, list[str], list[str]]:
    _stage(tmp_path, bench=_RESET_BENCH, sdf=sdf_text)
    path = str(tmp_path / "t.sdf")
    sdf = {"file": path, "corner": "typ", "entries": "all", "annotate_paths": [path]}
    sources = [str(tmp_path / name) for name in ("models.v", "dut.v", "tb.v")]
    out = tmp_path / "out"
    out.mkdir()
    prepared = prepare_sdf_monitors(
        sdf, sources, ["-gspecify"], "dut", {"dut_instance": "tb.u_dut"}, str(out)
    )
    return sdf, *prepared


def test_prepare_watches_the_flop_and_spells_its_escaped_name(tmp_path: Path) -> None:
    sdf, sources, build_args = _prepare(tmp_path, _SDF)
    assert sources[-1].endswith(f"{INPUT_RACE_MODULE}.v")
    assert build_args == ["-gspecify", "-s", INPUT_RACE_MODULE]
    text = Path(sources[-1]).read_text(encoding="utf-8")
    assert "always @(tb.u_dut.rst_n or tb.u_dut.d) data_time = $simtime;" in text
    assert "always @(posedge tb.u_dut.\\ff[0] .CLK)" in text
    assert "tb.u_dut.\\ff[0] .RESET_B !== 1'b0" in text
    samples, log_path = sdf["input_race_plan"]
    assert (len(samples), Path(log_path).name) == (1, INPUT_RACE_LOG)


@pytest.mark.parametrize(
    ("old", "new"),
    [
        # No sampling check, so nothing says which pins to watch.
        ("(SETUPHOLD", "(SKEW"),
        # The clock pin is not traced to a port.
        ("(INTERCONNECT clk cts.A (0.000))", ""),
        # The instance is not in the netlist.
        ('(CELLTYPE "dffr") (INSTANCE ff', '(CELLTYPE "dffr") (INSTANCE gg'),
    ],
)
def test_prepare_is_a_passthrough_with_nothing_to_watch(
    tmp_path: Path, old: str, new: str
) -> None:
    text = _SDF.replace(old, new)
    if old == "(SETUPHOLD":
        text = text.replace("(HOLD (negedge D)", "(SKEW (negedge D)")
    assert text != _SDF
    sdf, sources, build_args = _prepare(tmp_path, text)
    assert [Path(source).name for source in sources] == ["models.v", "dut.v", "tb.v"]
    assert build_args == ["-gspecify"]
    assert "input_race_plan" not in sdf


def _sample(name: str) -> _Sample:
    return _Sample(name, "D", "CLK", "clk", "posedge", "d", "c", "p", ())


def test_report_is_absent_without_a_race(tmp_path: Path) -> None:
    assert input_race_report([_sample("ff")], str(tmp_path / "absent.log")) is None
    assert input_race_report([_sample("ff")], _write(tmp_path / "a.log", "")) is None


def test_report_unions_the_runs_and_caps_the_list(tmp_path: Path) -> None:
    samples = [_sample(f"ff{i}") for i in range(60)]
    first = _write(tmp_path / "a.log", "1\n1\n")
    second = _write(tmp_path / "b.log", "".join(f"{i}\n" for i in range(60)))
    block = input_race_report(samples, first)
    assert block == {
        "monitored": 60,
        "count": 1,
        "pins": [
            {
                "instance": "ff1",
                "data_pin": "D",
                "clock_pin": "CLK",
                "clock_port": "clk",
            }
        ],
        "pins_truncated": False,
        "reason": INPUT_RACE_REASON,
    }
    block = input_race_report(samples, second)
    assert (block["count"], len(block["pins"]), block["pins_truncated"]) == (
        60,
        50,
        True,
    )


# --------------------------------------------------------------------------- #
# Under a live Icarus.
# --------------------------------------------------------------------------- #


@SKIP_NO_ICARUS
def test_driving_on_the_active_edge_is_reported_as_a_race(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    report = _run(_stage(tmp_path, bench=_BENCH % {"edge": "posedge"}))
    assert report["status"] == "fail"
    assert "TB FAIL early q=1" in (tmp_path / "out" / "test_icarus.log").read_text()
    block = report["environment"]["sdf"]["input_race"]
    assert (block["monitored"], block["count"], block["pins"]) == (
        1,
        1,
        [_EXPECTED_PIN],
    )
    assert report["environment"]["sdf"]["annotated"] is True
    _print_text(report)
    assert "sdf: input race -- 1 pin(s) sampled" in capsys.readouterr().out


@SKIP_NO_ICARUS
@pytest.mark.parametrize(
    ("bench", "tree"),
    [
        # Same delays, stimulus on the inactive edge.
        (_BENCH % {"edge": "negedge"}, "0.300"),
        # Same stimulus, no clock insertion delay to race.
        (_BENCH % {"edge": "posedge"}, "0.000"),
        # Reset asserted inside the window: the flop takes no data then.
        (_RESET_BENCH, "0.300"),
    ],
    ids=["inactive-edge", "no-insertion-delay", "reset-on-edge"],
)
def test_a_correct_annotated_run_carries_no_race(
    tmp_path: Path, bench: str, tree: str
) -> None:
    report = _run(_stage(tmp_path, bench=bench, tree=tree))
    assert report["status"] == "pass"
    assert "input_race" not in report["environment"]["sdf"]


@SKIP_NO_ICARUS
@pytest.mark.parametrize("redrive", [False, True], ids=["alone", "input-moves"])
def test_a_late_path_is_listed_once_any_input_moves(
    tmp_path: Path, redrive: bool
) -> None:
    """The reason's caveat. ``d``, driven on the inactive edge, reaches ``D``
    after the port edge and in time for the flop. A later change of an input,
    which never reaches that sample, gets the pin listed all the same."""
    bench = _BENCH % {"edge": "negedge"}
    if redrive:
        bench = bench.replace("@(posedge clk); #1;", "@(posedge clk); #0.15 d<=0; #1;")
    sdf = _SDF.replace("ff\\[0\\].D (0.000)", "ff\\[0\\].D (5.100)")
    report = _run(_stage(tmp_path, bench=bench, sdf=sdf))
    assert report["status"] == "pass"
    assert ("input_race" in report["environment"]["sdf"]) is redrive


@SKIP_NO_ICARUS
def test_interconnect_only_mode_still_traces_the_clock(tmp_path: Path) -> None:
    """The mode removes the buffer's ``IOPATH``, the arc the trace walks, so
    the trace reads the SDF as captured; the net delay alone races."""
    report = _run(
        _stage(
            tmp_path,
            bench=_BENCH % {"edge": "posedge"},
            net="0.300",
            entries="interconnect",
        )
    )
    assert report["status"] == "fail"
    assert report["environment"]["sdf"]["input_race"]["pins"] == [_EXPECTED_PIN]


@SKIP_NO_ICARUS
@pytest.mark.parametrize(
    ("traced", "timing_checks"),
    [(True, False), (True, True), (False, True)],
    ids=["input-race", "both-monitors", "timing-checks-alone"],
)
def test_monitor_roots_leave_annotated_net_delays_alone(
    tmp_path: Path, traced: bool, timing_checks: bool
) -> None:
    """Only a net delay clocks the flop late here, so a monitor root that
    changed how Icarus scales ``INTERCONNECT`` delays would turn the run
    green. Without the ``clk`` net the clock is not traced, which leaves the
    timing checks' root alone. A plain instance name: they cannot spell the
    escaped one."""
    sdf = _SDF if traced else _SDF.replace("(INTERCONNECT clk cts.A (0.000))", "")
    request = _stage(
        tmp_path,
        bench=_BENCH % {"edge": "posedge"},
        tree="0.000",
        net="0.300",
        sdf=sdf,
    )
    for name, escaped, plain in (
        ("dut.v", "\\ff[0] ", "ff0 "),
        ("t.sdf", "ff\\[0\\]", "ff0"),
    ):
        path = tmp_path / name
        assert escaped in path.read_text()
        _write(path, path.read_text().replace(escaped, plain))
    doc = json.loads(request.read_text())
    doc["options"]["sdf"]["timing_checks"] = timing_checks
    request.write_text(json.dumps(doc))
    report = _run(request)
    assert "TB FAIL early q=1" in (tmp_path / "out" / "test_icarus.log").read_text()
    assert ("input_race" in report["environment"]["sdf"]) is traced


@SKIP_NO_ICARUS
@SKIP_NO_COCOTB
def test_cocotb_drive_after_rising_edge_is_reported_as_a_race(tmp_path: Path) -> None:
    report = _run(_stage(tmp_path))
    assert report["status"] == "fail"
    assert report["environment"]["sdf"]["input_race"]["pins"] == [_EXPECTED_PIN]
