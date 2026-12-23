"""A failed device-only leg is reported, not swallowed (issue #10787).

``_run_device_only_sim`` used to discard the leg's ``SimError``, so a run
whose third leg never ran printed ``device_only_status: "error"`` on every
row, said nothing about why, and exited 0. The failure now has the extracted
side's contract: a ``backend_failure`` record under its own side, the leg's
own ``testbenches[].sides.device_only`` evidence when it returned a report,
a stderr line, exit 4, and lost shards in ``unfinished[]``; each row's own
``status``/``delta_pct`` and the report's ``status`` are unchanged. Split out
of ``test_pex_async_device_only.py`` to keep that file under its size ceiling.
"""

# ruff: noqa: F811  (imported pytest fixtures are used as test arguments)

from __future__ import annotations

import argparse
import json
import os
import shlex

import pytest

from klayout_tools.cli import main
from klayout_tools.cli.pex_cmd import EXIT_ROW_ERRORED, _emit_report
from klayout_tools.cli.pex_text import _device_only_failure_summary
from klayout_tools.pex import run_pex
from klayout_tools.pex_sim_evidence import (
    device_only_failure,
    leg_failure,
    project_testbench_sides,
)
from klayout_tools.sim import SimError
from test_pex import (
    _DEVICE_ONLY_HARNESS,
    _async_inputs,
    _leg_report,
    _measurement,
    _write_harness,
    measure_reference,  # noqa: F401  (pytest fixture)
    resistor_layout,  # noqa: F401  (pytest fixture)
)
from test_pex_async_device_only import (
    _VALUE,
    _attach,
    _fake_leg_sim,
    _submit,
    _two_testbenches,
)

_CORNER = "tt/1.800V/27C"
_REFUSED = SimError("batch fleet refused the launch", code="batch_no_capacity")
_FAILED = {
    "severity": "error",
    "code": "batch_job_failed",
    "message": "batch job failed\non the runner",
}


def _cli(resistor_layout, *flags: str, fmt: str = "json") -> int:
    """``klt pex <layout> <flags> --deck sky130 --format <fmt>``. ``flags``
    come first: older argparse rejects a testbench that follows an option."""
    argv = ["pex", str(resistor_layout), *flags]
    return main([*argv, "--deck", "sky130", "--format", fmt])


def _leg_sim(monkeypatch, *, device_only):
    """A ``run_sim`` stub that tells the legs apart by the ``artifacts_dir``
    ``run_pex`` hands it (its basename is the side): schematic 1.0, extracted
    2.0, and ``device_only`` decides the third leg -- the report it returns,
    or the exception it raises."""
    import klayout_tools.pex as pex_module

    def _fake(request_path, **kwargs):
        side = os.path.basename(kwargs["artifacts_dir"])
        if side == "device-only":
            if isinstance(device_only, Exception):
                raise device_only
            return device_only
        return _leg_report(_VALUE[side])

    monkeypatch.setattr(pex_module, "run_sim", _fake)


def _collected(tmp_path, resistor_layout, monkeypatch, mode, *, device_only):
    """The three-leg report of a blocking run, or of an ``--attach`` that
    collects a healthy three-leg submit with ``_leg_sim`` installed."""
    if mode == "blocking":
        _leg_sim(monkeypatch, device_only=device_only)
        return run_pex(
            resistor_layout, [_async_inputs(tmp_path)], "sky130", device_only_leg=True
        )
    _fake_leg_sim(monkeypatch, [])
    request = _async_inputs(tmp_path)
    outdir, _ = _submit(tmp_path, resistor_layout, request, device_only_leg=True)
    _leg_sim(monkeypatch, device_only=device_only)
    return _attach(
        resistor_layout, request, outdir / "pex-submit.json", device_only_leg=True
    )


def _device_only_report(diagnostics: list[dict], environment: dict) -> dict:
    """A device-only `klt sim` response whose one corner produced no value."""
    return {
        "environment": environment,
        "corners": [
            {
                "corner_id": _CORNER,
                "status": "error",
                "measurements": [{**_measurement(None), "status": "error"}],
                "diagnostics": diagnostics,
            }
        ],
        "corner_count": 1,
        "measurements": [{"name": "vout"}],
    }


def _errored() -> dict:
    """One that keeps the job identity and the diagnostic `klt sim` classified."""
    return _device_only_report(
        [
            {"severity": "info", "code": "stepping", "message": "narration"},
            dict(_FAILED),
        ],
        {"engine": "ngspice", "remote": {"job_id": "job-device-only"}},
    )


def _lost() -> dict:
    """One whose shard never reported, so the leg is resumable."""
    return _device_only_report(
        [
            {
                "severity": "error",
                "code": "lost_shard",
                "message": "shard 1 never reported",
            }
        ],
        {
            "remote": {
                "resumable": True,
                "shard_map": "/tmp/art/batch-shards.json",
                "unfinished_shards": [{"index": 1, "job_id": "j2", "state": "pending"}],
            }
        },
    )


def _raised_line(testbench: str) -> str:
    return (
        "klt pex: no trustworthy device-only value for 1 of 1 delta rows; "
        f"the device-only leg of testbench '{testbench}' raised "
        "(stage submit, batch_no_capacity): batch fleet refused the launch"
    )


def _exit_code(report: dict) -> int:
    return _emit_report(argparse.Namespace(format="json", envelope_out=None), report)


# --------------------------------------------------------------------------- #
# A device-only `SimError`
# --------------------------------------------------------------------------- #


def test_blocking_device_only_sim_error_is_recorded_under_its_own_side(
    tmp_path, resistor_layout, monkeypatch
):
    _leg_sim(monkeypatch, device_only=_REFUSED)
    request = _async_inputs(tmp_path)

    report = run_pex(resistor_layout, [request], "sky130", device_only_leg=True)

    (row,) = report["delta"]
    assert (row["schematic_value"], row["extracted_value"]) == (1.0, 2.0)
    assert (row["delta_pct"], row["status"]) == (100.0, "pass")
    assert row["device_only_status"] == "error"
    assert "error" not in row
    assert (
        row["device_only_value"],
        row["representation_delta_pct"],
        row["parasitic_delta_pct"],
    ) == (None, None, None)
    assert (report["status"], report["passed"], report["errored"]) == ("pass", 1, 0)
    assert report["backend_failure"] == {
        "testbench": request,
        "side": "device-only",
        "message": "batch fleet refused the launch",
        "code": "batch_no_capacity",
    }
    (sides,) = [tb["sides"] for tb in report["testbenches"]]
    assert sorted(sides) == ["device_only", "extracted", "schematic"]
    assert sides["device_only"] is None
    assert sides["schematic"]["corners"][0]["produced_value"] is True
    assert sides["extracted"]["corners"][0]["produced_value"] is True
    assert report["unfinished"] == []


@pytest.mark.parametrize("fmt", ["json", "text"])
def test_cli_blocking_device_only_failure_exits_4_and_names_the_cause(
    tmp_path, resistor_layout, monkeypatch, capsys, fmt
):
    """One stderr line in either format, and exit 4, although the report's
    own ``status`` still grades only the two measured legs."""
    _leg_sim(monkeypatch, device_only=_REFUSED)
    request = _async_inputs(tmp_path)

    code = _cli(resistor_layout, request, "--device-only-leg", fmt=fmt)

    assert code == EXIT_ROW_ERRORED
    captured = capsys.readouterr()
    (line,) = captured.err.strip().splitlines()
    assert line == _raised_line(request)
    if fmt == "json":
        report = json.loads(captured.out)
        assert report["status"] == "pass"
        assert report["backend_failure"]["side"] == "device-only"
    else:
        assert "status: pass" in captured.out


def test_device_only_error_outranks_a_failing_row(capsys):
    """The exit code follows the rows, not ``status``: a run that reads
    ``fail`` still exits 4 when a row lacks its device-only value."""
    report = {
        "schema_version": 2,
        "status": "fail",
        "backend_failure": device_only_failure("tb.json", _REFUSED),
        "testbenches": [],
        "delta": [{"status": "fail", "device_only_status": "error"}],
    }

    assert _exit_code(report) == EXIT_ROW_ERRORED
    (line,) = capsys.readouterr().err.strip().splitlines()
    assert line == _raised_line("tb.json")


@pytest.mark.parametrize(
    ("failures", "recorded"),
    [
        ({(0, "device-only"), (1, "extracted")}, (1, "extracted")),
        ({(0, "extracted"), (1, "device-only")}, (0, "extracted")),
        ({(0, "device-only"), (1, "device-only")}, (0, "device-only")),
    ],
)
def test_backend_failure_gives_the_extracted_side_precedence_across_testbenches(
    tmp_path, resistor_layout, monkeypatch, failures, recorded
):
    """Whatever the testbench order, an extracted-side failure owns
    ``backend_failure``; among device-only failures the first is kept."""
    import klayout_tools.pex as pex_module

    legs = {"testbench": -1}

    def _fake(request_path, **kwargs):
        side = os.path.basename(kwargs["artifacts_dir"])
        if side == "schematic":
            legs["testbench"] += 1
        if (legs["testbench"], side) in failures:
            raise SimError(f"{side} leg failed", code="batch_no_capacity")
        return _leg_report(_VALUE[side])

    monkeypatch.setattr(pex_module, "run_sim", _fake)
    requests = _two_testbenches(tmp_path)

    report = run_pex(resistor_layout, requests, "sky130", device_only_leg=True)

    index, side = recorded
    assert report["backend_failure"] == {
        "testbench": requests[index],
        "side": side,
        "message": f"{side} leg failed",
        "code": "batch_no_capacity",
    }


# --------------------------------------------------------------------------- #
# A device-only leg that returned a report
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("mode", ["blocking", "attach"])
def test_device_only_report_with_errored_corners_keeps_its_evidence(
    tmp_path, resistor_layout, monkeypatch, mode
):
    """A leg that *returns* a report with errored corners used to lose its
    ``diagnostics[]`` and ``remote``; they now sit beside the other sides'."""
    report = _collected(
        tmp_path, resistor_layout, monkeypatch, mode, device_only=_errored()
    )

    (row,) = report["delta"]
    assert (row["status"], row["delta_pct"]) == ("pass", 100.0)
    assert row["device_only_status"] == "error"
    assert report["status"] == "pass"
    assert report["backend_failure"] is None
    (sides,) = [tb["sides"] for tb in report["testbenches"]]
    assert sides["device_only"] == {
        "environment": {"engine": "ngspice", "remote": {"job_id": "job-device-only"}},
        "corners": [
            {
                "corner_id": _CORNER,
                "status": "error",
                "diagnostics": _errored()["corners"][0]["diagnostics"],
                "produced_value": False,
            }
        ],
    }
    assert report["unfinished"] == []


def test_cli_device_only_errored_corners_exit_4_and_name_the_diagnostic(
    tmp_path, resistor_layout, monkeypatch, capsys
):
    _leg_sim(monkeypatch, device_only=_errored())
    request = _async_inputs(tmp_path)

    code = _cli(resistor_layout, request, "--device-only-leg")

    assert code == EXIT_ROW_ERRORED
    captured = capsys.readouterr()
    assert json.loads(captured.out)["status"] == "pass"
    (line,) = captured.err.strip().splitlines()
    assert line == (
        "klt pex: no trustworthy device-only value for 1 of 1 delta rows; "
        "first cause (device-only side, stage execute, batch_job_failed) "
        f"at corner {_CORNER} of testbench <outside repo>: "
        "batch job failed on the runner"
    )


@pytest.mark.parametrize("mode", ["blocking", "attach"])
def test_lost_device_only_shards_appear_in_unfinished(
    tmp_path, resistor_layout, monkeypatch, mode
):
    report = _collected(
        tmp_path, resistor_layout, monkeypatch, mode, device_only=_lost()
    )

    assert report["unfinished"] == [
        {
            "testbench": "00-request",
            "side": "device-only",
            "corner_ids": [_CORNER],
            "unfinished_shards": [{"index": 1, "job_id": "j2", "state": "pending"}],
            "resumable": True,
            "shard_map": "/tmp/art/batch-shards.json",
        }
    ]
    (row,) = report["delta"]
    assert (row["status"], row["device_only_status"]) == ("pass", "error")
    assert report["backend_failure"] is None


def test_healthy_device_only_leg_carries_the_same_evidence_as_the_other_sides(
    tmp_path, resistor_layout, monkeypatch
):
    report = _collected(
        tmp_path,
        resistor_layout,
        monkeypatch,
        "blocking",
        device_only=_leg_report(1.25),
    )

    sides = report["testbenches"][0]["sides"]
    assert sorted(sides) == ["device_only", "extracted", "schematic"]
    assert sides["device_only"]["corners"][0]["produced_value"] is True
    assert (report["delta"][0]["device_only_value"], report["status"]) == (1.25, "pass")


def test_without_the_leg_no_device_only_evidence_is_added(
    tmp_path, resistor_layout, monkeypatch
):
    _fake_leg_sim(monkeypatch, [])
    report = run_pex(resistor_layout, [_async_inputs(tmp_path)], "sky130")

    (sides,) = [tb["sides"] for tb in report["testbenches"]]
    assert sorted(sides) == ["extracted", "schematic"]
    assert report["backend_failure"] is None
    assert report["unfinished"] == []


# --------------------------------------------------------------------------- #
# `--measure-command`: the rule is the row's
# --------------------------------------------------------------------------- #


def test_cli_measure_command_null_device_only_value_exits_4(
    tmp_path, resistor_layout, measure_reference, monkeypatch, capsys
):
    """A caller-supplied command that returns no device-only value is the
    "returned a report with no value" case, so it exits 4 too."""
    command = " ".join(
        shlex.quote(part) for part in _write_harness(tmp_path, _DEVICE_ONLY_HARNESS)
    )
    monkeypatch.setenv("KLT_PEX_LOG", str(tmp_path / "sides.log"))
    monkeypatch.setenv("KLT_TEST_NULL", "1")

    code = _cli(
        resistor_layout,
        "--measure-command",
        command,
        "--reference-netlist",
        measure_reference,
        "--device-only-leg",
    )

    assert code == EXIT_ROW_ERRORED
    captured = capsys.readouterr()
    (row,) = json.loads(captured.out)["delta"]
    assert row["device_only_status"] == "error"
    (line,) = captured.err.strip().splitlines()
    assert line == (
        "klt pex: no trustworthy device-only value for 1 of 1 delta rows; "
        "no diagnostic was recorded for the device-only leg"
    )


# --------------------------------------------------------------------------- #
# The stderr line and the helpers, unit level
# --------------------------------------------------------------------------- #


def test_errored_rows_and_a_device_only_failure_each_print_their_line(capsys):
    """An extracted-side record keeps ``backend_failure`` even beside
    device-only rows with no value, so each cause gets its own line."""
    report = {
        "schema_version": 2,
        "status": "error",
        "backend_failure": leg_failure("tb.json", "extracted", _REFUSED),
        "testbenches": [],
        "delta": [
            {
                "status": "error",
                "error": {"side": "extracted", "stage": "execute", "message": "boom"},
            },
            {"status": "pass", "device_only_status": "error"},
        ],
    }

    assert _exit_code(report) == EXIT_ROW_ERRORED
    assert capsys.readouterr().err.strip().splitlines() == [
        "klt pex: 1 of 2 delta rows errored; first cause "
        "(extracted side, stage execute): boom",
        "klt pex: no trustworthy device-only value for 1 of 2 delta rows; "
        "no diagnostic was recorded for the device-only leg",
    ]


@pytest.mark.parametrize("status", [None, "skipped", "fail", "pass"])
def test_rows_that_were_skipped_or_kept_a_device_only_value_do_not_fail_the_run(
    status,
):
    row = {} if status is None else {"device_only_status": status}
    report = {"delta": [row], "backend_failure": None, "testbenches": []}

    assert _device_only_failure_summary(report) is None


def test_project_testbench_sides_adds_the_device_only_side_only_under_the_flag():
    schematic, extracted = {"corners": []}, {"corners": []}
    device_only = {
        "corners": [],
        "environment": {"remote": {"job_id": "job-device-only"}},
    }
    two = ["extracted", "schematic"]

    assert sorted(project_testbench_sides(schematic, extracted)["sides"]) == two
    assert (
        sorted(project_testbench_sides(schematic, extracted, device_only)["sides"])
        == two
    )
    flagged = project_testbench_sides(schematic, extracted, device_only_leg=True)
    assert sorted(flagged["sides"]) == ["device_only", *two]
    assert flagged["sides"]["device_only"] is None
    returned = project_testbench_sides(
        schematic, extracted, device_only, device_only_leg=True
    )
    assert returned["sides"]["device_only"] == {
        "environment": {"remote": {"job_id": "job-device-only"}},
        "corners": [],
    }


def test_device_only_failure_record_carries_the_code_or_none():
    assert device_only_failure("tb.json", _REFUSED) == {
        "testbench": "tb.json",
        "side": "device-only",
        "message": "batch fleet refused the launch",
        "code": "batch_no_capacity",
    }
    assert device_only_failure("tb.json", SimError("unclassified"))["code"] is None
