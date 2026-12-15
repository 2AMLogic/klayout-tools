"""A worker can pick up a queued split-deck job between client invocations."""

import subprocess

import pytest

from helpers.subprocess_fakes import fake_completed
from klayout_tools import sim
from klayout_tools import sim_batch as sb
from test_sim_batch import _FakeClock, _FakeRunner
from test_sim_decks_batch_split import _request, _run, _staged_ids
from test_sim_decks_split_capacity import _refuse_shard, _refusing_launches
from test_sim_decks_split_submit import _MAP, _entries, _install


def _leave_queued(tmp_path, monkeypatch, phase):
    fleet, calls = _install(monkeypatch)
    fleet.status = {"state": "running"}
    request = _request(
        tmp_path, count=3, max_units_per_job=1, max_concurrent_jobs=1, capacity_wait_s=0
    )
    submit = sb.submit_job

    def lose_ack(config, job_id, spec):
        submit(config, job_id, spec)
        if _staged_ids(spec) == ["d0"]:
            raise sb.BatchError("upload acknowledgement lost")

    if phase == "pending":
        monkeypatch.setattr(sb, "submit_job", lose_ack)
    attempts = _refusing_launches(
        monkeypatch, fleet, _FakeClock(), _refuse_shard(fleet, ["d0"], 1)
    )
    with pytest.raises(sim.SimError):
        _run(tmp_path, request, submit_only=True)
    _, entries = _entries(tmp_path / "out")
    assert [entry["state"] for entry in entries] == [phase, "launched", "pending"]
    ids = [entry["job_id"] for entry in entries]
    assert set(fleet.specs) == set(ids[:2])
    fleet.statuses[ids[1]] = {"state": "done", "exit_code": "0"}
    monkeypatch.setattr(sb, "submit_job", submit)
    calls.clear()
    attempts.clear()
    return request, fleet, calls, attempts, ids


@pytest.mark.parametrize("phase", ["submitted", "pending"])
@pytest.mark.parametrize(
    "state", ["running", "interrupted", "done", "failed", "timeout", "cancelled"]
)
def test_retry_uses_the_workers_status_before_admitting_shards(
    tmp_path, monkeypatch, phase, state
):
    request, fleet, calls, attempts, ids = _leave_queued(tmp_path, monkeypatch, phase)
    fleet.statuses[ids[0]] = {"state": state}

    if state in ("running", "interrupted"):
        with pytest.raises(sim.SimError, match="no free launch slots") as denied:
            _run(tmp_path, request, submit_only=True)
        assert denied.value.code == sb.BATCH_CONCURRENCY_CAP_CODE
        assert _entries(tmp_path / "out")[1][0]["state"] == "launched"
        assert attempts == {} and calls == []
        fleet.statuses[ids[0]] = {"state": "done"}

    if state == "cancelled":
        with pytest.raises(sim.SimError, match=ids[0]) as cancelled:
            _run(tmp_path, request, submit_only=True)
        assert cancelled.value.code == "batch_job_cancelled"
        assert "re-run the same --submit-only" not in str(cancelled.value)
        # A later missing status cannot make a known cancellation eligible again.
        del fleet.statuses[ids[0]]
        with pytest.raises(sim.SimError) as again:
            _run(tmp_path, request, submit_only=True)
        assert again.value.code == "batch_job_cancelled"
        report = _run(
            tmp_path,
            request,
            attach_job_id=str(tmp_path / "out" / _MAP),
            collect_partial=True,
        )
        assert report["units"][0]["diagnostics"][0]["code"] == "batch_job_cancelled"
    else:
        receipt = _run(tmp_path, request, submit_only=True)
        assert [shard["job_id"] for shard in receipt["shards"]] == ids
    assert calls.count("submit") == 1
    assert attempts == {ids[2]: 1}


@pytest.mark.parametrize("phase", ["submitted", "pending"])
@pytest.mark.parametrize("state", ["running", "done", "cancelled"])
def test_attach_uses_the_workers_status_before_a_retry(
    tmp_path, monkeypatch, capsys, phase, state
):
    request, fleet, calls, attempts, ids = _leave_queued(tmp_path, monkeypatch, phase)
    fleet.statuses[ids[0]] = {"state": state}
    path = str(tmp_path / "out" / _MAP)
    capsys.readouterr()
    report = _run(tmp_path, request, attach_job_id=path, collect_partial=True)
    remote = report["environment"]["remote"]
    expected = {"running": "running", "done": "collected", "cancelled": "failed"}
    assert [shard["state"] for shard in remote["shards"]] == [
        expected[state],
        "collected",
        "unlaunched",
    ]
    if state == "running":
        message = report["units"][0]["diagnostics"][0]["message"]
        assert "--attach" in message and "--submit-only" not in message
    if state == "cancelled":
        assert report["units"][0]["diagnostics"][0]["code"] == "batch_job_cancelled"
    if state == "done":
        plain = _run(tmp_path, request, attach_job_id=path)
        assert plain["units"][0]["status"] == "pass"
        assert f"shard 0 ({ids[0]})" not in capsys.readouterr().err
    assert "submit" not in calls and not attempts


def test_worker_picked_up_after_admission_check_occupies_its_slot(
    tmp_path, monkeypatch
):
    request, fleet, calls, _, ids = _leave_queued(tmp_path, monkeypatch, "submitted")
    read = sb._read_status

    def pickup(config, job_id, runner, **kwargs):
        status = read(config, job_id, runner, **kwargs)
        if job_id == ids[0]:
            fleet.statuses[job_id] = {"state": "running"}
        return status

    monkeypatch.setattr(sb, "_read_status", pickup)
    attempts = _refusing_launches(monkeypatch, fleet, _FakeClock(), lambda *_: False)
    with pytest.raises(sim.SimError, match="no free launch slots"):
        _run(tmp_path, request, submit_only=True)
    assert calls == [] and not attempts
    _, entries = _entries(tmp_path / "out")
    assert [e["state"] for e in entries] == ["launched", "launched", "pending"]


def test_confirmed_completion_frees_a_slot_when_later_reads_are_missing(
    tmp_path, monkeypatch
):
    request, _, calls, attempts, ids = _leave_queued(tmp_path, monkeypatch, "submitted")
    read = sb._read_status
    states = iter([{"state": "done"}])

    def read_once(config, job_id, runner, **kwargs):
        if job_id == ids[0]:
            return next(states, None)
        return read(config, job_id, runner, **kwargs)

    monkeypatch.setattr(sb, "_read_status", read_once)
    receipt = _run(tmp_path, request, submit_only=True)
    assert [shard["job_id"] for shard in receipt["shards"]] == ids
    assert calls == ["submit"] and attempts == {ids[2]: 1}
    assert _entries(tmp_path / "out")[1][0]["finished_at"]


@pytest.mark.parametrize("submit_only", [False, True])
def test_fresh_upload_already_picked_up_does_not_launch(
    tmp_path, monkeypatch, submit_only
):
    fleet, calls = _install(monkeypatch)
    request = _request(tmp_path, count=2, max_units_per_job=1)
    submit = sb.submit_job

    def upload(config, job_id, spec):
        submit(config, job_id, spec)
        if _staged_ids(spec) == ["d0"]:
            fleet.statuses[job_id] = {"state": "done", "exit_code": "0"}

    monkeypatch.setattr(sb, "submit_job", upload)
    attempts = _refusing_launches(monkeypatch, fleet, _FakeClock(), lambda *_: False)
    result = _run(tmp_path, request, submit_only=submit_only)
    _, entries = _entries(tmp_path / "out")
    assert calls.count("submit") == 2
    assert attempts == {entries[1]["job_id"]: 1}
    assert [e["state"] for e in entries] == (
        ["launched", "launched"] if submit_only else ["collected", "collected"]
    )
    assert result["status"] == ("submitted" if submit_only else "pass")


@pytest.mark.parametrize(
    "state", ["running", "done", "cancelled", "pending", "unknown", None]
)
def test_resume_rechecks_status_after_a_capacity_sleep(tmp_path, monkeypatch, state):
    request, fleet, calls, _, ids = _leave_queued(tmp_path, monkeypatch, "submitted")
    request["batch"]["capacity_wait_s"] = 600
    fleet.status = {"state": "done"}
    clock = _FakeClock()
    sleep = clock.sleep

    def publish_status(delay):
        sleep(delay)
        if state is not None:
            fleet.statuses[ids[0]] = {"state": state}

    monkeypatch.setattr(clock, "sleep", publish_status)
    attempts = _refusing_launches(
        monkeypatch, fleet, clock, _refuse_shard(fleet, ["d0"], 1)
    )
    incomplete = {
        "running": sb.BATCH_CONCURRENCY_CAP_CODE,
        "pending": sb.BATCH_CONCURRENCY_CAP_CODE,
        "cancelled": "batch_job_cancelled",
        "unknown": "batch_shard_status_unknown",
    }
    if state in incomplete:
        with pytest.raises(sim.SimError) as denied:
            _run(tmp_path, request, submit_only=True)
        assert denied.value.code == incomplete[state]
    else:
        receipt = _run(tmp_path, request, submit_only=True)
        assert [shard["job_id"] for shard in receipt["shards"]] == ids
    assert clock.now > 0
    _, entries = _entries(tmp_path / "out")
    assert entries[0]["state"] == {
        "cancelled": "cancelled",
        "unknown": "submitted",
    }.get(state, "launched")
    assert attempts[ids[0]] == (2 if state in ("pending", None) else 1)
    if state in ("running", "unknown"):
        assert attempts == {ids[0]: 1} and calls == []


@pytest.mark.parametrize("failure", ["denied", "malformed", "timeout", "bad-state"])
def test_unreadable_status_is_unknown_and_reserves_a_slot(
    tmp_path, monkeypatch, failure
):
    request, fleet, calls, attempts, ids = _leave_queued(
        tmp_path, monkeypatch, "submitted"
    )
    fleet.statuses[ids[0]] = {"state": "running"}
    run = sb._run_subprocess

    def unreadable(argv, timeout):
        if argv[-2].endswith(f"/{ids[0]}/status.json") and argv[-1] == "-":
            if failure == "timeout":
                raise subprocess.TimeoutExpired(argv, timeout)
            if failure == "denied":
                return fake_completed(
                    returncode=1,
                    stderr=(
                        "An error occurred (AccessDenied) when calling the "
                        "GetObject operation"
                    ),
                )
            return fake_completed("{" if failure == "malformed" else '{"state":[]}')
        return run(argv, timeout)

    monkeypatch.setattr(sb, "_run_subprocess", unreadable)
    path = str(tmp_path / "out" / _MAP)
    report = _run(tmp_path, request, attach_job_id=path, collect_partial=True)
    remote = report["environment"]["remote"]
    assert [shard["state"] for shard in remote["unfinished_shards"]] == [
        "unknown",
        "unlaunched",
    ]
    diagnostic = report["units"][0]["diagnostics"][0]["message"]
    assert "unknown" in diagnostic and "--submit-only" not in diagnostic
    with pytest.raises(sim.SimError, match="no free launch slots") as denied:
        _run(tmp_path, request, submit_only=True)
    assert denied.value.code == "batch_shard_status_unknown"
    assert ids[0] in str(denied.value)
    assert [e["state"] for e in _entries(tmp_path / "out")[1]] == [
        "submitted",
        "collected",
        "pending",
    ]
    assert calls.count("submit") == 0 and not attempts

    monkeypatch.setattr(sb, "_run_subprocess", run)
    fleet.statuses[ids[0]] = {"state": "done"}
    receipt = _run(tmp_path, request, submit_only=True)
    assert [shard["job_id"] for shard in receipt["shards"]] == ids
    assert calls.count("submit") == 1 and attempts == {ids[2]: 1}


@pytest.mark.parametrize(
    ("s3_code", "diagnostic", "reports"),
    [
        ("NoSuchKey", "batch_launch_attempts_unsupported", 2),
        ("AccessDenied", "batch_shard_status_unknown", 0),
    ],
)
def test_split_decks_leave_unconfirmed_jobs_submitted(
    tmp_path, monkeypatch, s3_code, diagnostic, reports
):
    runner = _FakeRunner()
    for _ in range(2):
        runner.queue(
            "/status.json -",
            fake_completed(
                returncode=1,
                stderr=(
                    f"An error occurred ({s3_code}) when calling the "
                    "GetObject operation"
                ),
            ),
        )
    monkeypatch.setattr(sb, "_run_subprocess", runner)
    request = _request(tmp_path, count=2, max_units_per_job=1, max_launch_attempts=2)
    report = _run(tmp_path, request)
    assert [unit["diagnostics"][0]["code"] for unit in report["units"]] == [
        diagnostic,
        diagnostic,
    ]
    assert len(runner.argvs_matching(" launch --job ")) == reports
    assert not runner.argvs_matching("--apply")
    _, shards = _entries(tmp_path / "out")
    for shard in shards:
        assert shard["state"] == "submitted"
        assert shard["launch_started_at"] is None
