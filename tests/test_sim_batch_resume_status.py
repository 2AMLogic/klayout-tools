"""The ``--resume`` harvest's one-read status reuse (issue #8441): the attach's
first ``status.json`` read of a shard the harvest just probed is answered from
that probe, and nothing else is. The real argv shape the poll issues is
exercised end to end by the 98-shard test in
test_sim_batch_resume_harvest_skips.py; these pin the helper's own contract."""

from __future__ import annotations

import json

from helpers.subprocess_fakes import fake_completed
from klayout_tools import sim_batch as sb
from klayout_tools import sim_batch_resume_status as sbrs

JOB = "klt-sim-aaaaaaaaaaaa"
OTHER = "klt-sim-bbbbbbbbbbbb"
STATUS = {"state": "done", "exit_code": "0"}


def _status_read(job_id):
    return [
        "aws",
        "--region",
        "r",
        "s3",
        "cp",
        f"s3://b/jobs/{job_id}/status.json",
        "-",
    ]


def _live_transport(monkeypatch):
    """Patch the live transport, as the tests' fake fleet does; returns the
    argvs that reached it."""
    reached = []

    def _live(argv, timeout_s):
        reached.append(argv)
        return fake_completed("live", returncode=0)

    monkeypatch.setattr(sb, "_run_subprocess", _live)
    return reached


def test_first_status_read_is_served_from_the_probe(monkeypatch):
    reached = _live_transport(monkeypatch)

    result = sbrs.reusing_status(STATUS, JOB)(_status_read(JOB), 5.0)

    assert result.returncode == 0
    assert json.loads(result.stdout) == STATUS
    assert reached == []  # no remote read


def test_only_the_first_read_is_served(monkeypatch):
    reached = _live_transport(monkeypatch)
    run = sbrs.reusing_status(STATUS, JOB)

    run(_status_read(JOB), 5.0)
    later = run(_status_read(JOB), 5.0)

    assert later.stdout == "live"  # a poll that goes on reads the job afresh
    assert reached == [_status_read(JOB)]


def test_other_calls_reach_the_live_transport_and_keep_the_reuse(monkeypatch):
    reached = _live_transport(monkeypatch)
    run = sbrs.reusing_status(STATUS, JOB)
    other_job = _status_read(OTHER)
    transfer = ["aws", "s3", "cp", f"s3://b/jobs/{JOB}/job.json", "-"]
    unrelated = ["aws", "s3", "sync", f"s3://b/jobs/{JOB}/outputs", "/tmp/x"]

    assert run(other_job, 5.0).stdout == "live"  # another job's status
    assert run(transfer, 5.0).stdout == "live"  # same job, not its status
    assert run(unrelated, 5.0).stdout == "live"
    assert run([], 5.0).stdout == "live"  # degenerate argv never raises
    assert reached == [other_job, transfer, unrelated, []]
    # none of those used up the reuse
    assert json.loads(run(_status_read(JOB), 5.0).stdout) == STATUS


def test_without_a_probed_status_nothing_is_served(monkeypatch):
    reached = _live_transport(monkeypatch)

    result = sbrs.reusing_status(None, JOB)(_status_read(JOB), 5.0)

    assert result.stdout == "live"
    assert reached == [_status_read(JOB)]
