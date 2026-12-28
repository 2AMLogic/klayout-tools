"""A ``--submit-only`` retry stays safe when local writes fail (issue #11253).

No job is launched unless its ``launching`` state reached the shard map, a map
that lags behind the fleet never relaunches or replaces a launched job, a saved
map refuses ``--submit-token``, and a completion record outlives a submit record
that cannot be written."""

from __future__ import annotations

import errno
import json
from pathlib import Path

import pytest

from helpers.subprocess_fakes import fake_completed
from klayout_tools import sim, sim_batch_launch_record, sim_batch_shard_map
from klayout_tools import sim_batch as sb
from klayout_tools import sim_batch_submit_record as sbr
from klayout_tools.cli import main
from klayout_tools.sim import SimError
from klayout_tools.sim_batch_complete import COMPLETE_FILENAME
from test_sim_batch import _split_runner
from test_sim_batch_async import _launch_dies_on
from test_sim_batch_async_hosts import _cli_error, _cli_request
from test_sim_batch_complete_resume import _complete_run

pytestmark = pytest.mark.usefixtures("bare_name_ngspice_resolution")


def _two_shard_submit(tmp_path, monkeypatch):
    runner, _ = _split_runner(monkeypatch)
    _, cli = _cli_request(tmp_path)
    submit = [*cli, "--submit-only", "--hosts", "2", "--max-concurrent-jobs", "2"]
    return runner, cli, submit, tmp_path / "out" / sb.BATCH_SHARDS_FILENAME


def _launched(runner) -> list[str]:
    return [
        argv[argv.index("--job") + 1]
        for argv in runner.argvs_matching("launch", "--apply")
    ]


def _uploads(runner, since: int) -> list[list[str]]:
    return [a for a in runner.calls[since:] if a[-1] == "--only-show-errors"]


def _answer(monkeypatch, suffix: str, response) -> None:
    """Answer every command ending in ``suffix`` with ``response``."""
    transport = sb._run_subprocess

    def serve(argv, timeout_s):
        if " ".join(argv).endswith(suffix):
            return response
        return transport(argv, timeout_s)

    monkeypatch.setattr(sb, "_run_subprocess", serve)


def _rewrite(path: Path, change) -> None:
    document = json.loads(path.read_text())
    change(document)
    path.write_text(json.dumps(document))


def test_a_launch_that_cannot_be_recorded_is_not_made(tmp_path, capsys, monkeypatch):
    runner, _, submit, path = _two_shard_submit(tmp_path, monkeypatch)
    publish = sim_batch_shard_map._publish_batch_json
    published: list[str] = []

    def full_after_the_first_map(target, document):
        if target == str(path):
            if published:
                raise OSError(errno.ENOSPC, "No space left on device")
            published.append(target)
        publish(target, document)

    with monkeypatch.context() as full:
        full.setattr(
            sim_batch_shard_map, "_publish_batch_json", full_after_the_first_map
        )
        assert main(submit) == 1
    error = _cli_error(capsys)
    assert error["code"] == sim_batch_launch_record.RECEIPT_UNWRITABLE_CODE
    assert "was not launched" in error["message"]
    assert str(path) in error["message"]
    assert _launched(runner) == []

    assert main(submit) == 0
    receipt = json.loads(capsys.readouterr().out)
    assert _launched(runner) == [shard["job_id"] for shard in receipt["shards"]]


@pytest.mark.parametrize("state", ["submitted", "pending"])
def test_a_retry_leaves_alone_a_launched_job_its_map_calls_unlaunched(
    tmp_path, capsys, monkeypatch, state
):
    runner, _, submit, path = _two_shard_submit(tmp_path, monkeypatch)
    assert main(submit) == 0
    launched, calls = _launched(runner), len(runner.calls)
    _rewrite(path, lambda doc: [row.update(state=state) for row in doc["shards"]])
    # An empty contract is no reason to replace that of a running job.
    _answer(monkeypatch, "/job.json -", fake_completed(""))

    assert main(submit) == 0, capsys.readouterr().err
    assert _launched(runner) == launched
    assert _uploads(runner, calls) == []
    rows = json.loads(path.read_text())["shards"]
    assert [row["state"] for row in rows] == ["launched", "launched"]


def test_a_retry_launches_nothing_while_a_status_cannot_be_read(
    tmp_path, capsys, monkeypatch
):
    runner, _, submit, path = _two_shard_submit(tmp_path, monkeypatch)
    with monkeypatch.context() as interrupted:
        _launch_dies_on(interrupted, nth=2)
        assert main(submit) == 1
    capsys.readouterr()
    before, launched, calls = path.read_bytes(), _launched(runner), len(runner.calls)
    denied = "An error occurred (AccessDenied) when calling the GetObject operation"
    _answer(monkeypatch, "/status.json -", fake_completed(returncode=1, stderr=denied))

    assert main(submit) == 1
    assert _cli_error(capsys)["code"] == sim_batch_launch_record.STATUS_UNREADABLE_CODE
    assert path.read_bytes() == before
    assert _launched(runner) == launched
    assert _uploads(runner, calls) == []


def test_a_saved_one_job_corner_map_refuses_the_token(tmp_path, capsys, monkeypatch):
    runner, cli, submit, path = _two_shard_submit(tmp_path, monkeypatch)
    assert main(submit) == 0
    capsys.readouterr()

    def keep_one_job(document):
        rows = document["shards"]
        units = [unit for row in rows for unit in row["units"]]
        document["hosts"] = 1
        document["shards"] = [
            {
                **rows[0],
                "state": "submitted",
                "units": units,
                "units_sha256": sb._ids_digest(units),
            }
        ]

    _rewrite(path, keep_one_job)
    before, calls = path.read_bytes(), len(runner.calls)

    assert main([*cli, "--submit-only", "--submit-token", "attempt-11327"]) == 1
    error = _cli_error(capsys)
    assert error["code"] == sbr.SUBMIT_TOKEN_UNSUPPORTED_CODE
    assert "saved batch-shards.json" in error["message"]
    assert path.read_bytes() == before
    assert not [a for a in runner.calls[calls:] if "--apply" in a]
    assert _uploads(runner, calls) == []


def test_an_unwritable_submit_record_keeps_the_record_and_the_free_resume(
    tmp_path, monkeypatch
):
    fleet, path, artifacts, _ = _complete_run(tmp_path, monkeypatch)
    record = artifacts / COMPLETE_FILENAME
    before, launches = record.read_bytes(), fleet.launches()
    fleet.uploads.clear()

    def full(target):
        raise OSError(errno.ENOSPC, "No space left on device")

    with monkeypatch.context() as unwritable:
        unwritable.setattr(sbr, "_sync", full)
        with pytest.raises(SimError) as exc:
            sim.run_sim(
                path,
                artifacts_dir=str(artifacts),
                submit_only=True,
                max_units_per_job=30,
                max_concurrent_jobs=6,
            )
    assert exc.value.code == sbr.SUBMIT_RECORD_UNWRITABLE_CODE
    assert record.read_bytes() == before
    assert fleet.uploads == [] and fleet.launches() == launches

    resumed = sim.run_sim(path, artifacts_dir=str(artifacts), resume=True)
    assert resumed["status"] == "pass"
    assert fleet.uploads == [] and fleet.launches() == launches
