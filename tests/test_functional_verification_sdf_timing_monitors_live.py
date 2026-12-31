"""Issue #10915: the ``options.sdf.timing_checks`` monitors under a live Icarus.

The fixtures and helpers are ``test_functional_verification_sdf_timing_monitors``'s;
every test here runs ``iverilog`` for real (cocotb too, when installed).
"""

from __future__ import annotations

from pathlib import Path

import pytest

from helpers.tool_probes import SKIP_NO_COCOTB, SKIP_NO_ICARUS
from klayout_tools.functional_verification_sdf_timing_monitors import (
    EVENTS_NEVER_SEEN,
    TIMING_CHECKS_LOG,
    TIMING_CHECKS_MODULE,
    UNRESOLVED,
    UNSUPPORTED_CHECK,
)
from klayout_tools.functional_verification_sdf_timing_report import TIMING_CHECKS_TEST
from test_functional_verification_initial_state_sdf import (
    TB_DELAY,
    _stage_bench,
    _state,
)
from test_functional_verification_sdf_timing_monitors import (
    _CLEAN_ENTRY,
    _KIND_CASES,
    _SDF,
    _run,
    _stage,
    _timing,
    _write,
)


@SKIP_NO_ICARUS
def test_invented_example_reports_one_hold_violation_and_fails(tmp_path: Path) -> None:
    """Data reaching the second flop 0.4 ns after the clock edge, against a
    0.5 ns hold limit: one violation, and a passing bench does not pass."""
    report = _run(_stage(tmp_path, path_delay="0.4"), timing_checks=True)
    block = _timing(report)
    assert (report["status"], report["failed_count"], report["passed_count"]) == (
        "fail",
        1,
        1,
    )
    assert (block["declared"], block["evaluated"], block["violation_count"]) == (
        1,
        1,
        1,
    )
    (violation,) = block["violations"]
    assert violation == {
        "check": "HOLD",
        "instance": "u2",
        "pins": ["posedge D", "posedge CLK"],
        "violation": "hold",
        "limit_ns": 0.5,
        "observed_ns": 0.4,
        "time_ns": 15.4,
        "seed": None,
        "test": "tb",
    }
    assert report["tests"][-1]["name"] == TIMING_CHECKS_TEST
    assert (tmp_path / "out" / TIMING_CHECKS_LOG).read_text().splitlines() == [
        "RUN 0",
        "E 1 15400000",
        "V 1 0 400000 15400000",
    ]
    # What Icarus itself dropped is still counted as before.
    assert report["environment"]["sdf"]["dropped"]["timingcheck"]["count"] == 1


@SKIP_NO_ICARUS
def test_invented_example_is_clean_when_the_data_lands_outside_the_window(
    tmp_path: Path,
) -> None:
    report = _run(_stage(tmp_path, path_delay="0.6"), timing_checks=True)
    assert report["status"] == "pass"
    block = _timing(report)
    assert (block["evaluated"], block["violation_count"], block["unevaluated"]) == (
        1,
        0,
        {},
    )


@SKIP_NO_ICARUS
def test_monitor_preserves_interconnect_delay_and_global_precision(
    tmp_path: Path,
) -> None:
    # The source changes at the 25 ns clock edge. The bench samples the
    # receiving pin before and after the 3 ns annotated interconnect delay.
    request = Path(
        _stage_bench(
            tmp_path, _state(seeds=[1]), bench=TB_DELAY.replace("#22;", "#25;")
        )
    )
    for name in ("models.v", "tb.v"):
        source = tmp_path / name
        source.write_text(source.read_text().replace("1ns/1ps", "1ns/1ns"))
    sdf = tmp_path / "route.sdf"
    sdf.write_text(
        sdf.read_text().removesuffix(")")
        + """
  (CELL (CELLTYPE "sky130_fd_sc_hd__dfxtp_1") (INSTANCE f_free)
    (TIMINGCHECK (HOLD (posedge D) (posedge CLK) (1))))
)"""
    )
    for enabled in (False, True):
        report = _run(request, timing_checks=enabled)
        transcript = (tmp_path / "out" / "test_icarus_init_seed1.log").read_text()
        assert "tb: PASS delayed" in transcript
        with (tmp_path / "out" / "sim_build_icarus" / "sim.vvp").open() as compiled:
            assert ":vpi_time_precision - 9;" in [
                next(compiled).strip() for _ in range(4)
            ]
        assert report["status"] == "pass"
    block = _timing(report)
    assert (block["evaluated"], block["violation_count"]) == (1, 0)


@SKIP_NO_ICARUS
def test_violation_seeds_are_lossless(tmp_path: Path) -> None:
    seeds = [2147483648, 2147483649]
    request = Path(_stage_bench(tmp_path, _state(seeds=seeds)))
    sdf = tmp_path / "route.sdf"
    sdf.write_text(
        sdf.read_text().replace(
            "(INSTANCE) (DELAY",
            "(INSTANCE) (TIMINGCHECK (WIDTH (posedge clk) (6))) (DELAY",
        )
    )
    report = _run(request, timing_checks=True)
    assert report["status"] == "fail"
    violations = _timing(report)["violations"]
    assert sorted({v["seed"] for v in violations}) == seeds
    assert {v["observed_ns"] for v in violations} == {5.0}


@SKIP_NO_ICARUS
def test_second_instance_in_one_declaration_is_monitored(tmp_path: Path) -> None:
    request = _stage(tmp_path, path_delay="0.4")
    top = tmp_path / "top.v"
    top.write_text(top.read_text().replace("));\n  dfxr u2(", ")), u2("))
    report = _run(request, timing_checks=True)
    assert report["status"] == "fail"
    (violation,) = _timing(report)["violations"]
    assert (violation["instance"], violation["observed_ns"]) == ("u2", 0.4)


@SKIP_NO_ICARUS
@pytest.mark.parametrize(
    ("stimulus", "violation_count"),
    [("#12.95 D = 1;", 1), ("#5 D = 1;", 0)],
    ids=["violating", "clean"],
)
def test_escaped_instance_with_brackets_is_monitored(
    tmp_path: Path, stimulus: str, violation_count: int
) -> None:
    """Issue #11880: a literal ``\\ff[0] `` is one escaped identifier, not
    element 0 of an instance ``ff``. Data moving 0.05 ns before the 25 ns
    edge violates the 0.1 ns setup limit; data moving at 17 ns does not."""
    request = _stage(tmp_path, path_delay="0.4", stimulus=stimulus)
    top = tmp_path / "top.v"
    top.write_text(
        top.read_text().replace(
            "dfxr u2(.CLK(CLK), .D(n1)", "dfxr \\ff[0] (.CLK(CLK), .D(D)"
        )
    )
    sdf = tmp_path / "t.sdf"
    sdf.write_text(
        sdf.read_text()
        .replace("(INSTANCE u2)", r"(INSTANCE ff\[0\])")
        .replace(
            "(HOLD (posedge D) (posedge CLK) (0.4:0.5:0.6))",
            "(SETUPHOLD (posedge D) (posedge CLK) (0.1) (0.02))",
        )
    )
    report = _run(request, timing_checks=True)
    assert report["status"] == ("fail" if violation_count else "pass")
    block = _timing(report)
    assert (block["declared"], block["evaluated"], block["violation_count"]) == (
        1,
        1,
        violation_count,
    )
    assert [
        (v["instance"], v["violation"], v["limit_ns"], v["observed_ns"])
        for v in block["violations"]
    ] == [(r"ff\[0\]", "setup", 0.1, 0.05)] * violation_count


@SKIP_NO_ICARUS
@pytest.mark.parametrize(
    ("vector", "bit", "evaluated"),
    [
        ("", 4, False),
        ("[5:4]", 3, False),
        ("[5:4]", 4, True),
    ],
)
def test_bit_select_must_exist_on_the_cell_port(
    tmp_path: Path, vector: str, bit: int, evaluated: bool
) -> None:
    request = _stage(tmp_path, path_delay="0.4")
    cell = tmp_path / "dfxr.v"
    cell.write_text(cell.read_text().replace("input D", f"input {vector} D"))
    sdf = tmp_path / "t.sdf"
    sdf.write_text(sdf.read_text().replace("posedge D", rf"posedge D\[{bit}\]"))
    block = _timing(_run(request, timing_checks=True))
    assert (block["evaluated"], block["violation_count"]) == (
        int(evaluated),
        int(evaluated),
    )
    if not evaluated:
        assert block["unevaluated"][UNRESOLVED]["count"] == 1


@SKIP_NO_ICARUS
@pytest.mark.parametrize(
    ("entry", "stimulus", "clean_stimulus", "name", "count"), _KIND_CASES
)
def test_each_check_kind_has_a_violating_and_a_clean_case(
    tmp_path: Path,
    entry: str,
    stimulus: str,
    clean_stimulus: str,
    name: str,
    count: int,
) -> None:
    bad = _timing(
        _run(_stage(tmp_path, checks=entry, stimulus=stimulus), timing_checks=True)
    )
    assert [v["violation"] for v in bad["violations"]] == [name] * count
    assert (bad["evaluated"], bad["violation_count"]) == (1, count)
    assert bad["violations"][0]["limit_ns"] == (6.0 if name == "width" else 0.5)
    clean = entry.replace("(6)", _CLEAN_ENTRY["(6)"])
    good = _timing(
        _run(
            _stage(tmp_path / "clean", checks=clean, stimulus=clean_stimulus),
            timing_checks=True,
        )
    )
    assert (good["evaluated"], good["violation_count"], good["unevaluated"]) == (
        1,
        0,
        {},
    )


@SKIP_NO_ICARUS
def test_asserting_the_async_pin_is_not_a_removal_violation(tmp_path: Path) -> None:
    """Removal constrains the release only: reset asserted 0.4 ns after a
    clock edge, inside the removal limit, leaves the run clean."""
    request = _stage(
        tmp_path,
        checks="(RECREM (posedge RN) (posedge CLK) (0.5) (0.5))",
        stimulus="#3.4 RN = 0;",
    )
    report = _run(request, timing_checks=True)
    block = _timing(report)
    assert report["status"] == "pass"
    assert (block["evaluated"], block["violation_count"]) == (1, 0)


@SKIP_NO_ICARUS
def test_events_never_seen_is_not_a_clean_run(tmp_path: Path) -> None:
    """Zero violations with zero evaluated reads differently from a clean run."""
    report = _run(_stage(tmp_path, path_delay="0.4", stimulus=""), timing_checks=True)
    block = _timing(report)
    assert report["status"] == "pass"
    assert (block["declared"], block["evaluated"], block["violation_count"]) == (
        1,
        0,
        0,
    )
    assert block["unevaluated"][EVENTS_NEVER_SEEN]["count"] == 1


@SKIP_NO_ICARUS
def test_an_unresolvable_pin_is_listed_and_the_build_still_runs(tmp_path: Path) -> None:
    request = _stage(
        tmp_path, checks="(HOLD (posedge NOPE) (posedge CLK) (0.5)) (PERIOD CLK (10))"
    )
    report = _run(request, timing_checks=True)
    block = _timing(report)
    assert report["status"] == "pass"
    assert (block["declared"], block["evaluated"]) == (2, 0)
    assert block["unevaluated"][UNRESOLVED]["count"] == 1
    assert block["unevaluated"][UNSUPPORTED_CHECK]["count"] == 1
    assert "always" not in (tmp_path / "out" / f"{TIMING_CHECKS_MODULE}.v").read_text()


@SKIP_NO_ICARUS
@pytest.mark.parametrize(
    ("corner", "violations", "limit_ns"),
    [("min", 0, None), ("typ", 0, None), ("max", 1, 0.6)],
)
def test_limits_use_the_corner_and_the_ps_timescale(
    tmp_path: Path, corner: str, violations: int, limit_ns
) -> None:
    """A ``1ps`` file over ``ns`` models: data 0.5 ns after the edge meets
    the min and typ limits (0.4 and 0.5 ns) and violates the max one."""
    request = _stage(
        tmp_path,
        checks="(HOLD (posedge D) (posedge CLK) (400:500:600))",
        timescale="1ps",
        stimulus="#3.5 D = 1;",
    )
    report = _run(request, timing_checks=True, corner=corner)
    block = _timing(report)
    assert (block["evaluated"], block["violation_count"]) == (1, violations)
    assert report["status"] == ("fail" if violations else "pass")
    if violations:
        assert block["violations"][0]["limit_ns"] == limit_ns


@SKIP_NO_ICARUS
def test_option_off_writes_no_monitor_and_no_block(tmp_path: Path) -> None:
    report = _run(_stage(tmp_path, path_delay="0.4"))
    assert report["status"] == "pass"
    assert "timing_checks" not in report["environment"]["sdf"]
    assert not (tmp_path / "out" / f"{TIMING_CHECKS_MODULE}.v").exists()
    assert not (tmp_path / "out" / TIMING_CHECKS_LOG).exists()


# --------------------------------------------------------------------------- #
# Issue #12080: monitors that one clock event triggers together. Icarus keeps
# each instance's ports apart under ``-ginterconnect``, so those are the checks
# on one instance's ``CLK``.
# --------------------------------------------------------------------------- #

_SHARED_FLOPS = 4


def _stage_shared_clock(tmp_path: Path, *, width: str, stimulus: str) -> Path:
    """``_SHARED_FLOPS`` flops on one clock net, each with its own data bit
    and its own ``SETUP`` and ``WIDTH (negedge CLK)`` check, numbered in
    instance order. The clock falls at 5, 15, ... ns and rises at 10, 20,
    ... ns, so with data driven before 10 ns both checks of a flop first
    compare at that edge. ``stimulus`` drives ``D``; the bench ends 14 ns
    after it."""
    request = _stage(tmp_path)
    flops = range(_SHARED_FLOPS)
    vector = f"[{_SHARED_FLOPS - 1}:0]"
    instances = "".join(
        f"  dfxr u{k}(.CLK(CLK), .D(D[{k}]), .RN(RN), .Q(Q[{k}]));\n" for k in flops
    )
    _write(
        tmp_path / "top.v",
        "`timescale 1ns/1ps\n"
        f"module top(input CLK, input {vector} D, input RN, output {vector} Q);\n"
        f"{instances}endmodule\n",
    )
    _write(
        tmp_path / "tb.v",
        f"""`timescale 1ns/1ps
module tb;
  reg CLK, RN = 1; reg {vector} D = 0; wire {vector} Q;
  top dut(.CLK(CLK), .D(D), .RN(RN), .Q(Q));
  initial begin
    #5 CLK = 0;
    forever #5 CLK = ~CLK;
  end
  initial begin
    {stimulus}
    #14 $display("PASS");
    $finish;
  end
endmodule
""",
    )
    cells = "".join(
        f'  (CELL (CELLTYPE "dfxr") (INSTANCE u{k})\n'
        "    (TIMINGCHECK (SETUP D (posedge CLK) (0.5))"
        f" (WIDTH (negedge CLK) ({width}))))\n"
        for k in flops
    )
    _write(tmp_path / "t.sdf", _SDF % ("1ns", cells))
    return request


@SKIP_NO_ICARUS
def test_checks_sharing_a_clock_edge_each_log_their_own_id(tmp_path: Path) -> None:
    report = _run(
        _stage_shared_clock(tmp_path, width="4", stimulus="#2 D = 4'hf;"),
        timing_checks=True,
    )
    block = _timing(report)
    declared = 2 * _SHARED_FLOPS
    assert (block["declared"], block["evaluated"], block["violation_count"]) == (
        declared,
        declared,
        0,
    )
    assert block["unevaluated"] == {}
    log = (tmp_path / "out" / TIMING_CHECKS_LOG).read_text().splitlines()
    ids = [int(line.split()[1]) for line in log if line.startswith("E ")]
    assert sorted(ids) == list(range(1, declared + 1))


@SKIP_NO_ICARUS
def test_violations_in_one_time_step_keep_their_own_instance(tmp_path: Path) -> None:
    """Each data bit falls a different time before the 20 ns edge, so every
    setup violation there has its own separation, and every flop's 5 ns low
    pulses miss the 6 ns width limit at the edges at 10, 20 and 30 ns."""
    falls = " ".join(f"#{0.1 if k else 17.6} D[{k}] = 0;" for k in range(_SHARED_FLOPS))
    report = _run(
        _stage_shared_clock(tmp_path, width="6", stimulus=f"#2 D = 4'hf; {falls}"),
        timing_checks=True,
    )
    block = _timing(report)
    assert report["status"] == "fail"
    assert sorted(
        (v["instance"], v["violation"], v["observed_ns"], v["time_ns"])
        for v in block["violations"]
    ) == sorted(
        row
        for k in range(_SHARED_FLOPS)
        for row in (
            (f"u{k}", "setup", (_SHARED_FLOPS - k) / 10, 20.0),
            *((f"u{k}", "width", 5.0, time) for time in (10.0, 20.0, 30.0)),
        )
    )


# --------------------------------------------------------------------------- #
# cocotb bench, live.
# --------------------------------------------------------------------------- #


@SKIP_NO_ICARUS
@SKIP_NO_COCOTB
def test_cocotb_bench_reports_the_violation_with_its_test(tmp_path: Path) -> None:
    report = _run(
        _stage(tmp_path, bench="cocotb", path_delay="0.4"), timing_checks=True
    )
    block = _timing(report)
    assert report["status"] == "fail"
    assert block["violation_count"] >= 1
    (first, *_) = block["violations"]
    assert (first["check"], first["instance"], first["observed_ns"]) == (
        "HOLD",
        "u2",
        0.4,
    )
    assert (first["test"], first["seed"]) == ("holds", None)
    assert [test["name"] for test in report["tests"]] == ["holds", TIMING_CHECKS_TEST]


@SKIP_NO_ICARUS
@SKIP_NO_COCOTB
def test_cocotb_bench_is_clean_outside_the_window(tmp_path: Path) -> None:
    report = _run(
        _stage(tmp_path, bench="cocotb", path_delay="0.6"), timing_checks=True
    )
    assert report["status"] == "pass"
    assert (_timing(report)["violation_count"], _timing(report)["evaluated"]) == (0, 1)


@SKIP_NO_ICARUS
@SKIP_NO_COCOTB
def test_cocotb_violation_names_a_later_shorter_test(tmp_path: Path) -> None:
    request = _stage(
        tmp_path, bench="cocotb", checks="(HOLD (posedge D) (posedge CLK) (0.5))"
    )
    (tmp_path / "test_top.py").write_text("""\
import cocotb
from cocotb.triggers import Timer

@cocotb.test()
async def first_idle(dut):
    dut.CLK.value = 0
    dut.D.value = 0
    dut.RN.value = 0
    await Timer(100, unit="ns")

@cocotb.test()
async def second_drives(dut):
    await Timer(2, unit="ns")
    dut.CLK.value = 1
    await Timer(0.1, unit="ns")
    dut.D.value = 1
    await Timer(2, unit="ns")
""")
    report = _run(request, timing_checks=True)
    first, second, _ = report["tests"]
    assert first["sim_time_ns"] > second["sim_time_ns"]
    (violation,) = _timing(report)["violations"]
    assert violation["test"] == "second_drives"
