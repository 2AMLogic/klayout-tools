"""Launch admission and replacement identity after a split deck refusal."""

import json
import shutil

import pytest

from helpers.subprocess_fakes import fake_completed
from klayout_tools import sim_batch as sb
from test_sim_batch_capacity_retry import _NO_CAPACITY
from test_sim_decks_batch_split import _request, _run, _staged_ids
from test_sim_decks_blocking_retry import _refused_map, archived_fleet  # noqa: F401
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


@pytest.mark.parametrize("listed", [True, False, None])
def test_resume_checks_inventory_before_launch(tmp_path, monkeypatch, listed):
    from test_sim_batch_fleet_status import AT, instance, inventory

    fleet, _ = _fleet(monkeypatch)
    request = _request(tmp_path, count=2, max_units_per_job=1, capacity_retries=0)
    path, doc = _refused_map(tmp_path, fleet, request)
    first, second = (row["job_id"] for row in doc["shards"])

    read = sb._run_subprocess

    def probe(argv, timeout_s):
        if argv[1] == "status":
            if listed is None:
                return fake_completed(returncode=1, stderr="unavailable")
            rows = [instance("i-123", first, AT)] if listed else []
            return fake_completed(json.dumps(inventory(*rows)))
        if argv[-2].endswith(f"/{second}/status.json"):
            return fake_completed(json.dumps({"state": "pending"}))
        return read(argv, timeout_s)

    monkeypatch.setattr(sb, "_run_subprocess", probe)
    report = _run(tmp_path, request, resume=True)
    if listed is None:
        assert report["passed"] == 0
        assert fleet.launcher.attempts == {first: 1, second: 1}
        assert json.loads(path.read_bytes())["shards"] == doc["shards"]
    else:
        assert fleet.launcher.attempts == {first: 1 if listed else 2, second: 2}
        assert report["passed"] == len(fleet.specs) == 2


def test_unknown_job_state_keeps_the_submission(tmp_path, monkeypatch):
    fleet, _ = _fleet(monkeypatch)
    request = _request(tmp_path, count=2, max_units_per_job=1, capacity_retries=0)
    path, doc = _refused_map(tmp_path, fleet, request)
    fleet.statuses.update(dict.fromkeys(fleet.specs, {"state": "unknown"}))
    assert _run(tmp_path, request, resume=True)["passed"] == 0
    assert json.loads(path.read_bytes())["shards"] == doc["shards"]
    assert fleet.launcher.attempts == dict.fromkeys(fleet.specs, 1)


def test_interrupt_during_initial_resume_probe(tmp_path, monkeypatch):
    from concurrent.futures import Future
    from threading import Event, current_thread, main_thread

    from klayout_tools import sim_decks_split

    fleet, _ = _fleet(monkeypatch)
    request = _request(
        tmp_path,
        count=2,
        max_units_per_job=1,
        max_concurrent_jobs=1,
        capacity_retries=0,
    )
    path, _ = _refused_map(tmp_path, fleet, request)
    probing, interrupted = Event(), Event()
    monkeypatch.setattr(sim_decks_split, "Event", lambda: interrupted)
    read = sb._run_subprocess
    result = Future.result

    def probe(argv, timeout_s):
        if argv[-2].endswith("/status.json"):
            probing.set()
            assert interrupted.wait(5)
        return read(argv, timeout_s)

    def interrupt_once(future, *args, **kwargs):
        if current_thread() is main_thread() and not interrupted.is_set():
            assert probing.wait(5)
            raise KeyboardInterrupt
        return result(future, *args, **kwargs)

    monkeypatch.setattr(sb, "_run_subprocess", probe)
    monkeypatch.setattr(Future, "result", interrupt_once)
    report = _run(tmp_path, request, resume=True)
    assert report["environment"]["remote"]["interrupted"]
    assert list(fleet.launcher.attempts.values()) == [1, 1]
    assert all(
        row["state"] == "submitted" for row in json.loads(path.read_bytes())["shards"]
    )


def test_replacement_reports_its_retry_pass(tmp_path, monkeypatch):
    fleet, _ = _fleet(monkeypatch)
    request = _request(tmp_path, count=2, max_units_per_job=1, capacity_retries=0)
    _refused_map(tmp_path, fleet, request)
    del request["batch"]["max_units_per_job"]
    request["batch"]["capacity_retries"] = 1
    fleet.launcher.refuse = lambda job, attempt: _NO_CAPACITY if attempt == 1 else None
    report = _run(tmp_path, request, resume=True)
    assert report["passed"] == 2
    remote = report["environment"]["remote"]
    assert fleet.launcher.attempts[remote["job_id"]] == 2
    assert remote["capacity_retry_passes"] == {"0": 1}


def _hold_probe_until_refusal(monkeypatch, fleet):
    from threading import Event

    from klayout_tools.sim_decks_split_failure import RunnerVersionRefusal

    probing, refused = Event(), Event()
    read = sb._run_subprocess
    observe = RunnerVersionRefusal.observe

    def probe(argv, timeout_s):
        if argv[-2].endswith("/status.json"):
            job = argv[-2].split("/")[-2]
            if "d1" in _staged_ids(fleet.specs[job]):
                probing.set()
                assert refused.wait(5)
            else:
                assert probing.wait(5)
        return read(argv, timeout_s)

    def record(self, index, report):
        observe(self, index, report)
        if self.message:
            refused.set()

    monkeypatch.setattr(sb, "_run_subprocess", probe)
    monkeypatch.setattr(RunnerVersionRefusal, "observe", record)
    return refused


@pytest.mark.parametrize("race", [False, True])
def test_runner_version_refusal_prevents_a_new_wave(tmp_path, monkeypatch, race):
    fleet, clock = _fleet(monkeypatch, status={"state": "failed", "exit_code": "87"})
    request = _request(
        tmp_path, count=2, max_units_per_job=1, max_concurrent_jobs=2 if race else 1
    )

    def refuse(job, attempt):
        if race:
            return _NO_CAPACITY if attempt == 1 else None
        return _NO_CAPACITY if "d0" in _staged_ids(fleet.specs[job]) else None

    fleet.launcher.refuse = refuse
    if race:
        refused = _hold_probe_until_refusal(monkeypatch, fleet)

    def collect(config, job, directory, **kwargs):
        from pathlib import Path

        (Path(directory) / sb.BATCH_REPORT_FILENAME).write_text(
            json.dumps(
                {
                    "schema_version": 1,
                    "error": {
                        "command": "sim",
                        "code": sb.BATCH_RUNNER_MISMATCH_CODE,
                        "message": "image too old",
                    },
                }
            )
        )

    monkeypatch.setattr(sb, "collect_outputs", collect)
    report = _run(tmp_path, request)
    if race:
        assert refused.is_set()
        for job in fleet.specs:
            assert fleet.launcher.attempts[job] == (
                2 if "d0" in _staged_ids(fleet.specs[job]) else 1
            )
        return
    assert report["status"] == "error" and clock.sleeps == []
    assert report["environment"]["remote"]["capacity_retry_passes"] == {"0": 0, "1": 0}
    assert list(fleet.launcher.attempts.values()) == [1, 1]


_DONE = {"state": "done", "exit_code": "0"}


@pytest.mark.parametrize("after", ["done", "unreadable"])
def test_retained_job_is_rechecked_after_a_backoff(tmp_path, monkeypatch, after):
    fleet, _ = _fleet(monkeypatch)
    request = _request(tmp_path, count=2, max_units_per_job=1, capacity_retries=0)
    path, doc = _refused_map(tmp_path, fleet, request)
    job = doc["shards"][0]["job_id"]
    request["batch"]["capacity_wait_s"] = 10
    fleet.launcher.refuse = lambda j, attempt: _NO_CAPACITY if j == job else None
    sleep, read, waited = sb.time.sleep, sb._run_subprocess, []

    def backoff(delay):
        if not waited and fleet.launcher.attempts[job] == 2:
            waited.append(delay)
            if after == "done":
                fleet.statuses[job] = _DONE
        sleep(delay)

    def probe(argv, timeout_s):
        if waited and after == "unreadable" and argv[-2].endswith(f"{job}/status.json"):
            return fake_completed(returncode=1, stderr="SlowDown")
        return read(argv, timeout_s)

    monkeypatch.setattr(sb.time, "sleep", backoff)
    monkeypatch.setattr(sb, "_run_subprocess", probe)
    report = _run(tmp_path, request, resume=True)
    assert waited and fleet.launcher.attempts[job] == 2  # no launch after the wait
    assert report["passed"] == (2 if after == "done" else 1)
    if after == "unreadable":
        assert json.loads(path.read_bytes())["shards"][0]["state"] == "submitted"


def test_retained_job_is_rechecked_after_queueing_at_the_gate(tmp_path, monkeypatch):
    from contextlib import contextmanager

    from klayout_tools import sim_batch_launch

    fleet, _ = _fleet(monkeypatch)
    request = _request(tmp_path, count=2, max_units_per_job=1, capacity_retries=0)
    _, doc = _refused_map(tmp_path, fleet, request)
    job = doc["shards"][0]["job_id"]

    class Gate:
        @contextmanager
        def hold(self, abort, **_):
            if not fleet.statuses.get(job):  # only the retained job has to queue
                fleet.statuses[job] = _DONE
                abort()
            yield

    request["batch"]["max_concurrent_jobs"] = 1
    monkeypatch.setattr(sim_batch_launch, "_launch_gate", Gate())
    assert _run(tmp_path, request, resume=True)["passed"] == 2
    assert fleet.launcher.attempts[job] == 1


@pytest.mark.parametrize("legacy", [False, True])
@pytest.mark.parametrize(
    "first, then", [(None, True), (False, True), (True, None), (True, False)]
)
def test_resume_switch_keeps_the_reservations(
    tmp_path,
    monkeypatch,
    archived_fleet,  # noqa: F811
    legacy,
    first,
    then,
):
    fleet = archived_fleet
    request = _request(tmp_path, count=2, max_units_per_job=1, capacity_retries=0)
    options = request["options"]
    if first is not None:
        request["options"] = {**options, "resume": first}
    path, doc = _refused_map(tmp_path, fleet, request)
    if legacy:
        del doc["bucket_sha256"], doc["blocking_run"]
        for row in doc["shards"]:
            del row["inputs_sha256"]
        path.write_text(json.dumps(doc))
    request["options"] = options if then is None else {**options, "resume": then}
    # ``options.resume: true`` alone resumes; otherwise the CLI flag does.
    report = _run(tmp_path, request, **({} if then else {"resume": True}))
    assert report["passed"] == 2
    assert set(fleet.specs) == {row["job_id"] for row in doc["shards"]}


@pytest.mark.parametrize("change", ["request", "deck"])
def test_unreadable_obsolete_upload_does_not_block_its_replacement(
    tmp_path,
    monkeypatch,
    archived_fleet,  # noqa: F811
    capsys,
    change,
):
    from klayout_tools.sim_errors import SimError

    fleet = archived_fleet
    request = _request(tmp_path, count=2, max_units_per_job=1)
    upload = sb.submit_job

    def lose_ack(*args, **kwargs):
        upload(*args, **kwargs)
        raise sb.BatchError("connection lost")

    monkeypatch.setattr(sb, "submit_job", lose_ack)
    assert _run(tmp_path, request)["passed"] == 0
    monkeypatch.setattr(sb, "submit_job", upload)
    old = set(fleet.specs)

    def exists(config, job_id, **kwargs):
        if job_id in old:
            raise sb.BatchError("AccessDenied")
        return True

    monkeypatch.setattr(sb, "job_exists", exists)
    with pytest.raises(SimError, match="AccessDenied"):  # could still be reused
        _run(tmp_path, request, resume=True)
    assert set(fleet.specs) == old
    if change == "request":
        for deck in request["decks"]:
            deck["timeout_s"] += 1
    else:
        path = tmp_path / request["decks"][0]["deck"]
        path.write_text(path.read_text() + "* edited\n")
    capsys.readouterr()
    assert _run(tmp_path, request, resume=True)["passed"] == 2
    notice = capsys.readouterr().err
    assert all(f"possibly submitted job {job}" in notice for job in old)
    assert len(fleet.specs) == 4
