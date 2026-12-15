"""Issue #9917: Icarus applies no SDF `COND` entry, simple conditions included.

Icarus 13.0's SDF grammar frees a `COND`- or `CONDELSE`-wrapped `IOPATH`
whose condition it parses (`COND D`, `COND D==1'b1`) without annotating it
(``COND not supported.``, printed only under ``vvp -sdf-warn``), so the
issue #9513 record's "bound by textual match with the specify ``if``" did
not hold: such an entry annotated nothing, and an arc carrying only those
entries ran at zero delay in a run reported ``annotated: true``. The refusal
now covers every delay-bearing conditional entry without a same-instance bare
twin, under its own omission class; with a twin the entry is left for the
simulator, counted from its own warning under ``vvp -sdf-warn``.
"""

from __future__ import annotations

import json
import re
import subprocess
import types
from pathlib import Path

import pytest

from helpers.cocotb_fakes import FakeCocotbRunner
from helpers.tool_probes import SKIP_NO_COCOTB, SKIP_NO_ICARUS
from klayout_tools import functional_verification as fv
from klayout_tools import functional_verification_sdf_steps as steps
from klayout_tools import functional_verification_verilog_top as fvt
from klayout_tools.cli import main
from klayout_tools.functional_verification import (
    FunctionalVerificationError,
    run_functional_verification,
)
from klayout_tools.functional_verification_sdf import _scan_sdf_diagnostics
from klayout_tools.functional_verification_sdf_cond_twin import (
    SDF_COND_UNSUPPORTED_REASONS,
    SDF_WARN_VVP_ARG,
    _reject_twinless_cond_arcs,
    _sdf_cond_entries,
    _sdf_cond_twinless,
)
from klayout_tools.functional_verification_sdf_pipeline import verify_sdf_diagnostics

_D = "(0.1:0.1:0.1) (0.1:0.1:0.1)"
_EXPR = f"(COND ~B (IOPATH A Y {_D}))"
_SIMPLE = f"(COND B (IOPATH A Y {_D}))"
_EQUAL = f"(COND B==1'b1 (IOPATH A Y {_D}))"
_ELSE = f"(CONDELSE (IOPATH A Y {_D}))"
_BARE = f"(IOPATH A Y {_D})"
_EXPR_CLASS, _CLASS = "iopath_cond_expression", "iopath_cond_unsupported"
_ARC = {"celltype": "cellx", "from": "A", "to": "Y"}
_REASON = SDF_COND_UNSUPPORTED_REASONS[_CLASS]
#: Issue #9926: whitespace an SDF writer may put after a conditional entry's
#: two opening parentheses -- the wrapper's (``outer``) and the ``IOPATH``'s
#: (``inner``) -- alongside the tight spelling.
_PADDINGS = [("", ""), (" ", ""), ("", " "), (" ", " ")]
_PADDING_IDS = ["tight", "outer", "inner", "both"]
_WARN = "SDF WARNING: route.sdf:8: COND not supported.\n"
_ELSE_WARN = "SDF WARNING: route.sdf:9: CONDELSE not supported.\n"
_TIMING_WARN = "SDF WARNING: route.sdf:10: TIMINGCHECK not supported.\n"
_ACTIONABLE = "SDF ERROR: route.sdf:11: Unable to match ModPath X -> Y in top.u\n"

#: A two-input cell whose every `A => Y` module path is conditional, the shape
#: a library XOR has; the model's own delays are zero.
_CELL = """\
module cellx(input A, input B, output Y);
  assign Y = A ^ B;
  specify
    if (~B) (A => Y) = (0, 0);
    if (B) (A => Y) = (0, 0);
    if (~A) (B => Y) = (0, 0);
    if (A) (B => Y) = (0, 0);
  endspecify
endmodule
"""
_TOP = """\
module top(input a, input b, output y);
  cellx u(.A(a), .B(b), .Y(y));
endmodule
"""
#: `a` toggles at 20 ns (`b` low) and 80 ns (`b` high), `b` at 60 ns. With the
#: bare twin's 5 ns on `A => Y` and nothing on `B => Y`, `y` answers at 25, 45,
#: 60 and 85 ns: 20/40/60/80 with no delay, 27/47/60/87 with the COND's 7 ns.
_BENCH = """\
module tb;
  reg a = 0, b = 0;
  wire y;
  integer n = 0;
  integer t[0:3];
  top dut(.a(a), .b(b), .y(y));
  always @(y) if ($time > 0) begin t[n] = $time; n = n + 1; end
  initial begin
    #20 a = 1; #20 a = 0; #20 b = 1; #20 a = 1;
    #20;
    if (n === 4 && t[0] === 25 && t[1] === 45 && t[2] === 60 && t[3] === 85)
      $display("PASS");
    else $display("FAIL: n=%0d %0d %0d %0d %0d", n, t[0], t[1], t[2], t[3]);
    $finish;
  end
endmodule
"""
#: The issue's own reproduction on raw `iverilog`/`vvp`: one `$sdf_annotate`,
#: the same stimulus, `y`'s edges timestamped.
_RAW_TB = """\
module tb;
  reg a = 0, b = 0;
  wire y;
  cellx u(.A(a), .B(b), .Y(y));
  initial begin
    $sdf_annotate("bench.sdf", tb);
    #20 a = 1; #20 a = 0; #20 b = 1; #20 a = 1; #20 $finish;
  end
  always @(y) if ($time > 0) $display("y at %0d", $time);
endmodule
"""
_RESULTS_XML = """\
<testsuites name="results"><testsuite name="all" package="all">
  <property name="random_seed" value="1785780800" />
  <testcase name="test_top" classname="test_top" file="t.py" lineno="1" time="0.001" />
</testsuite></testsuites>
"""
_BENCH_TESTBENCH = {
    "verilog_top": "tb",
    "pass_marker": "PASS",
    "dut_instance": "tb.dut",
}
_TS = "`timescale 1ns/1ps\n"
#: The same cell in the gf180mcu shape #2885 drops: `A => Y` only `ifnone`.
_IFNONE_CELL = (
    "module cellx(input A, input B, output Y);\n  assign Y = A ^ B;\n  specify\n"
    "    ifnone (posedge A => (Y:A)) = (1.0,1.0);\n  endspecify\nendmodule\n"
)


def _cell(*entries: str, instance: str = "u") -> str:
    body = "\n      ".join(entries)
    return (
        f'  (CELL (CELLTYPE "cellx") (INSTANCE {instance})\n'
        f"    (DELAY (ABSOLUTE\n      {body}\n    )))\n"
    )


def _sdf(*cells: str) -> str:
    return (
        '(DELAYFILE (SDFVERSION "3.0") (DESIGN "top") (DIVIDER .) (TIMESCALE 1ns)\n'
        + "".join(cells)
        + ")\n"
    )


def _write(path: Path, text: str) -> str:
    path.write_text(text, encoding="utf-8")
    return str(path)


def _spelled(entry: str, outer: str = "", inner: str = "") -> str:
    """``entry`` with ``outer`` whitespace after its wrapper's opening
    parenthesis and ``inner`` after the wrapped ``IOPATH``'s (issue #9926)."""
    return entry.replace("(", f"({outer}", 1).replace("(IOPATH", f"({inner}IOPATH", 1)


def _request(
    tmp_path: Path, sdf_text: str, *, verilog_tb: bool = False, cell: str = _CELL
) -> str:
    d = tmp_path
    sources = [_write(d / "cellx.v", _TS + cell), _write(d / "top.v", _TS + _TOP)]
    testbench = {"module": "test_top", "testcase": None, "plusargs": ["+user=1"]}
    _write(d / "test_top.py", "# stub testbench\n")
    if verilog_tb:
        sources.append(_write(d / "tb.v", _TS + _BENCH))
        testbench = _BENCH_TESTBENCH
    (d / "route.sdf").write_text(sdf_text)
    request = {
        "engine": "icarus",
        "sources": sources,
        "hdl_toplevel": "top",
        "testbench": testbench,
        "options": {"sdf": {"file": "route.sdf"}},
    }
    return _write(d / "request.json", json.dumps(request))


def _stub(monkeypatch, runner: FakeCocotbRunner) -> FakeCocotbRunner:
    """Install a fake cocotb runner; returns it for inspecting the kwargs."""
    monkeypatch.setattr(
        fv, "_import_runner", lambda: types.SimpleNamespace(get_runner=lambda n: runner)
    )
    monkeypatch.setattr(fv, "_engine_version", lambda engine: "13.0")
    monkeypatch.setattr(fv, "_cocotb_version", lambda: "2.1.0")
    return runner


# -- the per-class walk --------------------------------------------------------


@pytest.mark.parametrize("padding", _PADDINGS, ids=_PADDING_IDS)
@pytest.mark.parametrize("entry", [_SIMPLE, _EQUAL, _ELSE])
def test_a_simple_cond_or_condelse_alone_is_twinless_in_its_own_class(entry, padding):
    assert _sdf_cond_twinless(_sdf(_cell(_spelled(entry, *padding)))) == {
        _CLASS: (1, [_ARC])
    }


@pytest.mark.parametrize("padding", _PADDINGS, ids=_PADDING_IDS)
def test_a_mixed_conditional_arc_without_a_twin_counts_in_both_classes(padding):
    """Both conditional paths see the same entry whatever its spelling."""
    entries = [_spelled(e, *padding) for e in (_SIMPLE, _ELSE, _EXPR)]
    twinless = _sdf_cond_twinless(_sdf(_cell(*entries)))
    assert twinless == {_CLASS: (2, [_ARC]), _EXPR_CLASS: (1, [_ARC])}


@pytest.mark.parametrize("padding", _PADDINGS, ids=_PADDING_IDS)
@pytest.mark.parametrize("entry", [_SIMPLE, _EQUAL, _ELSE])
def test_a_bare_twin_in_the_same_cell_covers_the_conditional_entry(entry, padding):
    assert _sdf_cond_twinless(_sdf(_cell(_spelled(entry, *padding), _BARE))) == {}


@pytest.mark.parametrize("inner", [" ", "\n "])
@pytest.mark.parametrize("entry", [_SIMPLE, _EQUAL, _ELSE, _EXPR])
def test_a_bare_twin_spelled_with_whitespace_covers_the_conditional_entry(entry, inner):
    """Icarus annotates `( IOPATH ...)` exactly like `(IOPATH ...)`."""
    assert _sdf_cond_twinless(_sdf(_cell(entry, _spelled(_BARE, inner=inner)))) == {}


def test_a_bare_twin_in_another_instance_does_not_cover_it():
    sdf = _sdf(_cell(_SIMPLE, _BARE, instance="u1"), _cell(_SIMPLE, instance="u2"))
    assert _sdf_cond_twinless(sdf) == {_CLASS: (1, [_ARC])}


def test_an_empty_bare_entry_is_no_twin_for_a_simple_cond_either():
    assert _sdf_cond_twinless(_sdf(_cell(_SIMPLE, "(IOPATH A Y)"))) == {
        _CLASS: (1, [_ARC])
    }


@pytest.mark.parametrize("padding", _PADDINGS, ids=_PADDING_IDS)
@pytest.mark.parametrize("entry", [_SIMPLE, _ELSE, _EXPR])
def test_a_conditional_entry_with_no_delay_operands_is_not_refused_for(entry, padding):
    """No operands, no delay to lose: the empty-delay / expression passes drop
    it, exactly as they drop a bare `IOPATH` with none (issue #9644)."""
    entry = _spelled(entry, *padding)
    assert _sdf_cond_twinless(_sdf(_cell(entry.replace(_D, "")))) == {}


@pytest.mark.parametrize("padding", _PADDINGS, ids=_PADDING_IDS)
@pytest.mark.parametrize("entry", [_SIMPLE, _EQUAL, _ELSE])
@pytest.mark.parametrize("with_delay", [True, False])
def test_the_empty_delay_pass_and_the_twin_check_agree_on_what_is_empty(
    tmp_path, entry, padding, with_delay
):
    """An entry the empty-delay pass removes is one the twin check counts no
    delay on, and one it keeps is delay-bearing -- whatever the spelling."""
    text = _spelled(entry, *padding)
    if not with_delay:
        text = text.replace(_D, "")
    sdf = _sdf(_cell(text))

    drop = steps._drop_sdf_empty_delay_iopaths(_write(tmp_path / "t.sdf", sdf))

    assert (drop is None) is with_delay
    assert (len(_sdf_cond_entries(sdf)) == 1) is with_delay


# -- the refusal ----------------------------------------------------------------


def test_refusal_counts_by_omission_class_in_message_and_details(tmp_path):
    sdf = _sdf(_cell(_SIMPLE, _ELSE, _EXPR), _cell(_ELSE, instance="u2"))
    earlier = {"timingcheck": {"count": 4, "reason": "r"}}

    with pytest.raises(FunctionalVerificationError, match="before the build") as exc:
        _reject_twinless_cond_arcs(_write(tmp_path / "t.sdf", sdf), earlier, {}, {})

    message = str(exc.value)
    assert "cellx A -> Y" in message and "'COND not supported.'" in message
    assert f"Omitted entries by class: {_EXPR_CLASS} 1, {_CLASS} 3." in message
    dropped = exc.value.details["sdf"]["dropped"]
    assert list(dropped) == [_EXPR_CLASS, _CLASS, "timingcheck"]  # sorted
    assert dropped[_CLASS] == {"count": 3, "reason": _REASON, "arcs": [_ARC]}
    assert dropped[_EXPR_CLASS]["count"] == 1
    assert dropped["timingcheck"] == earlier["timingcheck"]  # `earlier` not mutated


def test_unreadable_sdf_records_nothing_and_needs_no_warning(tmp_path):
    counts: dict[str, int] = {}
    arcs: dict[str, list] = {}
    assert (
        _reject_twinless_cond_arcs(str(tmp_path / "missing.sdf"), {}, counts, arcs)
        == []
    )
    assert (counts, arcs) == ({}, {})


def test_a_twin_removed_by_an_earlier_filter_cannot_supply_the_arc(
    tmp_path, monkeypatch
):
    """Issue #2885's pass drops the bare `IOPATH` of an `ifnone` edge-only arc
    before the twin test reads the SDF, so it is gone when the simple `COND`
    on that arc looks for its twin."""
    _stub(monkeypatch, FakeCocotbRunner(_RESULTS_XML))
    request = _request(tmp_path, _sdf(_cell(_SIMPLE, _BARE)), cell=_IFNONE_CELL)

    with pytest.raises(FunctionalVerificationError, match="before the build") as exc:
        run_functional_verification(request)

    dropped = exc.value.details["sdf"]["dropped"]
    assert dropped["iopath_ifnone_edge_modpath"]["count"] == 1
    assert dropped[_CLASS] == {"count": 1, "reason": _REASON, "arcs": [_ARC]}


# -- through `run_functional_verification` (stubbed runner) ---------------------


@pytest.mark.parametrize("padding", _PADDINGS, ids=_PADDING_IDS)
def test_a_twinless_simple_cond_run_refuses_before_building(
    tmp_path, monkeypatch, padding
):
    runner = _stub(monkeypatch, FakeCocotbRunner(_RESULTS_XML))

    with pytest.raises(FunctionalVerificationError, match="before the build"):
        run_functional_verification(
            _request(tmp_path, _sdf(_cell(_spelled(_SIMPLE, *padding))))
        )

    assert runner.build_kwargs is None


@pytest.mark.parametrize("padding", _PADDINGS, ids=_PADDING_IDS)
def test_a_twinned_run_keeps_the_entry_and_passes_sdf_warn_after_the_file(
    tmp_path, monkeypatch, padding
):
    runner = _stub(
        monkeypatch, FakeCocotbRunner(_RESULTS_XML, extra_test_log=_WARN + _TIMING_WARN)
    )
    sdf_text = _sdf(_cell(_spelled(_SIMPLE, *padding), _BARE))

    report = run_functional_verification(_request(tmp_path, sdf_text))

    sdf = report["environment"]["sdf"]
    assert (sdf["annotated"], sdf["partial"]) == (True, True)
    assert sdf["dropped"][_CLASS] == {"count": 1, "reason": _REASON, "arcs": [_ARC]}
    assert set(sdf["dropped"]) == {_CLASS, "timingcheck"}
    assert runner.test_kwargs["plusargs"] == [SDF_WARN_VVP_ARG, "+user=1"]
    assert report["environment"]["plusargs"] == ["+user=1"]  # the request's, alone
    assert (tmp_path / "route.sdf").read_text() == sdf_text  # nothing dropped from it


def test_a_run_without_a_conditional_entry_passes_no_sdf_warn(tmp_path, monkeypatch):
    runner = _stub(monkeypatch, FakeCocotbRunner(_RESULTS_XML))

    report = run_functional_verification(_request(tmp_path, _sdf(_cell(_BARE))))

    assert runner.test_kwargs["plusargs"] == ["+user=1"]
    assert report["environment"]["sdf"]["dropped"] == {}


@pytest.mark.parametrize("padding", _PADDINGS, ids=_PADDING_IDS)
def test_cli_refusal_envelope_counts_the_unsupported_class(
    tmp_path, monkeypatch, capsys, padding
):
    _stub(monkeypatch, FakeCocotbRunner(_RESULTS_XML))
    request = _request(tmp_path, _sdf(_cell(_spelled(_SIMPLE, *padding))))

    assert main(["functional-verification", request, "--format", "json"]) == 1

    error = json.loads(capsys.readouterr().err)["error"]
    assert "refused before the build" in error["message"]
    assert error["sdf"]["dropped"][_CLASS] == {
        "count": 1,
        "reason": _REASON,
        "arcs": [_ARC],
    }


# -- transcript scan and merge -----------------------------------------------


def test_the_scan_counts_cond_and_condelse_warnings_as_the_unsupported_class(tmp_path):
    log = _write(tmp_path / "t.log", _WARN + _ELSE_WARN + _TIMING_WARN + _ACTIONABLE)

    actionable, dropped = _scan_sdf_diagnostics(log)

    assert actionable == [_ACTIONABLE.strip()]
    assert dropped == {_CLASS: 2, "timingcheck": 1}


def test_the_transcript_count_replaces_the_recorded_one_once_across_seeds(tmp_path):
    """Each seed's log carries the same warning; the count stays one entry."""
    build_log = _write(tmp_path / "build_icarus.log", "")
    seeds = [_write(tmp_path / f"s{i}.log", _WARN + _TIMING_WARN) for i in range(3)]

    merged = verify_sdf_diagnostics(
        {"file": "r"}, "icarus", build_log, seeds, {_CLASS: 3}, {}
    )

    assert merged == {_CLASS: 1, "timingcheck": 1}


def test_the_recorded_count_stands_when_the_transcript_carries_no_warning(tmp_path):
    build_log = _write(tmp_path / "build_icarus.log", "")
    quiet = _write(tmp_path / "t.log", "fake test log\n")

    merged = verify_sdf_diagnostics(
        {"file": "r"}, "icarus", build_log, [quiet], {_CLASS: 2}, {}
    )

    assert merged == {_CLASS: 2}


def test_a_cond_warning_alone_never_refuses_and_counts_without_a_record(tmp_path):
    build_log = _write(tmp_path / "build_icarus.log", "")
    log = _write(tmp_path / "t.log", _WARN)

    assert verify_sdf_diagnostics(
        {"file": "r"}, "icarus", build_log, [log], {}, {}
    ) == {_CLASS: 1}


def test_an_actionable_line_beside_a_cond_warning_still_refuses_with_the_class(
    tmp_path,
):
    build_log = _write(tmp_path / "build_icarus.log", "")
    log = _write(tmp_path / "t.log", _WARN + _ACTIONABLE)

    with pytest.raises(FunctionalVerificationError, match="did not fully apply") as exc:
        verify_sdf_diagnostics(
            {"file": "r"}, "icarus", build_log, [log], {_CLASS: 1}, {_CLASS: [_ARC]}
        )

    assert "Unable to match ModPath" in str(exc.value)
    assert exc.value.details["sdf"]["dropped"][_CLASS]["count"] == 1


# -- the Verilog-bench entry point --------------------------------------------


def test_the_verilog_bench_passes_sdf_warn_after_the_vvp_file(tmp_path, monkeypatch):
    commands: list[list[str]] = []

    def fake_run(cmd, **kwargs):
        commands.append(cmd)
        return types.SimpleNamespace(returncode=0)

    monkeypatch.setattr(
        fvt, "subprocess", types.SimpleNamespace(run=fake_run, STDOUT=subprocess.STDOUT)
    )
    monkeypatch.setattr(fv, "_engine_version", lambda engine: "13.0")

    report = run_functional_verification(
        _request(tmp_path, _sdf(_cell(_SIMPLE, _BARE)), verilog_tb=True)
    )

    vvp = next(cmd for cmd in commands if cmd[0] == "vvp")
    assert vvp[1].endswith("sim.vvp") and vvp[2:] == [SDF_WARN_VVP_ARG]
    assert report["environment"]["sdf"]["dropped"][_CLASS]["count"] == 1


# -- integration: real Icarus (skipped when absent) ------------------------------

_7 = "(7:7:7) (7:7:7)"
_COND_B_7, _ELSE_7 = f"(COND B (IOPATH A Y {_7}))", f"(CONDELSE (IOPATH A Y {_7}))"
_BARE_5, _BARE_7 = "(IOPATH A Y (5:5:5) (5:5:5))", f"(IOPATH A Y {_7})"


@SKIP_NO_ICARUS
@pytest.mark.parametrize(
    ("entry", "warning"),
    [(_COND_B_7, "COND not supported."), (_ELSE_7, "CONDELSE not supported.")],
)
@pytest.mark.parametrize("padding", _PADDINGS, ids=_PADDING_IDS)
def test_integration_icarus_applies_the_twin_not_the_conditional_entry(
    tmp_path, entry, warning, padding
):
    """The bench's own verdict flips on the twin's 5 ns (`y` at 25/45/60/85 ns):
    at the conditional entry's 7 ns it would read 27/47/60/87, at none
    20/40/60/80. Icarus's own warning is in the transcript, counted once."""
    request = _request(
        tmp_path, _sdf(_cell(_spelled(entry, *padding), _BARE_5)), verilog_tb=True
    )

    report = run_functional_verification(request)

    assert report["status"] == "pass", report["tests"]
    log = Path(report.local_paths["test_log"]).read_text()
    assert log.count(warning) == 1 and "SDF ERROR" not in log
    assert report["environment"]["sdf"]["dropped"][_CLASS] == {
        "count": 1,
        "reason": _REASON,
        "arcs": [_ARC],
    }


@SKIP_NO_ICARUS
@pytest.mark.parametrize("padding", _PADDINGS, ids=_PADDING_IDS)
def test_integration_icarus_twinless_conditional_entry_refuses_before_the_build(
    tmp_path, padding
):
    request = _request(
        tmp_path, _sdf(_cell(_spelled(_COND_B_7, *padding))), verilog_tb=True
    )

    with pytest.raises(FunctionalVerificationError, match="before the build"):
        run_functional_verification(request)

    assert not list(tmp_path.glob(".klt/functional-verification/**/*.vvp"))


@SKIP_NO_ICARUS
@pytest.mark.parametrize("entry", [_COND_B_7, _ELSE_7])
@pytest.mark.parametrize("padding", _PADDINGS, ids=_PADDING_IDS)
def test_integration_raw_icarus_discards_the_conditional_entry_unannotated(
    tmp_path, entry, padding
):
    """Alone on the arc, the entry moves nothing (`y` at 20/40/60/80) and `vvp`
    says so only under `-sdf-warn`; the bare 7 ns entry moves the `a`-driven
    edges to 27 and 87. Whitespace after either opening paren changes none of
    it (issue #9926)."""
    entry = _spelled(entry, *padding)
    (tmp_path / "tb.v").write_text(_TS + _CELL + _RAW_TB)
    subprocess.run(
        ["iverilog", "-g2012", "-gspecify", "-o", "sim.vvp", "tb.v"],
        cwd=tmp_path,
        check=True,
    )

    def run(sdf_entry: str, *flags: str) -> str:
        (tmp_path / "bench.sdf").write_text(_sdf(_cell(sdf_entry)))
        ran = subprocess.run(
            ["vvp", "sim.vvp", *flags], cwd=tmp_path, capture_output=True, text=True
        )
        return ran.stdout + ran.stderr

    def edges(out: str) -> list[int]:
        return [int(t) for t in re.findall(r"y at (\d+)", out)]

    conditional = run(entry)
    assert edges(conditional) == [20, 40, 60, 80] and "not supported" not in conditional
    assert run(entry, SDF_WARN_VVP_ARG).count("not supported.") == 1
    assert edges(run(_BARE_7)) == [27, 47, 60, 87]


@SKIP_NO_COCOTB
@SKIP_NO_ICARUS
def test_integration_cocotb_plusargs_carry_sdf_warn_to_vvp(tmp_path):
    """The cocotb entry point: cocotb's Icarus runner places `plusargs` after
    the compiled design, where `$sdf_annotate` reads `-sdf-warn`."""
    request = _request(tmp_path, _sdf(_cell(_COND_B_7, _BARE_5)))
    (tmp_path / "test_top.py").write_text(
        "import cocotb\nfrom cocotb.triggers import Timer\n\n\n"
        "@cocotb.test()\nasync def test_twin_applies(dut):\n"
        "    dut.a.value = 0\n    dut.b.value = 0\n"
        "    await Timer(10, unit='ns')\n    dut.a.value = 1\n"
        "    await Timer(6, unit='ns')\n"
        "    assert dut.y.value == 1, f'y={dut.y.value} 6 ns after a rose'\n"
    )

    report = run_functional_verification(request)

    assert report["status"] == "pass", report["tests"]
    log = Path(report.local_paths["test_log"]).read_text()
    assert log.count("COND not supported.") == 1
    assert report["environment"]["sdf"]["dropped"][_CLASS]["count"] == 1
