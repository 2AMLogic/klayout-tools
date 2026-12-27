"""The macro pin gap probe's own OpenROAD run (issue #11124).

``macro_gap_fields`` with ``run_openroad`` replaced: what the floorplan stage
entry carries when the probe's process finishes, dies, or is never launched.
The probe script and the report it is read into are in
``test_place_and_route_macro_gaps.py``.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from klayout_tools import place_and_route_macro_gap_probe as probe
from klayout_tools import place_and_route_macro_gaps
from klayout_tools._openroad_engine import OpenRoadResult
from klayout_tools.place_and_route_base import PlaceAndRouteError
from klayout_tools.place_and_route_macro_gaps import macro_gap_warnings
from test_place_and_route_macro_gaps import (
    _CHANNEL_WARNING,
    _ENGINE_LINES,
    _LIBRARY,
    _lef,
    _macro,
    _stack,
)


def _fields(
    monkeypatch,
    tmp_path,
    *,
    stage="floorplan",
    macros=None,
    stdout=_ENGINE_LINES,
    returncode=0,
    stderr="",
    raises=None,
    cell_library=_LIBRARY,
    library=None,
):
    """``macro_gap_fields`` with the probe's engine run replaced. Returns the
    fields and the script lines of each run."""
    runs = []

    def run_openroad(script_path, metrics_path, **kwargs):
        runs.append(Path(script_path).read_text(encoding="utf-8").splitlines())
        if raises is not None:
            raise raises
        return OpenRoadResult(returncode, stdout, stderr, {})

    monkeypatch.setattr(probe, "run_openroad", run_openroad)
    fields = probe.macro_gap_fields(
        stage,
        script_path=str(tmp_path / "pnr_top_floorplan.tcl"),
        checkpoint=str(tmp_path / "top_floorplan.odb"),
        liberty_paths=["std.lib"],
        macros=_stack() if macros is None else macros,
        route_layers=None,
        cell_library=cell_library,
        library=library,
        threads=1,
        timeout_s=None,
        engine_logs=[],
        repo_root=None,
    )
    return fields, runs


def test_no_probe_without_a_pin_on_an_edge(tmp_path, monkeypatch):
    lef = _lef(tmp_path / "blk.lef", {"inner": ("SIGNAL", [(5, 4, 6, 5)])})
    interior_only = [_macro("a", 0, 0, lef=lef, size=(20.0, 10.0))]

    for macros in ([], interior_only):
        fields, runs = _fields(monkeypatch, tmp_path, macros=macros)

        assert fields == {"macro_pin_gaps": None}
        assert runs == []


def test_probe_takes_the_library_override_signal_range(tmp_path, monkeypatch):
    _, runs = _fields(monkeypatch, tmp_path, library={"route_layers": "met1-met4"})

    (lines,) = runs
    assert "set_routing_layers -signal met1-met4" in lines
    assert f"read_db {tmp_path}/top_floorplan.odb" == lines[0]


def test_unverified_library_reports_the_edges_without_measuring(tmp_path, monkeypatch):
    fields, runs = _fields(monkeypatch, tmp_path, cell_library="some_other_lib")

    assert runs == []
    block = fields["macro_pin_gaps"]
    assert block["status"] == "unmeasured"
    assert block["reason"] == (
        "no verified signal routing range for cell_library 'some_other_lib'"
    )
    assert [gap["pin_count"] for gap in block["gaps"]] == [64, 32, 32]


@pytest.mark.parametrize(
    ("outcome", "reason"),
    [
        # A CRITICAL exits the engine past the script's own `catch`.
        (
            {
                "returncode": 1,
                "stdout": "KLT_MACRO_GAP_WIRED 0 0 32\n"
                "[CRITICAL ORD-2008] unknown master term type\n",
                "stderr": "Error: a trailer\n",
            },
            "the probe's OpenROAD run exited with code 1: "
            "[CRITICAL ORD-2008] unknown master term type",
        ),
        (
            {"returncode": 1, "stdout": "", "stderr": "[ERROR ORD-0007] no db\n"},
            "the probe's OpenROAD run exited with code 1: [ERROR ORD-0007] no db",
        ),
        # A crash prints no error line: the tail of stderr, else of stdout
        # without the probe's own records, stands in for one.
        (
            {"returncode": -11, "stdout": "Signal 11 received\n"},
            "the probe's OpenROAD run exited with code -11: Signal 11 received",
        ),
        (
            {"returncode": -6, "stdout": "banner\n", "stderr": "a\nb\n\n c\nd\n"},
            "the probe's OpenROAD run exited with code -6: b c d",
        ),
        # OpenROAD's crash handler: the stack trace is not the message.
        (
            {
                "returncode": -6,
                "stdout": "",
                "stderr": "  what():  no grid\nSignal 6 received\nStack trace:\n"
                " 0# main\n 1# __libc_start_main\n 2# _start\n",
            },
            "the probe's OpenROAD run exited with code -6: "
            "what():  no grid Signal 6 received",
        ),
        (
            {"returncode": -6, "stdout": "x" * 600},
            f"the probe's OpenROAD run exited with code -6: {'x' * 500}",
        ),
        (
            {"returncode": -25, "stdout": "KLT_MACRO_GAP_WIRED 0 0 32\n"},
            "the probe's OpenROAD run exited with code -25",
        ),
        # With no tagged line, the last bare `Error:` line is the cause.
        (
            {"returncode": 1, "stdout": "", "stderr": "Error: cannot read db\n"},
            "the probe's OpenROAD run exited with code 1: Error: cannot read db",
        ),
        (
            {"returncode": 1, "stdout": "Error: first\n", "stderr": "Error: last\n"},
            "the probe's OpenROAD run exited with code 1: Error: last",
        ),
        # A timeout or launch failure; the invocation record is dropped.
        (
            {
                "raises": PlaceAndRouteError(
                    "openroad x.tcl timed out after 5 seconds -- openroad "
                    "invocation: {}"
                )
            },
            "the probe's OpenROAD run failed: openroad x.tcl timed out after 5 seconds",
        ),
        (
            {"raises": OSError("disk full")},
            "the probe's OpenROAD run failed: disk full",
        ),
    ],
)
def test_a_probe_run_that_dies_costs_only_the_measurement(
    tmp_path, monkeypatch, capsys, outcome, reason
):
    fields, _ = _fields(monkeypatch, tmp_path, **outcome)

    block = fields["macro_pin_gaps"]
    assert (block["status"], block["reason"]) == ("unmeasured", reason)
    assert [gap["pin_count"] for gap in block["gaps"]] == [64, 32, 32]
    assert [edge["pin_count"] for edge in block["gaps"][0]["edges"]] == [32, 32]
    assert {gap["tracks"] for gap in block["gaps"]} == {None}
    (warning,) = macro_gap_warnings([fields])
    assert f"were not measured: {reason}." in warning
    assert capsys.readouterr().err == f"klt place-and-route: warning: {warning}\n"


@pytest.mark.parametrize("helper", [None, b"\xff"], ids=["missing", "not-utf-8"])
def test_an_unreadable_probe_helper_launches_no_run(tmp_path, monkeypatch, helper):
    if helper is not None:
        (tmp_path / "helper.tcl").write_bytes(helper)
    module = str(tmp_path / "helper.py")
    monkeypatch.setattr(place_and_route_macro_gaps, "__file__", module)

    fields, runs = _fields(monkeypatch, tmp_path)

    assert runs == []
    block = fields["macro_pin_gaps"]
    assert block["status"] == "unmeasured"
    assert block["reason"].startswith("the probe's OpenROAD run failed: ")
    assert [gap["pin_count"] for gap in block["gaps"]] == [64, 32, 32]


def test_a_run_that_fails_after_measuring_is_still_unmeasured(tmp_path, monkeypatch):
    fields, _ = _fields(monkeypatch, tmp_path, returncode=134)

    block = fields["macro_pin_gaps"]
    assert block["status"] == "unmeasured"
    assert [gap["tracks"] for gap in block["gaps"]] == [62, 32, 106]


def test_floorplan_stage_carries_the_report_and_announces_the_warning(
    tmp_path, monkeypatch, capsys
):
    fields, runs = _fields(monkeypatch, tmp_path)

    assert len(runs) == 1
    assert fields["macro_pin_gaps"]["undersized_count"] == 1
    assert capsys.readouterr().err == (
        f"klt place-and-route: warning: {_CHANNEL_WARNING}\n"
    )
    assert macro_gap_warnings([fields, {"name": "place"}]) == [_CHANNEL_WARNING]


def test_only_the_floorplan_stage_carries_the_field(tmp_path, monkeypatch, capsys):
    assert _fields(monkeypatch, tmp_path, stage="place") == ({}, [])
    assert capsys.readouterr().err == ""
    assert macro_gap_warnings([]) == []
    assert macro_gap_warnings([{"name": "floorplan"}]) == []
    assert macro_gap_warnings([{"macro_pin_gaps": None}]) == []
