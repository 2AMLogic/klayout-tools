"""Per-pass ``detailed_route`` checkpoints of the route stage (issue #11979):
emission, a failure or stop after a pass, and stale files.

Every pass leaves ``<top>_route_pass_<i>.odb`` once its ``detailed_route``
returns; a repair or reroute that fails later keeps the earlier passes, names
them in the error and in ``<top>_route_checkpoints.json``. The fake engine
here walks the generated script in order, so a test sees what the Tcl would
do; the sibling modules reuse its helpers for the resume path and the live
tier (``test_place_and_route_route_checkpoint_resume.py``) and the units
(``test_place_and_route_route_checkpoint_units.py``).
"""

from __future__ import annotations

import json
import os
import re
import subprocess
from pathlib import Path

import pytest

from helpers.subprocess_fakes import CLOCK_METRICS, fake_completed
from klayout_tools import place_and_route, place_and_route_detour
from klayout_tools import place_and_route_checkpoints as checkpoints
from klayout_tools.cli import main
from klayout_tools.place_and_route import PlaceAndRouteError, run_place_and_route
from klayout_tools.place_and_route_base import (
    _ANTENNA_VIOLATIONS_BEGIN,
    _ANTENNA_VIOLATIONS_END,
    _HOLD_VIOLATIONS_BEGIN,
    _HOLD_VIOLATIONS_END,
    _SETUP_VIOLATIONS_BEGIN,
    _SETUP_VIOLATIONS_END,
)
from klayout_tools.place_and_route_detailed_route import (
    CHECKPOINT_MARKER,
    detailed_route_lines,
)
from klayout_tools.place_and_route_resume import commit_path
from test_place_and_route import (
    _STAGE_METRICS,
    _script_write_db_path,
    _script_write_def_path,
    _script_write_verilog_path,
    _setup_success_env,
    _stage_script,
    _stub_merge_def_to_gds,
    _stub_openroad_success,
)

pytestmark = pytest.mark.usefixtures("real_build_identity_git")

_TOP = "gcd"
_DRC_ENTRY = (
    "violation type: Metal Short\n\tsrcs:\n net: net{i}\n"
    "\tbbox = ( 0.0, 0.0 ) - ( 0.1, 0.1 )\nLayer: met1\n"
)
_OP_BEGIN = re.compile(
    r'puts "KLT_ROUTE_OP_BEGIN (repair_antennas|detailed_route):(\d+) '
)
_GRT_0232 = "[ERROR GRT-0232] Routing congestion too high."
#: The error's closing clause, from the first completed checkpoint on.
_HINT_TAIL = (
    "-- completed detailed_route checkpoint(s) on disk: pass 0 ({count}) {odb}; "
    "finish the route stage from one without repeating the earlier passes: "
    "klt place-and-route <request> --resume --route-checkpoint <pass>"
)


def _drc(count: int) -> str:
    return "".join(_DRC_ENTRY.format(i=i) for i in range(count))


def _out_dir(request_path: str) -> Path:
    return Path(_stage_script(request_path, "route")).parent


def _odb(request_path: str, index: int) -> Path:
    return _out_dir(request_path) / f"{_TOP}_route_pass_{index}.odb"


def _route_lines(request_path: str, top: str = _TOP) -> list[str]:
    return Path(_stage_script(request_path, "route", top)).read_text().splitlines()


def _record(request_path: str, top: str = _TOP) -> dict:
    return json.loads(
        (_out_dir(request_path) / f"{top}_route_checkpoints.json").read_text()
    )


def _walk(script: str, state: dict, record: bool = True) -> tuple[int, int] | None:
    """What the engine leaves behind, walking the routing lines in order:
    each ``file delete`` removes its files, each ``detailed_route`` writes its
    DRC report, each checkpoint proc call its ODB (``.tmp``, then rename),
    each ``read_db`` is recorded. The walk stops where the engine would fail
    -- the ``repair_antennas`` pass ``state["fail_repair"]`` names, or the
    checkpoint write of pass ``state["stop_before_checkpoint"]`` -- and
    returns that ``(1-based line, pass)``; ``None`` when it ran to the end."""
    lines = script.splitlines()
    current = None
    for number, line in enumerate(lines, 1):
        if match := _OP_BEGIN.match(line):
            current = int(match[2])
            if match[1] == "repair_antennas" and current == state.get("fail_repair"):
                return (number + 2, current)  # `flush stdout`, then the call
        elif line.startswith("file delete -force "):
            for stale in line.split()[3:]:
                Path(stale).unlink(missing_ok=True)
        elif line.startswith("detailed_route "):
            Path(line.split()[2]).write_text(_drc(state["violations"].get(current, 0)))
        elif line.startswith("klt_route_checkpoint "):
            words = line.split()
            if int(words[1]) == state.get("stop_before_checkpoint"):
                return (number, int(words[1]))  # stopped inside this write
            tmp = Path(f"{words[2]}.tmp")
            tmp.write_text(f"fake pass {words[1]} checkpoint\n")
            os.replace(tmp, words[2])
        elif (
            record and line.startswith("read_db ") and state.get("read_dbs") is not None
        ):
            state["read_dbs"].append(line.split()[1])
    return None


def _stub_engine(monkeypatch, state: dict) -> None:
    """Floorplan/place/cts succeed; the route script's routing lines are
    walked as the engine would run them. With ``state["fail_repair"]`` set,
    that ``repair_antennas`` pass exits nonzero with the Tcl error trailer.
    ``state`` is read per launch, so a test may change it between runs."""
    _stub_openroad_success(monkeypatch)
    succeeding = place_and_route.subprocess.run

    def fake_run(cmd, **kwargs):
        name = Path(cmd[-1]).name if cmd[0] == "openroad" else ""
        if name == f"pnr_{_TOP}_route.tcl":
            script = Path(cmd[-1]).read_text(encoding="utf-8")
            stop_at = _walk(script, state)
            if stop_at is not None:
                return fake_completed(
                    returncode=1,
                    stdout=f"{_GRT_0232}\nError: {name}, {stop_at[0]} GRT-0232\n",
                )
            if not any(
                line.startswith("detailed_route ") for line in script.splitlines()
            ):
                return _fake_route_success(cmd)  # the stub expects a DRC report path
        result = succeeding(cmd, **kwargs)
        if name == f"pnr_{_TOP}_route.tcl":
            _walk(script, state, record=False)  # the stub rewrote the final report
        return result

    monkeypatch.setattr(subprocess, "run", fake_run)


def _fake_route_success(cmd: list[str], *markers: str):
    """A route script that ran to its end: the artifacts the success stub
    writes for a stage, without the stub's stage-name lookup (the retry
    script's stem is not a stage)."""
    script = cmd[-1]
    Path(_script_write_db_path(script)).write_text("fake odb checkpoint\n")
    with open(cmd[-2], "w", encoding="utf-8") as handle:
        json.dump({**CLOCK_METRICS, **_STAGE_METRICS["route"]}, handle)
    for path, text in (
        (_script_write_def_path(script), "fake def\n"),
        (_script_write_verilog_path(script), "// fake as-built netlist\n"),
    ):
        if path is not None:
            Path(path).write_text(text)
    stdout = [
        _SETUP_VIOLATIONS_BEGIN,
        _SETUP_VIOLATIONS_END,
        _HOLD_VIOLATIONS_BEGIN,
        _HOLD_VIOLATIONS_END,
        _ANTENNA_VIOLATIONS_BEGIN,
        "[INFO ANT-0002] Found 0 net violations.",
        _ANTENNA_VIOLATIONS_END,
        *markers,
    ]
    return fake_completed(returncode=0, stdout="\n".join(stdout) + "\n")


def _counts(items: list[dict]) -> list[tuple[int, int | None]]:
    return [(item["pass_index"], item["drc_violation_count"]) for item in items]


def _listed(report: dict) -> list[tuple[int, int | None]]:
    return _counts(report["stages"][-1]["route_checkpoints"])


def _failing_env(
    tmp_path, monkeypatch, **overrides
) -> tuple[str, dict, PlaceAndRouteError]:
    """A request whose route stage fails in ``repair_antennas`` pass 1 after a
    clean pass 0, run once; the mutable stub state comes back with it."""
    path = _setup_success_env(tmp_path, monkeypatch, **overrides)
    state = {"violations": {0: 0, 1: 7}, "fail_repair": 1}
    _stub_engine(monkeypatch, state)
    with pytest.raises(PlaceAndRouteError) as caught:
        run_place_and_route(path)
    return path, state, caught.value


# --------------------------------------------------------------------------- #
# Script emission
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("repairs", [0, 1, 2])
def test_each_pass_checkpoints_right_after_its_route(tmp_path, monkeypatch, repairs):
    """The proc is defined once, ahead of the first pass, and writes through
    ``.tmp`` then renames. Every ``detailed_route`` is followed by its
    checkpoint call and nothing else that routes: the next
    ``repair_antennas``/``detailed_route``, and the finishing steps, come
    after it. This holds with ``max_antenna_repair_iterations: 0``."""
    path = _setup_success_env(
        tmp_path, monkeypatch, max_antenna_repair_iterations=repairs
    )
    _stub_engine(monkeypatch, {"violations": {}})
    _stub_merge_def_to_gds(monkeypatch)
    run_place_and_route(path)
    lines = _route_lines(path)
    proc = lines.index("proc klt_route_checkpoint {pass path} {")
    assert lines.count("proc klt_route_checkpoint {pass path} {") == 1
    assert lines[proc + 1 : proc + 5] == [
        "  write_db $path.tmp",
        "  file rename -force $path.tmp $path",
        f'  puts "{CHECKPOINT_MARKER} pass=$pass $path"',
        "  flush stdout",
    ]
    routes = [i for i, line in enumerate(lines) if line.startswith("detailed_route ")]
    assert len(routes) == repairs + 1 and proc < routes[0]
    for index, position in enumerate(routes):
        assert lines[position + 1 : position + 3] == [
            f'puts "KLT_ROUTE_OP_END detailed_route:{index} t=[clock seconds]"',
            "flush stdout",
        ]
        assert (
            lines[position + 3] == f"klt_route_checkpoint {index} {_odb(path, index)}"
        )
    finish = next(i for i, line in enumerate(lines) if line.startswith("write_guides "))
    assert routes[-1] + 3 < finish
    assert not any(line.startswith("klt_route_checkpoint ") for line in lines[finish:])


def test_each_pass_deletes_its_stale_checkpoint_with_its_reports(tmp_path):
    """A pass's first line names its DRC report, maze log, checkpoint and the
    checkpoint's ``.tmp``; the ``--eco`` route keeps no checkpoint."""
    odb = str(tmp_path / "c.odb")
    lines = detailed_route_lines(str(tmp_path), _TOP, 1, 0, 1, checkpoint_odb=odb)
    assert lines[0] == (
        f"file delete -force {tmp_path}/gcd_route_pass_0_drc.rpt "
        f"{tmp_path}/gcd_route_pass_0_maze.log {odb} {odb}.tmp"
    )
    assert lines[5:8] == [
        'puts "KLT_ROUTE_OP_END detailed_route:0 t=[clock seconds]"',
        "flush stdout",
        f"klt_route_checkpoint 0 {odb}",
    ]
    eco = detailed_route_lines(str(tmp_path), _TOP, 1, 0, 0)
    reports = f"{tmp_path}/gcd_route_drc.rpt {tmp_path}/gcd_route_maze.log"
    assert eco[0] == f"file delete -force {reports}"
    assert not any("klt_route_checkpoint" in line for line in eco)


# --------------------------------------------------------------------------- #
# Failure, stop and stale checkpoints
# --------------------------------------------------------------------------- #


def test_failure_in_the_repair_keeps_pass_zero_and_names_it(tmp_path, monkeypatch):
    """Failing in ``repair_antennas`` after a clean initial route: pass 0's
    checkpoint and report stay, the error carries them, the record says
    ``failed``, and the stage commits nothing."""
    path, _, exc = _failing_env(tmp_path, monkeypatch)
    message = str(exc)
    assert message.startswith("openroad 'route' stage failed: " + _GRT_0232)
    assert message.endswith(
        _HINT_TAIL.format(odb=_odb(path, 0), count="0 DRC violations")
    )
    (only,) = exc.details["route_checkpoints"]
    assert only == {
        "pass_index": 0,
        "odb_path": str(_odb(path, 0)),
        "drc_report_path": str(_out_dir(path) / "gcd_route_pass_0_drc.rpt"),
        "drc_violation_count": 0,
    }
    assert _odb(path, 0).read_text() == "fake pass 0 checkpoint\n"
    assert not _odb(path, 1).exists()
    record = _record(path)
    assert record["status"] == "failed" and record["checkpoints"] == [only]
    assert not Path(commit_path(str(_out_dir(path)), _TOP, "route")).exists()
    assert not (_out_dir(path) / "gcd.def").exists()


def test_error_envelope_carries_the_checkpoints(tmp_path, monkeypatch, capsys):
    path, state, _ = _failing_env(tmp_path, monkeypatch)
    state["violations"] = {0: 2, 1: 7}
    assert main(["place-and-route", path, "--format", "json"]) == 1
    error = json.loads(capsys.readouterr().err)["error"]
    assert _counts(error["route_checkpoints"]) == [(0, 2)]
    assert "pass 0 (2 DRC violations)" in error["message"]
    assert "antenna_repair" in error and "congestion" in error


def test_a_stopped_stage_keeps_completed_passes_and_drops_the_interrupted_write(
    tmp_path, monkeypatch
):
    """``stage_timeout_s`` ending the engine while pass 1's checkpoint is
    being written: pass 0 stays listed, the half-written ``.tmp`` is not a
    checkpoint, and the error names what completed."""
    path = _setup_success_env(tmp_path, monkeypatch)
    state = {"violations": {0: 4, 1: 9}, "stop_before_checkpoint": 1}
    _stub_engine(monkeypatch, state)
    succeeded = place_and_route_detour.run_openroad

    def stopped(script_path, metrics_path, **kwargs):
        if Path(script_path).name != f"pnr_{_TOP}_route.tcl":
            return succeeded(script_path, metrics_path, **kwargs)
        _walk(Path(script_path).read_text(), state)
        (_odb(path, 1).parent / "gcd_route_pass_1.odb.tmp").write_text("half")
        raise PlaceAndRouteError("openroad pnr_gcd_route.tcl timed out after 1 seconds")

    monkeypatch.setattr(place_and_route_detour, "run_openroad", stopped)
    with pytest.raises(PlaceAndRouteError) as caught:
        run_place_and_route(path)
    assert _counts(caught.value.details["route_checkpoints"]) == [(0, 4)]
    assert str(caught.value).endswith(
        _HINT_TAIL.format(odb=_odb(path, 0), count="4 DRC violations")
    )
    assert (_odb(path, 1).parent / "gcd_route_pass_1.odb.tmp").read_text() == "half"
    assert not _odb(path, 1).exists()
    assert _record(path)["status"] == "failed"
    assert len(_record(path)["checkpoints"]) == 1


def test_a_rerun_never_reports_an_earlier_runs_checkpoints(tmp_path, monkeypatch):
    """Per-pass files of another run -- a pass this run does not have, a
    ``.tmp`` -- and its record are gone before the launch; the response and
    the record list only what this run wrote."""
    path = _setup_success_env(tmp_path, monkeypatch, max_antenna_repair_iterations=0)
    state = {"violations": {0: 1}}
    _stub_engine(monkeypatch, state)
    _stub_merge_def_to_gds(monkeypatch)
    out = _out_dir(path)
    out.mkdir(parents=True)
    stale = [
        out / "gcd_route_pass_0.odb",
        out / "gcd_route_pass_0.odb.tmp",
        out / "gcd_route_pass_7.odb",
        out / "gcd_route_pass_7_drc.rpt",
        out / "gcd_route_pass_7_maze.log",
    ]
    for item in stale:
        item.write_text("stale")
    checkpoints.write_record(
        str(out), _TOP, input_hash="earlier", status="complete", checkpoints=[]
    )
    report = run_place_and_route(path)
    assert _listed(report) == [(0, 1)]
    assert _odb(path, 0).read_text() == "fake pass 0 checkpoint\n"
    # Pass 0's own file was replaced (above); every other stale file is gone.
    assert [item for item in stale[1:] if item.exists()] == []
    record = _record(path)
    assert record["input_hash"] != "earlier" and record["status"] == "complete"
    assert _counts(record["checkpoints"]) == [(0, 1)]


def test_detour_retry_leaves_only_its_own_checkpoints(tmp_path, monkeypatch):
    """The ``KLT_RETRY_BLOCKED_GCELL`` retry runs the whole route script
    again: its per-pass delete clears the first attempt's checkpoint, so the
    response names the retry's pass 0 alone."""
    path = _setup_success_env(tmp_path, monkeypatch, max_antenna_repair_iterations=0)
    _stub_openroad_success(monkeypatch)
    state = {"violations": {0: 3}}
    _stub_merge_def_to_gds(monkeypatch)
    succeeding = place_and_route.subprocess.run

    def fake_run(cmd, **kwargs):
        name = Path(cmd[-1]).name if cmd[0] == "openroad" else ""
        if name == f"pnr_{_TOP}_route.tcl":
            _odb(path, 0).write_text("first attempt's checkpoint\n")
            return fake_completed(returncode=1, stdout="KLT_RETRY_BLOCKED_GCELL\n")
        if name == f"pnr_{_TOP}_route_detour.tcl":
            retry = Path(cmd[-1])
            directory = (
                retry.read_text().splitlines()[0].removeprefix("set klt_detour_dir ")
            )
            (Path(directory) / "congestion.rpt").touch()
            _walk(retry.read_text(), state)
            return _fake_route_success(
                cmd, "KLT_CHECKED_GCELL_DETOUR\nKLT_VERIFIED_GCELL_DETOUR"
            )
        return succeeding(cmd, **kwargs)

    monkeypatch.setattr(subprocess, "run", fake_run)
    report = run_place_and_route(path)
    assert report["status"] == "ok"
    assert _odb(path, 0).read_text() == "fake pass 0 checkpoint\n"
    assert _listed(report) == [(0, 3)]
