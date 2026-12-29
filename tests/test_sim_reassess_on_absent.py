"""``klt sim-reassess`` of a request that declared ``on_absent:
"inconclusive"`` (issue #11903) agrees with a live run.

The same two-step discipline as ``test_sim_reassess.py``: archive a run,
re-grade it offline under ``on_unreached: "null"`` for a named card, and
compare against the oracle -- a fresh run that declared the policy from the
start. The re-grade recomputes the ``measurement_unevaluated`` marker from the
request rather than carrying the archived one over, so a miss that becomes
``not_reached`` stops disqualifying its corner exactly as at run time.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from helpers.sim_reassess_bench import (
    OTHER,
    PLAIN_LOG,
    TCROSS,
    archive,
    grade_view,
    only,
    oracle,
    stub_engine,
    write_request,
)
from helpers.subprocess_fakes import fake_completed
from klayout_tools import sim, sim_on_absent
from klayout_tools.sim_reassess import reassess_report

pytestmark = pytest.mark.usefixtures(
    "real_build_identity_git", "bare_name_ngspice_resolution"
)

#: A second optional card the logs never mention: absent, never a window miss.
OPT = {
    "name": "opt",
    "spice": ".meas tran opt when v(mid)=9 cross=1",
    "optional": True,
    "on_absent": "inconclusive",
    "limits": {"max": 1e-9},
}
OPTED = {**TCROSS, "optional": True, "on_absent": "inconclusive"}


def _reassess(tmp_path: Path, request: Path, report: Path, *names: str) -> dict:
    return reassess_report(str(request), str(report), [*names])


def _markers(corner: dict) -> list[dict]:
    return [
        d
        for d in corner["diagnostics"]
        if d["code"] == sim_on_absent.UNEVALUATED_DIAGNOSTIC_CODE
    ]


def test_an_opted_in_window_miss_becomes_not_reached_and_stops_disqualifying(
    tmp_path, monkeypatch
):
    stub_engine(monkeypatch, PLAIN_LOG)
    request = write_request(tmp_path, [OPTED, OTHER])
    report = archive(tmp_path, request)
    archived = json.loads(report.read_text())
    assert archived["corners"][0]["status"] == "inconclusive"
    assert len(_markers(archived["corners"][0])) == 1

    derived = _reassess(tmp_path, request, report, "tcross")

    assert grade_view(derived) == grade_view(oracle(tmp_path, only(OPTED, OTHER)))
    corner = derived["corners"][0]
    assert corner["status"] == "pass" and derived["status"] == "pass"
    assert derived["inconclusive"] == 0 and derived["not_reached"] == 1
    assert _markers(corner) == []
    assert _by_name(derived, "tcross")["status"] == "not_reached"
    (row,) = derived["reassess"]["candidates"]
    assert row["outcome"] == "regraded"
    assert row["measurement_status"] == {"from": "absent", "to": "not_reached"}
    assert row["corner_status"] == {"from": "inconclusive", "to": "pass"}


def test_an_opted_in_absent_card_that_is_not_a_window_miss_keeps_its_grade(
    tmp_path, monkeypatch
):
    stub_engine(monkeypatch, "other                =   1.500e-09\n")
    request = write_request(tmp_path, [OPTED, OTHER])
    report = archive(tmp_path, request)
    archived = json.loads(report.read_text())

    derived = _reassess(tmp_path, request, report, "tcross")

    view = grade_view(derived)
    # The policy was applied, so the count is present -- at zero.
    assert view.pop("not_reached") == 0
    assert view == grade_view(archived)
    (row,) = derived["reassess"]["candidates"]
    assert (row["outcome"], row["reason"]) == ("retained", "not_a_window_miss")
    corner = derived["corners"][0]
    assert corner["status"] == "inconclusive"
    assert len(_markers(corner)) == 1
    assert _by_name(derived, "tcross")["status"] == "inconclusive"


def test_regrading_another_card_recomputes_the_opt_in_marker(tmp_path, monkeypatch):
    stub_engine(monkeypatch, PLAIN_LOG)
    request = write_request(tmp_path, [TCROSS, OPT, OTHER])
    report = archive(tmp_path, request)
    assert json.loads(report.read_text())["corners"][0]["status"] == "error"

    derived = _reassess(tmp_path, request, report, "tcross")

    assert grade_view(derived) == grade_view(oracle(tmp_path, only(TCROSS, OPT, OTHER)))
    corner = derived["corners"][0]
    assert corner["status"] == "inconclusive" and derived["inconclusive"] == 1
    statuses = {m["name"]: m["status"] for m in corner["measurements"]}
    assert statuses == {"tcross": "not_reached", "opt": "absent", "other": "pass"}
    (marker,) = _markers(corner)
    assert "'opt'" in marker["message"]
    assert [_by_name(derived, n)["status"] for n in ("tcross", "opt", "other")] == [
        "not_reached",
        "inconclusive",
        "pass",
    ]


def _by_name(report: dict, name: str) -> dict:
    return next(m for m in report["measurements"] if m["name"] == name)


def test_a_post_grade_warning_after_the_marker_survives_the_regrade(
    tmp_path, monkeypatch
):
    """The marker is a grading output and is dropped before the re-grade; what
    the live run attached *after* grading is kept, once, in its place."""
    raw = "Title: t\nPlotname: Transient Analysis\n" + "0 0.0e+00\n" * 20

    def fake_run(cmd, capture_output, text, timeout, cwd=None, env=None):
        if "--version" in cmd:
            return fake_completed("** ngspice-47\n")
        Path(cmd[cmd.index("-o") + 1]).write_text(PLAIN_LOG)
        (Path(cwd) / "waveform.raw").write_text(raw)  # oversize: skipped, warned
        return fake_completed("** ngspice-47\n")

    monkeypatch.setattr(sim.subprocess, "run", fake_run)
    options = {"waveforms": True, "waveform_max_bytes": 10}
    request = write_request(tmp_path, [OPTED, OTHER], options=options)
    report = archive(tmp_path, request)
    archived = json.loads(report.read_text())["corners"][0]
    assert [d["code"] for d in archived["diagnostics"]] == [
        "measurement_absent",
        "measurement_unevaluated",
        "waveform_too_large",
    ]

    derived = _reassess(tmp_path, request, report, "tcross")

    assert grade_view(derived) == grade_view(
        oracle(tmp_path, only(OPTED, OTHER), options=options)
    )
    corner = derived["corners"][0]
    assert [d["code"] for d in corner["diagnostics"]] == [
        "measurement_not_reached",
        "waveform_too_large",
    ]
