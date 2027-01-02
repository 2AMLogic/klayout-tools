"""The named steps of a FinFET extraction and the counts on their heartbeats
(issue #12536).

The FinFET extractor reported everything but ``l2n_extract_netlist`` as
``device_extraction``, so a run that spent 48 minutes there could not say in
which operation. The fixture is the two-cell ASAP7 library of
``test_asap7_finfet.py``: three circuits, two devices, two subcircuit
instances. A step is made long by a C call that keeps the interpreter lock,
as KLayout's own calls do, so only the forked heartbeat can write during it.
"""

from __future__ import annotations

import ctypes
import io
import json
import re
import sys
import threading

import klayout.db as kdb
import pytest

from klayout_tools import extract_finfet_steps, extract_progress, lvs_progress
from klayout_tools.cli import main
from klayout_tools.extract import run_extract
from klayout_tools.extract_finfet_steps import (
    counted_step,
    netlist_counts,
)
from klayout_tools.extract_progress import StageTimer, active_timer, stage_observer
from test_asap7_finfet import _lib_request, _two_cell_library

posix_only = pytest.mark.skipif(sys.platform == "win32", reason="needs fork")

#: The steps, in the order a run executes them.
_STEPS = [
    "device_recognition",
    "l2n_extract_netlist",
    "device_combination",
    "pin_promotion",
    "netlist_cleanup",
]
_INTERVAL_S = 0.2
#: Microseconds a held step keeps the lock: past the 1 s stall threshold of
#: `_stall_heartbeat.MIN_STALL_S`, with room for several heartbeats.
_HOLD_US = 2_000_000
_COUNTS = re.compile(
    r" -- (\d+) devices, (\d+) nets, (\d+) circuits, (\d+) subcircuits$"
)
_LVS_OPTIONS = {
    "finfet_bulk": {"nmos": "S"},
    "flatten_layout": True,
    "flatten_reference": True,
}


class _Fast(StageTimer):
    """A timer that beats every 200 ms, so a stall is one second."""

    def __init__(self, **kwargs):
        super().__init__(heartbeat_s=_INTERVAL_S, **kwargs)


def _hold(monkeypatch, call: str, microseconds: int = _HOLD_US) -> None:
    """Make the step around ``call`` long: keep the lock, then run it."""
    real = getattr(extract_finfet_steps, call)

    def held(*args, **kwargs):
        ctypes.PyDLL(None).usleep(microseconds)
        return real(*args, **kwargs)

    monkeypatch.setattr(extract_finfet_steps, call, held)


def _positions(lines: list[str], suffix: str) -> list[int]:
    """Where each step's ``started``/``finished`` line is, in step order."""
    found = []
    for step in _STEPS:
        at = [
            i
            for i, line in enumerate(lines)
            if line.startswith(f"klt extract: {step} {suffix}")
        ]
        assert len(at) == 1, (step, suffix, lines)
        found.append(at[0])
    return found


def _beats(lines: list[str], step: str) -> list[str]:
    return [
        line for line in lines if line.startswith(f"klt extract: {step} still running")
    ]


def test_extract_names_each_step_in_order_with_its_own_seconds(tmp_path, capfd):
    path = _two_cell_library(tmp_path)
    timing = run_extract(path, "asap7", progress=True)["timing"]
    lines = capfd.readouterr().err.splitlines()

    started, finished = _positions(lines, "started ("), _positions(lines, "finished in")
    assert started == sorted(started)
    # One step at a time: each is finished before the next one starts.
    assert all(a < b for a, b in zip(finished, started[1:], strict=False))
    assert all(a < b for a, b in zip(started, finished, strict=True))
    around = [
        i for i, line in enumerate(lines) if "klt extract: device_extraction " in line
    ]
    assert around[0] < started[0] and finished[-1] < around[-1]

    stages = timing["stages"]
    assert [name for name in stages if name in _STEPS] == _STEPS
    assert all(isinstance(stages[name], float) for name in _STEPS)
    # The keys a caller already reads are still there, and the seconds reconcile.
    assert {"read_layout", "device_extraction", "netlist_write"} <= set(stages)
    assert sum(stages.values()) + timing["unattributed_seconds"] == pytest.approx(
        timing["total_seconds"], abs=0.01
    )


def test_inline_lvs_extraction_reports_the_same_steps(tmp_path, capfd):
    request = tmp_path / "request.json"
    request.write_text(
        _lib_request(tmp_path, _two_cell_library(tmp_path), _LVS_OPTIONS)
    )

    assert main(["lvs", str(request), "--progress", "--format", "json"]) == 0
    captured = capfd.readouterr()
    report = json.loads(captured.out)
    lines = captured.err.splitlines()

    assert report["status"] == "match"
    started = _positions(lines, "started (")
    assert started == sorted(started)
    stages = report["timing"]["extract_layout"]["stages"]
    assert [name for name in stages if name in _STEPS] == _STEPS
    assert "device_extraction" in stages


@posix_only
@pytest.mark.parametrize(
    ("step", "call"),
    [
        ("pin_promotion", "_promote_orphan_named_nets"),
        ("netlist_cleanup", "_purge_preserving_named_nets"),
    ],
)
def test_a_step_that_holds_the_lock_is_named_with_the_counts_it_started_with(
    tmp_path, capfd, monkeypatch, step, call
):
    path = _two_cell_library(tmp_path)
    monkeypatch.setattr(extract_progress, "StageTimer", _Fast)
    _hold(monkeypatch, call)
    seen: dict[str, dict[str, int]] = {}

    def opened(current, sizes):
        if sizes is not None:
            seen[current[0]] = sizes

    token = stage_observer.set(opened)
    try:
        # What `klt extract` passes when stderr is not a TTY.
        run_extract(path, "asap7", progress="heartbeat")
    finally:
        stage_observer.reset(token)
    lines = capfd.readouterr().err.splitlines()

    # The three steps after the connectivity call are the counted ones.
    assert list(seen) == _STEPS[2:]
    assert seen[step]["devices"] == 2
    assert seen[step]["circuits"] == 3
    assert seen[step]["subcircuits"] == 2
    beats = _beats(lines, step)
    assert len(beats) >= 3
    for line in beats:
        counts = _COUNTS.search(line)
        assert counts, line
        assert [int(n) for n in counts.groups()] == list(seen[step].values())
    # Heartbeat-only: no stage is narrated.
    assert not any(" started (" in line or " finished in " in line for line in lines)


@posix_only
def test_inline_lvs_default_heartbeat_names_the_held_step_and_its_counts(
    tmp_path, capfd, monkeypatch
):
    request = tmp_path / "request.json"
    request.write_text(
        _lib_request(tmp_path, _two_cell_library(tmp_path), _LVS_OPTIONS)
    )
    monkeypatch.setattr(lvs_progress, "StageTimer", _Fast)
    _hold(monkeypatch, "_purge_preserving_named_nets")

    # No flag: stderr is not a TTY under capture, so this is heartbeat-only.
    assert main(["lvs", str(request), "--format", "json"]) == 0
    captured = capfd.readouterr()

    assert json.loads(captured.out)["status"] == "match"
    beats = _beats(captured.err.splitlines(), "netlist_cleanup")
    assert len(beats) >= 3
    assert all(_COUNTS.search(line) for line in beats)
    assert {_COUNTS.search(line).group(1, 3, 4) for line in beats} == {("2", "3", "2")}


@posix_only
def test_no_progress_keeps_a_held_step_silent(tmp_path, capfd, monkeypatch):
    path = _two_cell_library(tmp_path)
    monkeypatch.setattr(extract_progress, "StageTimer", _Fast)
    _hold(monkeypatch, "_purge_preserving_named_nets", 1_300_000)

    timing = run_extract(path, "asap7", progress=False)["timing"]

    assert capfd.readouterr().err == ""
    assert timing["stages"]["netlist_cleanup"] >= 1.3


def test_counts_sum_every_circuit_of_the_netlist():
    netlist = kdb.Netlist()
    cell = kdb.Circuit()
    cell.name = "CELL"
    netlist.add(cell)
    resistor = kdb.DeviceClassResistor()
    resistor.name = "RES"
    netlist.add(resistor)
    for name in ("a", "b", "c"):
        cell.create_net(name)
    for _ in range(2):
        cell.create_device(resistor)
    top = kdb.Circuit()
    top.name = "TOP"
    netlist.add(top)
    top.create_net("x")
    top.create_net("y")
    top.create_subcircuit(cell, "X1")

    assert netlist_counts(netlist) == {
        "devices": 2,
        "nets": 5,
        "circuits": 2,
        "subcircuits": 1,
    }


def test_a_heartbeat_has_the_counts_from_the_started_line_on():
    """The counts are the step's detail before anything says it is open."""
    beats = []

    class Beating(io.StringIO):
        def write(self, text):
            if " started (" in text:
                beats.append(timer._heartbeat_line())
            return super().write(text)

    timer = StageTimer(progress=True, stream=Beating())
    with active_timer(timer), counted_step("netlist_cleanup", kdb.Netlist()):
        pass

    (beat,) = beats
    assert beat.startswith("netlist_cleanup still running")
    assert _COUNTS.search(beat).groups() == ("0", "0", "0", "0")


def _one_net_netlist() -> kdb.Netlist:
    netlist = kdb.Netlist()
    top = kdb.Circuit()
    top.name = "TOP"
    netlist.add(top)
    top.create_net("vdd")
    return netlist


def test_a_heartbeat_read_as_the_step_closes_still_has_the_counts():
    """The heartbeat holds the stage lock and has chosen the step; the block
    ends before it reads the rest of the line."""
    reading, closing = threading.Event(), threading.Event()

    class AtClose(StageTimer):
        def _heartbeat_line(self):
            if self._current is not None:
                reading.set()
                assert closing.wait(5)
            return super()._heartbeat_line()

        def _close(self, saved):
            closing.set()
            super()._close(saved)

    stream = io.StringIO()
    timer = AtClose(progress="heartbeat", stream=stream, heartbeat_s=0.05)
    with active_timer(timer), counted_step("netlist_cleanup", _one_net_netlist()):
        assert reading.wait(5)

    lines = stream.getvalue().splitlines()
    assert lines
    for line in lines:
        assert _COUNTS.search(line).groups() == ("0", "1", "1", "0"), line


def test_the_forked_heartbeat_gets_a_step_and_its_counts_in_one_message():
    """Every stage message holds both, and no other message touches either."""
    sent = []
    timer = StageTimer(progress="heartbeat", stream=io.StringIO())
    timer._publish = lambda message, *, closing=False: sent.append(message)
    with active_timer(timer), timer.stage("device_extraction"):
        with counted_step("netlist_cleanup", _one_net_netlist()):
            with timer.stage("inner"):
                pass

    counts = {"devices": 0, "nets": 1, "circuits": 1, "subcircuits": 0}
    assert [(m["current"] and m["current"][0], m["sizes"]) for m in sent] == [
        ("device_extraction", None),
        ("netlist_cleanup", counts),
        ("inner", None),
        # A stage nested in the step hands the step's counts back.
        ("netlist_cleanup", counts),
        ("device_extraction", None),
        (None, None),
    ]


@posix_only
def test_the_forked_heartbeat_drops_the_counts_with_their_step(capfd):
    """A held stage after a counted step is not reported with its counts."""
    with active_timer(_Fast(progress="heartbeat")) as timer:
        with counted_step("netlist_cleanup", _one_net_netlist()):
            ctypes.PyDLL(None).usleep(1_300_000)
        with timer.stage("netlist_write"):
            ctypes.PyDLL(None).usleep(1_300_000)
    lines = capfd.readouterr().err.splitlines()

    beats = _beats(lines, "netlist_cleanup")
    assert beats and all(_COUNTS.search(line) for line in beats)
    after = _beats(lines, "netlist_write")
    assert after and not any("devices" in line for line in after)


def test_a_step_without_a_timer_is_a_plain_block_that_counts_nothing():
    ran = []
    # Not a netlist: counting it would raise.
    with counted_step("netlist_cleanup", object()):
        ran.append(True)
    assert ran == [True]
