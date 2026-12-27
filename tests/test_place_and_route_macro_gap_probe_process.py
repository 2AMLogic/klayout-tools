"""A macro pin gap probe process that stops part-way (issue #11124).

``macro_gap_fields`` through the real ``run_openroad`` and its retained logs,
with a stand-in ``openroad`` executable on ``PATH``: what survives a timeout,
a record cut off mid-write and a crash that prints no error line.
"""

from __future__ import annotations

import os
import shlex

import pytest

from klayout_tools import place_and_route_macro_gap_probe as probe
from test_place_and_route_macro_gaps import _ENGINE_LINES, _LIBRARY, _stack

pytestmark = pytest.mark.skipif(os.name != "posix", reason="POSIX shell stand-in")

#: The wired-pin counts and the first gap's record, then the second's cut
#: short of its last digit.
_FIRST_GAP = "".join(_ENGINE_LINES.splitlines(keepends=True)[:5])
_CUT_OFF = _FIRST_GAP + "KLT_MACRO_GAP 1 0.0 12.0 1 3"


def _fields(monkeypatch, tmp_path, *, printed, then, timeout_s=None):
    """The block when the stand-in prints ``printed`` and then runs ``then``."""
    stub = tmp_path / "bin" / "openroad"
    stub.parent.mkdir()
    stub.write_text(
        f"#!/bin/sh\nprintf '%s' {shlex.quote(printed)}\n{then}\n", encoding="utf-8"
    )
    stub.chmod(0o755)
    monkeypatch.setenv("PATH", f"{stub.parent}{os.pathsep}{os.environ['PATH']}")
    engine_logs: list = []
    fields = probe.macro_gap_fields(
        "floorplan",
        script_path=str(tmp_path / "pnr_top_floorplan.tcl"),
        checkpoint=str(tmp_path / "top_floorplan.odb"),
        liberty_paths=[],
        macros=_stack(),
        route_layers=None,
        cell_library=_LIBRARY,
        library=None,
        threads=1,
        timeout_s=timeout_s,
        engine_logs=engine_logs,
        repo_root=None,
    )
    return fields["macro_pin_gaps"], engine_logs


def test_a_timeout_keeps_the_complete_records_printed_before_it(tmp_path, monkeypatch):
    block, engine_logs = _fields(
        monkeypatch, tmp_path, printed=_CUT_OFF, then="exec sleep 60", timeout_s=2
    )

    assert [record["outcome"] for record in engine_logs] == ["timed_out"]
    assert block["status"] == "unmeasured"
    assert block["reason"].startswith("the probe's OpenROAD run failed: openroad ")
    assert block["reason"].endswith("timed out after 2 seconds")
    assert [gap["tracks"] for gap in block["gaps"]] == [62, None, None]
    assert block["undersized_count"] == 1


def test_a_record_cut_off_by_the_crash_is_not_a_measurement(tmp_path, monkeypatch):
    block, _ = _fields(monkeypatch, tmp_path, printed=_CUT_OFF, then="exit 25")

    assert block["reason"] == "the probe's OpenROAD run exited with code 25"
    assert [gap["tracks"] for gap in block["gaps"]] == [62, None, None]
    cut = block["gaps"][1]
    assert (cut["gap_um"], cut["connected_pin_count"]) == (None, None)
    assert cut["pins_exceed_tracks"] is None
    assert block["undersized_count"] == 1


def test_a_crash_with_no_error_line_reports_its_last_words(tmp_path, monkeypatch):
    what = "  what():  cannot measure the routing grid"
    crash = (
        "printf '%s\\n' "
        "\"terminate called after throwing an instance of 'std::runtime_error'\" "
        f"{shlex.quote(what)} >&2\nexit 134"
    )

    block, _ = _fields(monkeypatch, tmp_path, printed=_FIRST_GAP, then=crash)

    assert block["reason"] == (
        "the probe's OpenROAD run exited with code 134: terminate called after "
        "throwing an instance of 'std::runtime_error' "
        "what():  cannot measure the routing grid"
    )
