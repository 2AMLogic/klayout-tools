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
from types import SimpleNamespace

import pytest

import klayout_tools.extract_progress as progress_module
from klayout_tools.extract_progress import (
    StageTimer,
    active_timer,
    advance,
    stage,
    stage_count,
)


def _reconciles(timer: StageTimer) -> bool:
    timing = timer.report()
    return sum(timing["stages"].values()) + timing["unattributed_seconds"] == (
        pytest.approx(timing["total_seconds"], abs=0.01)
    )


def test_advance_opens_a_stage_the_next_advance_closes():
    stream = io.StringIO()
    timer = StageTimer(progress=True, stream=stream)
    with active_timer(timer):
        with stage("outer"):
            advance("region_preparation")
            time.sleep(0.02)
            advance("connectivity")
            time.sleep(0.02)
    assert stream.getvalue().splitlines() == [
        "klt extract: outer started (0s total)",
        "klt extract: region_preparation started (0s total)",
        "klt extract: region_preparation finished in 0.0s (0s total)",
        "klt extract: connectivity started (0s total)",
        "klt extract: connectivity finished in 0.0s (0s total)",
        "klt extract: outer finished in 0.0s (0s total)",
    ]
    stages = timer.report()["stages"]
    assert set(stages) == {"outer", "region_preparation", "connectivity"}
    # Exclusive: the advanced stages' ~0.04 s is theirs, not the parent's.
    assert stages["outer"] < 0.01
    assert _reconciles(timer)


def test_with_stage_nested_inside_an_advanced_stage_leaves_it_current():
    stream = io.StringIO()
    timer = StageTimer(progress=True, stream=stream)
    with active_timer(timer):
        with stage("device_extraction"):
            advance("region_preparation")
            with stage("l2n_extract_netlist"):
                time.sleep(0.03)
            time.sleep(0.01)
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
    stages = timer.report()["stages"]
    assert stages["l2n_extract_netlist"] == pytest.approx(0.03, abs=0.02)
    assert stages["region_preparation"] == pytest.approx(0.01, abs=0.01)
    assert stages["device_extraction"] < 0.01
    assert _reconciles(timer)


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


def test_advance_at_the_top_level_is_closed_when_the_timer_closes():
    stream = io.StringIO()
    timer = StageTimer(progress=True, stream=stream)
    with active_timer(timer):
        advance("region_preparation")
        time.sleep(0.02)
    lines = stream.getvalue().splitlines()
    assert [line.split(" (")[0] for line in lines] == [
        "klt extract: region_preparation started",
        "klt extract: region_preparation finished in 0.0s",
    ]
    assert timer.report()["stages"]["region_preparation"] == pytest.approx(
        0.02, abs=0.01
    )
    assert _reconciles(timer)


def test_advance_and_stage_count_are_noops_without_an_active_timer():
    with stage("outer"):
        advance("region_preparation")
        stage_count(1, 2, unit="instances")
    advance("region_preparation")
    stage_count(1, 2, unit="instances")


def test_heartbeat_and_finished_line_carry_the_open_stage_count():
    stream = io.StringIO()
    timer = StageTimer(progress=True, stream=stream, heartbeat_s=0.02)
    with active_timer(timer):
        with stage("abstract_cell_wiring"):
            stage_count(0, 3, unit="instances")
            time.sleep(0.15)
            stage_count(3, 3, unit="instances")
    lines = stream.getvalue().splitlines()
    assert lines[0] == "klt extract: abstract_cell_wiring started (0s total)"
    assert lines[-1].startswith("klt extract: abstract_cell_wiring finished in")
    assert lines[-1].endswith(" -- 3/3 instances")
    beats = lines[1:-1]
    assert beats and all(line.endswith(" -- 0/3 instances") for line in beats)


def test_heartbeat_uses_one_stage_snapshot_across_a_transition(monkeypatch):
    now = 1000.0
    paused = threading.Event()
    resume = threading.Event()
    emitted = threading.Event()

    def monotonic():
        sampled = now
        if (
            threading.current_thread().name == "klt-extract-heartbeat"
            and not paused.is_set()
        ):
            paused.set()
            assert resume.wait(timeout=5)
        return sampled

    monkeypatch.setattr(progress_module, "time", SimpleNamespace(monotonic=monotonic))
    stream = io.StringIO()
    timer = StageTimer(progress="heartbeat", stream=stream, heartbeat_s=0.01)
    real_emit = timer._emit

    def emit(message):
        real_emit(message)
        emitted.set()

    monkeypatch.setattr(timer, "_emit", emit)
    try:
        with timer.stage("netlist_postprocess"):
            timer.stage_count(2, 3, unit="regions")
            now += 1
            timer.start()
            assert paused.wait(timeout=5)
            # The heartbeat has read the stage and is paused in its clock
            # read. Change both the stage start and the count before it emits.
            now += 4
            with timer.stage("abstract_cell_wiring"):
                timer.stage_count(0, 5, unit="instances")
                resume.set()
                assert emitted.wait(timeout=5)
    finally:
        resume.set()
        timer.close()
    assert stream.getvalue().splitlines()[0] == (
        "klt extract: netlist_postprocess still running "
        "(1s in stage, 1s total) -- 2/3 regions"
    )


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


def test_a_stage_count_does_not_leak_to_the_enclosing_stage():
    stream = io.StringIO()
    with active_timer(StageTimer(progress=True, stream=stream)):
        with stage("device_extraction"):
            with stage("abstract_cell_wiring"):
                stage_count(5, 5, unit="instances")
    lines = stream.getvalue().splitlines()
    assert lines[2].endswith(" -- 5/5 instances")
    assert lines[3] == "klt extract: device_extraction finished in 0.0s (0s total)"
