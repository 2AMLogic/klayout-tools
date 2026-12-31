"""Issue #12336: a deck reducer that is stopped, fails to publish or has lost its
streams.

The fixtures are :mod:`test_sim_decks_reduce`'s. No test makes a network call.
"""

from __future__ import annotations

import hashlib
import os
import shutil
import signal
import sys
import time
from pathlib import Path

import pytest

from klayout_tools import sim, sim_decks_engine, sim_decks_reduce
from test_sim_decks import write_request
from test_sim_decks_reduce import (
    _approve,
    _codes,
    _files,
    _request,
    _setup,  # noqa: F401 - the autouse fixture applies to this module too
    _unit,
)

# --------------------------------------------------------------------------- #
# Stopping the reducer's children
# --------------------------------------------------------------------------- #


def _gone(pid: int) -> bool:
    """Whether ``pid`` stops running (an unreaped zombie has) within 10 s."""
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        try:
            os.kill(pid, 0)
            stat = Path(f"/proc/{pid}/stat")
            if stat.exists() and stat.read_text().rsplit(")", 1)[1].split()[0] == "Z":
                return True
        except (FileNotFoundError, ProcessLookupError):
            return True
        time.sleep(0.02)
    os.kill(pid, signal.SIGKILL)  # do not leave it behind a failing test
    return False


@pytest.mark.skipif(os.name != "posix", reason="POSIX process groups")
def test_a_timed_out_reducer_takes_its_children_with_it(tmp_path):
    pidfile = tmp_path / "child.pid"
    mode = f"child:{pidfile}"
    unit = _unit(tmp_path, "a", 300, mode)
    unit["reduce"]["timeout_s"] = 5
    write_request(tmp_path, _request(tmp_path, unit, backend="local"))

    report = sim.run_sim(
        str(tmp_path / "request.json"),
        artifacts_dir=str(tmp_path / "out"),
        command_approvals=_approve(tmp_path, mode),
    )

    assert _codes(report["units"][0]) == ["reducer_timeout"]
    assert _gone(int(pidfile.read_text()))


#: A shell-like reducer that delegates to a child, records it, and waits.
_PARENT = """\
import subprocess, sys
child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
print(child.pid, flush=True)
if sys.argv[1] == "wait":
    child.wait()
"""


@pytest.mark.skipif(os.name != "posix", reason="POSIX process groups")
@pytest.mark.parametrize("stop", ["kill", "signal", "exit"])
def test_every_way_a_reducer_stops_stops_its_children(tmp_path, stop):
    """``signal`` is cancellation: a group signal reaches the supervisor, not
    the reducer's own group."""
    log = tmp_path / "stdout"
    with log.open("wb") as out, (tmp_path / "stderr").open("wb") as err:
        process = sim_decks_engine.spawn_reducer_process(
            [sys.executable, "-c", _PARENT, "return" if stop == "exit" else "wait"],
            cwd=str(tmp_path),
            stdout=out,
            stderr=err,
        )
        deadline = time.monotonic() + 30
        while not log.read_bytes().endswith(b"\n"):
            assert time.monotonic() < deadline
            time.sleep(0.02)
        if stop == "kill":
            process.kill()
        elif stop == "signal":
            process._supervisor.send_signal(signal.SIGTERM)
        returncode = process.wait(timeout=30)

    assert returncode == (0 if stop == "exit" else -signal.SIGKILL)
    assert _gone(int(log.read_text()))


@pytest.mark.skipif(os.name != "posix", reason="POSIX process groups")
def test_a_signal_buffered_before_the_supervisor_waits_stops_the_group(
    tmp_path, capfdbinary
):
    stop_read, stop_write = os.pipe()
    wake_read, wake_write = os.pipe()
    os.write(wake_write, bytes([signal.SIGTERM]))
    with (tmp_path / "stdout").open("wb") as out:
        sim_decks_engine._supervise(
            stop_read,
            out.fileno(),
            [sys.executable, "-c", "import time; time.sleep(60)"],
            wake_read,
        )
    for fd in (stop_read, stop_write, wake_read, wake_write):
        os.close(fd)
    assert capfdbinary.readouterr().out == f"0\n{-signal.SIGKILL}\n".encode()


# --------------------------------------------------------------------------- #
# Publication and resume integrity
# --------------------------------------------------------------------------- #


def test_a_failed_copy_leaves_no_partial_output(tmp_path, monkeypatch):
    unit = _unit(tmp_path, "a", 300, "ok")
    unit["outputs"] = ["summary.json", "scratch.tmp"]
    write_request(tmp_path, _request(tmp_path, unit, backend="local"))
    copyfile = shutil.copyfile

    def short_write(source, dest):
        if Path(source).name == "summary.json":
            Path(dest).write_bytes(b'{"b')
            raise OSError("I/O error")
        return copyfile(source, dest)

    monkeypatch.setattr(sim_decks_reduce.shutil, "copyfile", short_write)

    report = sim.run_sim(
        str(tmp_path / "request.json"),
        artifacts_dir=str(tmp_path / "out"),
        command_approvals=_approve(tmp_path, "ok"),
    )

    row = report["units"][0]
    assert _codes(row) == ["reducer_publish_failed"]
    assert "summary.json" in row["diagnostics"][0]["message"]
    assert row["outputs"] == ["scratch.tmp"]
    assert row["missing_outputs"] == ["summary.json"]
    assert row["output_sha256"]["summary.json"] is None
    assert _files(tmp_path / "out" / "a") == {
        "scratch.tmp",
        "unit.json",
        "stdout.bin",
        "stderr.bin",
        "reducer_stdout.bin",
        "reducer_stderr.bin",
    }


@pytest.mark.parametrize("stream", ["reducer_stdout.bin", "reducer_stderr.bin"])
@pytest.mark.parametrize("damage", ["removed", "changed"])
def test_resume_does_not_reuse_a_unit_with_a_damaged_reducer_stream(
    tmp_path, stream, damage
):
    write_request(
        tmp_path,
        _request(tmp_path, _unit(tmp_path, "a", 300, "ok"), backend="local"),
    )
    approvals = _approve(tmp_path, "ok")

    def run(**kwargs):
        return sim.run_sim(
            str(tmp_path / "request.json"),
            artifacts_dir=str(tmp_path / "out"),
            command_approvals=approvals,
            **kwargs,
        )["units"][0]

    first = run()
    path = tmp_path / "out" / "a" / stream
    field = stream.removeprefix("reducer_").removesuffix(".bin") + "_sha256"
    assert first["reduce"][field] == hashlib.sha256(path.read_bytes()).hexdigest()
    if damage == "removed":
        path.unlink()
    else:
        path.write_bytes(b"not what the reducer printed")

    again = run(resume=True)

    assert again["resumed"] is False
    assert again["status"] == "pass"
    assert path.is_file()
