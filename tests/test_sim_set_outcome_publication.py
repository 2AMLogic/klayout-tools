"""A stall scan leaves a member whose worker already has its outcome (#12160).

The worker records that outcome in ``set-manifest.json`` before it publishes
the entry to the scheduler, and a scan can land in between.
"""

from __future__ import annotations

import json
import threading

import pytest

from klayout_tools import sim, sim_set, sim_set_runtime
from klayout_tools.sim_batch_observer import current_job_observer
from test_sim_set_shard_grace import _FakeClock, _scheduler
from test_sim_set_stall_retry import _shards, queued_probe  # noqa: F401

_REFUSED = "batch_no_capacity"


def _refused_report(job_id: str) -> dict:
    return {
        "status": "error",
        "corners": [{"diagnostics": [{"code": _REFUSED}]}],
        "environment": {"remote": {"job_id": job_id}},
    }


@pytest.mark.usefixtures("queued_probe")
@pytest.mark.parametrize("reported", [False, True], ids=["raised", "reported"])
def test_a_scan_before_publication_keeps_the_workers_outcome(
    tmp_path, monkeypatch, reported
):
    """Both ways a member can end on a refusal -- raised, or carried in its
    report -- with a cancelled first attempt and a queued second one. The worker
    is held after recording its outcome while a scan sees that job expired."""
    clock = _FakeClock()
    monkeypatch.setattr(sim_set_runtime.time, "monotonic", clock)
    recorded, publish = threading.Event(), threading.Event()
    jobs = iter(["job-req0.1", "job-req0.2"])

    def run(path, **kwargs):
        job_id = next(jobs)
        current_job_observer().on_job(job_id)
        if reported:
            return _refused_report(job_id)
        raise sim.SimError("capacity wait budget exhausted", code=_REFUSED)

    def run_member(index, tracker):
        return sim_set._run_one(
            index,
            sched.paths[index],
            str(tmp_path / f"member-{index}"),
            run,
            {},
            manifest=sched.manifest,
            capacity_retries=1,
            sleep=lambda _: None,
            tracker=tracker,
            cancel=lambda *_: None,
        )

    sched = _scheduler(tmp_path, clock, members=2, run_member=run_member)
    sched.capacity_retries = 1
    tracker = sched.trackers[0]
    finish = tracker.finish_allocation_records

    def before_publication():
        # ``_worker`` calls this between the member's return and publication.
        recorded.set()
        assert publish.wait(10)
        finish()

    monkeypatch.setattr(tracker, "finish_allocation_records", before_publication)
    try:
        with sched.cond:
            sched._spawn()
        assert recorded.wait(10)
        with sched.cond:
            clock.now += 10.5  # job-req0.2 is past its launch budget
            sched._scan_stalled()
    finally:
        publish.set()
    with sched.cond:
        assert sched.cond.wait_for(lambda: sched.results[0] is not None, 10)

    entry = sched.results[0]
    if reported:
        assert entry["status"] == "error" and entry["error"] is None
        assert entry["report"] is not None
    else:
        assert entry["error"]["code"] == _REFUSED
    assert entry["job_id"] == "job-req0.2"
    assert entry["job_ids"] == ["job-req0.2"]
    assert _shards(entry) == {"job-req0.1": "cancelled", "job-req0.2": "pending"}
    manifest = json.loads((tmp_path / "set-manifest.json").read_text())
    on_disk = manifest["requests"][0]
    assert on_disk["status"] == "error"
    assert on_disk["job_id"] == "job-req0.2"
    assert on_disk["job_ids"] == ["job-req0.2"]
    assert "error_code" not in on_disk

    # The outstanding job still holds its slot, for its own grace window.
    with sched.cond:
        sched._scan_stalled()
        assert sched.pending == [1]
        clock.now += 10.5
        sched._scan_stalled()
    assert sched.results[1]["error"]["code"] == sim_set.NOT_LAUNCHED_CODE
    assert "job-req0.2" in sched.results[1]["error"]["message"]


def test_finalizing_does_not_extend_a_job_list_the_worker_kept(tmp_path):
    """``record_error`` keeps the worker's own list; a later freeze (an
    interrupt, say) merges tracker ids into the row without touching it."""
    manifest = sim_set_runtime._Manifest(
        str(tmp_path / "m.json"), ["a.json"], [str(tmp_path)]
    )
    kept = {"job_id": "job-2", "job_ids": ["job-2"], "error": {"code": _REFUSED}}
    manifest.record_error(0, kept)

    row = manifest.finalize(
        0,
        status="error",
        error_code=sim_set.SET_INTERRUPTED_CODE,
        extra_job_ids=["job-1", "job-2"],
    )

    assert kept["job_ids"] == ["job-2"]
    assert row["job_ids"] == manifest.job_ids(0) == ["job-2", "job-1"]
    assert row["job_id"] is None
