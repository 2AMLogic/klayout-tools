"""Issue #11383: ``entries: "interconnect"`` turns the cell models' own
``specify`` path delays off with ``-gno-specify``.

With every ``IOPATH`` removed from the SDF, nothing overrides the placeholder
delays a cell library's Verilog models carry in their ``specify`` blocks. The
gf180mcu timing models give every arc ``(A1 => Z) = (1.0,1.0);``, so an
interconnect-only run on that library simulated a placeholder delay per cell
arc while its report described a net-delay-only annotation. These tests run
the reporter's two-buffer case on real Icarus through the Verilog-bench path,
which needs no cocotb, over every model shape that must not bring the
placeholder back or change what the model compiles to.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from helpers.tool_probes import SKIP_NO_ICARUS as needs_icarus
from klayout_tools import functional_verification as fv
from klayout_tools import functional_verification_sdf_pipeline as pipeline
from klayout_tools.functional_verification_base import sdf_trailing_build_args
from klayout_tools.sdf_syntax import interconnect_delays

_ARC = "(A => Z) = (1.0,1.0);"


def _model(body: str = "assign Z = A;", specify: str = _ARC) -> str:
    return (
        "`timescale 1ns/1ps\n"
        "module gf_buf (A, Z);\n  input A;\n  output Z;\n"
        f"  {body}\n  specify\n    {specify}\n  endspecify\nendmodule\n"
    )


def _write(path: Path, text: str) -> Path:
    path.write_text(text, encoding="utf-8")
    return path


def _stage(tmp_path: Path, model: str | None = None) -> None:
    """Two placeholder-delay buffers, an all-zero net delay, and a bench that
    passes only when the output follows the input at the input's own time."""
    _write(tmp_path / "gf_buf.v", _model() if model is None else model)
    _write(
        tmp_path / "two_buf.v",
        "`timescale 1ns/1ps\n"
        "module two_buf(input a, output y);\n"
        "  wire n1;\n"
        "  gf_buf b0(.A(a), .Z(n1));\n"
        "  gf_buf b1(.A(n1), .Z(y));\n"
        "endmodule\n",
    )
    _write(
        tmp_path / "tb.v",
        "`timescale 1ns/1ps\n"
        "module tb;\n"
        "  reg a = 0;\n"
        "  wire y;\n"
        "  realtime t_a, t_y;\n"
        "  two_buf dut(.a(a), .y(y));\n"
        "  always @(a) t_a = $realtime;\n"
        "  always @(y) t_y = $realtime;\n"
        "  initial begin\n"
        "    #5 a = 1;\n"
        "    #50;\n"
        "    if (y !== 1'b1)\n"
        '      $display("FAIL: y=%b 50 ns after the input rose", y);\n'
        "    else if (t_y != t_a)\n"
        '      $display("FAIL: y moved at %0.3f, the input at %0.3f", t_y, t_a);\n'
        '    else $display("PASS");\n'
        "    $finish;\n"
        "  end\n"
        "endmodule\n",
    )
    arc = "(IOPATH A Z (0.050:0.050:0.050) (0.050:0.050:0.050))"
    cells = "".join(
        f'  (CELL (CELLTYPE "gf_buf") (INSTANCE {name})\n'
        f"    (DELAY (ABSOLUTE {arc})))\n"
        for name in ("b0", "b1")
    )
    _write(
        tmp_path / "route.sdf",
        '(DELAYFILE (SDFVERSION "3.0") (DESIGN "two_buf") (DIVIDER .)\n'
        "  (TIMESCALE 1ns)\n"
        f"{cells}"
        '  (CELL (CELLTYPE "two_buf") (INSTANCE)\n'
        "    (DELAY (ABSOLUTE (INTERCONNECT b0.Z b1.A (0.000:0.000:0.000)))))\n"
        ")\n",
    )


def _write_request(
    tmp_path: Path, entries: str | None, name: str = "request.json", **options
) -> str:
    request = {
        "schema": "klt.functional_verification.request/1",
        "engine": "icarus",
        "sources": ["gf_buf.v", "two_buf.v", "tb.v"],
        "hdl_toplevel": "two_buf",
        "testbench": {
            "verilog_top": "tb",
            "pass_marker": "PASS",
            "fail_marker": "FAIL",
        },
    }
    if entries is not None:
        options["sdf"] = {"file": "route.sdf", "entries": entries}
        # The `$sdf_annotate` scope; only valid together with options.sdf.
        request["testbench"]["dut_instance"] = "tb.dut"
    request["options"] = options
    return str(_write(tmp_path / name, json.dumps(request)))


def _transcript(report) -> str:
    """The simulator console: klt derives the verdict from the markers and
    reports only the marker line, so the bench's own message is read here."""
    return Path(report.local_paths["test_log"]).read_text(encoding="utf-8")


def test_the_flag_is_added_for_the_interconnect_mode_only():
    assert sdf_trailing_build_args(None) == []
    assert sdf_trailing_build_args({"entries": "all"}) == []
    assert sdf_trailing_build_args({"entries": "interconnect"}) == ["-gno-specify"]


@needs_icarus
def test_integration_interconnect_mode_switches_at_the_inputs_time(tmp_path):
    """The reporter's case. The models are compiled as they are: the caller's
    file is untouched and no copy of it is written."""
    _stage(tmp_path)
    original = (tmp_path / "gf_buf.v").read_bytes()

    report = fv.run_functional_verification(_write_request(tmp_path, "interconnect"))

    assert report["status"] == "pass", _transcript(report)
    sdf = report["environment"]["sdf"]
    assert sdf["entries"] == "interconnect"
    assert sdf["interconnect_delays"] == {"total": 1, "non_zero": 0}
    assert sdf["dropped"]["iopath_interconnect_only"]["count"] == 2
    assert "-gno-specify" in sdf["dropped"]["iopath_interconnect_only"]["reason"]
    assert (tmp_path / "gf_buf.v").read_bytes() == original
    assert [p.name for p in tmp_path.rglob("gf_buf.v")] == ["gf_buf.v"]


#: ``(model, extra files, request options)``: shapes a text-level rewrite of
#: the models got wrong, and the flip-flop shape that must keep working with
#: ``specify`` off.
_SHAPES = {
    "scoped_define_and_sibling_include": (
        _model(body='`include "func.vh"'),
        {
            "func.vh": "`ifdef PASS_A\n  assign Z = A;\n"
            "`else\n  assign Z = 1'b0;\n`endif\n"
        },
        {
            "source_defines": {"gf_buf.v": {"PASS_A": None}},
            "build_args": ["-grelative-include"],
        },
    ),
    "path_from_a_macro": (
        "`define ARC " + _ARC + "\n" + _model(specify="`ARC"),
        {},
        {},
    ),
    "path_from_an_include": (
        _model(specify='\n`include "arc.vh"\n'),
        {"arc.vh": _ARC + "\n"},
        {"includes": ["."]},
    ),
    "path_delay_expression": (_model(specify="(A => Z) = (!0);"), {}, {}),
    "callers_gspecify": (_model(), {}, {"build_args": ["-gspecify"]}),
    # The sky130 flip-flop shape: logic reads a net only the timing check's
    # delayed-signal argument drives.
    "delayed_timing_check_signal": (
        _model(
            body="wire A_delayed;\n  reg notifier;\n  assign Z = A_delayed;",
            specify=f"{_ARC}\n    $setuphold(posedge A, posedge Z, 0.0, 0.0,"
            " notifier, , , A_delayed);",
        ),
        {},
        {},
    ),
}


@needs_icarus
@pytest.mark.parametrize("shape", _SHAPES)
def test_integration_no_model_shape_brings_the_placeholder_back(tmp_path, shape):
    model, files, options = _SHAPES[shape]
    _stage(tmp_path, model)
    for name, text in files.items():
        _write(tmp_path / name, text)

    report = fv.run_functional_verification(
        _write_request(tmp_path, "interconnect", **options)
    )

    assert report["status"] == "pass", _transcript(report)


@needs_icarus
def test_integration_without_the_flag_the_placeholder_stays(tmp_path, monkeypatch):
    """The control: the same bench, SDF and request with the flag withheld
    fail on the two placeholders, so the flag is what moved the output."""
    _stage(tmp_path)
    monkeypatch.setattr(fv, "sdf_trailing_build_args", lambda sdf: [])

    report = fv.run_functional_verification(_write_request(tmp_path, "interconnect"))

    assert report["status"] == "fail"
    assert _transcript(report).count("FAIL: y moved at 7.000, the input at 5.000") == 1


@needs_icarus
def test_integration_all_mode_and_no_sdf_simulate_as_before(tmp_path):
    """Criterion 3: under the full SDF the two 50 ps arcs override the
    placeholders and move the output 100 ps; without SDF the build has no
    ``-gspecify`` and Icarus omits every specify block."""
    _stage(tmp_path)

    plain = fv.run_functional_verification(
        _write_request(tmp_path, None, "request-plain.json")
    )
    assert plain["status"] == "pass"
    assert plain["environment"]["sdf"] is None
    full = fv.run_functional_verification(
        _write_request(tmp_path, "all", "request-all.json")
    )
    assert full["status"] == "fail"
    assert _transcript(full).count("FAIL: y moved at 5.100, the input at 5.000") == 1
    assert full["environment"]["sdf"]["interconnect_delays"] == {
        "total": 1,
        "non_zero": 0,
    }


@pytest.mark.parametrize(
    ("first", "expected"),
    [
        # Both bit-selected vector-port entries are deferred by the #1619
        # split, and the deferred file is counted like the safe one.
        ("0.100:0.100:0.100", {"total": 2, "non_zero": 2}),
        # A zero-delay entry from a bit-selected input port is the #2984
        # drop's, so it is gone before ``$sdf_annotate`` reads: not counted.
        ("0.000:0.000:0.000", {"total": 1, "non_zero": 1}),
    ],
)
def test_the_count_covers_what_the_annotate_calls_read(tmp_path, first, expected):
    """The count is of the files ``$sdf_annotate`` reads, after every drop."""
    _write(
        tmp_path / "dly.v",
        "`timescale 1ns/1ps\nmodule dly(input [1:0] a, output [1:0] y);\n"
        "  klt_inv u0(.a(a[0]), .y(y[0]));\n  klt_inv u1(.a(a[1]), .y(y[1]));\n"
        "endmodule\n"
        "module klt_inv(input a, output y);\n  specify (a => y) = 0; endspecify\n"
        "  assign y = ~a;\nendmodule\n",
    )
    _write(
        tmp_path / "route.sdf",
        '(DELAYFILE (SDFVERSION "3.0") (DIVIDER .) (TIMESCALE 1ns)\n'
        '  (CELL (CELLTYPE "dly") (INSTANCE)\n'
        "    (DELAY (ABSOLUTE\n"
        f"      (INTERCONNECT a[0] u0.a ({first}))\n"
        "      (INTERCONNECT a[1] u1.a (0.250:0.250:0.250))\n"
        "    ))))\n",
    )
    (tmp_path / "out").mkdir()
    sdf = {
        "file": str(tmp_path / "route.sdf"),
        "corner": "min",
        "entries": "interconnect",
    }
    prepared = pipeline.prepare_sdf_annotation(
        sdf,
        engine_version="13.0",
        sources=[str(tmp_path / "dly.v")],
        hdl_toplevel="dly",
        verilog_tb=None,
        parameters={},
        output_dir=str(tmp_path / "out"),
        pre_dropped_counts={},
        pre_dropped_arcs={},
    )
    assert len(prepared.sdf_paths) == 2
    assert sdf["annotate_paths"] == prepared.sdf_paths
    assert interconnect_delays(sdf["annotate_paths"]) == expected
