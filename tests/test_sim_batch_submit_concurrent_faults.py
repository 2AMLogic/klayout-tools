"""What a concurrent corner ``--submit-only`` (issue #12300) must not report as
submitted, and what a signal or a bad map row must not cost: on the fake
transport of :mod:`test_sim_batch_submit_concurrent`, and for a signal during
an upload on the fake fleet of ``helpers.batch_launch_harness``.
"""

from __future__ import annotations

import json
import os
import signal
import threading

import pytest

from helpers import batch_launch_harness as harness
from helpers.batch_aws_shim import uploaded_jobs
from helpers.batch_launch_harness import _Client, _is_gone, _sigkill
from helpers.subprocess_fakes import fake_completed
from klayout_tools import sim_batch as sb
from klayout_tools import sim_batch_launch_process as launch_process
from klayout_tools import sim_batch_launch_record
from test_sim_batch_submit_concurrent import UNITS, _cli_error, _Submit, _until

fleet = harness.fleet  # its fixture


def _serve_status(monkeypatch, job_id: str, state: str) -> None:
    """The fleet lists no instance, and ``job_id``'s status reads ``state``."""
    transport = sb._run_subprocess

    def serve(argv, timeout_s):
        if " ".join(argv).endswith(f"{job_id}/status.json -"):
            return fake_completed(json.dumps({"state": state}))
        return transport(argv, timeout_s)

    monkeypatch.setattr(sb, "_run_subprocess", serve)
    monkeypatch.setattr(sim_batch_launch_record, "listed_jobs", lambda *_: set())


@pytest.mark.parametrize(
    ("state", "ran"),
    [
        ("pending", False),
        ("cancelled", False),
        ("running", True),
        ("interrupted", True),
        ("failed", True),
    ],
)
def test_only_a_status_that_says_the_job_ran_confirms_a_launch(
    tmp_path, monkeypatch, capsys, state, ran
):
    run = _Submit(tmp_path, monkeypatch, limit=1)
    exiting = [True]

    def launch(row):
        # The launcher of shard 2 exits before it allocates anything.
        if row["index"] == 2 and exiting:
            exiting.clear()
            return fake_completed(returncode=1, stderr="error: launcher broke")

    run.on_launch(launch)
    assert run.submit() == 1
    job_id = run.rows()[2]["job_id"]
    assert run.rows()[2]["state"] == "launching"
    _serve_status(monkeypatch, job_id, state)
    capsys.readouterr()

    code = run.submit()

    assert run.asked.count(job_id) == 1
    if ran:
        assert code == 0, capsys.readouterr().err
        assert run.rows()[2]["state"] == "launched"
    else:
        assert code == 1
        output = capsys.readouterr()
        assert output.out == ""
        error = json.loads(output.err[output.err.index("{\n") :])["error"]
        assert (error["code"], error["job_id"]) == ("batch_launch_unknown", job_id)
        assert run.rows()[2]["state"] == "launching"


def test_an_unknown_row_state_is_refused_before_any_launch(
    tmp_path, monkeypatch, capsys
):
    run = _Submit(tmp_path, monkeypatch, limit=1)
    run.on_launch(
        lambda row: (
            fake_completed(returncode=75, stderr="error: exceeds BATCH_MAX_VCPU")
            if row["index"] == 1
            else None
        )
    )
    assert run.submit() == 1
    document = json.loads(run.map.read_text())
    document["shards"][3]["state"] = "invalid"
    run.map.write_text(json.dumps(document))
    saved = run.map.read_text()
    calls = len(run.runner.calls)
    capsys.readouterr()

    assert run.submit() == 1

    error = _cli_error(capsys)
    assert error["code"] == sb.BATCH_SHARD_MANIFEST_CODE
    assert "shard 3" in error["message"] and "'invalid'" in error["message"]
    assert len(run.runner.calls) == calls
    assert run.map.read_text() == saved


def test_a_map_without_row_states_still_reads_as_launched(
    tmp_path, monkeypatch, capsys
):
    run = _Submit(tmp_path, monkeypatch, limit=2)
    assert run.submit() == 0
    document = json.loads(run.map.read_text())
    for row in document["shards"]:
        del row["state"]
    run.map.write_text(json.dumps(document))
    launched = run.launched()

    assert run.submit() == 0, capsys.readouterr().err
    assert run.launched() == launched


@pytest.mark.skipif(os.name != "posix", reason="signals one thread")
@pytest.mark.parametrize("signum", [signal.SIGINT, signal.SIGTERM])
def test_a_signal_after_the_last_launch_returns_fails_the_submit(
    tmp_path, monkeypatch, capsys, signum
):
    run = _Submit(tmp_path, monkeypatch, limit=1)
    mark = sb._ShardManifest.mark
    armed = [True]

    def signalled_mark(manifest, index, state, **kwargs):
        # Every launch command has returned by the last row's ``launched``.
        if armed and (index, state) == (UNITS - 1, "launched"):
            armed.clear()
            signal.pthread_kill(threading.main_thread().ident, signum)
            _until(launch_process.stop_requested)
        mark(manifest, index, state, **kwargs)

    monkeypatch.setattr(sb._ShardManifest, "mark", signalled_mark)

    assert run.submit() == 1

    output = capsys.readouterr()
    assert output.out == ""
    error = json.loads(output.err[output.err.index("{\n") :])["error"]
    assert error["code"] == "batch_client_interrupted"
    assert signal.Signals(signum).name in error["message"]
    assert [row["state"] for row in run.rows()] == ["launched"] * UNITS
    launched = run.launched()
    assert len(launched) == UNITS

    assert run.submit() == 0, capsys.readouterr().err
    assert run.launched() == launched


@pytest.mark.parametrize("persistent", [True, False])
def test_an_unsaved_final_map_is_not_reported_as_submitted(
    tmp_path, monkeypatch, capsys, persistent
):
    run = _Submit(tmp_path, monkeypatch, limit=1)
    write = sb._write_batch_receipt
    failed: list[None] = []

    def full_disk(path, document):
        rows = document.get("shards", [])
        final = rows and all(row.get("state") == "launched" for row in rows)
        if final and (persistent or not failed):
            failed.append(None)
            return False
        return write(path, document)

    monkeypatch.setattr(sb, "_write_batch_receipt", full_disk)

    code = run.submit()

    assert failed
    launched = run.launched()
    assert len(launched) == UNITS
    if not persistent:  # the second write of the same map succeeded
        assert code == 0, capsys.readouterr().err
        assert [row["state"] for row in run.rows()] == ["launched"] * UNITS
        return
    assert code == 1
    output = capsys.readouterr()
    assert output.out == ""
    error = json.loads(output.err[output.err.index("{\n") :])["error"]
    assert error["code"] == sb.BATCH_SHARD_MANIFEST_CODE
    assert str(run.map) in error["message"]
    assert all(job in error["message"] for job in launched)
    assert run.rows()[-1]["state"] == "launching"

    monkeypatch.setattr(sb, "_write_batch_receipt", write)
    assert run.submit() == 0, capsys.readouterr().err
    assert run.launched() == launched


#: Put ahead of the fake ``aws``: while ``hold`` exists, a recursive copy records
#: its pids and never ends by itself.
_HELD_COPY = """#!/usr/bin/env bash
case "$*" in
    *--recursive*)
        if [ -f "$FAKE_DIR/hold" ]; then
            ( sleep 300 ) &
            echo $$ $! > "$FAKE_DIR/tmp.$$" && mv "$FAKE_DIR/tmp.$$" "$FAKE_DIR/held.$$"
            wait
        fi ;;
esac
"""


@pytest.mark.skipif(os.name != "posix", reason="process groups")
@pytest.mark.parametrize("signum", [signal.SIGINT, signal.SIGTERM])
def test_a_signal_during_an_upload_ends_it_and_leaves_the_rows_recoverable(
    fleet, monkeypatch, signum
):
    aws = fleet.root / "bin" / "aws"
    body = aws.read_text().split("\n", 1)[1]
    aws.write_text(_HELD_COPY + body)
    (fleet.root / "hold").write_text("")
    two = (
        "import os; os.environ['KLT_BATCH_MAX_LAUNCHES'] = '2'\n"
        "from klayout_tools import sim_batch_launch\n"
        "sim_batch_launch.SPAWN_SLOTS = 8\n"
    )
    code = harness._CLIENT.replace(
        "from klayout_tools.cli", f"{two}from klayout_tools.cli"
    )
    monkeypatch.setattr(harness, "_CLIENT", code)
    request = fleet.request(corners={"temperature_c": list(range(UNITS))})
    out_dir = fleet.root / "out"
    args = [request, "--submit-only", "--max-units-per-job", "1"]
    args += ["-o", str(out_dir), "--format", "json"]
    map_path = out_dir / "batch-shards.json"

    def rows() -> list[dict]:
        return json.loads(map_path.read_text())["shards"]

    def held() -> list[int]:
        records = fleet.root.glob("held.*")
        return [int(pid) for path in records for pid in path.read_text().split()]

    client = _Client(fleet, args)
    try:
        client.running_until(lambda: len(held()) == 4, "two uploads in flight")
        client.process.send_signal(signum)
        status, out, err = client.finish()

        assert status == 1 and out == "" and "Traceback" not in err, err
        error = json.loads(err[err.index("{\n") :])["error"]
        assert error["code"] == "batch_client_interrupted"
        _until(lambda: all(map(_is_gone, held())))
    finally:
        for pid in held():
            _sigkill(pid)
    job_ids = [row["job_id"] for row in rows()]
    assert [row["state"] for row in rows()] == ["pending"] * UNITS
    assert uploaded_jobs(fleet.root) == [] and fleet.launches() == []

    (fleet.root / "hold").unlink()
    status, out, err = _Client(fleet, args, mode="ok").finish()

    assert status == 0, err
    assert [s["job_id"] for s in json.loads(out)["shards"]] == job_ids
    assert sorted(fleet.launches()) == sorted(job_ids)
