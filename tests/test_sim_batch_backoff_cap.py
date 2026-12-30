"""A lower ceiling on the capacity-wait backoff (``request.batch.
capacity_backoff_cap_s``, issue #11352).

:func:`klayout_tools.sim_batch.launch_job` retries a refused launch on a
timer that doubles from 30 s to 10 min. A job asleep in a 600 s backoff asks
the fleet seldom; a submission that started later asks sooner and can be
launched first. The headroom watch (issue #11399) ends a backoff early once a
status reading reports room, but a fleet that reports no headroom, a status
command that fails, or a refusal worded without its figures leaves the wait on
the timer. So a request may cap the backoff at less than 10 min while keeping
its own ``capacity_wait_s`` budget: the wait lasts as long, and asks more
often.

The reproduction is the issue's: a 1800 s wait, a provisioner that refuses
every launch but during an opening from t=1300 to t=1361, jitter pinned at
0.8. Fakes come from ``test_sim_batch``.
"""

from __future__ import annotations

import pytest

from helpers.subprocess_fakes import fake_completed
from klayout_tools import sim
from klayout_tools import sim_batch as sb
from klayout_tools.sim_batch_capacity import (
    _capacity_backoff_s,
    resolve_capacity_backoff_cap_s,
)
from klayout_tools.sim_batch_contract import (
    _CAPACITY_BACKOFF_BASE_S,
    _CAPACITY_BACKOFF_CAP_S,
)
from klayout_tools.sim_batch_knobs import CAPACITY_WAIT_ENV
from test_sim_batch import (
    _CAP_REFUSAL,
    _CAPACITY_REFUSAL,
    _VCPU_REFUSAL,
    FAKE_BUCKET,
    _batch_request,
    _config,
    _FakeClock,
    _FakeRunner,
    _provision_script,
    _SbTime,
    _sim_report,
    _status,
    _write_body,
    _write_request,
)
from test_sim_batch_headroom import HOLD
from test_sim_batch_headroom import _status as _inventory
from test_sim_batch_launch_retry import _RESERVATION_REFUSAL

BUDGET = 1800.0
OPENING = (1300.0, 1361.0)
CAP = 60.0
_LAUNCHED = "launched 1 instance(s) for job {job}\n"

#: Refusals as the provisioner prints them, with the ``error.code`` each
#: leaves and its ``error.limit``: the issue's exit-75 refusal, the shared
#: vCPU budget (whose headroom watch is on in ``_Fleet`` and reads nothing
#: useful here), and the Spot and instance-cap limits.
REFUSALS = {
    "unidentified": ((75, "error: try again later"), "batch_no_capacity"),
    "shared_vcpu_budget": ((1, _VCPU_REFUSAL), "batch_no_capacity"),
    "spot_pools": ((1, _CAPACITY_REFUSAL), "batch_no_capacity"),
    "instance_cap": ((1, _CAP_REFUSAL), "batch_concurrency_cap"),
}

#: The default schedule's launch times under the issue's reproduction.
DEFAULT_ATTEMPTS = [0.0, 27.0, 81.0, 189.0, 405.0, 837.0, 1377.0, 1800.0]
#: Under a 60 s cap: 27 s, then 54 s at a time, so the opening is asked at 1323 s.
CAPPED_ATTEMPTS = [0.0] + [27.0 + 54.0 * k for k in range(25)]


class _Fleet(_FakeRunner):
    """Answers ``launch --apply`` and ``status --json``, and records both.

    A paid launch at a clock reading inside ``opening`` launches; every other
    returns ``refusal`` (``(exit status, stderr)``). ``opening=None`` never
    launches. Each status read takes the next of ``status``, the last
    repeating; with none, the command fails (the fleet's headroom unreadable).
    The rest serves a finished job, so ``run_sim`` collects it.
    """

    def __init__(self, clock, refusal, *, opening=OPENING, status=()):
        super().__init__()
        self.clock = clock
        self.refusal = refusal
        self.opening = opening
        self.status = list(status)
        self.launched_at: list[float] = []
        self.read_at: list[float] = []
        self.default = fake_completed(_status("done"))
        self.outputs = {"report.json": _sim_report()}

    def __call__(self, argv, timeout_s):
        if argv[1:3] == ["launch", "--job"]:
            self.calls.append(list(argv))
            self.launched_at.append(self.clock.now)
            job = argv[3]
            if (
                self.opening is not None
                and self.opening[0] <= self.clock.now <= (self.opening[1])
            ):
                return fake_completed(_LAUNCHED.format(job=job))
            return fake_completed(returncode=self.refusal[0], stderr=self.refusal[1])
        if argv[1:3] == ["status", "--json"]:
            self.calls.append(list(argv))
            self.read_at.append(self.clock.now)
            if not self.status:
                return fake_completed(returncode=1, stderr="error: status: failed")
            return fake_completed(
                self.status[min(len(self.read_at), len(self.status)) - 1]
            )
        return super().__call__(argv, timeout_s)

    def launches(self) -> list[list[str]]:
        return self.argvs_matching("launch", "--job")


def _launch(tmp_path, fleet, clock, *, cap=None, budget=BUDGET, shared=False):
    """``launch_job`` on the fake clock at the issue's jitter; ``shared``
    resolves an image profile, which lets a refusal's ``limit`` be read."""
    profile = {"image_profile": "sim"} if shared else {}
    return sb.launch_job(
        _config(
            tmp_path,
            capacity_wait_s=budget,
            capacity_backoff_cap_s=cap,
            **profile,
        ),
        "job-1",
        runner=fleet,
        sleep=clock.sleep,
        monotonic=clock.monotonic,
        jitter=lambda: 0.8,
    )


def _exhausted(tmp_path, fleet, clock, **kwargs) -> sb.BatchError:
    with pytest.raises(sb.BatchError) as excinfo:
        _launch(tmp_path, fleet, clock, **kwargs)
    return excinfo.value


# --------------------------------------------------------------------------- #
# The setting
# --------------------------------------------------------------------------- #


def test_positional_capacity_retries_preserves_the_first_backoff():
    config = sb.BatchConfig(
        "fake-provision",
        "bucket",
        "jobs",
        "profile",
        None,
        5.0,
        300.0,
        "aws",
        60.0,
        sb.CapacityWait(60.0, "request"),
        0,
    )
    clock = _FakeClock()
    fleet = _FakeRunner()
    fleet.queue("launch", fake_completed(returncode=1, stderr=_CAPACITY_REFUSAL))
    fleet.queue("launch", fake_completed(_LAUNCHED.format(job="job-1")))
    sb.launch_job(
        config,
        "job-1",
        runner=fleet,
        sleep=clock.sleep,
        monotonic=clock.monotonic,
        jitter=lambda: 0.8,
    )
    assert len(fleet.argvs_matching("launch")) == 2
    assert clock.sleeps == [27.0]
    assert config.capacity_retries == 0
    assert config.capacity_backoff_cap_s is None


def test_the_cap_lowers_the_schedule_s_ceiling_and_nothing_else():
    def high() -> float:
        return 1.0

    assert _capacity_backoff_s(5, high) == _CAPACITY_BACKOFF_CAP_S
    assert _capacity_backoff_s(5, high, CAP) == CAP
    assert _capacity_backoff_s(40, high, CAP) == CAP
    # The first re-launch is the base's whatever the cap says, and the cap
    # never goes below it: at the floor every re-launch is the first's length.
    assert _capacity_backoff_s(0, high, CAP) == _CAPACITY_BACKOFF_BASE_S
    assert _capacity_backoff_s(40, high, _CAPACITY_BACKOFF_BASE_S) == (
        _CAPACITY_BACKOFF_BASE_S
    )
    assert _capacity_backoff_s(3, high, _CAPACITY_BACKOFF_BASE_S) == (
        _capacity_backoff_s(0, high)
    )
    # Jitter is unchanged: half to all of the nominal.
    assert _capacity_backoff_s(40, lambda: 0.0, CAP) == CAP / 2


def test_the_cap_is_opt_in_and_stays_within_the_schedule_s_range():
    assert resolve_capacity_backoff_cap_s({}) is None
    assert resolve_capacity_backoff_cap_s({"capacity_backoff_cap_s": None}) is None
    for value in (30, 60, 45.5, 600):
        assert (
            resolve_capacity_backoff_cap_s({"capacity_backoff_cap_s": value}) == value
        )


@pytest.mark.parametrize(
    "bad", [0, 29, 29.9, 601, -60, "60", True, float("inf"), float("nan"), [60]]
)
def test_an_out_of_range_cap_is_refused_by_name(bad):
    with pytest.raises(
        sim.SimError,
        match=r"capacity_backoff_cap_s must be a number of seconds between 30 and 600",
    ) as excinfo:
        resolve_capacity_backoff_cap_s({"capacity_backoff_cap_s": bad})
    assert repr(bad) in str(excinfo.value)


def test_resolve_batch_config_carries_the_cap(tmp_path):
    base = {
        "provision_script_path": str(_provision_script(tmp_path)),
        "bucket": FAKE_BUCKET,
    }

    default = sb.resolve_batch_config(
        {"batch": dict(base)}, corner_count=1, timeout_s=30.0
    )
    assert default.capacity_backoff_cap_s is None

    config = sb.resolve_batch_config(
        {"batch": {**base, "capacity_backoff_cap_s": 60}},
        corner_count=1,
        timeout_s=30.0,
    )
    assert config.capacity_backoff_cap_s == 60.0
    # The wait budget is a separate setting, untouched by the cap.
    assert config.capacity_wait_s == 0.0


@pytest.mark.parametrize("bad", [0, 601, "60", True, float("inf")])
def test_an_invalid_cap_fails_before_any_s3_write(tmp_path, monkeypatch, bad):
    runner = _FakeRunner()
    monkeypatch.setattr(sb, "_run_subprocess", runner)
    request = _batch_request(tmp_path)
    request["batch"]["capacity_backoff_cap_s"] = bad
    _write_body(tmp_path)

    with pytest.raises(sim.SimError, match="capacity_backoff_cap_s") as excinfo:
        sim.run_sim(str(_write_request(tmp_path, request)))
    assert excinfo.value.code is None
    assert runner.calls == []  # not one byte uploaded, nothing launched


# --------------------------------------------------------------------------- #
# The issue's reproduction: one job, one opening
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("refusal", sorted(REFUSALS), ids=str)
def test_the_default_schedule_sleeps_through_the_opening(tmp_path, refusal):
    stderr, code = REFUSALS[refusal]
    clock = _FakeClock()
    fleet = _Fleet(clock, stderr, status=[_inventory(headroom=0)])
    shared = refusal == "shared_vcpu_budget"

    error = _exhausted(tmp_path, fleet, clock, shared=shared)

    assert fleet.launched_at == DEFAULT_ATTEMPTS
    assert not [at for at in fleet.launched_at if OPENING[0] <= at <= OPENING[1]]
    assert error.code == code and stderr[1] in str(error)
    assert f"exhausted after {len(DEFAULT_ATTEMPTS)} launch attempt(s)" in str(error)
    assert sum(clock.sleeps) == BUDGET


@pytest.mark.parametrize("refusal", sorted(REFUSALS), ids=str)
def test_a_sixty_second_cap_asks_during_the_opening_and_is_admitted(tmp_path, refusal):
    stderr, _ = REFUSALS[refusal]
    clock = _FakeClock()
    fleet = _Fleet(clock, stderr, status=[_inventory(headroom=0)])
    shared = refusal == "shared_vcpu_budget"

    observed = _launch(tmp_path, fleet, clock, cap=CAP, shared=shared)

    # 27 s, then 54 s at a time: the opening is asked at 1323 s and admitted.
    assert fleet.launched_at == CAPPED_ATTEMPTS
    assert fleet.launched_at[-1] == 1323.0 and OPENING[0] <= 1323.0 <= OPENING[1]
    assert observed.waited_s == 1323.0
    assert observed.attempts == len(CAPPED_ATTEMPTS) - 1
    assert observed.allocated
    assert sum(clock.sleeps) == 1323.0
    # Every retry is the same launch of the same job, and nothing else was
    # asked of the fleet but a status read (which takes no reservation).
    assert all(argv == fleet.launches()[0] for argv in fleet.launches())
    assert fleet.launches()[0][3] == "job-1"
    other = [argv for argv in fleet.calls if argv[1:3] != ["status", "--json"]]
    assert other == fleet.launches()


def test_the_cap_shortens_no_wait_itself(tmp_path):
    stderr, code = REFUSALS["unidentified"]
    clock = _FakeClock()
    fleet = _Fleet(clock, stderr, opening=None)

    error = _exhausted(tmp_path, fleet, clock, cap=CAP)

    # The same 1800 s, asked 33 times instead of 7: the last sleep is clipped.
    assert fleet.launched_at == [0.0] + [27.0 + 54.0 * k for k in range(33)] + [BUDGET]
    assert clock.sleeps[-1] == 45.0 and sum(clock.sleeps) == BUDGET
    assert error.code == code
    assert "exhausted after 35 launch attempt(s)" in str(error)


def test_a_budget_of_zero_is_still_one_attempt(tmp_path):
    stderr, code = REFUSALS["unidentified"]
    clock = _FakeClock()
    fleet = _Fleet(clock, stderr, opening=None)

    error = _exhausted(tmp_path, fleet, clock, cap=CAP, budget=0.0)

    assert fleet.launched_at == [0.0] and clock.sleeps == []
    assert error.code == code and stderr[1] in str(error)


def test_an_exhausted_wait_reports_the_refusal_and_clips_its_sleeps(tmp_path):
    clock = _FakeClock()
    fleet = _Fleet(clock, REFUSALS["spot_pools"][0], opening=None)

    error = _exhausted(tmp_path, fleet, clock, cap=CAP, budget=100.0)

    # 27 and 54, then the 19 s left: never past the budget.
    assert clock.sleeps == [27.0, 54.0, 19.0] and sum(clock.sleeps) == 100.0
    assert fleet.launched_at == [0.0, 27.0, 81.0, 100.0]
    assert error.code == "batch_no_capacity" and _CAPACITY_REFUSAL in str(error)
    assert "exhausted after 4 launch attempt(s)" in str(error)


def test_an_unrelated_launch_failure_still_exits_at_once(tmp_path):
    clock = _FakeClock()
    fleet = _Fleet(clock, (1, "error: only 2 instance type(s) configured, floor is 3"))

    error = _exhausted(tmp_path, fleet, clock, cap=CAP)

    assert error.code is None and "floor is 3" in str(error)
    assert fleet.launched_at == [0.0] and clock.sleeps == []


def test_an_unconfirmed_reservation_keeps_its_three_relaunches(tmp_path):
    clock = _FakeClock()
    fleet = _Fleet(clock, (1, _RESERVATION_REFUSAL), opening=None)

    error = _exhausted(tmp_path, fleet, clock, cap=_CAPACITY_BACKOFF_BASE_S)

    assert error.code == "batch_reservation_unconfirmed"
    assert _RESERVATION_REFUSAL in str(error)
    assert "retry limit of 3 reached after 4 launch attempt(s)" in str(error)
    # The cap shortened each sleep to the first retry's 27 s; the bound held.
    assert fleet.launched_at == [0.0, 27.0, 54.0, 81.0]
    assert clock.sleeps == [27.0, 27.0, 27.0]


def test_a_fitting_headroom_reading_still_ends_a_capped_backoff_early(tmp_path):
    stderr, _ = REFUSALS["shared_vcpu_budget"]
    clock = _FakeClock()
    # No room at the first reading, room at the second; the opening lies
    # before the 81 s the capped timer alone would next ask at.
    fleet = _Fleet(
        clock,
        stderr,
        opening=(70.0, 80.0),
        status=[_inventory(headroom=HOLD - 1), _inventory(headroom=HOLD)],
    )

    observed = _launch(tmp_path, fleet, clock, cap=CAP, shared=True)

    assert fleet.launched_at == [0.0, 27.0, 72.0]
    assert fleet.read_at == [57.0, 72.0]
    assert observed.waited_s == 72.0
    assert observed.attempts == 2
    assert observed.allocated


# --------------------------------------------------------------------------- #
# The public invocation: ``klt sim --backend batch --wait-for-capacity 1800``
# --------------------------------------------------------------------------- #


def _run_single(tmp_path, monkeypatch, fleet, clock, *, cap=None, flag=BUDGET):
    """One one-corner batch job through ``sim.run_sim``, the budget from
    ``--wait-for-capacity`` and the cap from the request; returns the report."""
    monkeypatch.setattr(sb, "_run_subprocess", fleet)
    monkeypatch.setattr(sb, "time", _SbTime(clock))
    monkeypatch.setattr(sb.random, "random", lambda: 0.8)
    monkeypatch.delenv(sb.MAX_JOB_SECONDS_ENV, raising=False)
    monkeypatch.delenv(CAPACITY_WAIT_ENV, raising=False)
    request = _batch_request(tmp_path)
    if cap is not None:
        request["batch"]["capacity_backoff_cap_s"] = cap
    _write_body(tmp_path)
    return sim.run_sim(str(_write_request(tmp_path, request)), capacity_wait_s=flag)


def test_klt_sim_applies_the_cap_beside_the_flag_s_own_budget(tmp_path, monkeypatch):
    clock = _FakeClock()
    fleet = _Fleet(clock, REFUSALS["unidentified"][0])

    report = _run_single(tmp_path, monkeypatch, fleet, clock, cap=60)

    assert [corner["corner_id"] for corner in report["corners"]] == ["tt_1.800_27"]
    assert fleet.launched_at == CAPPED_ATTEMPTS
    launches = fleet.launches()
    # The same job id each time, with the contract uploaded once.
    assert {argv[3] for argv in launches} == {report["environment"]["remote"]["job_id"]}
    assert len(fleet.argvs_matching("job.json")) == 1
    assert report["environment"]["remote"]["capacity_wait"] == {
        "requested_s": BUDGET,
        "source": "flag",
        "waited_s": 1323.0,
        "attempts": 25,
    }


def test_klt_sim_without_the_cap_keeps_the_default_schedule(tmp_path, monkeypatch):
    clock = _FakeClock()
    fleet = _Fleet(clock, REFUSALS["unidentified"][0])

    with pytest.raises(sim.SimError) as excinfo:
        _run_single(tmp_path, monkeypatch, fleet, clock)

    assert excinfo.value.code == "batch_no_capacity"
    # The last attempt is sent 30 s before the deadline, to answer (#12243).
    assert fleet.launched_at == [*DEFAULT_ATTEMPTS[:-1], DEFAULT_ATTEMPTS[-1] - 30.0]


def test_overnight_wait_at_minimum_cap_reaches_its_deadline(tmp_path, monkeypatch):
    clock = _FakeClock()
    fleet = _Fleet(clock, REFUSALS["shared_vcpu_budget"][0], opening=None)
    budget = 8 * 3600

    with pytest.raises(sim.SimError) as excinfo:
        _run_single(tmp_path, monkeypatch, fleet, clock, cap=30, flag=budget)

    assert excinfo.value.code == "batch_no_capacity"
    assert len(fleet.launched_at) > 1024
    assert fleet.launched_at[-1] == sum(clock.sleeps) == budget - 30  # #12243
