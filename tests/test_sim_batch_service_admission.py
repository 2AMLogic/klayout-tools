"""The service can admit an expired request again under the same job id.
Old staging work and cancellation must stop at that boundary."""

from __future__ import annotations

import json
import signal

import pytest

from helpers import spot_launch_client
from helpers.spot_launch_client import open_ids, readied, refused, write_request
from helpers.spot_launch_fake import fixture, job_status, sim_report
from klayout_tools import sim, sim_batch_service_job
from klayout_tools.cli import main
from klayout_tools.sim_batch_service_errors import ServiceError
from klayout_tools.sim_batch_service_http import (
    RETRY_ATTEMPTS,
    ServiceClient,
    load_settings,
)
from klayout_tools.sim_batch_service_outcome import status_document
from klayout_tools.sim_batch_service_record import OPEN_REQUESTS_FILENAME

worker = spot_launch_client.worker
no_subprocess = spot_launch_client.no_subprocess


def test_the_service_requires_an_admission_and_refuses_early_outputs(worker):
    body = fixture("request-create-sim")
    worker.create(body)
    route = f"/v1/requests/{body['job_id']}"
    client = ServiceClient(load_settings())
    with pytest.raises(ServiceError) as missing:
        client.call("DELETE", route, what="cancel")
    assert (missing.value.status, missing.value.error) == (428, "admission_required")
    assert not worker.requests[body["job_id"]].document["cancel_requested"]

    with pytest.raises(ServiceError) as early:
        client.call("POST", route + "/outputs", admission=1, what="collect")
    assert (early.value.status, early.value.error) == (409, "outputs_unavailable")
    assert len(worker.called("POST", "/outputs")) == RETRY_ATTEMPTS


@pytest.mark.parametrize("number", [None, True, -1, 1.5, "1"])
def test_bad_admission_cannot_authorize_a_cancel(worker, number, capsys):
    document = fixture("request-accepted")
    document["admission"] = number
    worker.script("read", 200, document)
    code = main(["sim", "--cancel", document["id"], "--backend", "batch-service"])
    assert code == 1 and "no valid admission" in capsys.readouterr().err
    assert not worker.called("DELETE")


def test_another_jobs_admission_cannot_authorize_a_cancel(worker, capsys):
    worker.script("read", 200, fixture("request-accepted"))
    code = main(["sim", "--cancel", "other-job", "--backend", "batch-service"])
    assert code == 1 and "different request" in capsys.readouterr().err
    assert not worker.called("DELETE")


def test_cancel_racing_a_new_admission_reads_it_but_does_not_cancel_it(worker, capsys):
    body = fixture("request-create-sim")
    job_id = body["job_id"]
    _, old = worker.create(body)
    worker.script("read", 200, old)
    worker.requests[job_id].document["state"] = "expired"
    worker.create(body)

    code = main(["sim", "--cancel", job_id, "--backend", "batch-service"])

    assert code == 1
    assert "admission_changed (state staging)" in capsys.readouterr().err
    assert [verb for verb, _, _ in worker.calls] == ["GET", "DELETE", "GET"]
    assert worker.requests[job_id].document["admission"] == 2
    assert not worker.requests[job_id].document["cancel_requested"]


def test_a_stale_ready_neither_stages_nor_withdraws_the_new_admission(worker, tmp_path):
    upload = worker.store_upload

    def expire_after_upload(job_id, *args):
        answer = upload(job_id, *args)
        stored = worker.requests[job_id]
        if len(stored.uploaded) == len(stored.body["inputs"]):
            stored.document["state"] = "expired"
            worker.create(stored.body)
        return answer

    worker.store_upload = expire_after_upload
    path = write_request(tmp_path)
    out = tmp_path / "out"
    with pytest.raises(sim.SimError, match="admission_changed"):
        sim.run_sim(str(path), artifacts_dir=str(out))

    job_id = worker.creates[0]["job_id"]
    assert len(worker.called("POST", "/ready")) == 1
    assert worker.calls[-1][:2] == ("GET", f"/v1/requests/{job_id}")
    assert not worker.called("DELETE")
    assert worker.requests[job_id].document["state"] == "staging"
    assert job_id in (out / OPEN_REQUESTS_FILENAME).read_text()
    # A deliberate replay selects the new admission and stages from scratch.
    worker.store_upload = upload
    report = sim.run_sim(str(path), artifacts_dir=str(out))
    assert report["passed"] == 1
    assert worker.creates[0] == worker.creates[1]


@pytest.mark.parametrize("stage", ["active", "reclaimed", "verifying", "unreadable"])
def test_losing_every_ready_acknowledgement_never_cancels_the_job(
    worker, tmp_path, stage
):
    path, outdir = write_request(tmp_path), tmp_path / "out"
    original = worker.ready
    if stage == "verifying":
        worker.verify_reads = 3

    def lost(job_id, body):
        if len(readied(worker)) == 1:
            original(job_id, body)
            stored = worker.requests[job_id]
            if stage == "active":
                worker._advance(stored)
            elif stage == "reclaimed":
                stored.document["attempts"] = fixture("request-queued-after-reclaim")[
                    "attempts"
                ]
                # Stay queued through the first reconciliation read.
                worker.queue_reads = 2
            elif stage == "unreadable":
                worker.script("read", 500, {"error": "internal"})
        return 504, {"error": "gateway_timeout"}

    worker.ready = lost
    if stage in ("unreadable", "verifying"):
        refused(path, outdir)
        assert open_ids(outdir) == [worker.creates[0]["job_id"]]
        assert not worker.called("DELETE")
        worker.ready = original
    assert sim.run_sim(str(path), artifacts_dir=str(outdir))["passed"] == 1
    assert not worker.called("DELETE")
    assert len(worker.requests) == 1 and not open_ids(outdir)
    assert readied(worker) == [worker.creates[0]["job_id"]] * RETRY_ATTEMPTS


def test_ready_reconciliation_cannot_cross_admissions(worker, tmp_path):
    path, outdir = write_request(tmp_path), tmp_path / "out"

    def lost(job_id, body):
        if len(readied(worker)) == RETRY_ATTEMPTS:
            stored = worker.requests[job_id]
            stored.document.update(state="expired", end_reason="expired")
            worker.create(stored.body)
        return 504, {"error": "gateway_timeout"}

    worker.ready = lost
    assert "admission_changed" in str(refused(path, outdir))
    (first,) = worker.creates
    assert open_ids(outdir) == [first["job_id"]]
    assert not worker.called("DELETE")
    assert worker.requests[first["job_id"]].document["admission"] == 2


def test_losing_the_read_after_a_412_does_not_trigger_cleanup(worker, tmp_path):
    def changed(job_id, body):
        worker.script("read", 500, {"error": "internal"})
        return 412, fixture("error-admission-changed")

    worker.ready = changed
    with pytest.raises(sim.SimError, match="admission_changed .*state unknown"):
        sim.run_sim(str(write_request(tmp_path)))
    assert len(worker.called("POST", "/ready")) == 1
    assert worker.calls[-1][0] == "GET"
    assert not worker.called("DELETE")


def test_a_read_that_crosses_admissions_stops_before_any_transfer(worker, tmp_path):
    read = worker.read

    def renewed(job_id):
        stored = worker.requests[job_id]
        stored.document["state"] = "expired"
        worker.create(stored.body)
        return read(job_id)

    worker.read = renewed
    with pytest.raises(sim.SimError, match="admission_changed"):
        sim.run_sim(str(write_request(tmp_path)))
    assert not worker.transfer_headers
    assert not worker.called("DELETE")


@pytest.mark.parametrize("state", ["done", "failed", "timeout", "cancelled"])
def test_a_terminal_mirror_waits_for_request_closure(state):
    active = {**fixture("request-active"), "job_status": job_status(state)}
    assert status_document(active)["state"] == "running"
    assert active["job_status"]["state"] == state
    ended = "failed" if state == "timeout" else state
    closed = {**active, "state": ended, "end_reason": state}
    assert status_document(closed)["state"] == state


@pytest.mark.parametrize("failed", [False, True])
def test_outputs_unavailable_is_temporary_even_for_a_failing_measurement(
    worker, tmp_path, failed
):
    if failed:
        worker.end_state = worker.end_reason = "failed"
        worker.job_status = job_status("failed")
        worker.outputs = {"report.json": sim_report(status="fail").encode()}
    worker.script("outputs", 409, {"error": "outputs_unavailable"})
    out = tmp_path / "out"
    report = sim.run_sim(str(write_request(tmp_path)), artifacts_dir=str(out))
    assert (report["failed"], report["errored"]) == (int(failed), 0)
    assert report["environment"]["remote"]["service"]["state"] == worker.end_state
    assert len(worker.called("POST", "/outputs")) == 2
    assert json.loads((out / OPEN_REQUESTS_FILENAME).read_text())["open"] == {}


def test_unavailable_outputs_leave_the_finished_job_open_for_replay(worker, tmp_path):
    for _ in range(RETRY_ATTEMPTS):
        worker.script("outputs", 409, {"error": "outputs_unavailable"})
    path, out = write_request(tmp_path), tmp_path / "out"
    with pytest.raises(sim.SimError) as caught:
        sim.run_sim(str(path), artifacts_dir=str(out))
    assert caught.value.code == "batch_service_unavailable"
    assert len(worker.called("POST", "/outputs")) == RETRY_ATTEMPTS
    assert worker.creates[0]["job_id"] in (out / OPEN_REQUESTS_FILENAME).read_text()

    report = sim.run_sim(str(path), artifacts_dir=str(out))
    assert report["passed"] == 1
    assert worker.creates[0] == worker.creates[1]
    assert len(worker.called("POST", "/ready")) == 1


def test_ctrl_c_during_active_poll_names_the_service_cancel(
    worker, tmp_path, monkeypatch, capsys
):
    previous = signal.getsignal(signal.SIGINT)

    def interrupt_active(seconds):
        if next(iter(worker.requests.values())).document["state"] == "active":
            signal.raise_signal(signal.SIGINT)

    monkeypatch.setattr(sim_batch_service_job, "_sleep", interrupt_active)
    with pytest.raises(sim.SimError) as caught:
        sim.run_sim(str(write_request(tmp_path)))
    assert caught.value.code == "batch_client_interrupted"
    assert signal.getsignal(signal.SIGINT) is previous
    job_id = worker.creates[0]["job_id"]
    for message in (str(caught.value), capsys.readouterr().err):
        assert f"klt sim --cancel {job_id} --backend batch-service" in message
        assert "region None" not in message
    assert not worker.called("DELETE")
