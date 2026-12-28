"""Lifecycle of the stderr heartbeat between LVS compare passes, and what a
stderr nobody reads does to it (issue #10747).

The heartbeat is written from a daemon thread while an in-process compare
runs, and from the parent's wait under ``options.compare_timeout_s``. Only a
process shows what a full, unread stderr pipe does to those writes: pytest's
capture has neither a reader to lose nor a capacity to exhaust. So those
cases run ``klt lvs`` in a fresh process, on the three-pad checkout of
``tests/lvs_batch_support.py``.
"""

from __future__ import annotations

import json
import math
import os
import re
import subprocess
import sys
import textwrap
import threading
import time
from contextlib import nullcontext

import pytest

from klayout_tools import lvs_timeout
from lvs_batch_support import build_repo
from lvs_batch_support import request as pads_request
from test_erc_progress import _fill, _full_pipe, posix_pipes


@pytest.mark.parametrize("raise_in_body", [False, True], ids=["normal", "exception"])
def test_heartbeat_joins_responsive_worker(monkeypatch, raise_in_body):
    heartbeat = lvs_timeout.heartbeat({})
    worker = heartbeat._thread
    real_join = worker.join
    timeouts = []

    def record_join(timeout=None):
        timeouts.append(timeout)
        real_join(timeout)

    monkeypatch.setattr(worker, "join", record_join)
    expected = (
        pytest.raises(ValueError, match="compare failed")
        if raise_in_body
        else nullcontext()
    )
    with expected, heartbeat:
        if raise_in_body:
            raise ValueError("compare failed")

    assert len(timeouts) == 1
    timeout = timeouts[0]
    assert timeout is not None and 0 < timeout < math.inf
    assert not worker.is_alive()


def test_heartbeat_returns_while_stderr_write_is_blocked(monkeypatch):
    writing = threading.Event()
    release = threading.Event()

    def blocked_beat(started, context):
        writing.set()
        release.wait(5)  # Watchdog so an unbounded join fails instead of hanging.

    monkeypatch.setattr(lvs_timeout, "_beat", blocked_beat)
    monkeypatch.setattr(lvs_timeout, "HEARTBEAT_INTERVAL_S", 0.001)
    heartbeat = lvs_timeout.heartbeat({})
    try:
        with heartbeat:
            assert writing.wait(5)
        assert heartbeat._stop.is_set()
        assert heartbeat._thread.is_alive()
    finally:
        heartbeat._stop.set()
        release.set()
        heartbeat._thread.join(5)
    assert not heartbeat._thread.is_alive()


@posix_pipes
def test_a_beat_a_full_stderr_cannot_take_is_skipped(monkeypatch):
    """A line the pipe has no room for is dropped at once, and the same line
    is written once there is room. A beat still waiting for a reader is
    released before the stream is closed, so a failure cannot hang."""
    read_end, write_end = os.pipe()
    with open(read_end, "rb") as reader, open(write_end, "w") as stream:
        monkeypatch.setattr(sys, "stderr", stream)
        filled = _fill(write_end)
        started = time.monotonic() - 120
        beat = threading.Thread(
            target=lvs_timeout._beat, args=(started, {"cell": "TOP"}), daemon=True
        )
        beat.start()
        try:
            beat.join(5)
            assert not beat.is_alive()
        finally:
            reader.read(filled)
            beat.join(5)
        assert not beat.is_alive()

        lvs_timeout._beat(started, {"cell": "TOP"})
        assert reader.readline() == (
            b"klt lvs: comparing netlists, 120s elapsed (cell=TOP)\n"
        )


_BEAT = re.compile(
    rb"^klt lvs: comparing netlists, \d+s elapsed "
    rb"\(layout_devices=\d+, layout_nets=\d+, layout_pins=\d+, "
    rb"reference_devices=\d+, reference_nets=\d+, reference_pins=\d+\)$"
)

_FLAGS = [[], ["--no-progress"], ["--progress"]]
_FLAG_IDS = ["default", "no-progress", "progress"]

_HELD_COMPARE_CHILD = """
    import sys, threading
    import klayout.db as kdb
    from klayout_tools import lvs_timeout
    from klayout_tools.cli import main

    handled = []
    released = threading.Event()
    compare = kdb.NetlistComparer.compare
    beat = lvs_timeout._beat

    def beat_then_release(started, context):
        beat(started, context)
        handled.append(started)
        if len(handled) >= 3:
            released.set()

    def held(self, *args):
        assert released.wait(20), "no compare heartbeat was handled"
        return compare(self, *args)

    lvs_timeout.HEARTBEAT_INTERVAL_S = 0.01
    lvs_timeout._beat = beat_then_release
    kdb.NetlistComparer.compare = held
    sys.exit(main(["lvs", *sys.argv[1:]]))
"""

_SLOW_COMPARE_CHILD = """
    import sys, time
    import klayout.db as kdb
    from klayout_tools import lvs_timeout
    from klayout_tools.cli import main

    def slow(self, *args):
        time.sleep(60)
        return True

    lvs_timeout.HEARTBEAT_INTERVAL_S = 0.01
    kdb.NetlistComparer.compare = slow
    sys.exit(main(["lvs", *sys.argv[1:]]))
"""

_DEADLINE_S = 1.0


def _lvs(child: str, request: str, *flags: str) -> list[str]:
    return [
        sys.executable,
        "-c",
        textwrap.dedent(child),
        request,
        *flags,
        "--format",
        "json",
    ]


def _beats(stderr: bytes) -> list[bytes]:
    return [
        line for line in stderr.splitlines() if line.startswith(b"klt lvs: comparing")
    ]


def _report(stdout: bytes) -> dict:
    """The report without its wall seconds, which differ per run (#11432)."""
    report = json.loads(stdout)
    report.pop("timing")
    return report


@posix_pipes
@pytest.mark.parametrize("flags", _FLAGS, ids=_FLAG_IDS)
def test_a_full_stderr_pipe_does_not_hold_the_compare_open(tmp_path, flags):
    """The heartbeat thread's line. The child beats every 10 ms, and its
    compare returns only once three heartbeat lines have been handled,
    written or skipped, so every run meets the stderr it is given however
    fast the machine is. A supervisor that drains stdout first still gets
    the report and the exit code of a run whose stderr it reads."""
    repo = build_repo(tmp_path / "repo")
    cmd = _lvs(_HELD_COMPARE_CHILD, "lvs-pads.json", *flags)

    read = subprocess.run(cmd, capture_output=True, cwd=repo, timeout=60)
    with _full_pipe() as stderr:
        ignored = subprocess.run(
            cmd, stdout=subprocess.PIPE, stderr=stderr, cwd=repo, timeout=60
        )

    assert ignored.returncode == read.returncode == 0
    assert _report(ignored.stdout) == _report(read.stdout)
    assert json.loads(read.stdout)["status"] == "match"
    assert len(_beats(read.stderr)) >= 3
    assert all(_BEAT.fullmatch(line) for line in _beats(read.stderr))


@posix_pipes
@pytest.mark.parametrize("flags", _FLAGS, ids=_FLAG_IDS)
def test_a_full_stderr_pipe_lets_the_compare_deadline_fire(tmp_path, flags):
    """The waiting parent's own line. The child's compare outlasts the
    request's deadline, so a line the pipe cannot take would keep the wait
    from reaching it; the run must still end there, ``inconclusive``."""
    repo = build_repo(tmp_path / "repo")
    deadline = repo / "lvs-deadline.json"
    deadline.write_text(
        json.dumps(pads_request("pads", options={"compare_timeout_s": _DEADLINE_S}))
    )
    cmd = _lvs(_SLOW_COMPARE_CHILD, deadline.name, *flags)

    read = subprocess.run(cmd, capture_output=True, cwd=repo, timeout=60)
    with _full_pipe() as stderr:
        ignored = subprocess.run(
            cmd, stdout=subprocess.PIPE, stderr=stderr, cwd=repo, timeout=60
        )

    assert read.returncode == ignored.returncode == 4
    for stdout in (read.stdout, ignored.stdout):
        report = json.loads(stdout)
        assert report["status"] == "inconclusive"
        [timeout] = [
            m for m in report["mismatches"] if m["category"] == "compare.timeout"
        ]
        assert timeout["details"]["code"] == "compare_timeout"
        assert _DEADLINE_S <= timeout["details"]["elapsed_s"] < _DEADLINE_S + 5
    assert len(_beats(read.stderr)) >= 3
    assert all(_BEAT.fullmatch(line) for line in _beats(read.stderr))
