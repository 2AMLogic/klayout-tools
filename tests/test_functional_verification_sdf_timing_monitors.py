"""Issue #10915: ``options.sdf.timing_checks`` evaluates the SDF's ``TIMINGCHECK``
limits that Icarus drops, through generated Verilog monitors.

Icarus 13.0 prints ``TIMINGCHECK not supported.`` and moves on, so an annotated
run said nothing about setup, hold, recovery, removal or width limits. With the
option on, one monitor per check watches the annotated cell pins, logs what it
compared and what violated, and the run fails on any violation. These tests
cover the declaration, resolution and report assembly without a simulator and
the cocotb path through a stubbed runner; the live Icarus runs are in
``test_functional_verification_sdf_timing_monitors_live.py``.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

import klayout_tools.functional_verification as fv
from klayout_tools.functional_verification import (
    FunctionalVerificationError,
    run_functional_verification,
)
from klayout_tools.functional_verification_hdl_units import _verilog_time_units
from klayout_tools.functional_verification_sdf import _read_verilog_source_texts
from klayout_tools.functional_verification_sdf_timing_monitors import (
    TIMING_CHECKS_LOG,
    TIMING_CHECKS_MODULE,
    UNRESOLVED,
    UNSUPPORTED_CHECK,
    UNSUPPORTED_FORM,
    _declare_timing_checks,
    _resolve_check,
    prepare_timing_checks,
)
from klayout_tools.functional_verification_sdf_timing_verilog import _monitor_text
from test_functional_verification import _write_request

_FLOP = """\
`timescale 1ns/1ps
module dfxr(input CLK, input D, input RN, output reg Q);
  specify
    (CLK => Q) = (0);
    (RN => Q) = (0);
  endspecify
  always @(posedge CLK or negedge RN)
    if (!RN) Q <= 1'b0; else Q <= D;
endmodule
"""

#: Two flops on one clock; the second samples the first through net ``n1``,
#: the shape the issue's invented example describes.
_TOP = """\
`timescale 1ns/1ps
module top(input CLK, input D, input RN, output Q);
  wire n1;
  dfxr u1(.CLK(CLK), .D(D), .RN(RN), .Q(n1));
  dfxr u2(.CLK(CLK), .D(n1), .RN(RN), .Q(Q));
endmodule
"""

#: The Verilog bench: a 10 ns clock, reset released mid-cycle at 12 ns, then
#: the stimulus a case writes in place of ``%s``. Clock edges: 5, 15, 25 ns.
_BENCH = """\
`timescale 1ns/1ps
module tb;
  reg CLK = 0, D = 0, RN = 0; wire Q;
  top dut(.CLK(CLK), .D(D), .RN(RN), .Q(Q));
  always #5 CLK = ~CLK;
  initial begin
    #12 RN = 1;
%s
    #20 $display("PASS");
    $finish;
  end
endmodule
"""

#: The cocotb bench for the same DUT: reset, then one data change per cycle.
_COCOTB_BENCH = """\
import cocotb
from cocotb.triggers import Timer

@cocotb.test()
async def holds(dut):
    dut.D.value = 0
    dut.RN.value = 0
    for cycle in range(4):
        await Timer(5, units="ns")
        dut.CLK.value = 1
        await Timer(2, units="ns")
        dut.D.value = cycle % 2
        await Timer(3, units="ns")
        dut.CLK.value = 0
        if cycle == 0:
            dut.RN.value = 1
"""

_SDF = """\
(DELAYFILE
  (SDFVERSION "3.0") (DESIGN "top") (DIVIDER .) (TIMESCALE %s)
%s
)
"""

#: The root cell with the checks a case supplies, under ``%s``.
_ROOT_CHECKS = """\
  (CELL (CELLTYPE "top") (INSTANCE)
    (TIMINGCHECK
%s
    ))
"""

#: The invented example's timing: a hold limit on the second flop, whose
#: data reaches it ``%s`` ns after the clock edge through the first flop's
#: clock-to-``Q`` path (Icarus applies this one delay to the net; measured).
_TWO_FLOP = """\
  (CELL (CELLTYPE "dfxr") (INSTANCE u1)
    (DELAY (ABSOLUTE (IOPATH CLK Q (%s:%s:%s) (%s:%s:%s)))))
  (CELL (CELLTYPE "dfxr") (INSTANCE u2)
    (TIMINGCHECK (HOLD (posedge D) (posedge CLK) (0.4:0.5:0.6))))
"""

#: ``(entry violating, entry clean, stimulus violating, stimulus clean, the
#: sub-check that violates, violations expected)`` per check kind. Stimuli
#: are relative to 12 ns (see ``_BENCH``): ``0.4 ns after the 15 ns edge``,
#: ``0.4 ns before the 25 ns edge``, or mid-cycle. A width limit decides on
#: the 10 ns clock's half periods: three high pulses from the 5 ns edge, two
#: low ones, and an unqualified port also counts the x-to-0 change the bench
#: initialization makes.
_KIND_CASES = [
    ("(SETUP D (posedge CLK) (0.5))", "#12.6 D = 1;", "#5 D = 1;", "setup", 1),
    ("(HOLD (posedge D) (posedge CLK) (0.5))", "#3.4 D = 1;", "#5 D = 1;", "hold", 1),
    (
        "(SETUPHOLD D (posedge CLK) (0.5) (0.5))",
        "#12.6 D = 1;",
        "#5 D = 1;",
        "setup",
        1,
    ),
    ("(SETUPHOLD D (posedge CLK) (0.5) (0.5))", "#3.4 D = 1;", "#5 D = 1;", "hold", 1),
    (
        "(RECOVERY (posedge RN) (posedge CLK) (0.5))",
        "#7 RN = 0; #5.6 RN = 1;",
        "#7 RN = 0; #3 RN = 1;",
        "recovery",
        1,
    ),
    (
        "(REMOVAL (posedge RN) (posedge CLK) (0.5))",
        "#7 RN = 0; #6.4 RN = 1;",
        "#7 RN = 0; #7 RN = 1;",
        "removal",
        1,
    ),
    (
        "(RECREM (posedge RN) (posedge CLK) (0.5) (0.5))",
        "#7 RN = 0; #5.6 RN = 1;",
        "#7 RN = 0; #3 RN = 1;",
        "recovery",
        1,
    ),
    (
        "(RECREM (posedge RN) (posedge CLK) (0.5) (0.5))",
        "#7 RN = 0; #6.4 RN = 1;",
        "#7 RN = 0; #7 RN = 1;",
        "removal",
        1,
    ),
    ("(WIDTH (posedge CLK) (6))", "", "", "width", 3),
    ("(WIDTH (negedge CLK) (6))", "", "", "width", 2),
    ("(WIDTH CLK (6))", "", "", "width", 5),
]
_CLEAN_ENTRY = {"(6)": "(4)"}


def _write(path: Path, text: str) -> str:
    path.write_text(text, encoding="utf-8")
    return str(path)


def _stage(
    tmp_path: Path,
    *,
    checks: str = "",
    timescale: str = "1ns",
    path_delay: str | None = None,
    stimulus: str = "#2 D = 1;",
    bench: str = "verilog",
) -> Path:
    """The flop chain, its bench (``"verilog"`` or ``"cocotb"``) and an SDF
    with ``checks`` in the root cell and, when ``path_delay`` is given, the
    invented example's two cells; returns the request path."""
    tmp_path.mkdir(parents=True, exist_ok=True)
    _write(tmp_path / "dfxr.v", _FLOP)
    _write(tmp_path / "top.v", _TOP)
    body = _ROOT_CHECKS % checks if checks else ""
    if path_delay is not None:
        body += _TWO_FLOP % ((path_delay,) * 6)
    _write(tmp_path / "t.sdf", _SDF % (timescale, body))
    sources = ["dfxr.v", "top.v"]
    request = {
        "schema": "klt.functional_verification.request/1",
        "engine": "icarus",
        "sources": sources,
        "hdl_toplevel": "top",
        "options": {"sdf": {"file": "t.sdf"}},
    }
    if bench == "verilog":
        sources.append("tb.v")
        _write(tmp_path / "tb.v", _BENCH % ("    " + stimulus if stimulus else ""))
        request["testbench"] = {
            "verilog_top": "tb",
            "pass_marker": "PASS",
            "fail_marker": "FAIL",
            "dut_instance": "tb.dut",
        }
    else:
        _write(tmp_path / "test_top.py", _COCOTB_BENCH)
        request["testbench"] = {"module": "test_top"}
    _write_request(tmp_path / "request.json", request)
    return tmp_path / "request.json"


def _run(request: Path, **sdf_options):
    doc = json.loads(request.read_text())
    doc["options"]["sdf"].update(sdf_options)
    request.write_text(json.dumps(doc))
    return run_functional_verification(
        str(request), output_dir=str(request.parent / "out")
    )


def _timing(report: dict) -> dict:
    return report["environment"]["sdf"]["timing_checks"]


# --------------------------------------------------------------------------- #
# The option, and declaring the checks: forms, corners, units.
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("value", [1, "true", None])
def test_timing_checks_option_must_be_a_boolean(tmp_path: Path, value) -> None:
    sdf = {
        "file": _write(tmp_path / "t.sdf", _SDF % ("1ns", "")),
        "timing_checks": value,
    }
    with pytest.raises(
        FunctionalVerificationError, match="timing_checks must be true or false"
    ):
        fv._resolve_sdf_option(sdf, "icarus", str(tmp_path))


def test_timing_checks_is_resolved_only_when_on(tmp_path: Path) -> None:
    path = _write(tmp_path / "t.sdf", _SDF % ("1ns", ""))
    resolved = fv._resolve_sdf_option(
        {"file": path, "timing_checks": True}, "icarus", str(tmp_path)
    )
    assert resolved["timing_checks"] is True
    for sdf in ({"file": path}, {"file": path, "timing_checks": False}):
        assert "timing_checks" not in fv._resolve_sdf_option(
            sdf, "icarus", str(tmp_path)
        )


def _declared(
    tmp_path: Path, entry: str, *, corner: str = "typ", timescale: str = "1ns"
):
    path = _write(
        tmp_path / "t.sdf", _SDF % (timescale, _ROOT_CHECKS % f"      {entry}")
    )
    return _declare_timing_checks([path], corner)[0]


@pytest.mark.parametrize(
    "entry", ["(PERIOD CLK (10))", "(SKEW CLK D (1))", "(NOCHANGE D CLK (1) (1))"]
)
def test_unevaluated_kinds_are_reported_not_monitored(tmp_path: Path, entry) -> None:
    declared = _declared(tmp_path, entry)
    assert (declared.reason, declared.detail) == (
        UNSUPPORTED_CHECK,
        f"{declared.kind} check",
    )


@pytest.mark.parametrize(
    "entry",
    [
        "(SETUP (COND D==1'b1) (posedge D) (posedge CLK) (1))",  # a condition
        "(HOLD (edge [01 0x] D) (posedge CLK) (1))",  # an edge list
        "(SETUP D (posedge CLK) (0.1:-0.2:0.3))",  # a negative limit at typ
        "(WIDTH (posedge CLK) (1) (2))",  # min/max width
        "(SETUP D (posedge CLK) (1::3))",  # no typ member
        "(SETUP D (posedge CLK) ()",  # unbalanced: one port only
    ],
)
def test_unimplemented_forms_are_unevaluated_with_a_reason(
    tmp_path: Path, entry
) -> None:
    assert _declared(tmp_path, entry).reason == UNSUPPORTED_FORM


@pytest.mark.parametrize(
    ("corner", "limit_fs"), [("min", 100_000), ("typ", 200_000), ("max", 300_000)]
)
def test_limit_follows_the_selected_corner(
    tmp_path: Path, corner: str, limit_fs: int
) -> None:
    declared = _declared(
        tmp_path, "(SETUP D (posedge CLK) (0.1:0.2:0.3))", corner=corner
    )
    assert declared.limits_fs == (limit_fs,)


@pytest.mark.parametrize(
    ("timescale", "entry"),
    [
        ("1ps", "(HOLD D (posedge CLK) (400:500:600))"),
        ("100ps", "(HOLD D (posedge CLK) (5))"),
        ("1ns", "(HOLD D (posedge CLK) (0.5:0.5:0.5))"),
    ],
)
def test_limits_are_converted_from_the_sdf_timescale(
    tmp_path: Path, timescale: str, entry: str
) -> None:
    """A ``ps`` file over ``ns`` models reads the same limit in femtoseconds."""
    assert _declared(tmp_path, entry, timescale=timescale).limits_fs == (500_000,)


def test_bit_selected_pins_and_several_entries_in_one_section(tmp_path: Path) -> None:
    path = _write(
        tmp_path / "t.sdf",
        _SDF
        % (
            "1ns",
            _ROOT_CHECKS
            % "      (SETUPHOLD D[0] (posedge CLK) (1) (2)) (WIDTH CLK (3))",
        ),
    )
    first, second = _declare_timing_checks([path], "typ")
    assert [(c.kind, c.limits_fs) for c in (first, second)] == [
        ("SETUPHOLD", (1_000_000, 2_000_000)),
        ("WIDTH", (3_000_000,)),
    ]
    assert [pin.sdf for pin in first.pins] == ["D[0]", "posedge CLK"]


# --------------------------------------------------------------------------- #
# Resolving and writing the monitors, without a simulator.
# --------------------------------------------------------------------------- #


def _resolve(tmp_path: Path, sdf_text: str, sources: list[str]) -> list:
    path = _write(tmp_path / "u.sdf", sdf_text)
    texts = _read_verilog_source_texts(sources)
    units = _verilog_time_units(texts, None)
    return [
        _resolve_check(sources, texts, units, "top", ".", check)
        for check in _declare_timing_checks([path], "typ")
    ]


def test_unresolvable_instance_or_pin_gets_no_monitor(tmp_path: Path) -> None:
    """A hierarchical reference Icarus cannot bind fails the whole build, so
    a check the netlist cannot confirm is left out and listed instead."""
    _stage(tmp_path)
    sources = [str(tmp_path / name) for name in ("dfxr.v", "top.v", "tb.v")]
    cell = '(CELL (CELLTYPE "dfxr") (INSTANCE %s)\n'
    cell += "    (TIMINGCHECK (HOLD (posedge %s) (posedge CLK) (0.5))))\n"
    first, second = _resolve(
        tmp_path, _SDF % ("1ns", cell % ("u9", "D") + cell % ("u1", "NOPE")), sources
    )
    assert [check.reason for check in (first, second)] == [UNRESOLVED, UNRESOLVED]
    assert "u9" in first.detail and "ports of module" in second.detail
    assert _monitor_text([first, second], "/log").count("always") == 0


@pytest.mark.parametrize(
    ("declared_name", "sdf_name", "spelling"),
    [
        (r"\_647_", r"\_647_", r"\_647_ "),
        # Brackets inside an escaped identifier are part of its name (#11880).
        (r"\ff[0]", r"ff\[0\]", r"\ff[0] "),
    ],
)
def test_escaped_instance_names_resolve_to_their_verilog_spelling(
    tmp_path: Path, declared_name: str, sdf_name: str, spelling: str
) -> None:
    escaped_top = _write(
        tmp_path / "escaped_top.v", _TOP.replace("u1(", f"{declared_name} (")
    )
    _stage(tmp_path)
    (resolved,) = _resolve(
        tmp_path,
        _SDF
        % (
            "1ns",
            f'(CELL (CELLTYPE "dfxr") (INSTANCE {sdf_name} )\n'
            "    (TIMINGCHECK (HOLD (posedge D) (posedge CLK) (0.5))))\n",
        ),
        [str(tmp_path / "dfxr.v"), escaped_top],
    )
    assert resolved.refs == (f"{spelling}.D", f"{spelling}.CLK")


@pytest.mark.parametrize(
    ("declaration", "ref"),
    [
        ("module dfxr(input [4:5] A, D, input CLK); endmodule", "D[4]"),
        ("module dfxr(A, D, CLK); input CLK; input [5:4] A, D; endmodule", "D[4]"),
        (r"module dfxr(input \D[4] , input CLK); endmodule", r"\D[4] "),
    ],
)
def test_port_shape_and_spelling_follow_the_declaration(
    tmp_path: Path, declaration: str, ref: str
) -> None:
    _stage(tmp_path)
    model = _write(tmp_path / "dfxr.v", declaration)
    (check,) = _resolve(
        tmp_path,
        _SDF
        % (
            "1ns",
            r"""
  (CELL (CELLTYPE "dfxr") (INSTANCE u2)
    (TIMINGCHECK (HOLD (posedge D\[4\]) (posedge CLK) (0.5))))
""",
        ),
        [model, str(tmp_path / "top.v")],
    )
    assert check.refs == (f"u2.{ref}", "u2.CLK")


def _plan(tmp_path: Path, checks: str, **sdf_options):
    _stage(tmp_path, checks=checks)
    doc = json.loads((tmp_path / "request.json").read_text())
    doc["options"]["sdf"].update({"timing_checks": True, **sdf_options})
    sdf = fv._resolve_sdf_option(doc["options"]["sdf"], "icarus", str(tmp_path))
    sdf["annotate_paths"] = [str(tmp_path / "t.sdf")]
    sources = [str(tmp_path / name) for name in ("dfxr.v", "top.v", "tb.v")]
    return prepare_timing_checks(
        sdf,
        sources,
        ["-gspecify"],
        "top",
        {"dut_instance": "tb.dut"},
        str(tmp_path / "out"),
    )


def test_prepare_is_a_passthrough_when_the_option_is_off(tmp_path: Path) -> None:
    sources = [str(tmp_path / name) for name in ("dfxr.v", "top.v", "tb.v")]
    sdf = {"file": str(tmp_path / "t.sdf"), "corner": "typ", "entries": "all"}
    assert prepare_timing_checks(
        sdf, sources, ["-gspecify"], "top", None, str(tmp_path / "out")
    ) == (sources, ["-gspecify"])
    assert "timing_checks_plan" not in sdf
    assert not (tmp_path / "out").exists()


def test_prepare_appends_the_monitor_root_and_stashes_the_plan(tmp_path: Path) -> None:
    sources, build_args = _plan(tmp_path, "(HOLD (posedge D) (posedge CLK) (0.5))")
    assert sources[-1].endswith(f"{TIMING_CHECKS_MODULE}.v")
    assert build_args == ["-gspecify", "-s", TIMING_CHECKS_MODULE]
    text = Path(sources[-1]).read_text(encoding="utf-8")
    assert "timeunit 100s / 100s;" in text and "$simtime()" in text
    assert "always @(posedge tb.dut.D) begin" in text
    assert "always @(posedge tb.dut.CLK) begin" in text
    assert "500000" in text and str(tmp_path / "out" / TIMING_CHECKS_LOG) in text


def test_a_recrem_entry_bounds_the_declared_edge_from_both_sides(
    tmp_path: Path,
) -> None:
    """Recovery and removal limit one transition, the release the entry
    names, before and after the clock edge; the opposite edge is not watched."""
    sources, _ = _plan(tmp_path, "(RECREM (posedge RN) (posedge CLK) (0.1) (0.2))")
    text = Path(sources[-1]).read_text(encoding="utf-8")
    assert text.count("always @(posedge tb.dut.RN) begin") == 1
    assert "negedge" not in text
    assert "if (c1 - d1 < 100000) viol(1, 0, c1 - d1);" in text
    assert "if (d1 - c1 < 200000) viol(1, 1, d1 - c1);" in text
