"""A native deck's deadline and output cover the actual worker behind its launcher."""

from __future__ import annotations

import os
import signal
import time
from contextlib import suppress
from pathlib import Path

import pytest

from helpers.proc_liveness import alive
from klayout_tools.drc_klayout_launch import launch_klayout_deck
from klayout_tools.drc_klayout_progress import DeckWatch, KlayoutDeckTimeout

pytestmark = pytest.mark.skipif(os.name != "posix", reason="uses POSIX wrapper scripts")


@pytest.fixture(params=[False, True], ids=["scratch", "retained"])
def launch(tmp_path, monkeypatch, request):
    monkeypatch.chdir(tmp_path)

    def run(script, timeout_s):
        binary = tmp_path / "klayout"
        binary.write_text("#!/bin/sh\n" + script)
        binary.chmod(0o755)
        return launch_klayout_deck(
            str(binary),
            "deck.drc",
            input_path="input.gds",
            report_path="report.lyrdb",
            timeout_s=timeout_s,
            raw_log_dir=tmp_path if request.param else None,
        )

    return run


def test_deck_cannot_finish_past_deadline_during_slow_log_read(launch, monkeypatch):
    read = DeckWatch.read

    def slow_read(self, tail, elapsed_s):
        # Release the worker only once the first scan starts. Left running, it
        # would finish after the deadline but before this read returns.
        read(self, tail, elapsed_s)
        if not Path("reading").exists():
            Path("reading").touch()
            time.sleep(1.5)

    monkeypatch.setattr(DeckWatch, "read", slow_read)
    script = (
        "echo 'klt-drc-progress: loaded'\n"
        "while [ ! -e reading ]; do sleep 0.01; done\n"
        "echo 'klt-drc-progress: last flush'\n"
        "sleep 1\n"
        "touch completed\n"
    )
    with pytest.raises(KlayoutDeckTimeout) as exc:
        launch(script, timeout_s=0.75)
    assert exc.value.details["last_progress"] == "last flush"
    assert not Path("completed").exists()


def test_failed_log_read_preserves_timeout(launch, monkeypatch):
    def unreadable(self, tail, elapsed_s):
        raise OSError("cannot read progress")

    monkeypatch.setattr(DeckWatch, "read", unreadable)
    with pytest.raises(KlayoutDeckTimeout) as exc:
        launch("exec sleep 30", timeout_s=0.2)
    assert "progress" not in (exc.value.details or {})


@pytest.mark.parametrize("returncode", [0, 7])
def test_waits_for_worker_output_and_report_after_launcher_exits(launch, returncode):
    result = launch(
        "(sleep 0.2; echo report > report.lyrdb; echo final; echo detail >&2) &\n"
        f"exit {returncode}\n",
        timeout_s=5,
    )
    assert result.returncode == returncode
    assert result.stdout == "final\n"
    assert result.stderr == "detail\n"
    assert Path("report.lyrdb").read_text() == "report\n"


@pytest.mark.parametrize("wrapper_exit", ["wait", "exit 0"])
def test_timeout_stops_worker_even_when_launcher_exits(launch, wrapper_exit):
    script = (
        "(echo 'klt-drc-progress: running'; exec sleep 30) &\n"
        f'echo "$!" > worker.pid\n{wrapper_exit}\n'
    )
    try:
        with pytest.raises(KlayoutDeckTimeout) as exc:
            launch(script, timeout_s=1)
        assert exc.value.details["last_progress"] == "running"
        if Path("/proc/self/status").is_file():
            assert exc.value.details["peak_rss_bytes"] > 0
        pid = int(Path("worker.pid").read_text())
        deadline = time.monotonic() + 1
        while alive(pid) and time.monotonic() < deadline:
            time.sleep(0.01)
        assert not alive(pid)
    finally:
        if Path("worker.pid").exists():
            with suppress(ProcessLookupError):
                os.kill(int(Path("worker.pid").read_text()), signal.SIGKILL)
