"""Issue #11383: ``entries: "interconnect"`` zeroes the cell models' own
``specify`` path delays in build-dir copies, and reports what it did.

With every ``IOPATH`` removed from the SDF, nothing overrides the placeholder
delays a cell library's Verilog models carry in their ``specify`` blocks.
sky130's placeholders are zero; the gf180mcu timing models give every arc
``(A1 => Z) = (1.0,1.0);``, so an interconnect-only run on that library
simulated a placeholder delay per cell arc while its report described a
net-delay-only annotation. These tests pin the text-level rewrite, the
build-dir copies, the disclosure of what could not be rewritten, and -- on
real Icarus through the Verilog-bench path, which needs no cocotb -- the
reporter's two-buffer case: an all-zero ``INTERCONNECT`` population over two
placeholder-delay buffers switches at the input's own time.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

from helpers.tool_probes import SKIP_NO_ICARUS as needs_icarus
from klayout_tools import functional_verification_sdf_model_delays as md
from klayout_tools import functional_verification_sdf_pipeline as pipeline
from klayout_tools.functional_verification import run_functional_verification

GF180_BUF = """\
`ifdef FUNCTIONAL
`else
`endif
// The gf180mcu_fd_sc_mcu7t5v0 timing models' shape: one placeholder per
// arc, no `timescale of the module's own.
module gf_buf (A, Z);
  input A;
  output Z;
  assign Z = A;
`ifdef FUNCTIONAL
`else
  specify
    (A => Z) = (1.0,1.0);
  endspecify
`endif
endmodule
"""

IHP_CELL = """\
`timescale 1ns/10ps
module sg_cell (X, A1, A2, B1);
  output X;
  input A1, A2, B1;
  specify
    if (B1 == 1'b0)
      (posedge A1 => (X : A1)) = (0.0,0.0);
    ifnone
      (negedge A1 => (X : A1)) = (0.0,0.0);
    if (A1 == 1'b1 && A2 == 1'b0)
      (posedge B1 => (X : B1)) = (0.0,0.0);
    $setuphold (posedge A1, posedge B1, 0.0, 0.0, notifier);
  endspecify
endmodule
"""


def _write(path: Path, text: str) -> Path:
    path.write_text(text, encoding="utf-8")
    return path


# -- the text-level rewrite ---------------------------------------------------


def test_rewrite_zeroes_every_placeholder_and_nothing_else():
    text = GF180_BUF
    rewrite = md.rewrite_model_path_delays(text)
    assert (rewrite.zeroed, rewrite.remains, rewrite.reason) == (1, False, None)
    assert rewrite.text == text.replace("(A => Z) = (1.0,1.0);", "(A => Z) = 0;")
    # The FUNCTIONAL guard, the assign and the directive lines are byte-identical.
    assert rewrite.text.count("`") == text.count("`")


def test_rewrite_leaves_a_model_whose_paths_are_already_zero_alone():
    for text in (
        IHP_CELL,
        "module rtl(input a, output y); assign y = a; endmodule",
        "",
    ):
        rewrite = md.rewrite_model_path_delays(text)
        assert rewrite == md._Rewrite(None, 0, False, None)


def test_rewrite_handles_conditional_ifnone_and_wide_paths():
    text = """\
module m;
  specify
    specparam t = 5.0;
    (A => B) = t_rise;
    if (S == 1'b1 && T !== 0) (C, D *> E) = (1:2:3, 4:5:6, 7:8:9);
    ifnone (negedge CLK +*> (Q-:D)) = 0.5;
    (posedge CLK +=> (Q+:D)) = 1;
    pulsestyle_onevent (A => B);
    $setuphold (posedge CLK, posedge D, 0.0, 0.0, notifier);
    (X => Y) = (0:0:0,0:0:0);
  endspecify
endmodule
"""
    rewrite = md.rewrite_model_path_delays(text)
    assert (rewrite.zeroed, rewrite.reason) == (4, None)
    assert rewrite.text is not None
    assert rewrite.text.splitlines()[2:7] == [
        "    specparam t = 5.0;",
        "    (A => B) = 0;",
        "    if (S == 1'b1 && T !== 0) (C, D *> E) = 0;",
        "    ifnone (negedge CLK +*> (Q-:D)) = 0;",
        "    (posedge CLK +=> (Q+:D)) = 0;",
    ]
    for untouched in (
        "pulsestyle_onevent (A => B);",
        "$setuphold (posedge CLK, posedge D, 0.0, 0.0, notifier);",
        "(X => Y) = (0:0:0,0:0:0);",
    ):
        assert untouched in rewrite.text


@pytest.mark.parametrize(
    ("block", "reason"),
    [
        (
            "case (S) (A => B) : 1.0; default : 2.0; endcase",
            "case-form state-dependent path",
        ),
        (
            "(A => B) =\n`ifdef X\n (1.0,1.0);\n`else\n (2.0,2.0);\n`endif",
            "preprocessor conditional inside a path delay",
        ),
        ("(A => B);", "module path with no delay assignment"),
    ],
)
def test_rewrite_discloses_what_it_cannot_read_whole(block, reason):
    """All-or-nothing per file: one unreadable statement leaves every
    placeholder in the file in force and says why."""
    text = (
        "module m;\n  specify\n    (C => D) = (3.0,3.0);\n"
        f"    {block}\n  endspecify\nendmodule\n"
    )
    rewrite = md.rewrite_model_path_delays(text)
    assert rewrite == md._Rewrite(None, 0, True, reason)


def test_rewrite_ignores_comments_and_two_specify_blocks():
    text = """\
module m;
  specify /* (A => B) = (9,9); */ (A => B) = (1.0,1.0); // (C => D) = (8,8);
  endspecify
  specify
    (C => D) = (2.0,2.0);
  endspecify
endmodule
"""
    rewrite = md.rewrite_model_path_delays(text)
    assert rewrite.zeroed == 2
    assert rewrite.text is not None
    assert rewrite.text.splitlines()[1].endswith("// (C => D) = (8,8);")
    assert "/* (A => B) = (9,9); */" in rewrite.text
    assert rewrite.text.splitlines()[4] == "    (C => D) = 0;"


# -- build-dir copies and the report ------------------------------------------


def test_zero_model_path_delays_swaps_in_copies_and_reports(tmp_path):
    model = _write(tmp_path / "gf_buf.v", GF180_BUF)
    rtl = _write(tmp_path / "top.v", "module top(input a, output y); endmodule\n")
    original = model.read_bytes()

    sources, report = md.zero_model_path_delays(
        [str(model), str(rtl)], str(tmp_path / "out"), []
    )

    copy = tmp_path / "out" / "klt_sdf_zeroed_model_delays" / "0" / "gf_buf.v"
    assert sources == [str(copy), str(rtl)]
    assert "(A => Z) = 0;" in copy.read_text(encoding="utf-8")
    assert model.read_bytes() == original
    assert report == {"zeroed_path_delays": 1, "zeroed_sources": 1, "remaining": []}
    assert not (tmp_path / "out" / "klt_sdf_zeroed_model_delays" / "1").exists()


def test_zero_model_path_delays_keeps_an_unreadable_or_unwritable_source(tmp_path):
    unwritable = _write(
        tmp_path / "case_cell.v",
        "module c; specify case (S) (A => B) : 1.0; endcase endspecify endmodule\n",
    )
    missing = tmp_path / "missing.v"
    zero = _write(
        tmp_path / "zero.v",
        "module z; specify (A => B) = (0:0:0,0:0:0); endspecify endmodule\n",
    )

    sources, report = md.zero_model_path_delays(
        [str(missing), str(unwritable), str(zero)], str(tmp_path / "out"), []
    )

    assert sources == [str(missing), str(unwritable), str(zero)]
    assert report["zeroed_sources"] == 0
    assert report["remaining"] == [
        {
            "path": str(unwritable),
            "name": "case_cell.v",
            "reason": "case-form state-dependent path",
        }
    ]


def test_zero_model_path_delays_discloses_a_model_reached_through_include(tmp_path):
    """The pass rewrites ``request.sources`` entries only. A model an entry
    includes through an ``-I`` directory compiles from its own file, so its
    non-zero placeholders stay in force and are listed."""
    models = tmp_path / "models"
    models.mkdir()
    _write(models / "gf_buf.v", GF180_BUF)
    _write(models / "zero.v", "module z; specify (A => B) = 0; endspecify endmodule\n")
    wrapper = _write(
        tmp_path / "wrapper.v",
        '`include "gf_buf.v"\n`include "zero.v"\n`include "no_such.v"\n'
        '`include "wrapper.v"\n'
        "module top(input a, output y);\n  gf_buf b(.A(a), .Z(y));\nendmodule\n",
    )

    sources, report = md.zero_model_path_delays(
        [str(wrapper)], str(tmp_path / "out"), [str(models)]
    )

    assert sources == [str(wrapper)]
    assert (report["zeroed_path_delays"], report["zeroed_sources"]) == (0, 0)
    assert report["remaining"] == [
        {
            "path": str(models / "gf_buf.v"),
            "name": "gf_buf.v",
            "reason": "reached through `include`",
        }
    ]
    # Without the include directory the include resolves to nothing: not found.
    _, blind = md.zero_model_path_delays([str(wrapper)], str(tmp_path / "out2"), [])
    assert blind["remaining"] == []


# -- the pipeline and the JSON -------------------------------------------------


def _stage(tmp_path: Path) -> Path:
    _write(
        tmp_path / "two_buf.v",
        "`timescale 1ns/1ps\n"
        "module two_buf(input a, output y);\n"
        "  gf_buf b0(.A(a), .Z(n1));\n"
        "  gf_buf b1(.A(n1), .Z(y));\n"
        "endmodule\n",
    )
    _write(tmp_path / "gf_buf.v", "`timescale 1ns/1ps\n" + GF180_BUF)
    _write(
        tmp_path / "tb.v",
        "`timescale 1ns/1ps\n"
        "module tb;\n"
        "  reg a = 0;\n"
        "  wire y;\n"
        "  realtime t_a, t_y;\n"
        "  integer errors = 0;\n"
        "  two_buf dut(.a(a), .y(y));\n"
        "  always @(a) t_a = $realtime;\n"
        "  always @(y) t_y = $realtime;\n"
        "  initial begin\n"
        "    #5 a = 1;\n"
        "    #50;\n"
        "    if (y !== 1'b1) begin\n"
        '      $display("FAIL: y=%b 50 ns after the input rose", y);\n'
        "      errors = errors + 1;\n"
        "    end else if (t_y != t_a) begin\n"
        '      $display("FAIL: y moved at %0.3f, the input at %0.3f", t_y, t_a);\n'
        "      errors = errors + 1;\n"
        "    end\n"
        '    if (errors == 0) $display("PASS");\n'
        "    $finish;\n"
        "  end\n"
        "endmodule\n",
    )
    _write(
        tmp_path / "route.sdf",
        """\
(DELAYFILE
  (SDFVERSION "3.0")
  (DESIGN "two_buf")
  (DIVIDER .)
  (TIMESCALE 1ns)
  (CELL
    (CELLTYPE "gf_buf")
    (INSTANCE b0)
    (DELAY (ABSOLUTE (IOPATH A Z (0.050:0.050:0.050) (0.050:0.050:0.050))))
    (TIMINGCHECK (SETUP (posedge A) (posedge Z) (0.1:0.1:0.1)))
  )
  (CELL
    (CELLTYPE "gf_buf")
    (INSTANCE b1)
    (DELAY (ABSOLUTE (IOPATH A Z (0.050:0.050:0.050) (0.050:0.050:0.050))))
  )
  (CELL
    (CELLTYPE "two_buf")
    (INSTANCE)
    (DELAY (ABSOLUTE
      (INTERCONNECT b0.Z b1.A (0.000:0.000:0.000))
    ))
  )
)
""",
    )
    return _write_request(tmp_path, {"file": "route.sdf", "entries": "interconnect"})


def _write_request(
    tmp_path: Path, sdf: dict | None, name: str = "request.json"
) -> Path:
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
    if sdf is not None:
        request["options"] = {"sdf": sdf}
        # The `$sdf_annotate` scope; only valid together with options.sdf.
        request["testbench"]["dut_instance"] = "tb.dut"
    path = tmp_path / name
    path.write_text(json.dumps(request), encoding="utf-8")
    return path


def _prepare(tmp_path: Path, entries: str):
    (tmp_path / "out").mkdir(exist_ok=True)
    sdf = {"file": str(tmp_path / "route.sdf"), "corner": "typ", "entries": entries}
    sources = [str(tmp_path / name) for name in ("gf_buf.v", "two_buf.v", "tb.v")]
    prepared = pipeline.prepare_sdf_annotation(
        sdf,
        engine_version="13.0",
        sources=sources,
        hdl_toplevel="two_buf",
        verilog_tb={"verilog_top": "tb", "dut_instance": "tb.dut"},
        parameters={},
        output_dir=str(tmp_path / "out"),
        pre_dropped_counts={},
        pre_dropped_arcs={},
        include_dirs=[],
    )
    return sdf, prepared


def test_pipeline_interconnect_mode_zeroes_models_and_counts_the_annotated(tmp_path):
    _stage(tmp_path)
    original = (tmp_path / "gf_buf.v").read_bytes()

    sdf, prepared = _prepare(tmp_path, "interconnect")

    assert prepared.sources[0].endswith(
        str(Path("out") / "klt_sdf_zeroed_model_delays" / "0" / "gf_buf.v")
    )
    assert prepared.sources[1:3] == [
        str(tmp_path / name) for name in ("two_buf.v", "tb.v")
    ]
    assert (tmp_path / "gf_buf.v").read_bytes() == original
    assert sdf["model_delays"] == {
        "zeroed_path_delays": 1,
        "zeroed_sources": 1,
        "remaining": [],
    }
    # Counted over what `$sdf_annotate` reads: one net entry, carrying no delay.
    assert sdf["interconnect_delays"] == {"total": 1, "non_zero": 0}


def test_pipeline_all_mode_and_no_sdf_leave_the_models_alone(tmp_path):
    _stage(tmp_path)
    for entries in ("all",):
        sdf, prepared = _prepare(tmp_path, entries)
        assert prepared.sources[:3] == [
            str(tmp_path / name) for name in ("gf_buf.v", "two_buf.v", "tb.v")
        ]
        assert "model_delays" not in sdf
        assert sdf["interconnect_delays"] == {"total": 1, "non_zero": 0}
    assert not (tmp_path / "out" / "klt_sdf_zeroed_model_delays").exists()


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
def test_pipeline_counts_what_the_annotate_calls_read(tmp_path, first, expected):
    """The count is of the files ``$sdf_annotate`` reads, after every drop."""
    (tmp_path / "dly.v").write_text(
        "`timescale 1ns/1ps\nmodule dly(input [1:0] a, output [1:0] y);\n"
        "  klt_inv u0(.a(a[0]), .y(y[0]));\n  klt_inv u1(.a(a[1]), .y(y[1]));\n"
        "endmodule\n"
        "module klt_inv(input a, output y);\n  specify (a => y) = 0; endspecify\n"
        "  assign y = ~a;\nendmodule\n",
        encoding="utf-8",
    )
    (tmp_path / "route.sdf").write_text(
        '(DELAYFILE (SDFVERSION "3.0") (DIVIDER .) (TIMESCALE 1ns)\n'
        '  (CELL (CELLTYPE "dly") (INSTANCE)\n'
        "    (DELAY (ABSOLUTE\n"
        f"      (INTERCONNECT a[0] u0.a ({first}))\n"
        "      (INTERCONNECT a[1] u1.a (0.250:0.250:0.250))\n"
        "    ))))\n",
        encoding="utf-8",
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
        include_dirs=[],
    )
    assert len(prepared.sdf_paths) == 2
    assert sdf["interconnect_delays"] == expected
    assert prepared.build_args[-2:] == ["-T", "min"]


# -- real Icarus ---------------------------------------------------------------


@needs_icarus
def test_integration_interconnect_mode_switches_at_the_inputs_time(tmp_path):
    """The reporter's two-buffer case: with every ``IOPATH`` dropped and an
    all-zero ``INTERCONNECT``, the output follows the input at its own time
    because the placeholders were zeroed in a build-dir copy, and the JSON
    says so: what was zeroed, that nothing remains, and ``0 of 1`` net delays
    carried a delay. The caller's model file is untouched."""
    request = _stage(tmp_path)
    original = (tmp_path / "gf_buf.v").read_bytes()

    report = run_functional_verification(str(request))

    assert report["status"] == "pass", report["tests"]
    sdf = report["environment"]["sdf"]
    assert sdf["entries"] == "interconnect"
    assert sdf["interconnect_delays"] == {"total": 1, "non_zero": 0}
    assert sdf["model_path_delays"] == {
        "zeroed_path_delays": 1,
        "zeroed_sources": 1,
        "remaining": [],
    }
    assert sdf["dropped"]["iopath_interconnect_only"]["count"] == 2
    assert "model_path_delays" in sdf["dropped"]["iopath_interconnect_only"]["reason"]
    copy = (
        tmp_path
        / ".klt"
        / "functional-verification"
        / "klt_sdf_zeroed_model_delays"
        / "0"
        / "gf_buf.v"
    )
    assert "(A => Z) = 0;" in copy.read_text(encoding="utf-8")
    assert (tmp_path / "gf_buf.v").read_bytes() == original


@needs_icarus
def test_integration_interconnect_mode_discloses_a_model_it_cannot_rewrite(tmp_path):
    """A ``specify`` block the pass cannot read whole keeps its placeholders,
    the bench sees them, and ``remaining`` names the file with its envelope
    and the reason -- the "unannotated model path delays remain in force"
    case, machine-readable."""
    request = _stage(tmp_path)
    model_text = (
        "`timescale 1ns/1ps\n"
        "module gf_buf (A, Z);\n  input A;\n  output Z;\n  assign Z = A;\n"
        "  specify\n    (A => Z) =\n`ifdef CORNER_A\n      (1.0,1.0);\n"
        "`else\n      (2.0,2.0);\n`endif\n"
        "  endspecify\n"
        "endmodule\n"
    )
    (tmp_path / "gf_buf.v").write_text(model_text, encoding="utf-8")

    report = run_functional_verification(str(request))

    assert report["status"] == "fail"
    assert _transcript(report).count("FAIL: y moved at 9.000, the input at 5.000") == 1
    model = report["environment"]["sdf"]["model_path_delays"]
    assert (model["zeroed_path_delays"], model["zeroed_sources"]) == (0, 0)
    assert model["remaining"] == [
        {
            "path": None,
            "scope": "external",
            "sha256": "sha256:"
            + hashlib.sha256((tmp_path / "gf_buf.v").read_bytes()).hexdigest(),
            "name": "gf_buf.v",
            "reason": "preprocessor conditional inside a path delay",
        }
    ]


@needs_icarus
def test_integration_interconnect_mode_without_the_zeroing_keeps_the_placeholder(
    tmp_path, monkeypatch
):
    """The control for the two tests above: the same bench, SDF and request
    with the pass neutralised fails on the placeholder -- so the pass, not
    the SDF or the bench, is what moved the output to the input's time."""
    request = _stage(tmp_path)
    monkeypatch.setattr(
        pipeline,
        "zero_model_path_delays",
        lambda sources, output_dir, include_dirs: (
            sources,
            {"zeroed_path_delays": 0, "zeroed_sources": 0, "remaining": []},
        ),
    )

    report = run_functional_verification(str(request))

    assert report["status"] == "fail"
    assert _transcript(report).count("FAIL: y moved at 7.000, the input at 5.000") == 1


@needs_icarus
def test_integration_all_mode_and_no_sdf_simulate_as_before(tmp_path):
    """Criterion 3: ``entries: "all"`` and a run without SDF compile the
    caller's own model, write no copy and carry no ``model_path_delays``.
    Under the full SDF its two 50 ps arcs override the placeholders and move
    the output 100 ps; without SDF the build has no ``-gspecify`` and Icarus
    omits every specify block, so the output follows the input exactly, as
    before."""
    _stage(tmp_path)
    all_mode = _write_request(tmp_path, {"file": "route.sdf"}, "request-all.json")
    plain = _write_request(tmp_path, None, "request-plain.json")

    plain_report = run_functional_verification(str(plain))
    assert plain_report["status"] == "pass"
    assert plain_report["environment"]["sdf"] is None
    all_report = run_functional_verification(str(all_mode))
    assert all_report["status"] == "fail"
    assert (
        _transcript(all_report).count("FAIL: y moved at 5.100, the input at 5.000") == 1
    )
    assert "model_path_delays" not in all_report["environment"]["sdf"]
    assert all_report["environment"]["sdf"]["interconnect_delays"] == {
        "total": 1,
        "non_zero": 0,
    }
    assert not (
        tmp_path / ".klt" / "functional-verification" / "klt_sdf_zeroed_model_delays"
    ).exists()


def _transcript(report) -> str:
    """The simulator console: klt derives the verdict from the markers and
    reports only the marker line, so the bench's own message is read here."""
    return Path(report.local_paths["test_log"]).read_text(encoding="utf-8")
