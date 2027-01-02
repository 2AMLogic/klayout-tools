"""``klt sim --backend batch-service``: a result that was paid for and not
handed over. An interrupt stops every job of a run where it is, and the
record of a run is kept until its report is delivered, so that the same
command never pays for the same result twice."""

from __future__ import annotations

import json
import os
import signal
import threading

import pytest

from helpers import spot_launch_client
from helpers.spot_launch_client import open_ids, readied, refused, write_request
from klayout_tools import sim, sim_batch_matching, sim_report_destination
from klayout_tools.cli import main, sim_cmd
from klayout_tools.sim_batch_contract import BatchClientInterrupted
from klayout_tools.sim_batch_interrupt import RunStop
from klayout_tools.sim_batch_service_http import get_file, post_file
from test_sim_batch_service_replay import IDS, split

worker = spot_launch_client.worker
no_subprocess = spot_launch_client.no_subprocess

#: ``klt sim``'s exit code for a report whose request sets no limits.
UNGRADED = 4


def ids(worker) -> list[str]:
    return [body["job_id"] for body in worker.creates]


def states(worker) -> list[str]:
    return [stored.document["state"] for stored in worker.requests.values()]


# --------------------------------------------------------------------------- #
# Interrupting a split run
# --------------------------------------------------------------------------- #


def interrupt_when(worker, monkeypatch, due, signum=signal.SIGINT):
    """Send ``signum`` on the first read for which ``due()`` holds, and answer
    that read only once the client has noticed. Returns the calls seen by then."""
    original, noticed, seen = worker.read, threading.Event(), []
    stop = RunStop.set

    def note(self):
        stop(self)
        noticed.set()

    def read(job_id):
        if not seen and due():
            seen.append(len(worker.calls))
            # Let the main thread block first: a signal that lands just before it
            # does is not noticed until something else wakes it.
            threading.Event().wait(0.2)
            os.kill(os.getpid(), signum)
            assert noticed.wait(10)
        return original(job_id)

    monkeypatch.setattr(RunStop, "set", note)
    monkeypatch.setattr(worker, "read", read)
    return seen


@pytest.mark.parametrize("signum", [signal.SIGINT, signal.SIGTERM])
@pytest.mark.parametrize("state", ["staging", "active"])
def test_an_interrupted_split_run_starts_nothing_and_is_collected_later(
    worker, tmp_path, monkeypatch, capsys, state, signum
):
    path, outdir = split(worker, tmp_path), tmp_path / "out"
    previous = signal.getsignal(signum)
    with monkeypatch.context() as patch:
        seen = interrupt_when(
            worker, patch, lambda: states(worker) == [state] * 2, signum
        )
        caught = refused(path, outdir)

    assert seen and caught.code == "batch_client_interrupted"
    assert signal.getsignal(signum) is previous
    first = ids(worker)
    assert len(first) == 2 and open_ids(outdir) == first
    assert sorted(readied(worker)) == ([] if state == "staging" else sorted(first))
    assert states(worker) == [state] * 2  # Nothing ran on, nothing was withdrawn.
    assert not worker.called("DELETE")
    assert "Run the same command again" in capsys.readouterr().err

    report = sim.run_sim(str(path), artifacts_dir=str(outdir))

    assert [c["corner_id"] for c in report["corners"]] == list(IDS[:2])
    assert report["passed"] == 2 and open_ids(outdir) == []
    assert sorted(readied(worker)) == sorted(first) and set(ids(worker)) == set(first)


def test_an_interrupt_keeps_a_job_that_had_finished(worker, tmp_path, monkeypatch):
    """One result was in when the client stopped. It was never returned."""
    path, outdir = split(worker, tmp_path), tmp_path / "out"
    original = worker.read

    def hold_the_second(job_id):
        stored = worker.requests[job_id]
        if job_id == ids(worker)[1] and stored.document["state"] == "active":
            return 200, worker._view(stored)
        return original(job_id)

    collected = threading.Event()
    service_fields = sim.sim_batch_service._Run._service_fields

    def fields(self, job, document):
        collected.set()
        return service_fields(self, job, document)

    with monkeypatch.context() as patch:
        patch.setattr(sim.sim_batch_service._Run, "_service_fields", fields)
        patch.setattr(worker, "read", hold_the_second)
        interrupt_when(worker, patch, collected.is_set)
        assert refused(path, outdir).code == "batch_client_interrupted"
    first = ids(worker)
    assert sorted(states(worker)) == ["active", "done"] and open_ids(outdir) == first

    assert sim.run_sim(str(path), artifacts_dir=str(outdir))["passed"] == 2
    assert sorted(readied(worker)) == sorted(first) and open_ids(outdir) == []


def test_an_interrupt_submits_no_job_that_was_waiting(worker, tmp_path, monkeypatch):
    path, outdir = split(worker, tmp_path), tmp_path / "out"
    limit = {"max_concurrent_jobs": 1}
    with monkeypatch.context() as patch:
        interrupt_when(worker, patch, lambda: states(worker) == ["active"])
        assert refused(path, outdir, **limit).code == "batch_client_interrupted"
    (first,) = ids(worker)
    assert open_ids(outdir) == [first, None]

    report = sim.run_sim(str(path), artifacts_dir=str(outdir), **limit)

    assert report["passed"] == 2 and open_ids(outdir) == []
    assert len(readied(worker)) == 2 and readied(worker)[0] == first


def test_a_stop_ends_a_sleep_and_both_transfers(worker, tmp_path):
    stop, slept = RunStop(), []

    def sleep(seconds):
        slept.append(seconds)
        if len(slept) == 2:
            stop.set()

    with pytest.raises(BatchClientInterrupted):
        stop.sleep(600.0, sleep)
    assert slept == [1.0, 1.0]

    source, target = tmp_path / "input", tmp_path / "output"
    source.write_bytes(b"x" * 10)
    sim.run_sim(str(write_request(tmp_path)), artifacts_dir=str(tmp_path / "out"))
    (stored,) = worker.requests.values()
    (output,) = worker._output_entries(stored)
    with pytest.raises(BatchClientInterrupted):
        post_file(
            f"{worker.url}/store/upload/x/1", {}, str(source), 10, check=stop.check
        )
    before = set(tmp_path.iterdir())
    with pytest.raises(BatchClientInterrupted):
        get_file(output["url"], str(target), output["bytes"], check=stop.check)
    assert not target.exists()
    assert set(tmp_path.iterdir()) == before


# --------------------------------------------------------------------------- #
# The report has to arrive before the run is forgotten
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("units", [1, 2])
def test_a_report_that_cannot_be_written_keeps_the_run(worker, tmp_path, capsys, units):
    path, outdir = split(worker, tmp_path, units=units), tmp_path / "out"
    blocked = outdir / "report.json"
    blocked.mkdir(parents=True)
    command = ["sim", str(path), "-o", str(outdir), "--format", "json"]

    assert main(command) == 1
    captured = capsys.readouterr()
    assert "could not write report" in captured.out + captured.err
    first = ids(worker)
    assert len(first) == units and open_ids(outdir) == first
    assert "the same command collects them again" in captured.err

    blocked.rmdir()
    assert main(command) == UNGRADED
    assert json.loads(blocked.read_text())["passed"] == units
    assert open_ids(outdir) == []
    assert sorted(readied(worker)) == sorted(first) and set(ids(worker)) == set(first)


def test_a_report_lost_on_stdout_keeps_the_run(worker, tmp_path, monkeypatch):
    path, outdir = write_request(tmp_path), tmp_path / "out"
    command = ["sim", str(path), "-o", str(outdir), "--format", "json"]

    def full(*args):
        raise OSError(28, "No space left on device")

    with monkeypatch.context() as patch:
        patch.setattr(sim_cmd, "emit_success", full)
        with pytest.raises(OSError):
            main(command)
    assert open_ids(outdir) == ids(worker)

    assert main(command) == UNGRADED
    assert open_ids(outdir) == [] and len(readied(worker)) == 1


def test_a_run_that_fails_after_collection_keeps_the_run(
    worker, tmp_path, monkeypatch, capsys
):
    """A library caller is handed the report when ``run_sim`` returns."""
    path, outdir = write_request(tmp_path), tmp_path / "out"

    def fail(*args, **kwargs):
        raise OSError(28, "No space left on device")

    with monkeypatch.context() as patch:
        patch.setattr(sim_batch_matching, "finish_run", fail)
        with pytest.raises(OSError):
            sim.run_sim(str(path), artifacts_dir=str(outdir))
    assert open_ids(outdir) == ids(worker)
    assert "no report of them was delivered" in capsys.readouterr().err

    assert sim.run_sim(str(path), artifacts_dir=str(outdir))["passed"] == 1
    assert open_ids(outdir) == [] and len(readied(worker)) == 1


def test_only_the_outermost_scope_decides_what_was_delivered():
    told: list[bool] = []
    scope = sim_report_destination.delivery_scope

    sim_report_destination.on_delivery(told.append)  # No scope: handed over.
    assert told == [True]
    with scope(returning_delivers=False):
        with scope():
            sim_report_destination.on_delivery(told.append)
        assert told == [True]
    assert told == [True, False]
    with scope(returning_delivers=False):
        sim_report_destination.on_delivery(told.append)
        sim_report_destination.report_delivered()
        assert told == [True, False, True]
    assert told == [True, False, True]


# --------------------------------------------------------------------------- #
# What is said of a job left out
# --------------------------------------------------------------------------- #


def test_a_job_already_running_is_not_reported_as_never_started(worker, tmp_path):
    path, outdir = split(worker, tmp_path, units=3), tmp_path / "out"
    original = worker.read

    def lose_the_active(job_id):
        if worker.requests[job_id].document["state"] == "active":
            return 400, {"error": "invalid_request"}
        return original(job_id)

    worker.read = lose_the_active
    sim.run_sim(str(path), artifacts_dir=str(outdir))
    first = open_ids(outdir)
    assert states(worker) == ["active"] * 3

    # Let the client count the live admissions. Lose the next poll, as before.
    pending = set(first)

    def inventory_then_lose(job_id):
        if job_id in pending:
            pending.remove(job_id)
            return original(job_id)
        return lose_the_active(job_id)

    worker.read = inventory_then_lose
    report = sim.run_sim(str(path), artifacts_dir=str(outdir), max_concurrent_jobs=1)

    said = [c["diagnostics"][0]["message"] for c in report["corners"]]
    assert [
        f"job {job_id} was not collected" in text
        for job_id, text in zip(first, said, strict=True)
    ] == [False, True, True]
    assert not any("was not started" in text for text in said)
    assert open_ids(outdir) == first
