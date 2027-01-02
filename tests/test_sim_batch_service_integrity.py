"""A service result must cover the job and reach the caller before its ID goes."""

from __future__ import annotations

import contextlib
import json
import os

import pytest

from helpers import spot_launch_client
from helpers.spot_launch_client import REPO, open_ids, readied, refused, write_request
from helpers.spot_launch_documents import job_status, sim_report
from klayout_tools import sim, sim_batch_service_request, sim_regrade_run
from klayout_tools.cli import main
from klayout_tools.sim_batch_service_record import OPEN_REQUESTS_FILENAME
from test_sim_batch_service_host_default import (
    _decks,
    command_approvals,
    command_request,
)
from test_sim_batch_service_replay import IDS, INTERNAL, SIGNED, left_open, split

worker = spot_launch_client.worker
no_subprocess = spot_launch_client.no_subprocess


VOUT = {
    "name": "vout",
    "unit": "V",
    "limits": {"max": 1.9},
    "spice": ".meas tran vout FIND v(out) AT=1u",
}


def _graded_report(ids, status="pass"):
    report = json.loads(sim_report(ids, status))
    for row in report["corners"]:
        row["measurements"] = [
            {"name": "vout", "unit": "V", "value": 1.0, "status": "pass", "margin": 0.9}
        ]
    return {"report.json": json.dumps(report).encode()}


def _regrade(worker, tmp_path):
    path = write_request(
        tmp_path, measurements=[VOUT], options={"tightened_rerun": {"tmax": "25p"}}
    )
    baseline = tmp_path / "baseline.json"
    baseline.write_text(sim_report(IDS[:1], "fail"))
    rerun = json.loads(_graded_report(IDS[:1])["report.json"])
    rerun["corners"][0]["analysis_args"] = "1n 1u 0 25p"
    worker.outputs = {"report.json": json.dumps(rerun).encode()}
    return [
        "sim",
        str(path),
        "--backend",
        "batch-service",
        "--regrade",
        str(baseline),
        "--check-id",
        "vout",
        "--corner",
        IDS[0],
        "-o",
        str(tmp_path / "out"),
        "--repo",
        "example-org/expected",
        "--issue",
        "456",
        "--format",
        "json",
    ]


def test_a_regrade_cannot_submit_an_estimate(worker, tmp_path, capsys):
    args = _regrade(worker, tmp_path)
    assert main([*args, "--estimate-only"]) == 2
    assert (
        "--estimate-only cannot be combined with --regrade" in capsys.readouterr().err
    )
    assert main([*args, "--dry-run"]) == 0
    assert json.loads(capsys.readouterr().out)["dry_run"]
    assert not worker.calls


@pytest.mark.parametrize("failure", ["companion", "report_out", "stdout"])
def test_regrade_bills_the_named_project_once_until_delivered(
    worker, tmp_path, capsys, failure
):
    args = _regrade(worker, tmp_path)
    directory = tmp_path / "out" / "regrade" / "vout"
    companion = directory / "regrade.json"
    if failure == "stdout":
        with contextlib.redirect_stdout(None):
            assert main(args) == 0
    else:
        obstacle = companion
        if failure == "report_out":
            obstacle = tmp_path / "explicit.json"
            args += ["--report-out", str(obstacle)]
        obstacle.mkdir(parents=True)
        assert main(args) == 1
        obstacle.rmdir()
    (first,) = worker.creates
    assert (first["repo"], first["issue"]) == ("example-org/expected", 456)
    assert open_ids(directory) == readied(worker) == [first["job_id"]]
    capsys.readouterr()
    assert main(args) == 0
    result = json.loads(capsys.readouterr().out)
    assert result == json.loads(companion.read_text())
    assert result["status"] == "pass"
    assert readied(worker) == [first["job_id"]] and open_ids(directory) == []


def test_a_regrade_cannot_publish_over_the_service_record(worker, tmp_path, capsys):
    args = _regrade(worker, tmp_path)
    record = tmp_path / "out" / "regrade" / "vout" / OPEN_REQUESTS_FILENAME
    assert main([*args, "--report-out", str(record)]) == 1
    assert "sim_report_out_collision" in capsys.readouterr().err
    assert not worker.calls


def test_regrade_uses_the_original_requests_checkout(worker, tmp_path, monkeypatch):
    args = _regrade(worker, tmp_path)
    at = args.index("--repo")
    del args[at : at + 2]
    monkeypatch.delenv("LOOM_REPO")

    def origin(directory):
        assert directory == str(tmp_path)
        return REPO

    monkeypatch.setattr(sim_batch_service_request, "_origin_repo", origin)
    assert main(args) == 0
    assert worker.creates[0]["repo"] == REPO


def test_a_library_regrade_waits_for_its_companion(worker, tmp_path):
    _regrade(worker, tmp_path)
    base = tmp_path / "out"
    directory = base / "regrade" / "vout"
    blocked = directory / "regrade.json"
    blocked.mkdir(parents=True)

    def run():
        return sim_regrade_run.run_regrade(
            str(tmp_path / "request.json"),
            str(tmp_path / "baseline.json"),
            "vout",
            [IDS[0]],
            artifacts_dir=str(base),
        )

    with pytest.raises(IsADirectoryError):
        run()
    first = readied(worker)
    assert first and open_ids(directory) == first
    blocked.rmdir()
    assert run()["status"] == "pass"
    assert readied(worker) == first and not open_ids(directory)


@pytest.mark.parametrize(
    "bad", ["wrong_shard", "partial", "duplicate", "ungradable", "failed"]
)
def test_each_job_must_return_its_own_gradable_units(worker, tmp_path, bad):
    outdir = tmp_path / "out"
    if bad == "wrong_shard":
        path = split(worker, tmp_path, measurements=[VOUT])
        worker.outputs_of = lambda stored: _graded_report(IDS[:1])
    else:
        path = write_request(
            tmp_path, corners={"temperature_c": [27, 125]}, measurements=[VOUT]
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


@pytest.mark.parametrize("invalid", ["all_pass", "duplicate", "duplicate_on_done"])
def test_failing_job_needs_a_consistent_grade(worker, tmp_path, capsys, invalid):
    outdir = tmp_path / "out"
    path = write_request(
        tmp_path, corners={"temperature_c": [27, 125]}, measurements=[VOUT]
    )
    args = ["sim", str(path), "-o", str(outdir), "--format", "json"]
    report = json.loads(_graded_report(IDS[:2])["report.json"])
    row = report["corners"][1]
    failed = dict(row["measurements"][0], status="fail", value=3, margin=-1.1)
    if invalid != "duplicate_on_done":
        worker.end_state = worker.end_reason = "failed"
        worker.job_status = job_status("failed")
        report["status"] = "fail"
    if invalid != "all_pass":
        row["measurements"].append(failed)
    worker.outputs = {"report.json": json.dumps(report).encode()}
    assert main(args) == 1
    assert "batch_report_invalid" in capsys.readouterr().err
    first = readied(worker)
    assert first and open_ids(outdir) == first

    # Correct only the output. A genuine failure is delivered and costs no new job.
    if invalid == "duplicate_on_done":
        row["measurements"].pop()
    else:
        row.update(status="fail", measurements=[failed])
        report.update(passed=1, failed=1)
    worker.outputs = {"report.json": json.dumps(report).encode()}
    worker.requests[first[0]].document["outputs"] = None  # Mint the new size and URL.
    assert main(args) == (0 if invalid == "duplicate_on_done" else 3)
    assert json.loads(capsys.readouterr().out)["status"] == report["status"]
    assert readied(worker) == first and not open_ids(outdir)


def test_a_real_sigma_window_failure_can_have_two_passing_corners(worker, tmp_path):
    path = write_request(
        tmp_path,
        measurements=[VOUT],
        monte_carlo={"n": 2, "seed": 7, "vary": "process", "k_sigma": 3.0},
    )
    worker.end_state = worker.end_reason = "failed"
    worker.job_status = job_status("failed")
    report = json.loads(_graded_report(IDS[:1] * 2)["report.json"])
    report["status"] = "fail"
    for index, row in enumerate(report["corners"]):
        row["corner_id"] += f"/mc{index}"
        row["monte_carlo"] = {"sample_index": index}
    report["corners"][1]["measurements"][0].update(value=1.8, margin=0.1)
    worker.outputs = {"report.json": json.dumps(report).encode()}
    outdir = tmp_path / "out"
    assert main(["sim", str(path), "-o", str(outdir), "--format", "json"]) == 3
    result = json.loads((outdir / "report.json").read_text())
    assert result["passed"] == 2 and result["status"] == "fail"
    assert not open_ids(outdir)


@pytest.mark.parametrize("field", ["hold_usd_micros", "attempts_allowed"])
@pytest.mark.parametrize("value", [SIGNED, None, False, -1])
def test_malformed_billing_fields_never_reach_a_report(
    worker, tmp_path, capsys, field, value
):
    original = worker.read

    def corrupt(job_id):
        status, document = original(job_id)
        if document["state"] == "done":
            document[field] = value
        return status, document

    worker.read = corrupt
    outdir = tmp_path / "out"
    args = ["sim", str(write_request(tmp_path)), "-o", str(outdir), "--format", "json"]
    assert main(args) == 1
    captured = capsys.readouterr()
    saved = (outdir / "report.json").read_text()
    assert SIGNED not in captured.out + captured.err + saved
    assert json.loads(saved)["error"]["code"] == "batch_service_bad_response"
    assert open_ids(outdir) == readied(worker)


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
