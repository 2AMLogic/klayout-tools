"""A capacity wait that reads the fleet's vCPU headroom between its backoff
sleeps (issue #11399).

:func:`klayout_tools.sim_batch.launch_job` retries a launch refused for
capacity on a timer: about 30 s, doubling to 10 min, so a 600 s
``--wait-for-capacity`` makes about five re-launches, and each ``launch
--apply`` spends some 40 s in AWS reads before the provisioner decides. On a
fleet whose shared vCPU budget frees one reservation every few minutes, and
where other submitters take each within one to four, a job asleep in a long
backoff is seldom asking when the room appears; a fresh submission is.

So a launch refused with limit ``shared_vcpu_budget`` -- the one refusal that
is about room other launches hold -- also reads ``batch-fleet-provision.sh
status --json`` between its sleeps, and launches as soon as a reading reports
``vcpu_headroom`` at least as large as the hold its refusal named
(:func:`klayout_tools.sim_batch_refusal.shared_budget_hold`). Every other
refusal waits on its timer as before, and so does this one while the fleet
reports no headroom, the hold is not in the refusal, or the status command
fails or is unsupported.

* :data:`HEADROOM_FLOOR_S` -- the backoff as a floor: no reading brings a
  launch forward sooner than this after a refusal, so a launch that fit and
  was refused anyway (the room taken in between) is not made again sooner;
* :data:`HEADROOM_POLL_S` -- the least time between two readings;
* :class:`HeadroomReadings` -- the process's last reading of a fleet, shared
  by every launch waiting on it: one ``status --json`` per interval however
  many wait, spent at the rate of the holds it brings forward, so an opening
  launches one waiter and the others wait for the next reading instead of
  racing for it;
* :class:`HeadroomWait` -- one ``launch_job`` call's backoff sleep, ended
  early by a reading that fits.
"""

from __future__ import annotations

import threading
from dataclasses import dataclass
from typing import TYPE_CHECKING

from .sim_batch_contract import _CAPACITY_BACKOFF_BASE_S, BatchError
from .sim_batch_refusal import shared_budget_hold
from .sim_errors import SimError

if TYPE_CHECKING:
    from collections.abc import Callable

    from . import remote_transport
    from .sim_batch import BatchConfig

#: Seconds after a refusal before a reading may end the wait: the backoff
#: schedule's base. The first backoff is never longer (its jitter keeps it
#: below the nominal), so only a later one is cut short, and a launch that a
#: reading brought forward and the fleet refused anyway is not made again
#: sooner than the schedule's first retry.
HEADROOM_FLOOR_S = _CAPACITY_BACKOFF_BASE_S

#: The least time between two readings of one fleet. A reading is one
#: ``status --json``: an EC2 describe, an S3 listing and a lookup per
#: unreleased hold. It takes no reservation, and is stale the moment another
#: launch takes the room it announced.
HEADROOM_POLL_S = 15.0

FleetKey = tuple[str, str, str | None]


def _fleet_key(config: BatchConfig) -> FleetKey:
    """What decides the status command, so one fleet's reading is never
    served to a launch waiting on another."""
    return (config.provision_script, config.profile, config.region)


def _vcpu_headroom(
    config: BatchConfig, run: remote_transport.CommandRunner
) -> int | None:
    """The fleet's ``vcpu_headroom`` as ``status --json`` reports it now:
    ``None`` when the fleet sets no budget or reports no reservations, and
    when the status command fails, times out or prints something else -- each
    leaves the wait on its timer."""
    from .sim_batch_fleet_status import read_fleet_inventory  # imports sim_batch

    try:
        return read_fleet_inventory(config, runner=run)["fleet"]["vcpu_headroom"]
    except SimError:
        return None


@dataclass
class _Reading:
    """One ``status --json``: when it started, the headroom it reported, and
    how much of that the launches it brought forward hold."""

    at: float
    headroom: int | None
    spent: int = 0

    def leaves(self, hold: int) -> bool:
        """Whether ``hold`` vCPU of the headroom is still unspent; when so,
        the launch that asked takes it."""
        if self.headroom is None or self.headroom - self.spent < hold:
            return False
        self.spent += hold
        return True


class HeadroomReadings:
    """The process's last reading of each fleet's vCPU headroom (issue #11399).

    Every launch of this process waiting on a fleet's shared budget reads its
    headroom between backoff sleeps. Taken one launch at a time that is one
    ``status --json`` per interval per waiter, all reading the same figure and
    all racing for the one opening it announces. So a reading is taken once
    per :data:`HEADROOM_POLL_S` and shared: a waiter that finds one younger
    than that uses it, one that finds a read in progress waits for its result,
    and only then reads itself. A reading is spent at the rate of the holds it
    brings forward (:meth:`_Reading.leaves`), so an opening launches one
    waiter and the rest wait for the next reading. No waiter needs jitter.
    """

    def __init__(self) -> None:
        self._cond = threading.Condition()
        self._readings: dict[FleetKey, _Reading] = {}
        self._reading: set[FleetKey] = set()

    def fits(
        self,
        config: BatchConfig,
        run: remote_transport.CommandRunner,
        now: Callable[[], float],
        hold: int,
    ) -> bool:
        """Whether the fleet's headroom leaves room for a launch holding
        ``hold`` vCPU, by the last reading if that is younger than
        :data:`HEADROOM_POLL_S` and by one taken now otherwise; ``now`` is the
        caller's clock. The room a fitting reading leaves is spent by the
        launch that asked."""
        key = _fleet_key(config)
        with self._cond:
            reading = self._fresh(key, now)
            while reading is None and key in self._reading:
                self._cond.wait()
                reading = self._fresh(key, now)
            if reading is not None:
                return reading.leaves(hold)
            self._reading.add(key)
        started = now()
        try:
            headroom = _vcpu_headroom(config, run)
        except BaseException:
            with self._cond:
                self._reading.discard(key)
                self._cond.notify_all()
            raise
        with self._cond:
            self._reading.discard(key)
            reading = self._readings[key] = _Reading(started, headroom)
            self._cond.notify_all()
            return reading.leaves(hold)

    def _fresh(self, key: FleetKey, now: Callable[[], float]) -> _Reading | None:
        """The last reading of ``key`` when it started less than
        :data:`HEADROOM_POLL_S` ago."""
        reading = self._readings.get(key)
        if reading is None or now() - reading.at >= HEADROOM_POLL_S:
            return None
        return reading


_readings = HeadroomReadings()


class HeadroomWait:
    """One ``launch_job`` call's backoff sleeps after refusals (issue #11399).

    A sleep that follows a shared-budget refusal naming its hold, and that is
    longer than :data:`HEADROOM_FLOOR_S`, is cut short: once the floor has
    been slept, the fleet's headroom is read (:class:`HeadroomReadings`) every
    :data:`HEADROOM_POLL_S`, and the sleep ends as soon as a reading leaves
    room for the hold. Every other sleep is slept whole, and so is this one
    while no reading fits: the launch then comes at the backoff's end as
    before, so no launch is tried later than without the readings, and the
    wait still ends within its budget. ``sleep`` is the caller's, so an
    interrupted client still leaves between slices.
    """

    def __init__(
        self,
        config: BatchConfig,
        run: remote_transport.CommandRunner,
        sleep: Callable[[float], None],
        monotonic: Callable[[], float],
        readings: HeadroomReadings | None = None,
    ) -> None:
        self._config = config
        self._run = run
        self._sleep = sleep
        self._monotonic = monotonic
        self._readings = _readings if readings is None else readings

    def backoff(self, exc: BatchError, delay: float) -> None:
        """Sleep ``delay`` after ``exc``, or less: after a shared-budget
        refusal naming its hold, end the sleep once the fleet's headroom fits
        that hold."""
        hold = shared_budget_hold(exc)
        if hold is None or delay <= HEADROOM_FLOOR_S:
            self._sleep(delay)
            return
        deadline = self._monotonic() + delay
        self._sleep(HEADROOM_FLOOR_S)
        while self._monotonic() < deadline:
            if self._readings.fits(self._config, self._run, self._monotonic, hold):
                return
            now = self._monotonic()
            if now < deadline:
                self._sleep(min(HEADROOM_POLL_S, deadline - now))
