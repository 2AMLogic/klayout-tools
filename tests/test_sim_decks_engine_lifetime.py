"""Issue #10199: a terminated deck runner leaves streams and no live engine."""

from __future__ import annotations

import contextlib
import os
import signal
import subprocess
import sys
import time
from pathlib import Path
from unittest.mock import patch

import pytest

from test_sim_decks import run_local, write_request
from test_sim_decks_attach_mismatch import _tree
from test_sim_decks_partial_streams import (
    _CUT,
    _STDERR,
    _STDERR_NAME,
    _STDOUT,
    _STDOUT_NAME,
    _one_deck,
)


def test_a_missing_shebang_interpreter_is_still_a_launch_failure(tmp_path):
    request = _one_deck(tmp_path, "* caller deck\n", timeout_s=30)
    engine = Path(request["options"]["ngspice_binary"])
    engine.write_text(f"#!{tmp_path / 'missing-interpreter'}\n", encoding="utf-8")

    report = run_local(tmp_path, request)

    assert report["status"] == "error"
    unit = report["units"][0]
    assert unit["exit_code"] is None
    assert [d["code"] for d in unit["diagnostics"]] == ["engine_not_found"]
    unit_dir = tmp_path / "out" / "u0"
    assert (unit_dir / _STDOUT_NAME).read_bytes() == b""
    assert (unit_dir / _STDERR_NAME).read_bytes() == b""
    assert (unit_dir / "unit.json").is_file()


def test_a_runner_killed_from_outside_leaves_the_transcript_and_no_record(tmp_path):
    """The issue: a real ``klt sim`` whose engine is still running is
    killed -- runner and engine, the way a Spot reclaim takes the instance.
    What the engine had flushed is in the unit tree; the completion record
    and the report are not, so nothing mistakes the unit for a finished one."""
    request = _one_deck(tmp_path, "* block\n", timeout_s=600)
    path = write_request(tmp_path, request)
    outdir = tmp_path / "out"
    runner = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "klayout_tools.cli",
            "sim",
            str(path),
            "--backend",
            "local",
            "--format",
            "json",
            "--outdir",
            str(outdir),
        ],
        start_new_session=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    unit_dir = outdir / "u0"
    try:
        deadline = time.monotonic() + 60
        while not (flushed := _CUT.items() <= _tree(unit_dir).items()):
            assert runner.poll() is None, runner.communicate()
            assert time.monotonic() < deadline, _tree(unit_dir)
            time.sleep(0.05)
        # Both observed on disk while the engine is still running.
        assert flushed and runner.poll() is None
        os.killpg(runner.pid, signal.SIGKILL)
        runner.wait(timeout=30)
    finally:
        if runner.poll() is None:
            os.killpg(runner.pid, signal.SIGKILL)

    assert (unit_dir / _STDOUT_NAME).read_bytes() == _STDOUT
    assert (unit_dir / _STDERR_NAME).read_bytes() == _STDERR
    assert not (unit_dir / "unit.json").exists()
    assert not (unit_dir / "exited").exists()


@pytest.mark.skipif(sys.platform != "linux", reason="Linux parent-death signal")
@pytest.mark.parametrize("signum", [signal.SIGTERM, signal.SIGKILL])
@pytest.mark.parametrize("backend", ["local", "local-parallel"])
def test_runner_only_termination_stops_every_engine(tmp_path, signum, backend):
    """Even silent engines in pool threads die when only the runner dies."""
    request = _one_deck(tmp_path, "* block\n", timeout_s=600)
    if backend == "local-parallel":
        request["decks"].append({**request["decks"][0], "id": "u1"})
        request["options"]["max_workers"] = 2
    path = write_request(tmp_path, request)
    outdir = tmp_path / "out"
    unit_dirs = [outdir / deck["id"] for deck in request["decks"]]
    runner = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "klayout_tools.cli",
            "sim",
            str(path),
            "--backend",
            backend,
            "--format",
            "json",
            "--outdir",
            str(outdir),
        ],
        start_new_session=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    try:
        deadline = time.monotonic() + 60
        while not all(
            _CUT.items() <= _tree(unit_dir).items()
            and (unit_dir / "engine.pid").is_file()
            and (unit_dir / "engine.pid").read_text().isdigit()
            for unit_dir in unit_dirs
        ):
            assert runner.poll() is None, runner.communicate()
            assert time.monotonic() < deadline
            time.sleep(0.05)
        pids = [int((unit_dir / "engine.pid").read_text()) for unit_dir in unit_dirs]
        runner.send_signal(signum)  # Only the runner, never its process group.
        runner.wait(timeout=30)
        deadline = time.monotonic() + 5
        while any(_engine_is_alive(pid) for pid in pids):
            assert time.monotonic() < deadline, f"engine survived: {pids}"
            time.sleep(0.05)
        for unit_dir in unit_dirs:
            assert _CUT.items() <= _tree(unit_dir).items()
            assert not (unit_dir / "unit.json").exists()
    finally:
        with contextlib.suppress(ProcessLookupError):
            os.killpg(runner.pid, signal.SIGKILL)
        runner.wait(timeout=30)


def _engine_is_alive(pid: int) -> bool:
    try:
        stat = Path(f"/proc/{pid}/stat").read_text()
    except (FileNotFoundError, ProcessLookupError):
        # The process can be reaped before open() or before the subsequent read().
        return False
    # A terminated child may be a zombie until its new parent reaps it.
    return stat.rsplit(")", 1)[1].split()[0] not in ("Z", "X")


def test_engine_reaped_during_stat_read_is_gone():
    with patch.object(Path, "read_text", side_effect=ProcessLookupError):
        assert not _engine_is_alive(123)


@pytest.mark.skipif(sys.platform != "linux", reason="Linux launch handshake")
def test_interrupt_during_launch_handshake_reaps_the_child(tmp_path, monkeypatch):
    from unittest.mock import Mock

    from klayout_tools import sim_decks_engine

    real_popen = subprocess.Popen
    processes = []

    def popen(*args, **kwargs):
        process = real_popen(*args, **kwargs)
        processes.append(process)
        return process

    real_fdopen = os.fdopen

    @contextlib.contextmanager
    def interrupted_read(fd, mode):
        with real_fdopen(fd, mode):
            yield Mock(read=Mock(side_effect=KeyboardInterrupt))

    monkeypatch.setattr(sim_decks_engine.os, "fdopen", interrupted_read)
    monkeypatch.setattr(sim_decks_engine.subprocess, "Popen", popen)
    with (
        (tmp_path / _STDOUT_NAME).open("wb") as stdout,
        (tmp_path / _STDERR_NAME).open("wb") as stderr,
        pytest.raises(KeyboardInterrupt),
    ):
        sim_decks_engine.spawn_engine_process(
            [sys.executable, "-c", "import time; time.sleep(600)"],
            cwd=str(tmp_path),
            stdout=stdout,
            stderr=stderr,
        )
    assert len(processes) == 1 and processes[0].returncode == -signal.SIGKILL


def test_other_platforms_use_the_direct_spawn(tmp_path, monkeypatch):
    from klayout_tools import sim_decks_engine

    monkeypatch.setattr(sim_decks_engine.sys, "platform", "darwin")
    with (
        (tmp_path / _STDOUT_NAME).open("wb") as stdout,
        (tmp_path / _STDERR_NAME).open("wb") as stderr,
    ):
        process = sim_decks_engine.spawn_engine_process(
            [sys.executable, "-c", "print('engine')"],
            cwd=str(tmp_path),
            stdout=stdout,
            stderr=stderr,
        )
        assert process.wait(timeout=10) == 0
    assert (tmp_path / _STDOUT_NAME).read_bytes() == b"engine\n"
