"""Issue #11383: what ``entries: "interconnect"`` leaves in force, and what
it reports about it.

With every ``IOPATH`` removed from the SDF, nothing overrides the placeholder
delays a cell library's Verilog models carry in their ``specify`` blocks (the
gf180mcu timing models give every arc ``(A1 => Z) = (1.0,1.0);``). ``klt``
discloses that rather than turning ``specify`` off, which ``iverilog`` can
only do for the whole compile, testbench included. These tests run the
reporter's two-buffer case on real Icarus through the Verilog-bench path,
which needs no cocotb.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

from helpers.tool_probes import SKIP_NO_ICARUS as needs_icarus
from klayout_tools import functional_verification as fv
from klayout_tools import functional_verification_sdf_pipeline as pipeline
from klayout_tools.functional_verification_base import (
    SDF_BUILD_ARGS,
    model_path_delays_in_force,
)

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


def _net_only_sdf(path: Path) -> str:
    """Keep the top cell and its interconnect, omitting both buffer cells."""
    text = path.read_text(encoding="utf-8")
    start = text.index('  (CELL (CELLTYPE "gf_buf")')
    end = text.index('  (CELL (CELLTYPE "two_buf")')
    return text[:start] + text[end:]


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


@pytest.mark.parametrize(
    ("entries", "build_args", "expected"),
    [
        ("all", [], None),
        ("all", ["-gno-specify"], None),
        ("interconnect", [], True),
        ("interconnect", ["-gno-specify"], False),
        ("interconnect", ["-g", "no-specify"], False),
        ("interconnect", ["-gno-specify", "-gspecify"], True),
        ("interconnect", ["-Ipdk-g", "-gno-specify"], False),
        ("interconnect", ["-I", "-gno-specify"], True),
        ("interconnect", ["-I", "-g", "no-specify"], True),
        ("interconnect", ["-gno-specify", "-I", "-gspecify"], False),
    ],
)
def test_the_last_specify_flag_decides_the_disclosure(entries, build_args, expected):
    args = [*SDF_BUILD_ARGS, *build_args]
    assert model_path_delays_in_force({"entries": entries}, args) is expected


@needs_icarus
@pytest.mark.parametrize(
    ("args", "enabled"),
    [
        (["-Ipdk-g", "-gno-specify"], False),
        (["-I", "-gno-specify"], True),
    ],
)
def test_integration_include_operands_preserve_specify_selection(
    tmp_path, args, enabled
):
    _stage(tmp_path)
    report = fv.run_functional_verification(
        _write_request(tmp_path, "interconnect", build_args=args)
    )
    assert report["environment"]["sdf"]["model_path_delays_in_force"] is enabled
    assert report["status"] == ("fail" if enabled else "pass"), _transcript(report)
    if enabled:
        assert "y moved at 7.000, the input at 5.000" in _transcript(report)


@needs_icarus
def test_integration_interconnect_mode_discloses_the_placeholders(tmp_path):
    """The reporter's case: the two placeholder arcs still apply, and the
    report says so."""
    _stage(tmp_path)

    report = fv.run_functional_verification(_write_request(tmp_path, "interconnect"))

    assert report["status"] == "fail"
    assert _transcript(report).count("FAIL: y moved at 7.000, the input at 5.000") == 1
    sdf = report["environment"]["sdf"]
    assert sdf["model_path_delays_in_force"] is True
    assert sdf["interconnect_delays"] == {
        "total": 1,
        "non_zero": 0,
        "unclassified": 0,
    }
    reason = sdf["dropped"]["iopath_interconnect_only"]["reason"]
    assert "model_path_delays_in_force" in reason


@needs_icarus
@pytest.mark.parametrize(
    "model",
    [
        _model(),
        # The sky130 flip-flop shape: logic reads a net only the timing
        # check's delayed-signal argument drives.
        _model(
            body="wire A_delayed;\n  reg notifier;\n  assign Z = A_delayed;",
            specify=f"{_ARC}\n    $setuphold(posedge A, posedge Z, 0.0, 0.0,"
            " notifier, , , A_delayed);",
        ),
    ],
    ids=["buffer", "delayed_timing_check_signal"],
)
def test_integration_a_caller_can_turn_the_placeholders_off(tmp_path, model):
    _stage(tmp_path, model)

    report = fv.run_functional_verification(
        _write_request(tmp_path, "interconnect", build_args=["-gno-specify"])
    )

    assert report["status"] == "pass", _transcript(report)
    assert report["environment"]["sdf"]["model_path_delays_in_force"] is False


@needs_icarus
@pytest.mark.parametrize("entries", [None, "all", "interconnect"])
def test_integration_timing_outside_the_annotation_scope_is_kept(tmp_path, entries):
    """A testbench buffer with its own 3 ns path, beside the annotated DUT:
    no mode turns it off."""
    _stage(tmp_path)
    _write(
        tmp_path / "tb.v",
        "`timescale 1ns/1ps\n"
        "module clk_buf(input a, output z);\n  assign z = a;\n"
        "  specify (a => z) = (3,3); endspecify\nendmodule\n"
        "module tb;\n  reg a = 0;\n  wire y, clk;\n"
        "  two_buf dut(.a(a), .y(y));\n  clk_buf clk_path(.a(a), .z(clk));\n"
        "  initial begin\n    #5 a = 1;\n    #1;\n"
        '    if (clk !== 1\'b0) $display("FAIL: clk=%b at 6 ns", clk);\n'
        '    else $display("PASS");\n    $finish;\n  end\nendmodule\n',
    )

    report = fv.run_functional_verification(_write_request(tmp_path, entries))

    # Without options.sdf the build has no -gspecify, so there is no 3 ns path.
    expected = "fail" if entries is None else "pass"
    assert report["status"] == expected, _transcript(report)


@needs_icarus
def test_integration_replacement_after_filtering_cannot_insert_cell_delays(
    tmp_path, monkeypatch
):
    _stage(tmp_path)
    sdf = tmp_path / "route.sdf"
    replacement = tmp_path / "full.sdf"
    sdf.rename(replacement)
    net_only = _net_only_sdf(replacement)
    _write(sdf, net_only)
    write_shim = pipeline._write_annotation_shim

    def replace_before_shim(*args, **kwargs):
        replacement.replace(sdf)
        return write_shim(*args, **kwargs)

    monkeypatch.setattr(pipeline, "_write_annotation_shim", replace_before_shim)
    report = fv.run_functional_verification(_write_request(tmp_path, "interconnect"))

    assert "IOPATH" in sdf.read_text()
    assert (
        tmp_path / ".klt/functional-verification/klt_sdf_snapshot.sdf"
    ).read_text() == net_only
    assert "y moved at 7.000, the input at 5.000" in _transcript(report)
    receipt = report["environment"]["sdf"]
    assert receipt["dropped"] == {}
    assert receipt["partial"] is False
    digest = hashlib.sha256(net_only.encode()).hexdigest()
    assert report["provenance"]["sdf_sha256"] == digest
    assert receipt["file"]["sha256"] == f"sha256:{digest}"


@needs_icarus
@pytest.mark.parametrize("endpoints", ["b0 . Z b1 . A", "b0 /* pin */ . Z b1.A"])
def test_integration_all_mode_with_only_net_delays(tmp_path, endpoints):
    _stage(tmp_path)
    sdf = tmp_path / "route.sdf"
    net_only = _net_only_sdf(sdf)
    _write(
        sdf, net_only.replace("b0.Z b1.A (0.000:0.000:0.000)", f"{endpoints} (4:4:4)")
    )
    report = fv.run_functional_verification(
        _write_request(tmp_path, "all", build_args=["-gno-specify"])
    )
    assert "y moved at 9.000, the input at 5.000" in _transcript(report)
    receipt = report["environment"]["sdf"]
    assert receipt["model_path_delays_in_force"] is None
    assert receipt["interconnect_delays"] == {
        "total": 1,
        "non_zero": 1,
        "unclassified": 0,
    }


@needs_icarus
def test_integration_the_count_is_of_the_bytes_that_were_annotated(tmp_path):
    """A 4 ns net written with separated signs. The bench empties the
    request's SDF once the output has moved; the receipt still describes what
    was annotated."""
    _stage(tmp_path)
    sdf = tmp_path / "route.sdf"
    original = sdf.read_text(encoding="utf-8").replace(
        "(0.000:0.000:0.000)", "(+ 4 : + 4 : + 4)"
    )
    _write(sdf, original)
    change = f'begin f = $fopen("{sdf}", "w"); $fclose(f); end'
    bench = (tmp_path / "tb.v").read_text(encoding="utf-8")
    bench = bench.replace("t_y != t_a", "t_y - t_a != 4.0")
    bench = bench.replace("    $finish;", f"    {change}\n    $finish;")
    _write(
        tmp_path / "tb.v",
        bench.replace("realtime t_a, t_y;", "realtime t_a, t_y;\n  integer f;"),
    )

    report = fv.run_functional_verification(
        _write_request(tmp_path, "interconnect", build_args=["-gno-specify"])
    )

    assert report["status"] == "pass", _transcript(report)
    assert sdf.read_text(encoding="utf-8") == ""
    digest = hashlib.sha256(original.encode()).hexdigest()
    assert report["provenance"]["sdf_sha256"] == digest
    assert report["environment"]["sdf"]["file"]["sha256"] == f"sha256:{digest}"
    assert report["environment"]["sdf"]["interconnect_delays"] == {
        "total": 1,
        "non_zero": 1,
        "unclassified": 0,
    }


def test_missing_input_at_capture_refuses_annotation(tmp_path, monkeypatch):
    _stage(tmp_path)
    capture = pipeline._capture_sdf

    def remove_before_capture(sdf, output_dir):
        Path(sdf["file"]).unlink()
        return capture(sdf, output_dir)

    monkeypatch.setattr(pipeline, "_capture_sdf", remove_before_capture)
    with pytest.raises(fv.FunctionalVerificationError, match="Cannot capture SDF"):
        fv.run_functional_verification(_write_request(tmp_path, "interconnect"))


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
    assert full["environment"]["sdf"]["model_path_delays_in_force"] is None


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
        user_build_args=[],
        output_dir=str(tmp_path / "out"),
        pre_dropped_counts={},
        pre_dropped_arcs={},
    )
    assert len(prepared.sdf_paths) == 2
    assert sdf["annotate_paths"] == prepared.sdf_paths
    assert sdf["interconnect_delays"] == {**expected, "unclassified": 0}
