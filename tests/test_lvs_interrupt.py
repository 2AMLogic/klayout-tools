"""A `klt lvs` run ended by a signal reports what it was doing (issue #12536).

A run stopped by its caller's ``timeout`` after an hour left no report at
``-o PATH`` -- or the report of an earlier run -- and no line saying which
stage it was in. The worker here is held in the netlist cleanup by a C call
that keeps its interpreter lock, as KLayout's own call does, and sends the
signal to the CLI process itself once it is there: everything it reported
before the signal is then already in the pipe, so no test waits a guessed time.
"""

from __future__ import annotations

import argparse
import contextvars
import ctypes
import json
import multiprocessing
import os
import signal
import sys
import threading
import time

import pytest

from klayout_tools import extract_finfet_steps, lvs_interrupt
from klayout_tools.cli import main
from klayout_tools.cli._lvs_interrupt_cmd import emit_interrupted
from klayout_tools.extract_progress import StageTimer, active_timer, stage
from klayout_tools.lvs_interrupt import Interrupted, StageChange, StepCounts
from test_asap7_finfet import _lib_request, _two_cell_library

pytestmark = [
    pytest.mark.skipif(sys.platform == "win32", reason="needs fork and signals"),
    pytest.mark.skipif(
        "fork" not in multiprocessing.get_all_start_methods(), reason="needs fork"
    ),
]

#: Seconds the held worker would keep its lock if nothing killed it.
_HOLD_S = 30
_OPTIONS = {
    "finfet_bulk": {"nmos": "S"},
    "flatten_layout": True,
    "flatten_reference": True,
}


def _swallow(_signum, _frame):
    """Stands in for the caller's own handler: a signal the run fails to
    handle must fail the test, not end the test process."""


@pytest.fixture
def handled():
    """Run the test with `_swallow` as the disposition of both signals."""
    if threading.current_thread() is not threading.main_thread():
        pytest.skip("signal handlers need the main thread")
    previous = {
        signum: signal.signal(signum, _swallow)
        for signum in (signal.SIGTERM, signal.SIGINT)
    }
    try:
        yield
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
    # The caller's own handlers are back.
    assert signal.getsignal(signal.SIGTERM) is _swallow
    assert signal.getsignal(signal.SIGINT) is _swallow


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


def test_an_unwritable_output_path_is_named_in_the_error(tmp_path, capfd):
    state = {
        "signal": "SIGTERM",
        "stage": None,
        "stage_seconds": None,
        "elapsed_seconds": 2.0,
        "counts": None,
    }
    args = argparse.Namespace(output=str(tmp_path / "absent" / "r.json"), format="json")

    code = emit_interrupted(Interrupted(state), args)

    error = json.loads(capfd.readouterr().err)["error"]
    assert code == 1
    assert error["interrupted"] == state
    assert error["message"].startswith(
        "interrupted by SIGTERM after 2.0s; no LVS verdict was reached; the "
        f"partial report could not be written to '{args.output}': "
    )


def test_what_the_worker_sent_before_the_signal_is_read_first(handled):
    reader, writer = multiprocessing.Pipe(duplex=False)
    with reader, writer, lvs_interrupt.armed(), lvs_interrupt.signals():
        started = time.monotonic()
        writer.send(StageChange("device_combination", started - 5))
        writer.send(StepCounts("device_combination", {"devices": 4, "nets": 9}))
        writer.send(StageChange("netlist_cleanup", started))
        os.kill(os.getpid(), signal.SIGTERM)
        with pytest.raises(Interrupted) as caught:
            while lvs_interrupt.record(lvs_interrupt.receive(reader)):
                pass
    progress = caught.value.details

    assert progress["signal"] == "SIGTERM"
    assert progress["stage"] == "netlist_cleanup"
    assert 0 <= progress["stage_seconds"] <= progress["elapsed_seconds"]
    # The counts are the last ones known, and say which step they belong to.
    assert progress["counts"] == {
        "stage": "device_combination",
        "devices": 4,
        "nets": 9,
    }


def test_a_report_that_is_already_complete_is_still_returned(handled):
    reader, writer = multiprocessing.Pipe(duplex=False)
    with reader, writer, lvs_interrupt.armed(), lvs_interrupt.signals():
        writer.send(({"status": "match"}, []))
        os.kill(os.getpid(), signal.SIGINT)
        assert lvs_interrupt.receive(reader) == ({"status": "match"}, [])
        with pytest.raises(Interrupted) as caught:
            lvs_interrupt.receive(reader)
    assert caught.value.details["signal"] == "SIGINT"
    assert caught.value.details["stage"] is None
    assert caught.value.details["counts"] is None


def test_a_run_that_is_not_armed_keeps_its_dispositions(handled):
    reader, writer = multiprocessing.Pipe(duplex=False)
    with reader, writer, lvs_interrupt.signals():
        assert signal.getsignal(signal.SIGTERM) is _swallow
        writer.send(StageChange("compare", 1.0))
        # Progress of a run nobody watches is still recognised, and dropped.
        assert lvs_interrupt.record(lvs_interrupt.receive(reader))
        assert not lvs_interrupt.record("LVS report assembly")


def test_an_armed_wait_off_the_main_thread_installs_nothing(handled):
    seen = []

    def wait():
        with lvs_interrupt.signals():
            seen.append(signal.getsignal(signal.SIGTERM))

    with lvs_interrupt.armed():
        thread = threading.Thread(target=contextvars.copy_context().run, args=(wait,))
        thread.start()
        thread.join()
    assert seen == [_swallow]


def test_the_worker_forwards_stage_changes_and_a_forked_child_does_not(monkeypatch):
    sent = []
    timer = StageTimer()
    with lvs_interrupt.forwarding(sent.append), active_timer(timer):
        with stage("device_extraction"):
            with stage("netlist_cleanup"):
                pass
        owner = os.getpid()
        monkeypatch.setattr(os, "getpid", lambda: owner + 1)
        with stage("compare"):
            extract_finfet_steps.counts_observer.get()("compare", {"devices": 1})
        monkeypatch.undo()

    assert [message.stage for message in sent] == [
        "device_extraction",
        "netlist_cleanup",
        "device_extraction",  # the enclosing stage is the open one again
        None,
    ]
    assert sent[0].started == sent[2].started <= sent[1].started
    assert sent[3] == StageChange(None, None)
