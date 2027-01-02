"""A service result must cover the job and reach the caller before its ID goes."""

from __future__ import annotations

import contextlib
import json
import os

import pytest

from helpers import spot_launch_client
from helpers.spot_launch_client import REPO, open_ids, readied, refused, write_request
from helpers.spot_launch_documents import sim_report
from klayout_tools import sim
from klayout_tools.cli import main
from klayout_tools.sim_batch_service_record import OPEN_REQUESTS_FILENAME
from test_sim_batch_service_host_default import (
    _decks,
    command_approvals,
    command_request,
)
from test_sim_batch_service_replay import IDS, INTERNAL, left_open, split

worker = spot_launch_client.worker
no_subprocess = spot_launch_client.no_subprocess


def _graded_report(ids, status="pass"):
    report = json.loads(sim_report(ids, status))
    for row in report["corners"]:
        row["measurements"] = [
            {"name": "vout", "unit": "V", "value": 1.0, "status": "pass", "margin": 0.9}
        ]
    return {"report.json": json.dumps(report).encode()}


@pytest.mark.parametrize(
    "bad", ["wrong_shard", "partial", "duplicate", "ungradable", "failed"]
)
def test_each_job_must_return_its_own_gradable_units(worker, tmp_path, bad):
    measurement = {
        "name": "vout",
        "unit": "V",
        "limits": {"max": 1.9},
        "spice": ".meas tran vout FIND v(out) AT=1u",
    }
    outdir = tmp_path / "out"
    if bad == "wrong_shard":
        path = split(worker, tmp_path, measurements=[measurement])
        worker.outputs_of = lambda stored: _graded_report(IDS[:1])
    else:
        path = write_request(
            tmp_path, corners={"temperature_c": [27, 125]}, measurements=[measurement]
        )
        if bad == "partial":
            worker.outputs = _graded_report(("default/novdd/0C",))
        elif bad == "duplicate":
            worker.outputs = _graded_report(IDS[:1] * 2)
        elif bad == "failed":
            worker.end_state = worker.end_reason = "failed"
            worker.outputs = _graded_report(IDS[:1], "fail")
        else:
            worker.outputs = _graded_report(IDS[:2], "unknown")
    args = ["sim", str(path), "-o", str(outdir), "--format", "json"]

    assert main(args) != 0
    first = readied(worker)
    assert first and sorted(open_ids(outdir)) == sorted(first)

    # Repair only the service's report. A replay must recover every paid job.
    worker.end_state = worker.end_reason = "done"
    for stored in worker.requests.values():
        stored.document.update(state="done", end_reason="done", outputs=None)
    if bad == "wrong_shard":

        def own(stored):
            row = 1 if b"125" in stored.uploaded["request.json"] else 0
            return _graded_report((IDS[row],))

        worker.outputs_of = own
    else:
        worker.outputs = _graded_report(IDS[:2])
    assert main(args) == 0
    saved = json.loads((outdir / "report.json").read_text())
    assert [row["corner_id"] for row in saved["corners"]] == list(IDS[:2])
    assert readied(worker) == first and open_ids(outdir) == []


@pytest.mark.parametrize("missing", [True, False])
def test_stdout_without_a_reader_keeps_the_only_copy(worker, tmp_path, missing):
    args = ["sim", str(write_request(tmp_path)), "--format", "json"]
    outdir = tmp_path / ".klt" / "sim"
    reader, writer = os.pipe()
    os.close(reader)
    with (
        os.fdopen(writer, "w") as stream,
        contextlib.redirect_stdout(None if missing else stream),
    ):
        assert main(args) == 4
    assert not (outdir / "report.json").exists()
    first = readied(worker)
    assert open_ids(outdir) == first
    assert main(args) == 4
    assert readied(worker) == first and open_ids(outdir) == []


@pytest.mark.parametrize("original", [REPO, REPO.upper()])
def test_repo_spelling_does_not_change_the_run(worker, tmp_path, monkeypatch, original):
    path, outdir = write_request(tmp_path), tmp_path / "out"
    monkeypatch.setenv("LOOM_REPO", original)
    worker.script("outputs", *INTERNAL)
    refused(path, outdir)
    first = worker.creates[0]
    monkeypatch.setenv("LOOM_REPO", original.swapcase())

    assert sim.run_sim(str(path), artifacts_dir=str(outdir))["passed"] == 1
    assert worker.creates == [first, first]
    assert readied(worker) == [first["job_id"]] and open_ids(outdir) == []


@pytest.mark.parametrize("mode", ["deck", "command"])
def test_a_local_list_cannot_overwrite_the_journal(
    worker, tmp_path, capsys, monkeypatch, mode
):
    outdir = tmp_path / "out"
    left_open(worker, write_request(tmp_path), outdir)
    record = outdir / OPEN_REQUESTS_FILENAME
    before = record.read_bytes()
    monkeypatch.setenv("KLT_SIM_BACKEND", "batch-service")
    if mode == "deck":
        args = [_decks(tmp_path, 1), "--dry-run"]
    else:
        args = [
            str(command_request(tmp_path)),
            "--command-approvals",
            str(command_approvals(tmp_path)),
        ]
    assert (
        main(
            [
                "sim",
                *args,
                "--format",
                "json",
                "-o",
                str(outdir),
                "--report-out",
                str(record),
            ]
        )
        == 1
    )
    assert "sim_report_out_collision" in capsys.readouterr().err
    assert record.read_bytes() == before


@pytest.mark.parametrize("state", [None, "unknown", []])
def test_invalid_request_state_ends_polling_with_the_id_intact(worker, tmp_path, state):
    original = worker.read

    def invalid(job_id):
        worker.read = original
        document = {"id": job_id, "admission": 1, "attempts": []}
        if state is not None:
            document["state"] = state
        return 200, document

    worker.read = invalid
    outdir = tmp_path / "out"
    assert refused(write_request(tmp_path), outdir).code == "batch_service_bad_response"
    assert open_ids(outdir) == [worker.creates[0]["job_id"]]
    assert not readied(worker)


def test_an_invalid_ready_response_does_not_withdraw_or_forget_a_queued_job(
    worker, tmp_path
):
    original = worker.ready

    def invalid(job_id, body):
        status, document = original(job_id, body)
        del document["state"]
        return status, document

    worker.ready = invalid
    path, outdir = write_request(tmp_path), tmp_path / "out"
    assert refused(path, outdir).code == "batch_service_bad_response"
    first = readied(worker)
    assert first and open_ids(outdir) == first and not worker.called("DELETE")
    assert sim.run_sim(str(path), artifacts_dir=str(outdir))["passed"] == 1
    assert readied(worker) == first and not open_ids(outdir)
