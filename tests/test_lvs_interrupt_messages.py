"""The messages a `klt lvs` worker sends the CLI process, and the signal that
ends the wait for them (issue #12536).

`tests/test_lvs_interrupt.py` runs the whole verb; here the worker's end of the
pipe is the test's own, so what was sent before and after the signal is exact.
"""

from __future__ import annotations

import contextvars
import io
import multiprocessing
import os
import signal
import threading
import time
from functools import partial

import klayout.db as kdb
import pytest

from klayout_tools import lvs_interrupt, lvs_supervisor
from klayout_tools.extract_finfet_steps import counted_step
from klayout_tools.extract_progress import StageTimer, active_timer, stage
from klayout_tools.lvs_base import LvsError
from klayout_tools.lvs_interrupt import Interrupted, StageChange, publish
from test_lvs_interrupt import _swallow, handled, needs_fork_and_signals  # noqa: F401

pytestmark = [*needs_fork_and_signals, pytest.mark.usefixtures("handled")]


@pytest.mark.parametrize("truncated", [False, True], ids=["silent", "partial-message"])
def test_what_the_worker_sent_before_the_signal_is_read_first(truncated):
    reader, writer = multiprocessing.Pipe(duplex=False)
    with reader, writer, lvs_interrupt.armed(), lvs_interrupt.signals():
        started = time.monotonic()
        counts = {"devices": 4, "nets": 9}
        publish(writer, StageChange("device_combination", started - 5, counts))
        publish(writer, StageChange("netlist_cleanup", started))
        os.kill(os.getpid(), signal.SIGTERM)
        if truncated:
            # A worker killed partway through the next header leaves recv()
            # raising OSError instead of EOFError.
            os.write(writer.fileno(), b"\0")
            writer.close()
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


@pytest.mark.parametrize("late", ["nothing", "verdict", "error"])
def test_messages_sent_after_the_signal_are_not_used(late):
    now = time.monotonic()
    reader, writer = multiprocessing.Pipe(duplex=False)
    with reader, writer, lvs_interrupt.armed(), lvs_interrupt.signals():
        publish(writer, StageChange("pin_promotion", now, {"devices": 4}))
        os.kill(os.getpid(), signal.SIGTERM)
        later = time.monotonic()
        publish(writer, StageChange("netlist_cleanup", later, {"devices": 2}))
        if late == "verdict":
            publish(writer, ({"status": "match"}, []))
        elif late == "error":
            publish(writer, lvs_supervisor._WorkerError("LvsError: no", "trace"))
            writer.send(LvsError("no"))
        with pytest.raises(Interrupted) as caught:
            lvs_supervisor._receive_report(reader)
    progress = caught.value.details

    assert progress["stage"] == "pin_promotion"
    assert progress["stage_seconds"] >= 0
    assert progress["counts"] == {"stage": "pin_promotion", "devices": 4}


class _SignalOnLine(io.StringIO):
    """The caller's log reader, at its fastest: it sends ``SIGTERM`` as soon
    as the line that starts with ``start`` is written."""

    def __init__(self, start):
        super().__init__()
        self._start = start
        self.signalled = 0

    def write(self, text):
        written = super().write(text)
        if text.startswith(self._start):
            self.signalled += 1
            signal.raise_signal(signal.SIGTERM)
        return written


@pytest.mark.parametrize(
    ("line", "stage_named", "counted", "nets"),
    [
        ("device_recognition started", "device_recognition", None, None),
        ("device_combination started", "device_combination", "device_combination", 1),
        ("netlist_cleanup started", "netlist_cleanup", "netlist_cleanup", 2),
        # Between two steps the enclosing stage is open, with the last counts.
        ("netlist_cleanup finished", "device_extraction", "netlist_cleanup", 2),
        ("netlist_write started", "netlist_write", "netlist_cleanup", 2),
    ],
)
def test_a_signal_sent_on_seeing_a_progress_line_finds_that_stage_and_its_counts(
    line, stage_named, counted, nets
):
    netlist = kdb.Netlist()
    circuit = kdb.Circuit()
    circuit.name = "TOP"
    netlist.add(circuit)
    circuit.create_net("a")
    stream = _SignalOnLine(f"klt extract: {line} ")
    reader, writer = multiprocessing.Pipe(duplex=False)
    with reader, writer, lvs_interrupt.armed(), lvs_interrupt.signals():
        with (
            lvs_interrupt.forwarding(partial(publish, writer)),
            active_timer(StageTimer(progress=True, stream=stream)),
        ):
            with stage("device_extraction"):
                with stage("device_recognition"):
                    pass
                with counted_step("device_combination", netlist):
                    circuit.create_net("b")
                with counted_step("netlist_cleanup", netlist):
                    circuit.create_net("c")
            with stage("netlist_write"):
                pass
        with pytest.raises(Interrupted) as caught:
            lvs_supervisor._receive_report(reader)
    assert stream.signalled == 1
    progress = caught.value.details

    assert progress["stage"] == stage_named
    assert 0 <= progress["stage_seconds"] <= progress["elapsed_seconds"]
    if counted is None:
        assert progress["counts"] is None
    else:
        assert progress["counts"] == {
            "stage": counted,
            "devices": 0,
            "nets": nets,
            "circuits": 1,
            "subcircuits": 0,
        }


@pytest.mark.parametrize("outcome", ["verdict", "error"])
def test_an_outcome_sent_before_the_signal_still_counts(outcome):
    report = ({"status": "match"}, [])

    def compute():
        if outcome == "error":
            raise LvsError("the worker's own failure")
        return report

    reader, writer = multiprocessing.Pipe(duplex=False)
    with reader, writer, lvs_interrupt.armed(), lvs_interrupt.signals():
        publish(writer, StageChange("report", time.monotonic()))
        lvs_supervisor._send_report(compute, writer)
        os.kill(os.getpid(), signal.SIGTERM)
        result = lvs_supervisor._receive_report(reader)
    if outcome == "error":
        assert isinstance(result, LvsError)
        assert str(result) == "the worker's own failure"
    else:
        assert result == report


def test_worker_eof_just_before_the_cli_gets_its_signal(monkeypatch):
    reader, writer = multiprocessing.Pipe(duplex=False)
    with reader, lvs_interrupt.armed(), lvs_interrupt.signals():
        writer.close()
        # Deliver the CLI's signal during the grace period, after a real EOF.
        monkeypatch.setattr(
            time, "sleep", lambda _: signal.raise_signal(signal.SIGTERM)
        )
        with pytest.raises(Interrupted) as caught:
            lvs_interrupt.receive(reader)
    assert caught.value.details["signal"] == "SIGTERM"


def test_worker_eof_without_a_cli_signal_still_reaches_the_supervisor():
    reader, writer = multiprocessing.Pipe(duplex=False)
    with reader, lvs_interrupt.armed(), lvs_interrupt.signals():
        writer.close()
        with pytest.raises(EOFError):
            lvs_interrupt.receive(reader)


def test_a_report_that_is_already_complete_is_still_returned():
    reader, writer = multiprocessing.Pipe(duplex=False)
    with reader, writer, lvs_interrupt.armed(), lvs_interrupt.signals():
        publish(writer, ({"status": "match"}, []))
        os.kill(os.getpid(), signal.SIGINT)
        assert lvs_interrupt.receive(reader) == ({"status": "match"}, [])
        with pytest.raises(Interrupted) as caught:
            lvs_interrupt.receive(reader)
    assert caught.value.details["signal"] == "SIGINT"
    assert caught.value.details["stage"] is None
    assert caught.value.details["counts"] is None


def test_an_armed_run_reads_a_worker_that_does_not_know_it_is():
    """A spawned worker does not inherit the arming a forked one does."""
    reader, writer = multiprocessing.Pipe(duplex=False)
    with reader, writer:
        publish(writer, "LVS report assembly")
        publish(writer, ({"status": "match"}, []))
        with lvs_interrupt.armed(), lvs_interrupt.signals():
            assert lvs_interrupt.receive(reader) == "LVS report assembly"
            assert lvs_interrupt.receive(reader) == ({"status": "match"}, [])


def test_a_run_that_is_not_armed_keeps_its_dispositions():
    reader, writer = multiprocessing.Pipe(duplex=False)
    with reader, writer, lvs_interrupt.signals():
        assert signal.getsignal(signal.SIGTERM) is _swallow
        publish(writer, StageChange("compare", 1.0))
        # Progress of a run nobody watches is still recognised, and dropped.
        assert lvs_interrupt.record(lvs_interrupt.receive(reader))
        assert not lvs_interrupt.record("LVS report assembly")
    # Its worker sends none: the stage messages are the ones it always sent.
    sent = []
    with lvs_interrupt.forwarding(sent.append), active_timer(StageTimer()):
        with stage("compare"):
            pass
    assert sent == []


def test_an_armed_wait_off_the_main_thread_installs_nothing():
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
    with (
        lvs_interrupt.armed(),
        lvs_interrupt.forwarding(sent.append),
        active_timer(timer),
    ):
        with stage("device_extraction"):
            with timer.stage("netlist_cleanup", sizes={"devices": 2}):
                pass
        owner = os.getpid()
        monkeypatch.setattr(os, "getpid", lambda: owner + 1)
        with timer.stage("compare", sizes={"devices": 1}):
            pass
        monkeypatch.undo()

    assert [message.stage for message in sent] == [
        "device_extraction",
        "netlist_cleanup",
        "device_extraction",  # the enclosing stage is the open one again
        None,
    ]
    assert [message.counts for message in sent] == [None, {"devices": 2}, None, None]
    assert sent[0].started == sent[2].started <= sent[1].started
    assert sent[3] == StageChange(None, None)
