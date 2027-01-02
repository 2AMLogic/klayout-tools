"""Which error a split ``--submit-only`` reports for mixed launch outcomes
(issues #12569 and #12586)."""

import json
import threading

import pytest

from helpers.subprocess_fakes import fake_completed
from klayout_tools import sim_batch as sb
from klayout_tools import sim_batch_submit_dispatch
from klayout_tools.cli import main
from test_sim_batch import (
    _CAP_REFUSAL,
    _CAPACITY_REFUSAL,
    _batch_request,
    _FakeRunner,
    _write_body,
    _write_request,
)
from test_sim_batch_async import _stderr_json
from test_sim_batch_launch_timeout import timed_out
from test_sim_decks_batch_split import _request


def _submit_shards(tmp_path, monkeypatch, capsys, decks, outcomes):
    """Let all paid launches start before any failure can stop dispatch."""
    runner = _FakeRunner()
    count = len(outcomes)
    barrier = threading.Barrier(count, timeout=20)

    def serve(argv, timeout_s):
        if argv[1:3] == ["launch", "--job"] and "--apply" in argv:
            barrier.wait()
        return runner(argv, timeout_s)

    monkeypatch.setattr(sb, "_run_subprocess", serve)
    monkeypatch.setattr(sim_batch_submit_dispatch, "dispatch_width", lambda: count)
    # Shard order differs from lexical order.
    names = [f"klt-sim-{i}" for i in reversed(range(count))]
    jobs = iter(names)
    monkeypatch.setattr(sb, "new_job_id", lambda: next(jobs))
    for name, outcome in zip(names, outcomes, strict=True):
        runner.queue(f"launch --job {name} --apply", outcome)
    if decks:
        request = _request(tmp_path, count=count)
    else:
        _write_body(tmp_path)
        request = _batch_request(
            tmp_path, corners={"temperature_c": list(range(count))}
        )
    path = _write_request(tmp_path, request)
    outdir = tmp_path / "out"
    args = ["sim", str(path), "-o", str(outdir), "--submit-only", "--format", "json"]
    args += ["--max-units-per-job", "1", "--wait-for-capacity", "0"]
    report = tmp_path / "submission.json"
    args += ["--report-out", str(report)]

    assert main(args) == 1
    error = _stderr_json(capsys)["error"]
    assert json.loads(report.read_text())["error"] == error
    manifest = outdir / "batch-shards.json"
    shards = json.loads(manifest.read_text())["shards"]
    assert [row["job_id"] for row in shards] == names
    assert f"--attach {manifest}" in error["message"]
    return error, shards


def _credentials_failure():
    return fake_completed(returncode=255, stderr="Unable to locate credentials")


@pytest.mark.parametrize("decks", [False, True], ids=["corners", "decks"])
@pytest.mark.parametrize("unknown", [0, 1])
@pytest.mark.parametrize(
    "refusal", [_CAPACITY_REFUSAL, _CAP_REFUSAL], ids=["spot", "cap"]
)
@pytest.mark.parametrize("failure", [timed_out, _credentials_failure])
def test_unknown_shard_outranks_a_capacity_refusal_in_either_order(
    tmp_path, monkeypatch, capsys, decks, unknown, refusal, failure
):
    outcomes = [fake_completed(returncode=75, stderr=refusal)]
    outcomes.insert(unknown, failure())
    error, shards = _submit_shards(tmp_path, monkeypatch, capsys, decks, outcomes)
    job = shards[unknown]["job_id"]
    refused = shards[1 - unknown]["job_id"]
    assert error["code"] == "batch_launch_unknown"
    assert error["job_id"] == job
    assert error["unconfirmed_job_ids"] == [job]
    for flag in ("--job-status", "--cancel"):
        assert f"{flag} {job}" in error["message"]
    assert f"job {refused}): submitted (" in error["message"]
    assert shards[unknown]["state"] == "launching"
    assert shards[1 - unknown]["state"] == "submitted"


@pytest.mark.parametrize("decks", [False, True], ids=["corners", "decks"])
def test_first_unconfirmed_job_precedes_a_later_explicit_unknown(
    tmp_path, monkeypatch, capsys, decks
):
    error, shards = _submit_shards(
        tmp_path, monkeypatch, capsys, decks, [_credentials_failure(), timed_out()]
    )
    jobs = [row["job_id"] for row in shards]
    assert [row["state"] for row in shards] == ["launching", "launching"]
    assert error["code"] == "batch_launch_unknown"
    assert error["job_id"] == jobs[0]
    assert error["unconfirmed_job_ids"] == jobs
    assert "AWS credential resolution failed" in error["message"]
    assert f"Job {jobs[1]} may still start" in error["message"]
    assert all(f"--cancel {job}" in error["message"] for job in jobs)


def _exhausted():
    return fake_completed(returncode=76, stderr="job has used its launch ceiling")


def _out_of_capacity():
    return fake_completed(returncode=75, stderr=_CAPACITY_REFUSAL)


@pytest.mark.parametrize("decks", [False, True], ids=["corners", "decks"])
def test_confirmed_launch_and_capacity_refusal_do_not_hide_an_unconfirmed_job(
    tmp_path, monkeypatch, capsys, decks
):
    outcomes = [fake_completed(), _out_of_capacity(), _credentials_failure()]
    error, shards = _submit_shards(tmp_path, monkeypatch, capsys, decks, outcomes)
    assert [row["state"] for row in shards] == ["launched", "submitted", "launching"]
    job = shards[2]["job_id"]
    assert error["code"] == "batch_launch_unknown"
    assert error["job_id"] == job
    assert error["unconfirmed_job_ids"] == [job]
    assert "launched_job_ids" not in error
    assert "limit" not in error


@pytest.mark.parametrize("decks", [False, True], ids=["corners", "decks"])
@pytest.mark.parametrize(
    ("launches", "code"),
    [
        ((_exhausted, _exhausted), "batch_launch_attempts_exhausted"),
        ((_exhausted, _out_of_capacity), "batch_launch_attempts_exhausted"),
        ((_out_of_capacity, _exhausted), "batch_launch_attempts_exhausted"),
        ((_exhausted, timed_out), "batch_launch_unknown"),
        ((timed_out, _exhausted), "batch_launch_unknown"),
        ((_exhausted, _credentials_failure), "batch_launch_unknown"),
    ],
)
def test_a_launch_ceiling_refusal_is_not_an_unknown_launch(
    tmp_path, monkeypatch, capsys, decks, launches, code
):
    """Exit 76 launches nothing, so it keeps its own code unless another
    shard's launch may still start. Its row stays ``launching`` either way."""
    error, shards = _submit_shards(
        tmp_path, monkeypatch, capsys, decks, [launch() for launch in launches]
    )
    left = [row["job_id"] for row in shards if row["state"] == "launching"]
    assert len(left) == 2 - launches.count(_out_of_capacity)
    assert error["code"] == code
    assert error["unconfirmed_job_ids"] == left
    assert error.get("job_id") == (left[0] if code == "batch_launch_unknown" else None)
    assert "job has used its launch ceiling" in error["message"]
