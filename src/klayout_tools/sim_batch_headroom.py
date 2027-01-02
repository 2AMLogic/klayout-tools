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

A reading never moves a launch past its backoff's end: a status command is
given no longer than what is left of the backoff, and a launch waiting on
another's reading gives up there too.
"""

from __future__ import annotations

import threading
from dataclasses import dataclass
from typing import TYPE_CHECKING

from .sim_batch_contract import _CAPACITY_BACKOFF_BASE_S, BatchError
from .sim_batch_refusal import shared_budget_hold
from .sim_errors import SimError

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator

    from . import remote_transport
    from .sim_batch import BatchConfig

#: Seconds after a refusal before a reading may end the wait: the backoff
#: schedule's base. The first backoff is never longer (its jitter keeps it
#: below the nominal), so only a later one is cut short, and a launch that a
#: reading brought forward and the fleet refused anyway is not made again
#: sooner than the schedule's first retry.
HEADROOM_FLOOR_S = _CAPACITY_BACKOFF_BASE_S

#: The least time from one reading of a fleet to the next. A reading is one
#: ``status --json``: an EC2 describe, an S3 listing and a lookup per
#: unreleased hold. It takes no reservation, and is stale the moment another
#: launch takes the room it announced.
HEADROOM_POLL_S = 15.0

#: The longest a launch waiting on another's read goes without looking at its
#: own deadline and at whether its client was interrupted.
_SHARED_READ_SLICE_S = 1.0

FleetKey = tuple[str, str, str | None]


def _fleet_key(config: BatchConfig) -> FleetKey:
    """What decides the status command, so one fleet's reading is never
    served to a launch waiting on another."""
    return (config.provision_script, config.profile, config.region)


def _vcpu_headroom(
    config: BatchConfig, run: remote_transport.CommandRunner, within_s: float
) -> int | None:
    """The fleet's ``vcpu_headroom`` as ``status --json`` reports it now:
    ``None`` when the fleet sets no budget or reports no reservations, and
    when the status command fails, times out (after ``within_s`` at the
    latest) or prints something else -- each leaves the wait on its timer."""
    from .sim_batch_fleet_status import read_fleet_inventory  # imports sim_batch

    try:
        inventory = read_fleet_inventory(config, runner=run, within_s=within_s)
        return inventory["fleet"]["vcpu_headroom"]
    except SimError:
        return None


@dataclass
class _Reading:
    """One ``status --json``: when it finished, the headroom it reported, and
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
    per :data:`HEADROOM_POLL_S` and shared: a waiter that finds one that
    finished less than that ago uses it, one that finds a read in progress
    waits for its result (however long the read takes, up to the waiter's own
    deadline), and only then reads itself. A reading is spent at the rate of
    the holds it brings forward (:meth:`_Reading.leaves`), so an opening
    launches one waiter and the rest wait for the next reading. No waiter
    needs jitter.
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
        deadline: float,
        abort: Callable[[], None],
    ) -> bool:
        """Whether the fleet's headroom leaves room for a launch holding
        ``hold`` vCPU, by the last reading if that is fresh
        (:data:`HEADROOM_POLL_S`) and by one taken now otherwise; ``now`` is
        the caller's clock. The room a fitting reading leaves is spent by the
        launch that asked.

        ``deadline`` is when the caller launches anyway: its own status
        command is cut off there, and it stops waiting for another's there,
        both answering ``False``. ``abort`` raises once the caller's client
        was interrupted; it is called while waiting for another's read."""
        key = _fleet_key(config)
        with self._cond:
            while (reading := self._fresh(key, now)) is None and key in self._reading:
                left = deadline - now()
                if left <= 0:
                    return False
                self._cond.wait(min(left, _SHARED_READ_SLICE_S))
                abort()
            if reading is not None:
                return reading.leaves(hold)
            left = deadline - now()
            if left <= 0:
                return False
            self._reading.add(key)
        try:
            headroom = _vcpu_headroom(config, run, left)
        except BaseException:
            with self._cond:
                self._reading.discard(key)
                self._cond.notify_all()
            raise
        with self._cond:
            self._reading.discard(key)
            self._cond.notify_all()
            finished = now()
            if headroom is None and finished >= deadline:
                # Cut off by this caller's deadline: that says nothing about
                # the fleet, so a waiter with time left reads for itself.
                return False
            reading = self._readings[key] = _Reading(finished, headroom)
            return reading.leaves(hold)

    def _fresh(self, key: FleetKey, now: Callable[[], float]) -> _Reading | None:
        """The last reading of ``key`` when it finished less than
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
    while no reading fits: the time the reads take is part of the backoff,
    not added to it, so the launch then comes at the backoff's end as before
    and the wait still ends within its budget. ``sleep`` and ``abort`` are
    the caller's: an interrupted client leaves between sleep slices, and
    before the launch that would follow a read.
    """

    def __init__(
        self,
        config: BatchConfig,
        run: remote_transport.CommandRunner,
        sleep: Callable[[float], None],
        monotonic: Callable[[], float],
        abort: Callable[[], None] | None = None,
        readings: HeadroomReadings | None = None,
    ) -> None:
        self._config = config
        self._run = run
        self._sleep = sleep
        self._monotonic = monotonic
        self._abort = abort if abort is not None else lambda: None
        self._readings = _readings if readings is None else readings

    def backoff(self, exc: BatchError, delay: float) -> float:
        """Sleep ``delay`` after ``exc``, or less: after a shared-budget
        refusal naming its hold, end the sleep once the fleet's headroom fits
        that hold. Returns the seconds slept, which leaves out the time the
        status reads took, and raises through ``abort`` rather than return to
        an interrupted client."""
        slept = sum(self._timed_sleep(s) for s in self.delays(exc, delay))
        self._abort()
        return slept

    def delays(self, exc: BatchError, delay: float) -> Iterator[float]:
        """Yield each sleep before rechecking headroom or launching. A shard
        dispatcher can wait for completions during the same intervals."""
        hold = shared_budget_hold(exc)
        if hold is None or delay <= HEADROOM_FLOOR_S:
            yield delay
            return
        deadline = self._monotonic() + delay
        yield HEADROOM_FLOOR_S
        while self._monotonic() < deadline:
            if self._readings.fits(
                self._config,
                self._run,
                self._monotonic,
                hold,
                deadline,
                self._abort,
            ):
                break
            left = deadline - self._monotonic()
            if left > 0:
                yield min(HEADROOM_POLL_S, left)

    def _timed_sleep(self, seconds: float) -> float:
        before = self._monotonic()
        self._sleep(seconds)
        return self._monotonic() - before
