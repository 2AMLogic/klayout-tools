"""Which job a batch set's stderr notices name after a refused or unknown launch.

Split from ``test_sim_batch_launch_timeout.py`` to keep both files under the
size limit.
"""

import json

import pytest

from helpers.subprocess_fakes import fake_completed
from klayout_tools import sim_batch as sb
from klayout_tools.cli import main
from test_sim_batch import (
    _FakeRunner,
    _grade_shard_reports,
    _install_fake_batch_transport,
    _sharded_set_request,
    _split_runner,
    _write_body,
    _write_request,
)
from test_sim_batch_fleet_status import inventory
from test_sim_batch_launch_timeout import timed_out
from test_sim_decks_batch_split import _request


@pytest.mark.parametrize(("unknown", "retries"), [(0, 0), (1, 1)])
def test_blocking_set_names_each_deck_launch_outcome(
    tmp_path, monkeypatch, capsys, unknown, retries
):
    runner = _install_fake_batch_transport(monkeypatch, runner=_FakeRunner())
    names = ["klt-sim-first", "klt-sim-second"]
    jobs = iter(names)
    monkeypatch.setattr(sb, "new_job_id", lambda: next(jobs))
    timed_out_job, refused = names[unknown], names[1 - unknown]
    runner.queue(f"launch --job {timed_out_job} --apply", timed_out())
    runner.queue(f"{timed_out_job}/status.json", fake_completed(returncode=1))
    runner.queue("status --json", fake_completed(json.dumps(inventory())))
    runner.queue(
        f"launch --job {refused} --apply",
        fake_completed(returncode=75, stderr="no capacity in any of the pools"),
    )
    path = _write_request(tmp_path, _request(tmp_path, count=2, max_units_per_job=1))
    out = tmp_path / "out"
    args = ["sim", "--batch-set", str(path), "-o", str(out), "--format", "json"]
    assert (
        main([*args, "--wait-for-capacity", "0", "--capacity-retries", str(retries)])
        == 4
    )
    captured = capsys.readouterr()
    (member,) = json.loads(captured.out)["requests"]
    with open(member["report"]) as report:
        units = json.load(report)["units"]
    assert units[unknown]["diagnostics"][0]["code"] == "batch_launch_unknown"
    assert units[1 - unknown]["diagnostics"][0]["code"] == "batch_no_capacity"
    shards = json.loads((out / path.stem / sb.BATCH_SHARDS_FILENAME).read_text())[
        "shards"
    ]
    assert shards[unknown]["state"] == "launching"
    assert shards[1 - unknown]["state"] == "submitted"
    notices = [
        line
        for line in captured.err.splitlines()
        if line.startswith("klt sim: notice:")
    ]
    (uncertain,) = [line for line in notices if timed_out_job in line]
    (queued,) = [line for line in notices if refused in line]
    assert f"batch job {timed_out_job} (batch_launch_unknown)" in uncertain
    assert (
        "may still start" in uncertain and f"--job-status {timed_out_job}" in uncertain
    )
    assert "not launched" not in uncertain and "--cancel" not in uncertain
    assert f"batch job {refused} (batch_no_capacity)" in queued
    assert "not launched" in queued and f"--cancel {refused}" in queued
    assert not runner.argvs_matching("cancel")
    assert len(runner.argvs_matching("--apply")) == 2


def test_corner_shard_retry_never_suggests_cancelling_the_job(
    tmp_path, monkeypatch, capsys
):
    runner, _ = _split_runner(monkeypatch)
    _grade_shard_reports(runner, monkeypatch)
    jobs = iter(["klt-sim-first", "klt-sim-second"])
    monkeypatch.setattr(sb, "new_job_id", lambda: next(jobs))
    runner.queue(
        "launch --job klt-sim-first --apply",
        fake_completed(returncode=75, stderr="no capacity in any of the pools"),
    )
    # The retry checks the refused job on both sides of an empty inventory.
    runner.queue("status --json", fake_completed(json.dumps(inventory())))
    for _ in range(2):
        runner.queue(
            "klt-sim-first/status.json",
            fake_completed(returncode=1, stderr="NoSuchKey"),
        )
    monkeypatch.setattr(sb, "_abortable_sleep", lambda _: runner.sleep)
    _write_body(tmp_path)
    path = _sharded_set_request(tmp_path, "corners.json")
    args = ["sim", path, "-o", str(tmp_path / "out"), "--format", "json"]
    assert main([*args, "--wait-for-capacity", "0", "--capacity-retries", "1"]) == 0
    captured = capsys.readouterr()
    assert json.loads(captured.out)["passed"] == 4
    assert len(runner.argvs_matching("--apply", "klt-sim-first")) == 2
    assert "capacity retry pass 1 of 1" in captured.err
    assert "--cancel" not in captured.err
    assert "replace <request>" not in captured.err
