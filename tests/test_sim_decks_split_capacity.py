"""Capacity waits and recovery for split deck-list jobs.

The real launch loop runs against a fake provision script on a fake clock.
"""

from __future__ import annotations

import json
import re

import pytest

from helpers.batch_memory_fakes import deck_fleet_read
from helpers.subprocess_fakes import fake_completed
from klayout_tools import sim
from klayout_tools import sim_batch as sb
from test_sim_batch import _FakeClock
from test_sim_decks_batch_split import _request, _run, _staged_ids
from test_sim_decks_split_submit import _MAP, _entries, _install, _spy

#: The real launch loop, captured before any test patches ``sb.launch_job``.
_REAL_LAUNCH_JOB = sb.launch_job
_NO_CAPACITY = "error: no capacity in any of the 30 pools"


def _decks_of(fleet, job_id):
    """The deck ids of the job ``job_id`` (None before its upload)."""
    spec = fleet.specs.get(job_id)
    return _staged_ids(spec) if spec is not None else None


def _refusing_launches(monkeypatch, fleet, clock, refused):
    """Drive the real ``launch_job`` on ``clock``'s time against the fake
    fleet: the provision script refuses a launch while ``refused(job_id,
    attempt)`` holds. Returns the per-job launch attempt counts."""
    attempts: dict[str, int] = {}

    def run(argv, _timeout_s):
        joined = " ".join(argv)
        if "status.json" in joined and "cp" in argv:
            return fake_completed(json.dumps(fleet.status))
        if "launch" in argv and "--apply" in argv:
            job_id = argv[argv.index("--job") + 1]
            attempts[job_id] = attempts.get(job_id, 0) + 1
            if refused(job_id, attempts[job_id]):
                return fake_completed(returncode=1, stderr=_NO_CAPACITY)
            fleet.launched.add(job_id)
            return fake_completed()
        return deck_fleet_read(argv, fleet.specs)

    def launch(config, job_id, **kwargs):
        return _REAL_LAUNCH_JOB(
            config,
            job_id,
            runner=run,
            sleep=clock.sleep,
            monotonic=clock.monotonic,
            jitter=lambda: 1.0,
            **kwargs,
        )

    monkeypatch.setattr(sb, "launch_job", launch)
    return attempts


def _watch_lines(monkeypatch, clock):
    """Collect the capacity watch's lines, on ``clock`` (the 300 s heartbeat
    throttle would otherwise hide every line after the first)."""
    lines: list[str] = []
    real = sb._CapacityWatch
    monkeypatch.setattr(
        sb,
        "_CapacityWatch",
        lambda total: real(total, monotonic=clock.monotonic, emit=lines.append),
    )
    return lines


def _waiting(lines):
    return [line for line in lines if "waiting for capacity" in line]


def _refuse_shard(fleet, decks, attempts):
    """Refuse the job carrying ``decks`` for its first ``attempts`` launches."""

    def refused(job_id, attempt):
        return _decks_of(fleet, job_id) == decks and attempt <= attempts

    return refused


def test_a_shard_refused_for_capacity_is_named_until_it_launches(tmp_path, monkeypatch):
    fleet = _install(monkeypatch)[0]
    clock = _FakeClock()
    lines = _watch_lines(monkeypatch, clock)
    attempts = _refusing_launches(
        monkeypatch, fleet, clock, _refuse_shard(fleet, ["d2", "d3"], 3)
    )

    payload = _run(
        tmp_path,
        _request(tmp_path, max_concurrent_jobs=1, capacity_wait_s=600),
        max_units_per_job=2,
        submit_only=True,
    )

    assert [s["state"] for s in payload["shards"]] == ["launched"] * 3
    job = payload["shards"][1]["job_id"]
    assert attempts[job] == 4 and attempts[payload["shards"][0]["job_id"]] == 1
    assert clock.now >= 30 + 60 + 120  # three backoffs, then the launch
    assert _waiting(lines) == [
        f"klt sim: waiting for capacity: 2 of 3 shards pending, "
        "1 waiting on a launch (last refusal: batch_no_capacity; "
        f"waiting: shard 1 ({job}); capacity wait budget 600s)"
    ]
    assert not [line for line in lines if "launch refused" in line]


@pytest.mark.parametrize("submit_only", [False, True])
def test_each_new_waiting_shard_is_named_within_one_heartbeat(
    tmp_path, monkeypatch, submit_only
):
    fleet = _install(monkeypatch)[0]
    clock = _FakeClock()
    lines = _watch_lines(monkeypatch, clock)
    _refusing_launches(monkeypatch, fleet, clock, lambda job, attempt: attempt == 1)
    request = _request(tmp_path, count=3, max_concurrent_jobs=1, capacity_wait_s=600)

    _run(tmp_path, request, max_units_per_job=1, submit_only=submit_only)

    _, entries = _entries(tmp_path / "out")
    assert clock.now < sb.BATCH_HEARTBEAT_INTERVAL_S
    assert _waiting(lines) == [
        f"klt sim: waiting for capacity: {3 - index} of 3 shards pending, "
        "1 waiting on a launch (last refusal: batch_no_capacity; "
        f"waiting: shard {index} ({entry['job_id']}); capacity wait budget 600s)"
        for index, entry in enumerate(entries)
    ]


def test_the_blocking_run_names_the_wait_the_same_way(tmp_path, monkeypatch):
    fleet = _install(monkeypatch)[0]
    clock = _FakeClock()
    lines = _watch_lines(monkeypatch, clock)
    _refusing_launches(monkeypatch, fleet, clock, _refuse_shard(fleet, ["d4"], 2))

    report = _run(
        tmp_path, _request(tmp_path, capacity_wait_s=600), max_units_per_job=2
    )

    assert [u["id"] for u in report["units"]] == [f"d{i}" for i in range(5)]
    assert report["status"] == "pass"
    job = report["environment"]["remote"]["shards"][2]["job_id"]
    (waiting,) = _waiting(lines)
    assert re.search(
        r"\d of 3 shards pending, 1 waiting on a launch "
        rf"\(last refusal: batch_no_capacity; waiting: shard 2 \({job}\); "
        "capacity wait budget 600s\\)",
        waiting,
    )
    assert any("shards 3/3 launched" in line for line in lines)


def test_a_wait_that_ends_unlaunched_is_reported_and_the_submit_fails(
    tmp_path, monkeypatch, capsys
):
    fleet = _install(monkeypatch)[0]
    clock = _FakeClock()
    lines = _watch_lines(monkeypatch, clock)
    attempts = _refusing_launches(
        monkeypatch, fleet, clock, _refuse_shard(fleet, ["d4"], attempts=99)
    )
    request = _request(tmp_path, max_concurrent_jobs=1, capacity_wait_s=600)

    with pytest.raises(sim.SimError) as err:
        _run(tmp_path, request, max_units_per_job=2, submit_only=True)

    assert err.value.code == sb.BATCH_NO_CAPACITY_CODE
    _document, entries = _entries(tmp_path / "out")
    assert [e["state"] for e in entries] == ["launched", "launched", "submitted"]
    job = entries[2]["job_id"]
    assert entries[2]["launched_at"] is None and entries[2]["submitted_at"]
    assert attempts[job] == 6 and clock.now == 600
    assert f"shard 2 ({job})" in str(err.value)
    assert "capacity wait budget of 600s exhausted" in str(err.value)
    assert "1 of 3 deck shard(s) not launched" in str(err.value)
    assert "re-run the same --submit-only command" in str(err.value)
    assert _waiting(lines) == [
        f"klt sim: waiting for capacity: 1 of 3 shards pending, "
        "1 waiting on a launch (last refusal: batch_no_capacity; "
        f"waiting: shard 2 ({job}); capacity wait budget 600s)",
        f"klt sim: waiting for capacity: 1 of 3 shards pending, "
        "1 waiting on a launch (last refusal: batch_no_capacity; "
        f"waiting: shard 2 ({job}); capacity wait budget 600s)",
    ]
    assert [line for line in lines if "launch refused" in line] == [
        f"klt sim: shard 2 ({job}): launch refused [batch_no_capacity] -- "
        "capacity wait budget of 600s exhausted; shard left submitted, "
        "not launched"
    ]
    assert lines[-1] == (
        "klt sim: shards 2/3 launched, 0 launching, 0 pending, "
        "1 never launched, 0 collected"
    )


def test_the_blocking_run_reports_shards_left_unlaunched(tmp_path, monkeypatch, capsys):
    fleet = _install(monkeypatch)[0]
    clock = _FakeClock()
    lines = _watch_lines(monkeypatch, clock)
    _refusing_launches(
        monkeypatch, fleet, clock, _refuse_shard(fleet, ["d2", "d3"], attempts=99)
    )

    report = _run(
        tmp_path, _request(tmp_path, capacity_wait_s=600), max_units_per_job=2
    )

    assert [u["status"] for u in report["units"]] == [
        "pass",
        "pass",
        "error",
        "error",
        "pass",
    ]
    shards = report["environment"]["remote"]["shards"]
    assert [s["state"] for s in shards] == ["collected", "failed", "collected"]
    job = shards[1]["job_id"]
    diagnostic = report["units"][2]["diagnostics"][0]
    assert diagnostic["code"] == sb.BATCH_NO_CAPACITY_CODE
    assert "capacity wait budget of 600s exhausted" in diagnostic["message"]
    assert lines[-1] == (
        "klt sim: shards 2/3 launched, 0 launching, 0 pending, "
        "1 never launched, 2 collected"
    )
    notice = capsys.readouterr().err
    assert (
        "klt sim: 1 deck shard(s) remain submitted without a confirmed launch; "
        "re-run the same request with --submit-only and the same -o"
    ) in notice
    _document, entries = _entries(tmp_path / "out")
    assert [e["state"] for e in entries] == ["collected", "submitted", "collected"]
    assert entries[1]["job_id"] == job


# --------------------------------------------------------------------------- #
# Retry from a partially launched map
# --------------------------------------------------------------------------- #


def test_resubmitting_launches_only_what_the_map_left(tmp_path, monkeypatch, capsys):
    fleet = _install(monkeypatch)[0]
    clock = _FakeClock()
    lines = _watch_lines(monkeypatch, clock)
    _refusing_launches(
        monkeypatch, fleet, clock, _refuse_shard(fleet, ["d4"], attempts=99)
    )
    request = _request(tmp_path)
    map_path = str(tmp_path / "out" / _MAP)

    with pytest.raises(sim.SimError) as err:
        _run(tmp_path, request, max_units_per_job=2, submit_only=True)
    assert err.value.code == sb.BATCH_NO_CAPACITY_CODE
    _document, entries = _entries(tmp_path / "out")
    ids = [e["job_id"] for e in entries]
    assert [e["state"] for e in entries] == ["launched", "launched", "submitted"]

    lines.clear()
    with pytest.raises(sim.SimError) as err:
        _run(tmp_path, request, max_units_per_job=2, submit_only=True)
    assert err.value.code == sb.BATCH_NO_CAPACITY_CODE
    assert lines[-1] == (
        "klt sim: shards 2/3 launched, 0 launching, 0 pending, "
        "1 never launched, 0 collected"
    )

    partial = _run(
        tmp_path,
        request,
        max_units_per_job=2,
        attach_job_id=map_path,
        collect_partial=True,
    )
    assert [u["status"] for u in partial["units"]] == [
        "pass",
        "pass",
        "pass",
        "pass",
        "error",
    ]
    remote = partial["environment"]["remote"]
    assert remote["unfinished_shards"] == [
        {"index": 2, "job_id": ids[2], "state": "unlaunched", "unit_ids": ["d4"]}
    ]
    assert (
        "re-run --submit-only with the same request and -o"
        in (partial["units"][4]["diagnostics"][0]["message"])
    )

    launch = _spy(monkeypatch, "launch_job", fleet.launch)
    resubmitted = _run(
        tmp_path,
        request,
        max_units_per_job=2,
        submit_only=True,
        capacity_wait_s=900,
    )
    assert [s["job_id"] for s in resubmitted["shards"]] == ids
    shards = [s["state"] for s in resubmitted["shards"]]
    assert shards == ["collected", "collected", "launched"]  # the attach collected 0, 1
    [call] = launch.call_args_list
    assert call.args[1] == ids[2]
    assert len(fleet.specs) == 3  # no second upload
    _document, entries = _entries(tmp_path / "out")
    assert [e["job_id"] for e in entries] == ids
    assert [e["state"] for e in entries] == ["collected", "collected", "launched"]

    launch.reset_mock()
    again = _run(tmp_path, request, max_units_per_job=2, submit_only=True)
    assert [s["job_id"] for s in again["shards"]] == ids
    launch.assert_not_called()
    assert len(fleet.specs) == 3
    report = _run(tmp_path, request, max_units_per_job=2, attach_job_id=map_path)
    assert [u["id"] for u in report["units"]] == [f"d{i}" for i in range(5)]
    assert report["status"] == "pass"


@pytest.mark.parametrize("uploaded", [False, True])
def test_retry_recovers_pending_shard_after_upload_error(
    tmp_path, monkeypatch, uploaded
):
    fleet, calls = _install(monkeypatch)
    submit = sb.submit_job

    def interrupted_upload(config, job_id, spec):
        if _staged_ids(spec) != ["d4"]:
            return submit(config, job_id, spec)
        if uploaded:
            submit(config, job_id, spec)
        raise sb.BatchError("upload interrupted")

    monkeypatch.setattr(sb, "submit_job", interrupted_upload)
    request = _request(tmp_path)
    with pytest.raises(sim.SimError, match="upload interrupted"):
        _run(tmp_path, request, max_units_per_job=2, submit_only=True)
    _, entries = _entries(tmp_path / "out")
    ids = [entry["job_id"] for entry in entries]
    assert [entry["state"] for entry in entries] == ["launched", "launched", "pending"]
    assert (ids[2] in fleet.specs) == uploaded

    calls.clear()
    monkeypatch.setattr(sb, "submit_job", submit)
    payload = _run(tmp_path, request, max_units_per_job=2, submit_only=True)
    assert [shard["job_id"] for shard in payload["shards"]] == ids
    assert [shard["state"] for shard in payload["shards"]] == ["launched"] * 3
    assert set(fleet.specs) == set(ids)
    assert calls == (["launch"] if uploaded else ["submit", "launch"])


@pytest.mark.parametrize("active_status", [None, {"state": "running"}])
def test_submit_only_preserves_active_job_slots_on_retry(
    tmp_path, monkeypatch, active_status
):
    fleet, calls = _install(monkeypatch)
    fleet.status = active_status
    request = _request(tmp_path, max_concurrent_jobs=1)

    def submit():
        return _run(tmp_path, request, max_units_per_job=2, submit_only=True)

    with pytest.raises(sim.SimError, match="max_concurrent_jobs=1") as err:
        submit()
    assert err.value.code == sb.BATCH_CONCURRENCY_CAP_CODE
    _, entries = _entries(tmp_path / "out")
    ids = [e["job_id"] for e in entries]
    assert [e["state"] for e in entries] == ["launched", "pending", "pending"]
    assert list(fleet.specs) == ids[:1]
    assert all(job_id in str(err.value) for job_id in ids[1:])
    assert calls == ["submit", "launch"]

    calls.clear()
    with pytest.raises(sim.SimError, match="max_concurrent_jobs=1"):
        submit()
    assert not calls

    done = {"state": "done", "exit_code": "0"}
    fleet.statuses[ids[0]] = done
    partial = _run(
        tmp_path,
        request,
        max_units_per_job=2,
        attach_job_id=str(tmp_path / "out" / _MAP),
        collect_partial=True,
    )
    assert [u["id"] for u in partial["units"] if u["status"] == "pass"] == ["d0", "d1"]
    unfinished = partial["environment"]["remote"]["unfinished_shards"]
    assert [(s["job_id"], s["state"]) for s in unfinished] == [
        (job_id, "unlaunched") for job_id in ids[1:]
    ]
    assert calls == ["poll", "collect"]

    calls.clear()
    with pytest.raises(sim.SimError, match=f"shard 2 \\({ids[2]}\\)"):
        submit()
    assert list(fleet.specs) == ids[:2]
    assert calls == ["submit", "launch"]

    fleet.statuses[ids[1]] = done
    calls.clear()
    payload = submit()
    assert [s["job_id"] for s in payload["shards"]] == ids
    shards = [s["state"] for s in payload["shards"]]
    assert shards == ["collected", "launched", "launched"]  # the attach collected 0
    assert calls == ["submit", "launch"]


def test_a_different_request_cannot_reuse_the_map(tmp_path, monkeypatch):
    _install(monkeypatch)[0]
    request = _request(tmp_path)
    _run(tmp_path, request, max_units_per_job=2, submit_only=True)
    other = _request(tmp_path)
    other["decks"][0]["timeout_s"] = 31
    with pytest.raises(sim.SimError) as err:
        _run(tmp_path, other, max_units_per_job=2, submit_only=True)
    assert err.value.code == sb.BATCH_SHARD_MANIFEST_CODE
    assert "--submit-only: shard map" in str(err.value)
    _document, entries = _entries(tmp_path / "out")
    assert [e["state"] for e in entries] == ["launched"] * 3


def test_a_resubmit_may_change_the_capacity_wait(tmp_path, monkeypatch):
    """``capacity_wait_s`` steers submission only: it is left out of the
    map's request identity, so the retry can wait longer than the first
    run did."""
    fleet = _install(monkeypatch)[0]
    clock = _FakeClock()
    _watch_lines(monkeypatch, clock)
    _refusing_launches(monkeypatch, fleet, clock, _refuse_shard(fleet, ["d4"], 1))
    request = _request(tmp_path, capacity_wait_s=0)
    with pytest.raises(sim.SimError):
        _run(tmp_path, request, max_units_per_job=2, submit_only=True)
    payload = _run(
        tmp_path, request, max_units_per_job=2, submit_only=True, capacity_wait_s=600
    )
    assert [s["state"] for s in payload["shards"]] == ["launched"] * 3


def test_a_shard_stopped_mid_launch_is_reported_and_not_relaunched(
    tmp_path, monkeypatch
):
    fleet = _install(monkeypatch)[0]
    request = _request(tmp_path)
    _run(tmp_path, request, max_units_per_job=2, submit_only=True)
    launch = _spy(monkeypatch, "launch_job", fleet.launch)
    _document, entries = _entries(tmp_path / "out")
    entries[1]["state"] = "launching"
    entries[1]["launched_at"] = None
    fleet.statuses[entries[1]["job_id"]] = {"state": "pending"}
    (tmp_path / "out" / _MAP).write_text(json.dumps({**_document, "shards": entries}))

    with pytest.raises(sim.SimError) as raised:
        _run(tmp_path, request, max_units_per_job=2, submit_only=True)

    assert raised.value.code == "batch_launch_outcome_unknown"
    assert f"shard 1 ({entries[1]['job_id']})" in str(raised.value)
    assert "1 of 3 deck shard(s) not launched" in str(raised.value)
    assert "re-run the same --submit-only" not in str(raised.value)
    launch.assert_not_called()
    assert _entries(tmp_path / "out")[1][1]["state"] == "launching"


def test_a_plain_attach_says_a_shard_was_never_launched(tmp_path, monkeypatch, capsys):
    fleet = _install(monkeypatch)[0]
    clock = _FakeClock()
    _watch_lines(monkeypatch, clock)
    _refusing_launches(monkeypatch, fleet, clock, _refuse_shard(fleet, ["d4"], 99))
    request = _request(tmp_path)
    with pytest.raises(sim.SimError):
        _run(tmp_path, request, max_units_per_job=2, submit_only=True)
    _document, entries = _entries(tmp_path / "out")
    capsys.readouterr()
    monkeypatch.setattr(sb, "poll_status", fleet.poll)

    report = _run(
        tmp_path,
        request,
        max_units_per_job=2,
        attach_job_id=str(tmp_path / "out" / _MAP),
    )

    err = capsys.readouterr().err
    assert (
        f"klt sim: notice: shard 2 ({entries[2]['job_id']}) was submitted but never "
        "launched; re-run --submit-only with the same request and -o"
    ) in err
    assert [u["id"] for u in report["units"]] == [f"d{i}" for i in range(5)]
