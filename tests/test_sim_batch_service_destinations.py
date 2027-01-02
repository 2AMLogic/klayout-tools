"""Modes beside the plain sweep: none may submit what was not asked for, drop a
limit it was given, or write its report over the ids of paid jobs."""

from __future__ import annotations

import json

import pytest

from helpers import spot_launch_client
from helpers.spot_launch_client import open_ids, readied, refused, write_request
from helpers.spot_launch_documents import sim_report
from klayout_tools.cli import main
from klayout_tools.sim_batch_service_record import OPEN_REQUESTS_FILENAME
from test_sim_batch_service_integrity import VOUT
from test_sim_batch_service_replay import IDS, INTERNAL, split

worker = spot_launch_client.worker
no_subprocess = spot_launch_client.no_subprocess


def _regrade(worker, tmp_path, corners=2):
    """The command line of a regrade of ``corners`` of two failed corners."""
    options = {"tightened_rerun": {"tmax": "25p"}, "max_workers": 8}
    path = split(worker, tmp_path, measurements=[VOUT], options=options)
    worker.config["limits"]["max_units"] = 64

    def rerun(stored):
        pushed = stored.uploaded["request.json"].decode()
        report = json.loads(sim_report(IDS[:2]))
        rows = report["corners"]
        if stored.body["units"] == 1:
            rows = [rows[1 if "125" in pushed else 0]]
        for row in rows:
            row["analysis_args"] = "1n 1u 0 25p"
            row["measurements"] = [
                {**VOUT, "value": 1.0, "status": "pass", "margin": 0.9}
            ]
        return {"report.json": json.dumps({**report, "corners": rows}).encode()}

    worker.outputs_of = rerun
    baseline = tmp_path / "baseline.json"
    baseline.write_text(sim_report(IDS[:2], "fail"))
    args = ["sim", str(path), "--backend", "batch-service", "--format", "json"]
    args += ["--regrade", str(baseline), "--check-id", "vout"]
    for corner_id in IDS[:corners]:
        args += ["--corner", corner_id]
    return [*args, "-o", str(tmp_path / "out")]


@pytest.mark.parametrize(
    "flags",
    [
        ["--cancel", "klt-sim-sample"],
        ["--cancel", ""],
        ["--list-jobs"],
        ["--job-status", "klt-sim-sample"],
        ["--find-completed"],
        ["--hosts", "2"],
        ["--capacity-retries", "1"],
        ["--fail-fast-probe"],
    ],
)
def test_a_regrade_refuses_what_it_would_ignore(worker, tmp_path, capsys, flags):
    args = _regrade(worker, tmp_path)
    assert main([*args, *flags]) == 2
    error = capsys.readouterr().err
    assert flags[0] in error and "--regrade" in error
    assert worker.calls == [] and not (tmp_path / "out").exists()


def test_a_regrade_keeps_to_the_limits_it_is_given(worker, tmp_path, capsys):
    args = _regrade(worker, tmp_path)
    limits = ["--max-workers", "2", "--max-units-per-job", "1"]
    assert main([*args, *limits, "--max-concurrent-jobs", "1", "--hosts", "1"]) == 0

    assert json.loads(capsys.readouterr().out)["status"] == "pass"
    assert [body["units"] for body in worker.creates] == [1, 1]
    for stored in worker.requests.values():
        pushed = json.loads(stored.uploaded["request.json"])
        assert pushed["options"]["max_workers"] == 2
    # One at a time: the first has ended before the second is submitted.
    first, second = (body["job_id"] for body in worker.creates)
    paths = [path for _, path, _ in worker.calls]
    submits = [at for at, path in enumerate(paths) if path == "/v1/requests"]
    assert f"/v1/requests/{first}/outputs" in paths[: submits[1]]
    assert readied(worker) == [first, second]


@pytest.fixture
def open_runs(worker, tmp_path):
    """Records of a paid job in every directory a set or a regrade can use."""
    base = tmp_path / "out"
    regrade = base / "regrade"
    directories = [base, base / "request", regrade / "vout", regrade / "other"]
    path = write_request(tmp_path)
    for directory in directories:
        worker.script("outputs", *INTERNAL)
        refused(path, directory)
        assert len(open_ids(directory)) == 1
    worker.calls.clear()
    return {d: (d / OPEN_REQUESTS_FILENAME).read_bytes() for d in directories}


def _assert_kept(worker, capsys, open_runs, code):
    assert code == 1
    assert "sim_report_out_collision" in capsys.readouterr().err
    for directory, before in open_runs.items():
        assert (directory / OPEN_REQUESTS_FILENAME).read_bytes() == before
    assert worker.calls == []


@pytest.mark.parametrize("target", [".", "request", "regrade/vout", "regrade/other"])
@pytest.mark.parametrize("mode", ["empty", "selected", "dry_run", "symlink"])
def test_no_regrade_report_replaces_a_record(
    worker, tmp_path, capsys, open_runs, target, mode
):
    args = _regrade(worker, tmp_path, corners=0 if mode == "empty" else 1)
    if mode == "dry_run":
        args.append("--dry-run")
    record = tmp_path / "out" / target / OPEN_REQUESTS_FILENAME
    if mode == "symlink":
        alias = tmp_path / "alias.json"
        alias.symlink_to(record)
        record = alias
    code = main([*args, "--report-out", str(record)])
    _assert_kept(worker, capsys, open_runs, code)


@pytest.mark.parametrize("target", [".", "request", "regrade/vout"])
@pytest.mark.parametrize("dry_run", [True, False])
def test_no_set_report_replaces_a_record(
    worker, tmp_path, capsys, open_runs, target, dry_run
):
    path = write_request(tmp_path, backend="batch", batch={})
    record = tmp_path / "out" / target / OPEN_REQUESTS_FILENAME
    args = ["sim", "--batch-set", str(path), "-o", str(tmp_path / "out")]
    args += ["--report-out", str(record), "--format", "json"]
    code = main([*args, "--dry-run"] if dry_run else args)
    _assert_kept(worker, capsys, open_runs, code)


def test_other_report_paths_are_still_written(
    worker, tmp_path, monkeypatch, capsys, open_runs
):
    report = tmp_path / "regrade.json"
    args = _regrade(worker, tmp_path, corners=0)
    assert main([*args, "--report-out", str(report)]) == 4
    assert json.loads(report.read_text())["status"] == "not_checked"

    script = tmp_path / "provision.sh"
    script.write_text("exit 1\n")
    monkeypatch.setenv("KLT_BATCH_PROVISION_SCRIPT", str(script))
    monkeypatch.setenv("KLT_BATCH_JOB_BUCKET", "example-bucket")
    report = tmp_path / "set.json"
    path = write_request(tmp_path, backend="batch", batch={})
    args = ["sim", "--batch-set", str(path), "--dry-run", "-o", str(tmp_path / "out")]
    assert main([*args, "--report-out", str(report), "--format", "json"]) == 0
    assert report.is_file()
    for directory, before in open_runs.items():
        assert (directory / OPEN_REQUESTS_FILENAME).read_bytes() == before
