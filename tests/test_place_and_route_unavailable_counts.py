"""Violation counts a ``klt place-and-route`` engine capture does not carry
(issue #11363).

Every count this verb scrapes out of OpenROAD stdout -- the nominal
setup/hold pair, the optional ``spef_sta`` pair and the sweep's effective
max-transition / max-capacitance pair, both aggregate and per corner -- is
unavailable (``null`` at top level, absent from a ``stages[]`` entry) when
its marker-delimited report is absent, one-sided or reversed in the captured
stdout. Before #11363 the nominal and ``spef_sta`` pairs fell back to ``0``,
so a truncated capture read as a clean design.

Reuses ``test_place_and_route``'s fake PDK install and stubbed OpenROAD; the
helpers here re-cut one report block of an otherwise complete stub stdout.
"""

from __future__ import annotations

import json

import pytest

from helpers.subprocess_fakes import fake_completed, patch_openroad_run
from klayout_tools import place_and_route
from klayout_tools.place_and_route import run_place_and_route
from test_place_and_route import (
    _make_pdk_install,
    _setup_success_env,
    _stub_merge_def_to_gds,
    _stub_openroad_success,
    _stub_openroad_success_with_post_route_spef,
    _stub_run_extract_for_post_route_spef,
)

pytestmark = pytest.mark.usefixtures("real_build_identity_git")

_SETUP = (
    place_and_route._SETUP_VIOLATIONS_BEGIN,
    place_and_route._SETUP_VIOLATIONS_END,
)
_HOLD = (place_and_route._HOLD_VIOLATIONS_BEGIN, place_and_route._HOLD_VIOLATIONS_END)
_TRANSITION = (
    place_and_route._MAX_TRANSITION_VIOLATIONS_BEGIN,
    place_and_route._MAX_TRANSITION_VIOLATIONS_END,
)
_CAPACITANCE = (
    place_and_route._MAX_CAPACITANCE_VIOLATIONS_BEGIN,
    place_and_route._MAX_CAPACITANCE_VIOLATIONS_END,
)
_TIMING_COUNTS = (("setup_violation_count", _SETUP), ("hold_violation_count", _HOLD))
_DESIGN_RULE_COUNTS = (
    ("max_transition_violation_count", _TRANSITION),
    ("max_capacitance_violation_count", _CAPACITANCE),
)

#: How a capture loses a report's delimiter pair: no markers at all (its
#: rows may still be printed), the begin marker only (the capture was cut
#: off), the end marker only (the capture started late), or both the wrong
#: way round.
_SHAPES = ("absent", "begin_only", "end_only", "reversed")

_FAST, _SLOW = "tt_025C_1v80", "ss_100C_1v60"


def _recut(stdout: str, pair: tuple[str, str], shape: str) -> str:
    """`stdout` with the `pair`-delimited report re-cut to `shape`, its
    `(VIOLATED)` rows kept: a count has to key on the markers, not the rows."""
    begin, end = pair
    lines = stdout.splitlines()
    start = lines.index(begin)
    stop = lines.index(end, start)
    rows = lines[start + 1 : stop]
    block = {
        "absent": rows,
        "begin_only": [begin, *rows],
        "end_only": [*rows, end],
        "reversed": [end, *rows, begin],
    }[shape]
    return "\n".join([*lines[:start], *block, *lines[stop + 1 :]])


def _recut_reports(
    monkeypatch, suffixes: tuple[str, ...], pair: tuple[str, str], shape: str
) -> None:
    """Wrap the installed `openroad` fake so every script whose name ends in
    one of `suffixes` has its `pair`-delimited report re-cut to `shape`."""
    base_fake_run = place_and_route.subprocess.run

    def fake_run(cmd, **kwargs):
        completed = base_fake_run(cmd, **kwargs)
        if cmd[:2] == ["openroad", "-version"] or not cmd[-1].endswith(suffixes):
            return completed
        return fake_completed(
            returncode=completed.returncode,
            stdout=_recut(completed.stdout, pair, shape),
            stderr=completed.stderr,
        )

    patch_openroad_run(monkeypatch, fake_run)


_ROW = "u1/A 1.0 1.5 -0.5 (VIOLATED)"
_BEGIN, _END = _TRANSITION


@pytest.mark.parametrize(
    ("stdout", "expected"),
    [
        (_ROW, None),
        (_BEGIN + _ROW, None),
        (_ROW + _END, None),
        (_END + _ROW + _BEGIN, None),
        (_BEGIN + _ROW + _END, 1),
        (_BEGIN + "\n" + _END, 0),
        (_ROW + _BEGIN + _ROW + _END + _ROW, 1),
    ],
    ids=["absent", "begin_only", "end_only", "reversed", "one", "clean", "own_rows"],
)
def test_reported_violation_count_needs_an_ordered_marker_pair(stdout, expected):
    """The issue's own reproduction, on the scraper behind every count: an
    unordered or missing pair is unavailable, a complete report counts only
    its own rows, and a complete empty one is `0`."""
    assert place_and_route.reported_violation_count(stdout, *_TRANSITION) == expected


def test_complete_reports_still_count_an_integer_zero(tmp_path, monkeypatch):
    """Nothing changes for a capture that carries every report: a clean run
    reports explicit `0`s, present at top level and in the route stage."""
    request_path = _setup_success_env(tmp_path, monkeypatch)
    _stub_openroad_success(monkeypatch)
    _stub_merge_def_to_gds(monkeypatch)

    report = run_place_and_route(request_path)

    for field, _ in _TIMING_COUNTS + _DESIGN_RULE_COUNTS:
        assert report[field] == 0
        assert type(report[field]) is int
        assert report["stages"][-1][field] == 0


@pytest.mark.parametrize("shape", _SHAPES)
@pytest.mark.parametrize(("field", "pair"), _TIMING_COUNTS)
@pytest.mark.parametrize("stage", ["place", "cts", "route"])
def test_nominal_count_is_unavailable_without_its_report(
    tmp_path, monkeypatch, stage, field, pair, shape
):
    """A nominal stage whose setup or hold violator report lost its markers
    omits that count; every other count keeps its measured value, and the
    top level restates the last stage -- `null` only when that is the stage
    that lost the report."""
    measured = {
        "setup_violation_count": {"place": 1, "cts": 2, "route": 3},
        "hold_violation_count": {"place": 4, "cts": 5, "route": 6},
    }
    request_path = _setup_success_env(tmp_path, monkeypatch)
    _stub_openroad_success(
        monkeypatch,
        setup_violations=measured["setup_violation_count"],
        hold_violations=measured["hold_violation_count"],
    )
    _recut_reports(monkeypatch, (f"_{stage}.tcl",), pair, shape)
    _stub_merge_def_to_gds(monkeypatch)

    report = json.loads(json.dumps(run_place_and_route(request_path)))

    other = next(key for key, _ in _TIMING_COUNTS if key != field)
    names = ["floorplan", "place", "cts", "route"]
    for name, entry in zip(names, report["stages"], strict=True):
        if name == "floorplan":
            assert "setup_violation_count" not in entry
            assert "hold_violation_count" not in entry
            continue
        for key in (field, other):
            if (name, key) == (stage, field):
                assert key not in entry
            else:
                assert entry[key] == measured[key][name]
    assert report[field] == (None if stage == "route" else measured[field]["route"])
    assert report[other] == measured[other]["route"]


@pytest.mark.parametrize("shape", _SHAPES)
@pytest.mark.parametrize(("field", "pair"), _TIMING_COUNTS)
def test_spef_sta_count_is_null_without_its_report(
    tmp_path, monkeypatch, field, pair, shape
):
    """`spef_sta` is a flat block, so its unavailable count is an explicit
    `null` beside the other count, the slack and the untouched nominal
    fields."""
    request_path = _setup_success_env(tmp_path, monkeypatch, post_route_spef=True)
    _stub_openroad_success_with_post_route_spef(
        monkeypatch, setup_violation_count=2, hold_violation_count=1
    )
    _recut_reports(monkeypatch, ("_route_spef.tcl",), pair, shape)
    _stub_merge_def_to_gds(monkeypatch)
    _stub_run_extract_for_post_route_spef(monkeypatch)

    report = json.loads(json.dumps(run_place_and_route(request_path)))

    spef_sta = report["spef_sta"]
    other = next(key for key, _ in _TIMING_COUNTS if key != field)
    counts = {"setup_violation_count": 2, "hold_violation_count": 1}
    assert spef_sta[field] is None
    assert spef_sta[other] == counts[other]
    assert spef_sta["worst_slack_ns"] == pytest.approx(-0.5)
    assert report["setup_violation_count"] == 0
    assert report["hold_violation_count"] == 0


@pytest.mark.parametrize("shape", _SHAPES)
@pytest.mark.parametrize(("field", "pair"), _DESIGN_RULE_COUNTS)
def test_design_rule_count_is_unavailable_without_its_report(
    tmp_path, monkeypatch, field, pair, shape
):
    """The sweep's effective verdict, lost from both the combined session
    and one corner's own session: `null` at top level, omitted from the
    route stage, `null` in that corner -- while the other check, the other
    corner and the library-only pass keep their measured values."""
    aggregate = {
        "max_transition_violation_count": 7,
        "max_capacitance_violation_count": 1,
    }
    per_corner = {_FAST: (2, 3), _SLOW: (5, 4)}
    request_path = _setup_success_env(tmp_path, monkeypatch)
    _make_pdk_install(tmp_path / "install", "sky130A", corner=_SLOW)
    _stub_openroad_success(
        monkeypatch,
        max_transition_violations=7,
        max_capacitance_violations=1,
        per_corner_design_rule_violations=per_corner,
    )
    _recut_reports(
        monkeypatch,
        ("_route_corners.tcl", f"_route_corner_{_SLOW}.tcl"),
        pair,
        shape,
    )
    _stub_merge_def_to_gds(monkeypatch)

    report = json.loads(json.dumps(run_place_and_route(request_path)))

    corners = {entry["name"]: entry for entry in report["corners"]}
    other = next(key for key, _ in _DESIGN_RULE_COUNTS if key != field)
    assert report[field] is None
    assert field not in report["stages"][-1]
    assert report[other] == aggregate[other]
    for name, (transition, capacitance) in per_corner.items():
        expected = {
            "max_transition_violation_count": transition,
            "max_capacitance_violation_count": capacitance,
            "max_transition_violation_count_vs_library": aggregate[
                "max_transition_violation_count"
            ],
            "max_capacitance_violation_count_vs_library": aggregate[
                "max_capacitance_violation_count"
            ],
        }
        if name == _SLOW:
            expected[field] = None
        assert {key: corners[name][key] for key in expected} == expected


def test_floorplan_timing_and_a_disabled_sweep_are_unchanged(tmp_path, monkeypatch):
    """A missing report changes nothing else: floorplan still reports no
    timing counts, and an explicit `sweep_corners: []` still sweeps nothing."""
    request_path = _setup_success_env(
        tmp_path,
        monkeypatch,
        pdk={"cell_library": "sky130_fd_sc_hd", "corner": _FAST, "sweep_corners": []},
    )
    _stub_openroad_success(
        monkeypatch, setup_violations={"route": 3}, hold_violations={"route": 6}
    )
    _recut_reports(monkeypatch, ("_route.tcl",), _SETUP, "begin_only")
    _stub_merge_def_to_gds(monkeypatch)

    report = run_place_and_route(request_path)

    assert report["stage_reached"] == "route"
    assert report["setup_violation_count"] is None
    assert report["hold_violation_count"] == 6
    assert "setup_violation_count" not in report["stages"][0]
    assert report["corners"] == []
    assert report["max_transition_violation_count"] is None
    assert report["max_capacitance_violation_count"] is None
