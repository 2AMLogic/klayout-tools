"""Launch admission and replacement identity after a split deck refusal."""

import json
import shutil

import pytest

from helpers.subprocess_fakes import fake_completed
from klayout_tools import sim_batch as sb
from test_sim_batch_capacity_retry import _NO_CAPACITY
from test_sim_decks_batch_split import _request, _run, _staged_ids
from test_sim_decks_blocking_retry import _refused_map
from test_sim_decks_split_capacity import _fleet


def test_unreadable_status_blocks_only_that_resume_launch(tmp_path, monkeypatch):
    fleet, _ = _fleet(monkeypatch)
    request = _request(tmp_path, count=2, max_units_per_job=1, capacity_retries=0)
    path, doc = _refused_map(tmp_path, fleet, request)
    job = doc["shards"][0]["job_id"]
    assert _run(tmp_path, request, resume=True)["passed"] == 2
    fleet.statuses.update(
        dict.fromkeys(fleet.specs, {"state": "done", "exit_code": "0"})
    )
    shutil.move(tmp_path / "out", tmp_path / "completed")
    path.parent.mkdir()
    path.write_text(json.dumps(doc))
    read = sb._run_subprocess

    def throttle(argv, timeout_s):
        if argv[-2].endswith(f"/{job}/status.json"):
            return fake_completed(returncode=1, stderr="SlowDown")
        return read(argv, timeout_s)

    monkeypatch.setattr(sb, "_run_subprocess", throttle)
    before = fleet.launcher.attempts.copy()
    report = _run(tmp_path, request, resume=True)
    assert report["passed"] == 1
    assert fleet.launcher.attempts == before
    assert json.loads(path.read_bytes())["shards"][0]["state"] == "submitted"


def test_single_replacement_survives_another_refusal(tmp_path, monkeypatch):
    fleet, _ = _fleet(monkeypatch)
    request = _request(tmp_path, count=2, max_units_per_job=1, capacity_retries=0)
    path, _ = _refused_map(tmp_path, fleet, request)
    del request["batch"]["max_units_per_job"]
    fleet.launcher.refuse = lambda job, attempt: _NO_CAPACITY
    assert _run(tmp_path, request, resume=True)["passed"] == 0
    (replacement,) = json.loads(path.read_bytes())["shards"]
    assert replacement["state"] == "submitted"
    fleet.launcher.refuse = lambda job, attempt: None
    report = _run(tmp_path, request, resume=True)
    assert report["passed"] == 2
    assert report["environment"]["remote"]["job_id"] == replacement["job_id"]
    assert len(fleet.specs) == 3


@pytest.mark.parametrize("phase", ["probe", "backoff"])
def test_interrupt_before_retry_blocks_paid_launch(tmp_path, monkeypatch, phase):
    from threading import Event

    from klayout_tools import sim_decks_split

    interrupted = Event()
    monkeypatch.setattr(sim_decks_split, "Event", lambda: interrupted)
    fleet, _ = _fleet(monkeypatch)
    request = _request(
        tmp_path,
        count=2,
        max_units_per_job=1,
        max_concurrent_jobs=1,
        capacity_wait_s=10 if phase == "backoff" else 0,
    )
    fleet.launcher.refuse = lambda job, attempt: (
        _NO_CAPACITY
        if attempt == 1 and _staged_ids(fleet.specs[job]) == ["d0"]
        else None
    )
    read = sb._run_subprocess

    def probe(argv, timeout_s):
        if argv[-2].endswith("/status.json"):
            interrupted.set()
        return read(argv, timeout_s)

    if phase == "probe":
        monkeypatch.setattr(sb, "_run_subprocess", probe)
    else:
        monkeypatch.setattr(sb.time, "sleep", lambda delay: interrupted.set())
    report = _run(tmp_path, request)
    assert report["environment"]["remote"]["interrupted"]
    assert report["passed"] == int(phase == "probe")
    assert list(fleet.launcher.attempts.values()) == (
        [1, 1] if phase == "probe" else [1]
    )
    path = tmp_path / "out" / sb.BATCH_SHARDS_FILENAME
    assert json.loads(path.read_bytes())["shards"][0]["state"] == "submitted"
