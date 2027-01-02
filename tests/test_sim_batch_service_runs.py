"""``klt sim --backend batch-service``: runs of several jobs under a limit,
and what the command line saves, refuses and leaves alone."""

from __future__ import annotations

import json

import pytest

from helpers import spot_launch_client
from helpers.spot_launch_client import open_ids, readied, refused, write_request
from helpers.spot_launch_fake import fixture, sim_report
from klayout_tools import sim
from klayout_tools.cli import main
from klayout_tools.sim_batch_service_record import OPEN_REQUESTS_FILENAME

worker = spot_launch_client.worker
no_subprocess = spot_launch_client.no_subprocess

INTERNAL = (500, {"error": "internal"})
IDS = ("tt_1.800_27", "tt_1.800_125", "tt_1.800_m40")


def split(worker, tmp_path, units=2):
    """A request of ``units`` one-unit jobs, each answering with its corner."""
    worker.config["limits"]["max_units"] = 1

    def own_corner(stored):
        index = list(worker.requests.values()).index(stored) % units
        return {"report.json": sim_report((IDS[index],)).encode()}

    worker.outputs_of = own_corner
    return write_request(tmp_path, corners={"temperature_c": [27, 125, -40][:units]})


# --------------------------------------------------------------------------- #
# Split runs
# --------------------------------------------------------------------------- #


def test_a_job_lost_while_active_keeps_its_place(worker, tmp_path):
    """One job at a time: the first may still run on the fleet when its poll
    is lost, so the second is not started beside it."""
    path, outdir = split(worker, tmp_path), tmp_path / "out"
    original = worker.read

    def lose_the_active_one(job_id):
        if worker.requests[job_id].document["state"] == "active":
            return 400, {"error": "invalid_request"}
        return original(job_id)

    worker.read = lose_the_active_one
    report = sim.run_sim(str(path), artifacts_dir=str(outdir), max_concurrent_jobs=1)
    first, second = (body["job_id"] for body in worker.creates[:2])
    assert report["errored"] == 2
    assert readied(worker) == [first] and open_ids(outdir) == [first, second]
    worker.read = original

    report = sim.run_sim(str(path), artifacts_dir=str(outdir), max_concurrent_jobs=1)

    assert report["passed"] == 2
    assert readied(worker) == [first, second] and len(worker.requests) == 2


def test_an_unconfirmed_ready_keeps_its_place(worker, tmp_path):
    path, outdir = split(worker, tmp_path), tmp_path / "out"
    original = worker.ready

    def accept_then_fail(job_id, body):
        original(job_id, body)
        return 400, {"error": "invalid_request"}

    worker.ready = accept_then_fail
    worker.script("cancel", *INTERNAL)

    report = sim.run_sim(str(path), artifacts_dir=str(outdir), max_concurrent_jobs=1)

    first, second = (body["job_id"] for body in worker.creates[:2])
    assert report["errored"] == 2
    assert readied(worker) == [first] and open_ids(outdir) == [first, second]


def test_a_budget_refusal_while_waiting_stops_the_run(worker, tmp_path):
    """The second job expired behind the first, and its renewal no longer fits
    the budget: that is the run's answer, not one lost shard, and the first
    job's result is kept for the next run."""
    path, outdir = split(worker, tmp_path, units=3), tmp_path / "out"
    original = worker.create

    def refuse_the_renewal(body):
        if len(worker.creates) == 5:
            worker.requests[body["job_id"]].document["state"] = "expired"
            return 402, fixture("error-budget-exceeded")
        return original(body)

    worker.create = refuse_the_renewal

    error = refused(path, outdir, max_concurrent_jobs=1)

    first, _, third = (body["job_id"] for body in worker.creates[:3])
    assert error.code == "batch_budget_exceeded"
    assert error.details["budget"]["limit_usd_micros"] == 9000000
    assert readied(worker) == [first]
    assert open_ids(outdir) == [first, None, third]
    worker.create = original

    report = sim.run_sim(str(path), artifacts_dir=str(outdir), max_concurrent_jobs=1)

    assert report["corner_count"] == 3
    assert readied(worker).count(first) == 1


# --------------------------------------------------------------------------- #
# The command line
# --------------------------------------------------------------------------- #


def test_the_report_cannot_replace_the_record_of_requests(worker, tmp_path, capsys):
    outdir = tmp_path / "out"
    record = outdir / OPEN_REQUESTS_FILENAME
    argv = ["sim", str(write_request(tmp_path)), "-o", str(outdir)]

    code = main([*argv, "--report-out", str(record), "--format", "json"])

    assert code == 1
    assert "sim_report_out_collision" in capsys.readouterr().err
    assert worker.creates == [] and not record.exists()


@pytest.mark.parametrize("submitted", [True, False])
def test_a_failed_run_replaces_an_older_report(worker, tmp_path, submitted):
    """Once the service was asked for anything the saved report is this run's;
    a run stopped before that leaves the older one."""
    outdir = tmp_path / "out"
    outdir.mkdir()
    (outdir / "report.json").write_text('{"status": "pass"}')
    if submitted:
        worker.download_refusals = {"report.json": 4}
    else:
        worker.config["shapes"]["sim"]["enabled"] = False

    code = main(["sim", str(write_request(tmp_path)), "-o", str(outdir)])

    saved = json.loads((outdir / "report.json").read_text())
    assert code == 1
    if submitted:
        assert saved["error"]["code"] == "batch_service_download_failed"
    else:
        assert saved == {"status": "pass"}


def test_a_host_default_does_not_turn_resume_into_a_local_run(
    worker, tmp_path, monkeypatch
):
    monkeypatch.setenv("KLT_SIM_BACKEND", "batch-service")

    def local(**kwargs):
        raise AssertionError("the grid ran on this host")

    monkeypatch.setitem(sim._BACKENDS, "local", local)
    path = write_request(tmp_path, corners={"temperature_c": [27, 125]})
    request = json.loads(path.read_text())
    del request["backend"]
    path.write_text(json.dumps(request))

    error = refused(path, tmp_path / "out", resume=True)

    assert "options.resume is not yet supported for backend 'batch-service'" in str(
        error
    )
    assert worker.calls == []


@pytest.mark.parametrize("check", ["enforce", "split"])
@pytest.mark.parametrize("estimate", [True, False])
def test_an_enforced_ceiling_is_refused_not_shortened(
    worker, tmp_path, capsys, check, estimate
):
    batch = {"poll_interval_s": 0.0, "job_timeout_s": 4000, "job_ceiling_check": check}
    argv = ["sim", str(write_request(tmp_path, batch=batch)), "--format", "json"]

    code = main([*argv, *(["--estimate-only"] if estimate else [])])

    assert code == 1
    assert "batch_job_ceiling_exceeded" in capsys.readouterr().err
    assert worker.creates == []
