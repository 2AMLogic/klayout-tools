"""`StageTimer.advance` and `stage_count` (issue #10075).

A stage opened with `advance` has no `with` block: it runs until the next
`advance` or until the enclosing `stage()` block exits, which is what lets the
2,000-line `_extract_netlist` mark its phases without re-indenting. A stage's
`stage_count` reading rides its heartbeat and its narrated `finished` line as
`-- done/total unit`, and prints nothing per item.
"""

from __future__ import annotations

import io
import threading
import time
from collections.abc import Callable
from types import SimpleNamespace

import pytest

import klayout_tools.extract_progress as progress_module
from klayout_tools.extract_progress import (
    StageTimer,
    active_timer,
    advance,
    current_timer,
    stage,
    stage_count,
)


class _WaitableStream(io.StringIO):
    """A stderr stand-in a test can block on until some line satisfies a check."""

    def __init__(self) -> None:
        super().__init__()
        self._written = threading.Condition()

    def write(self, text: str) -> int:
        with self._written:
            size = super().write(text)
            self._written.notify_all()
        return size

    def wait_for_line(self, wanted: Callable[[str], bool]) -> None:
        with self._written:
            assert self._written.wait_for(
                lambda: any(wanted(line) for line in self.getvalue().splitlines()),
                timeout=5,
            )


class _FullPipe(io.StringIO):
    """A stderr stand-in whose writes block until `release`, like a full pipe."""

    def __init__(self) -> None:
        super().__init__()
        self.write_started = threading.Event()
        self._release = threading.Event()

    def write(self, text: str) -> int:
        self.write_started.set()
        assert self._release.wait(timeout=5)
        return super().write(text)

    def release(self) -> None:
        self._release.set()


class _FakeClock:
    """A `time.monotonic` only the test moves, so stage durations are exact.

    Install it before building the `StageTimer`, which reads the clock for
    its start time. Only the heartbeat's `Event.wait` still uses real time,
    and these tests keep the default interval, so no heartbeat fires.
    """

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.now = 1000.0
        monkeypatch.setattr(
            progress_module, "time", SimpleNamespace(monotonic=lambda: self.now)
        )


class _HeldHeartbeat:
    """A fake clock that holds the heartbeat thread mid-line.

    The heartbeat's first clock read blocks until `release`. By then it has
    sampled the open stage but not yet written its line, so whatever another
    thread does to the stage meanwhile races an in-flight heartbeat line at a
    point the test picks, not one a sleep happens to land on.
    """

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.now = 1000.0
        self._held = threading.Event()
        self._release = threading.Event()
        monkeypatch.setattr(
            progress_module, "time", SimpleNamespace(monotonic=self._monotonic)
        )

    def _monotonic(self) -> float:
        sampled = self.now
        if (
            threading.current_thread().name == "klt-extract-heartbeat"
            and not self._held.is_set()
        ):
            self._held.set()
            assert self._release.wait(timeout=5)
        return sampled

    def wait_held(self) -> None:
        assert self._held.wait(timeout=5)

    def release(self) -> None:
        self._release.set()


def test_advance_opens_a_stage_the_next_advance_closes(monkeypatch):
    clock = _FakeClock(monkeypatch)
    stream = io.StringIO()
    timer = StageTimer(progress=True, stream=stream)
    with active_timer(timer):
        with stage("outer"):
            clock.now += 1
            advance("region_preparation")
            clock.now += 2
            advance("connectivity")
            clock.now += 3
    assert stream.getvalue().splitlines() == [
        "klt extract: outer started (0s total)",
        "klt extract: region_preparation started (1s total)",
        "klt extract: region_preparation finished in 2.0s (3s total)",
        "klt extract: connectivity started (3s total)",
        "klt extract: connectivity finished in 3.0s (6s total)",
        # The parent's wall time covers both advanced stages it closed.
        "klt extract: outer finished in 6.0s (6s total)",
    ]
    # Exclusive: the advanced stages' 5 s is theirs, not the parent's.
    assert timer.report() == {
        "stages": {"outer": 1.0, "region_preparation": 2.0, "connectivity": 3.0},
        "total_seconds": 6.0,
        "unattributed_seconds": 0.0,
    }


def test_with_stage_nested_inside_an_advanced_stage_leaves_it_current(monkeypatch):
    clock = _FakeClock(monkeypatch)
    stream = io.StringIO()
    timer = StageTimer(progress=True, stream=stream)
    with active_timer(timer):
        with stage("device_extraction"):
            advance("region_preparation")
            with stage("l2n_extract_netlist"):
                clock.now += 3
            clock.now += 1
    lines = stream.getvalue().splitlines()
    started = [
        line.removeprefix("klt extract: ").split(" started")[0]
        for line in lines
        if " started (" in line
    ]
    finished = [
        line.removeprefix("klt extract: ").split(" finished in")[0]
        for line in lines
        if " finished in" in line
    ]
    assert started == ["device_extraction", "region_preparation", "l2n_extract_netlist"]
    assert finished == [
        "l2n_extract_netlist",
        "region_preparation",
        "device_extraction",
    ]
    assert timer.report() == {
        "stages": {
            "l2n_extract_netlist": 3.0,
            "region_preparation": 1.0,
            "device_extraction": 0.0,
        },
        "total_seconds": 4.0,
        "unattributed_seconds": 0.0,
    }


def test_advance_inside_same_named_context_preserves_enclosing_advanced_stage(
    monkeypatch,
):
    now = 1000.0
    monkeypatch.setattr(progress_module, "time", SimpleNamespace(monotonic=lambda: now))
    timer = StageTimer()
    with active_timer(timer):
        advance("scan")
        now += 1
        with stage("scan"):
            now += 1
            advance("detail")
            now += 1
        now += 1
    assert timer.report() == {
        "stages": {"scan": 3.0, "detail": 1.0},
        "total_seconds": 4.0,
        "unattributed_seconds": 0.0,
    }


def test_advanced_stage_closes_cleanly_when_the_enclosing_stage_raises():
    stream = io.StringIO()
    timer = StageTimer(progress=True, stream=stream)
    with active_timer(timer), pytest.raises(RuntimeError, match="boom"):
        with stage("device_extraction"):
            advance("region_preparation")
            raise RuntimeError("boom")
    lines = stream.getvalue().splitlines()
    assert lines[-2].startswith("klt extract: region_preparation finished in")
    assert lines[-1].startswith("klt extract: device_extraction finished in")
    assert set(timer.report()["stages"]) == {"device_extraction", "region_preparation"}


def test_advance_at_the_top_level_is_closed_when_the_timer_closes(monkeypatch):
    clock = _FakeClock(monkeypatch)
    stream = io.StringIO()
    timer = StageTimer(progress=True, stream=stream)
    with active_timer(timer):
        advance("region_preparation")
        clock.now += 2
    assert stream.getvalue().splitlines() == [
        "klt extract: region_preparation started (0s total)",
        "klt extract: region_preparation finished in 2.0s (2s total)",
    ]
    assert timer.report() == {
        "stages": {"region_preparation": 2.0},
        "total_seconds": 2.0,
        "unattributed_seconds": 0.0,
    }


def test_advance_and_stage_count_are_noops_without_an_active_timer():
    with stage("outer"):
        advance("region_preparation")
        stage_count(1, 2, unit="instances")
    advance("region_preparation")
    stage_count(1, 2, unit="instances")


def test_heartbeat_and_finished_line_carry_the_open_stage_count():
    stream = _WaitableStream()
    timer = StageTimer(progress=True, stream=stream, heartbeat_s=0.01)
    with active_timer(timer):
        with stage("abstract_cell_wiring", count=(0, 3, "instances")):
            stream.wait_for_line(lambda line: line.endswith(" -- 0/3 instances"))
            stage_count(3, 3, unit="instances")
            # The stage is still open, so a line with the completed count
            # is a heartbeat, not the finished line.
            stream.wait_for_line(
                lambda line: (
                    "still running" in line and line.endswith(" -- 3/3 instances")
                )
            )
    lines = stream.getvalue().splitlines()
    assert lines[0] == "klt extract: abstract_cell_wiring started (0s total)"
    assert lines[-1].startswith("klt extract: abstract_cell_wiring finished in")
    assert lines[-1].endswith(" -- 3/3 instances")
    beats = lines[1:-1]
    assert all("still running" in line for line in beats)
    done = [int(line.rsplit(" -- ", 1)[1].split("/")[0]) for line in beats]
    # A heartbeat may report the completed count before the stage exits;
    # what it reports never goes backwards.
    assert done == sorted(done)
    assert done[0] == 0 and done[-1] == 3


def test_a_delayed_heartbeat_never_prints_after_the_stage_finished_line(monkeypatch):
    clock = _HeldHeartbeat(monkeypatch)
    stream = io.StringIO()
    timer = StageTimer(progress=True, stream=stream, heartbeat_s=0.01)
    counted = threading.Event()
    complete = threading.Event()
    finished = threading.Event()

    def extract():
        with timer.stage("abstract_cell_wiring", count=(0, 5, "instances")):
            timer.stage_count(4, 5, unit="instances")
            counted.set()
            assert complete.wait(timeout=5)
            timer.stage_count(5, 5, unit="instances")
        finished.set()

    extraction = threading.Thread(target=extract)
    extraction.start()
    try:
        assert counted.wait(timeout=5)
        timer.start()
        # The heartbeat has sampled 4/5 and is held before writing its line.
        clock.wait_held()
        complete.set()
        # Give the extraction thread every chance to finish the stage while
        # that line is still pending.
        finished.wait(timeout=0.2)
    finally:
        clock.release()
        extraction.join(timeout=5)
        timer.close()
    lines = stream.getvalue().splitlines()
    assert lines[0] == "klt extract: abstract_cell_wiring started (0s total)"
    assert lines[1] == (
        "klt extract: abstract_cell_wiring still running "
        "(0s in stage, 0s total) -- 4/5 instances"
    )
    assert all("still running" in line for line in lines[1:-1])
    # The finished line, with the completed count, is the last wiring line.
    assert lines[-1] == (
        "klt extract: abstract_cell_wiring finished in 0.0s (0s total) -- 5/5 instances"
    )


def test_heartbeat_uses_one_stage_snapshot_across_a_transition(monkeypatch):
    clock = _HeldHeartbeat(monkeypatch)
    stream = io.StringIO()
    timer = StageTimer(progress="heartbeat", stream=stream, heartbeat_s=0.01)
    entered = threading.Event()
    leave = threading.Event()

    def open_wiring():
        with timer.stage("abstract_cell_wiring", count=(0, 5, "instances")):
            entered.set()
            assert leave.wait(timeout=5)

    opener = threading.Thread(target=open_wiring)
    try:
        with timer.stage("netlist_postprocess"):
            timer.stage_count(2, 3, unit="regions")
            clock.now += 1
            timer.start()
            clock.wait_held()
            # The heartbeat has read the stage and is held before it writes.
            # Change the clock, then open a stage with another count, as the
            # extraction thread would.
            clock.now += 4
            opener.start()
            clock.release()
            assert entered.wait(timeout=5)
            leave.set()
            opener.join(timeout=5)
    finally:
        clock.release()
        leave.set()
        timer.close()
    lines = stream.getvalue().splitlines()
    assert lines[0] == (
        "klt extract: netlist_postprocess still running "
        "(1s in stage, 1s total) -- 2/3 regions"
    )
    # No line pairs one stage's name with the other stage's count.
    assert all(
        ("netlist_postprocess" in line) == line.endswith("regions") for line in lines
    )


def test_heartbeat_only_stage_transitions_do_not_wait_for_a_pending_write():
    # A caller that reads stdout before it drains stderr leaves the heartbeat's
    # write pending. In heartbeat-only mode the heartbeat is the only writer, so
    # the extraction thread must still be able to leave and enter stages.
    stream = _FullPipe()
    timer = StageTimer(progress="heartbeat", stream=stream, heartbeat_s=0.01)
    transitioned = threading.Event()

    def extract():
        with timer.stage("abstract_cell_wiring", count=(0, 5, "instances")):
            assert stream.write_started.wait(timeout=5)
        with timer.stage("netlist_postprocess"):
            pass
        transitioned.set()

    extraction = threading.Thread(target=extract)
    timer.start()
    extraction.start()
    try:
        # Both transitions complete while the heartbeat's write is unreleased.
        assert transitioned.wait(timeout=5)
    finally:
        stream.release()
        extraction.join(timeout=5)
        timer.close()
    first = stream.getvalue().splitlines()[0]
    assert first.startswith("klt extract: abstract_cell_wiring still running")
    assert first.endswith(" -- 0/5 instances")
    assert set(timer.report()["stages"]) == {
        "abstract_cell_wiring",
        "netlist_postprocess",
    }


def test_heartbeat_only_mode_carries_counts_and_a_fast_run_stays_quiet():
    stream = io.StringIO()
    timer = StageTimer(progress="heartbeat", stream=stream, heartbeat_s=0.02)
    with active_timer(timer):
        with stage("abstract_cell_wiring"):
            stage_count(0, 3, unit="instances")
            time.sleep(0.15)
    lines = stream.getvalue().splitlines()
    assert lines
    assert all(
        line.startswith("klt extract: abstract_cell_wiring still running")
        and line.endswith(" -- 0/3 instances")
        for line in lines
    )

    quiet = io.StringIO()
    with active_timer(StageTimer(progress="heartbeat", stream=quiet, heartbeat_s=0.02)):
        with stage("abstract_cell_wiring"):
            stage_count(0, 3, unit="instances")
    assert quiet.getvalue() == ""


def test_stage_count_prints_no_line_per_item_and_nothing_without_progress():
    stream = io.StringIO()
    timer = StageTimer(progress=True, stream=stream)
    with active_timer(timer):
        with stage("abstract_cell_wiring"):
            for done in range(1, 21):
                stage_count(done, 20, unit="instances")
    lines = stream.getvalue().splitlines()
    assert len(lines) == 2
    assert lines[-1].endswith(" -- 20/20 instances")

    silent = io.StringIO()
    with active_timer(StageTimer(stream=silent)):
        with stage("abstract_cell_wiring"):
            stage_count(1, 2, unit="instances")
    assert silent.getvalue() == ""


def test_a_stage_count_does_not_leak_to_the_enclosing_stage(monkeypatch):
    # The last line states elapsed time, which a loaded runner would inflate.
    _FakeClock(monkeypatch)
    stream = io.StringIO()
    with active_timer(StageTimer(progress=True, stream=stream)):
        with stage("device_extraction"):
            with stage("abstract_cell_wiring"):
                stage_count(5, 5, unit="instances")
    lines = stream.getvalue().splitlines()
    assert lines[2].endswith(" -- 5/5 instances")
    assert lines[3] == "klt extract: device_extraction finished in 0.0s (0s total)"


def _reconciles(report: dict) -> bool:
    return sum(report["stages"].values()) + report["unattributed_seconds"] == (
        pytest.approx(report["total_seconds"], abs=0.002)
    )


def test_credit_counts_another_timers_seconds_as_a_stage():
    """A second timer inside a run (`klt lvs`'s inline extraction) hands its
    seconds back (issue #11432): a stage of the outer report that the outer
    timer never narrates, since the inner one did."""
    stream = io.StringIO()
    run = StageTimer(progress=True, stream=stream)
    with active_timer(run):
        with stage("compare"):
            time.sleep(0.02)
        assert current_timer() is run
        inner = StageTimer(progress=True, stream=io.StringIO())
        with active_timer(inner), stage("extract_layout"):
            assert current_timer() is inner
            time.sleep(0.02)
        assert current_timer() is run
        timing = inner.report()
        run.credit("extract_layout", timing["total_seconds"], timing)
    report = run.report()

    assert report["stages"]["extract_layout"] == timing["total_seconds"]
    assert run.credited == {"extract_layout": timing}
    assert _reconciles(report)
    assert [
        line.rsplit(" (", 1)[0].split(" in ")[0]
        for line in stream.getvalue().splitlines()
    ] == [
        "klt extract: compare started",
        "klt extract: compare finished",
    ]


def test_a_credit_is_excluded_from_the_stage_open_at_the_time():
    run = StageTimer()
    with active_timer(run), stage("reference_preparation"):
        time.sleep(0.02)
        run.credit("extract_layout", 0.02, {})
    report = run.report()

    assert report["stages"]["reference_preparation"] < 0.02
    assert report["stages"]["extract_layout"] == 0.02
    assert _reconciles(report)
