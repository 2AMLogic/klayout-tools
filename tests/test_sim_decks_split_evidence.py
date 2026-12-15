"""What a status read proves about a split-deck job outlives the read (#9904).

A worker that picked a job up, finished it or had it cancelled must not be
launched again because a later read of its status object came back empty, and
a shard whose status cannot be read keeps its fleet slot until it is known.
"""

from __future__ import annotations

import threading

import pytest

from helpers.subprocess_fakes import fake_completed
from klayout_tools import sim
from klayout_tools import sim_batch as sb
from klayout_tools.sim_decks_split_launch import LaunchSlots
from test_sim_batch import _FakeClock
from test_sim_decks_batch_split import _request, _run, _staged_ids
from test_sim_decks_split_capacity import (
    _REAL_LAUNCH_JOB,
    _decks_of,
    _refusing_launches,
)
from test_sim_decks_split_remote_state import _leave_queued
from test_sim_decks_split_submit import _MAP, _entries, _install

_CANCELLED = "batch_job_cancelled"


def _unreadable_once(monkeypatch, job_id, later):
    """``job_id``'s first status read is unreadable and its next ones show
    ``later``; returns the real reader and the number of reads so far."""
    read = sb._read_status
    reads = []

    def flaky(config, jid, runner, **kwargs):
        if jid != job_id:
            return read(config, jid, runner, **kwargs)
        reads.append(jid)
        return None if len(reads) == 1 else {"state": later}

    monkeypatch.setattr(sb, "_read_status", flaky)
    return read, reads


@pytest.mark.parametrize("state", ["done", "cancelled", "running"])
def test_a_slot_check_that_resolves_an_unreadable_status_is_recorded(
    tmp_path, monkeypatch, state
):
    request, fleet, calls, attempts, ids = _leave_queued(
        tmp_path, monkeypatch, "submitted"
    )
    read, reads = _unreadable_once(monkeypatch, ids[0], state)
    code = {"cancelled": _CANCELLED, "running": sb.BATCH_CONCURRENCY_CAP_CODE}.get(
        state
    )

    if code is None:
        receipt = _run(tmp_path, request, submit_only=True)
        assert [shard["job_id"] for shard in receipt["shards"]] == ids
    else:
        with pytest.raises(sim.SimError) as incomplete:
            _run(tmp_path, request, submit_only=True)
        # The earlier unreadable status is not the command's result any more.
        assert incomplete.value.code == code
        assert "could not determine fleet status" not in str(incomplete.value)
    assert len(reads) == 2
    _, entries = _entries(tmp_path / "out")
    assert [entry["state"] for entry in entries] == [
        "cancelled" if state == "cancelled" else "launched",
        "launched",
        "pending" if state == "running" else "launched",
    ]
    assert attempts == ({} if state == "running" else {ids[2]: 1})

    # The evidence is in the map, so an empty status object cannot undo it.
    monkeypatch.setattr(sb, "_read_status", read)
    fleet.statuses.pop(ids[0], None)
    attempts.clear()
    try:
        _run(tmp_path, request, submit_only=True)
    except sim.SimError as exc:
        assert exc.code in (_CANCELLED, sb.BATCH_CONCURRENCY_CAP_CODE)
    assert ids[0] not in attempts
    assert calls.count("submit") == (0 if state == "running" else 1)


@pytest.mark.parametrize("phase", ["submitted", "pending"])
@pytest.mark.parametrize("state", ["done", "cancelled", "running"])
def test_attach_records_the_workers_pickup_or_cancellation(
    tmp_path, monkeypatch, phase, state
):
    request, fleet, calls, attempts, ids = _leave_queued(tmp_path, monkeypatch, phase)
    fleet.statuses[ids[0]] = {"state": state}
    path = str(tmp_path / "out" / _MAP)

    report = _run(tmp_path, request, attach_job_id=path, collect_partial=True)

    shard0 = report["environment"]["remote"]["shards"][0]["state"]
    assert (
        shard0
        == {"done": "collected", "cancelled": "failed", "running": "running"}[state]
    )
    _, entries = _entries(tmp_path / "out")
    assert entries[0]["state"] == ("cancelled" if state == "cancelled" else "launched")
    # Shards the fleet never showed anything for stay as they were.
    assert [entry["state"] for entry in entries[1:]] == ["launched", "pending"]

    fleet.statuses.pop(ids[0], None)
    try:
        _run(tmp_path, request, submit_only=True)
    except sim.SimError as exc:
        assert exc.code in (_CANCELLED, sb.BATCH_CONCURRENCY_CAP_CODE)
    assert ids[0] not in attempts and calls.count("submit") <= 1


def test_attach_leaves_an_unobserved_shard_alone(tmp_path, monkeypatch):
    request, fleet, _, _, ids = _leave_queued(tmp_path, monkeypatch, "submitted")
    before = (tmp_path / "out" / _MAP).read_text()
    fleet.statuses.pop(ids[0], None)
    _run(
        tmp_path,
        request,
        attach_job_id=str(tmp_path / "out" / _MAP),
        collect_partial=True,
    )
    assert (tmp_path / "out" / _MAP).read_text() == before


def _pick_up_d0_and_hide_its_status(monkeypatch, fleet):
    """The fleet runs ``d0``'s job as soon as it is uploaded; the client then
    cannot read that job's status."""
    submit = sb.submit_job

    def upload(config, job_id, spec):
        submit(config, job_id, spec)
        if _staged_ids(spec) == ["d0"]:
            fleet.statuses[job_id] = {"state": "running"}

    monkeypatch.setattr(sb, "submit_job", upload)
    read = sb._read_status

    def hidden(config, job_id, runner, **kwargs):
        if _decks_of(fleet, job_id) == ["d0"]:
            return None
        return read(config, job_id, runner, **kwargs)

    monkeypatch.setattr(sb, "_read_status", hidden)
    return read


def test_blocking_run_keeps_the_slot_of_a_shard_with_unreadable_status(
    tmp_path, monkeypatch
):
    fleet, calls = _install(monkeypatch)
    request = _request(
        tmp_path, count=2, max_units_per_job=1, max_concurrent_jobs=1, capacity_wait_s=0
    )
    read = _pick_up_d0_and_hide_its_status(monkeypatch, fleet)
    attempts = _refusing_launches(monkeypatch, fleet, _FakeClock(), lambda *_: False)

    report = _run(tmp_path, request)

    # Shard 0 may still be running and holds the only slot: shard 1 gets no
    # launch command, and is not uploaded either.
    assert attempts == {} and calls.count("submit") == 1
    assert [u["diagnostics"][0]["code"] for u in report["units"]] == [
        "batch_shard_status_unknown",
        sb.BATCH_CONCURRENCY_CAP_CODE,
    ]
    assert "--submit-only" in report["units"][1]["diagnostics"][0]["message"]
    assert report["status"] == "error"
    _, entries = _entries(tmp_path / "out")
    assert [entry["state"] for entry in entries] == ["submitted", "pending"]
    ids = [entry["job_id"] for entry in entries]
    assert set(fleet.specs) == {ids[0]}

    # The deferred shard launches later under the id the map already holds.
    monkeypatch.setattr(sb, "_read_status", read)
    fleet.statuses[ids[0]] = {"state": "done"}
    receipt = _run(tmp_path, request, submit_only=True)
    assert [shard["job_id"] for shard in receipt["shards"]] == ids
    assert attempts == {ids[1]: 1} and set(fleet.specs) == set(ids)


def test_blocking_run_keeps_the_slot_of_a_launch_with_an_unknown_outcome(
    tmp_path, monkeypatch
):
    fleet, calls = _install(monkeypatch)
    request = _request(
        tmp_path, count=2, max_units_per_job=1, max_concurrent_jobs=1, capacity_wait_s=0
    )
    launches = []

    def run(argv, _timeout_s):
        if "launch" in argv and "--apply" in argv:
            launches.append(argv[argv.index("--job") + 1])
            return fake_completed(returncode=1, stderr="provision script crashed")
        return sb._run_subprocess(argv, _timeout_s)

    monkeypatch.setattr(
        sb,
        "launch_job",
        lambda config, job_id, **kw: _REAL_LAUNCH_JOB(config, job_id, runner=run, **kw),
    )

    report = _run(tmp_path, request)

    # The launch command ran and failed in a way that does not say whether a
    # worker started, so its slot is not handed to the next shard.
    assert len(launches) == 1 and calls.count("submit") == 1
    codes = [u["diagnostics"][0]["code"] for u in report["units"]]
    assert codes[1] == sb.BATCH_CONCURRENCY_CAP_CODE
    assert [e["state"] for e in _entries(tmp_path / "out")[1]] == [
        "launching",
        "pending",
    ]


def test_a_shard_that_failed_for_certain_frees_its_slot(tmp_path, monkeypatch):
    fleet, calls = _install(monkeypatch)
    request = _request(
        tmp_path, count=2, max_units_per_job=1, max_concurrent_jobs=1, capacity_wait_s=0
    )
    submit = sb.submit_job

    def upload(config, job_id, spec):
        if _staged_ids(spec) == ["d0"]:
            raise sb.BatchError("boom", code="batch_submit_failed")
        submit(config, job_id, spec)

    monkeypatch.setattr(sb, "submit_job", upload)
    report = _run(tmp_path, request)
    assert [u["status"] for u in report["units"]] == ["error", "pass"]
    assert calls.count("submit") == 1 and len(fleet.launched) == 1


def test_slots_reserved_by_unknown_shards_are_not_handed_out():
    slots = LaunchSlots(1)
    assert slots.enter()
    slots.leave(keep=True)
    assert not slots.enter()  # nothing left that could free the slot

    slots = LaunchSlots(2)
    assert slots.enter() and slots.enter()
    slots.leave(keep=True)  # reserved
    admitted = []
    waiter = threading.Thread(target=lambda: admitted.append(slots.enter()))
    waiter.start()
    waiter.join(timeout=0.2)
    assert waiter.is_alive() and not admitted  # waits for the other shard
    slots.leave(keep=False)
    waiter.join(timeout=5)
    assert admitted == [True]
