"""The readings of the fleet's vCPU headroom that the launches of one process
share (issue #11399): one ``status --json`` per interval however many wait on
a fleet, none of them held past its own backoff. The wait around them is
tested in ``test_sim_batch_headroom``, whose fakes are used here.
"""

from __future__ import annotations

import threading
from concurrent.futures import Future, ThreadPoolExecutor
from concurrent.futures import TimeoutError as FutureTimeout
from functools import partial

import pytest

from klayout_tools import sim_batch as sb
from klayout_tools import sim_batch_headroom
from klayout_tools.sim_batch_capacity import CapacityWaitObserved
from klayout_tools.sim_batch_headroom import HEADROOM_POLL_S, HeadroomReadings
from test_sim_batch import _config, _FakeClock
from test_sim_batch_headroom import HOLD, _Fleet, _launch

POLL = HEADROOM_POLL_S


def _fits(
    run,
    clock,
    *,
    hold=HOLD,
    tmp_path=None,
    readings=None,
    deadline=600.0,
    abort=lambda: None,
    **config,
):
    """``HeadroomReadings.fits`` for a launch holding ``hold`` vCPU that goes
    ahead anyway at ``deadline``, on a fresh set of readings unless
    ``readings`` is given."""
    readings = readings if readings is not None else HeadroomReadings()
    return readings.fits(
        _config(tmp_path, image_profile="sim", **config),
        run,
        clock.monotonic,
        hold,
        deadline,
        abort,
    )


def test_a_reading_is_taken_once_an_interval_and_spent_by_the_launch_it_fits(
    tmp_path,
):
    clock = _FakeClock()
    fleet = _Fleet(refused=10, status=[HOLD])
    readings = HeadroomReadings()

    assert _fits(fleet, clock, tmp_path=tmp_path, readings=readings) is True
    # The same reading, still fresh: the room it announced is spent.
    clock.sleep(POLL - 1)
    assert _fits(fleet, clock, tmp_path=tmp_path, readings=readings) is False
    # Stale now: read again.
    clock.sleep(1)
    assert _fits(fleet, clock, tmp_path=tmp_path, readings=readings) is True
    assert fleet.reads == 2 and fleet.launches == {}


def test_a_reading_with_room_for_two_launches_both(tmp_path):
    clock = _FakeClock()
    fleet = _Fleet(refused=10, status=[2 * HOLD])
    readings = HeadroomReadings()

    assert _fits(fleet, clock, tmp_path=tmp_path, readings=readings) is True
    assert _fits(fleet, clock, tmp_path=tmp_path, readings=readings) is True
    assert _fits(fleet, clock, tmp_path=tmp_path, readings=readings) is False
    assert fleet.reads == 1


def test_a_waiter_finding_a_read_in_progress_takes_its_result(tmp_path):
    fleet = _Fleet(refused=10, status=[HOLD])
    entered, release = threading.Event(), threading.Event()

    def held(argv, timeout_s):
        """The fleet, with its status command held until ``release``."""
        if argv[1:3] == ["status", "--json"]:
            entered.set()
            assert release.wait(10), "the reading was never released"
        return fleet(argv, timeout_s)

    readings = HeadroomReadings()
    with ThreadPoolExecutor(max_workers=2) as pool:
        reader = pool.submit(
            _fits, held, _FakeClock(), tmp_path=tmp_path, readings=readings
        )
        assert entered.wait(10), "the reading never began"
        waiter = pool.submit(
            _fits, held, _FakeClock(), tmp_path=tmp_path, readings=readings
        )
        try:
            assert _still_running(waiter)
        finally:
            release.set()
        assert reader.result(timeout=10) is True
        # The reading the waiter waited for was spent by the launch that
        # took it; the waiter polls again after its slice.
        assert waiter.result(timeout=10) is False
    assert fleet.reads == 1


def _held(fleet, entered, release, clock=None, takes=0.0):
    """``fleet``, with its status command held until ``release``, then taking
    ``takes`` seconds of ``clock``."""

    def run(argv, timeout_s):
        if argv[1:3] == ["status", "--json"]:
            entered.set()
            assert release.wait(10), "the reading was never released"
            if clock is not None:
                clock.now += takes
        return fleet(argv, timeout_s)

    return run


def test_a_read_longer_than_the_poll_interval_still_serves_its_waiters(tmp_path):
    fleet = _Fleet(refused=10, status=[2 * HOLD])
    clock, readings = _FakeClock(), HeadroomReadings()
    entered, release = threading.Event(), threading.Event()
    run = _held(fleet, entered, release, clock, takes=POLL + 1)

    with ThreadPoolExecutor(max_workers=2) as pool:
        ask = partial(
            pool.submit, _fits, run, clock, tmp_path=tmp_path, readings=readings
        )
        reader = ask()
        assert entered.wait(10), "the reading never began"
        waiter = ask()
        try:
            assert _still_running(waiter)
        finally:
            release.set()
        assert reader.result(timeout=10) is True
        assert waiter.result(timeout=10) is True
    assert fleet.reads == 1


@pytest.mark.parametrize("leaves", ["at-its-deadline", "interrupted"])
def test_a_waiter_on_anothers_read_does_not_outstay_its_own_wait(
    tmp_path, monkeypatch, leaves
):
    monkeypatch.setattr(sim_batch_headroom, "_SHARED_READ_SLICE_S", 0.01)
    fleet = _Fleet(refused=10, status=[HOLD])
    clock, readings = _FakeClock(), HeadroomReadings()
    entered, release = threading.Event(), threading.Event()
    run = _held(fleet, entered, release)
    abort = threading.Event()

    with ThreadPoolExecutor(max_workers=2) as pool:
        reader = pool.submit(
            _fits, run, _FakeClock(), tmp_path=tmp_path, readings=readings
        )
        assert entered.wait(10), "the reading never began"
        waiter = pool.submit(
            _fits,
            run,
            clock,
            tmp_path=tmp_path,
            readings=readings,
            deadline=5.0,
            abort=partial(sb._client_interrupted, abort),
        )
        try:
            assert _still_running(waiter)
            if leaves == "interrupted":
                abort.set()
                with pytest.raises(sb.BatchClientInterrupted):
                    waiter.result(timeout=10)
            else:
                clock.now = 5.0
                assert waiter.result(timeout=10) is False
            assert not reader.done()
        finally:
            release.set()
    assert fleet.reads == 1


def test_a_read_cut_off_by_one_waiter_s_deadline_is_not_shared(tmp_path):
    clock, readings = _FakeClock(), HeadroomReadings()
    fleet = _Fleet(clock, refused=10, status=[HOLD], read_takes=20.0)
    ask = partial(_fits, fleet, clock, tmp_path=tmp_path, readings=readings)

    assert ask(deadline=5.0) is False
    # A waiter with time left reads for itself, at once.
    assert ask(deadline=600.0) is True
    assert fleet.timeouts == [5.0, 90.0]
    # A deadline already reached reads nothing.
    clock.sleep(POLL)
    assert ask(deadline=clock.now) is False
    assert fleet.reads == 2


def _still_running(future: Future) -> bool:
    try:
        future.result(timeout=0.2)
    except FutureTimeout:
        return True
    return False


def test_a_read_that_raises_leaves_no_waiter_stuck(tmp_path):
    fleet = _Fleet(refused=10, status=[KeyboardInterrupt(), HOLD])
    readings = HeadroomReadings()

    with pytest.raises(KeyboardInterrupt):
        _fits(fleet, _FakeClock(), tmp_path=tmp_path, readings=readings)
    assert _fits(fleet, _FakeClock(), tmp_path=tmp_path, readings=readings) is True
    assert fleet.reads == 2


def test_readings_of_one_fleet_are_never_served_to_another(tmp_path):
    fleet = _Fleet(refused=10, status=[HOLD])
    clock, readings = _FakeClock(), HeadroomReadings()

    assert _fits(fleet, clock, tmp_path=tmp_path, readings=readings) is True
    assert (
        _fits(fleet, clock, tmp_path=tmp_path, readings=readings, profile="other")
        is True
    )
    assert fleet.reads == 2


def test_one_opening_launches_one_of_two_waiters(tmp_path):
    """Two jobs refused together for the shared budget: the reading that
    finds the room launches one of them, and the other keeps its schedule."""
    fleet = _Fleet(refused=2, status=[HOLD, 0])
    clocks = {job: _FakeClock() for job in ("job-a", "job-b")}

    def launch(job):
        try:
            return _launch(tmp_path, fleet, clocks[job], 600.0, job=job)
        except sb.BatchError as exc:  # pragma: no cover - the launch must succeed
            return exc

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = dict(zip(clocks, pool.map(launch, clocks), strict=True))
    # One job launched at its floor (30 s + 30 s of sleep); the other waited
    # for the next reading, found the room gone, and launched on schedule.
    assert sorted(len(clock.sleeps) for clock in clocks.values()) == [2, 4]
    assert fleet.launches == {"job-a": 3, "job-b": 3}
    assert sorted(results.values(), key=lambda r: r.waited_s) == [
        CapacityWaitObserved(waited_s=60.0, attempts=2, allocated=True),
        CapacityWaitObserved(waited_s=90.0, attempts=2, allocated=True),
    ]
    assert fleet.reads == 2
