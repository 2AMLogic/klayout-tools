"""The fleet's launch and completion records read as estimated instance time
(issue #12524): one attempt, one job, several jobs.

Every record body is the fleet's current format
(``helpers.batch_ledger_fakes``); the report paths that read a ledger are in
``test_sim_batch_instance_time.py``.
"""

from __future__ import annotations

import json

import pytest

from helpers.batch_ledger_fakes import (
    PRIVATE_VALUES,
    FleetLedger,
    end_record,
    start_record,
)
from klayout_tools import sim_batch_instance_records as records

JOB = "klt-sim-0123456789abcdef"
OTHER = "klt-sim-fedcba9876543210"
STAMP = "2027-01-01T00:00:00Z"


def _attempts(tmp_path, ledger: FleetLedger, job_id: str = JOB):
    """The attempts of ``job_id`` once its ledger is downloaded."""
    directory = tmp_path / job_id
    directory.mkdir()
    for name, body in ledger.objects[job_id].items():
        (directory / name).write_text(body, "utf-8", "surrogateescape")
    return records.ledger_attempts(job_id, str(directory))


def _job(tmp_path, ledger: FleetLedger, job_id: str = JOB, state: str = "done"):
    return records.summarize_job(_attempts(tmp_path, ledger, job_id), state)


def _edited(body: str, **changes) -> str:
    """``body`` with fields replaced; a ``None`` value removes the field."""
    record = json.loads(body)
    for key, value in changes.items():
        if value is None:
            record.pop(key, None)
        else:
            record[key] = value
    return json.dumps(record)


# --------------------------------------------------------------------------- #
# One job
# --------------------------------------------------------------------------- #


def test_a_completion_record_gives_the_fleets_span_and_names_its_source(tmp_path):
    ledger = FleetLedger()
    stamp = ledger.launch(JOB, wall=90, cost="0.0100")

    block = _job(tmp_path, ledger)

    assert block["status"] == "complete"
    assert block["reason"] is None
    assert block["estimated_instance_seconds"] == 90
    assert block["known_instance_seconds"] == 90
    assert block["source"] == "fleet_completion_record"
    assert block["basis"] == "launch_request_to_last_worker_status"
    assert (block["attempt_count"], block["unknown_attempts"]) == (1, 0)
    assert block["attempts"] == [
        {
            "launch_requested_at": stamp,
            "status": "recorded",
            "reason": None,
            "estimated_instance_seconds": 90,
            "instances": 1,
            "outcome": "pass",
            "estimated_cost_usd": 0.01,
        }
    ]
    assert block["estimated_cost"] == {
        "status": "complete",
        "amount": 0.01,
        "known_amount": 0.01,
        "currency": "USD",
    }


def test_a_relaunched_job_sums_its_attempts_and_skips_the_gap_between(tmp_path):
    """A Spot relaunch is a second launch record. The 30 s and the 60 s are
    added; the minute between the two launches is nobody's instance time."""
    ledger = FleetLedger()
    first = ledger.launch(JOB, wall=30, cost="0.0100", outcome="interrupted")
    second = ledger.launch(JOB, wall=60, cost="0.0200")

    block = _job(tmp_path, ledger)

    assert block["estimated_instance_seconds"] == 90
    assert [a["launch_requested_at"] for a in block["attempts"]] == [first, second]
    assert [a["outcome"] for a in block["attempts"]] == ["interrupted", "pass"]
    # 0.01 + 0.02 is 0.03, not the 0.030000000000000002 of a float sum.
    assert block["estimated_cost"]["amount"] == 0.03


def test_reading_the_same_ledger_again_adds_nothing(tmp_path):
    ledger = FleetLedger()
    ledger.launch(JOB, wall=30)
    ledger.launch(JOB, wall=60)

    (first, second) = (block for _, block in _blocks(tmp_path, ledger, JOB, JOB))

    assert first == second
    assert second["estimated_instance_seconds"] == 90


def test_a_launch_that_never_got_an_instance_is_a_known_zero(tmp_path):
    """``no_capacity`` is the fleet's verdict that nothing launched -- the
    pair it keeps out of the paid-launch count -- so it is not unknown."""
    ledger = FleetLedger()
    ledger.launch(JOB, outcome="no_capacity")
    ledger.launch(JOB, wall=60, cost="0.0200")

    block = _job(tmp_path, ledger)

    assert block["status"] == "complete"
    assert block["estimated_instance_seconds"] == 60
    assert [a["status"] for a in block["attempts"]] == ["no_instance", "recorded"]
    assert block["attempts"][0]["estimated_instance_seconds"] == 0
    assert block["estimated_cost"]["amount"] == 0.02


def test_an_attempt_with_several_instances_counts_each(tmp_path):
    ledger = FleetLedger()
    ledger.launch(JOB, wall=90, instances=3)

    block = _job(tmp_path, ledger)

    assert block["estimated_instance_seconds"] == 270
    assert block["attempts"][0]["instances"] == 3


def test_a_launch_record_without_an_instance_count_is_one_instance(tmp_path):
    ledger = FleetLedger()
    ledger.launch(JOB, wall=90, instances=None)

    assert _job(tmp_path, ledger)["estimated_instance_seconds"] == 90


def test_a_fractional_span_is_kept(tmp_path):
    ledger = FleetLedger()
    ledger.put(JOB, f"start-{STAMP}.json", start_record(JOB, STAMP))
    body = _edited(end_record(JOB, STAMP, wall=30), wall_clock_sec=30.5)
    ledger.put(JOB, f"end-start-{STAMP}.json", body)

    assert _job(tmp_path, ledger)["estimated_instance_seconds"] == 30.5


# --------------------------------------------------------------------------- #
# Unknown is never zero
# --------------------------------------------------------------------------- #


def test_a_launch_not_yet_reconciled_has_an_unknown_time(tmp_path):
    """Reconciliation closes a record after the job ends, so a report written
    at collection usually finds the launch open."""
    ledger = FleetLedger()
    ledger.launch(JOB, closed=False)

    block = _job(tmp_path, ledger)

    assert block["status"] == "unknown"
    assert block["reason"] == "completion_record_pending"
    assert block["estimated_instance_seconds"] is None
    assert block["known_instance_seconds"] is None
    assert (block["attempt_count"], block["unknown_attempts"]) == (1, 1)
    assert block["attempts"][0]["estimated_instance_seconds"] is None
    assert block["estimated_cost"]["status"] == "unknown"
    assert block["estimated_cost"]["amount"] is None


def test_one_open_attempt_makes_the_job_a_labelled_subtotal(tmp_path):
    ledger = FleetLedger()
    ledger.launch(JOB, wall=30, cost="0.0100", outcome="interrupted")
    ledger.launch(JOB, closed=False)

    block = _job(tmp_path, ledger, state="running")

    assert block["status"] == "partial"
    assert block["reason"] == "completion_record_pending"
    assert block["estimated_instance_seconds"] is None
    assert block["known_instance_seconds"] == 30
    assert block["unknown_attempts"] == 1
    assert block["estimated_cost"] == {
        "status": "partial",
        "amount": None,
        "known_amount": 0.01,
        "currency": "USD",
    }


#: A completion record up to a ``wall_clock_sec`` no JSON number can spell.
_NUMBERLESS = f'{{"event": "end", "job_id": "{JOB}", "wall_clock_sec": '


def _end(**changes):
    return lambda: _edited(end_record(JOB, STAMP, wall=90, cost="0.0100"), **changes)


def _start(**changes):
    return lambda: _edited(start_record(JOB, STAMP), **changes)


@pytest.mark.parametrize(
    ("start", "end", "reason"),
    [
        (None, lambda: "{not json", "completion_record_malformed"),
        (None, lambda: "[90]", "completion_record_malformed"),
        (None, lambda: "\udcff", "completion_record_malformed"),
        (None, lambda: " " * (64 * 1024 + 1), "completion_record_malformed"),
        (None, _end(event="start"), "completion_record_malformed"),
        (None, _end(wall_clock_sec="90"), "completion_record_malformed"),
        (None, _end(wall_clock_sec=True), "completion_record_malformed"),
        (None, _end(wall_clock_sec=0), "completion_record_malformed"),
        (None, _end(wall_clock_sec=-90), "completion_record_malformed"),
        (None, _end(wall_clock_sec=10**9), "completion_record_malformed"),
        (
            None,
            lambda: _NUMBERLESS + "NaN}",
            "completion_record_malformed",
        ),
        (
            None,
            lambda: _NUMBERLESS + "Infinity}",
            "completion_record_malformed",
        ),
        (None, _end(wall_clock_sec=None), "completion_record_without_duration"),
        (None, _end(job_id=OTHER), "record_names_another_job"),
        (None, _end(job_id=None), "record_names_another_job"),
        (_start(job_id=OTHER), None, "record_names_another_job"),
        (_start(event="end"), None, "launch_record_malformed"),
        (_start(instances=0), None, "launch_record_malformed"),
        (_start(instances="1"), None, "launch_record_malformed"),
        (_start(instances=True), None, "launch_record_malformed"),
        (_start(instances=10**6), None, "launch_record_malformed"),
        (lambda: "{not json", None, "launch_record_malformed"),
    ],
)
def test_an_invalid_record_leaves_the_attempt_unknown(tmp_path, start, end, reason):
    """Malformed, truncated, mistyped or another job's: the attempt has no
    time, and a second, valid attempt beside it does not become the total."""
    ledger = FleetLedger()
    ledger.put(
        JOB, f"start-{STAMP}.json", start() if start else start_record(JOB, STAMP)
    )
    ledger.put(
        JOB,
        f"end-start-{STAMP}.json",
        end() if end else end_record(JOB, STAMP, wall=90, cost="0.0100"),
    )
    valid = "2027-01-01T00:05:00Z"
    ledger.put(JOB, f"start-{valid}.json", start_record(JOB, valid))
    ledger.put(JOB, f"end-start-{valid}.json", end_record(JOB, valid, wall=60))

    block = _job(tmp_path, ledger)

    assert block["attempts"][0]["status"] == "unknown"
    assert block["attempts"][0]["reason"] == reason
    assert block["attempts"][0]["estimated_instance_seconds"] is None
    assert block["status"] == "partial"
    assert block["reason"] == reason
    assert block["estimated_instance_seconds"] is None
    assert block["known_instance_seconds"] == 60


def test_a_completion_record_whose_launch_record_is_gone_is_an_unknown_attempt(
    tmp_path,
):
    ledger = FleetLedger()
    ledger.put(JOB, f"end-start-{STAMP}.json", end_record(JOB, STAMP, wall=90))

    block = _job(tmp_path, ledger)

    assert block["status"] == "unknown"
    assert block["reason"] == "launch_record_missing"
    assert block["estimated_instance_seconds"] is None


def test_an_abandoned_launch_has_no_measured_span(tmp_path):
    """The fleet closes an abandoned launch with an outcome and no numbers:
    nothing measured when it stopped, or whether it ran."""
    ledger = FleetLedger()
    ledger.launch(JOB, outcome="abandoned")

    block = _job(tmp_path, ledger)

    assert block["status"] == "unknown"
    assert block["reason"] == "completion_record_without_duration"
    assert block["attempts"][0]["outcome"] == "abandoned"


def test_a_job_with_no_launch_record_is_unknown_not_free(tmp_path):
    block = _job(tmp_path, FleetLedger())

    assert block["status"] == "unknown"
    assert block["reason"] == "no_launch_record"
    assert block["estimated_instance_seconds"] is None
    assert (block["attempt_count"], block["attempts"]) == (0, [])


def test_a_job_that_can_still_be_relaunched_is_a_subtotal(tmp_path):
    """Every listed attempt is closed, but an ``interrupted`` job is launched
    again by the fleet: what the ledger holds is not yet the job's time."""
    ledger = FleetLedger()
    ledger.launch(JOB, wall=30, outcome="interrupted")

    block = _job(tmp_path, ledger, state="interrupted")

    assert block["status"] == "partial"
    assert block["reason"] == "job_not_terminal"
    assert block["estimated_instance_seconds"] is None
    assert block["known_instance_seconds"] == 30


def test_a_ledger_larger_than_any_job_writes_is_not_read(tmp_path):
    ledger = FleetLedger()
    for minute in range(65):
        stamp = f"2027-01-01T01:{minute // 60:02d}:{minute % 60:02d}Z"
        ledger.put(JOB, f"start-{stamp}.json", start_record(JOB, stamp))

    assert _attempts(tmp_path, ledger) is None


def test_other_objects_under_the_prefix_are_not_attempts(tmp_path):
    ledger = FleetLedger()
    ledger.launch(JOB, wall=90)
    ledger.put(JOB, "settled-2027-01-01T00:09:00Z.json", "{}")
    ledger.put(JOB, "end-2027-01-01T00:09:00Z.json", end_record(JOB, STAMP, wall=7))
    ledger.put(JOB, "start-yesterday.json", start_record(JOB, STAMP))

    assert _job(tmp_path, ledger)["estimated_instance_seconds"] == 90


# --------------------------------------------------------------------------- #
# Cost is optional
# --------------------------------------------------------------------------- #


def test_an_unpriced_attempt_keeps_the_time_and_marks_the_cost_partial(tmp_path):
    ledger = FleetLedger()
    ledger.launch(JOB, wall=30, cost="0.0100", outcome="interrupted")
    ledger.launch(JOB, wall=60)

    block = _job(tmp_path, ledger)

    assert block["status"] == "complete"
    assert block["estimated_instance_seconds"] == 90
    assert block["attempts"][1]["estimated_cost_usd"] is None
    assert block["estimated_cost"] == {
        "status": "partial",
        "amount": None,
        "known_amount": 0.01,
        "currency": "USD",
    }


@pytest.mark.parametrize("cost", ["0.0100x", -0.01, True, 10**10])
def test_a_cost_that_is_not_a_plausible_amount_is_no_cost(tmp_path, cost):
    ledger = FleetLedger()
    ledger.put(JOB, f"start-{STAMP}.json", start_record(JOB, STAMP))
    body = _edited(end_record(JOB, STAMP, wall=90), estimated_cost_usd=cost)
    ledger.put(JOB, f"end-start-{STAMP}.json", body)

    block = _job(tmp_path, ledger)

    assert block["estimated_instance_seconds"] == 90
    assert block["estimated_cost"] == {
        "status": "unknown",
        "amount": None,
        "known_amount": None,
        "currency": "USD",
    }


def test_an_outcome_that_is_not_a_label_is_dropped(tmp_path):
    ledger = FleetLedger()
    ledger.put(JOB, f"start-{STAMP}.json", start_record(JOB, STAMP))
    body = _edited(end_record(JOB, STAMP, wall=90), outcome="pass\nwith a story")
    ledger.put(JOB, f"end-start-{STAMP}.json", body)

    attempt = _job(tmp_path, ledger)["attempts"][0]

    assert attempt["outcome"] is None
    assert attempt["estimated_instance_seconds"] == 90


def test_nothing_identifying_is_copied_from_a_record(tmp_path):
    ledger = FleetLedger()
    ledger.launch(JOB, wall=90, cost="0.0100")

    text = json.dumps(_job(tmp_path, ledger))

    assert all(value not in text for value in PRIVATE_VALUES)
    assert "us-east-1" not in text and "c7i" not in text


# --------------------------------------------------------------------------- #
# Several jobs
# --------------------------------------------------------------------------- #


def _blocks(tmp_path, ledger, *job_ids):
    return [
        None if job_id is None else (job_id, _job(tmp_path / str(n), ledger, job_id))
        for n, job_id in enumerate(job_ids)
        if (tmp_path / str(n)).mkdir() is None
    ]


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
