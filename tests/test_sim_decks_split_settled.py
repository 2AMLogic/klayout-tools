"""A split-deck run keeps what it learned about a job, and a slot it must (#9904).

What a read of the fleet shows -- a worker on a job, its end, its cancellation
-- reaches the shard map before anything later in the same command can fail or
read an empty status object, and a job that may still be running keeps its
``max_concurrent_jobs`` slot until the fleet shows it ending. Each case here
removes the status object (or breaks the next step) after the first read.
"""

from __future__ import annotations

import json

import pytest

from klayout_tools import sim
from klayout_tools import sim_batch as sb
from klayout_tools.sim_batch_receipt import write_atomically
from klayout_tools.sim_decks_split_launch import job_may_still_run
from klayout_tools.sim_decks_split_manifest import takes_evidence
from test_sim_batch import _FakeClock
from test_sim_decks_batch_split import _run
from test_sim_decks_split_capacity import _decks_of
from test_sim_decks_split_evidence import (
    _REAL_POLL,
    _poll_after_pickup,
    _two_shards,
    _upload_d0,
)
from test_sim_decks_split_remote_state import _leave_queued
from test_sim_decks_split_submit import _MAP, _entries

_CANCELLED = "batch_job_cancelled"
_DONE = {"state": "done", "exit_code": "0"}


def _states(tmp_path):
    return [entry["state"] for entry in _entries(tmp_path / "out")[1]]


def _fail_download_of(monkeypatch, fleet, deck):
    """The download of the outputs of the job carrying ``deck`` times out."""
    collect = sb.collect_outputs

    def download(config, job_id, local_dir, **kwargs):
        if _decks_of(fleet, job_id) == [deck]:
            raise sb.BatchError("download timed out", code="batch_download_timeout")
        return collect(config, job_id, local_dir, **kwargs)

    monkeypatch.setattr(sb, "collect_outputs", download)


def _poll_job_of(monkeypatch, fleet, deck, status):
    """The real poller on a fake clock; just before it reads the job carrying
    ``deck`` the fleet's status object for it shows ``status``."""
    clock = _FakeClock()

    def poll(config, job_id, **kwargs):
        if _decks_of(fleet, job_id) == [deck]:
            fleet.statuses[job_id] = status
        kwargs.update(sleep=clock.sleep, monotonic=clock.monotonic)
        return _REAL_POLL(config, job_id, **kwargs)

    monkeypatch.setattr(sb, "poll_status", poll)


def _status_vanishes_after_the_first_read(monkeypatch, fleet, deck):
    """The first status read of the job carrying ``deck`` shows what the fleet
    holds; the status object is gone for every later one."""
    read = sb._read_status
    reads: list[str] = []

    def reader(config, job_id, runner, **kwargs):
        if _decks_of(fleet, job_id) == [deck]:
            reads.append(job_id)
            if len(reads) > 1:
                return (
                    {"state": "pending"} if kwargs.get("missing_as_pending") else None
                )
        return read(config, job_id, runner, **kwargs)

    monkeypatch.setattr(sb, "_read_status", reader)


def test_a_bare_file_name_is_written_in_the_working_directory(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    write_atomically(_MAP, {"shards": []})
    assert json.loads((tmp_path / _MAP).read_text()) == {"shards": []}
    assert [path.name for path in tmp_path.iterdir()] == [_MAP]


def test_attach_from_inside_the_output_directory_records_what_it_saw(
    tmp_path, monkeypatch
):
    request, fleet, _, attempts, ids = _leave_queued(tmp_path, monkeypatch, "submitted")
    fleet.statuses[ids[0]] = _DONE
    monkeypatch.chdir(tmp_path / "out")

    # The map is named by its bare file name, so its directory is the working one.
    report = _run(tmp_path, request, attach_job_id=_MAP, collect_partial=True)

    assert report["environment"]["remote"]["shards"][0]["state"] == "collected"
    assert _states(tmp_path) == ["collected", "collected", "pending"]
    fleet.statuses.pop(ids[0])
    attempts.clear()
    _run(tmp_path, request, submit_only=True)
    assert attempts == {ids[2]: 1}


def test_a_failed_download_does_not_lose_what_the_poll_saw(tmp_path, monkeypatch):
    request, fleet, _, attempts, ids = _leave_queued(tmp_path, monkeypatch, "submitted")
    # Shard 0 is queued when the attach first reads it. Its poll then finds the
    # job done, and the download of its outputs times out.
    _poll_after_pickup(monkeypatch, fleet, {ids[0]: _DONE})
    _fail_download_of(monkeypatch, fleet, "d0")

    with pytest.raises(sim.SimError) as failed:
        _run(tmp_path, request, attach_job_id=str(tmp_path / "out" / _MAP))

    assert failed.value.code == "batch_download_timeout"
    assert _states(tmp_path)[0] == "launched"
    # The map holds the evidence: no later submit launches that job again.
    fleet.statuses.pop(ids[0], None)
    attempts.clear()
    try:
        _run(tmp_path, request, submit_only=True)
    except sim.SimError as exc:
        assert exc.code == sb.BATCH_CONCURRENCY_CAP_CODE
    assert ids[0] not in attempts


@pytest.mark.parametrize("mode", ["blocking", "submit-only"])
@pytest.mark.parametrize("state", ["cancelled", "done"])
def test_an_empty_read_cannot_undo_what_an_upload_error_recovery_saw(
    tmp_path, monkeypatch, mode, state
):
    request, fleet, _, attempts = _two_shards(tmp_path, monkeypatch)
    # d0's upload reaches the fleet and reports an error; the recovery read
    # finds the job cancelled (or done), and its status object is gone after.
    _upload_d0(monkeypatch, fleet, reaches_fleet=True, state=state)
    _status_vanishes_after_the_first_read(monkeypatch, fleet, "d0")

    if mode == "blocking":
        report = _run(tmp_path, request)
        statuses = [unit["status"] for unit in report["units"]]
        assert statuses == (["error", "pass"] if state == "cancelled" else ["pass"] * 2)
        if state == "cancelled":
            assert report["units"][0]["diagnostics"][0]["code"] == _CANCELLED
    elif state == "cancelled":
        with pytest.raises(sim.SimError) as stopped:
            _run(tmp_path, request, submit_only=True)
        assert stopped.value.code == _CANCELLED
    else:
        _run(tmp_path, request, submit_only=True)

    ids = [entry["job_id"] for entry in _entries(tmp_path / "out")[1]]
    # d0 is never launched: its slot is free for d1, whose job is.
    assert attempts == {ids[1]: 1}
    first = {"cancelled": "cancelled", "done": "collected"}[state]
    assert _states(tmp_path) == [
        first if mode == "blocking" or state == "cancelled" else "launched",
        "collected" if mode == "blocking" else "launched",
    ]


def test_a_poll_that_cannot_classify_an_accepted_job_keeps_its_slot(
    tmp_path, monkeypatch
):
    request, fleet, calls, attempts = _two_shards(tmp_path, monkeypatch)
    # The launch is accepted and the fleet says d0 is pending: not a state the
    # poller knows, so it raises. Nothing shows that d0 ended.
    _poll_job_of(monkeypatch, fleet, "d0", {"state": "pending"})

    report = _run(tmp_path, request)

    # d1 is not started while d0 may still run, so both decks report an error.
    assert [unit["status"] for unit in report["units"]] == ["error", "error"]
    codes = [unit["diagnostics"][0]["code"] for unit in report["units"]]
    assert codes[1] == sb.BATCH_CONCURRENCY_CAP_CODE
    assert codes[0] != sb.BATCH_CONCURRENCY_CAP_CODE
    assert calls.count("submit") == 1
    assert _states(tmp_path) == ["launched", "pending"]
    ids = [entry["job_id"] for entry in _entries(tmp_path / "out")[1]]
    assert attempts == {ids[0]: 1}

    # d1 follows once d0 has finished, under the id its map entry already held.
    fleet.statuses[ids[0]] = _DONE
    receipt = _run(tmp_path, request, submit_only=True)
    assert [shard["job_id"] for shard in receipt["shards"]] == ids
    assert attempts == {ids[0]: 1, ids[1]: 1}


def test_a_failed_download_of_a_finished_job_frees_its_slot(tmp_path, monkeypatch):
    request, fleet, calls, attempts = _two_shards(tmp_path, monkeypatch)
    # The poll proved d0 done before the download failed: nothing of it runs.
    _poll_job_of(monkeypatch, fleet, "d0", _DONE)
    _fail_download_of(monkeypatch, fleet, "d0")

    report = _run(tmp_path, request)

    assert [unit["status"] for unit in report["units"]] == ["error", "pass"]
    assert report["units"][0]["diagnostics"][0]["code"] == "batch_download_timeout"
    ids = [entry["job_id"] for entry in _entries(tmp_path / "out")[1]]
    assert attempts == {ids[0]: 1, ids[1]: 1} and calls.count("submit") == 2


def test_a_collected_job_stops_holding_a_launch_slot(tmp_path, monkeypatch):
    request, fleet, _, attempts = _two_shards(tmp_path, monkeypatch)
    fleet.status = {"state": "running"}
    with pytest.raises(sim.SimError) as full:
        _run(tmp_path, request, submit_only=True)
    assert full.value.code == sb.BATCH_CONCURRENCY_CAP_CODE
    assert _states(tmp_path) == ["launched", "pending"]
    ids = [entry["job_id"] for entry in _entries(tmp_path / "out")[1]]

    # d0 ends and a partial attach collects it while d1 awaits its submission.
    fleet.statuses[ids[0]] = _DONE
    report = _run(
        tmp_path,
        request,
        attach_job_id=str(tmp_path / "out" / _MAP),
        collect_partial=True,
    )
    assert report["units"][0]["status"] == "pass"
    assert _states(tmp_path) == ["collected", "pending"]

    # The collected job's status object goes away. Its slot stays free.
    fleet.statuses.pop(ids[0])
    fleet.launched.discard(ids[0])
    receipt = _run(tmp_path, request, submit_only=True)
    assert [shard["state"] for shard in receipt["shards"]] == ["collected", "launched"]
    assert attempts == {ids[0]: 1, ids[1]: 1}


@pytest.mark.parametrize(
    ("phases", "polled", "expected"),
    [
        ([], [], False),
        (["cancelled"], [], False),
        (["launching"], [], True),
        (["launching", "launch_refused"], [], False),
        (["launching", "launch_not_started"], [], False),
        (["launching", "launched"], [], True),
        (["launching", "launched"], ["pending"], True),
        (["launching", "launched"], ["running"], True),
        (["launching", "launched"], ["running", "done"], False),
        (["launching", "launched"], ["failed"], False),
        (["launching", "launched"], ["cancelled"], False),
    ],
)
def test_job_may_still_run_until_the_fleet_shows_it_ending(phases, polled, expected):
    assert job_may_still_run(phases, polled) is expected


@pytest.mark.parametrize(
    ("current", "state", "expected"),
    [
        ("pending", "launched", True),
        ("submitted", "cancelled", True),
        ("launching", "collected", True),
        ("launched", "collected", True),
        ("launched", "launched", False),
        ("launched", "cancelled", False),
        ("cancelled", "collected", False),
        ("collected", "collected", False),
        ("failed", "collected", False),
    ],
)
def test_the_map_takes_evidence_only_where_it_is_still_open(current, state, expected):
    assert takes_evidence(current, state) is expected
