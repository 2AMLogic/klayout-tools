"""What one item of the vertical-overlap pass says on the heartbeat (issue
#12521).

The pass counts lower nets, and one of them can be checked against thousands
of nets above it while that count stands still. These tests run the pass
itself on a few boxes and read the line a heartbeat would write at each step
of each item -- synchronously, so every point asserted is the same on any
host -- and once from the forked heartbeat, while a check holds the
interpreter lock.
"""

from __future__ import annotations

import ctypes
import io
import itertools
import os
import sys
import threading
import time

import klayout.db as kdb
import pytest

from klayout_tools import extract_parasitics_coupling as coupling
from klayout_tools.decks import sky130
from klayout_tools.extract_progress import (
    StageTimer,
    active_timer,
    heartbeat_paused,
    stage,
)
from klayout_tools.extract_progress_phases import checked, detail, detailed, quoted

_PHASE = " -- phase vertical_coupling -- "
#: Lower nets of the two populated level pairs below: ``a``, ``b``; ``a``,
#: ``u1``, ``u2``.
_NET_LEVELS = 5


def _levels(circuit: kdb.Circuit, name_of_a: str):
    """Three levels of boxes, as the pass's ``metal_regions`` and ``net_ids``.

    Level 0 holds ``a`` and, far away, ``b``. Level 1 holds ``a`` again (a via
    stack), ``u1`` over ``a`` and ``u2`` sharing only an edge with it. Level 2
    holds ``w``, over ``a`` and ``u1`` and nowhere near ``u2``.
    """
    a, b, u1, u2, w = (
        circuit.create_net(name) for name in (name_of_a, "b", "u1", "u2", "w")
    )

    def box(*corners: int) -> kdb.Region:
        return kdb.Region(kdb.Box(*corners))

    levels: list[dict] = [{} for _ in sky130.PARASITICS.metals]
    levels[0] = {a: box(0, 0, 1000, 1000), b: box(50000, 0, 51000, 1000)}
    levels[1] = {
        a: box(0, 0, 1000, 1000),
        u1: box(0, 0, 500, 500),
        u2: box(1000, 0, 2000, 1000),
    }
    levels[2] = {w: box(0, 0, 300, 300)}
    return levels, {net: net_id for net_id, net in enumerate((a, b, u1, u2, w))}


def _run(circuit: kdb.Circuit, name_of_a: str = "a"):
    levels, net_ids = _levels(circuit, name_of_a)
    return coupling.compute_vertical_coupling(
        levels, net_ids, sky130.PARASITICS, 0.001, circuit
    )


def _traced(monkeypatch, timer: StageTimer) -> list[str]:
    """Record what the heartbeat would say, from the phase on, whenever the
    pass builds a level pair's index, queries it for a lower net, starts an
    exact check, or is about to count a lower net as done."""
    lines: list[str] = []

    def sample() -> None:
        lines.append(timer._heartbeat_line().split(_PHASE)[1])

    index = coupling.neighbour_index
    overlap = coupling._bbox_overlap
    counter = coupling.phase_counter

    def traced_index(regions):
        sample()
        near = index(regions)

        def traced_near(region, lookback_dbu):
            sample()
            return near(region, lookback_dbu)

        return traced_near

    def traced_overlap(box_a, box_b):
        sample()
        return overlap(box_a, box_b)

    def traced_counter(*args, **kwargs):
        tick = counter(*args, **kwargs)

        def traced_tick():
            sample()
            tick()

        return traced_tick

    monkeypatch.setattr(coupling, "neighbour_index", traced_index)
    monkeypatch.setattr(coupling, "_bbox_overlap", traced_overlap)
    monkeypatch.setattr(coupling, "phase_counter", traced_counter)
    return lines


def test_every_step_of_every_item_is_on_the_heartbeat(monkeypatch):
    circuit = kdb.Circuit()
    timer = StageTimer(progress=True, stream=io.StringIO())
    lines = _traced(monkeypatch, timer)

    with active_timer(timer), stage("parasitics_compute"):
        _, coupling_ff, _ = _run(circuit)
        after = timer._heartbeat_line()

    assert lines == [
        "0/5 net-levels -- level pair [0, 1]: indexing 3 upper nets",
        "0/5 net-levels -- level pair [0, 1], net 'a': finding candidates",
        # `a` itself on the level above is no candidate: two, not three. The
        # total is there before the first check, and a check that is running
        # is not among the ones done.
        "0/5 net-levels -- level pair [0, 1], net 'a': 0/2 candidates checked",
        # `u2` only touches `a`, so its check finds nothing; it still counts.
        "0/5 net-levels -- level pair [0, 1], net 'a': 1/2 candidates checked",
        "0/5 net-levels -- level pair [0, 1], net 'a': 2/2 candidates checked",
        # The next item starts over; with no candidate it is done at once.
        "1/5 net-levels -- level pair [0, 1], net 'b': finding candidates",
        "1/5 net-levels -- level pair [0, 1], net 'b': 0/0 candidates checked",
        # The count carries on into the next level pair.
        "2/5 net-levels -- level pair [1, 2]: indexing 1 upper nets",
        "2/5 net-levels -- level pair [1, 2], net 'a': finding candidates",
        "2/5 net-levels -- level pair [1, 2], net 'a': 0/1 candidates checked",
        "2/5 net-levels -- level pair [1, 2], net 'a': 1/1 candidates checked",
        "3/5 net-levels -- level pair [1, 2], net 'u1': finding candidates",
        "3/5 net-levels -- level pair [1, 2], net 'u1': 0/1 candidates checked",
        "3/5 net-levels -- level pair [1, 2], net 'u1': 1/1 candidates checked",
        "4/5 net-levels -- level pair [1, 2], net 'u2': finding candidates",
        "4/5 net-levels -- level pair [1, 2], net 'u2': 0/0 candidates checked",
    ]
    # Nothing of the last item is left once the pass has returned.
    assert after.endswith(f"{_PHASE}{_NET_LEVELS}/{_NET_LEVELS} net-levels")
    # `a`-`u1`, `a`-`w` and `u1`-`w` overlap; `u2` and `b` couple to nothing.
    assert sorted(coupling_ff) == [(0, 2), (0, 4), (2, 4)]


def test_no_state_of_the_pass_pairs_a_count_with_another_item(monkeypatch):
    """Every state published, so every line a heartbeat could write, including
    while a lower net's own geometry is first looked at."""
    states: list[str] = []
    looks: list[str] = []

    class Recording(StageTimer):
        def _publish(self, *args, **kwargs):
            line = self._heartbeat_line() or ""
            if "vertical_coupling" in line:
                # The phase is never there without its count, not even at first.
                states.append(line.split(_PHASE)[1])
            return super()._publish(*args, **kwargs)

    class Watched(kdb.Region):
        def bbox(self):
            looks.append(timer._heartbeat_line().split(_PHASE)[1])
            return super().bbox()

    circuit = kdb.Circuit()
    timer = Recording(progress=True, stream=io.StringIO())
    levels, net_ids = _levels(circuit, "a")
    levels[0] = {net: Watched(region.bbox()) for net, region in levels[0].items()}
    with active_timer(timer), stage("parasitics_compute"):
        coupling.compute_vertical_coupling(
            levels, net_ids, sky130.PARASITICS, 0.001, circuit
        )

    assert looks == [
        "0/5 net-levels -- level pair [0, 1], net 'a': finding candidates",
        "1/5 net-levels -- level pair [0, 1], net 'b': finding candidates",
    ]
    items = [
        "level pair [0, 1], net 'a'",
        "level pair [0, 1], net 'b'",
        "level pair [1, 2], net 'a'",
        "level pair [1, 2], net 'u1'",
        "level pair [1, 2], net 'u2'",
    ]
    named = [state for state in states if ", net '" in state]
    assert {state.rpartition(": ")[0] for state in named} == {
        f"{done}/5 net-levels -- {item}" for done, item in enumerate(items)
    }
    done = [int(state[0]) for state in states]
    assert done == sorted(done)


def test_an_error_inside_an_item_clears_its_detail(monkeypatch):
    circuit = kdb.Circuit()
    timer = StageTimer(progress=True, stream=io.StringIO())
    overlap = coupling._bbox_overlap
    seen: list[str] = []

    def failing(box_a, box_b):
        seen.append(timer._heartbeat_line().split(_PHASE)[1])
        if len(seen) == 2:
            raise RuntimeError("second check")
        return overlap(box_a, box_b)

    monkeypatch.setattr(coupling, "_bbox_overlap", failing)

    with active_timer(timer), stage("parasitics_compute"):
        with pytest.raises(RuntimeError, match="second check"):
            _run(circuit)
        after = timer._heartbeat_line()

    # The check that raised was never counted as done ...
    assert seen == [
        "0/5 net-levels -- level pair [0, 1], net 'a': 0/2 candidates checked",
        "0/5 net-levels -- level pair [0, 1], net 'a': 1/2 candidates checked",
    ]
    # ... nor its item, and the stage no longer names it.
    assert after.endswith(f"{_PHASE}0/{_NET_LEVELS} net-levels")


#: A net that sixty labels were merged into, as KLayout names it.
_MERGED = ",".join(f"label{i:02d}_" + "x" * 72 for i in range(60))


@pytest.mark.skipif(sys.platform == "win32", reason="needs fork")
@pytest.mark.parametrize(
    "held_check, name_of_a, stuck",
    [
        (2, "a", "0/5 net-levels -- level pair [0, 1], net 'a': 1/2"),
        # Three items went by just before: the count is the held item's own.
        (4, "a", "3/5 net-levels -- level pair [1, 2], net 'u1': 0/1"),
        (
            2,
            _MERGED,
            "0/5 net-levels -- level pair [0, 1], net "
            f"{quoted(_MERGED.replace(',', '|'))}: 1/2",
        ),
    ],
    ids=["first item", "after quick items", "long merged name"],
)
def test_a_check_holding_the_interpreter_lock_repeats_the_count_before_it(
    monkeypatch, capfd, held_check, name_of_a, stuck
):
    """One long native call: the thread cannot write, so the forked heartbeat
    does, and what it repeats is the number of checks *finished*."""
    circuit = kdb.Circuit()
    timer = StageTimer(progress="heartbeat", heartbeat_s=0.2)
    overlap = coupling._bbox_overlap
    calls = 0
    during = ""

    def read_stderr():
        # capfd seeks and truncates the same file the child writes to.
        with timer._stall._writing:
            return capfd.readouterr().err

    def held(box_a, box_b):
        nonlocal calls, during
        calls += 1
        if calls == held_check:
            # A beat after this check returns can already name the next item.
            read_stderr()
            ctypes.PyDLL(None).sleep(2)  # returns with the lock still held
            during = read_stderr()
        return overlap(box_a, box_b)

    monkeypatch.setattr(coupling, "_bbox_overlap", held)

    with active_timer(timer), stage("parasitics_compute"), heartbeat_paused():
        _run(circuit, name_of_a)

    # Several lines, alike but for the seconds: that check is running.
    lines = during.splitlines()
    assert len(lines) >= 2
    assert {line.split(_PHASE)[1] for line in lines} == {f"{stuck} candidates checked"}


@pytest.mark.skipif(sys.platform == "win32", reason="needs fork")
@pytest.mark.parametrize("progress", [True, "heartbeat"])
def test_a_delayed_thread_never_writes_behind_the_forked_heartbeat(
    monkeypatch, tmp_path, progress
):
    """The thread loses the interpreter lock with a line in hand, the pass moves
    on and the forked heartbeat reports the later item. The thread's line must
    not follow it. The thread runs throughout, also into a check that holds the
    lock, which the forked heartbeat still reports."""
    parent = os.getpid()
    sampled, overtaken = threading.Event(), threading.Event()
    log = tmp_path / "stderr"

    class Delayed(StageTimer):
        def _emit(self, message):
            if os.getpid() == parent and ": 1/2 candidates checked" in message:
                sampled.set()
                overtaken.wait(30)
            super()._emit(message)

    def until(ready):
        deadline = time.monotonic() + 30
        while not ready():
            assert time.monotonic() < deadline, log.read_text()
            time.sleep(0.005)

    circuit = kdb.Circuit()
    overlap = coupling._bbox_overlap
    calls = 0

    def paced(box_a, box_b):
        nonlocal calls
        calls += 1
        if calls == 2:
            until(lambda: sampled.is_set() or ": 1/2 cand" in log.read_text())
        elif calls == 3:
            until(lambda: "2/5 net-levels -- level pair [1, 2]" in log.read_text())
            overtaken.set()
            size = log.stat().st_size
            until(lambda: log.stat().st_size > size + 200)
        elif calls == 4:
            ctypes.PyDLL(None).sleep(2)  # returns with the lock still held
        return overlap(box_a, box_b)

    monkeypatch.setattr(coupling, "_bbox_overlap", paced)
    with log.open("a", encoding="utf-8") as stream:
        timer = Delayed(progress=progress, heartbeat_s=0.05, stream=stream)
        with active_timer(timer), stage("parasitics_compute"):
            _run(circuit)

    lines = [line for line in log.read_text().splitlines() if _PHASE in line]
    said = [line.split(_PHASE)[1] for line in lines]
    done = [int(text[0]) for text in said]
    assert done == sorted(done), said
    checks = [text for text in said if text.endswith("candidates checked")]
    # No item's count comes back once another one has been reported.
    runs = [text for text, _lines in itertools.groupby(checks)]
    assert len(runs) == len(set(runs)), said
    held = "3/5 net-levels -- level pair [1, 2], net 'u1': 0/1 candidates checked"
    assert said.count(held) >= 3


def test_a_long_name_keeps_both_ends_and_says_how_long_it_is():
    assert quoted("VDD") == "'VDD'"
    assert quoted("n" * 160) == repr("n" * 160)
    assert quoted("h" * 120 + "middle" + "t" * 40) == (
        f"'{'h' * 120}...{'t' * 40}' (166 characters)"
    )


def test_item_details_are_noops_without_an_active_timer():
    detail("nothing to tell")
    with detailed():
        assert list(checked("an item", [1, 2])) == [1, 2]


def test_a_detailed_block_clears_the_detail_however_it_ends():
    timer = StageTimer(progress=True, stream=io.StringIO())
    with active_timer(timer), stage("work"):
        with detailed():
            for candidate in checked("an item", ["x", "y"]):
                done = 0 if candidate == "x" else 1
                assert timer._heartbeat_line().endswith(
                    f"s total) -- an item: {done}/2 candidates checked"
                )
            assert timer._heartbeat_line().endswith(
                " -- an item: 2/2 candidates checked"
            )
        assert timer._heartbeat_line().endswith("s total)")
        with pytest.raises(ValueError, match="stop"), detailed():
            detail("about to fail")
            raise ValueError("stop")
        assert timer._heartbeat_line().endswith("s total)")
