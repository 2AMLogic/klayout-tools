"""Capacity recovery through a blocking split deck request and a later resume."""

import json
from unittest.mock import Mock

import pytest

from klayout_tools import sim_batch as sb
from klayout_tools.cli import main
from test_sim_batch import _CAP_REFUSAL
from test_sim_batch_capacity_retry import _NO_CAPACITY
from test_sim_decks import write_request
from test_sim_decks_batch_split import _request, _run, _staged_ids
from test_sim_decks_split_capacity import _fleet, _shards


@pytest.mark.parametrize("all_refused", [True, False])
def test_deck_pass_relaunches_only_refused_jobs(
    tmp_path, monkeypatch, capsys, all_refused
):
    fleet, clock = _fleet(monkeypatch)
    upload = Mock(wraps=fleet.submit)
    monkeypatch.setattr(sb, "submit_job", upload)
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
    assert any("after the other shards finish" in line for line in lines)
    assert clock.sleeps.count(5) == 1


@pytest.mark.parametrize("pending", [1, 2])
def test_resume_launches_submitted_ids_and_keeps_completed_rows(
    tmp_path, monkeypatch, pending
):
    fleet, _ = _fleet(monkeypatch)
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
    assert clock.sleeps == [5, 10][:limit]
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


def test_runner_version_refusal_prevents_a_new_wave(tmp_path, monkeypatch):
    fleet, clock = _fleet(monkeypatch, status={"state": "failed", "exit_code": "87"})
    request = _request(tmp_path, count=2, max_units_per_job=1, max_concurrent_jobs=1)
    fleet.launcher.refuse = lambda job, attempt: (
        _NO_CAPACITY if "d0" in _staged_ids(fleet.specs[job]) else None
    )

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
    assert report["status"] == "error" and clock.sleeps == []
    assert report["environment"]["remote"]["capacity_retry_passes"] == {"0": 0, "1": 0}
    assert list(fleet.launcher.attempts.values()) == [1, 1]
