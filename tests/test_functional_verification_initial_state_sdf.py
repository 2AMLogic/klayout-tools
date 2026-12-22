"""Power-up state and SDF annotation on the same Icarus build.

The cocotb-path tests stub the runner; the Verilog-bench form (issue #9111)
runs a real marker bench and needs only `iverilog`/`vvp`.
"""

from __future__ import annotations

import hashlib
import json
import shutil
from pathlib import Path

import pytest

from helpers.tool_probes import SKIP_NO_ICARUS as needs_icarus
from klayout_tools.functional_verification import (
    FunctionalVerificationError,
    run_functional_verification,
)
from test_functional_verification_check import _check, _forbid_simulation
from test_functional_verification_initial_state import (
    EXAMPLE_DIR,
    _request,
    _SeedRecordingRunner,
    _state,
    _stub,
    needs_real_toolchain,
)

DUT = "klt_sdf_dut_wrapper.klt_sdf_dut"
ESCAPED_FLOP = r"\g[0].sub.ff"
ESCAPED_SDF_NAME = r"g\[0\]\.sub\.ff"
ALIAS = "g_0__sub_ff_klt1"

SDF = """\
(DELAYFILE (SDFVERSION "3.0") (DESIGN "top") (DIVIDER .) (TIMESCALE 1ns)
  (CELL (CELLTYPE "top") (INSTANCE) (DELAY (ABSOLUTE
    (INTERCONNECT d_free {instance}.D ({triple}) ({triple}))))))
""".strip()


def _stage(tmp_path, initial_state, *, escaped=False, delay=3):
    shutil.copyfile(EXAMPLE_DIR / "cell_models.v", tmp_path / "models.v")
    netlist = (EXAMPLE_DIR / "netlist.v").read_text()
    if escaped:
        netlist = netlist.replace(" f_free ", f" {ESCAPED_FLOP} ")
        netlist = netlist.replace("  input clk;", "  wire g_0__sub_ff;\n  input clk;")
    (tmp_path / "net.v").write_text(netlist)
    (tmp_path / "test_tb.py").write_text("# stub\n")
    sdf = SDF.format(
        instance=ESCAPED_SDF_NAME if escaped else "f_free",
        triple=f"{delay}:{delay}:{delay}",
    )
    (tmp_path / "route.sdf").write_text(sdf)
    return _request(tmp_path, initial_state, sdf={"file": "route.sdf"})


def _shim(tmp_path):
    return (tmp_path / ".klt/functional-verification/klt_initial_state.v").read_text()


class _PerSeedLogRunner(_SeedRecordingRunner):
    def __init__(self, transcripts):
        super().__init__()
        self.transcripts = iter(transcripts)

    def test(self, **kwargs):
        self.extra_test_log = next(self.transcripts)
        super().test(**kwargs)


def test_build_once_and_drive_both_seeds(tmp_path, monkeypatch):
    request = _stage(tmp_path, _state(seeds=[11, -5]))
    runner = _SeedRecordingRunner()
    _stub(monkeypatch, runner)
    report = run_functional_verification(request)
    build = runner.build_kwargs
    assert build["build_args"] == [
        "-gspecify",
        "-ginterconnect",
        "-s",
        "klt_sdf_annotate",
        "-T",
        "typ",
        "-s",
        "klt_initial_state",
    ]
    assert build["hdl_toplevel"] == "klt_sdf_dut_wrapper"
    assert [call["plusargs"] for call in runner.test_calls] == [
        ["+klt_init_seed=11"],
        ["+klt_init_seed=-5"],
    ]
    text = _shim(tmp_path)
    assert f"force {DUT}.f_rst.D = klt_bit_0;" in text
    assert f"release {DUT}.f_rst.D;" in text
    assert f"@(negedge {DUT}.clk);" in text
    first_log = Path(runner.test_calls[0]["log_file"])
    assert not first_log.with_name("test_icarus.log").exists()
    assert report.local_paths["test_log"] == str(first_log)
    assert (
        report["environment"]["test_log"]["sha256"]
        == "sha256:" + hashlib.sha256(first_log.read_bytes()).hexdigest()
    )
    assert report["environment"]["sdf"]["annotated"]
    assert [r["seed"] for r in report["environment"]["initial_state"]["runs"]] == [
        11,
        -5,
    ]
    assert [t["initial_state_seed"] for t in report["tests"]] == [11, -5]


def test_x_mode_uses_one_run(tmp_path, monkeypatch):
    request = _stage(tmp_path, {"mode": "x", "netlist": "net.v"})
    runner = _SeedRecordingRunner()
    _stub(monkeypatch, runner)
    report = run_functional_verification(request)
    assert [call["plusargs"] for call in runner.test_calls] == [[]]
    assert f"force {DUT}.f_rst.D = 1'bx;" in _shim(tmp_path)
    assert report["environment"]["initial_state"]["seeds"] == []
    assert report["environment"]["sdf"]["annotated"]


def test_without_sdf_uses_original_top(tmp_path, monkeypatch):
    _stage(tmp_path, _state())
    _stub(monkeypatch, _SeedRecordingRunner())
    run_functional_verification(_request(tmp_path, _state()))
    text = _shim(tmp_path)
    assert "force top.f_free.D = klt_bit_1;" in text
    assert "release top.f_free.D;" in text
    assert "@(posedge top.clk);" in text


def test_later_seed_annotation_error_fails_run(tmp_path, monkeypatch):
    request = _stage(tmp_path, _state(seeds=[11, -5]))
    runner = _PerSeedLogRunner(
        ["", "SDF ERROR: route.sdf:9: Unable to match ModPath D -> Q\n"]
    )
    _stub(monkeypatch, runner)
    with pytest.raises(FunctionalVerificationError, match="Unable to match ModPath"):
        run_functional_verification(request)


def test_benign_drops_count_build_and_first_run(tmp_path, monkeypatch):
    request = _stage(tmp_path, _state(seeds=[11, -5]))
    warning = "SDF WARNING: route.sdf:7: TIMINGCHECK not supported.\n"
    runner = _PerSeedLogRunner([warning, warning])
    runner.extra_build_log = warning
    _stub(monkeypatch, runner)
    report = run_functional_verification(request)
    dropped = report["environment"]["sdf"]["dropped"]
    assert dropped.keys() == {"timingcheck"}
    assert dropped["timingcheck"]["count"] == 2


#: `SDF` with two `TIMINGCHECK` sections beside its `INTERCONNECT`: the class
#: issue #10257 counts from the SDF text rather than from the transcripts.
TIMINGCHECK_SDF = SDF.format(instance="f_free", triple="3:3:3").replace(
    "(DELAY (ABSOLUTE",
    "(TIMINGCHECK (SETUP D (posedge CLK) (1:1:1)))\n"
    "  (TIMINGCHECK (HOLD D (posedge CLK) (1:1:1)))\n"
    "  (DELAY (ABSOLUTE",
)

#: Issue #10257's corruption, the #1136 shape: one intact warning, then one
#: an interleaved cocotb log line cut after the locator.
_SPLICED_WARNING = (
    "SDF WARNING: route.sdf:7: TIMINGCHECK not supported.\n"
    "SDF WARNING: route.sdf:   700.00ns INFO     cocotb.regression   x passed\n"
)


def test_timingcheck_count_is_the_sdfs_once_across_spliced_seed_logs(
    tmp_path, monkeypatch
):
    """Each seed's transcript shows one of the SDF's two `TIMINGCHECK`
    sections cut by an interleaved cocotb log line. Counted from the
    transcripts the build reported 1 (issue #10257); the count is the SDF's
    own, once however many seeds ran."""
    request = _stage(tmp_path, _state(seeds=[11, -5]))
    (tmp_path / "route.sdf").write_text(TIMINGCHECK_SDF)
    _stub(monkeypatch, _PerSeedLogRunner([_SPLICED_WARNING, _SPLICED_WARNING]))

    report = run_functional_verification(request)

    dropped = report["environment"]["sdf"]["dropped"]
    assert dropped.keys() == {"timingcheck"}
    assert dropped["timingcheck"]["count"] == 2


def test_later_seed_error_beside_spliced_warnings_fails_with_the_sdf_count(
    tmp_path, monkeypatch
):
    """Each seed is still scanned for an actionable diagnostic, and the
    refusal accounts every section the SDF carried."""
    request = _stage(tmp_path, _state(seeds=[11, -5]))
    (tmp_path / "route.sdf").write_text(TIMINGCHECK_SDF)
    _stub(
        monkeypatch,
        _PerSeedLogRunner(
            [
                _SPLICED_WARNING,
                _SPLICED_WARNING
                + "SDF ERROR: route.sdf:9: Unable to match ModPath D -> Q\n",
            ]
        ),
    )

    with pytest.raises(
        FunctionalVerificationError, match="Unable to match ModPath"
    ) as excinfo:
        run_functional_verification(request)

    assert excinfo.value.details["sdf"]["dropped"]["timingcheck"]["count"] == 2


#: A self-checking marker bench for the same netlist. The power-up drive
#: releases `D` at the end of the first full clock cycle (20 ns); the bench
#: then steps the routed `D` net of the free flop and samples the cell pin
#: 1 ns and 4 ns after each edge, so a 3 ns route delay reads `01 10` and an
#: undelayed net `11 00`.
TB_DELAY = """\
`timescale 1ns/1ps
module tb;
  reg clk = 0;
  reg rst_n = 1;
  reg d_rst = 0;
  reg d_free = 0;
  wire q_rst, q_free;
  reg [3:0] samples;
  top dut (clk, rst_n, d_rst, d_free, q_rst, q_free);
  always #5 clk = ~clk;
  initial begin
    #22;
    // LATE_DIAGNOSTIC
    d_free = 1; #1; samples[3] = dut.FLOP.D; #3; samples[2] = dut.FLOP.D;
    d_free = 0; #1; samples[1] = dut.FLOP.D; #3; samples[0] = dut.FLOP.D;
    case (samples)
      4'b0110:  $display("tb: PASS delayed");
      4'b1100:  $display("tb: PASS immediate");
      default:  $display("tb: FAIL samples=%b", samples);
    endcase
    $finish;
  end
endmodule
"""

#: `TB_DELAY` printing an Icarus-shaped annotation error, but only in a run
#: whose seeded `q_free` came up 0 (seed 3; seed 1 comes up 1) -- so the
#: diagnostic sits in a *later* seed's transcript alone.
TB_LATE_ERROR = TB_DELAY.replace(
    "    // LATE_DIAGNOSTIC\n",
    "    if (q_free === 1'b0)\n"
    '      $display("SDF ERROR: route.sdf:9: Unable to match ModPath D -> Q");\n',
)


def _stage_bench(
    tmp_path,
    initial_state,
    *,
    escaped=False,
    delay=3,
    marker="delayed",
    bench=TB_DELAY,
):
    """The staged fixture behind a marker bench ``tb`` nesting ``top`` as
    ``dut``, expecting the given bench marker (``delayed``/``immediate``).
    A Verilog bench has no ``options.timescale``, so only the HDL can supply
    the unit a delayed module needs: the cell models declare it, and the
    netlist -- which the gate-level parser admits only without a directive --
    inherits it from them, first in ``sources``."""
    models = "`timescale 1ns/1ps\n" + (EXAMPLE_DIR / "cell_models.v").read_text()
    netlist = (EXAMPLE_DIR / "netlist.v").read_text()
    if escaped:
        netlist = netlist.replace(" f_free ", f" {ESCAPED_FLOP} ")
        netlist = netlist.replace("  input clk;", "  wire g_0__sub_ff;\n  input clk;")
    (tmp_path / "models.v").write_text(models)
    (tmp_path / "net.v").write_text(netlist)
    # The bench names the flop as the netlist does -- its escaped original --
    # and the annotation's own rewrite renames both consistently.
    flop = ESCAPED_FLOP + " " if escaped else "f_free"
    (tmp_path / "tb.v").write_text(bench.replace("FLOP", flop))
    (tmp_path / "route.sdf").write_text(
        SDF.format(
            instance=ESCAPED_SDF_NAME if escaped else "f_free",
            triple=f"{delay}:{delay}:{delay}",
        )
    )
    doc = {
        "engine": "icarus",
        "sources": ["models.v", "net.v", "tb.v"],
        "hdl_toplevel": "top",
        "testbench": {
            "verilog_top": "tb",
            "pass_marker": f"tb: PASS {marker}",
            "fail_marker": "tb: FAIL",
            "dut_instance": "tb.dut",
        },
        "options": {
            "initial_state": initial_state,
            "sdf": {"file": "route.sdf"},
        },
    }
    path = tmp_path / "request.json"
    path.write_text(json.dumps(doc))
    return str(path)


@needs_icarus
@pytest.mark.parametrize(
    "escaped, delay, marker, instance",
    [
        (False, 3, "delayed", "f_free"),
        (True, 3, "delayed", ALIAS),
        (False, 0, "immediate", "f_free"),
        (True, 0, "immediate", ALIAS),
    ],
    ids=["ordinary", "renamed", "zero_delay_control", "zero_delay_control_renamed"],
)
def test_verilog_bench_released_pin_keeps_the_annotated_delay(
    tmp_path, escaped, delay, marker, instance
):
    request = _stage_bench(
        tmp_path, _state(seeds=[1, 2]), escaped=escaped, delay=delay, marker=marker
    )
    report = run_functional_verification(request)
    assert report["status"] == "pass", report["tests"]
    assert report["test_count"] == 2
    assert report["environment"]["sdf"]["annotated"] is True
    assert report["environment"]["sdf"].get("renamed", []) == (
        [{"from": "g[0].sub.ff", "to": ALIAS}] if escaped else []
    )
    state = report["environment"]["initial_state"]
    assert (state["seeds"], state["state_elements"], state["d_nets"]) == ([1, 2], 2, 2)
    assert [(run["seed"], run["status"]) for run in state["runs"]] == [
        (1, "pass"),
        (2, "pass"),
    ]
    text = _shim(tmp_path)
    assert f"force tb.dut.{instance}.D = klt_bit_1;" in text
    assert f"release tb.dut.{instance}.D;" in text
    assert "@(negedge tb.dut.clk);" in text
    for seed in (1, 2):
        log = (
            tmp_path
            / ".klt/functional-verification"
            / (f"test_icarus_init_seed{seed}.log")
        )
        assert f"tb: PASS {marker}" in log.read_text()


@needs_icarus
def test_verilog_bench_annotation_error_in_a_later_seed_fails_the_run(tmp_path):
    request = _stage_bench(tmp_path, _state(seeds=[1, 3]), bench=TB_LATE_ERROR)
    with pytest.raises(FunctionalVerificationError, match="Unable to match ModPath"):
        run_functional_verification(request)
    logs = [
        (
            tmp_path
            / ".klt/functional-verification"
            / f"test_icarus_init_seed{seed}.log"
        ).read_text()
        for seed in (1, 3)
    ]
    assert ["SDF ERROR" in log for log in logs] == [False, True]


@needs_icarus
def test_verilog_bench_reports_every_timingcheck_section(tmp_path):
    """A Verilog bench runs a plain `vvp` with no Python sharing its stdout,
    so its transcript is never spliced; the count still comes from the SDF
    and is this run path's too, once per build across both seeds."""
    request = _stage_bench(tmp_path, _state(seeds=[1, 2]))
    (tmp_path / "route.sdf").write_text(TIMINGCHECK_SDF)

    report = run_functional_verification(request)

    assert report["status"] == "pass", report["tests"]
    assert report["environment"]["sdf"]["dropped"]["timingcheck"]["count"] == 2


def test_offline_check_detects_only_sdf_drift(tmp_path, monkeypatch, capsys):
    request = Path(_stage(tmp_path, _state()))
    _stub(monkeypatch, _SeedRecordingRunner())
    report = tmp_path / "report.json"
    report.write_text(json.dumps(run_functional_verification(str(request))))
    _forbid_simulation(monkeypatch)
    assert _check(request, report, capsys, 0) == {}
    sdf = tmp_path / "route.sdf"
    sdf.write_text(sdf.read_text().replace("3:3:3", "4:4:4"))
    assert _check(request, report, capsys, 3).keys() == {"provenance.sdf_sha256"}


PROBE = """\
import cocotb
from cocotb.clock import Clock
from cocotb.triggers import Timer

@cocotb.test()
async def measure(dut):
    pin = dut.klt_sdf_dut.FLOP.D
    dut.rst_n.value = 1
    dut.d_free.value = 0
    dut.d_rst.value = 0
    cocotb.start_soon(Clock(dut.clk, 10, unit="ns").start())
    await Timer(17, unit="ns")
    state = str(dut.q_free.value)
    await Timer(5, unit="ns")
    transitions = []
    for value in (1, 0):
        dut.d_free.value = value
        await Timer(1, unit="ns")
        early = str(pin.value)
        await Timer(3, unit="ns")
        transitions.append(early + str(pin.value))
    with open("observed.txt", "a") as measurements:
        print(state, *transitions, file=measurements)
"""


@needs_real_toolchain
@pytest.mark.parametrize(
    "escaped, delay, transitions",
    [(False, 3, "01 10"), (True, 3, "01 10"), (True, 0, "11 00")],
    ids=["ordinary", "renamed", "zero_delay_control"],
)
def test_released_pin_retains_annotated_delay(tmp_path, escaped, delay, transitions):
    request = _stage(tmp_path, _state(seeds=[1, 2, 3]), escaped=escaped, delay=delay)
    instance = ALIAS if escaped else "f_free"
    (tmp_path / "test_tb.py").write_text(PROBE.replace("FLOP", instance))
    report = run_functional_verification(request)
    assert report["status"] == "pass", report["tests"]
    assert report["environment"]["sdf"]["annotated"]
    assert report["environment"]["initial_state"]["seeds"] == [1, 2, 3]
    if escaped:
        assert report["environment"]["sdf"]["renamed"] == [
            {"from": "g[0].sub.ff", "to": ALIAS}
        ]
    text = _shim(tmp_path)
    assert f"force {DUT}.{instance}.D = klt_bit_1;" in text
    assert f"release {DUT}.{instance}.D;" in text
    observed = tmp_path / ".klt/functional-verification/observed.txt"
    assert observed.read_text().splitlines() == [
        f"{bit} {transitions}" for bit in (1, 1, 0)
    ]
