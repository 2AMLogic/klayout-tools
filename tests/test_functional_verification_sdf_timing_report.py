"""Issue #10915: ``environment.sdf.timing_checks`` and the verdict, from a log the
``klt_sdf_timing_checks`` monitors wrote.

The fixtures are ``test_functional_verification_sdf_timing_monitors``'s; the
cocotb path here runs through a stubbed runner that writes the log a real
``vvp`` would have appended.
"""

from __future__ import annotations

import json
import os
from dataclasses import replace
from pathlib import Path

import pytest

from helpers.cocotb_fakes import FakeCocotbRunner
from klayout_tools.functional_verification import (
    FunctionalVerificationError,
    run_functional_verification,
)
from klayout_tools.functional_verification_sdf_timing_monitors import (
    EVENTS_NEVER_SEEN,
    TIMING_CHECKS_LOG,
    TIMING_CHECKS_MODULE,
    _Declared,
    _Pin,
)
from klayout_tools.functional_verification_sdf_timing_report import (
    TIMING_CHECKS_TEST,
    sdf_timing_checks_verdict,
)
from test_functional_verification import _stub_runner
from test_functional_verification_sdf_timing_monitors import _stage, _timing

# --------------------------------------------------------------------------- #
# The report and the verdict, from a log the monitors could have written.
# --------------------------------------------------------------------------- #


def _report(tmp_path: Path, log: str):
    check = _Pin("posedge", "D"), _Pin("posedge", "CLK")
    plan = (
        replace(
            _Declared(1, "HOLD", "top", "", pins=check, limits_fs=(500_000,)),
            refs=("tb.dut.D", "tb.dut.CLK"),
        ),
    )
    (tmp_path / "out").mkdir(exist_ok=True)
    (tmp_path / "out" / TIMING_CHECKS_LOG).write_text(log, encoding="utf-8")
    report = {
        "status": "pass",
        "test_count": 1,
        "passed_count": 1,
        "failed_count": 0,
        "tests": [{"name": "tb", "status": "passed", "sim_time_ns": None}],
        "environment": {"sdf": {"annotated": True}},
    }
    return {
        "timing_checks_plan": (plan, str(tmp_path / "out" / TIMING_CHECKS_LOG))
    }, report


def _verdict(sdf, report, specs=({"seed": None},)):
    return sdf_timing_checks_verdict(sdf, report, specs, bench="tb", repo_root=None)


def test_verdict_fails_the_run_on_a_violation(tmp_path: Path) -> None:
    sdf, report = _report(tmp_path, "RUN 0\nE 1 5000000\nV 1 0 400000 15000000\n")
    assert _verdict(sdf, report)
    assert (report["status"], report["test_count"], report["failed_count"]) == (
        "fail",
        2,
        1,
    )
    failed = report["tests"][-1]
    assert failed["name"] == TIMING_CHECKS_TEST
    assert failed["error_type"] == "SdfTimingCheckViolation"
    assert "1 SDF timing check violation(s)" in failed["error_message"]
    block = report["environment"]["sdf"]["timing_checks"]
    assert (block["declared"], block["evaluated"], block["violation_count"]) == (
        1,
        1,
        1,
    )
    assert block["violations"] == [
        {
            "check": "HOLD",
            "instance": "",
            "pins": ["posedge D", "posedge CLK"],
            "violation": "hold",
            "limit_ns": 0.5,
            "observed_ns": 0.4,
            "time_ns": 15.0,
            "seed": None,
            "test": "tb",
        }
    ]
    assert block["unevaluated"] == {} and block["violations_truncated"] is False


def test_verdict_without_violations_only_adds_the_block(tmp_path: Path) -> None:
    sdf, report = _report(tmp_path, "RUN 0\nE 1 5000000\n")
    assert not _verdict(sdf, report)
    assert (report["status"], report["failed_count"], len(report["tests"])) == (
        "pass",
        0,
        1,
    )
    assert _timing(report)["evaluated"] == 1


def test_a_check_whose_events_never_meet_is_unevaluated_not_clean(
    tmp_path: Path,
) -> None:
    sdf, report = _report(tmp_path, "RUN 0\n")
    _verdict(sdf, report)
    block = _timing(report)
    assert (block["declared"], block["evaluated"], block["violation_count"]) == (
        1,
        0,
        0,
    )
    assert block["unevaluated"] == {
        EVENTS_NEVER_SEEN: {
            "count": 1,
            "checks": [
                {"check": "HOLD", "instance": "", "pins": ["posedge D", "posedge CLK"]}
            ],
            "truncated": False,
        }
    }


def test_verdict_is_a_no_op_when_the_option_is_off(tmp_path: Path) -> None:
    report = {"status": "pass", "tests": []}
    assert not _verdict(None, report) and not _verdict({}, report)
    assert report == {"status": "pass", "tests": []}


def test_a_missing_log_is_an_error(tmp_path: Path) -> None:
    sdf = {"timing_checks_plan": ((), str(tmp_path / "out" / "missing.log"))}
    with pytest.raises(FunctionalVerificationError, match="wrote no log"):
        _verdict(sdf, {"environment": {"sdf": {}}, "tests": []})


def test_seed_runs_are_attributed_by_their_run_line(tmp_path: Path) -> None:
    log = "RUN 0\nV 1 0 100000 1000000\nRUN 1\nE 1 2000000\nV 1 0 200000 3000000\n"
    sdf, report = _report(tmp_path, log)
    report["tests"] += [
        {"name": "tb", "status": "passed", "initial_state_seed": 3},
        {"name": "tb", "status": "passed", "initial_state_seed": 5},
    ]
    _verdict(sdf, report, ({"seed": 3}, {"seed": 5}))
    violations = _timing(report)["violations"]
    assert [v["seed"] for v in violations] == [3, 5]
    assert [v["time_ns"] for v in violations] == [1.0, 3.0]


@pytest.mark.parametrize(
    ("log", "message"),
    [
        ("RUN 0\n", "expected evidence for 2 simulation run"),
        ("RUN 0\nRUN 9\n", "unrecognized run evidence"),
        ("RUN 0\nRUN 0\n", "unrecognized run evidence"),
        ("V 1 0 10 10\nRUN 0\n", "record before first RUN"),
        ("RUN 0\nV 1 0 10\nRUN 1\n", "invalid record"),
    ],
)
def test_incomplete_or_unrecognized_run_evidence_is_an_error(
    tmp_path: Path, log: str, message: str
) -> None:
    sdf, report = _report(tmp_path, log)
    with pytest.raises(FunctionalVerificationError, match=message):
        _verdict(sdf, report, ({"seed": 3}, {"seed": 5}))


def test_long_violation_lists_are_capped_with_a_flag(tmp_path: Path) -> None:
    sdf, report = _report(tmp_path, "RUN 0\n" + "V 1 0 1 1\n" * 60)
    _verdict(sdf, report)
    block = _timing(report)
    assert (
        block["violation_count"],
        len(block["violations"]),
        block["violations_truncated"],
    ) == (
        60,
        50,
        True,
    )
    # The failed test's message counts every violation, not just the listed.
    message = report["tests"][-1]["error_message"]
    assert message.startswith("60 SDF timing check violation(s)")
    assert message.endswith("; and 57 more")


# --------------------------------------------------------------------------- #
# The cocotb path, with a stubbed runner standing in for the simulator.
# --------------------------------------------------------------------------- #


class _LoggingRunner(FakeCocotbRunner):
    """Writes the monitor log a real ``vvp`` would have appended."""

    def __init__(self, results_xml_text, log: str) -> None:
        super().__init__(results_xml_text)
        self.log = log

    def build(self, **kwargs):
        super().build(**kwargs)
        (Path(kwargs["build_dir"]) / "sim.vvp").write_text(
            ":vpi_time_precision - 12;\n"
        )

    def test(self, **kwargs):
        super().test(**kwargs)
        if "+klt_sdf_timing_run=0" not in kwargs["plusargs"]:
            return
        with open(
            os.path.join(kwargs["test_dir"], TIMING_CHECKS_LOG), "a", encoding="utf-8"
        ) as handle:
            handle.write(self.log)


_PASSING_XML = """\
<testsuites name="results"><testsuite name="all" package="all">
<testcase name="test_gcd_known_pairs" classname="test_top"><properties>
<property name="sim_time_unit" value="ns" />
<property name="sim_time_start" value="0.0" />
<property name="sim_time_stop" value="520.0" />
<property name="sim_time_duration" value="520.0" />
</properties></testcase>
</testsuite></testsuites>
"""


def _stubbed(tmp_path: Path, monkeypatch, log: str, **sdf_options):
    _stage(tmp_path, bench="cocotb", checks="(HOLD (posedge D) (posedge CLK) (0.5))")
    request = tmp_path / "request.json"
    doc = json.loads(request.read_text())
    doc["options"]["sdf"].update(sdf_options)
    request.write_text(json.dumps(doc))
    runner = _LoggingRunner(_PASSING_XML, log)
    _stub_runner(monkeypatch, runner)
    return runner, run_functional_verification(
        str(request), output_dir=str(tmp_path / "out")
    )


def test_cocotb_path_builds_the_monitor_root_and_fails_on_violation(
    tmp_path: Path, monkeypatch
) -> None:
    runner, report = _stubbed(
        tmp_path, monkeypatch, "RUN 0\nV 1 0 0 100000\n", timing_checks=True
    )
    assert runner.build_kwargs["sources"][-1].endswith(f"{TIMING_CHECKS_MODULE}.v")
    assert runner.build_kwargs["hdl_toplevel"] == "klt_sdf_dut_wrapper"
    assert runner.test_kwargs["plusargs"] == [
        "+klt_sdf_timing_run=0",
        "+klt_sdf_timing_tick_fs=1000",
    ]
    monitor = Path(runner.build_kwargs["sources"][-1]).read_text(encoding="utf-8")
    assert "always @(posedge klt_sdf_dut_wrapper.klt_sdf_dut.D) begin" in monitor
    assert report["status"] == "fail"
    assert report["tests"][-1]["name"] == TIMING_CHECKS_TEST
    assert _timing(report)["violations"][0]["test"] == "test_gcd_known_pairs"


def test_cocotb_path_is_unchanged_when_the_option_is_off(
    tmp_path: Path, monkeypatch
) -> None:
    runner, report = _stubbed(tmp_path, monkeypatch, "")
    assert "timing_checks" not in report["environment"]["sdf"]
    assert report["status"] == "pass"
    assert not any(
        str(s).endswith(f"{TIMING_CHECKS_MODULE}.v")
        for s in runner.build_kwargs["sources"]
    )
