"""Per-pass ``detailed_route`` checkpoints of the route stage (issue #11979).

Every pass leaves ``<top>_route_pass_<i>.odb`` once its ``detailed_route``
returns; a repair or reroute that fails later keeps the earlier passes, names
them in the error and in ``<top>_route_checkpoints.json``, and ``--resume
--route-checkpoint <i>`` finishes the stage from one. The fake engine here
walks the generated script in order, so a test sees what the Tcl would do.
The real-engine tier is the ``_LIVE_ONLY`` tests at the end.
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
from klayout_tools.place_and_route_reports import detailed_route_convergence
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
    _write_request,
)
from test_post_route_sta import _LIVE_ONLY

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


# --------------------------------------------------------------------------- #
# Resume from a checkpoint
# --------------------------------------------------------------------------- #


def test_resume_runs_the_repair_from_pass_zero_without_rerouting_it(
    tmp_path, monkeypatch
):
    path, state, _ = _failing_env(tmp_path, monkeypatch)
    state.update(fail_repair=None, read_dbs=[])
    _stub_merge_def_to_gds(monkeypatch)
    report = run_place_and_route(path, resume=True, route_checkpoint=0)
    lines = _route_lines(path)
    assert state["read_dbs"] == [str(_odb(path, 0))]
    assert not any(line.startswith("global_route") for line in lines)
    routes = [i for i, line in enumerate(lines) if line.startswith("detailed_route ")]
    (route,) = routes
    assert _OP_BEGIN.match(lines[route - 2])[2] == "1"
    assert lines[route + 3] == f"klt_route_checkpoint 1 {_odb(path, 1)}"
    for step in (
        "write_guides ",
        "check_antennas -report_file",
        "filler_placement",
        f"write_def {_out_dir(path) / 'gcd.def'}",
        f"write_db {_out_dir(path) / 'gcd_route.odb'}",
    ):
        assert any(line.startswith(step) for line in lines), step
    assert _listed(report) == [(0, 0), (1, 7)]
    assert report["stages"][-1]["route_checkpoints"][0]["odb_path"] == str(
        _odb(path, 0)
    )
    assert report["resume"] == {
        "resumed_stages": ["floorplan", "place", "cts"],
        "route_checkpoint": 0,
    }
    assert report["odb_path"] == str(_out_dir(path) / "gcd_route.odb")
    assert report["def_path"] == str(_out_dir(path) / "gcd.def")
    assert report["route_drc_violation_count"] == 7
    assert any(
        "resumed from the detailed_route pass 0 checkpoint" in warning
        for warning in report["warnings"]
    )
    detailed = report["congestion"]["detailed_route"]
    assert detailed["drc_violations_per_iteration"] is None
    assert (
        "detailed_route.drc_violations_per_iteration"
        in report["congestion"]["null_reasons"]
    )
    assert Path(commit_path(str(_out_dir(path)), _TOP, "route")).exists()
    record = _record(path)
    assert record["status"] == "complete" and _counts(record["checkpoints"]) == [
        (0, 0),
        (1, 7),
    ]


def test_finish_from_the_last_checkpoint_with_no_further_repair(tmp_path, monkeypatch):
    """The reporter's case: a clean pass 0, a repair that cannot converge.
    With ``max_antenna_repair_iterations: 0`` the request resumes from pass 0
    and runs no ``detailed_route`` at all; the normal outputs appear, the
    checkpoint's report is the final one, and the stage commits."""
    path, state, _ = _failing_env(tmp_path, monkeypatch)
    request = json.loads(Path(path).read_text())
    request["max_antenna_repair_iterations"] = 0
    Path(path).write_text(json.dumps(request))
    state.update(fail_repair=None, read_dbs=[])
    _stub_merge_def_to_gds(monkeypatch)
    report = run_place_and_route(path, resume=True, route_checkpoint=0)
    lines = _route_lines(path)
    assert state["read_dbs"] == [str(_odb(path, 0))]
    assert not any(
        line.startswith(("detailed_route ", "global_route", "repair_antennas"))
        for line in lines
    )
    assert any(line.startswith("filler_placement") for line in lines)
    assert _listed(report) == [(0, 0)]
    assert report["stage_reached"] == "route" and report["status"] == "ok"
    assert report["route_drc_violation_count"] == 0
    assert report["stages"][-1]["route_checkpoints"][0]["drc_report_path"] == str(
        _out_dir(path) / "gcd_route_drc.rpt"
    )
    assert Path(report["gds_path"]).exists()
    assert Path(commit_path(str(_out_dir(path)), _TOP, "route")).exists()
    assert not _odb(path, 1).exists()


@pytest.mark.parametrize(
    "mutate, message",
    [
        (
            lambda path, out: (Path(path).parent / "gcd_synth.v").write_text(
                "// edited\n"
            ),
            "were written for different inputs",
        ),
        (
            lambda path, out: (out / "gcd_route_checkpoints.json").unlink(),
            "no route checkpoint record",
        ),
        (lambda path, out: _odb(path, 0).unlink(), "was not completed"),
        (
            lambda path, out: (out / "gcd_route_checkpoints.json").write_text("{"),
            "no route checkpoint record",
        ),
    ],
)
def test_changed_inputs_or_a_missing_checkpoint_refuse_the_resume(
    tmp_path, monkeypatch, mutate, message
):
    path, state, _ = _failing_env(tmp_path, monkeypatch)
    state["fail_repair"] = None
    out = _out_dir(path)
    mutate(path, out)
    record = (
        (out / "gcd_route_checkpoints.json").read_text()
        if (out / "gcd_route_checkpoints.json").exists()
        else None
    )
    with pytest.raises(PlaceAndRouteError, match=message) as caught:
        run_place_and_route(path, resume=True, route_checkpoint=0)
    assert str(caught.value).startswith("--route-checkpoint 0: ")
    assert not Path(commit_path(str(out), _TOP, "route")).exists()
    after = (
        (out / "gcd_route_checkpoints.json").read_text()
        if (out / "gcd_route_checkpoints.json").exists()
        else None
    )
    assert after == record  # a refusal rewrites nothing


def test_a_pass_the_request_does_not_have_is_refused(tmp_path, monkeypatch):
    path = _setup_success_env(tmp_path, monkeypatch, max_antenna_repair_iterations=0)
    _stub_engine(monkeypatch, {"violations": {0: 1}})
    _stub_merge_def_to_gds(monkeypatch)
    assert run_place_and_route(path)["status"] == "ok"
    with pytest.raises(
        PlaceAndRouteError, match="has 1 detailed_route pass\\(es\\) \\(0\\.\\.0\\)"
    ):
        run_place_and_route(path, resume=True, route_checkpoint=1)


@pytest.mark.parametrize(
    "args, message",
    [
        (["--route-checkpoint", "0"], "--route-checkpoint requires --resume"),
        (
            ["--route-checkpoint", "0", "--check", "x.json"],
            "--route-checkpoint cannot be combined with --check",
        ),
        (
            ["--route-checkpoint", "0", "--from-def", "x.def"],
            "--route-checkpoint cannot be combined with --from-def",
        ),
        (
            ["--route-checkpoint", "0", "--eco", "eco.json"],
            "--eco cannot be combined with --route-checkpoint",
        ),
    ],
)
def test_cli_refuses_the_flag_without_resume_or_with_another_mode(
    tmp_path, capsys, args, message
):
    path = str(tmp_path / "request.json")
    Path(path).write_text("{}")
    assert main(["place-and-route", path, "--format", "json", *args]) == 1
    assert message in json.loads(capsys.readouterr().err)["error"]["message"]


def test_cli_resumes_from_the_checkpoint_with_both_flags(tmp_path, monkeypatch, capsys):
    """``--resume --route-checkpoint <pass>`` through the CLI: exit 0, the
    report names the pass, and ``--format text`` prints the stage's list."""
    path, state, _ = _failing_env(tmp_path, monkeypatch)
    state.update(fail_repair=None)
    _stub_merge_def_to_gds(monkeypatch)
    assert (
        main(
            [
                "place-and-route",
                path,
                "--format",
                "json",
                "--resume",
                "--route-checkpoint",
                "0",
            ]
        )
        == 0
    )
    report = json.loads(capsys.readouterr().out)
    assert report["resume"]["route_checkpoint"] == 0
    assert _listed(report) == [(0, 0), (1, 7)]
    state["read_dbs"] = []
    assert (
        main(
            [
                "place-and-route",
                path,
                "--format",
                "text",
                "--resume",
                "--route-checkpoint",
                "0",
            ]
        )
        == 0
    )
    assert "route_checkpoints=" in capsys.readouterr().out


def test_api_refuses_a_negative_pass_a_short_target_and_the_batch_backend(
    tmp_path, monkeypatch
):
    path = _setup_success_env(tmp_path, monkeypatch, target_stage="cts")
    with pytest.raises(PlaceAndRouteError, match="requires --resume"):
        run_place_and_route(path, route_checkpoint=0)
    with pytest.raises(PlaceAndRouteError, match="pass index \\(0 or more\\)"):
        run_place_and_route(path, resume=True, route_checkpoint=-1)
    with pytest.raises(PlaceAndRouteError, match="needs target_stage route"):
        run_place_and_route(path, resume=True, route_checkpoint=0)
    (tmp_path / "route").mkdir()
    path = _setup_success_env(tmp_path / "route", monkeypatch)
    with pytest.raises(PlaceAndRouteError, match="not supported with --backend batch"):
        run_place_and_route(path, resume=True, route_checkpoint=0, backend="batch")


# --------------------------------------------------------------------------- #
# Units
# --------------------------------------------------------------------------- #


def test_convergence_does_not_relabel_a_later_pass_as_the_first():
    """A resumed session has no pass-0 series; its unqualified series is the
    last pass's and must not read as the first pass's."""
    metrics = {"route__drc_errors__iter:0": 9, "route__drc_errors__iter:1": 0}
    assert detailed_route_convergence(metrics)["iteration_count"] == 2
    assert detailed_route_convergence(metrics, first_pass_ran=False) == {
        "first_iteration_drc_violation_count": None,
        "iteration_count": None,
        "drc_violations_per_iteration": None,
        "converged": None,
    }
    scoped = {"route_pass:0__route__drc_errors__iter:0": 3}
    assert (
        detailed_route_convergence(scoped, first_pass_ran=False)["iteration_count"] == 1
    )


def test_clear_keeps_only_the_resumed_pass_and_its_report(tmp_path):
    names = (
        "top_route_pass_0.odb",
        "top_route_pass_1.odb",
        "top_route_pass_1.odb.tmp",
        "top_route_pass_1_drc.rpt",
        "top_route_pass_1_maze.log",
        "top_route_checkpoints.json",
    )
    for name in names:
        (tmp_path / name).write_text("x")
    checkpoints.clear(str(tmp_path), "top", keep=1)
    assert sorted(p.name for p in tmp_path.iterdir()) == [
        "top_route_pass_1.odb",
        "top_route_pass_1_drc.rpt",
    ]
    (only,) = checkpoints.completed(str(tmp_path), "top", 1)
    assert only["pass_index"] == 1 and only["drc_violation_count"] is None
    checkpoints.clear(str(tmp_path), "top")
    assert list(tmp_path.iterdir()) == []


def test_record_is_written_atomically_and_malformed_is_no_record(tmp_path):
    out = str(tmp_path)
    checkpoints.write_record(
        out, "top", input_hash="h", status="running", checkpoints=[]
    )
    assert checkpoints.load_record(out, "top") == {
        "schema": checkpoints.RECORD_SCHEMA,
        "input_hash": "h",
        "status": "running",
        "checkpoints": [],
    }
    assert not (tmp_path / "top_route_checkpoints.json.tmp").exists()
    # A record that cannot be serialised is dropped, never raised.
    checkpoints.write_record(
        out,
        "top",
        input_hash="h",
        status="running",
        checkpoints=[{"pass_index": object()}],
    )
    assert checkpoints.load_record(out, "top")["input_hash"] == "h"  # the old one
    assert not (tmp_path / "top_route_checkpoints.json.tmp").exists()
    for text in ("{", "[]", json.dumps({"schema": "other", "checkpoints": []})):
        (tmp_path / "top_route_checkpoints.json").write_text(text)
        assert checkpoints.load_record(out, "top") is None
    (tmp_path / "top_route_checkpoints.json").write_text(
        json.dumps(
            {
                "schema": checkpoints.RECORD_SCHEMA,
                "input_hash": "h",
                "checkpoints": [{"pass_index": "0"}],
            }
        )
    )
    assert checkpoints.load_record(out, "top") is None


def test_failure_without_a_completed_checkpoint_adds_no_clause(tmp_path):
    exc = PlaceAndRouteError("boom")
    checkpoints.attach_failure(exc, str(tmp_path), "top", final_pass=0, input_hash="h")
    assert str(exc) == "boom"
    assert exc.details == {"route_checkpoints": []}
    assert _record_status(tmp_path) == "failed"


def _record_status(tmp_path: Path) -> str:
    return json.loads((tmp_path / "top_route_checkpoints.json").read_text())["status"]


def test_binding_ignores_the_repair_keys_and_follows_everything_else(tmp_path):
    netlist = tmp_path / "top.v"
    netlist.write_text("module top; endmodule\n")
    request = {
        "seed": 1,
        "max_antenna_repair_iterations": 1,
        "antenna_repair_ratio_margin": 5,
        "stage_timeout_s": 9,
    }
    files = [str(netlist), None]
    base = checkpoints.binding_hash(
        previous_hash="p", request=request, input_files=files
    )
    same = checkpoints.binding_hash(
        previous_hash="p",
        request=request
        | {
            "max_antenna_repair_iterations": 0,
            "antenna_repair_ratio_margin": 0,
            "stage_timeout_s": 1,
        },
        input_files=files,
    )
    assert base == same
    assert base != checkpoints.binding_hash(
        previous_hash="q", request=request, input_files=files
    )
    assert base != checkpoints.binding_hash(
        previous_hash="p", request=request | {"seed": 2}, input_files=files
    )
    netlist.write_text("module top; wire n; endmodule\n")
    assert base != checkpoints.binding_hash(
        previous_hash="p", request=request, input_files=files
    )


# --------------------------------------------------------------------------- #
# Real engine
# --------------------------------------------------------------------------- #


def _live_request(tmp_path: Path, **extra) -> str:
    (tmp_path / "top.v").write_text(
        "module top (output wire out);\n  wire n1;\n"
        "  blocked_gcell_macro u_blk (.L(n1), .R(n1));\n"
        "  sky130_fd_sc_hd__inv_1 u_t (.A(n1), .Y(out));\nendmodule\n"
    )
    (tmp_path / "blk.lef").write_bytes(
        (
            Path(__file__).resolve().parent
            / "fixtures"
            / "place_and_route"
            / "antenna_repair_macro_square.lef"
        ).read_bytes()
    )
    request = {
        "engine": "openroad",
        "netlist": "top.v",
        "hdl_toplevel": "top",
        "pdk": {"cell_library": "sky130_fd_sc_hd", "corner": "tt_025C_1v80"},
        "floorplan": {
            "method": "explicit",
            "die_area_um": [0, 0, 500, 500],
            "core_area_um": [10, 10, 490, 490],
            "site": "unithd",
        },
        "macros": [{"instance": "u_blk", "lef": "blk.lef", "x_um": 69.0, "y_um": 69.0}],
        "io": {"layer_h": "met3", "layer_v": "met2"},
        "seed": 1,
        "target_stage": "route",
    }
    request.update(extra)
    return _write_request(tmp_path / "request.json", request)


@_LIVE_ONLY
def test_live_failed_repair_keeps_a_clean_pass_zero_and_finishes_from_it(
    tmp_path, monkeypatch
):
    """The reported case on the committed fixture (issue #10015): the initial
    route is clean, ``repair_antennas`` fails on ``GRT-0232``. Pass 0's
    checkpoint survives, and the request with ``max_antenna_repair_iterations:
    0`` finishes from it -- no ``detailed_route`` runs -- with the clean
    route's outputs. Measured 2026-12-29 on OpenROAD
    ``26Q3-1510-g6cb3f2b704``, sky130A."""
    monkeypatch.setenv("PDK", "sky130A")
    path = _live_request(tmp_path)
    with pytest.raises(PlaceAndRouteError) as caught:
        run_place_and_route(path, pdk_variant="sky130A")
    (only,) = caught.value.details["route_checkpoints"]
    assert only["pass_index"] == 0 and only["drc_violation_count"] == 0
    odb = Path(only["odb_path"])
    assert odb.is_file() and odb.stat().st_size > 0
    request = json.loads(Path(path).read_text())
    request["max_antenna_repair_iterations"] = 0
    Path(path).write_text(json.dumps(request))
    report = run_place_and_route(
        path, pdk_variant="sky130A", resume=True, route_checkpoint=0
    )
    assert report["status"] == "ok"
    assert report["resume"] == {
        "resumed_stages": ["floorplan", "place", "cts"],
        "route_checkpoint": 0,
    }
    assert report["route_drc_violation_count"] == 0
    assert report["antenna_violation_count"] == 1
    assert report["congestion"]["completeness"]["unrouted_net_count"] == 0
    assert _listed(report) == [(0, 0)]
    lines = _route_lines(path, "top")
    assert not any(
        line.startswith(("detailed_route ", "global_route")) for line in lines
    )
    assert f"read_db {odb}" in lines
    assert any(line.startswith("filler_placement") for line in lines)
    assert Path(report["gds_path"]).is_file()


@_LIVE_ONLY
def test_live_repair_and_reroute_resume_from_pass_zero(tmp_path, monkeypatch):
    """With a 1 um halo the repair succeeds (issue #10015). A stage resumed
    from pass 0 runs ``repair_antennas`` and its reroute on the checkpoint's
    design -- guides and wiring carried by the ODB -- and ends as the full
    run does."""
    monkeypatch.setenv("PDK", "sky130A")
    macro = {
        "instance": "u_blk",
        "lef": "blk.lef",
        "x_um": 69.0,
        "y_um": 69.0,
        "halo": 1.0,
    }
    path = _live_request(tmp_path, macros=[macro])
    full = run_place_and_route(path, pdk_variant="sky130A")
    assert full["status"] == "ok"
    assert full["antenna_violation_count"] == 0
    assert _listed(full) == [(0, 0), (1, 0)]
    Path(commit_path(str(_out_dir(path)), "top", "route")).unlink()
    resumed = run_place_and_route(
        path, pdk_variant="sky130A", resume=True, route_checkpoint=0
    )
    assert resumed["status"] == "ok"
    assert (
        resumed["route_drc_violation_count"] == full["route_drc_violation_count"] == 0
    )
    assert resumed["antenna_violation_count"] == full["antenna_violation_count"]
    assert _listed(resumed) == _listed(full)
    lines = _route_lines(path, "top")
    assert not any(line.startswith("global_route") for line in lines)
    assert sum(line.startswith("repair_antennas ") for line in lines) == 1
    assert sum(line.startswith("detailed_route ") for line in lines) == 1
