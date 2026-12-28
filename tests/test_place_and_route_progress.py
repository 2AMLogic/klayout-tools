"""Flushed routing-operation boundaries in the route script (issue #11564).

The route stage runs ``global_route``, the initial ``detailed_route`` and
each ``repair_antennas``/reroute pair in one Tcl invocation. A caller that
kills ``klt`` before it returns has no response, so the script itself
writes an entry and a return boundary around each of those operations,
flushed to the retained transcript as it is emitted. The controlled runs
below stand in for the engine with a script on ``PATH`` that evaluates the
generated script's own marker lines and emulates Tcl's stdout channel: a
``puts`` stays buffered until the next ``flush stdout``.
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

from klayout_tools.place_and_route import run_place_and_route
from klayout_tools.place_and_route_progress import (
    ROUTE_OPERATION_BEGIN,
    ROUTE_OPERATION_END,
)
from test_place_and_route import (
    _REAL_GF180MCU_7T_PNR_VARIANT,
    HAVE_OPENROAD,
    _setup_success_env,
    _stage_script,
    _stub_merge_def_to_gds,
    _stub_openroad_success,
)
from test_place_and_route_antenna_ratio_margin import _live_request
from test_place_and_route_eco import _session as _eco_session
from test_place_and_route_eco import repair_script_lines

pytestmark = pytest.mark.usefixtures("real_build_identity_git")

_TCL_MARKER_RE = re.compile(
    r'^puts "KLT_ROUTE_OP_(BEGIN|END) (\S+) t=\[clock seconds\]"$'
)
_MARKER_RE = re.compile(r"^KLT_ROUTE_OP_(BEGIN|END) (\S+) t=(\d+)$")
_POLL_S = 60.0
_POLL_INTERVAL_S = 0.05

#: A stand-in ``openroad`` that evaluates the generated script's marker lines
#: the way Tcl's channel delivers them: ``puts`` buffers, ``flush stdout``
#: writes. ``KLT_FAKE_STALL_OP`` parks the engine inside that operation, after
#: its entry is flushed and before its return; ``KLT_FAKE_EXIT`` ends the run
#: there instead.
_FAKE_ENGINE = """\
import os
import re
import sys
import time
from pathlib import Path

script = Path(sys.argv[-1]).read_text(encoding="utf-8").splitlines()
stall = os.environ.get("KLT_FAKE_STALL_OP")
exit_code = int(os.environ.get("KLT_FAKE_EXIT", "0"))
Path(__file__).with_suffix(".pid").write_text(str(os.getpid()), encoding="utf-8")
marker = r'^puts "KLT_ROUTE_OP_(BEGIN|END) (\\S+) t=\\[clock seconds\\]"$'
buffered = []
for line in script:
    match = re.match(marker, line)
    if match:
        buffered.append(f"KLT_ROUTE_OP_{match[1]} {match[2]} t={int(time.time())}")
    elif line == "flush stdout":
        for item in buffered:
            print(item, flush=True)
        if stall and any(
            re.fullmatch(rf"KLT_ROUTE_OP_BEGIN {re.escape(stall)} t=\\d+", item)
            for item in buffered
        ):
            if exit_code:
                sys.exit(exit_code)
            time.sleep(600)
        buffered = []
"""

#: ``klt`` in miniature: one invocation, then a "response" file with the
#: result, written only once the engine has returned; the process exits with
#: the engine's own status.
_MINI_KLT = (
    "import json, sys\n"
    "from klayout_tools._openroad_engine import run_openroad\n"
    "result = run_openroad(sys.argv[1], sys.argv[2], error_cls=RuntimeError)\n"
    "open(sys.argv[3], 'w').write(json.dumps(\n"
    "    {'returncode': result.returncode, 'stdout': result.stdout}))\n"
    "sys.exit(result.returncode)\n"
)


def _tcl_markers(lines: list[str]) -> list[tuple[str, str]]:
    return [
        (match[1], match[2]) for line in lines if (match := _TCL_MARKER_RE.match(line))
    ]


def _markers(text: str) -> list[tuple[str, str]]:
    return [
        (match[1], match[2])
        for line in text.splitlines()
        if (match := _MARKER_RE.match(line))
    ]


def _timestamps(text: str) -> list[int]:
    return [
        int(match[3]) for line in text.splitlines() if (match := _MARKER_RE.match(line))
    ]


def _expected(repair_passes: int) -> list[tuple[str, str]]:
    operations = ["global_route", "detailed_route:0"]
    for index in range(1, repair_passes + 1):
        operations += [f"repair_antennas:{index}", f"detailed_route:{index}"]
    return [(kind, operation) for operation in operations for kind in ("BEGIN", "END")]


def _route(tmp_path, monkeypatch, **overrides) -> tuple[dict, Path]:
    """A stubbed run's report and its route script, with the stub's own
    retained invocation records removed so only controlled invocations
    remain."""
    request_path = _setup_success_env(tmp_path, monkeypatch, **overrides)
    _stub_openroad_success(monkeypatch)
    _stub_merge_def_to_gds(monkeypatch)
    report = run_place_and_route(request_path)
    script = Path(_stage_script(request_path, "route"))
    shutil.rmtree(script.parent / "openroad-logs")
    return report, script


def _install_fake_engine(tmp_path, monkeypatch) -> Path:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    fake = bin_dir / "openroad"
    fake.write_text(f"#!{sys.executable}\n" + _FAKE_ENGINE, encoding="utf-8")
    fake.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")
    return fake


def _launch(tmp_path, script: Path, response: Path, **env: str) -> subprocess.Popen:
    return subprocess.Popen(
        [sys.executable, "-c", _MINI_KLT, str(script), "metrics.json", str(response)],
        cwd=tmp_path,
        env={**os.environ, **env},
    )


def _route_invocation(tmp_path) -> Path:
    """The retained-log directory of the route script's invocation, once
    its launch snapshot exists."""
    deadline = time.monotonic() + _POLL_S
    while time.monotonic() < deadline:
        directories = [
            path.parent
            for path in (tmp_path / ".klt/place-and-route/openroad-logs").glob(
                "*/invocation.json"
            )
            if json.loads(path.read_text(encoding="utf-8"))["script_name"].endswith(
                "_route.tcl"
            )
        ]
        if directories:
            assert len(directories) == 1
            return directories[0]
        time.sleep(_POLL_INTERVAL_S)
    raise AssertionError("no route invocation snapshot was retained")


def _wait_for_marker(stdout: Path, text: str) -> str:
    deadline = time.monotonic() + _POLL_S
    while time.monotonic() < deadline:
        content = stdout.read_text(encoding="utf-8") if stdout.exists() else ""
        if text in content:
            return content
        time.sleep(_POLL_INTERVAL_S)
    raise AssertionError(f"{text!r} never reached {stdout}")


@pytest.mark.parametrize("passes", [0, 1, 2])
def test_route_script_brackets_each_routing_operation(tmp_path, monkeypatch, passes):
    report, script = _route(tmp_path, monkeypatch, max_antenna_repair_iterations=passes)
    lines = script.read_text(encoding="utf-8").splitlines()

    assert _tcl_markers(lines) == _expected(passes)
    for begin, line in enumerate(lines):
        match = _TCL_MARKER_RE.match(line)
        if match is None or match[1] != "BEGIN":
            continue
        operation = match[2]
        end = next(
            index
            for index in range(begin + 1, len(lines))
            if lines[index].startswith(f'puts "{ROUTE_OPERATION_END} {operation} ')
        )
        body = lines[begin + 2 : end - 1]
        assert lines[begin + 1] == "flush stdout"
        assert lines[end + 1] == "flush stdout"
        if operation == "global_route":
            # The bracket holds the detour helper procs and the call.
            assert "global_route -verbose -congestion_report_file" in " ".join(body)
            assert body[-1] == "}"
        else:
            command = operation.rpartition(":")[0]
            assert body == [line for line in body if line.startswith(command + " ")]
    # A successful control keeps its artifacts and result fields.
    assert report["status"] == "ok"
    assert Path(report["def_path"]).exists()
    assert Path(report["verilog_path"]).exists()
    assert report["route_drc_violation_count"] == 0
    assert report["antenna_violation_count"] == 0


def test_markers_are_the_route_stage_only(tmp_path, monkeypatch):
    _, route_script = _route(tmp_path, monkeypatch)

    for stage in ("floorplan", "place", "cts"):
        script = route_script.with_name(f"pnr_gcd_{stage}.tcl").read_text("utf-8")
        assert "KLT_ROUTE_OP_" not in script


def test_eco_repair_script_brackets_its_single_detailed_route(tmp_path, monkeypatch):
    lines = repair_script_lines(_eco_session(tmp_path, monkeypatch))

    assert _tcl_markers(lines) == [
        ("BEGIN", "detailed_route:0"),
        ("END", "detailed_route:0"),
    ]


@pytest.mark.skipif(not HAVE_OPENROAD, reason="openroad is not installed")
def test_installed_engine_flushes_each_boundary_as_it_is_emitted(tmp_path, monkeypatch):
    _, script = _route(tmp_path, monkeypatch)
    lines = script.read_text(encoding="utf-8").splitlines()
    begin = next(
        index
        for index, line in enumerate(lines)
        if line.startswith(f'puts "{ROUTE_OPERATION_BEGIN} global_route ')
    )
    end = next(
        index
        for index, line in enumerate(lines)
        if line.startswith(f'puts "{ROUTE_OPERATION_END} global_route ')
    )
    # The generated entry lines, then a pause inside the operation, then the
    # generated return lines, under the real engine.
    probe = tmp_path / "probe.tcl"
    probe.write_text(
        "\n".join([*lines[begin : begin + 2], "after 6000", *lines[end : end + 2]])
        + "\n",
        encoding="utf-8",
    )
    stdout = tmp_path / "probe.stdout"
    handle = stdout.open("wb")
    try:
        proc = subprocess.Popen(
            ["openroad", "-no_init", "-exit", str(probe)],
            stdout=handle,
            stderr=subprocess.DEVNULL,
        )
    finally:
        handle.close()
    try:
        live = _wait_for_marker(stdout, f"{ROUTE_OPERATION_BEGIN} global_route t=")
        assert proc.poll() is None
        assert ROUTE_OPERATION_END not in live
        assert proc.wait(timeout=_POLL_S) == 0
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait()

    final = stdout.read_text(encoding="utf-8")
    assert _markers(final) == [("BEGIN", "global_route"), ("END", "global_route")]
    assert _timestamps(final)[1] >= _timestamps(final)[0]


@pytest.mark.skipif(not HAVE_OPENROAD, reason="openroad is not installed")
@pytest.mark.skipif(
    _REAL_GF180MCU_7T_PNR_VARIANT is None,
    reason="no 5LM gf180mcu variant ships gf180mcu_fd_sc_mcu7t5v0",
)
def test_live_route_transcript_records_every_boundary(tmp_path, monkeypatch):
    root, variant = _REAL_GF180MCU_7T_PNR_VARIANT
    monkeypatch.setenv("PDK_ROOT", root)
    monkeypatch.setenv("PDK", variant)
    live = tmp_path / "live"
    request = live / "request.json"
    document = json.loads(
        Path(_live_request(live, "std_cell_output", None)).read_text()
    )
    document["pdk"]["sweep_corners"] = []  # the post-route sweep is not under test
    request.write_text(json.dumps(document), encoding="utf-8")

    report = run_place_and_route(str(request))

    stdout = (_route_invocation(live) / "stdout.log").read_text(encoding="utf-8")
    assert _markers(stdout) == _expected(1)
    stamps = _timestamps(stdout)
    assert stamps == sorted(stamps)
    assert stdout.startswith("OpenROAD ")
    entry = next(
        log
        for log in report["engine_logs"]
        if log["script_name"] == "pnr_top_route.tcl"
    )
    assert (entry["outcome"], entry["returncode"]) == ("exited", 0)
    assert report["route_drc_violation_count"] == 0
    assert Path(report["def_path"]).exists()
    assert Path(report["verilog_path"]).exists()


@pytest.mark.parametrize(
    "stall, completed",
    [
        ("global_route", []),
        ("detailed_route:1", _expected(1)[:6]),
    ],
)
def test_killed_run_retains_the_entry_without_a_return(
    tmp_path, monkeypatch, stall, completed
):
    _, script = _route(tmp_path, monkeypatch, max_antenna_repair_iterations=1)
    fake = _install_fake_engine(tmp_path, monkeypatch)
    response = tmp_path / "response.json"
    klt = _launch(tmp_path, script, response, KLT_FAKE_STALL_OP=stall)
    pid_file = fake.with_suffix(".pid")

    try:
        directory = _route_invocation(tmp_path)
        stdout = directory / "stdout.log"
        _wait_for_marker(stdout, f"{ROUTE_OPERATION_BEGIN} {stall} t=")
        engine_pid = int(pid_file.read_text(encoding="utf-8"))
        # The entry is on disk while klt and the engine are both alive, and
        # the launch snapshot names the invocation.
        assert klt.poll() is None
        os.kill(engine_pid, 0)
        snapshot = json.loads((directory / "invocation.json").read_text("utf-8"))
        assert snapshot["outcome"] == "running"
        assert snapshot["script_name"] == script.name
        assert snapshot["invocation_id"] == directory.name
    finally:
        klt.kill()
        klt.wait()
        if pid_file.exists():
            os.kill(int(pid_file.read_text(encoding="utf-8")), signal.SIGKILL)

    # klt died before the operation returned: no response, the snapshot stays
    # at launch, and the transcript keeps the completed boundaries and the
    # stopped operation's lone entry.
    assert not response.exists()
    assert json.loads((directory / "invocation.json").read_text()) == snapshot
    assert _markers(stdout.read_text()) == [*completed, ("BEGIN", stall)]


def test_control_run_that_returns_leaves_paired_boundaries(tmp_path, monkeypatch):
    _, script = _route(tmp_path, monkeypatch, max_antenna_repair_iterations=2)
    _install_fake_engine(tmp_path, monkeypatch)
    response = tmp_path / "response.json"

    klt = _launch(tmp_path, script, response)
    assert klt.wait(timeout=_POLL_S) == 0

    assert _markers(json.loads(response.read_text())["stdout"]) == _expected(2)
    record = json.loads((_route_invocation(tmp_path) / "invocation.json").read_text())
    assert (record["outcome"], record["returncode"]) == ("exited", 0)


def test_engine_failure_inside_an_operation_keeps_the_error_path(tmp_path, monkeypatch):
    _, script = _route(tmp_path, monkeypatch, max_antenna_repair_iterations=1)
    _install_fake_engine(tmp_path, monkeypatch)
    response = tmp_path / "response.json"

    klt = _launch(
        tmp_path,
        script,
        response,
        KLT_FAKE_STALL_OP="repair_antennas:1",
        KLT_FAKE_EXIT="17",
    )
    assert klt.wait(timeout=_POLL_S) == 17

    # The caller sees the engine's status and the record names the run, as
    # before; the transcript shows the failing operation never returned.
    assert _markers(json.loads(response.read_text())["stdout"]) == [
        *_expected(1)[:4],
        ("BEGIN", "repair_antennas:1"),
    ]
    directory = _route_invocation(tmp_path)
    record = json.loads((directory / "invocation.json").read_text())
    assert (record["outcome"], record["returncode"]) == ("exited", 17)
    assert record["invocation_id"] == directory.name
    assert record["retention_errors"] == []
