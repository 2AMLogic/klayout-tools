"""Client-observed phases of deck-list batch jobs (issue #10521)."""

from __future__ import annotations

from collections import defaultdict

import pytest

from helpers.batch_memory_fakes import CLIENT_TIMESTAMP_FIELDS
from klayout_tools import sim_batch as sb
from klayout_tools import sim_decks_reattach
from test_sim_batch import _fake_clock
from test_sim_decks_batch_split import _request, _run
from test_sim_decks_capacity_provenance import _fleet


@pytest.mark.parametrize("split", [False, True], ids=["one-job", "shards"])
@pytest.mark.parametrize("attach", [False, True], ids=["submit", "attach"])
@pytest.mark.parametrize("outcome", ["success", "recovery", "poll-timeout"])
def test_report_times_the_phases_this_client_observed(
    tmp_path, monkeypatch, split, attach, outcome
):
    status = {"state": "failed", "exit_code": "1"} if outcome == "recovery" else None
    fleet, _ = _fleet(monkeypatch, status=status)
    # Serial shards give each job a distinct, predictable interval on the clock.
    request = _request(
        tmp_path, count=2, max_units_per_job=1 if split else 2, max_concurrent_jobs=1
    )
    attach_id = None
    if attach:
        _run(tmp_path, request)
        attach_id = (
            str(tmp_path / "out" / sb.BATCH_SHARDS_FILENAME)
            if split
            else next(iter(fleet.specs))
        )

    if outcome == "poll-timeout":

        def timed_out(*args, **kwargs):
            raise sb.BatchPollTimeout("poll budget expired", last_state="running")

        monkeypatch.setattr(sb, "poll_status", timed_out)
        # The job has ended by the slot check, so the next shard gets its turn.
        monkeypatch.setattr(sim_decks_reattach, "may_still_run", lambda *args: False)

    # The wall clock advances during each transport call, including a failed
    # job's recovery download. Stamping on the wrong side changes the value.
    tick = _fake_clock()
    current = tick()
    monkeypatch.setattr(sb, "_utc_now", lambda: current)

    intervals = defaultdict(dict)

    def time_call(name):
        call = getattr(sb, name)

        def measured(config, job_id, *args, **kwargs):
            nonlocal current
            start = current
            try:
                return call(config, job_id, *args, **kwargs)
            finally:
                current = tick()
                intervals[job_id][name] = (start, current)

        return measured

    for name in ("submit_job", "launch_job", "poll_status", "collect_outputs"):
        monkeypatch.setattr(sb, name, time_call(name))

    report = _run(tmp_path, request, attach_job_id=attach_id)
    assert report["status"] == ("error" if outcome == "poll-timeout" else "pass")
    remote = report["environment"]["remote"]
    if split:
        assert set(CLIENT_TIMESTAMP_FIELDS).isdisjoint(remote)
        assert all(
            set(CLIENT_TIMESTAMP_FIELDS).isdisjoint(shard) for shard in remote["shards"]
        )
    jobs = [shard["remote"] for shard in remote["shards"]] if split else [remote]
    assert len(jobs) == (2 if split else 1)
    for job in jobs:
        calls = intervals[job["job_id"]]
        assert [job[field] for field in CLIENT_TIMESTAMP_FIELDS] == [
            None if attach else calls["submit_job"][0],
            None if attach else calls["launch_job"][1],
            None if outcome == "poll-timeout" else calls["poll_status"][1],
            calls["collect_outputs"][1] if outcome == "success" else None,
        ]


def test_refused_shards_keep_their_existing_remote_block(tmp_path, monkeypatch):
    _fleet(monkeypatch, refusals=1)
    request = _request(tmp_path, count=2, max_units_per_job=1, capacity_retries=0)
    report = _run(tmp_path, request)
    for shard in report["environment"]["remote"]["shards"]:
        assert shard["state"] == "failed"
        assert set(CLIENT_TIMESTAMP_FIELDS).isdisjoint(shard["remote"])


def test_split_download_failure_keeps_observed_terminal_time(tmp_path, monkeypatch):
    fleet, _ = _fleet(monkeypatch)
    fleet.fail_collect = True
    monkeypatch.setattr(sb, "_utc_now", _fake_clock())
    report = _run(tmp_path, _request(tmp_path, count=2, max_units_per_job=1))
    for shard in report["environment"]["remote"]["shards"]:
        assert shard["state"] == "failed"
        own = shard["remote"]
        assert (
            own["client_submitted_at"]
            <= own["client_launched_at"]
            <= own["client_status_terminal_at"]
        )
        assert own["client_collected_at"] is None


def test_partial_attach_keeps_the_terminal_read_when_a_job_disappears(
    tmp_path, monkeypatch
):
    fleet, _ = _fleet(monkeypatch)
    request = _request(tmp_path, count=2, max_units_per_job=1, max_concurrent_jobs=1)
    _run(tmp_path, request)
    monkeypatch.setattr(
        sb, "_read_status", lambda config, job_id, runner: fleet.poll(config, job_id)
    )
    monkeypatch.setattr(sb, "job_exists", lambda config, job_id: False)
    monkeypatch.setattr(sb, "_utc_now", _fake_clock())
    report = _run(
        tmp_path,
        request,
        attach_job_id=str(tmp_path / "out" / sb.BATCH_SHARDS_FILENAME),
        collect_partial=True,
    )
    expected = _fake_clock()
    for shard in report["environment"]["remote"]["shards"]:
        assert shard["state"] == "failed"
        assert [shard["remote"][field] for field in CLIENT_TIMESTAMP_FIELDS] == [
            None,
            None,
            expected(),
            None,
        ]
