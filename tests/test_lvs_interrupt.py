"""A `klt lvs` run ended by a signal reports what it was doing (issue #12536).

A run stopped by its caller's ``timeout`` after an hour left no report at
``-o PATH`` -- or the report of an earlier run -- and no line saying which
stage it was in. The worker here is held in the netlist cleanup by a C call
that keeps its interpreter lock, as KLayout's own call does, and sends the
signal to the CLI process itself once it is there: everything it reported
before the signal is then already in the pipe, so no test waits a guessed time.
A worker that is not held runs on after the signal: what it does then must not
count.

The run reports and then passes the signal on. In these in-process runs the
caller's handler takes it and the run returns its exit code; the `klt`
process itself ends by the signal, which the subprocess test checks.
"""

from __future__ import annotations

import argparse
import contextlib
import ctypes
import gzip
import json
import multiprocessing
import os
import signal
import subprocess
import sys
import textwrap
import threading
import time

import pytest

from klayout_tools import extract_finfet_steps, lvs, lvs_interrupt
from klayout_tools.cli import _lvs_interrupt_cmd, main
from klayout_tools.cli._lvs_interrupt_cmd import emit_interrupted
from klayout_tools.lvs_base import LvsError
from klayout_tools.lvs_interrupt import Interrupted
from test_asap7_finfet import _lib_request, _two_cell_library
from test_erc_progress import _abandoned_pipe, _full_pipe

needs_fork_and_signals = [
    pytest.mark.skipif(sys.platform == "win32", reason="needs fork and signals"),
    pytest.mark.skipif(
        "fork" not in multiprocessing.get_all_start_methods(), reason="needs fork"
    ),
]
pytestmark = needs_fork_and_signals

#: Seconds the held worker would keep its lock if nothing killed it.
_HOLD_S = 30
_OPTIONS = {
    "finfet_bulk": {"nmos": "S"},
    "flatten_layout": True,
    "flatten_reference": True,
}


#: `error.interrupted` of a run that had opened no stage yet.
_STATE = {
    "signal": "SIGTERM",
    "stage": None,
    "stage_seconds": None,
    "elapsed_seconds": 2.0,
    "counts": None,
}

#: Signals the caller's own handler received, in order.
_delivered: list[int] = []


def _swallow(signum, _frame):
    """Stands in for the caller's own handler: it survives the signal, so one
    the run fails to handle fails the test instead of ending the process."""
    _delivered.append(signum)


@pytest.fixture
def handled():
    """Run the test with `_swallow` as the disposition of both signals;
    yields the signals it received."""
    if threading.current_thread() is not threading.main_thread():
        pytest.skip("signal handlers need the main thread")
    _delivered.clear()
    previous = {
        signum: signal.signal(signum, _swallow)
        for signum in (signal.SIGTERM, signal.SIGINT)
    }
    try:
        yield _delivered
    finally:
        for signum, handler in previous.items():
            signal.signal(signum, handler)


@pytest.fixture
def request_path(tmp_path):
    path = tmp_path / "request.json"
    path.write_text(_lib_request(tmp_path, _two_cell_library(tmp_path), _OPTIONS))
    return path


def _signal_from_the_cleanup(monkeypatch, tmp_path, signum):
    """Hold the worker in `netlist_cleanup`, where it signals the CLI process.
    Returns the file the worker writes its process ID to."""
    caller = os.getpid()
    pid_file = tmp_path / "worker.pid"

    def held(*args, **kwargs):
        assert os.getpid() != caller
        pid_file.write_text(str(os.getpid()))
        os.kill(caller, signum)
        ctypes.PyDLL(None).sleep(_HOLD_S)

    monkeypatch.setattr(extract_finfet_steps, "_purge_preserving_named_nets", held)
    return pid_file


def _ended(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return True
    try:
        with open(f"/proc/{pid}/stat") as stat:
            state = stat.read().rsplit(")", 1)[1].split()[0]
    except OSError:
        return False
    # Killed but not yet reaped: an init that never reaps leaves it so.
    return state == "Z"


def _gone(pid: int) -> bool:
    """Whether process ``pid`` has ended, waiting a few seconds for its
    ``SIGKILL`` to land."""
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        if _ended(pid):
            return True
        time.sleep(0.05)
    return False


def test_sigterm_replaces_the_report_with_the_open_step_and_its_counts(
    handled, request_path, tmp_path, capfd, monkeypatch
):
    out = tmp_path / "report.json"
    assert main(["lvs", str(request_path), "-o", str(out), "--format", "json"]) == 0
    assert json.loads(out.read_text())["status"] == "match"  # the older report
    capfd.readouterr()
    pid_file = _signal_from_the_cleanup(monkeypatch, tmp_path, signal.SIGTERM)

    # `--no-progress`: stderr is the envelope alone however slow the host is.
    code = main(
        ["lvs", str(request_path), "-o", str(out), "--format", "json", "--no-progress"]
    )
    captured = capfd.readouterr()

    assert code == 1
    assert captured.out == ""
    envelope = json.loads(captured.err)
    assert json.loads(out.read_text()) == envelope
    assert set(envelope) == {"schema_version", "error"}
    error = envelope["error"]
    assert error["command"] == "lvs"
    assert error["code"] == "interrupted"
    assert list(error) == ["command", "message", "code", "interrupted"]
    assert error["message"].startswith("interrupted by SIGTERM during netlist_cleanup ")
    assert error["message"].endswith("; no LVS verdict was reached")
    progress = error["interrupted"]
    assert list(progress) == [
        "signal",
        "stage",
        "stage_seconds",
        "elapsed_seconds",
        "counts",
    ]
    assert progress["signal"] == "SIGTERM"
    assert progress["stage"] == "netlist_cleanup"
    assert 0 <= progress["stage_seconds"] <= progress["elapsed_seconds"]
    counts = progress["counts"]
    assert list(counts) == ["stage", "devices", "nets", "circuits", "subcircuits"]
    assert counts["stage"] == "netlist_cleanup"
    assert (counts["devices"], counts["circuits"], counts["subcircuits"]) == (2, 3, 2)
    assert counts["nets"] > 0
    # The worker was in a call it could not leave; nothing of the run is left.
    assert _gone(int(pid_file.read_text()))
    # The caller's own handlers are back, and got the signal once the report
    # was written: handling it was for the report alone.
    assert signal.getsignal(signal.SIGTERM) is _swallow
    assert signal.getsignal(signal.SIGINT) is _swallow
    assert handled == [signal.SIGTERM]


def test_sigint_without_an_output_file_reports_on_stderr_alone(
    handled, request_path, tmp_path, capfd, monkeypatch
):
    pid_file = _signal_from_the_cleanup(monkeypatch, tmp_path, signal.SIGINT)

    code = main(["lvs", str(request_path)])
    captured = capfd.readouterr()

    assert code == 1
    assert captured.out == ""
    line = captured.err.splitlines()[-1]
    assert line.startswith("klt lvs: interrupted by SIGINT during netlist_cleanup (")
    assert line.endswith("; no LVS verdict was reached")
    assert _gone(int(pid_file.read_text()))
    assert not (tmp_path / "report.json").exists()
    assert handled == [signal.SIGINT]


@contextlib.contextmanager
def _klt_in_the_cleanup(request_path, tmp_path, out, stderr=subprocess.PIPE):
    """A `klt lvs -o OUT` process whose own worker is held in the cleanup, and
    that worker's process ID."""
    ready = tmp_path / "in-cleanup"
    (tmp_path / "sitecustomize.py").write_text(
        textwrap.dedent(f"""
        import ctypes
        import os
        import signal
        from pathlib import Path

        from klayout_tools import extract_finfet_steps

        # Model a foreground CLI even when CI backgrounds pytest with SIGINT ignored.
        signal.signal(signal.SIGINT, signal.default_int_handler)

        def held(*args, **kwargs):
            ready = Path({str(ready)!r})
            staging = ready.with_suffix(".tmp")
            staging.write_text(str(os.getpid()))
            staging.rename(ready)
            ctypes.PyDLL(None).sleep({_HOLD_S})

        extract_finfet_steps._purge_preserving_named_nets = held
        """)
    )
    env = dict(os.environ, PYTHONPATH=os.pathsep.join([str(tmp_path), *sys.path]))
    argv = ["lvs", str(request_path), "-o", str(out), "--format", "json"]
    with subprocess.Popen(
        [sys.executable, "-m", "klayout_tools.cli", *argv, "--no-progress"],
        env=env,
        stdout=subprocess.PIPE,
        stderr=stderr,
        start_new_session=True,
    ) as cli:
        try:
            deadline = time.monotonic() + 60
            while not ready.exists():
                assert cli.poll() is None, cli.communicate()
                assert time.monotonic() < deadline, "the cleanup never started"
                time.sleep(0.02)
            yield cli, int(ready.read_text())
        finally:
            if cli.poll() is None:
                os.killpg(cli.pid, signal.SIGKILL)


def _older_match(path):
    path.write_text('{"schema_version": 1, "status": "match", "mismatches": []}')
    return path


@pytest.mark.parametrize("stop_worker", [False, True], ids=["cli", "cli-and-worker"])
def test_the_klt_process_writes_the_report_and_still_ends_by_the_signal(
    request_path, tmp_path, stop_worker
):
    """A caller may terminate just the CLI or the whole job."""
    out = _older_match(tmp_path / "report.json")
    with _klt_in_the_cleanup(request_path, tmp_path, out) as (cli, worker):
        cli.send_signal(signal.SIGTERM)
        if stop_worker:
            os.kill(worker, signal.SIGTERM)
        stdout, stderr = cli.communicate(timeout=30)

    assert cli.returncode == -signal.SIGTERM
    assert stdout == b""
    envelope = json.loads(stderr)
    assert json.loads(out.read_text()) == envelope
    state = envelope["error"]["interrupted"]
    assert envelope["error"]["code"] == "interrupted"
    assert (state["signal"], state["stage"]) == ("SIGTERM", "netlist_cleanup")
    assert state["counts"]["stage"] == "netlist_cleanup"
    assert state["counts"]["devices"] == 2
    assert _gone(worker)


@contextlib.contextmanager
def _full_device():
    """A stderr that fails every write, as a full disk does."""
    if not os.path.exists("/dev/full"):
        pytest.skip("needs /dev/full")
    with open("/dev/full", "wb") as device:
        yield device


@pytest.mark.parametrize("signum", [signal.SIGTERM, signal.SIGINT])
@pytest.mark.parametrize("undeliverable", [_full_pipe, _full_device, _abandoned_pipe])
def test_a_stderr_that_takes_nothing_does_not_keep_the_process_alive(
    request_path, tmp_path, undeliverable, signum
):
    out = _older_match(tmp_path / "report.json")
    with undeliverable() as stderr:
        run = _klt_in_the_cleanup(request_path, tmp_path, out, stderr)
        with run as (cli, worker):
            cli.send_signal(signum)
            # Nobody reads the pipe until the process has ended.
            cli.wait(timeout=20)

    assert cli.returncode == -signum
    error = json.loads(out.read_text())["error"]
    assert error["interrupted"]["signal"] == signum.name
    assert error["interrupted"]["stage"] == "netlist_cleanup"
    assert _gone(worker)


@pytest.mark.parametrize("name", ["report.json", "report.json.gz"])
@pytest.mark.parametrize("reading", [False, True], ids=["no-reader", "reader"])
def test_an_output_fifo_is_offered_the_envelope_and_not_waited_for(
    handled, tmp_path, capfd, reading, name
):
    out = tmp_path / name
    os.mkfifo(out)
    reader = os.open(out, os.O_RDONLY | os.O_NONBLOCK) if reading else None
    args = argparse.Namespace(output=str(out), format="json")

    emit_interrupted(Interrupted(signal.SIGTERM, _STATE), args)

    assert handled == [signal.SIGTERM]
    envelope = json.loads(capfd.readouterr().err)
    message = envelope["error"]["message"]
    if reader is None:
        assert f"could not be written to '{out}': " in message
        return
    with open(reader, "rb") as fifo:
        data = fifo.read()
    if name.endswith(".gz"):
        data = gzip.decompress(data)
    assert json.loads(data) == envelope
    assert "could not be written" not in message


def test_a_failure_to_report_does_not_keep_the_signal(handled, monkeypatch):
    def fail(*args, **kwargs):
        raise RuntimeError("no envelope")

    monkeypatch.setattr(_lvs_interrupt_cmd, "emit_error", fail)
    args = argparse.Namespace(output=None, format="json")
    with pytest.raises(RuntimeError, match="no envelope"):
        emit_interrupted(Interrupted(signal.SIGTERM, _STATE), args)
    assert handled == [signal.SIGTERM]


@pytest.fixture
def wait_until_handled(monkeypatch):
    """A wait, for the worker, until the CLI process has handled a signal."""
    reader, writer = os.pipe()

    class Watch(lvs_interrupt._Watch):
        def __setattr__(self, name, value):
            super().__setattr__(name, value)
            if name == "signalled" and value is not None:
                os.write(writer, b"x")

    monkeypatch.setattr(lvs_interrupt, "_Watch", Watch)
    yield lambda: os.read(reader, 1)
    os.close(reader)
    os.close(writer)


@pytest.mark.parametrize("afterwards", ["next-stage", "verdict", "error"])
def test_what_the_worker_does_after_the_signal_does_not_count(
    handled, request_path, tmp_path, capfd, monkeypatch, wait_until_handled, afterwards
):
    """The worker learns of the signal only when the CLI ends it. Until then
    it can open the next stage, or finish with a verdict or an error."""
    out = _older_match(tmp_path / "report.json")
    caller = os.getpid()
    module, name = (
        (extract_finfet_steps, "_promote_orphan_named_nets")
        if afterwards == "next-stage"
        else (lvs, "assemble_lvs_report")
    )
    original = getattr(module, name)

    def signal_then_go_on(*args, **kwargs):
        os.kill(caller, signal.SIGTERM)
        wait_until_handled()
        if afterwards == "error":
            raise LvsError("the worker's own failure")
        return original(*args, **kwargs)

    monkeypatch.setattr(module, name, signal_then_go_on)
    code = main(
        ["lvs", str(request_path), "-o", str(out), "--format", "json", "--no-progress"]
    )
    captured = capfd.readouterr()

    assert code == 1
    assert handled == [signal.SIGTERM]
    assert captured.out == ""
    envelope = json.loads(captured.err)
    assert json.loads(out.read_text()) == envelope
    state = envelope["error"]["interrupted"]
    if afterwards == "next-stage":
        assert state["stage"] == state["counts"]["stage"] == "pin_promotion"
        assert 0 <= state["stage_seconds"] <= state["elapsed_seconds"]
    else:
        # The last counted step, long finished.
        assert state["counts"]["stage"] == "netlist_cleanup"
        assert state["stage"] != "netlist_cleanup"


@pytest.mark.parametrize("signum", [signal.SIGINT, signal.SIGTERM])
def test_ignored_signal_leaves_the_run_to_finish(
    handled, request_path, tmp_path, capfd, monkeypatch, signum
):
    """A background job can inherit SIG_IGN from its shell."""
    signal.signal(signum, signal.SIG_IGN)
    receive = lvs_interrupt.receive

    def signal_at_first_wait(channel):
        monkeypatch.setattr(lvs_interrupt, "receive", receive)
        assert signal.getsignal(signum) is signal.SIG_IGN
        signal.raise_signal(signum)
        return receive(channel)

    monkeypatch.setattr(lvs_interrupt, "receive", signal_at_first_wait)
    out = tmp_path / "report.json"
    code = main(["lvs", str(request_path), "-o", str(out), "--format", "json"])

    assert signal.getsignal(signum) is signal.SIG_IGN
    assert code == 0, capfd.readouterr().err
    assert json.loads(out.read_text())["status"] == "match"


def test_neither_check_nor_signoff_takes_the_partial_report_for_a_match(
    handled, request_path, tmp_path, capfd, monkeypatch
):
    out = tmp_path / "report.json"
    _signal_from_the_cleanup(monkeypatch, tmp_path, signal.SIGTERM)
    assert main(["lvs", str(request_path), "-o", str(out), "--format", "json"]) == 1
    capfd.readouterr()
    monkeypatch.undo()

    check_code = main(["lvs", "--check", str(out), "--format", "json"])
    check = json.loads(capfd.readouterr().out)
    signoff_code = main(["signoff", str(out), "--format", "json"])
    signoff = json.loads(capfd.readouterr().out)

    assert check_code == 3
    assert check["status"] == "drifted"
    assert "report_status" not in check  # no committed verdict to echo
    assert signoff_code == 3
    assert signoff["status"] == "fail"
    assert signoff["passed_count"] == 0
    (entry,) = signoff["checks"]
    assert (entry["kind"], entry["passed"]) == ("error", False)


@pytest.mark.parametrize("fmt", ["text", "json"])
def test_an_unwritable_output_path_is_named_in_the_error(handled, tmp_path, capfd, fmt):
    parent = tmp_path / "absent"
    args = argparse.Namespace(output=str(parent / "one\n\x1b[31mtwo.json"), format=fmt)

    code = emit_interrupted(Interrupted(signal.SIGTERM, _STATE), args)

    stderr = capfd.readouterr().err
    assert code == 1
    assert handled == [signal.SIGTERM]
    if fmt == "text":
        (line,) = stderr.splitlines()
        shown = parent / r"one\n\x1b[31mtwo.json"
        assert f"partial report could not be written to '{shown}': " in line
        return
    error = json.loads(stderr)["error"]
    assert error["interrupted"] == _STATE
    assert error["message"].startswith(
        "interrupted by SIGTERM after 2.0s; no LVS verdict was reached; the "
        f"partial report could not be written to '{args.output}': "
    )
