"""``environment.remote.capacity_wait`` across ``--capacity-retries`` passes
(issue #9729): a job whose wait budget ran out raises from ``launch_job`` and
returns nothing, and a later pass launches the same job id again. The report of
the call that finally launches it carries every pass's wait.

Split from ``test_sim_batch_capacity_provenance`` (file-size ceiling); its fake
provisioner and report helpers are imported from there.
"""

from __future__ import annotations

import pytest

from klayout_tools import sim_batch as sb
from klayout_tools.sim_batch_capacity import CapacityWaitLedger, CapacityWaitObserved
from test_sim_batch import _config, _FakeClock, _FakeRunner, _queue_refusals
from test_sim_batch_capacity_provenance import _fleet_with_refusals, _wait
from test_sim_batch_capacity_retry import _lost


def test_calls_sharing_a_ledger_report_the_whole_wait_of_their_job(tmp_path):
    # The first call spends its 100 s budget and raises, returning nothing;
    # the call that launches the same job id afterwards reports that wait too.
    clock = _FakeClock()
    runner = _FakeRunner()
    _queue_refusals(runner, 4)
    config = _config(tmp_path, capacity_wait_s=100.0)
    shared = {
        "runner": runner,
        "sleep": clock.sleep,
        "monotonic": clock.monotonic,
        "jitter": lambda: 1.0,
        "history": CapacityWaitLedger(),
    }

    with pytest.raises(sb.BatchError, match="exhausted"):
        sb.launch_job(config, "job-1", **shared)
    recovered = sb.launch_job(config, "job-1", **shared)
    sibling = sb.launch_job(config, "job-2", **shared)

    assert clock.sleeps == [30.0, 60.0, 10.0]  # the second call never waited
    assert recovered == CapacityWaitObserved(waited_s=100.0, attempts=3)
    assert sibling == CapacityWaitObserved()  # another job id, its own tally


@pytest.mark.parametrize(
    ("refusals", "expected", "sleeps"),
    [
        # The first pass backs off for 70 s (its last attempt keeps 30 s,
        # #12243) and loses shard 0; the retry pass is refused once more.
        ({0: 4}, {"waited_s": 100.0, "attempts": 3}, [30.0, 40.0, 5.0, 30.0]),
        # The retry pass waits twice before it launches: both passes count.
        ({0: 5}, {"waited_s": 140.0, "attempts": 4}, [30.0, 40.0, 5.0, 30.0, 40.0]),
    ],
    ids=["first-pass-exhausted", "retry-pass-waits-again"],
)
def test_a_shard_recovered_by_a_retry_pass_reports_every_pass_it_waited_through(
    tmp_path, monkeypatch, refusals, expected, sleeps
):
    # --capacity-retries 1 over two shards: shard 0 is refused through its
    # first pass's budget while shard 1 launches first time. The retry pass
    # relaunches shard 0's one job id, so its report keeps the exhausted
    # pass's wait while shard 1 stays at zero.
    clock = _FakeClock()
    runner, _, (corners, _, environment) = _fleet_with_refusals(
        tmp_path, monkeypatch, clock, refusals, hosts=2, retries=1, wait_s=100
    )

    assert _lost(corners) == [False, False]
    assert [entry["capacity_wait"] for entry in environment["fleet"]] == [
        _wait(requested_s=100.0, source="request", **expected),
        _wait(requested_s=100.0, source="request"),
    ]
    # Only launch_job's backoff counts: the fleet's 5 s pause between passes
    # is in ``sleeps`` and in no report.
    assert [s for s in clock.sleeps if s > 0.0] == sleeps
    # Every launch of shard 0 -- the refused ones and the one that worked --
    # addressed the same job id; shard 1 launched once.
    launches = [
        argv[argv.index("--job") + 1] for argv in runner.argvs_matching("launch")
    ]
    assert sorted(launches.count(job) for job in set(launches)) == [
        1,
        refusals[0] + 1,
    ]
