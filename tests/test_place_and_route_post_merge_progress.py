"""The steps after the DEF→GDS merge are named as they run (issue #11743).

A routed run of a large block spent hours after its merge in one of the pin
audit, the well check or the SPEF pass, and none of them said which. Each is
now a pass of the merge's own record and stderr log, open until the run
returns. These tests run the full flow with the real merge and audit, a
stubbed OpenROAD and a stubbed extraction.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest

from helpers.subprocess_fakes import fake_completed, patch_openroad_run
from klayout_tools import extract as extract_module
from klayout_tools import place_and_route
from klayout_tools import place_and_route_pin_connectivity as connectivity
from klayout_tools import place_and_route_post_route as post_route
from klayout_tools import place_and_route_well_overlap as well_overlap
from klayout_tools.cli import main
from test_place_and_route_post_route_progress import (
    _PASSES,
    _events,
    _full_flow_env,
    _record,
)

pytestmark = pytest.mark.usefixtures("real_build_identity_git")

pytest.importorskip("klayout.db")

_AUDIT = ["pin_connectivity_audit", "well_overlap_check"]
_MODES = {
    "spef_off": ({}, _AUDIT),
    "spef": (
        {"post_route_spef": True},
        [*_AUDIT, "spef_extraction", "spef_sta"],
    ),
    # `sdf_write` runs inside `spef_sta`, so it finishes first.
    "spef_sdf": (
        {"post_route_spef": True, "post_route_sdf": True},
        [*_AUDIT, "spef_extraction", "sdf_write", "spef_sta"],
    ),
}
_MARKER_LINE = re.compile(r"^catch \{close \[open \{?([^}\]]+)\}? w\]\}$")


def _record_path(tmp_path) -> Path:
    return tmp_path / "artifacts" / "top_post_route_progress.json"


def _wait_for_current(path: Path, name: str) -> dict:
    deadline = time.monotonic() + 30
    while (record := _record(path))["current_pass"] != name:
        assert time.monotonic() < deadline, f"never saw {name}: {record}"
        time.sleep(0.02)
    return record


def _watch_spef_sta(monkeypatch, record_path: Path, seen: dict) -> None:
    """Stand in for the SPEF STA session, reaching its ``write_sdf`` markers."""
    base_run = subprocess.run

    def openroad(cmd, **kwargs):
        if not str(cmd[-1]).endswith("_route_spef.tcl"):
            return base_run(cmd, **kwargs)
        seen["spef_sta"] = _record(record_path)
        for line in Path(cmd[-1]).read_text().splitlines():
            if marker := _MARKER_LINE.match(line):
                path = Path(marker[1])
                if path.name == "finished":
                    # Read while the "session" is still inside `write_sdf`.
                    seen["sdf_write"] = _wait_for_current(record_path, "sdf_write")
                path.touch()
            elif line.startswith("write_sdf "):
                Path(line.split()[-1].strip("{}")).write_text("(DELAYFILE)\n")
        _wait_for_current(record_path, "spef_sta")
        Path(cmd[-2]).write_text("{}")
        return fake_completed()

    patch_openroad_run(monkeypatch, openroad)


def _env(tmp_path, monkeypatch, overrides: dict, seen: dict) -> str:
    """The full flow of :func:`_full_flow_env` with ``overrides`` in the
    request. ``seen`` gets the record as it is on disk inside each post-merge
    phase, taken before that phase does its work."""
    request_path = _full_flow_env(tmp_path, monkeypatch)
    request = json.loads(Path(request_path).read_text())
    Path(request_path).write_text(json.dumps({**request, **overrides}))
    record_path = _record_path(tmp_path)

    def snapshot(phase: str) -> None:
        seen[phase] = _record(record_path)

    def fake_run_extract(path, deck_name, **kwargs):
        snapshot("spef_extraction")
        assert kwargs["progress"] is True
        Path(kwargs["spef_output"]).write_text("fake spef\n")
        return {"parasitics": {"nets": [{"net": "n1"}]}}

    monkeypatch.setattr(extract_module, "run_extract", fake_run_extract)

    real_stream = connectivity._Stream

    def stream(*args, **kwargs):
        # In the audit's forked child: a file is how it reports back.
        (tmp_path / "in_audit.json").write_text(record_path.read_text())
        return real_stream(*args, **kwargs)

    monkeypatch.setattr(connectivity, "_Stream", stream)

    real_masters = well_overlap.inserted_physical_only_masters

    def masters(*args, **kwargs):
        snapshot("well_overlap_check")
        return real_masters(*args, **kwargs)

    monkeypatch.setattr(well_overlap, "inserted_physical_only_masters", masters)

    _watch_spef_sta(monkeypatch, record_path, seen)
    return request_path


def _run(request_path: str) -> int:
    return main(["place-and-route", request_path, "--format", "json"])


@pytest.mark.parametrize("mode", _MODES)
def test_every_executed_phase_is_named_before_it_runs(
    tmp_path, monkeypatch, capsys, mode
):
    overrides, phases = _MODES[mode]
    seen: dict = {}
    request_path = _env(tmp_path, monkeypatch, overrides, seen)

    assert _run(request_path) == 0

    captured = capsys.readouterr()
    assert json.loads(captured.out)["stage_reached"] == "route"

    events = _events(captured.err)
    assert [name for name, event in events if event == "finished"] == [
        *_PASSES,
        *phases,
    ]
    assert sorted(name for name, event in events if event == "started") == sorted(
        [*_PASSES, *phases]
    )

    record = _record(_record_path(tmp_path))
    assert (record["status"], record["current_pass"]) == ("complete", None)
    assert [entry["pass"] for entry in record["passes"]] == [*_PASSES, *phases]
    assert all(entry["elapsed_s"] >= 0.0 for entry in record["passes"])

    seen["pin_connectivity_audit"] = json.loads(
        (tmp_path / "in_audit.json").read_text()
    )
    assert sorted(seen) == sorted(phases)
    assert not list((tmp_path / "artifacts").glob(".klt-markers-*"))
    for phase, snapshot in seen.items():
        assert snapshot["status"] == "in_progress"
        assert snapshot["current_pass"] == phase
        finished = [entry["pass"] for entry in snapshot["passes"]]
        assert finished[: len(_PASSES)] == _PASSES  # the merge history stays


@pytest.mark.parametrize(
    "phase, target, step",
    [
        ("pin_connectivity_audit", (connectivity, "_measure"), None),
        ("well_overlap_check", (well_overlap, "_report"), None),
        ("spef_extraction", (extract_module, "run_extract"), None),
        ("spef_sta", None, None),
        ("sdf_write", None, "spef_sta"),
    ],
)
def test_a_raised_error_identifies_the_failed_phase(
    tmp_path, monkeypatch, capsys, phase, target, step
):
    overrides, phases = _MODES["spef_sdf"]
    request_path = _env(tmp_path, monkeypatch, overrides, {})

    def explode(*args, **kwargs):
        raise KeyError("phase exploded")

    if target is not None:
        monkeypatch.setattr(*target, explode)
    else:
        base_run = subprocess.run

        def openroad(cmd, **kwargs):
            if not str(cmd[-1]).endswith("_route_spef.tcl"):
                return base_run(cmd, **kwargs)
            if phase == "sdf_write":
                started = next(
                    match[1]
                    for line in Path(cmd[-1]).read_text().splitlines()
                    if (match := _MARKER_LINE.match(line))
                )
                Path(started).touch()
                _wait_for_current(_record_path(tmp_path), "sdf_write")
            return fake_completed(returncode=1, stderr="phase exploded")

        patch_openroad_run(monkeypatch, openroad)

    assert _run(request_path) == 1

    captured = capsys.readouterr()
    assert captured.out == ""
    error = json.loads(captured.err[captured.err.rindex("\n{") + 1 :])["error"]
    assert error["step"] == (step or phase)
    assert "phase exploded" in error["message"]
    record = _record(_record_path(tmp_path))
    assert record["status"] == "failed"
    assert record["current_pass"] == phase
    assert "phase exploded" in record["error"]
    finished = [entry["pass"] for entry in record["passes"]]
    assert finished[: len(_PASSES)] == _PASSES
    assert phase not in finished
    assert not list((tmp_path / "artifacts").glob(".klt-markers-*"))


#: A full `klt place-and-route` child, stubbed as above, whose named phase
#: never returns. It writes its pid to the marker once inside it: the audit's
#: is the forked worker's, which must not outlive the killed parent.
_CHILD = """
import os, pathlib, signal, sys, time
import pytest

sys.path.insert(0, sys.argv[1])
phase, tmp, marker = sys.argv[2], pathlib.Path(sys.argv[3]), pathlib.Path(sys.argv[4])

from klayout_tools import extract, place_and_route_pin_connectivity as connectivity
from klayout_tools.cli import main
import test_place_and_route_post_merge_progress as tests


def blocked(*args, **kwargs):
    staged = marker.with_suffix(".tmp")
    staged.write_text(str(os.getpid()))
    os.replace(staged, marker)
    time.sleep(600)


patch = pytest.MonkeyPatch()
request = tests._env(tmp, patch, tests._MODES["spef"][0], {})
if phase == "pin_connectivity_audit":
    patch.setattr(connectivity, "_Stream", blocked)
else:
    patch.setattr(extract, "run_extract", blocked)
signal.signal(signal.SIGTERM, signal.SIG_DFL)
sys.exit(main(["place-and-route", request, "--format", "json"]))
"""


def _alive(pid: int) -> bool:
    try:
        stat = Path(f"/proc/{pid}/stat").read_text()
    except OSError:
        return False
    return stat.rsplit(")", 1)[1].split()[0] != "Z"


@pytest.mark.skipif(sys.platform != "linux", reason="POSIX signals and /proc")
@pytest.mark.parametrize("phase", ["pin_connectivity_audit", "spef_extraction"])
def test_a_killed_run_names_the_stalled_phase(tmp_path, phase):
    marker = tmp_path / "blocked"
    child = subprocess.Popen(
        [sys.executable, "-c", _CHILD, str(Path(__file__).parent), phase]
        + [str(tmp_path), str(marker)],
        cwd=tmp_path,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    deadline = time.monotonic() + 180
    while not marker.exists():
        if child.poll() is not None or time.monotonic() > deadline:
            child.kill()
            out, err = child.communicate()
            pytest.fail(f"child never reached {phase}:\n{out}\n{err}")
        time.sleep(0.05)
    child.send_signal(signal.SIGTERM)
    # Returns only once every holder of the pipes is gone, the worker too.
    out, err = child.communicate(timeout=30)

    assert child.returncode == -signal.SIGTERM
    assert out == ""
    assert (phase, "started") in _events(err)
    assert (phase, "finished") not in _events(err)
    record = _record(_record_path(tmp_path))
    assert (record["status"], record["current_pass"]) == ("in_progress", phase)
    finished = [entry["pass"] for entry in record["passes"]]
    assert finished[: len(_PASSES)] == _PASSES
    worker = int(marker.read_text())
    deadline = time.monotonic() + 30
    while _alive(worker):
        assert time.monotonic() < deadline, f"worker {worker} outlived klt"
        time.sleep(0.05)


def test_marked_pass_leaves_the_files_beside_its_path_alone(tmp_path, capsys):
    path = str(tmp_path / "out.sdf")
    Path(f"{path}.started").write_text("kept")  # not this run's to remove
    Path(f"{path}.finished").mkdir()
    with post_route.post_route_marked_pass("sdf_write", path) as markers:
        assert markers is not None
        for marker in markers:
            assert not os.path.exists(marker)
            Path(marker).touch()
    assert not os.path.exists(os.path.dirname(markers[0]))
    assert Path(f"{path}.started").read_text() == "kept"
    assert Path(f"{path}.finished").is_dir()
    assert capsys.readouterr().err == ""


@pytest.mark.parametrize("path", [None, "missing/out.sdf"])
def test_marked_pass_without_a_place_for_its_files_narrates_nothing(tmp_path, path):
    if path is not None:
        path = str(tmp_path / path)
    with post_route.post_route_marked_pass("sdf_write", path) as markers:
        assert markers is None


def test_marked_pass_whose_part_never_starts_is_not_recorded(tmp_path, capsys):
    with post_route.post_route_progress(str(tmp_path / "out.gds"), hdl_toplevel="top"):
        with post_route.post_route_marked_pass("sdf_write", str(tmp_path / "o.sdf")):
            pass
    assert _record(tmp_path / "out_post_route_progress.json")["passes"] == []
    assert capsys.readouterr().err == ""


def test_marked_pass_is_timed_by_its_producer_not_its_observer(tmp_path, capsys):
    # Both files appear at once, 7.5 s apart by their own timestamps.
    with post_route.post_route_progress(str(tmp_path / "out.gds"), hdl_toplevel="top"):
        with post_route.post_route_marked_pass(
            "sdf_write", str(tmp_path / "o.sdf")
        ) as markers:
            for marker, at in zip(markers, (1_000.0, 1_007.5), strict=True):
                staged = tmp_path / "staged"
                staged.touch()
                os.utime(staged, (at, at))
                os.replace(staged, marker)

    record = _record(tmp_path / "out_post_route_progress.json")
    assert record["passes"] == [{"pass": "sdf_write", "elapsed_s": 7.5}]
    assert "sdf_write finished in 7.5s" in capsys.readouterr().err


def test_marker_times_that_cannot_be_read_are_not_guessed(tmp_path):
    missing = str(tmp_path / "gone")
    assert post_route._seconds_between(missing, missing) is None


def test_marker_names_repeat_and_a_leftover_directory_is_left_alone(tmp_path):
    """Two runs' scripts match, and a killed run's directory is not reused."""
    sdf = str(tmp_path / "top.sdf")
    with post_route.post_route_marked_pass("sdf_write", sdf) as first:
        pass
    with post_route.post_route_marked_pass("sdf_write", sdf) as again:
        pass
    assert first == again
    assert first is not None
    assert not list(tmp_path.iterdir())

    leftover = Path(first[0]).parent
    leftover.mkdir()
    (leftover / "started").write_text("kept")
    with post_route.post_route_marked_pass("sdf_write", sdf) as other:
        assert other is not None
        assert Path(other[0]).parent != leftover
    assert list(tmp_path.iterdir()) == [leftover]
    assert (leftover / "started").read_text() == "kept"


@pytest.mark.skipif(shutil.which("tclsh") is None, reason="needs tclsh")
def test_sdf_is_written_when_its_markers_cannot_be(tmp_path):
    sdf = tmp_path / "top.sdf"
    blocked = tmp_path / "absent"  # no such directory: both `open`s fail
    lines = place_and_route._spef_sta_script_lines(
        checkpoint_in="x.odb",
        liberty_path="x.lib",
        clock_port="clk",
        clock_period_ns=1.0,
        spef_path="x.spef",
        net_names=[],
        sdf_path=str(sdf),
        sdf_markers=(str(blocked / "started"), str(blocked / "finished")),
    )
    first = next(i for i, line in enumerate(lines) if line.startswith("catch "))
    script = tmp_path / "write.tcl"
    script.write_text(
        "proc write_sdf args { close [open [lindex $args end] w] }\n"
        + "\n".join(lines[first : first + 3])
        + "\n"
    )

    subprocess.run(["tclsh", str(script)], check=True)

    assert sdf.is_file()


def test_scope_keeps_the_log_open_after_the_merge(tmp_path, capsys):
    record_path = tmp_path / "out_post_route_progress.json"

    @post_route.post_route_scope
    def run():
        with post_route.post_route_progress(
            str(tmp_path / "out.gds"), hdl_toplevel="top"
        ):
            with post_route.post_route_pass("merge"):
                pass
        assert _record(record_path)["status"] == "in_progress"
        with post_route.post_route_pass("later"):
            pass

    run()

    record = _record(record_path)
    assert record["status"] == "complete"
    assert [entry["pass"] for entry in record["passes"]] == ["merge", "later"]
    capsys.readouterr()
    with post_route.post_route_pass("outside"):  # the log closed with the run
        pass
    assert capsys.readouterr().err == ""
