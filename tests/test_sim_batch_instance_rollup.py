"""The roll-up of several jobs' ``instance_time`` blocks (issue #12524):
what a split run's total says when its jobs ran side by side, when one is
named twice, and when one is lost or unknown.

One job's block is in ``test_sim_batch_instance_records.py``.
"""

from __future__ import annotations

from helpers.batch_ledger_fakes import FleetLedger
from klayout_tools import sim_batch_instance_records as records
from test_sim_batch_instance_records import JOB, OTHER, _blocks


def test_jobs_sum_to_the_run_whatever_ran_side_by_side(tmp_path):
    """Two attempts of 30 s and 60 s for one job and 120 s for another: 90 s
    and 120 s per job, 210 s in all. The shards overlapped on the wall clock;
    instance time is a sum, not an interval."""
    ledger = FleetLedger()
    ledger.launch(JOB, wall=30, cost="0.0100", outcome="interrupted")
    ledger.launch(JOB, wall=60)
    ledger.launch(OTHER, wall=120, cost="0.0200")

    rollup = records.summarize_jobs(_blocks(tmp_path, ledger, JOB, OTHER))

    assert rollup["status"] == "complete"
    assert rollup["estimated_instance_seconds"] == 210
    assert rollup["known_instance_seconds"] == 210
    assert rollup["source"] == "fleet_completion_record"
    assert (rollup["job_count"], rollup["incomplete_jobs"]) == (2, 0)
    assert [
        (job["job_id"], job["estimated_instance_seconds"]) for job in rollup["jobs"]
    ] == [(JOB, 90), (OTHER, 120)]
    assert rollup["estimated_cost"] == {
        "status": "partial",
        "amount": None,
        "known_amount": 0.03,
        "currency": "USD",
    }


def test_priced_jobs_sum_to_an_exact_total(tmp_path):
    ledger = FleetLedger()
    ledger.launch(JOB, wall=30, cost="0.0100")
    ledger.launch(OTHER, wall=60, cost="0.0200")

    rollup = records.summarize_jobs(_blocks(tmp_path, ledger, JOB, OTHER))

    assert rollup["estimated_cost"] == {
        "status": "complete",
        "amount": 0.03,
        "known_amount": 0.03,
        "currency": "USD",
    }
    assert [job["estimated_cost"]["amount"] for job in rollup["jobs"]] == [0.01, 0.02]


def test_a_job_named_twice_counts_once(tmp_path):
    ledger = FleetLedger()
    ledger.launch(JOB, wall=90, cost="0.0100")
    ledger.launch(OTHER, wall=120, cost="0.0200")

    rollup = records.summarize_jobs(_blocks(tmp_path, ledger, JOB, OTHER, JOB))

    assert rollup["estimated_instance_seconds"] == 210
    assert rollup["estimated_cost"]["amount"] == 0.03
    assert rollup["job_count"] == 3
    assert [job["job_id"] for job in rollup["jobs"]] == [JOB, OTHER, JOB]


def test_a_lost_position_stays_in_place_and_keeps_the_total_partial(tmp_path):
    ledger = FleetLedger()
    ledger.launch(JOB, wall=90, cost="0.0100")
    ledger.launch(OTHER, wall=120, cost="0.0200")

    rollup = records.summarize_jobs(_blocks(tmp_path, ledger, JOB, None, OTHER))

    assert rollup["status"] == "partial"
    assert rollup["estimated_instance_seconds"] is None
    assert rollup["known_instance_seconds"] == 210
    assert (rollup["job_count"], rollup["incomplete_jobs"]) == (3, 1)
    assert [job and job["job_id"] for job in rollup["jobs"]] == [JOB, None, OTHER]
    assert rollup["estimated_cost"]["status"] == "partial"
    assert rollup["estimated_cost"]["amount"] is None


def test_one_unknown_job_makes_the_run_a_labelled_subtotal(tmp_path):
    ledger = FleetLedger()
    ledger.launch(JOB, wall=90)
    ledger.launch(OTHER, closed=False)

    rollup = records.summarize_jobs(_blocks(tmp_path, ledger, JOB, OTHER))

    assert rollup["status"] == "partial"
    assert rollup["estimated_instance_seconds"] is None
    assert rollup["known_instance_seconds"] == 90
    assert rollup["incomplete_jobs"] == 1
    assert [job["status"] for job in rollup["jobs"]] == ["complete", "unknown"]


def test_no_known_job_is_an_unknown_run(tmp_path):
    ledger = FleetLedger()
    ledger.launch(JOB, closed=False)

    rollup = records.summarize_jobs(_blocks(tmp_path, ledger, JOB, None))
    empty = records.summarize_jobs([])

    for block in (rollup, empty):
        assert block["status"] == "unknown"
        assert block["estimated_instance_seconds"] is None
        assert block["known_instance_seconds"] is None
        assert block["estimated_cost"]["status"] == "unknown"
    assert (empty["job_count"], empty["jobs"]) == (0, [])
