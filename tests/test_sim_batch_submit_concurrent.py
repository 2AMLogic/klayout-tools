"""A corner ``--submit-only`` launches as many shards at once as the process
runs launchers (issue #12300): on the fake transport, and for the interrupt on
the fake fleet of ``helpers.batch_launch_harness``.
"""

from __future__ import annotations

import json
import os
import signal
import threading
import time
from pathlib import Path

import pytest

from helpers import batch_launch_harness as harness
from helpers.batch_aws_shim import uploaded_jobs
from helpers.batch_launch_harness import (
    _assert_launchers_end,
    _assert_no_later_launch,
    _Client,
)
from helpers.subprocess_fakes import fake_completed, job_id_of, job_upload_of
from klayout_tools import sim_batch as sb
from klayout_tools import sim_batch_launch, sim_batch_launch_record
from klayout_tools import sim_batch_submit_dispatch as dispatch
from klayout_tools.cli import main
from test_sim_batch import (
    _SET_MEASUREMENT,
    _batch_request,
    _grade_shard_reports,
    _split_runner,
    _write_body,
)
from test_sim_batch_fleet_status import EARLY, instance, inventory
from test_sim_batch_refusal import _CAPACITY_CASES

fleet = harness.fleet  # its fixture

#: Captured before ``conftest`` pins it to one for every test.
_WIDTH = dispatch.dispatch_width

UNITS = 6
_TEMPERATURES = list(range(UNITS))
_CORNER_IDS = [f"default/1.800V/{t}C" for t in _TEMPERATURES]
_NO_CAPACITY = "error: no capacity in any of the 30 pools after 3 attempt(s)"
#: The sharded receipt's fields, which concurrent dispatch leaves as they were.
_RECEIPT_FIELDS = {
    "schema_version",
    "status",
    "sharded",
    "shards",
    "manifest_path",
    "bucket",
    "region",
    "jobs_prefix",
    "launched_at",
    "request_sha256",
    "unit_count",
    "job_ceiling",
}


def _until(predicate) -> None:
    deadline = time.monotonic() + 20
    while not predicate():
        assert time.monotonic() < deadline, "condition never held"
        time.sleep(0.01)


class _Submit:
    """``klt sim --submit-only`` of :data:`UNITS` one-unit shards, under a
    process launch limit, on the fake transport."""

    def __init__(self, tmp_path, monkeypatch, *, limit: int) -> None:
        monkeypatch.setattr(dispatch, "dispatch_width", _WIDTH)
        # So that the limit asked for holds on a host of any size.
        monkeypatch.setattr(sim_batch_launch, "SPAWN_SLOTS", 8)
        gate = sim_batch_launch.LaunchGate(poll_s=0.01)
        monkeypatch.setattr(sim_batch_launch, "_launch_gate", gate)
        monkeypatch.setenv(sim_batch_launch.MAX_LAUNCHES_ENV, str(limit))
        monkeypatch.delenv(sb.MAX_JOB_SECONDS_ENV, raising=False)
        self.runner, _ = _split_runner(monkeypatch)
        _grade_shard_reports(self.runner, monkeypatch)
        # A job has a job.json once this fleet was sent one.
        monkeypatch.setattr(
            sb, "job_exists", lambda _config, job, **_kw: job in self.uploaded()
        )
        _write_body(tmp_path)
        request = _batch_request(
            tmp_path,
            corners={"supply_v": {"vdd": [1.8]}, "temperature_c": _TEMPERATURES},
            measurements=[_SET_MEASUREMENT],
            options={"timeout_s": 120},
        )
        path = tmp_path / "corners.json"
        path.write_text(json.dumps(request))
        self.map = tmp_path / "out" / sb.BATCH_SHARDS_FILENAME
        self.cli = ["sim", str(path), "--backend", "batch", "-o", str(tmp_path / "out")]
        self.cli += ["--max-units-per-job", "1", "--format", "json"]
        self.monkeypatch = monkeypatch
        #: The job of every paid launch command :meth:`on_launch` saw.
        self.asked: list[str] = []

    def on_launch(self, hook) -> None:
        """Run ``hook(row)`` inside each paid launch command, with the job's
        map row as it stands then; a response it returns is the command's."""
        transport = sb._run_subprocess

        def serve(argv, timeout_s):
            if argv[1:3] == ["launch", "--job"] and "--apply" in argv:
                self.asked.append(argv[3])
                if (response := hook(self.row(argv[3]))) is not None:
                    return response
            return transport(argv, timeout_s)

        self.monkeypatch.setattr(sb, "_run_subprocess", serve)

    def rows(self) -> list[dict]:
        return json.loads(self.map.read_text())["shards"]

    def row(self, job_id: str) -> dict:
        [row] = [row for row in self.rows() if row["job_id"] == job_id]
        return row

    def launched(self) -> list[str]:
        argvs = self.runner.argvs_matching("launch", "--apply")
        return [argv[argv.index("--job") + 1] for argv in argvs]

    def uploaded(self) -> list[str]:
        pairs = filter(None, map(job_upload_of, self.runner.calls))
        return [job_id_of(key) for _source, key in pairs]

    def submit(self) -> int:
        return main([*self.cli, "--submit-only"])


def _cli_error(capsys) -> dict:
    stderr = capsys.readouterr().err
    return json.loads(stderr[stderr.index("{\n") :])["error"]


def test_the_launch_phase_runs_the_launch_limit_at_once(tmp_path, monkeypatch, capsys):
    run = _Submit(tmp_path, monkeypatch, limit=2)
    rounds: list[None] = []
    # Every launch command waits for a second one: a serial dispatcher would
    # break the barrier, and UNITS launches end in UNITS / 2 launch times.
    pair = threading.Barrier(2, action=lambda: rounds.append(None))
    states: list[str] = []

    def launch(row):
        # Each job's own transition is on disk before its paid command.
        states.append(row["state"])
        pair.wait(timeout=20)

    run.on_launch(launch)

    assert run.submit() == 0, capsys.readouterr().err
    assert len(rounds) == UNITS // 2 <= 4
    assert states == ["launching"] * UNITS
    assert sorted(run.launched()) == sorted(row["job_id"] for row in run.rows())


def test_the_receipt_is_in_shard_order_however_the_launches_finish(
    tmp_path, monkeypatch, capsys
):
    run = _Submit(tmp_path, monkeypatch, limit=2)
    others = threading.Event()
    finished: list[int] = []

    def launch(row):
        if row["index"] == 0:
            assert others.wait(20)
        finished.append(row["index"])
        if len(finished) == UNITS - 1:
            others.set()

    run.on_launch(launch)

    assert run.submit() == 0, capsys.readouterr().err
    assert finished[-1] == 0

    receipt = json.loads(capsys.readouterr().out)
    rows = run.rows()
    assert _RECEIPT_FIELDS <= set(receipt)
    assert [s["index"] for s in receipt["shards"]] == list(range(UNITS))
    assert [s["unit_start"] for s in receipt["shards"]] == list(range(UNITS))
    assert [s["unit_count"] for s in receipt["shards"]] == [1] * UNITS
    assert [s["job_id"] for s in receipt["shards"]] == [r["job_id"] for r in rows]
    assert [unit for row in rows for unit in row["units"]] == _CORNER_IDS
    assert [row["state"] for row in rows] == ["launched"] * UNITS

    launched = run.launched()
    assert main([*run.cli, "--attach", str(run.map)]) == 0
    report = json.loads(capsys.readouterr().out)
    assert [c["corner_id"] for c in report["corners"]] == _CORNER_IDS
    assert run.launched() == launched


@_CAPACITY_CASES
def test_a_refusal_at_a_limit_of_one_leaves_the_job_recoverable(
    tmp_path, monkeypatch, capsys, refusal, code, limit
):
    run = _Submit(tmp_path, monkeypatch, limit=1)
    report = tmp_path / "submission.json"
    run.cli += ["--report-out", str(report)]
    refusing = [True]

    def launch(row):
        if row["index"] == 1 and refusing:
            return fake_completed(returncode=75, stderr=refusal)

    run.on_launch(launch)

    assert run.submit() == 1
    output = capsys.readouterr()
    error = json.loads(output.err[output.err.index("{\n") :])["error"]
    rows = run.rows()
    jobs = [row["job_id"] for row in rows]
    assert output.out == ""
    assert error["code"] == code
    assert error["image_profile"] == "sim" and error["limit"] == limit
    assert error["pool_error_counts"] == {}
    assert "unconfirmed_job_ids" not in error
    assert [row["state"] for row in rows] == ["launched", "submitted"] + ["pending"] * (
        UNITS - 2
    )
    assert f"shard 1 (job {jobs[1]}): submitted" in error["message"]
    assert "Re-run the same --submit-only" in error["message"]
    assert str(run.map) in error["message"]
    assert error["launched_job_ids"] == [jobs[0]]
    assert jobs[0] in error["message"]
    assert "same -o directory" in error["message"]
    assert "fresh directory" in error["message"] and "duplicate" in error["message"]
    assert "--attach with --collect-partial" in error["message"]
    assert json.loads(report.read_text())["error"] == error

    refusing.clear()
    assert run.submit() == 0, capsys.readouterr().err
    receipt = json.loads(capsys.readouterr().out)
    assert json.loads(report.read_text()) == receipt
    assert [s["job_id"] for s in receipt["shards"]] == jobs
    # Shard 1 alone was asked for twice: once refused, once launched.
    assert run.asked == [jobs[0], jobs[1], *jobs[1:]]
    assert sorted(run.uploaded()) == sorted(jobs)


def test_no_shard_starts_after_one_is_refused(tmp_path, monkeypatch, capsys):
    run = _Submit(tmp_path, monkeypatch, limit=2)
    refused = threading.Event()

    def launch(row):
        if row["index"] == 1:
            refused.set()
            return fake_completed(
                "pools that refused\n"
                "InsufficientInstanceCapacity c7i.4xlarge/subnet-aaaa",
                returncode=75,
                stderr=_NO_CAPACITY,
            )
        # Still in flight while its sibling's refusal is handled.
        assert refused.wait(20)
        _until(lambda: run.rows()[1]["state"] == "submitted")
        time.sleep(0.5)

    run.on_launch(launch)

    assert run.submit() == 1
    error = _cli_error(capsys)
    assert error["code"] == "batch_no_capacity"
    assert error["launched_job_ids"] == [run.rows()[0]["job_id"]]
    assert error["pool_error_counts"] == {"InsufficientInstanceCapacity": 1}
    assert [row["state"] for row in run.rows()] == ["launched", "submitted"] + [
        "pending"
    ] * (UNITS - 2)
    assert sorted(run.asked) == sorted(row["job_id"] for row in run.rows()[:2])


def test_an_unreadable_status_leaves_a_launching_shard_unconfirmed(
    tmp_path, monkeypatch, capsys
):
    run = _Submit(tmp_path, monkeypatch, limit=2)
    assert run.submit() == 0
    document = json.loads(run.map.read_text())
    document["shards"][2]["state"] = "launching"
    run.map.write_text(json.dumps(document))
    job_id = document["shards"][2]["job_id"]
    launched = run.launched()
    transport = sb._run_subprocess
    denied = "An error occurred (AccessDenied) when calling the GetObject operation"

    def serve(argv, timeout_s):
        if " ".join(argv).endswith(f"{job_id}/status.json -"):
            return fake_completed(returncode=1, stderr=denied)
        return transport(argv, timeout_s)

    monkeypatch.setattr(sb, "_run_subprocess", serve)
    # The fake fleet lists no instance, so nothing confirms that launch.
    monkeypatch.setattr(sim_batch_launch_record, "listed_jobs", lambda *_: set())
    capsys.readouterr()

    assert run.submit() == 1
    error = _cli_error(capsys)
    assert error["code"] == "batch_launch_unknown"
    assert error["job_id"] == job_id
    assert error["unconfirmed_job_ids"] == [job_id]
    assert "launched_job_ids" not in error
    assert "submits the cancelled jobs' corners as new jobs" in error["message"]
    assert run.rows()[2]["state"] == "launching"
    assert run.launched() == launched


#: The first launcher to start reports an instance; every later one hangs.
_FIRST_ONLY = """#!/usr/bin/env bash
if [ "$1" = status ]; then cat "$FAKE_DIR/inventory.json"; exit; fi
job=""
while [ $# -gt 0 ]; do [ "$1" = --job ] && job="$2"; shift; done
echo "$job" >> "$FAKE_DIR/launches"
if [ "$FAKE_MODE" = ok ] || mkdir "$FAKE_DIR/first" 2>/dev/null; then
    echo "launched 1 instance(s) for job $job"
    exit 0
fi
( sleep 300 ) &
echo $$ $! > "$FAKE_DIR/tmp.$$" && mv "$FAKE_DIR/tmp.$$" "$FAKE_DIR/pids.$job"
wait
"""


@pytest.mark.skipif(os.name != "posix", reason="process groups")
@pytest.mark.parametrize("signum", [signal.SIGINT, signal.SIGTERM])
def test_an_interrupted_submit_is_finished_by_a_fresh_process(
    fleet, monkeypatch, signum
):
    Path(fleet.script).write_text(_FIRST_ONLY)
    two = (
        "import os; os.environ['KLT_BATCH_MAX_LAUNCHES'] = '2'\n"
        "from klayout_tools import sim_batch_launch\n"
        "sim_batch_launch.SPAWN_SLOTS = 8\n"
    )
    code = harness._CLIENT.replace(
        "from klayout_tools.cli", f"{two}from klayout_tools.cli"
    )
    monkeypatch.setattr(harness, "_CLIENT", code)
    request = fleet.request(corners={"temperature_c": _TEMPERATURES})
    out_dir = fleet.root / "out"
    args = [request, "--submit-only", "--max-units-per-job", "1"]
    args += ["-o", str(out_dir), "--format", "json"]
    map_path = out_dir / "batch-shards.json"

    def rows() -> list[dict]:
        return json.loads(map_path.read_text())["shards"]

    def jobs(state: str) -> list[str]:
        return [row["job_id"] for row in rows() if row["state"] == state]

    client = _Client(fleet, args)
    client.running_until(
        lambda: len(fleet.running()) == 2 and len(jobs("launched")) == 1,
        "one shard launched and two launching",
    )
    client.process.send_signal(signum)
    status, out, err = client.finish()

    job_ids = [row["job_id"] for row in rows()]
    started = fleet.launches()
    unconfirmed, pending = jobs("launching"), jobs("pending")
    assert status == 1 and "Traceback" not in err, err
    assert (len(started), len(unconfirmed), len(pending)) == (3, 2, 3)
    error = json.loads(err[err.index("{\n") :])["error"]
    assert error["code"] == "batch_client_interrupted"
    assert error["unconfirmed_job_ids"] == unconfirmed
    assert "job_id" not in error
    assert f"Unconfirmed job(s): {', '.join(unconfirmed)}." in error["message"]
    assert sorted(uploaded_jobs(fleet.root)) == sorted(started)
    _assert_launchers_end(fleet)
    _assert_no_later_launch(fleet, started)

    status, out, err = _Client(fleet, args, mode="ok").finish()

    assert status == 1 and out == "", err
    assert sorted(fleet.launches()[3:]) == sorted(pending)
    assert sorted(uploaded_jobs(fleet.root)) == sorted(job_ids)
    assert [row["job_id"] for row in rows()] == job_ids
    assert jobs("launching") == unconfirmed and len(jobs("launched")) == 4
    error = json.loads(err[err.index("{\n") :])["error"]
    assert error["code"] == "batch_launch_unknown"
    assert error["job_id"] == unconfirmed[0]
    assert error["unconfirmed_job_ids"] == unconfirmed
    assert "--resume in place of --submit-only" in error["message"]
    assert all(f"--cancel {job}" in error["message"] for job in unconfirmed)

    # Once the fleet shows both launches landed, the same command succeeds.
    listed = [instance(f"i-{n}", job, EARLY) for n, job in enumerate(unconfirmed)]
    (fleet.root / "inventory.json").write_text(json.dumps(inventory(*listed)))
    status, out, err = _Client(fleet, args, mode="ok").finish()

    assert status == 0, err
    assert len(fleet.launches()) == UNITS
    assert [s["job_id"] for s in json.loads(out)["shards"]] == job_ids
    assert jobs("launched") == job_ids
