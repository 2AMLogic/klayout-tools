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
#: The map state an attach leaves a shard in, by the fleet state its poll read.
_RECORDED = {"done": "collected", "cancelled": "cancelled", "running": "launched"}
#: The real poller, captured before any test patches ``sb.poll_status``.
_REAL_POLL = sb.poll_status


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
    assert entries[0]["state"] == _RECORDED[state]
    # Shard 1 was collected by the same attach; shard 2 was never shown.
    assert [entry["state"] for entry in entries[1:]] == ["collected", "pending"]

    fleet.statuses.pop(ids[0], None)
    try:
        _run(tmp_path, request, submit_only=True)
    except sim.SimError as exc:
        assert exc.code in (_CANCELLED, sb.BATCH_CONCURRENCY_CAP_CODE)
    assert ids[0] not in attempts and calls.count("submit") <= 1


def test_attach_leaves_an_unobserved_shard_alone(tmp_path, monkeypatch):
    request, fleet, _, _, ids = _leave_queued(tmp_path, monkeypatch, "submitted")
    before = _entries(tmp_path / "out")[1]
    fleet.statuses.pop(ids[0], None)
    _run(
        tmp_path,
        request,
        attach_job_id=str(tmp_path / "out" / _MAP),
        collect_partial=True,
    )
    after = _entries(tmp_path / "out")[1]
    assert [after[0], after[2]] == [before[0], before[2]]  # never shown a worker
    assert after[1]["state"] == "collected" and before[1]["state"] == "launched"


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


def _poll_after_pickup(monkeypatch, fleet, statuses):
    """The real poller on a fake clock. Just before it first reads a job in
    ``statuses``, the fleet's status object for that job appears -- so a read
    made earlier still finds the job queued."""
    clock = _FakeClock()

    def poll(config, job_id, **kwargs):
        if job_id in statuses:
            fleet.statuses[job_id] = statuses[job_id]
        kwargs.update(sleep=clock.sleep, monotonic=clock.monotonic)
        return _REAL_POLL(config, job_id, **kwargs)

    monkeypatch.setattr(sb, "poll_status", poll)


@pytest.mark.parametrize("state", ["done", "running", "cancelled"])
def test_plain_attach_records_what_its_collection_poll_saw(
    tmp_path, monkeypatch, state
):
    request, fleet, calls, attempts, ids = _leave_queued(
        tmp_path, monkeypatch, "submitted"
    )
    # The attach's first read finds shard 0 queued; by the time its collector
    # polls, a worker has the job (or the fleet cancelled it).
    seen = {"state": state, "exit_code": "0"}
    _poll_after_pickup(monkeypatch, fleet, {ids[0]: seen})

    report = _run(tmp_path, request, attach_job_id=str(tmp_path / "out" / _MAP))

    unit = report["units"][0]
    assert unit["status"] == ("pass" if state == "done" else "error")
    if state != "done":
        assert unit["diagnostics"][0]["code"] == (
            _CANCELLED if state == "cancelled" else "batch_poll_timeout"
        )
    _, entries = _entries(tmp_path / "out")
    assert entries[0]["state"] == _RECORDED[state]

    # The map has the evidence, so a status object that has since gone cannot
    # make the job eligible for another launch.
    fleet.statuses.pop(ids[0], None)
    attempts.clear()
    calls.clear()
    try:
        _run(tmp_path, request, submit_only=True)
    except sim.SimError as exc:
        assert exc.code in (_CANCELLED, sb.BATCH_CONCURRENCY_CAP_CODE)
    assert ids[0] not in attempts


def test_an_attach_whose_poll_saw_no_worker_leaves_the_map_alone(tmp_path, monkeypatch):
    request, fleet, _, _, _ = _leave_queued(tmp_path, monkeypatch, "submitted")
    before = _entries(tmp_path / "out")[1]
    # Shard 0 stays queued for the whole poll: it ends on the provisioning
    # slack with no status ever read.
    _poll_after_pickup(monkeypatch, fleet, {})

    report = _run(tmp_path, request, attach_job_id=str(tmp_path / "out" / _MAP))

    assert report["units"][0]["diagnostics"][0]["code"] == "batch_poll_timeout"
    after = _entries(tmp_path / "out")[1]
    assert [after[0], after[2]] == [before[0], before[2]]  # never shown a worker
    assert after[1]["state"] == "collected"


def _upload_d0(monkeypatch, fleet, *, reaches_fleet, state=None, hide=False):
    """d0's upload call raises. With ``reaches_fleet`` the job was uploaded
    anyway -- only the acknowledgement was lost -- and the fleet then shows it
    ``state``; with ``hide`` the client cannot read its status object.
    Returns the real status reader."""
    submit = sb.submit_job

    def upload(config, job_id, spec):
        if _staged_ids(spec) != ["d0"]:
            return submit(config, job_id, spec)
        if reaches_fleet:
            submit(config, job_id, spec)
            if state is not None:
                fleet.statuses[job_id] = {"state": state}
        raise sb.BatchError("upload failed", code="batch_submit_failed")

    monkeypatch.setattr(sb, "submit_job", upload)
    read = sb._read_status

    def reader(config, job_id, runner, **kwargs):
        if hide and _decks_of(fleet, job_id) == ["d0"]:
            return None
        return read(config, job_id, runner, **kwargs)

    monkeypatch.setattr(sb, "_read_status", reader)
    return read


def _two_shards(tmp_path, monkeypatch):
    fleet, calls = _install(monkeypatch)
    request = _request(
        tmp_path, count=2, max_units_per_job=1, max_concurrent_jobs=1, capacity_wait_s=0
    )
    attempts = _refusing_launches(monkeypatch, fleet, _FakeClock(), lambda *_: False)
    return request, fleet, calls, attempts


def test_blocking_run_keeps_the_slot_of_a_job_whose_poll_ran_out(tmp_path, monkeypatch):
    request, fleet, calls, attempts = _two_shards(tmp_path, monkeypatch)
    submit = sb.submit_job

    def upload(config, job_id, spec):
        submit(config, job_id, spec)
        if _staged_ids(spec) == ["d0"]:
            fleet.statuses[job_id] = {"state": "running"}

    monkeypatch.setattr(sb, "submit_job", upload)
    _poll_after_pickup(monkeypatch, fleet, {})

    report = _run(tmp_path, request)

    # d0's job was still running when the poller's deadline passed: it holds
    # the only slot, so d1 is neither uploaded nor launched.
    assert [u["diagnostics"][0]["code"] for u in report["units"]] == [
        "batch_poll_timeout",
        sb.BATCH_CONCURRENCY_CAP_CODE,
    ]
    assert attempts == {} and calls.count("submit") == 1
    _, entries = _entries(tmp_path / "out")
    assert [entry["state"] for entry in entries] == ["launched", "pending"]
    ids = [entry["job_id"] for entry in entries]

    # The same holds on a retry, until the first job has finished.
    with pytest.raises(sim.SimError) as full:
        _run(tmp_path, request, submit_only=True)
    assert full.value.code == sb.BATCH_CONCURRENCY_CAP_CODE
    assert attempts == {} and calls.count("submit") == 1
    fleet.statuses[ids[0]] = {"state": "done", "exit_code": "0"}
    receipt = _run(tmp_path, request, submit_only=True)
    assert [shard["job_id"] for shard in receipt["shards"]] == ids
    assert attempts == {ids[1]: 1}


@pytest.mark.parametrize("mode", ["blocking", "submit-only"])
def test_a_job_the_fleet_has_keeps_its_slot_when_its_upload_reports_an_error(
    tmp_path, monkeypatch, mode
):
    request, fleet, calls, attempts = _two_shards(tmp_path, monkeypatch)
    _upload_d0(monkeypatch, fleet, reaches_fleet=True, state="running")
    _poll_after_pickup(monkeypatch, fleet, {})

    if mode == "blocking":
        report = _run(tmp_path, request)
        assert [u["diagnostics"][0]["code"] for u in report["units"]] == [
            "batch_poll_timeout",
            sb.BATCH_CONCURRENCY_CAP_CODE,
        ]
    else:
        with pytest.raises(sim.SimError) as full:
            _run(tmp_path, request, submit_only=True)
        assert full.value.code == sb.BATCH_CONCURRENCY_CAP_CODE

    # The fleet already runs d0: it is not uploaded again, nothing is
    # launched for it, and d1 waits for the slot.
    assert attempts == {} and calls.count("submit") == 1
    _, entries = _entries(tmp_path / "out")
    assert [entry["state"] for entry in entries] == ["launched", "pending"]


@pytest.mark.parametrize("state", ["done", "cancelled"])
def test_an_upload_error_for_a_job_that_already_ended_is_not_retried(
    tmp_path, monkeypatch, state
):
    request, fleet, calls, attempts = _two_shards(tmp_path, monkeypatch)
    _upload_d0(monkeypatch, fleet, reaches_fleet=True, state=state)

    if state == "cancelled":
        with pytest.raises(sim.SimError) as stopped:
            _run(tmp_path, request, submit_only=True)
        assert stopped.value.code == _CANCELLED
    else:
        _run(tmp_path, request, submit_only=True)

    _, entries = _entries(tmp_path / "out")
    assert [entry["state"] for entry in entries] == [
        "cancelled" if state == "cancelled" else "launched",
        "launched",
    ]
    # d0 is uploaded once and gets no launch command; its slot is free for d1.
    assert attempts == {entries[1]["job_id"]: 1} and calls.count("submit") == 2


@pytest.mark.parametrize("mode", ["blocking", "submit-only"])
def test_an_upload_that_failed_for_certain_frees_its_slot(tmp_path, monkeypatch, mode):
    request, fleet, calls, attempts = _two_shards(tmp_path, monkeypatch)
    _upload_d0(monkeypatch, fleet, reaches_fleet=False)

    if mode == "blocking":
        report = _run(tmp_path, request)
        assert [u["status"] for u in report["units"]] == ["error", "pass"]
    else:
        with pytest.raises(sim.SimError) as failed:
            _run(tmp_path, request, submit_only=True)
        assert failed.value.code == "batch_submit_failed"

    _, entries = _entries(tmp_path / "out")
    assert entries[0]["state"] == "pending"
    assert attempts == {entries[1]["job_id"]: 1} and calls.count("submit") == 1


@pytest.mark.parametrize("mode", ["blocking", "submit-only"])
def test_an_upload_error_with_an_unreadable_status_keeps_the_slot(
    tmp_path, monkeypatch, mode
):
    request, fleet, calls, attempts = _two_shards(tmp_path, monkeypatch)
    read = _upload_d0(
        monkeypatch, fleet, reaches_fleet=True, state="running", hide=True
    )

    if mode == "blocking":
        report = _run(tmp_path, request)
        assert [u["diagnostics"][0]["code"] for u in report["units"]] == [
            "batch_shard_status_unknown",
            sb.BATCH_CONCURRENCY_CAP_CODE,
        ]
    else:
        with pytest.raises(sim.SimError) as unknown:
            _run(tmp_path, request, submit_only=True)
        assert unknown.value.code == "batch_shard_status_unknown"

    assert attempts == {} and calls.count("submit") == 1
    _, entries = _entries(tmp_path / "out")
    assert [entry["state"] for entry in entries] == ["pending", "pending"]
    ids = [entry["job_id"] for entry in entries]

    # Once the status can be read, d0 is known to run: it is recorded as
    # launched, never uploaded or launched again, and d1 follows it.
    monkeypatch.setattr(sb, "_read_status", read)
    fleet.statuses[ids[0]] = {"state": "done", "exit_code": "0"}
    receipt = _run(tmp_path, request, submit_only=True)
    assert [shard["job_id"] for shard in receipt["shards"]] == ids
    assert attempts == {ids[1]: 1} and calls.count("submit") == 2
