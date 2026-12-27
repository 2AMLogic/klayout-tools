"""A capacity wait that reads the fleet's headroom between its backoff sleeps
(issue #11399).

:func:`klayout_tools.sim_batch.launch_job` retried a refused launch on a
timer only: about five re-launches in a 600 s ``--wait-for-capacity``, so a
job asleep in a backoff was seldom asking when the fleet's shared vCPU budget
freed a reservation. After a refusal for that budget the wait now reads
``batch-fleet-provision.sh status --json`` between the sleeps it would have
slept whole, and launches as soon as a reading leaves room for the hold the
refusal named. Fakes come from ``test_sim_batch`` (the runner and the clock);
the readings the launches of one process share are tested in
``test_sim_batch_headroom_readings``.
"""

from __future__ import annotations

import json
import subprocess
import threading
from collections import Counter
from functools import partial
from itertools import pairwise

import pytest

from helpers.subprocess_fakes import fake_completed
from klayout_tools import sim_batch as sb
from klayout_tools import sim_batch_headroom
from klayout_tools.sim_batch_capacity import CapacityWaitObserved
from klayout_tools.sim_batch_headroom import (
    HEADROOM_FLOOR_S,
    HEADROOM_POLL_S,
    HeadroomReadings,
    HeadroomWait,
)
from klayout_tools.sim_batch_refusal import refusal_fields, shared_budget_hold
from test_sim_batch import (
    _CAP_REFUSAL,
    _CAPACITY_REFUSAL,
    _VCPU_REFUSAL,
    _config,
    _FakeClock,
    _FakeRunner,
)
from test_sim_batch_capacity_exit import PROFILE_REFUSAL

#: The hold ``_VCPU_REFUSAL`` names: one instance of up to 32 vCPU.
HOLD = 32
FLOOR, POLL = HEADROOM_FLOOR_S, HEADROOM_POLL_S
_LAUNCHED = "launched 1 instance(s) for job {job}\n"


def _refused(
    stderr: str = _VCPU_REFUSAL, limit: str | None = "shared_vcpu_budget"
) -> sb.BatchError:
    """The error ``launch_job`` catches for a provisioner refusal: ``code``
    ``batch_no_capacity``, with the ``limit`` a resolved image profile lets
    klt read (``None``: a bare config, which reads none)."""
    refusal = None if limit is None else {"limit": limit}
    return sb.BatchError(
        f"batch-fleet-provision.sh launch failed (exit 1): {stderr}",
        code="batch_no_capacity",
        refusal=refusal,
    )


def _status(
    *, headroom: int | None = HOLD, budget: int | None = 224, report: bool = True
) -> str:
    """One ``status --json`` document: the fleet runs ``224 - headroom`` vCPU
    of a 224 budget with nothing reserved, so ``vcpu_headroom`` is ``headroom``;
    ``budget=None`` sets no budget and ``report=False`` omits the reservation
    figures (a null headroom either way)."""
    document: dict[str, object] = {
        "observed_at": "2026-12-27T09:00:00Z",
        "instances": [],
        "instance_count": 0,
        "instance_cap": 10,
        "vcpus_in_use": 224 - (headroom or 0),
        "vcpu_budget": budget,
    }
    if report:
        document |= {"vcpus_reserved": 0, "reservation_count": 0}
    return json.dumps(document)


#: Answers a status read cannot use, each leaving the wait on its timer.
UNREADABLE = {
    "no-budget": _status(headroom=None),
    "reservations-unreported": _status(report=False),
    "fails": fake_completed(returncode=1, stderr="error: status: unknown argument"),
    "garbage": fake_completed("not a fleet inventory"),
    "empty": fake_completed(),
    "times-out": subprocess.TimeoutExpired("status", 90.0),
}

#: Other refusals, as the provisioner prints them: ``(exit status, stderr)``.
OTHER_REFUSALS = {
    "spot_pools": (1, _CAPACITY_REFUSAL),
    "instance_cap": (1, _CAP_REFUSAL),
    "profile_vcpu_slice": (75, PROFILE_REFUSAL),
    "unidentified": (75, "error: try again later"),
}


class _Fleet(_FakeRunner):
    """Answers ``launch --apply`` and ``status --json``, and records both.

    The first ``refused`` paid launches return ``refusal`` (``stderr``, or
    ``(exit status, stderr)``); every later one launches. Each status read
    takes the next of ``status``, the last repeating: an ``int`` is the
    headroom it reports, ``None`` a null one, a ``str`` is the document
    itself, a ``CompletedProcess`` goes back as is and an exception is
    raised. ``launches`` counts paid launches by job and ``reads`` status
    reads; with a ``clock``, ``launched_at`` and ``read_at`` are when each
    command started and a status read takes ``read_takes`` of its time, or
    times out once it has taken the timeout it was given (``timeouts``).
    """

    def __init__(
        self,
        clock=None,
        *,
        refused: int,
        status: list,
        refusal=_VCPU_REFUSAL,
        read_takes: float = 0.0,
    ):
        super().__init__()
        self.clock = clock
        self.refused = refused
        self.refusal = refusal if isinstance(refusal, tuple) else (1, refusal)
        self.answers = status
        self.read_takes = read_takes
        self.launches: Counter[str] = Counter()
        self.reads = 0
        self.launched_at: list[float] = []
        self.read_at: list[float] = []
        self.timeouts: list[float] = []

    def _at(self, log: list[float]) -> None:
        if self.clock is not None:
            log.append(self.clock.now)

    def __call__(self, argv, timeout_s):
        self.calls.append(list(argv))
        if argv[1:3] == ["launch", "--job"]:
            assert "--apply" in argv, argv
            job = argv[3]
            self.launches[job] += 1
            self._at(self.launched_at)
            if self.launches[job] <= self.refused:
                return fake_completed(
                    returncode=self.refusal[0], stderr=self.refusal[1]
                )
            return fake_completed(_LAUNCHED.format(job=job))
        assert argv[1:3] == ["status", "--json"], argv
        self.reads += 1
        self._at(self.read_at)
        self.timeouts.append(timeout_s)
        if self.clock is not None:
            self.clock.now += min(self.read_takes, timeout_s)
            if self.read_takes > timeout_s:
                raise subprocess.TimeoutExpired(argv, timeout_s)
        answer = self.answers[min(self.reads, len(self.answers)) - 1]
        if isinstance(answer, BaseException):
            raise answer
        if isinstance(answer, subprocess.CompletedProcess):
            return answer
        if isinstance(answer, (int, type(None))):
            answer = _status(headroom=answer)
        return fake_completed(answer)


def _launch(tmp_path, fleet, clock, budget: float, job: str = "job-1"):
    """``launch_job`` on the fake clock, every backoff at its nominal length."""
    return sb.launch_job(
        _config(tmp_path, capacity_wait_s=budget, image_profile="sim"),
        job,
        runner=fleet,
        sleep=clock.sleep,
        monotonic=clock.monotonic,
        jitter=lambda: 1.0,
    )


def _exhausted(tmp_path, fleet, clock, budget: float) -> sb.BatchError:
    with pytest.raises(sb.BatchError) as excinfo:
        _launch(tmp_path, fleet, clock, budget)
    return excinfo.value


def test_the_shared_budget_refusal_names_its_hold():
    assert shared_budget_hold(_refused()) == HOLD
    wide = "+ 2 instance(s) of up to 16 vCPU exceeds BATCH_MAX_VCPU=64"
    assert shared_budget_hold(_refused(wide)) == 32


@pytest.mark.parametrize(
    "refusal",
    [
        _refused(PROFILE_REFUSAL),
        _refused(_CAPACITY_REFUSAL),
        _refused("error: exceeds BATCH_MAX_VCPU=224"),
        _refused(limit=None),  # a bare config
    ],
    ids=["slice", "spot", "no-figures", "no-limit"],
)
def test_nothing_is_guessed_for_any_other_refusal(refusal):
    assert shared_budget_hold(refusal) is None


def test_an_opening_ends_the_backoff_early(tmp_path):
    clock = _FakeClock()
    fleet = _Fleet(clock, refused=2, status=[0, HOLD])
    observed = _launch(tmp_path, fleet, clock, 600.0)

    # Scheduled at 0, 30 and 90 s; the room a reading reported at 75 s was
    # launched for at once.
    assert fleet.launched_at == [0.0, 30.0, 75.0]
    assert fleet.read_at == [60.0, 75.0]
    assert observed == CapacityWaitObserved(waited_s=75.0, attempts=2, allocated=True)
    assert clock.sleeps == [30.0, FLOOR, POLL]


def test_no_room_keeps_the_schedule_and_adds_no_launch(tmp_path):
    clock = _FakeClock()
    fleet = _Fleet(clock, refused=10, status=[HOLD - 1])
    error = _exhausted(tmp_path, fleet, clock, 390.0)

    # Backoffs of 30, 60, 120 and the 180 s left: the launches as before.
    assert fleet.launched_at == [0.0, 30.0, 90.0, 210.0, 390.0]
    # A read at the floor of each backoff longer than it, then every POLL s
    # up to its end.
    assert fleet.read_at == (
        [60.0, 75.0]
        + [120.0 + POLL * i for i in range(6)]
        + [240.0 + POLL * i for i in range(10)]
    )
    assert sum(clock.sleeps) == 390.0
    assert error.code == "batch_no_capacity" and _VCPU_REFUSAL in str(error)
    assert "exhausted after 5 launch attempt(s)" in str(error)


def test_a_read_takes_no_reservation_and_launches_nothing(tmp_path):
    clock = _FakeClock()
    fleet = _Fleet(clock, refused=3, status=[HOLD])
    _launch(tmp_path, fleet, clock, 600.0)

    reads = [argv for argv in fleet.calls if argv[1:3] == ["status", "--json"]]
    assert fleet.read_at == [60.0, 90.0] and len(reads) == 2
    for argv in reads:
        assert argv[0] == _config(tmp_path).provision_script
        assert argv[3:] == [
            "--profile",
            sb.DEFAULT_BATCH_PROFILE,
            "--region",
            "us-east-1",
        ]
        assert "--apply" not in argv and "--job" not in argv
    # Nothing was uploaded again: the only other calls are the same launch.
    paid = [argv for argv in fleet.calls if argv[1:3] == ["launch", "--job"]]
    assert len(paid) == 4 and all(argv == paid[0] for argv in paid)
    assert paid[0][3] == "job-1"


@pytest.mark.parametrize("answer", sorted(UNREADABLE), ids=str)
def test_a_status_that_cannot_be_read_leaves_the_schedule(tmp_path, answer):
    clock = _FakeClock()
    fleet = _Fleet(clock, refused=10, status=[UNREADABLE[answer]])
    error = _exhausted(tmp_path, fleet, clock, 100.0)

    assert fleet.launched_at == [0.0, 30.0, 90.0, 100.0]
    assert clock.sleeps == [30.0, 30.0, POLL, POLL, 10.0]
    assert fleet.read_at == [60.0, 75.0]
    assert error.code == "batch_no_capacity" and _VCPU_REFUSAL in str(error)
    assert "exhausted after 4 launch attempt(s)" in str(error)


def test_a_budget_of_zero_is_one_try_and_no_read(tmp_path):
    clock = _FakeClock()
    fleet = _Fleet(clock, refused=1, status=[HOLD])
    error = _exhausted(tmp_path, fleet, clock, 0.0)

    assert fleet.launched_at == [0.0] and fleet.read_at == []
    assert clock.sleeps == []
    assert refusal_fields(error)["limit"] == "shared_vcpu_budget"


def test_the_wait_ends_within_the_budget_however_often_the_room_fits(tmp_path):
    clock = _FakeClock()
    fleet = _Fleet(clock, refused=10, status=[HOLD])
    error = _exhausted(tmp_path, fleet, clock, 100.0)

    # Each backoff longer than the floor was cut short at the floor; the
    # last, shorter than it, was slept whole to the budget's end.
    assert fleet.launched_at == [0.0, 30.0, 60.0, 90.0, 100.0]
    assert fleet.read_at == [60.0, 90.0]
    assert sum(clock.sleeps) == 100.0 and max(fleet.launched_at) == 100.0
    assert error.code == "batch_no_capacity" and _VCPU_REFUSAL in str(error)
    assert "capacity wait budget of 100s exhausted after 5 launch attempt(s)" in str(
        error
    )


@pytest.mark.parametrize(
    ("budget", "launched_at", "read_timeout"),
    [
        (65.0, [0.0, 30.0, 65.0], 5.0),
        (100.0, [0.0, 30.0, 90.0, 100.0], 30.0),
    ],
    ids=["budget-end", "backoff-end"],
)
def test_a_slow_read_is_cut_off_at_the_scheduled_retry(
    tmp_path, budget, launched_at, read_timeout
):
    clock = _FakeClock()
    # The status command would take far longer than what is left.
    fleet = _Fleet(clock, refused=10, status=[HOLD], read_takes=500.0)
    error = _exhausted(tmp_path, fleet, clock, budget)

    # The launches of the timer alone, and the budget is not overrun.
    assert fleet.launched_at == launched_at
    assert fleet.timeouts == [read_timeout]
    assert clock.now == budget
    assert f"exhausted after {len(launched_at)} launch attempt(s)" in str(error)


def test_a_read_is_given_no_longer_than_the_command_s_own_timeout(tmp_path):
    clock = _FakeClock()
    fleet = _Fleet(clock, refused=4, status=[0])
    _launch(tmp_path, fleet, clock, 600.0)

    # The backoffs longer than the floor end at 90, 210 and 450 s: each read
    # gets what is left of its own, and never more than the 90 s every status
    # read is allowed.
    ends = (90.0, 210.0, 450.0)
    assert fleet.timeouts == [
        min(90.0, next(end for end in ends if end > at) - at) for at in fleet.read_at
    ]
    assert fleet.timeouts[0] == 30.0 and max(fleet.timeouts) == 90.0


def test_the_time_reads_take_is_no_part_of_the_wait_reported(tmp_path):
    clock = _FakeClock()
    fleet = _Fleet(clock, refused=2, status=[HOLD], read_takes=7.0)
    observed = _launch(tmp_path, fleet, clock, 600.0)

    assert fleet.launched_at == [0.0, 30.0, 67.0]
    assert observed == CapacityWaitObserved(waited_s=60.0, attempts=2, allocated=True)


def test_the_time_reads_take_is_part_of_the_backoff(tmp_path):
    clock = _FakeClock()
    fleet = _Fleet(clock, refused=2, status=[0], read_takes=5.0)
    observed = _launch(tmp_path, fleet, clock, 600.0)

    # The third launch is on schedule; 10 of the 90 s went in two reads.
    assert fleet.launched_at == [0.0, 30.0, 90.0]
    assert clock.sleeps == [30.0, FLOOR, POLL, 5.0]
    assert observed == CapacityWaitObserved(waited_s=80.0, attempts=2, allocated=True)


@pytest.mark.parametrize(
    ("headroom", "read_takes"),
    [(HOLD, 0.0), (0, 30.0)],
    ids=["fits", "late-and-does-not"],
)
def test_an_interrupt_during_a_read_leaves_the_job_unlaunched(
    tmp_path, headroom, read_takes
):
    clock, abort = _FakeClock(), threading.Event()
    fleet = _Fleet(clock, refused=2, status=[headroom], read_takes=read_takes)

    def run(argv, timeout_s):
        if argv[1:3] == ["status", "--json"]:
            abort.set()
        return fleet(argv, timeout_s)

    with pytest.raises(sb.BatchClientInterrupted):
        sb.launch_job(
            _config(tmp_path, capacity_wait_s=600.0, image_profile="sim"),
            "job-1",
            runner=run,
            sleep=clock.sleep,
            monotonic=clock.monotonic,
            jitter=lambda: 1.0,
            abort=partial(sb._client_interrupted, abort),
        )

    assert fleet.launched_at == [0.0, 30.0] and fleet.reads == 1


def test_a_fitting_headroom_with_persistent_refusals_is_no_tight_loop(tmp_path):
    clock = _FakeClock()
    fleet = _Fleet(clock, refused=100, status=[HOLD])
    error = _exhausted(tmp_path, fleet, clock, 600.0)

    # A launch a reading brought forward never came sooner than the floor
    # after the one before it, and no two reads are closer than POLL.
    assert min(b - a for a, b in pairwise(fleet.launched_at)) >= FLOOR
    assert len(fleet.launched_at) == 21
    assert fleet.read_at == [60.0 + FLOOR * i for i in range(18)]
    assert sum(clock.sleeps) == 600.0
    assert "exhausted after 21 launch attempt(s)" in str(error)


@pytest.mark.parametrize("refusal", OTHER_REFUSALS.values(), ids=sorted(OTHER_REFUSALS))
def test_other_refusals_wait_on_the_timer_alone(tmp_path, refusal):
    clock = _FakeClock()
    fleet = _Fleet(clock, refused=10, status=[HOLD], refusal=refusal)
    error = _exhausted(tmp_path, fleet, clock, 600.0)

    assert fleet.read_at == []
    assert fleet.launched_at == [0.0, 30.0, 90.0, 210.0, 450.0, 600.0]
    assert clock.sleeps == [30.0, 60.0, 120.0, 240.0, 150.0]
    assert "exhausted after 6 launch attempt(s)" in str(error)


def test_a_shared_budget_refusal_without_figures_waits_on_the_timer(tmp_path):
    clock = _FakeClock()
    fleet = _Fleet(
        clock, refused=3, status=[HOLD], refusal="error: exceeds BATCH_MAX_VCPU=224"
    )
    observed = _launch(tmp_path, fleet, clock, 600.0)

    assert fleet.read_at == []
    assert fleet.launched_at == [0.0, 30.0, 90.0, 210.0]
    assert observed == CapacityWaitObserved(waited_s=210.0, attempts=3, allocated=True)


@pytest.mark.parametrize("delay", [FLOOR, FLOOR - 1, 0.0])
def test_a_backoff_no_longer_than_the_floor_is_slept_whole(tmp_path, delay):
    clock = _FakeClock()
    fleet = _Fleet(refused=10, status=[HOLD])
    wait = HeadroomWait(
        _config(tmp_path, image_profile="sim"),
        fleet,
        clock.sleep,
        clock.monotonic,
        readings=HeadroomReadings(),
    )

    wait.backoff(_refused(), delay)

    assert clock.sleeps == [delay] and fleet.calls == []


def test_the_floor_is_the_schedule_s_first_backoff():
    # The first backoff is never longer than the floor, so it is never cut.
    assert sb._capacity_backoff_s(0, lambda: 1.0) == FLOOR > POLL
    assert sb._capacity_backoff_s(1, lambda: 1.0) > FLOOR


def test_the_process_shares_one_set_of_readings(tmp_path):
    wait = HeadroomWait(_config(tmp_path), _FakeRunner(), lambda s: None, lambda: 0.0)
    assert wait._readings is sim_batch_headroom._readings
