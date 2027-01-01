"""Capacity recovery through a blocking split deck request and a later resume."""

import json
import shutil
from dataclasses import replace
from unittest.mock import Mock

import pytest

from helpers.subprocess_fakes import fake_completed
from klayout_tools import sim_batch as sb
from klayout_tools.cli import main
from klayout_tools.sim_batch_capacity_retry import CapacityRetryPasses
from test_sim_batch import _CAP_REFUSAL
from test_sim_batch_capacity_retry import _NO_CAPACITY
from test_sim_decks import write_request
from test_sim_decks_batch_split import _request, _run, _staged_ids
from test_sim_decks_split_capacity import _fleet, _shards


@pytest.fixture
def archived_fleet(tmp_path, monkeypatch):
    """Keep the bytes originally uploaded for both the worker and legacy resume."""
    fleet, _ = _fleet(monkeypatch)
    archive = tmp_path / "fleet"

    def submit(config, job_id, spec, *, staged_inputs_root, **kwargs):
        root = archive / job_id
        shutil.copytree(staged_inputs_root, root)
        inputs = tuple(
            replace(item, local_path=str(root / item.name)) if item.local_path else item
            for item in spec.inputs
        )
        fleet.submit(config, job_id, replace(spec, inputs=inputs), **kwargs)

    def read(argv, timeout_s):
        if "--recursive" in argv and "cp" in argv:
            src, dest = argv[argv.index("cp") + 1 :][:2]
            job_id = src.rstrip("/").split("/")[-2]
            shutil.copytree(archive / job_id, dest, dirs_exist_ok=True)
            return fake_completed()
        return fleet.read(argv, timeout_s)

    monkeypatch.setattr(sb, "submit_job", submit)
    monkeypatch.setattr(sb, "_run_subprocess", read)
    return fleet


def _time_pass_backoffs(monkeypatch, clock):
    """The seconds each retry pass's backoff waits, however the wait is sliced
    (the abortable sleep takes at most a second at a time, issue #11158)."""
    waited: list[float] = []
    begin = CapacityRetryPasses.begin

    def timed(passes, refused, sleep):
        start = clock.now
        begin(passes, refused, sleep)
        waited.append(clock.now - start)

    monkeypatch.setattr(CapacityRetryPasses, "begin", timed)
    return waited


@pytest.mark.parametrize("all_refused", [True, False])
def test_deck_pass_relaunches_only_refused_jobs(
    tmp_path, monkeypatch, capsys, all_refused
):
    fleet, clock = _fleet(monkeypatch)
    upload = Mock(wraps=fleet.submit)
    monkeypatch.setattr(sb, "submit_job", upload)
    backoffs = _time_pass_backoffs(monkeypatch, clock)
    request = _request(tmp_path, count=2, capacity_wait_s=10, max_concurrent_jobs=1)

    def refuse(job, attempt):
        if _staged_ids(fleet.specs[job]) == ["d0"]:
            return _NO_CAPACITY if attempt <= 3 else None
        return _CAP_REFUSAL if all_refused and attempt <= 2 else None

    fleet.launcher.refuse = refuse
    report = _run(tmp_path, request, max_units_per_job=1)
    assert report["status"] == "pass"
    assert upload.call_count == 2
    first, second = _shards(report)
    assert fleet.launcher.attempts == {
        first["job_id"]: 4,
        second["job_id"]: 3 if all_refused else 1,
    }
    assert first["capacity_wait"]["waited_s"] == 20
    assert report["environment"]["remote"]["capacity_retry_passes"] == {
        "0": 1,
        "1": int(all_refused),
    }
    lines = capsys.readouterr().err.splitlines()
    assert sum("capacity retry pass 1 of 3" in line for line in lines) == 1
    assert any("will retry with backoff" in line for line in lines)
    assert not any("after the other shards finish" in line for line in lines)
    assert backoffs == [5]


@pytest.mark.parametrize("pending", [1, 2])
def test_resume_launches_submitted_ids_and_keeps_completed_rows(
    tmp_path, monkeypatch, pending, archived_fleet
):
    fleet = archived_fleet
    request = _request(
        tmp_path,
        count=5,
        max_units_per_job=2,
        max_concurrent_jobs=1,
        capacity_retries=0,
    )
    fleet.launcher.refuse = lambda job, _: (
        _NO_CAPACITY
        if "d0" in _staged_ids(fleet.specs[job])
        or (pending == 2 and "d4" in _staged_ids(fleet.specs[job]))
        else None
    )
    initial = _run(tmp_path, request)
    assert initial["status"] == "error"
    assert initial["passed"] == (3 if pending == 1 else 2)
    path = tmp_path / "out" / sb.BATCH_SHARDS_FILENAME
    before = json.loads(path.read_text())["shards"]
    assert sum(row["state"] == "submitted" for row in before) == pending
    assert set(initial["environment"]["remote"]["capacity_retry_passes"].values()) == {
        0
    }
    if pending == 1:
        # The old blocking map recorded only the request and deck groups.
        legacy = json.loads(path.read_text())
        legacy.pop("bucket_sha256")
        for row in legacy["shards"]:
            row.pop("inputs_sha256")
        path.write_text(json.dumps(legacy))
    upload = Mock(wraps=fleet.submit)
    monkeypatch.setattr(sb, "submit_job", upload)
    fleet.launcher.refuse = lambda job, attempt: None
    report = _run(tmp_path, request, resume=True)
    assert report["status"] == "pass"
    upload.assert_not_called()
    after = json.loads(path.read_text())["shards"]
    assert [row["job_id"] for row in after] == [row["job_id"] for row in before]
    assert all(row["state"] == "collected" for row in after)
    assert [u["id"] for u in report["units"]] == [d["id"] for d in request["decks"]]


@pytest.mark.parametrize("split_again", [True, False])
def test_changed_request_names_superseded_and_replacement_jobs(
    tmp_path, monkeypatch, capsys, split_again
):
    fleet, _ = _fleet(monkeypatch)
    request = _request(tmp_path, count=2, max_units_per_job=1, capacity_retries=0)
    fleet.launcher.refuse = lambda job, attempt: _NO_CAPACITY
    initial = _run(tmp_path, request)
    capsys.readouterr()
    request["decks"][0]["timeout_s"] += 5
    if not split_again:
        del request["batch"]["max_units_per_job"]
    fleet.launcher.refuse = lambda job, attempt: None
    report = _run(tmp_path, request, resume=True)
    remote = report["environment"]["remote"]
    jobs = (
        [row["job_id"] for row in remote["shards"]]
        if split_again
        else [remote["job_id"]] * 2
    )
    lines = capsys.readouterr().err.splitlines()
    for row, replacement in zip(_shards(initial), jobs, strict=True):
        assert any(
            f"klt sim --cancel {row['job_id']}" in line and replacement in line
            for line in lines
        )


@pytest.mark.parametrize("limit", [0, 2])
def test_deck_retry_limit_leaves_each_job_submitted(
    tmp_path, monkeypatch, capsys, limit
):
    fleet, clock = _fleet(monkeypatch)
    backoffs = _time_pass_backoffs(monkeypatch, clock)
    request = _request(tmp_path, count=2, max_units_per_job=1)
    fleet.launcher.refuse = lambda job, attempt: _CAP_REFUSAL
    code = main(
        [
            "sim",
            str(write_request(tmp_path, request)),
            "--backend",
            "batch",
            "--capacity-retries",
            str(limit),
            "-o",
            str(tmp_path / "out"),
            "--format",
            "json",
        ]
    )
    captured = capsys.readouterr()
    assert code == 4
    report = json.loads(captured.out)
    assert report["status"] == "error"
    assert report["environment"]["remote"]["capacity_retry_passes"] == {
        "0": limit,
        "1": limit,
    }
    assert list(fleet.launcher.attempts.values()) == [limit + 1] * 2
    assert backoffs == [5, 10][:limit]
    assert sum(clock.sleeps) == sum(backoffs)  # nothing else waited
    lines = captured.err
    assert lines.count("klt sim: capacity retry pass ") == limit
    assert lines.count("no further capacity retry pass this run") == 2
    doc = json.loads((tmp_path / "out" / sb.BATCH_SHARDS_FILENAME).read_text())
    assert all(r["state"] == "submitted" for r in doc["shards"])


def test_interrupt_in_deck_backoff_keeps_partial_report(tmp_path, monkeypatch):
    fleet, _ = _fleet(monkeypatch)
    request = _request(tmp_path, count=2, max_units_per_job=1)
    fleet.launcher.refuse = lambda job, attempt: (
        _NO_CAPACITY if "d0" in _staged_ids(fleet.specs[job]) else None
    )

    def interrupt(seconds):
        raise KeyboardInterrupt

    monkeypatch.setattr(sb.time, "sleep", interrupt)
    report = _run(tmp_path, request)
    remote = report["environment"]["remote"]
    assert remote["interrupted"]
    assert remote["capacity_retry_passes"] == {"0": 0, "1": 0}
    assert [u["status"] for u in report["units"]] == ["error", "pass"]
    assert list(fleet.launcher.attempts.values()) == [1, 1]


def test_changed_staged_deck_replaces_its_submitted_job(tmp_path, monkeypatch, capsys):
    fleet, _ = _fleet(monkeypatch)
    request = _request(tmp_path, count=2, max_units_per_job=1, capacity_retries=0)
    deck = tmp_path / "other.spice"
    deck.write_text("* before\n.end\n")
    request["decks"][0]["deck"] = deck.name
    fleet.launcher.refuse = lambda job, attempt: _NO_CAPACITY
    previous = _shards(_run(tmp_path, request))
    capsys.readouterr()
    deck.write_text("* after\n.end\n")
    fleet.launcher.refuse = lambda job, attempt: None
    new = _shards(_run(tmp_path, request, resume=True))
    assert new[0]["job_id"] != previous[0]["job_id"]
    assert new[1]["job_id"] == previous[1]["job_id"]
    assert f"klt sim --cancel {previous[0]['job_id']}" in capsys.readouterr().err


def _refused_map(tmp_path, fleet, request):
    fleet.launcher.refuse = lambda job, attempt: _NO_CAPACITY
    assert _run(tmp_path, request)["passed"] == 0
    path = tmp_path / "out" / sb.BATCH_SHARDS_FILENAME
    fleet.launcher.refuse = lambda job, attempt: None
    return path, json.loads(path.read_bytes())


@pytest.mark.parametrize("match", ["changed", "missing", "throttled"])
def test_legacy_resume_verifies_original_upload(
    tmp_path, archived_fleet, capsys, match, monkeypatch
):
    fleet = archived_fleet
    request = _request(tmp_path, count=2, max_units_per_job=1, capacity_retries=0)
    deck = tmp_path / "other.spice"
    deck.write_text("* stub-exit: 0\n")
    request["decks"][0]["deck"] = deck.name
    path, doc = _refused_map(tmp_path, fleet, request)
    old, unchanged = [row["job_id"] for row in doc["shards"]]
    del doc["bucket_sha256"]
    for row in doc["shards"]:
        del row["inputs_sha256"]
    path.write_text(json.dumps(doc))
    if match == "throttled":
        from klayout_tools.sim_errors import SimError

        read = sb._run_subprocess

        def throttle(argv, timeout_s):
            if "--recursive" in argv:
                return fake_completed(returncode=1, stderr="SlowDown")
            return read(argv, timeout_s)

        monkeypatch.setattr(sb, "_run_subprocess", throttle)
        with pytest.raises(SimError, match="SlowDown"):
            _run(tmp_path, request, resume=True)
        assert json.loads(path.read_bytes()) == doc
        assert len(fleet.specs) == 2
        return
    if match == "changed":
        deck.write_text("* stub-exit: 3\n")
    else:
        (tmp_path / "fleet" / old / "request.json").unlink()
    capsys.readouterr()
    report = _run(tmp_path, request, resume=True)
    first, second = _shards(report)
    assert first["job_id"] != old
    assert second["job_id"] == unchanged
    assert len(fleet.specs) == 3 and fleet.launcher.attempts[old] == 1
    assert report["units"][0]["status"] == ("error" if match == "changed" else "pass")
    assert first["job_id"] in (notice := capsys.readouterr().err)
    assert f"klt sim --cancel {old}" in notice


@pytest.mark.parametrize("evidence", ["status", "allocation"])
def test_submitted_row_with_launch_evidence_collects_without_launch(
    tmp_path, monkeypatch, evidence
):
    fleet, _ = _fleet(monkeypatch)
    request = _request(tmp_path, count=2, max_units_per_job=1, capacity_retries=0)
    path, doc = _refused_map(tmp_path, fleet, request)
    first, second = doc["shards"]
    if evidence == "status":
        fleet.statuses[first["job_id"]] = {"state": "done", "exit_code": "0"}
    else:
        first["allocation_confirmed"] = True
        path.write_text(json.dumps(doc))
    report = _run(tmp_path, request, resume=True)
    assert report["passed"] == 2 and len(fleet.specs) == 2
    assert fleet.launcher.attempts == {first["job_id"]: 1, second["job_id"]: 2}
    assert _shards(report)[0]["remote"]["client_launched_at"] is None
    assert [r["state"] for r in json.loads(path.read_bytes())["shards"]] == [
        "collected",
        "collected",
    ]


def test_resume_replans_groups_above_current_ceiling(tmp_path, monkeypatch, capsys):
    fleet, _ = _fleet(monkeypatch)
    request = _request(tmp_path, count=4, job_ceiling_check="split", capacity_retries=0)
    monkeypatch.setenv(sb.MAX_JOB_SECONDS_ENV, "180")
    path, doc = _refused_map(tmp_path, fleet, request)
    assert doc["deck_slices"] == [["d0", "d1"], ["d2", "d3"]]
    monkeypatch.setenv(sb.MAX_JOB_SECONDS_ENV, "150")
    capsys.readouterr()
    report = _run(tmp_path, request, resume=True)
    assert report["passed"] == 4
    replacements = json.loads(path.read_bytes())
    assert replacements["deck_slices"] == [[f"d{i}"] for i in range(4)]
    notices = capsys.readouterr().err.splitlines()
    for i, row in enumerate(doc["shards"]):
        line = next(
            line for line in notices if f"klt sim --cancel {row['job_id']}" in line
        )
        assert all(
            r["job_id"] in line for r in replacements["shards"][i * 2 : i * 2 + 2]
        )


def test_lower_ceiling_keeps_completed_and_still_fitting_groups(tmp_path, monkeypatch):
    fleet, _ = _fleet(monkeypatch)
    request = _request(tmp_path, count=5, job_ceiling_check="split", capacity_retries=0)
    monkeypatch.setenv(sb.MAX_JOB_SECONDS_ENV, "180")
    fleet.launcher.refuse = lambda job, attempt: (
        None if "d2" in _staged_ids(fleet.specs[job]) else _NO_CAPACITY
    )
    assert _run(tmp_path, request)["passed"] == 2
    path = tmp_path / "out" / sb.BATCH_SHARDS_FILENAME
    original = json.loads(path.read_bytes())["shards"]
    fleet.launcher.refuse = lambda job, attempt: None
    monkeypatch.setenv(sb.MAX_JOB_SECONDS_ENV, "150")
    assert _run(tmp_path, request, resume=True)["passed"] == 5
    doc = json.loads(path.read_bytes())
    assert doc["deck_slices"] == [["d0"], ["d1"], ["d2", "d3"], ["d4"]]
    assert doc["shards"][2] == {**original[1], "index": 2}
    assert doc["shards"][3]["job_id"] == original[2]["job_id"]
    assert len(fleet.specs) == 5


def test_interrupt_collecting_retry_reports_settled_shard(tmp_path, monkeypatch):
    from concurrent.futures import Future
    from threading import Event, current_thread, main_thread

    fleet, _ = _fleet(monkeypatch)
    request = _request(tmp_path, count=2, max_units_per_job=1, max_concurrent_jobs=1)
    fleet.launcher.refuse = lambda job, attempt: (
        _NO_CAPACITY
        if attempt == 1 and _staged_ids(fleet.specs[job]) == ["d0"]
        else None
    )
    retry_polled = Event()
    poll = fleet.poll

    def poll_job(config, job, **kwargs):
        if fleet.launcher.attempts[job] == 2:
            retry_polled.set()
        return poll(config, job, **kwargs)

    monkeypatch.setattr(sb, "poll_status", poll_job)
    future_result = Future.result

    def interrupt_once(future, *args, **kwargs):
        result = future_result(future, *args, **kwargs)
        if current_thread() is main_thread() and retry_polled.is_set():
            retry_polled.clear()
            raise KeyboardInterrupt
        return result

    monkeypatch.setattr(Future, "result", interrupt_once)
    report = _run(tmp_path, request)
    assert report["environment"]["remote"]["interrupted"]
    assert report["passed"] == 2
    assert all(row["state"] == "collected" for row in _shards(report))


@pytest.mark.parametrize(
    "invalid", ["schema", "json", "job_id", "state", "digest", "bucket_probe"]
)
def test_resume_refusal_preserves_map_and_submits_nothing(
    tmp_path, monkeypatch, capsys, invalid
):
    fleet, _ = _fleet(monkeypatch)
    request = _request(tmp_path, count=2, max_units_per_job=1, capacity_retries=0)
    monkeypatch.setenv(sb.BUCKET_ENV, request["batch"].pop("bucket"))
    path, doc = _refused_map(tmp_path, fleet, request)
    if invalid == "schema":
        doc["schema_version"] = 2
    elif invalid == "job_id":
        doc["shards"][1]["job_id"] = doc["shards"][0]["job_id"]
    elif invalid == "state":
        doc["shards"][0]["state"] = "unknown"
    elif invalid == "digest":
        doc["shards"][0]["inputs_sha256"] = "incomplete"
    elif invalid == "bucket_probe":
        del doc["bucket_sha256"]
        monkeypatch.setattr(
            sb, "job_exists", Mock(side_effect=sb.BatchError("AccessDenied"))
        )
    path.write_text("{" if invalid == "json" else json.dumps(doc))
    before = path.read_bytes()
    attempts = fleet.launcher.attempts.copy()
    capsys.readouterr()
    code = main(
        [
            "sim",
            str(write_request(tmp_path, request)),
            "--backend",
            "batch",
            "--resume",
            "-o",
            str(path.parent),
            "--format",
            "json",
        ]
    )
    assert code == 1
    error = json.loads(capsys.readouterr().err)["error"]
    if invalid == "bucket_probe":
        assert "AccessDenied" in error["message"]
    else:
        assert error["code"] == sb.BATCH_SHARD_MANIFEST_CODE
    assert path.read_bytes() == before
    assert len(fleet.specs) == 2 and fleet.launcher.attempts == attempts


@pytest.mark.parametrize("change_profile", [False, True])
def test_resume_reconciles_lost_upload_acknowledgements(
    tmp_path, monkeypatch, archived_fleet, change_profile, capsys
):
    fleet = archived_fleet
    request = _request(tmp_path, count=2, max_units_per_job=1)
    upload = sb.submit_job

    def lose_ack(*args, **kwargs):
        upload(*args, **kwargs)
        raise sb.BatchError("connection lost")

    monkeypatch.setattr(sb, "submit_job", lose_ack)
    assert _run(tmp_path, request)["passed"] == 0
    path = tmp_path / "out" / sb.BATCH_SHARDS_FILENAME
    rows = json.loads(path.read_bytes())["shards"]
    assert all(row["state"] == "pending" for row in rows)
    monkeypatch.setattr(sb, "submit_job", upload)
    if change_profile:
        request["batch"]["profile"] = "alternate"
        report = _run(tmp_path, request, resume=True)
        assert report["passed"] == 2
        lines = capsys.readouterr().err.splitlines()
        for row, replacement in zip(rows, _shards(report), strict=True):
            assert any(
                row["job_id"] in line and replacement["job_id"] in line
                for line in lines
            )
        return
    report = _run(tmp_path, request, resume=True)
    assert report["passed"] == 2
    assert set(fleet.specs) == {row["job_id"] for row in rows}
    assert fleet.launcher.attempts == dict.fromkeys(fleet.specs, 1)
