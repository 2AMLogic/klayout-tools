"""``klt sim --backend batch-service``: who decides how a request ended, what
counts as a paid attempt, and what a replay may buy. Each test drives the
fake service through one transition of the contract (sections 15.3, 15.7 and
15.8) and checks both the result and which job ids were sent to ``/ready``."""

from __future__ import annotations

import json

import pytest

from helpers import spot_launch_client
from helpers.spot_launch_client import write_request
from helpers.spot_launch_fake import attempt, fixture, job_status, sim_report
from klayout_tools import sim
from klayout_tools.cli import main
from klayout_tools.sim_batch_service_outcome import launched, paid_attempts
from klayout_tools.sim_batch_service_record import OPEN_REQUESTS_FILENAME
from klayout_tools.sim_batch_service_transfer import _final_outputs

worker = spot_launch_client.worker
no_subprocess = spot_launch_client.no_subprocess

INTERNAL = (500, {"error": "internal"})
SHORT_WAIT = {"poll_interval_s": 0.0, "capacity_wait_s": 0.05}
IDS = ("tt_1.800_27", "tt_1.800_125", "tt_1.800_m40")


def refused(path, outdir, **kwargs) -> sim.SimError:
    with pytest.raises(sim.SimError) as caught:
        sim.run_sim(str(path), artifacts_dir=str(outdir), **kwargs)
    return caught.value


def open_ids(outdir) -> list[str | None]:
    runs = json.loads((outdir / OPEN_REQUESTS_FILENAME).read_text())["open"]
    return [job["job_id"] for jobs in runs.values() for job in jobs]


def readied(worker) -> list[str]:
    return [path.split("/")[3] for _, path, _ in worker.called("POST", "/ready")]


def split(worker, tmp_path, units=2):
    """A request of ``units`` one-unit jobs, each answering with its corner."""
    worker.config["limits"]["max_units"] = 1

    def own_corner(stored):
        index = list(worker.requests.values()).index(stored) % units
        return {"report.json": sim_report((IDS[index],)).encode()}

    worker.outputs_of = own_corner
    return write_request(tmp_path, corners={"temperature_c": [27, 125, -40][:units]})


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
    assert paid_attempts({"attempts": [lost, *unpaid]}) == [lost]
    assert not launched({"state": "active", "attempts": unpaid})
    assert launched(fixture("request-queued-after-reclaim"))
    assert not launched(fixture("request-queued-not-launched"))


def test_used_up_attempts_are_reported_not_bought_again(worker, tmp_path):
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
