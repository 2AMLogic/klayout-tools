"""Issue #12559: the slow ``$sdf_annotate`` warning, through the command.

``klt functional-verification --format json`` runs here over a flat chain with
a stand-in for the cocotb runner, so nothing is simulated: the line has to be
on stderr when the build starts, standard output has to stay one JSON
document, and a small netlist has to print nothing. The estimate itself is
tested in ``test_functional_verification_sdf_annotation_cost.py``.

The second half pins why an all-zero ``INTERCONNECT`` entry is still
annotated, although removing such entries would halve the annotation work.
The three ``needs_icarus`` tests run ``iverilog``/``vvp`` on a few gates and
are skipped where they are not installed.
"""

from __future__ import annotations

import json
import re
import subprocess
from pathlib import Path

import pytest

from helpers.sdf_annotate_chain import (
    CELLS,
    WARNING,
    chain,
    chain_comparisons,
    chain_sdf,
    run_command,
    sdf_file,
    slash_chain,
)
from helpers.tool_probes import SKIP_NO_ICARUS as needs_icarus
from klayout_tools import functional_verification_sdf_annotation_cost as annotation_cost
from klayout_tools.cli import main

REPO_ROOT = Path(__file__).resolve().parents[1]
_GUIDE = REPO_ROOT / "docs" / "cli" / "functional-verification.md"

# -- the warning, with no simulator -------------------------------------------


def test_large_flat_netlist_is_announced_before_the_build(
    tmp_path, monkeypatch, capsys
):
    """32,000 cells in one scope pass the bound. The line is on stderr when
    the build starts, so a caller that stops the run during annotation has
    read it, and it is not held back for the report as a ``--format json``
    warning otherwise is. Standard output is still one JSON document."""
    exit_code, runner, final = run_command(
        tmp_path, monkeypatch, capsys, chain(32_000), chain_sdf(32_000)
    )

    assert runner.at_build is not None
    out_at_build, err_at_build = runner.at_build
    assert out_at_build == ""
    assert err_at_build.startswith(WARNING)
    assert err_at_build.count("\n") == 1
    assert "the 31999 INTERCONNECT entries" in err_at_build
    assert "about 1.0e+09 instance-name comparisons" in err_at_build
    assert "an estimated 51 s to 4 min of $sdf_annotate" in err_at_build
    assert err_at_build.strip() in _GUIDE.read_text(encoding="utf-8")

    assert exit_code == 0
    assert WARNING not in final.err
    report = json.loads(final.out)
    assert report["status"] == "pass"
    assert report["environment"]["sdf"]["interconnect_delays"]["total"] == 31_999


@pytest.mark.parametrize(
    ("written", "respelled"),
    [
        ("(INTERCONNECT", "( INTERCONNECT"),
        ("(INTERCONNECT", "(interconnect"),
        ("    (INTERCONNECT", "    // (INTERCONNECT a y (1))\n    (INTERCONNECT"),
    ],
    ids=["space", "lower-case", "commented-out-entries"],
)
def test_line_is_the_same_for_every_spelling_of_the_sdf(
    tmp_path, monkeypatch, capsys, written, respelled
):
    """The line counts the entries the report counts, however they are written."""
    bound = chain_comparisons(50) - 1
    monkeypatch.setattr(annotation_cost, "SLOW_ANNOTATION_COMPARISONS", bound)
    sdf = chain_sdf(50).replace(written, respelled)
    exit_code, runner, final = run_command(
        tmp_path, monkeypatch, capsys, chain(50), sdf
    )

    assert exit_code == 0, final.err
    assert runner.at_build is not None
    assert runner.at_build[1].startswith(WARNING)
    assert "the 49 INTERCONNECT entries" in runner.at_build[1]
    report = json.loads(final.out)
    assert report["environment"]["sdf"]["interconnect_delays"]["total"] == 49


#: The chain and its SDF with a design named ``top$0``.
_DOLLAR = (chain(30, name="top$0"), chain_sdf(30).replace('"top"', '"top$0"'))
_OTHER = "module {} (a);\n input a;\nendmodule\n"
_WRAPPER = "module tb (input a, output y);\n top dut (.a(a), .y(y));\nendmodule\n"


@pytest.mark.parametrize(
    ("netlist", "sdf", "options"),
    [
        pytest.param(*slash_chain(30), {}, id="slash-divider"),
        pytest.param(*slash_chain(30, "(DIVIDER/)"), {}, id="compact-slash-divider"),
        pytest.param(
            *_DOLLAR,
            {"hdl_toplevel": "top$0"},
            id="dollar-in-the-module-name",
        ),
        pytest.param(
            chain(30, modules=_OTHER.format("top$0")),
            chain_sdf(30),
            {},
            id="after-a-longer-name",
        ),
        pytest.param(
            _OTHER.format("tb$0") + _WRAPPER + chain(30),
            chain_sdf(30),
            {"hdl_toplevel": "tb", "sdf_options": {"scope": "dut"}},
            id="scope-of-a-bench-after-a-longer-name",
        ),
    ],
)
def test_line_does_not_depend_on_the_divider_or_the_module_names(
    tmp_path, monkeypatch, capsys, netlist, sdf, options
):
    """One chain of 30 buffers, 907 comparisons however it is written."""
    assert chain_comparisons(30) == 907
    monkeypatch.setattr(annotation_cost, "SLOW_ANNOTATION_COMPARISONS", 906)
    exit_code, runner, final = run_command(
        tmp_path, monkeypatch, capsys, netlist, sdf, **options
    )

    assert exit_code == 0, final.err
    assert runner.at_build is not None
    assert runner.at_build[1].startswith(WARNING)
    assert "the 29 INTERCONNECT entries" in runner.at_build[1]


def test_small_netlist_is_not_announced(tmp_path, monkeypatch, capsys):
    exit_code, runner, final = run_command(
        tmp_path, monkeypatch, capsys, chain(50), chain_sdf(50)
    )

    assert exit_code == 0
    assert runner.at_build == ("", "")
    assert final.err == ""
    assert json.loads(final.out)["status"] == "pass"


def test_failed_run_leaves_the_line_ahead_of_the_error_envelope(
    tmp_path, monkeypatch, capsys
):
    """The one stderr line a ``--format json`` error envelope can follow: read
    the envelope as the trailing object, as docs/json-contract.md says."""
    monkeypatch.setattr(annotation_cost, "SLOW_ANNOTATION_COMPARISONS", 0)
    exit_code, runner, final = run_command(
        tmp_path,
        monkeypatch,
        capsys,
        chain(50),
        chain_sdf(50),
        extra_test_log="SDF ERROR: flat.sdf:9: Could not find intermodpath!\n",
    )

    assert exit_code == 1
    assert runner.at_build is not None
    assert final.out == ""
    # The capture was read once at the build: this is all of stderr, in order.
    stderr = runner.at_build[1] + final.err
    assert stderr.startswith(WARNING)
    assert stderr.count(WARNING) == 1
    envelope = json.loads(stderr[stderr.rindex("\n{") + 1 :])
    assert envelope["error"]["command"] == "functional-verification"
    assert "did not fully apply" in envelope["error"]["message"]


_CHAIN_BENCH = """\
`timescale 1ns/1ps
module tb;
  reg a = 0;
  wire y;
  top dut (.a(a), .y(y));
  initial begin
    #5 a = 1;
    #0.028 if (y === 1'b1) $display("FAIL: early");
    #0.002 if (y === 1'b1) $display("PASS"); else $display("FAIL y=%b", y);
    $finish;
  end
endmodule
"""


@needs_icarus
@pytest.mark.parametrize(
    ("top", "netlist", "sdf"),
    [
        pytest.param("top", chain(30), chain_sdf(30), id="as-routed"),
        pytest.param("top", *slash_chain(30, "(DIVIDER/)"), id="compact-divider"),
        pytest.param("top$0", *_DOLLAR, id="dollar"),
    ],
)
def test_verilog_bench_run_prints_the_same_line(
    tmp_path, monkeypatch, capsys, top, netlist, sdf
):
    """Both kinds of bench prepare the SDF in one place. Here the bench is
    Verilog and the DUT one level down; the count is the DUT's own. Icarus
    annotates every spelling: ``y`` changes 29 net delays of 1 ps after ``a``."""
    monkeypatch.setattr(annotation_cost, "SLOW_ANNOTATION_COMPARISONS", 0)
    for name, text in (
        ("flat.v", netlist),
        ("cells.v", CELLS),
        ("tb.v", _CHAIN_BENCH.replace("  top dut", f"  {top} dut")),
        ("flat.sdf", sdf),
    ):
        (tmp_path / name).write_text(text, encoding="utf-8")
    request = {
        "engine": "icarus",
        "sources": ["cells.v", "flat.v", "tb.v"],
        "hdl_toplevel": top,
        "testbench": {
            "verilog_top": "tb",
            "pass_marker": "PASS",
            "fail_marker": "FAIL",
            "dut_instance": "tb.dut",
        },
        "options": {"sdf": {"file": "flat.sdf", "corner": "typ"}},
    }
    (tmp_path / "request.json").write_text(json.dumps(request), encoding="utf-8")

    exit_code = main(
        ["functional-verification", str(tmp_path / "request.json"), "--format", "json"]
    )

    captured = capsys.readouterr()
    assert exit_code == 0, captured.err
    assert json.loads(captured.out)["status"] == "pass"
    assert captured.err.startswith(WARNING)
    assert "the 29 INTERCONNECT entries" in captured.err
    assert (
        f"about {chain_comparisons(30):.1e} instance-name comparisons" in captured.err
    )


# -- an all-zero entry is still annotated -------------------------------------

_RACE_CELLS = """\
`timescale 1ns/1ps
primitive udp_dff (q, d, c); output q; reg q; input d, c;
 table 0 (01) : ? : 0; 1 (01) : ? : 1; ? (1?) : ? : -; ? (?0) : ? : -;
  (??) ? : ? : -; endtable
endprimitive
module bufc (output Y, input A);
  buf (Y, A);
  specify (A => Y) = (0.0, 0.0); endspecify
endmodule
module dff (output Q, input D, input CK);
  udp_dff (Q, D, CK);
  specify (CK => Q) = (0.0, 0.0); endspecify
endmodule
"""

#: Two flops clocked through unequal buffer chains: ``f2`` samples ``f1``'s
#: output on the same edge that changes it.
_RACE_TOP = """\
module top (ck, d, q);
 input ck;
 input d;
 output q;
 wire c1;
 wire c2a;
 wire c2;
 wire q1;
 bufc b1 (.A(ck), .Y(c1));
 bufc b2 (.A(ck), .Y(c2a));
 bufc b4 (.A(c2a), .Y(c2));
 dff f1 (.Q(q1), .D(d), .CK(c1));
 dff f2 (.Q(q), .D(q1), .CK(c2));
endmodule
"""

_RACE_CLOCK_ARCS = "".join(
    f"    (INTERCONNECT {arc} (0.000:0.000:0.001) (0.000:0.000:0.001))\n"
    for arc in ("b1.Y f1.CK", "b2.Y b4.A", "b4.Y f2.CK")
)
#: Zero at every corner, and in none of the four zero-delay drop classes: the
#: net is scalar, internal and drives a flop.
_RACE_DATA_ARC = (
    "    (INTERCONNECT f1.Q f2.D (0.000:0.000:0.000) (0.000:0.000:0.000))\n"
)


def test_all_zero_interconnect_entry_is_still_annotated(tmp_path, monkeypatch, capsys):
    """Removing it would halve the annotation work of a routed netlist, and
    is not done: the entry reaches ``$sdf_annotate`` and no class counts it."""
    exit_code, runner, final = run_command(
        tmp_path,
        monkeypatch,
        capsys,
        _RACE_TOP,
        sdf_file(_RACE_CLOCK_ARCS + _RACE_DATA_ARC),
        cells=_RACE_CELLS,
        sdf_options={"entries": "interconnect", "corner": "typ"},
    )
    assert exit_code == 0, final.err
    report = json.loads(final.out)
    assert report["environment"]["sdf"]["dropped"] == {}
    assert report["environment"]["sdf"]["interconnect_delays"] == {
        "total": 4,
        "non_zero": 3,
        "unclassified": 0,
    }
    assert runner.build_kwargs is not None
    shim = next(
        Path(source).read_text(encoding="utf-8")
        for source in runner.build_kwargs["sources"]
        if "$sdf_annotate" in Path(source).read_text(encoding="utf-8")
    )
    annotated = [
        Path(path).read_text(encoding="utf-8")
        for path in re.findall(r'\$sdf_annotate\("([^"]+)"', shim)
    ]
    assert len(annotated) == 1
    assert "(INTERCONNECT f1.Q f2.D (0.000:0.000:0.000)" in annotated[0]


_RACE_BENCH = """\
`timescale 1ns/1ps
module tb;
  reg ck = 0, d = 0;
  wire q;
  top dut (.ck(ck), .d(d), .q(q));
  initial begin
`ifdef SDF
    $sdf_annotate(`SDF, dut);
`endif
    repeat (3) begin #5 ck = 1; #5 ck = 0; end
    #1 d = 1;
    #4 ck = 1;
    #1 $display("after the edge: q1=%b q=%b", dut.q1, q);
    $finish;
  end
endmodule
"""


@needs_icarus
@pytest.mark.parametrize(
    ("entries", "q"),
    [
        pytest.param(_RACE_CLOCK_ARCS + _RACE_DATA_ARC, "0", id="all-entries"),
        pytest.param(_RACE_CLOCK_ARCS, "1", id="all-zero-entry-removed"),
        pytest.param(None, "0", id="no-annotation"),
    ],
)
@pytest.mark.parametrize("specify", ["-gspecify", "-gno-specify"])
def test_removing_an_all_zero_entry_changes_what_the_flop_samples(
    tmp_path, entries, q, specify
):
    """Why all-zero entries are not removed to save annotation time (Icarus
    13.0, ``-T typ``, where every arc here selects 0): with the data arc
    annotated the second flop samples the old value, as it does with no SDF
    at all. Without the arc it samples the new one. The entry adds no delay,
    and still orders the two events of the edge. The cell models' own path
    delays, in or out of the compile, do not change that."""
    for name, text in (
        ("cells.v", _RACE_CELLS),
        ("top.v", _RACE_TOP),
        ("tb.v", _RACE_BENCH),
    ):
        (tmp_path / name).write_text(text, encoding="utf-8")
    define = []
    if entries is not None:
        (tmp_path / "race.sdf").write_text(sdf_file(entries), encoding="utf-8")
        define = ['-DSDF="race.sdf"']
    subprocess.run(
        ["iverilog", "-g2012", specify, "-ginterconnect", "-T", "typ", "-s", "tb",
         *define, "-o", "race.vvp", "tb.v", "top.v", "cells.v"],
        cwd=tmp_path,
        check=True,
        capture_output=True,
        text=True,
        timeout=120,
    )  # fmt: skip
    run = subprocess.run(
        ["vvp", "-n", "race.vvp"],
        cwd=tmp_path,
        check=True,
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert "SDF ERROR" not in run.stdout + run.stderr
    assert f"after the edge: q1=1 q={q}" in run.stdout
