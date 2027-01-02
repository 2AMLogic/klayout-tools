"""Library stderr lines keep the exit code once the stderr reader has gone
(issue #10414).

Issues #10317 and #10342 guarded the stderr writes of the CLI layer. The
modules beneath it write to stderr as well -- the LVS and extract heartbeats,
DRC's slow-rule and checkpoint notes, the batch backends' job lines, native
KLayout diagnostics. Each used to raise ``BrokenPipeError``, or swallow it,
with the bytes still buffered, so the interpreter's shutdown flush failed and
the process exited ``120`` in place of its own code.

Only a process shows that status, so each case here runs a fresh interpreter
twice: with its stderr read to the end, and with a stderr whose reader closed
before launch. A child that has to wait on a 30 s heartbeat shrinks the
interval first.
"""

from __future__ import annotations

import errno
import os
import re
import sys
import textwrap
from pathlib import Path

import klayout.db as kdb
import pytest

from klayout_tools import artifact_verify, drc_checkpoint, drc_rule_progress
from klayout_tools._broken_pipe import print_best_effort
from klayout_tools._ir_solve_progress import SolveProgress
from klayout_tools.extract_progress import StageTimer
from test_artifact_verify import vendor as vendor
from test_cli import (
    run_klt_with_and_without_a_stderr_reader,
    run_with_and_without_a_stderr_reader,
)

posix_pipes = pytest.mark.skipif(sys.platform == "win32", reason="POSIX pipe semantics")


def _run_child(code: str, cwd: Path, *python_flags: str):
    """Run ``code`` in a fresh interpreter, with and without a stderr reader."""
    return run_with_and_without_a_stderr_reader(
        [sys.executable, *python_flags, "-c", textwrap.dedent(code)], cwd
    )


@pytest.mark.skipif(not hasattr(os, "fork"), reason="needs os.fork")
def test_pre_fork_flush_preserves_exit_code_with_buffered_stderr(tmp_path):
    connected, deserted = _run_child(
        """
        import sys
        from klayout_tools._bounded_call import call_with_time_limit

        sys.stderr = open(2, "w", closefd=False)
        sys.stderr.write("pending")
        sys.exit(call_with_time_limit(lambda note: 7, 30, on_note=print))
        """,
        tmp_path,
    )

    assert connected.returncode == deserted.returncode == 7
    assert connected.stderr == b"pending"


# The heartbeat children wait for the first line instead of sleeping: the
# wrapper tells the main thread once the heartbeat thread's write has
# returned or raised, whichever the code under test does.
_LVS_HEARTBEAT = """
    import sys, threading
    from klayout_tools import lvs_timeout

    written = threading.Event()
    beat = lvs_timeout._beat

    def beat_and_tell(started, context):
        try:
            beat(started, context)
        finally:
            written.set()

    lvs_timeout._beat = beat_and_tell
    lvs_timeout.HEARTBEAT_INTERVAL_S = 0.01
    with lvs_timeout.heartbeat({"cell": "TOP"}):
        assert written.wait(60)
    sys.exit(4)
"""

# A forked process writes this one, so it tells the main thread through memory
# the two share.
_EXTRACT_HEARTBEAT = """
    import mmap, sys, time
    from klayout_tools.extract_progress import StageTimer, active_timer, stage

    written = mmap.mmap(-1, 1)
    timer = StageTimer(progress="heartbeat", heartbeat_s=0.01)
    emit = timer._emit

    def emit_and_tell(message):
        try:
            emit(message)
        finally:
            written[0] = 1

    timer._emit = emit_and_tell
    with active_timer(timer), stage("devices"):
        deadline = time.monotonic() + 60
        while not written[0]:
            assert time.monotonic() < deadline
            time.sleep(0.005)
    sys.exit(4)
"""


@posix_pipes
@pytest.mark.parametrize(
    ("child", "line"),
    [
        pytest.param(
            _LVS_HEARTBEAT,
            rb"klt lvs: comparing netlists, \d+s elapsed \(cell=TOP\)",
            id="lvs-compare-heartbeat",
        ),
        pytest.param(
            _EXTRACT_HEARTBEAT,
            rb"klt extract: devices still running \(\d+s in stage, \d+s total\)",
            id="stage-timer-heartbeat",
        ),
    ],
)
def test_heartbeat_thread_keeps_the_exit_code_without_a_stderr_reader(
    tmp_path, child, line
):
    # `klt lvs` wraps every klayout-engine compare in the first heartbeat, and
    # `klt lvs` / `klt extract` turn the second on whenever stderr is not a
    # TTY: exactly the stderr a supervisor or `2>&1 | head` gives.
    connected, deserted = _run_child(child, tmp_path)

    assert deserted.returncode == connected.returncode == 4
    assert deserted.stdout == connected.stdout == b""
    beats = connected.stderr.splitlines()
    assert beats and all(re.fullmatch(line, beat) for beat in beats)


# Every iteration is due a line, so both writes of a long solve happen at once.
_IR_SOLVE_PROGRESS = """
    import sys
    from klayout_tools import _ir_solve_progress

    _ir_solve_progress.QUIET_SECONDS = 0.0
    progress = _ir_solve_progress.SolveProgress("klt power", sys.stderr)
    progress.step(1, 0.5)
    progress.finish(2, 1e-9, True)
    sys.exit(4)
"""


@posix_pipes
def test_ir_solve_progress_keeps_the_exit_code_without_a_stderr_reader(tmp_path):
    connected, deserted = _run_child(_IR_SOLVE_PROGRESS, tmp_path)

    assert deserted.returncode == connected.returncode == 4
    assert deserted.stdout == connected.stdout == b""
    assert len(connected.stderr.splitlines()) == 2


def _write_narrow_poly_layout(path: Path) -> Path:
    """A sky130 poly shape narrower than the deck allows: `klt drc` exits 3."""
    layout = kdb.Layout()
    top = layout.create_cell("TOP")
    poly = layout.layer(66, 20)
    layout.set_info(poly, kdb.LayerInfo(66, 20, "poly.drawing"))
    top.shapes(poly).insert(kdb.Box(0, 0, 100, 2000))
    layout.write(str(path))
    return path


@posix_pipes
def test_drc_slow_rule_line_keeps_the_exit_code_without_a_stderr_reader(tmp_path):
    layout = _write_narrow_poly_layout(tmp_path / "narrow.gds")
    # Every rule counts as slow, so each one reports as it finishes.
    child = f"""
        import sys
        from klayout_tools import drc_rule_progress
        from klayout_tools.cli import main

        drc_rule_progress.SLOW_RULE_SECONDS = 0.0
        sys.exit(main(["drc", {str(layout)!r}, "--deck", "sky130", "--format", "json"]))
    """

    connected, deserted = _run_child(child, tmp_path)

    assert deserted.returncode == connected.returncode == 3
    assert deserted.stdout == connected.stdout != b""
    lines = connected.stderr.splitlines()
    assert lines and all(
        re.fullmatch(rb"drc: rule \S+ took \d+\.\ds", line) for line in lines
    )


@posix_pipes
def test_drc_checkpoint_note_keeps_the_exit_code_without_a_stderr_reader(tmp_path):
    layout = _write_narrow_poly_layout(tmp_path / "narrow.gds")
    checkpoint = tmp_path / "no-such-directory" / "checkpoint.jsonl"
    env = {**os.environ, drc_checkpoint.CHECKPOINT_ENV: str(checkpoint)}

    connected, deserted = run_klt_with_and_without_a_stderr_reader(
        ["drc", str(layout), "--deck", "sky130", "--format", "json"], tmp_path, env
    )

    assert deserted.returncode == connected.returncode == 3
    assert deserted.stdout == connected.stdout != b""
    assert connected.stderr.startswith(
        f"drc: checkpoint disabled, cannot open {checkpoint}: ".encode()
    )


@posix_pipes
@pytest.mark.parametrize(
    ("call", "line"),
    [
        (
            "sim_batch_progress._heartbeat('j1', None, 30.0)",
            b"klt sim: batch job j1 state=no status.json yet elapsed=30s\n",
        ),
        (
            "sim_batch_observer.report_progress('j1', 'running')",
            b"klt sim: batch job j1: running\n",
        ),
        (
            "sim_set_member.announce_resume('a.json', 1, 3, 5.0)",
            b"klt sim: a.json: job interrupted (Spot reclaimed); resuming member "
            b"(retry 1 of 3) in 5s\n",
        ),
        (
            "sim_batch_harvest._skip_notice({'index': 2, 'job_id': 'j1'}, 'no status')",
            b"klt sim: notice: --resume did not harvest shard 2 (job j1): no status\n",
        ),
    ],
)
def test_batch_progress_line_keeps_the_exit_code_without_a_stderr_reader(
    tmp_path, call, line
):
    module = call.partition(".")[0]
    child = f"""
        import sys
        from klayout_tools import {module}

        {call}
        sys.exit(4)
    """

    connected, deserted = _run_child(child, tmp_path)

    assert deserted.returncode == connected.returncode == 4
    assert deserted.stdout == connected.stdout == b""
    assert connected.stderr == line


@posix_pipes
@pytest.mark.parametrize(
    "native",
    [b"native diagnostic\n", b"no newline to flush it"],
    ids=["whole-line", "partial-line"],
)
def test_forwarded_native_stdout_keeps_the_exit_code_without_a_stderr_reader(
    tmp_path, native
):
    # KLayout prints some reader diagnostics straight to descriptor 1;
    # `_c_stdout` hands them to stderr once the read returns. A partial line
    # stays in the stream's buffer, so only the shutdown flush would meet the
    # closed pipe.
    child = f"""
        import os, sys
        from klayout_tools._c_stdout import native_stdout_to_stderr

        with native_stdout_to_stderr():
            os.write(1, {native!r})
        sys.exit(4)
    """

    connected, deserted = _run_child(child, tmp_path)

    assert deserted.returncode == connected.returncode == 4
    assert deserted.stdout == connected.stdout == b""
    assert connected.stderr == native


@posix_pipes
def test_discarding_output_keeps_the_exit_code_without_a_stderr_reader(tmp_path):
    # A partial line is still buffered when the deck import's redirect starts.
    # The flush then meets the closed pipe; the one made while descriptor 2 is
    # the null device has to drain it, or the shutdown flush exits 120.
    child = """
        import os, sys
        from klayout_tools._process_output import discard_process_output

        sys.stderr.write("buffered before")
        with discard_process_output():
            print("discarded", file=sys.stderr)
            os.write(2, b"discarded too")
        sys.exit(4)
    """

    # `-E`: an inherited PYTHONUNBUFFERED would leave no partial line behind.
    connected, deserted = _run_child(child, tmp_path, "-E")

    assert deserted.returncode == connected.returncode == 4
    assert deserted.stdout == connected.stdout == b""
    assert connected.stderr == b"buffered before"


@posix_pipes
@pytest.mark.parametrize("fmt", ["json", "text"])
def test_vendored_verifier_error_keeps_exit_1_without_a_stderr_reader(
    tmp_path, vendor, fmt
):
    # `-I -S`: only the stdlib can satisfy the vendored file's imports.
    cmd = [sys.executable, "-I", "-S", str(vendor), "absent.json"]
    cmd += ["--broker", "http://127.0.0.1:9", "--format", fmt]

    connected, deserted = run_with_and_without_a_stderr_reader(cmd, tmp_path)

    assert deserted.returncode == connected.returncode == 1
    assert deserted.stdout == connected.stdout == b""
    assert b"absent.json" in connected.stderr


@posix_pipes
def test_vendored_verifier_progress_keeps_the_exit_code_without_a_stderr_reader(
    tmp_path, vendor
):
    child = f"""
        import sys

        sys.path.insert(0, {str(vendor.parent)!r})
        import artifact_verify

        artifact_verify.progress_to_stderr("klt artifact verify: 1 of 2 checked")
        sys.exit(4)
    """

    connected, deserted = _run_child(child, tmp_path, "-I", "-S")

    assert deserted.returncode == connected.returncode == 4
    assert deserted.stdout == connected.stdout == b""
    assert connected.stderr == b"klt artifact verify: 1 of 2 checked\n"


# --- A progress line that never failed the run still never does -------------


class _Unwritable:
    """A stream without a descriptor whose every write fails with ``error``."""

    def __init__(self, error: OSError) -> None:
        self._error = error

    def write(self, text: str) -> int:
        raise self._error

    def flush(self) -> None:
        pass


def _closed_file(tmp_path: Path):
    stream = (tmp_path / "stderr.log").open("w")
    stream.close()
    return stream


_BROKEN_STREAMS = {
    "closed-stream-object": _closed_file,
    "full-disk": lambda _: _Unwritable(OSError(errno.ENOSPC, "No space left")),
    "reader-gone-no-descriptor": lambda _: _Unwritable(
        BrokenPipeError(errno.EPIPE, "Broken pipe")
    ),
}

_BEST_EFFORT_LINES = {
    "drc-slow-rule": lambda: drc_rule_progress._report_slow_rule("poly.width.1", 6.0),
    "drc-checkpoint-note": lambda: drc_checkpoint._note("drc: checkpoint disabled"),
    # `klt power` hands the solve's reporter `sys.stderr` (issue #11561).
    "ir-solve-progress": lambda: SolveProgress("klt power", sys.stderr)._emit("1"),
    # The timer takes its default stream when it is built.
    "stage-timer": lambda: StageTimer(progress="heartbeat")._emit("devices started"),
    "artifact-verify-progress": lambda: artifact_verify.progress_to_stderr("1 of 2"),
}


@pytest.mark.parametrize("broken", _BROKEN_STREAMS)
@pytest.mark.parametrize("line", _BEST_EFFORT_LINES)
def test_best_effort_line_raises_nothing_on_a_broken_stderr(
    tmp_path, monkeypatch, line, broken
):
    # A stderr nobody can write to never fails the run (promised before issue
    # #10414, and by every progress writer since); silencing the stream on
    # EPIPE must not narrow that to EPIPE.
    monkeypatch.setattr(sys, "stderr", _BROKEN_STREAMS[broken](tmp_path))

    _BEST_EFFORT_LINES[line]()


@posix_pipes
def test_best_effort_line_silences_the_stream_it_was_given():
    # `StageTimer` writes to a caller-supplied stream, so the remedy acts on
    # that stream: its descriptor ends up on the null device and the bytes
    # the failed write left buffered drain there.
    read_end, write_end = os.pipe()
    os.close(read_end)
    with os.fdopen(write_end, "w") as stream:
        print_best_effort("devices still running", stream)

        stream.flush()
        assert os.path.samestat(os.fstat(stream.fileno()), os.stat(os.devnull))


def test_best_effort_line_reaches_the_stream_it_was_given(tmp_path, capsys):
    log = tmp_path / "progress.log"
    with log.open("w") as stream:
        print_best_effort("devices still running", stream)

        # Flushed as it is written: a heartbeat is read while the run goes on.
        assert log.read_text() == "devices still running\n"
    assert capsys.readouterr() == ("", "")


def test_best_effort_line_defaults_to_stderr(capsys):
    print_best_effort("drc: rule poly.width.1 took 6.0s")

    assert capsys.readouterr() == ("", "drc: rule poly.width.1 took 6.0s\n")
