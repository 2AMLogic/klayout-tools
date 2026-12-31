"""The route script's congestion-report path and per-pass antenna check
(issue #10015).

``global_route -congestion_report_file`` receives a Tcl *variable*, set once
near the top of the route script. OpenROAD 26Q3-1510-g6cb3f2b704 keeps the
argument's ``const char*`` without copying it
(``GlobalRouter::setCongestionReportFile``) and dereferences it again in every
incremental re-route ``repair_antennas`` performs
(``GlobalRouter::saveCongestion``); a literal command word is released once
``global_route`` returns. Measured live on the reported case
(``tests/fixtures/place_and_route/antenna_repair_macro_square.lef``, sky130A),
where the re-route after repair ends with one overflowed GCell:

* Two samples of 12 runs of the request per build (the first taken before
  the fixture's met1 notch was corrected, the second on the committed
  fixture): before (``origin/main``), 24/24 failures left no congestion
  report (23 x GRT-0232, 1 x ODB-0269 naming garbage bytes, in the first
  sample); after, 24/24 wrote it (all GRT-0232, none ODB-0269).
* The generated script run directly under the engine, literal versus
  variable path with and without the new candidates block (3 runs each): the
  report is written iff the path arrives through the variable, so the path
  form alone decides it.

The initial ``global_route`` writes no report in either form (no overflow,
so nothing to save); the failing re-route is the first write, and the one
the dangling pointer used to lose.
"""

from __future__ import annotations

import os
import re
from pathlib import Path

import pytest

from helpers.subprocess_fakes import fake_completed
from klayout_tools import place_and_route
from klayout_tools.place_and_route_base import (
    _ANTENNA_CANDIDATES_BEGIN,
    _ANTENNA_CANDIDATES_END,
    _CONGESTION_REPORT_VAR,
)
from test_place_and_route import (
    _decode_tcl_path,
    _setup_success_env,
    _stage_script,
    _stub_merge_def_to_gds,
    _stub_openroad_success,
)
from test_place_and_route_antenna_repair_failure import _candidates_block, _run_cli_json

pytestmark = pytest.mark.usefixtures("real_build_identity_git")

_DIODE = "sky130_fd_sc_hd__diode_2"
_VARIABLE_CALL = (
    f"global_route -verbose -congestion_report_file ${_CONGESTION_REPORT_VAR}"
)
_SET_LINE = f"set {_CONGESTION_REPORT_VAR} "

#: The reported geometry (issue #10015): a 345 x 345 um hard macro, met2-met5
#: obstructed over the whole footprint, met1 everywhere but a 5 um notch
#: behind each edge pin. Parsed live against OpenROAD 26Q3-1510-g6cb3f2b704.
_FIXTURE_LEF = (
    Path(__file__)
    .joinpath("..", "fixtures", "place_and_route", "antenna_repair_macro_square.lef")
    .resolve()
)
_OBS_LAYER_RE = re.compile(r"LAYER (\w+) ;\s*((?:\s*RECT [-\d. ]+ ;\n)+)")
_RECT_RE = re.compile(r"RECT ([-\d.]+) ([-\d.]+) ([-\d.]+) ([-\d.]+) ;")
_PIN_RE = re.compile(r"PIN (\w+)\n.*?LAYER met1 ;\s*RECT ([-\d. ]+) ;", re.DOTALL)


def _intersects(a: tuple, b: tuple) -> bool:
    return a[0] < b[2] and b[0] < a[2] and a[1] < b[3] and b[1] < a[3]


def test_fixture_keeps_the_reported_macro_geometry():
    """No stubbed test runs the LEF; this pins the geometry the live
    reproduction depends on, so an edit cannot silently retire it."""
    lef = _FIXTURE_LEF.read_text(encoding="utf-8")

    assert lef.count("\nMACRO ") == 1
    assert "MACRO blocked_gcell_macro\n" in lef
    assert "  SIZE 345.0 BY 345.0 ;\n" in lef
    footprint = (0.0, 0.0, 345.0, 345.0)
    obstructions = {
        layer: [tuple(map(float, m.groups())) for m in _RECT_RE.finditer(rects)]
        for layer, rects in _OBS_LAYER_RE.findall(lef.split("OBS", 1)[1])
    }
    for layer in ("met2", "met3", "met4", "met5"):
        assert obstructions[layer] == [footprint]
    # met1: everything but a 5 um notch behind each edge pin.
    assert len(obstructions["met1"]) == 3
    pins = {pin: tuple(map(float, nums.split())) for pin, nums in _PIN_RE.findall(lef)}
    assert set(pins) == {"L", "R"}
    for pin, rect in pins.items():
        assert rect[0] == pytest.approx(0.0 if pin == "L" else 345.0 - 0.15)
        assert not any(_intersects(rect, obs) for obs in obstructions["met1"])


def _route_script(tmp_path, monkeypatch, **request_overrides) -> str:
    """A successful stubbed run's generated route-stage script."""
    request_path = _setup_success_env(tmp_path, monkeypatch, **request_overrides)
    _stub_openroad_success(monkeypatch)
    _stub_merge_def_to_gds(monkeypatch)
    place_and_route.run_place_and_route(request_path)
    return Path(_stage_script(request_path, "route")).read_text(encoding="utf-8")


def _set_line(script: str) -> str:
    """The script's ``set <var> <literal>`` line, verbatim."""
    match = re.search(rf"^{re.escape(_SET_LINE)}(\S+)$", script, re.MULTILINE)
    assert match is not None, "route script never sets the congestion report variable"
    return match[0]


def _report_path(script: str) -> str:
    """The path the generated script's ``global_route`` reports to, read
    through its variable."""
    return _decode_tcl_path(_set_line(script).removeprefix(_SET_LINE))


def test_congestion_report_path_is_a_tcl_variable_set_before_global_route(
    tmp_path, monkeypatch
):
    script = _route_script(tmp_path, monkeypatch)
    script_path = _stage_script(str(tmp_path / "request.json"), "route")

    assert _report_path(script) == os.path.join(
        os.path.dirname(script_path), "gcd_route_congestion.rpt"
    )
    lines = script.splitlines()
    assert lines.index(_set_line(script)) < next(
        i for i, line in enumerate(lines) if line.startswith("global_route")
    )
    # One `global_route`, reading the variable; the literal appears nowhere else.
    assert [line for line in lines if line.startswith("global_route")] == [
        _VARIABLE_CALL
    ]
    assert script.count("gcd_route_congestion.rpt") == 1


def test_global_route_flags_follow_the_variable_unchanged(tmp_path, monkeypatch):
    script = _route_script(
        tmp_path,
        monkeypatch,
        route_critical_nets_percentage=20,
        route_congestion_iterations=64,
        route_allow_congestion=True,
    )

    lines = script.splitlines()
    route = next(line for line in lines if line.startswith("global_route"))
    flags = " -critical_nets_percentage 20 -congestion_iterations 64 -allow_congestion"
    assert route == _VARIABLE_CALL + flags
    assert f"  set klt_detour_flags [list{flags}]" in lines
    assert "  klt_detour $klt_detour_dir {*}$klt_detour_flags" in lines
    assert "  klt_route_detour $klt_detour_dir {*}$klt_detour_flags" in lines


def test_congestion_report_path_is_tcl_quoted_as_one_word(tmp_path, monkeypatch):
    """A Tcl-special character in the output path reaches the engine as one
    word: the ``set`` line carries the quoted literal, and ``global_route``
    reads the decoded path back through the variable. The directory holds
    braces rather than a ``$``: OpenROAD splices its script argument into
    Tcl source, so a script under ``out$dir/`` is refused before launch
    (issue #11679), braces are not."""
    request_path = _setup_success_env(
        tmp_path, monkeypatch, outputs={"dir": "out{dir}"}
    )
    _stub_openroad_success(monkeypatch)
    _stub_merge_def_to_gds(monkeypatch)
    place_and_route.run_place_and_route(request_path)

    (script_path,) = (tmp_path / "out{dir}").rglob("pnr_gcd_route.tcl")
    script = script_path.read_text(encoding="utf-8")

    assert _set_line(script) == (
        f"{_SET_LINE}{tmp_path}/out\\{{dir\\}}/gcd_route_congestion.rpt"
    )
    assert _report_path(script) == str(
        tmp_path / "out{dir}" / "gcd_route_congestion.rpt"
    )
    assert _VARIABLE_CALL in script.splitlines()


@pytest.mark.parametrize("passes", [0, 1, 3])
def test_candidates_block_opens_each_repair_pass_and_only_those(
    tmp_path, monkeypatch, passes
):
    script = _route_script(tmp_path, monkeypatch, max_antenna_repair_iterations=passes)
    lines = script.splitlines()
    opens = [
        i
        for i, line in enumerate(lines)
        if line == f'puts "{_ANTENNA_CANDIDATES_BEGIN}"'
    ]

    assert len(opens) == passes
    assert lines.count("check_antennas -verbose") == passes
    # The post-repair count, the only check that writes a report (#11119).
    assert sum(line.startswith("check_antennas -report_file ") for line in lines) == 1
    assert sum(line.startswith("repair_antennas ") for line in lines) == passes
    for pass_index, open_line in enumerate(opens, start=1):
        # `repair_antennas` is entered behind its flushed boundary (#11564).
        assert (
            lines[open_line + 1]
            == f'puts "KLT_ANTENNA_REPAIR_PASS pass={pass_index} of {passes}"'
        )
        check = lines.index("check_antennas -verbose", open_line)
        close = lines.index(f'puts "{_ANTENNA_CANDIDATES_END}"', check)
        assert lines[close + 1] == "utl::pop_metrics_stage"
        begin = lines.index(
            f'puts "KLT_ROUTE_OP_BEGIN repair_antennas:{pass_index} t=[clock seconds]"',
            close,
        )
        assert lines[begin + 1 : begin + 3] == [
            "flush stdout",
            f"repair_antennas {_DIODE}",
        ]
        # No other repair or antenna check can come between this repair and its reroute.
        next_command = next(
            line
            for line in lines[begin + 3 :]
            if line.startswith(("detailed_route", "repair_antennas", "check_antennas"))
        )
        assert next_command.startswith("detailed_route ")
    if passes == 0:
        assert "repair_antennas" not in script
        assert _ANTENNA_CANDIDATES_END not in script
        # The path variable is unconditional: `global_route` takes it anyway.
        assert _SET_LINE in script


def test_post_repair_count_ignores_the_candidates_block(tmp_path, monkeypatch):
    """The control: a route that succeeds with candidate blocks in its log
    still reports the *post*-repair count from its own marked block."""
    request_path = _setup_success_env(tmp_path, monkeypatch)
    _stub_openroad_success(monkeypatch, antenna_violations={"route": 3})
    _stub_merge_def_to_gds(monkeypatch)
    succeeding = place_and_route.subprocess.run

    def fake_run(cmd, **kwargs):
        completed = succeeding(cmd, **kwargs)
        if len(cmd) > 5 and cmd[-1].endswith("_route.tcl"):
            return fake_completed(
                returncode=0,
                stdout=_candidates_block(1, 1, "n1", "n2", "n3", "n4")
                + completed.stdout,
            )
        return completed

    monkeypatch.setattr(place_and_route.subprocess, "run", fake_run)

    report = place_and_route.run_place_and_route(request_path)

    assert report["status"] == "ok"
    assert report["antenna_violation_count"] == 3
    assert report["stages"][-1]["antenna_violation_count"] == 3


def test_antenna_failure_on_detour_names_its_own_script_line(
    tmp_path, monkeypatch, capsys
):
    _stub_openroad_success(monkeypatch)
    succeeding = place_and_route.subprocess.run

    def fake_run(cmd, **kwargs):
        if cmd[-1].endswith("_route.tcl"):
            return fake_completed(returncode=1, stdout="KLT_RETRY_BLOCKED_GCELL\n")
        if cmd[-1].endswith("_detour.tcl"):
            script = Path(cmd[-1])
            lines = script.read_text(encoding="utf-8").splitlines()
            directory = _decode_tcl_path(lines[0].removeprefix("set klt_detour_dir "))
            (Path(directory) / "congestion.rpt").touch()
            line = lines.index(f"repair_antennas {_DIODE}") + 1
            return fake_completed(
                returncode=1,
                stdout="KLT_CHECKED_GCELL_DETOUR\n"
                + _candidates_block(1, 1, "n1")
                + f"Error: {script.name}, {line} GRT-0232\n",
            )
        return succeeding(cmd, **kwargs)

    monkeypatch.setattr(place_and_route.subprocess, "run", fake_run)
    error, request = _run_cli_json(tmp_path, monkeypatch, capsys)
    primary = Path(_stage_script(request, "route"))
    retry = primary.with_name(primary.stem + "_detour.tcl")
    repair = error["antenna_repair"]
    assert repair["candidate_nets"] == ["n1"]
    assert repair["failed_step"] == "repair_antennas"
    assert (
        retry.read_text().splitlines()[repair["script_line"] - 1] == repair["command"]
    )
