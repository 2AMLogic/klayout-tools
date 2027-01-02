"""A paid launch timeout with and without a stalled supervisor (#12619)."""

from __future__ import annotations

import io
import json
import os
import signal
import subprocess
import sys
from pathlib import Path
from unittest.mock import Mock

import pytest

from helpers import batch_launch_harness as harness
from helpers.batch_aws_shim import uploaded_jobs
from helpers.batch_launch_harness import (
    _assert_launchers_end,
    _Client,
    _is_gone,
    _launchers_up,
)
from helpers.subprocess_fakes import fake_completed
from klayout_tools import sim_batch as sb
from klayout_tools import sim_batch_launch_process as launch_process
from klayout_tools import sim_batch_launch_supervisor as supervisor
from test_sim_batch import _shard_resume_fixture
from test_sim_batch_fleet_status import AT, instance, inventory

pytestmark = pytest.mark.skipif(os.name != "posix", reason="process groups")
fleet, lifeline = harness.fleet, harness.lifeline


def _supervisor_pid(launcher: int, client: _Client) -> int:
    """Verify both parent links before stopping just this stub's supervisor."""

    def parent(pid: int) -> int:
        stat = Path(f"/proc/{pid}/stat").read_text()
        return int(stat.rsplit(")", 1)[1].split()[1])

    pid = parent(launcher)
    assert parent(pid) == client.process.pid
    argv = Path(f"/proc/{pid}/cmdline").read_bytes().split(b"\0")
    assert os.fsencode(launch_process._SUPERVISOR) in argv
    return pid


@pytest.mark.parametrize("stall", [False, True], ids=["responsive", "one-stalled"])
def test_paid_timeout_accounts_for_both_groups_at_client_exit(
    fleet, monkeypatch, stall
):
    if stall and sys.platform != "linux":
        pytest.skip("verify the supervisor through /proc")
    # Use the harness's TERM grace and shorten the extra reporting wait.
    code = harness._CLIENT.replace(
        "from klayout_tools.cli",
        "sim_batch_launch_process._REPORT_SLACK_S = 1.0\nfrom klayout_tools.cli",
    )
    monkeypatch.setattr(harness, "_CLIENT", code)
    request = fleet.request(
        corners={"temperature_c": [-40, 125]},
        batch={"launch_timeout_s": 3, "poll_timeout_s": 1},
    )
    out = fleet.root / "out"
    args = [request, "--backend", "batch", "--hosts", "2", "-o", str(out)]
    args += ["--format", "json"]
    client = _Client(fleet, args)
    _launchers_up(client, fleet, 2)
    groups = fleet.running()
    delayed = next(iter(groups)) if stall else None
    paused = _supervisor_pid(groups[delayed][0], client) if delayed else None
    try:
        if paused:
            os.kill(paused, signal.SIGSTOP)
        status, _, stderr = client.finish(timeout_s=20)
        # No eventual-exit polling, teardown or SIGCONT before this snapshot.
        gone = {job: [_is_gone(pid) for pid in pids] for job, pids in groups.items()}
        assert status == 4, stderr
        rows = json.loads((out / "batch-shards.json").read_text())["shards"]
        assert {row["job_id"] for row in rows} == set(groups)
        warnings = [
            line for line in stderr.splitlines() if "cleanup incomplete" in line
        ]
        assert len(warnings) == int(stall)
        for row in rows:
            job = row["job_id"]
            assert row["state"] == "launching" and row["launched_at"] is None
            assert row["launch_outcome_unknown"] is True
            if job == delayed:
                assert gone[job] == [False, False]
                launcher, _ = groups[job]
                assert row["local_cleanup_incomplete"] is True
                assert row["local_launcher_pid"] == launcher
                (warning,) = warnings
                assert job in warning and f"PID {launcher}" in warning
            else:
                assert gone[job] == [True, True]
                assert "local_cleanup_incomplete" not in row
                assert "local_launcher_pid" not in row
                assert all(job not in line for line in warnings)

        # Even while one launcher can still pay, a resume only probes both IDs.
        uploads, launches = uploaded_jobs(fleet.root), fleet.launches()
        assert sorted(uploads) == sorted(launches) == sorted(groups)
        status, _, stderr = _Client(fleet, [*args, "--resume"]).finish()
        assert status == 4, stderr
        assert uploaded_jobs(fleet.root) == uploads and fleet.launches() == launches
        resumed = json.loads((out / "batch-shards.json").read_text())["shards"]
        assert [row["job_id"] for row in resumed] == [row["job_id"] for row in rows]
        assert all(row["launch_outcome_unknown"] is True for row in resumed)
    finally:
        if paused:
            os.kill(paused, signal.SIGCONT)
        _assert_launchers_end(fleet)


@pytest.mark.parametrize("live", [True, False], ids=["group-present", "group-gone"])
def test_missing_supervisor_report_checks_the_group_without_signalling(
    fleet, lifeline, monkeypatch, live
):
    """The group can be gone even if the supervisor missed its reporting window."""
    stalled = Mock()
    stalled.communicate.side_effect = subprocess.TimeoutExpired("supervisor", 3)
    probe = Mock(return_value=live)
    monkeypatch.setattr(launch_process, "_signal_group", probe)
    read_fd, write_fd = os.pipe()
    with os.fdopen(read_fd, "rb"), os.fdopen(write_fd, "wb"):
        # Leave the writer open with only the launcher's PID in the pipe.
        supervisor._admit(lifeline[0], [], write_fd)
        with pytest.raises(subprocess.TimeoutExpired) as caught:
            launch_process._communicate(stalled, io.BytesIO(), read_fd, fleet.argv(), 3)

    probe.assert_called_once_with(os.getpid(), 0)
    assert caught.value.cmd == fleet.argv() and caught.value.timeout == 3
    assert isinstance(caught.value, launch_process.LaunchCleanupTimeout) is live


@pytest.mark.parametrize("listed", [True, False], ids=["inventory", "status"])
def test_fleet_confirmation_preserves_the_local_warning(
    tmp_path, monkeypatch, capsys, listed
):
    runner, run, path = _shard_resume_fixture(tmp_path, monkeypatch)
    job = "klt-sim-delayed"
    jobs = iter([job, "klt-sim-peer"])
    monkeypatch.setattr(sb, "new_job_id", lambda: next(jobs))
    runner.queue(
        f"launch --job {job} --apply",
        launch_process.LaunchCleanupTimeout(["provision"], 3, 12345),
    )
    if listed:
        runner.queue(f"{job}/status.json", fake_completed(returncode=1))
    fleet_status = inventory(instance("i-fixture", job, AT)) if listed else inventory()
    runner.queue("status --json", fake_completed(json.dumps(fleet_status)))

    corners, _, _ = run()

    assert all(corner["status"] == "pass" for corner in corners)
    assert len(runner.argvs_matching("--apply")) == 2
    rows = {row["job_id"]: row for row in json.loads(path.read_text())["shards"]}
    assert rows[job]["state"] == "collected" and not rows[job]["launch_outcome_unknown"]
    assert rows[job]["local_cleanup_incomplete"] is True
    assert rows[job]["local_launcher_pid"] == 12345
    assert "local_launcher_pid" not in rows["klt-sim-peer"]
    assert "PID 12345" in capsys.readouterr().err
