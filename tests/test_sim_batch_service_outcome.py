"""``klt sim --backend batch-service``: who decides how a request ended, what
counts as a paid attempt, and what a replay may buy. Each test drives the
fake service through one transition of the contract (sections 15.3, 15.7 and
15.8) and checks both the result and which job ids were sent to ``/ready``."""

from __future__ import annotations

import json

import pytest

from helpers import spot_launch_client
from helpers.spot_launch_client import open_ids, readied, refused, write_request
from helpers.spot_launch_fake import attempt, fixture, job_status, sim_report
from klayout_tools import sim
from klayout_tools.cli import main
from klayout_tools.sim_batch_service_outcome import launched, paid_attempts
from klayout_tools.sim_batch_service_transfer import _final_outputs

worker = spot_launch_client.worker
no_subprocess = spot_launch_client.no_subprocess

INTERNAL = (500, {"error": "internal"})
SHORT_WAIT = {"poll_interval_s": 0.0, "capacity_wait_s": 0.05}


def script_states(worker, *steps):
    """Give the staged request each of ``steps`` in turn, one per read. The
    last one stays."""
    advance, left = worker._advance, list(steps)

    def scripted(stored):
        if stored.document["state"] == "staging":
            advance(stored)
            return
        if left:
            stored.document.update(left.pop(0))

    worker._advance = scripted


# --------------------------------------------------------------------------- #
# The service decides how a request ended
# --------------------------------------------------------------------------- #


def test_an_owners_cancel_outranks_a_job_that_finished(worker, tmp_path, capsys):
    """The guest finished and passed, but the cancel was recorded before the
    request closed: it is cancelled, and no result is claimed."""
    worker.end_state = worker.end_reason = "cancelled"
    path, outdir = write_request(tmp_path), tmp_path / "out"

    code = main(["sim", str(path), "-o", str(outdir), "--format", "json"])

    assert code == 1
    assert "batch_job_cancelled" in capsys.readouterr().err
    saved = json.loads((outdir / "report.json").read_text())
    assert saved["error"]["code"] == "batch_job_cancelled"
    assert worker.called("POST", "/outputs") == []


def test_a_reported_cancellation_is_closed(worker, tmp_path):
    path, outdir = write_request(tmp_path), tmp_path / "out"
    worker.end_state = worker.end_reason = "cancelled"
    assert refused(path, outdir).code == "batch_job_cancelled"
    assert open_ids(outdir) == []
    worker.end_state = worker.end_reason = "done"

    assert sim.run_sim(str(path), artifacts_dir=str(outdir))["passed"] == 1

    assert len(worker.requests) == 2


def test_a_deadline_kill_is_a_timeout_whatever_the_guest_wrote(worker, tmp_path):
    worker.end_state, worker.end_reason = "failed", "timeout"
    worker.job_status = job_status("cancelled")
    worker.outputs = {}
    outdir = tmp_path / "out"

    report = sim.run_sim(str(write_request(tmp_path)), artifacts_dir=str(outdir))

    assert report["errored"] == 1
    assert report["environment"]["remote"]["state"] == "timeout"
    assert open_ids(outdir) == []


@pytest.mark.parametrize("mirror", [None, job_status("running"), job_status("done")])
def test_a_failing_report_is_read_whatever_the_mirror_says(worker, tmp_path, mirror):
    worker.end_state = worker.end_reason = "failed"
    worker.job_status = mirror
    worker.outputs = {"report.json": sim_report(status="fail").encode()}

    report = sim.run_sim(str(write_request(tmp_path)))

    assert (report["failed"], report["errored"]) == (1, 0)


# --------------------------------------------------------------------------- #
# Paid attempts
# --------------------------------------------------------------------------- #


def test_only_an_attempt_with_an_instance_is_paid():
    lost = {**attempt("released", "lost"), "cost_usd_micros": None}
    unpaid = [
        attempt("released", "not_sent", n=2, paid=False),
        attempt("released", "not_launched", n=2, paid=False),
        attempt("rejected", n=2, paid=False),
        attempt("launching", n=2, paid=False),
    ]
    for later in unpaid:
        assert paid_attempts({"attempts": [lost, later]}) == [lost]
        assert not launched({"state": "active", "attempts": [later]})
    assert launched(fixture("request-queued-after-reclaim"))
    assert not launched(fixture("request-queued-not-launched"))


@pytest.mark.parametrize(
    "corrupt",
    [
        None,
        lambda doc: doc.pop("attempts"),
        lambda doc: doc.update(attempts=None),
        lambda doc: doc.update(attempts=[{"n": 1}]),
        lambda doc: doc["attempts"][0].pop("instance_ids"),
        lambda doc: doc["attempts"][0].update(state="unknown"),
        lambda doc: doc["attempts"][0].update(cost_usd_micros="bad"),
    ],
    ids=[
        "valid",
        "missing",
        "null",
        "incomplete",
        "no_instances",
        "bad_state",
        "bad_cost",
    ],
)
def test_used_up_attempts_are_reported_not_bought_again(worker, tmp_path, corrupt):
    """The only attempt was lost with its instance: no mirror, no cost. The
    replay reports that, and buys nothing."""
    outdir = tmp_path / "out"
    path = write_request(
        tmp_path, batch={"poll_interval_s": 0.0, "max_launch_attempts": 1}
    )
    worker.outputs = {}
    lost = {**attempt("released", "lost"), "cost_usd_micros": None}
    original = worker.ready

    def ready_then_lose_the_read(job_id, body):
        answer = original(job_id, body)
        for _ in range(8):
            worker.script("read", *INTERNAL)
        return answer

    worker.ready = ready_then_lose_the_read
    refused(path, outdir)
    worker.scripted.clear()
    (stored,) = worker.requests.values()
    stored.document.update(
        state="failed", end_reason="attempts_exhausted", attempts=[lost]
    )
    if corrupt:
        view = worker._view

        def broken(row):
            document = view(row)
            if row is stored:
                corrupt(document)
            return document

        worker._view = broken
        assert refused(path, outdir).code == "batch_service_bad_response"
        assert open_ids(outdir) == [stored.body["job_id"]]
        assert not worker.called("DELETE")
        worker._view = view

    report = sim.run_sim(str(path), artifacts_dir=str(outdir))

    assert report["errored"] == 1
    assert len(worker.requests) == 1 and worker.creates[0] == worker.creates[1]
    assert readied(worker) == [stored.body["job_id"]]


@pytest.mark.parametrize("ending", ["not_sent", "not_launched"])
def test_an_unpaid_later_attempt_does_not_hide_the_paid_outputs(ending):
    paid = attempt("released", "failed")
    later = attempt("released", ending, n=2, paid=False)
    document = {
        "attempts": [paid, later],
        "outputs": [],
        "outputs_reservation_id": paid["reservation_id"],
    }
    assert _final_outputs(document) == []
    document["outputs_reservation_id"] = later["reservation_id"]
    assert _final_outputs(document) is None


# --------------------------------------------------------------------------- #
# Results that could not be fetched
# --------------------------------------------------------------------------- #


def test_a_failed_download_keeps_a_failing_result_for_the_next_run(worker, tmp_path):
    worker.end_state = worker.end_reason = "failed"
    worker.job_status = job_status("failed")
    worker.outputs = {"report.json": sim_report(status="fail").encode()}
    worker.download_refusals = {"report.json": 4}
    path, outdir = write_request(tmp_path), tmp_path / "out"

    assert refused(path, outdir).code == "batch_service_download_failed"
    assert open_ids(outdir) == [worker.creates[0]["job_id"]]
    report = sim.run_sim(str(path), artifacts_dir=str(outdir))

    assert (report["failed"], report["errored"]) == (1, 0)
    assert readied(worker) == [worker.creates[0]["job_id"]]


# --------------------------------------------------------------------------- #
# The queue, before and after a paid launch
# --------------------------------------------------------------------------- #


def test_an_attempt_granted_and_refused_still_ends_as_no_capacity(worker, tmp_path):
    """Granted, refused for capacity, queued again, expired: the job never
    ran, so there is nothing to collect."""
    refusal = {"class": "capacity", "at": "2027-01-06T12:00:59Z"}
    rejected = attempt("rejected", paid=False)
    script_states(
        worker,
        {"state": "active", "attempts": [attempt("launching", paid=False)]},
        {"state": "queued", "attempts": [rejected], "last_refusal": refusal},
        {"state": "expired", "end_reason": "expired"},
    )

    error = refused(write_request(tmp_path), tmp_path / "out")

    assert error.code == "batch_no_capacity"
    assert worker.called("POST", "/outputs") == []
    assert worker.called("DELETE") == []


def test_a_reclaimed_job_waits_past_the_capacity_wait(worker, tmp_path, monkeypatch):
    """After a paid launch the service holds the job's retry: the capacity
    wait no longer applies, and running it out withdraws nothing."""
    path = write_request(tmp_path, batch=SHORT_WAIT)
    outdir = tmp_path / "out"
    worker.script("read", *INTERNAL)
    refused(path, outdir)
    (stored,) = worker.requests.values()
    queued = fixture("request-queued-after-reclaim")
    retry = [queued["attempts"][0], attempt("running", n=2)]
    stored.document.update(
        {k: queued[k] for k in ("state", "attempts", "last_refusal")}
    )
    waited = []

    def requeued(held):
        waited.append(held.document["state"])
        if len(waited) == 20:
            held.document.update(state="active", attempts=retry)
        if len(waited) == 22:
            retry[1] = attempt("released", "done", n=2)
            held.document.update(state="done", end_reason="done", attempts=retry)
        if held.outputs_asked:
            held.outputs_generation = held.outputs_asked
            held.document["outputs_reservation_id"] = retry[1]["reservation_id"]
            held.document["outputs"] = worker._output_entries(held)

    worker._advance = requeued
    clock = iter(range(0, 100000, 5))
    monkeypatch.setattr(
        "klayout_tools.sim_batch_service_job.time.monotonic", lambda: next(clock)
    )

    report = sim.run_sim(str(path), artifacts_dir=str(outdir))

    assert report["passed"] == 1
    assert worker.called("DELETE") == [] and readied(worker) == []
    assert len(worker.requests) == 1


def test_a_launch_the_service_never_confirms_is_left_open(
    worker, tmp_path, monkeypatch
):
    script_states(
        worker, {"state": "active", "attempts": [attempt("uncertain", paid=False)]}
    )
    clock = iter(range(0, 10_000_000, 300))
    monkeypatch.setattr(
        "klayout_tools.sim_batch_service_job.time.monotonic", lambda: next(clock)
    )
    outdir = tmp_path / "out"

    error = refused(write_request(tmp_path), outdir)

    assert error.code == "batch_service_launch_unconfirmed"
    assert worker.called("DELETE") == []
    assert open_ids(outdir) == [worker.creates[0]["job_id"]]


# --------------------------------------------------------------------------- #
# Replay
# --------------------------------------------------------------------------- #


def test_a_changed_job_does_not_withdraw_a_paid_retry(worker, tmp_path):
    path, outdir = write_request(tmp_path), tmp_path / "out"
    worker.script("read", *INTERNAL)
    refused(path, outdir)
    (stored,) = worker.requests.values()
    queued = fixture("request-queued-after-reclaim")
    stored.document.update(state="queued", attempts=queued["attempts"])
    worker.stay_queued = True
    (tmp_path / "body.spice").write_text("R1 vdd out 2k\nC1 out 0 1n\n")

    assert refused(path, outdir).code == "batch_service_request_open"

    assert worker.called("DELETE") == [] and len(worker.creates) == 1
    assert open_ids(outdir) == [stored.body["job_id"]]


def expired_then_sent_again(worker, tmp_path):
    """Admission 1 expired; sending it again was taken, but every answer said
    the write is unconfirmed."""
    path, outdir = write_request(tmp_path), tmp_path / "out"
    worker.script("read", *INTERNAL)
    refused(path, outdir)
    (stored,) = worker.requests.values()
    stored.document["state"] = "expired"
    for _ in range(8):
        worker.script("create", 503, fixture("error-request-unknown"))
    assert refused(path, outdir).code == "batch_service_unavailable"
    (tmp_path / "body.spice").write_text("R1 vdd out 2k\nC1 out 0 1n\n")
    return path, outdir, stored.body


def test_an_expired_row_is_settled_before_a_changed_job_replaces_it(worker, tmp_path):
    path, outdir, body = expired_then_sent_again(worker, tmp_path)
    before = len(worker.creates)

    sim.run_sim(str(path), artifacts_dir=str(outdir))

    settled, fresh = worker.creates[before:]
    assert settled == body and fresh["job_id"] != body["job_id"]
    renewed = worker.requests[body["job_id"]].document
    assert (renewed["admission"], renewed["state"]) == (2, "cancelled")
    assert readied(worker) == [fresh["job_id"]]


def test_an_expired_row_that_cannot_be_settled_keeps_its_id(worker, tmp_path):
    path, outdir, body = expired_then_sent_again(worker, tmp_path)
    for _ in range(8):
        worker.script("create", 503, fixture("error-request-unknown"))

    assert refused(path, outdir).code == "batch_service_unavailable"

    assert {sent["job_id"] for sent in worker.creates} == {body["job_id"]}
    assert open_ids(outdir) == [body["job_id"]]


@pytest.mark.parametrize(
    "knob",
    [
        {"poll_timeout_s": 3600},
        {"poll_interval_s": 0.5},
        {"interrupted_grace_s": 60},
        {"max_concurrent_jobs": 4},
        {"job_ceiling_check": "enforce"},
    ],
)
def test_changing_how_the_client_waits_collects_the_same_job(worker, tmp_path, knob):
    outdir = tmp_path / "out"
    worker.script("outputs", 400, {"error": "invalid_request"})
    refused(write_request(tmp_path), outdir)
    path = write_request(tmp_path, batch={"poll_interval_s": 0.0, **knob})

    report = sim.run_sim(str(path), artifacts_dir=str(outdir))

    assert report["passed"] == 1
    assert worker.creates[0] == worker.creates[1]
    assert readied(worker) == [worker.creates[0]["job_id"]]
