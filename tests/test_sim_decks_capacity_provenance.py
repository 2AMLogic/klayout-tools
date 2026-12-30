"""``environment.remote.capacity_wait`` on a ``mode: "decks"`` batch report
(issue #9944): the capacity-wait budget a deck-list launch was given, where
it came from and what the waiting cost -- the object a corner-sweep report
carries (#9729), on the report of the one job, one per ``shards[]`` entry of
a split run, and none for a job this client only collected.

Fakes come from ``test_sim_decks_batch_split`` (the fleet that executes the
worker locally), ``test_sim_batch`` (the runner) and
``test_sim_batch_capacity_provenance`` (the clock). :func:`_fleet` keeps the
real ``launch_job``, so a refused launch is waited out and counted exactly as
a corner job's is.
"""

from __future__ import annotations

import json
import threading

import pytest

from helpers.batch_memory_fakes import deck_fleet_read
from helpers.subprocess_fakes import fake_completed
from klayout_tools import sim_batch as sb
from klayout_tools.sim_batch_knobs import CAPACITY_WAIT_ENV
from test_sim_batch import _FakeClock, _FakeRunner
from test_sim_batch_capacity_provenance import _on_clock, _wait
from test_sim_batch_capacity_retry import _NO_CAPACITY
from test_sim_decks import install_fake_batch
from test_sim_decks_batch_split import _MultiFleet
from test_sim_decks_batch_split import _request as _deck_request
from test_sim_decks_batch_split import _run as _run_decks

#: The real launch, bound before any test swaps ``sb.launch_job`` for a fake.
_LAUNCH_JOB = sb.launch_job

_ONE_REFUSAL = {"waited_s": 30.0, "attempts": 1}

_SPLITS = {"count": 2, "max_units_per_job": 1}


class _RefusingRunner(_FakeRunner):
    """Answers the provisioner's launch commands, refusing the first
    ``refusals`` launches of every job for capacity, then succeeding."""

    def __init__(self, refusals: int) -> None:
        super().__init__()
        self.refusals = refusals
        self.refused: dict[str, int] = {}

    def __call__(self, argv, timeout_s):
        if "--apply" in argv:
            job = argv[argv.index("--job") + 1]
            seen = self.refused.get(job, 0)
            self.refused[job] = seen + 1
            if seen < self.refusals:
                self.calls.append(list(argv))
                return fake_completed(returncode=1, stderr=_NO_CAPACITY)
        return super().__call__(argv, timeout_s)


class _WaitingFleet(_MultiFleet):
    """``_MultiFleet`` under the real ``launch_job``: every provisioner
    launch command goes to ``runner`` and the fleet's other reads to the
    deck fakes."""

    def __init__(self, refusals: int = 0, status: dict | None = None) -> None:
        super().__init__(status)
        self.runner = _RefusingRunner(refusals)

    def read(self, argv, timeout_s):
        if "launch" in argv:
            return self.runner(argv, timeout_s)
        return deck_fleet_read(argv, self.specs)


class _SideBySideClock(_FakeClock):
    """A ``_FakeClock`` for ``shards`` threads that back off side by side
    (issue #12182). ``now`` is each thread's own, so a shard measures its own
    wait and no other's, as on a real clock; ``sleeps`` stays shared. Each
    sleep is held on both sides until all ``shards`` are in it, so the backoffs
    overlap on every run."""

    def __init__(self, shards: int = 1) -> None:
        self._local = threading.local()
        self._all_shards = threading.Barrier(shards)
        super().__init__()

    @property
    def now(self) -> float:
        return getattr(self._local, "now", 0.0)

    @now.setter
    def now(self, value: float) -> None:
        self._local.now = value

    def sleep(self, seconds: float) -> None:
        self._all_shards.wait(timeout=10)
        super().sleep(seconds)
        self._all_shards.wait(timeout=10)


def _fleet(
    monkeypatch, *, refusals: int = 0, status: dict | None = None, shards: int = 1
):
    """A deck fleet that launches for real, on a fake clock. ``shards`` is how
    many shards must be backing off at once."""
    clock = _SideBySideClock(shards)
    fleet = _WaitingFleet(refusals, status)
    install_fake_batch(monkeypatch, fleet)
    monkeypatch.setattr(sb, "job_exists", lambda config, job_id, *, runner=None: True)
    monkeypatch.setattr(sb, "launch_job", _LAUNCH_JOB)
    monkeypatch.setattr(sb, "_run_subprocess", fleet.read)
    _on_clock(monkeypatch, clock)
    return fleet, clock


def _submit(
    tmp_path, monkeypatch, *, wait_s=None, flag=None, env=None, **request_kwargs
):
    """``klt sim`` on a deck list: ``wait_s`` is ``batch.capacity_wait_s``,
    ``flag`` ``--wait-for-capacity`` and ``env`` ``$KLT_BATCH_CAPACITY_WAIT_S``
    (set after the clock cleared it). Other keywords shape the request."""
    if env is not None:
        monkeypatch.setenv(CAPACITY_WAIT_ENV, env)
    request = _deck_request(tmp_path, **request_kwargs)
    if wait_s is not None:
        request["batch"]["capacity_wait_s"] = wait_s
    return _run_decks(tmp_path, request, capacity_wait_s=flag)


# --------------------------------------------------------------------------- #
# One job: the report's ``environment.remote.capacity_wait``
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    ("wait_s", "flag", "env", "expected"),
    [
        (None, None, None, _wait()),
        (600, None, None, _wait(requested_s=600.0, source="request")),
        (0, None, None, _wait(source="request")),
        (300, 600, None, _wait(requested_s=600.0, source="flag")),
        (600, 0, None, _wait(source="flag")),
        (None, 45.5, None, _wait(requested_s=45.5, source="flag")),
        (None, None, "600", _wait(requested_s=600.0, source="env")),
        (None, None, "0", _wait(source="env")),
        (600, None, "45", _wait(requested_s=600.0, source="request")),
        (0, None, "600", _wait(source="request")),
        (300, 600, "45", _wait(requested_s=600.0, source="flag")),
        (600, 0, "600", _wait(source="flag")),
        (None, 45.5, "600", _wait(requested_s=45.5, source="flag")),
    ],
    ids=[
        "omitted",
        "request",
        "explicit-zero-request",
        "flag-over-request",
        "zero-flag-over-request",
        "flag-alone",
        "env-alone",
        "explicit-zero-env",
        "request-over-env",
        "zero-request-over-env",
        "flag-over-request-and-env",
        "zero-flag-over-env",
        "flag-alone-over-env",
    ],
)
def test_the_report_names_the_budget_and_where_it_came_from(
    tmp_path, monkeypatch, wait_s, flag, env, expected
):
    _fleet(monkeypatch)

    report = _submit(tmp_path, monkeypatch, wait_s=wait_s, flag=flag, env=env)

    assert report["status"] == "pass"
    # Compared as the serialized report carries it, in a corner report's shape.
    remote = json.loads(json.dumps(report))["environment"]["remote"]
    assert remote["capacity_wait"] == expected


def test_a_refused_launch_is_waited_out_and_its_backoff_reported(tmp_path, monkeypatch):
    fleet, clock = _fleet(monkeypatch, refusals=1)

    report = _submit(tmp_path, monkeypatch, flag=3600)

    assert len(fleet.runner.argvs_matching("launch", "--apply")) == 2
    assert clock.sleeps == [30.0]
    assert report["environment"]["remote"]["capacity_wait"] == _wait(
        requested_s=3600.0, source="flag", **_ONE_REFUSAL
    )


def test_a_failed_job_still_reports_the_capacity_wait_of_its_launch(
    tmp_path, monkeypatch
):
    _fleet(monkeypatch, refusals=1, status={"state": "failed", "exit_code": "1"})

    report = _submit(tmp_path, monkeypatch, wait_s=600)

    remote = report["environment"]["remote"]
    assert remote["state"] == "failed"
    assert remote["capacity_wait"] == _wait(
        requested_s=600.0, source="request", **_ONE_REFUSAL
    )


def test_a_poll_timeout_still_reports_the_capacity_wait_of_its_launch(
    tmp_path, monkeypatch
):
    def timed_out(config, job_id, **kwargs):
        raise sb.BatchPollTimeout(
            "job did not reach a terminal state", last_state="running"
        )

    _fleet(monkeypatch, refusals=1)
    monkeypatch.setattr(sb, "poll_status", timed_out)

    report = _submit(tmp_path, monkeypatch, wait_s=600)

    remote = report["environment"]["remote"]
    assert report["status"] == "error"
    assert remote["state"] == "running"
    assert remote["capacity_wait"] == _wait(
        requested_s=600.0, source="request", **_ONE_REFUSAL
    )


# --------------------------------------------------------------------------- #
# Split: one object per launched shard
# --------------------------------------------------------------------------- #


def test_each_launched_shard_of_a_split_reports_its_own_wait(tmp_path, monkeypatch):
    # Every shard in flight at once, each refused once: each reports the
    # same budget and its own wait, as a corner report's fleet[] entries do.
    fleet, _ = _fleet(monkeypatch, refusals=1, shards=3)

    report = _submit(tmp_path, monkeypatch, flag=600, count=3, max_units_per_job=1)

    assert len(fleet.specs) == 3
    remote = report["environment"]["remote"]
    assert [shard["state"] for shard in remote["shards"]] == ["collected"] * 3
    assert [shard["capacity_wait"] for shard in remote["shards"]] == [
        _wait(requested_s=600.0, source="flag", **_ONE_REFUSAL)
    ] * 3
    assert "capacity_wait" not in remote


def test_a_shard_that_never_launched_reports_no_wait(tmp_path, monkeypatch):
    # --wait-for-capacity 10: one 10 s backoff, then the budget is spent on
    # the second refusal, so neither shard ever launches.
    _fleet(monkeypatch, refusals=2)

    report = _submit(tmp_path, monkeypatch, flag=10, capacity_retries=0, **_SPLITS)

    remote = report["environment"]["remote"]
    assert [shard["state"] for shard in remote["shards"]] == ["failed", "failed"]
    assert all("capacity_wait" not in shard for shard in remote["shards"])
    assert "capacity_wait" not in remote


def test_an_attached_one_job_report_carries_no_capacity_wait(tmp_path, monkeypatch):
    fleet, _ = _fleet(monkeypatch, refusals=1)
    original = _submit(tmp_path, monkeypatch, flag=600)
    assert original["environment"]["remote"]["capacity_wait"] == _wait(
        requested_s=600.0, source="flag", **_ONE_REFUSAL
    )
    fleet.runner.calls.clear()

    attached = _run_decks(
        tmp_path, _deck_request(tmp_path), attach_job_id=next(iter(fleet.specs))
    )

    assert attached["status"] == "pass"
    assert not fleet.runner.argvs_matching("launch")
    assert "capacity_wait" not in attached["environment"]["remote"]


def test_an_attached_split_report_recovers_each_shards_recorded_wait(
    tmp_path, monkeypatch
):
    """Issue #10200: the launching client's wait is recorded in the map per
    shard, so a fresh ``--attach`` of that map reports each shard's own --
    nothing is launched again, and the run-level ``remote`` carries none."""
    fleet, _ = _fleet(monkeypatch, refusals=1, shards=2)
    original = _submit(tmp_path, monkeypatch, flag=600, **_SPLITS)
    remote = original["environment"]["remote"]
    assert [entry["capacity_wait"] for entry in remote["shards"]] == [
        _wait(requested_s=600.0, source="flag", **_ONE_REFUSAL)
    ] * 2
    fleet.runner.calls.clear()

    attached = _run_decks(
        tmp_path,
        _deck_request(tmp_path, **_SPLITS),
        attach_job_id=str(tmp_path / "out" / sb.BATCH_SHARDS_FILENAME),
    )

    assert attached["status"] == "pass"
    assert not fleet.runner.argvs_matching("launch")
    remote = attached["environment"]["remote"]
    assert "capacity_wait" not in remote
    recorded = [_wait(requested_s=600.0, source="flag", **_ONE_REFUSAL)] * 2
    assert [shard["capacity_wait"] for shard in remote["shards"]] == recorded
    assert [shard["remote"]["capacity_wait"] for shard in remote["shards"]] == recorded
