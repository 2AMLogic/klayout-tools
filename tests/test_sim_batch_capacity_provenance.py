"""``environment.remote.capacity_wait`` for ``klt sim --backend batch`` (issue
#9729): the capacity-wait budget a launch was given, where it came from, and
what waiting for fleet capacity cost -- recorded by the client that launched
the job, and omitted for a job it only collected.

Fakes come from ``test_sim_batch``; the launch-aware runner and the ``_fleet``
helper from ``test_sim_batch_capacity_retry``.
"""

from __future__ import annotations

import json

import pytest

import test_sim_batch_capacity_retry as retry_tests
from helpers.subprocess_fakes import fake_completed, uploaded_request_of
from klayout_tools import sim
from klayout_tools import sim_batch as sb
from klayout_tools.sim_batch_capacity import CapacityWait, CapacityWaitObserved
from test_sim_batch import (
    _SET_MEASUREMENT,
    FAKE_BUCKET,
    _batch_request,
    _config,
    _corner_points,
    _FakeClock,
    _FakeRunner,
    _grade_shard_reports,
    _measurements_spec,
    _provision_script,
    _queue_refusals,
    _SbTime,
    _shard_resume_fixture,
    _sim_report,
    _split_runner,
    _status,
    _unlaunch,
    _write_body,
    _write_request,
)
from test_sim_batch_capacity_retry import (
    _NO_CAPACITY,
    _fleet,
    _LaunchAwareRunner,
    _lost,
)

#: Nothing was asked for and nothing was waited: the omitted-setting report.
_NOT_ASKED = {
    "requested_s": 0.0,
    "source": "default",
    "waited_s": 0.0,
    "attempts": 0,
}


def _wait(**fields) -> dict:
    return {**_NOT_ASKED, **fields}


class _SlowRunner(_FakeRunner):
    """Every command costs ``step_s`` of the clock: the upload, the
    provisioner's own run, each status poll and the collect."""

    def __init__(self, clock: _FakeClock, step_s: float = 7.0) -> None:
        super().__init__()
        self.clock = clock
        self.step_s = step_s

    def __call__(self, argv, timeout_s):
        result = super().__call__(argv, timeout_s)
        self.clock.now += self.step_s
        return result


def _done(runner: _FakeRunner, refusals: int = 0) -> _FakeRunner:
    """``runner`` answers a successful job, its first ``refusals`` launches
    refused for capacity."""
    runner.default = fake_completed(_status("done"))
    runner.outputs = {"report.json": _sim_report()}
    _queue_refusals(runner, refusals)
    return runner


def _on_clock(monkeypatch, clock: _FakeClock) -> None:
    """``sim_batch``'s clock and backoff jitter on ``clock``. The jitter is
    pinned high, so a backoff is exactly its nominal delay."""
    monkeypatch.setattr(sb, "time", _SbTime(clock))
    monkeypatch.setattr(sb.random, "random", lambda: 1.0)
    monkeypatch.delenv(sb.MAX_JOB_SECONDS_ENV, raising=False)


# --------------------------------------------------------------------------- #
# What one launch reports
# --------------------------------------------------------------------------- #


def test_a_first_time_launch_waited_for_nothing(tmp_path):
    clock = _FakeClock()

    observed = sb.launch_job(
        _config(tmp_path, capacity_wait_s=600.0),
        "job-1",
        runner=_FakeRunner(),
        sleep=clock.sleep,
        monotonic=clock.monotonic,
    )

    assert observed == CapacityWaitObserved(waited_s=0.0, attempts=0)


def test_only_the_backoff_sleeps_count_towards_waited_s(tmp_path):
    clock = _FakeClock()
    runner = _SlowRunner(clock)
    _queue_refusals(runner, 2)  # then the default success

    observed = sb.launch_job(
        _config(tmp_path, capacity_wait_s=3600.0),
        "job-1",
        runner=runner,
        sleep=clock.sleep,
        monotonic=clock.monotonic,
        jitter=lambda: 0.0,
    )

    assert clock.sleeps == [15.0, 30.0]
    assert observed == CapacityWaitObserved(waited_s=45.0, attempts=2)
    # The three provisioner runs moved the same clock; none of it counts.
    assert clock.now == 45.0 + 3 * 7.0
    assert len(runner.argvs_matching("launch")) == 3


def test_an_exhausted_budget_raises_and_reports_nothing(tmp_path):
    clock = _FakeClock()
    runner = _FakeRunner()
    _queue_refusals(runner, 10)

    with pytest.raises(sb.BatchError, match="exhausted") as excinfo:
        sb.launch_job(
            _config(tmp_path, capacity_wait_s=100.0),
            "job-1",
            runner=runner,
            sleep=clock.sleep,
            monotonic=clock.monotonic,
            jitter=lambda: 1.0,
        )

    assert excinfo.value.code == "batch_no_capacity"
    assert clock.sleeps == [30.0, 60.0, 10.0]


# --------------------------------------------------------------------------- #
# One job: the report's ``environment.remote.capacity_wait``
# --------------------------------------------------------------------------- #


def _run_single(tmp_path, monkeypatch, runner, clock, *, wait_s=None, flag=None):
    """One one-corner batch job through ``sim.run_sim``; returns its report."""
    monkeypatch.setattr(sb, "_run_subprocess", runner)
    _on_clock(monkeypatch, clock)
    request = _batch_request(tmp_path)
    if wait_s is not None:
        request["batch"]["capacity_wait_s"] = wait_s
    _write_body(tmp_path)
    return sim.run_sim(str(_write_request(tmp_path, request)), capacity_wait_s=flag)


@pytest.mark.parametrize(
    ("wait_s", "flag", "expected"),
    [
        (None, None, _wait()),
        (600, None, _wait(requested_s=600.0, source="request")),
        (0, None, _wait(source="request")),
        (300, 600, _wait(requested_s=600.0, source="flag")),
        (600, 0, _wait(source="flag")),
        (None, 45.5, _wait(requested_s=45.5, source="flag")),
    ],
    ids=[
        "omitted",
        "request",
        "explicit-zero-request",
        "flag-over-request",
        "zero-flag-over-request",
        "flag-alone",
    ],
)
def test_the_report_names_the_budget_and_where_it_came_from(
    tmp_path, monkeypatch, wait_s, flag, expected
):
    report = _run_single(
        tmp_path,
        monkeypatch,
        _done(_FakeRunner()),
        _FakeClock(),
        wait_s=wait_s,
        flag=flag,
    )

    # Compared as the serialized report carries it.
    remote = json.loads(json.dumps(report))["environment"]["remote"]
    assert remote["capacity_wait"] == expected


def test_a_zero_flag_over_a_request_budget_really_is_one_attempt(tmp_path, monkeypatch):
    runner = _done(_FakeRunner(), refusals=1)

    with pytest.raises(sim.SimError) as excinfo:
        _run_single(tmp_path, monkeypatch, runner, _FakeClock(), wait_s=600, flag=0)

    assert excinfo.value.code == "batch_no_capacity"
    assert len(runner.argvs_matching("launch")) == 1


def test_the_report_counts_only_the_backoff_the_launch_slept(tmp_path, monkeypatch):
    clock = _FakeClock()

    report = _run_single(
        tmp_path, monkeypatch, _done(_SlowRunner(clock), refusals=1), clock, wait_s=3600
    )

    assert report["environment"]["remote"]["capacity_wait"] == _wait(
        requested_s=3600.0, source="request", waited_s=30.0, attempts=1
    )
    # Upload, two provisioner runs, the status poll and the collect all moved
    # the clock past the one 30 s backoff; only that backoff is reported.
    assert clock.now > 30.0
    assert [s for s in clock.sleeps if s >= 15.0] == [30.0]


def _run_one_job(tmp_path, monkeypatch, runner, clock, **config_overrides):
    """``_run_batch_job`` on ``clock``, for a job whose launch is refused once."""
    monkeypatch.setattr(sb, "_run_subprocess", runner)
    _on_clock(monkeypatch, clock)
    _queue_refusals(runner, 1)
    return sb._run_batch_job(
        config=_config(
            tmp_path,
            capacity_wait_s=600.0,
            capacity_wait=CapacityWait(600.0, "flag"),
            **config_overrides,
        ),
        job_id="job-1",
        corner_points=_corner_points(1),
        netlist_path=str(_write_body(tmp_path)),
        timeout_s=30.0,
        keep_artifacts=False,
        want_waveforms=False,
        artifacts_dir=str(tmp_path / "artifacts"),
        request={"netlist": "body.spice"},
        measurements_spec=_measurements_spec(),
        runner=runner,
        sleep=clock.sleep,
    )


def test_a_failed_job_still_reports_the_capacity_wait_of_its_launch(
    tmp_path, monkeypatch
):
    runner = _FakeRunner()
    runner.default = fake_completed(
        _status("failed", exit_code="1", detail="job command exited 1")
    )

    corners, _, environment = _run_one_job(tmp_path, monkeypatch, runner, _FakeClock())

    assert environment["state"] == "failed"
    assert environment["capacity_wait"] == _wait(
        requested_s=600.0, source="flag", waited_s=30.0, attempts=1
    )


def test_a_poll_timeout_still_reports_the_capacity_wait_of_its_launch(
    tmp_path, monkeypatch
):
    runner = _FakeRunner()
    runner.default = fake_completed(_status("running"))

    corners, _, environment = _run_one_job(
        tmp_path, monkeypatch, runner, _FakeClock(), poll_timeout_s=0.0
    )

    assert corners[0]["diagnostics"][0]["code"] == "batch_poll_timeout"
    assert environment["capacity_wait"] == _wait(
        requested_s=600.0, source="flag", waited_s=30.0, attempts=1
    )


# --------------------------------------------------------------------------- #
# Sharded: one object per launched job
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    ("run_kwargs", "expected_source"),
    [({"capacity_wait_s": 600}, "flag"), ({}, "request")],
    ids=["flag-over-request", "request-only"],
)
def test_each_launched_shard_reports_the_capacity_wait_source(
    tmp_path, monkeypatch, run_kwargs, expected_source
):
    runner, _ = _split_runner(monkeypatch)
    _grade_shard_reports(runner, monkeypatch)
    request = _batch_request(
        tmp_path,
        corners={"supply_v": {"vdd": [1.8]}, "temperature_c": [0, 1]},
        measurements=[_SET_MEASUREMENT],
    )
    request["batch"].update(capacity_wait_s=300, max_concurrent_jobs=1)
    _write_body(tmp_path)
    path = _write_request(tmp_path, request)

    report = sim.run_sim(str(path), hosts=2, **run_kwargs)

    assert len(runner.argvs_matching("launch", "--apply")) == 2
    fleet = report["environment"]["remote"]["fleet"]
    sources = [entry["capacity_wait"]["source"] for entry in fleet]
    assert sources == [expected_source, expected_source]


class _ShardRefusals(_LaunchAwareRunner):
    """Refuse the first ``counts[index]`` launches of shard ``index`` -- the
    index read from the request the job uploads -- for fleet capacity."""

    def __init__(self) -> None:
        super().__init__()
        self.counts: dict[int, int] = {}
        self.index_of: dict[str, int] = {}

    def __call__(self, argv, timeout_s):
        captured = uploaded_request_of(argv)
        if captured is not None:
            document, job_id = captured
            first = document["_explicit_points"][0]["temperature_c"]
            self.index_of[job_id] = int(first)
        if "launch" in argv:
            index = self.index_of.get(argv[argv.index("--job") + 1])
            if self.counts.get(index, 0):
                self.counts[index] -= 1
                self.calls.append(list(argv))
                return fake_completed(returncode=1, stderr=_NO_CAPACITY)
        return super().__call__(argv, timeout_s)


def _fleet_with_refusals(tmp_path, monkeypatch, clock, counts, **fleet_kwargs):
    """``_fleet`` whose provisioner refuses shards per ``counts``."""
    monkeypatch.setattr(retry_tests, "_LaunchAwareRunner", _ShardRefusals)
    return _fleet(
        tmp_path,
        monkeypatch,
        clock=clock,
        setup=lambda runner: runner.counts.update(counts),
        **fleet_kwargs,
    )


def test_each_launched_shard_reports_its_own_wait(tmp_path, monkeypatch):
    # One worker, --wait-for-capacity 600: shard 0 is refused twice, shard 1
    # once. Each reports the same budget and its own wait.
    clock = _FakeClock()
    _, _, (corners, _, environment) = _fleet_with_refusals(
        tmp_path, monkeypatch, clock, {0: 2, 1: 1}, hosts=2, wait_s=600
    )

    assert _lost(corners) == [False, False]
    assert [entry["capacity_wait"] for entry in environment["fleet"]] == [
        _wait(requested_s=600.0, source="request", waited_s=90.0, attempts=2),
        _wait(requested_s=600.0, source="request", waited_s=30.0, attempts=1),
    ]


def test_a_shared_deadline_leaves_requested_s_at_the_configured_budget(
    tmp_path, monkeypatch
):
    # Every shard in flight at once, 100 s of wait: shard 0 is refused until
    # the run-wide budget is spent (30 s + 60 s + the 10 s left) and is lost,
    # so its slot keeps the unlaunched representation; shard 1 reports the
    # 100 s that was configured, not what of it was left when it launched.
    clock = _FakeClock()
    _, _, (corners, _, environment) = _fleet_with_refusals(
        tmp_path, monkeypatch, clock, {0: 10}, hosts=2, wait_s=100, max_concurrent=None
    )

    assert _lost(corners) == [True, False]
    assert environment["fleet"][0] is None
    assert environment["unlaunched_shards"] == 1
    assert environment["fleet"][1]["capacity_wait"] == _wait(
        requested_s=100.0, source="request"
    )
    assert [s for s in clock.sleeps if s > 0.0] == [30.0, 60.0, 10.0]


# --------------------------------------------------------------------------- #
# Resume: a launch this client made is reported, a collected job is not
# --------------------------------------------------------------------------- #


def _fleet_request(tmp_path, **batch) -> dict:
    return {
        "netlist": "body.spice",
        "batch": {
            "bucket": FAKE_BUCKET,
            "provision_script_path": str(_provision_script(tmp_path)),
            "poll_interval_s": 0.0,
            **batch,
        },
    }


def test_resume_reports_the_launch_it_made_and_omits_the_job_it_only_collected(
    tmp_path, monkeypatch
):
    runner, fleet, manifest_path = _shard_resume_fixture(tmp_path, monkeypatch)
    clock = _FakeClock()
    _on_clock(monkeypatch, clock)
    monkeypatch.setattr(sb, "_abortable_sleep", lambda abort: clock.sleep)
    request = _fleet_request(tmp_path, capacity_wait_s=600)

    _, _, first = fleet(request=request)
    assert [entry["capacity_wait"] for entry in first["fleet"]] == [
        _wait(requested_s=600.0, source="request")
    ] * 2

    # Shard 1 was submitted but never launched; resume launches it.
    job_id = _unlaunch(manifest_path, 1, "submitted")
    runner.queue(f"{job_id}/status.json", fake_completed(returncode=1))
    _, _, environment = fleet(request=request, resume=True)

    assert "capacity_wait" not in environment["fleet"][0]  # collected only
    assert environment["fleet"][1]["capacity_wait"] == _wait(
        requested_s=600.0, source="request"
    )
    assert environment["fleet"][1]["client_launched_at"]


def test_a_collection_only_resume_omits_the_field_for_every_job(tmp_path, monkeypatch):
    runner, fleet, _manifest_path = _shard_resume_fixture(tmp_path, monkeypatch)
    _on_clock(monkeypatch, _FakeClock())
    request = _fleet_request(tmp_path, capacity_wait_s=600)
    fleet(request=request)

    _, _, environment = fleet(request=request, resume=True)

    assert [entry["resumed"] for entry in environment["fleet"]] == [True, True]
    assert all("capacity_wait" not in entry for entry in environment["fleet"])


def test_a_shard_resubmitted_under_a_spent_deadline_reports_the_configured_budget(
    tmp_path, monkeypatch
):
    # Uncapped two-shard resume, batch.capacity_wait_s = 600. Shard 1's old job
    # polls ``running`` four times (each read costs 100 s of clock) and then
    # fails, so the shard is submitted afresh with only the tail of the
    # run-wide deadline left, and that launch is refused once. The report
    # shows the configured 600 s and what the launch waited.
    runner, fleet, manifest_path = _shard_resume_fixture(tmp_path, monkeypatch)
    clock = _FakeClock()
    _on_clock(monkeypatch, clock)
    monkeypatch.setattr(sb, "_abortable_sleep", lambda abort: clock.sleep)
    request = _fleet_request(tmp_path, capacity_wait_s=600)
    fleet(request=request)
    old_job = _unlaunch(manifest_path, 1, "launched")
    del runner.outputs_by_job[old_job]  # gone with the failed instance
    for _ in range(4):
        runner.queue(f"{old_job}/status.json", fake_completed(_status("running")))
    runner.queue(
        f"{old_job}/status.json",
        fake_completed(_status("failed", exit_code="1", detail="job command exited 1")),
    )
    inner = sb._run_subprocess
    index_of: dict[str, int] = {}
    refused: set[str] = set()

    def _run(argv, timeout_s):
        captured = uploaded_request_of(argv)
        if captured is not None:
            document, job_id = captured
            first = document["_explicit_points"][0]["temperature_c"]
            index_of[job_id] = int(first) // 2  # 4 units over 2 hosts
        if f"{old_job}/status.json" in " ".join(argv):
            clock.now += 100.0
        if "launch" in argv:
            job_id = argv[argv.index("--job") + 1]
            if index_of.get(job_id) == 1 and job_id not in refused:
                refused.add(job_id)
                runner.calls.append(list(argv))
                return fake_completed(returncode=1, stderr=_NO_CAPACITY)
        return inner(argv, timeout_s)

    budgets: dict[str, float] = {}
    real_launch = sb.launch_job

    def _launch(config, job_id, **kwargs):
        budgets[job_id] = config.capacity_wait_s
        return real_launch(config, job_id, **kwargs)

    monkeypatch.setattr(sb, "_run_subprocess", _run)
    monkeypatch.setattr(sb, "launch_job", _launch)

    _, _, environment = fleet(request=request, resume=True)

    (budget,) = budgets.values()
    assert 0.0 < budget < 600.0  # the shared deadline had eaten into it
    assert environment["fleet"][1]["resumed"] is False
    assert environment["fleet"][1]["capacity_wait"] == _wait(
        requested_s=600.0,
        source="request",
        waited_s=min(30.0, budget),
        attempts=1,
    )
    assert "capacity_wait" not in environment["fleet"][0]
