"""``klt sim --backend batch-service``: what a run leaves behind and what the
next one does with it. A request holds budget until the service says it is
over, so an interrupted, refused or half-finished run must be found again and
never paid for twice; and a run reports only what the service confirmed."""

from __future__ import annotations

import json

import pytest

from helpers import spot_launch_client
from helpers.spot_launch_client import write_request
from helpers.spot_launch_fake import fixture, job_status, sim_report
from klayout_tools import sim
from klayout_tools.cli import main
from klayout_tools.sim_batch_service_record import OPEN_REQUESTS_FILENAME

# The fake launch service, and the guard that no subprocess is run.
worker = spot_launch_client.worker
no_subprocess = spot_launch_client.no_subprocess

INTERNAL = (500, {"error": "internal"})
TWO = {"temperature_c": [27, 125]}
IDS = ("tt_1.800_27", "tt_1.800_125")


def refused(path, outdir) -> sim.SimError:
    with pytest.raises(sim.SimError) as caught:
        sim.run_sim(str(path), artifacts_dir=str(outdir))
    return caught.value


def open_ids(outdir) -> list[str | None]:
    runs = json.loads((outdir / OPEN_REQUESTS_FILENAME).read_text())["open"]
    return [job["job_id"] for jobs in runs.values() for job in jobs]


def split_in_two(worker, tmp_path, **overrides):
    """A two-unit request sent as two one-unit jobs, each answering with its
    own corner."""
    worker.config["limits"]["max_units"] = 1

    def own_corner(stored):
        index = list(worker.requests.values()).index(stored) % 2
        return {"report.json": sim_report((IDS[index],)).encode()}

    worker.outputs_of = own_corner
    return write_request(tmp_path, corners=TWO, **overrides)


# --------------------------------------------------------------------------- #
# The record comes first
# --------------------------------------------------------------------------- #


def test_nothing_is_submitted_when_the_record_cannot_be_read(worker, tmp_path):
    (tmp_path / "out" / OPEN_REQUESTS_FILENAME).mkdir(parents=True)

    error = refused(write_request(tmp_path), tmp_path / "out")

    assert error.code == "batch_service_record_unusable"
    assert worker.calls == []


def test_nothing_is_submitted_when_the_record_cannot_be_saved(
    worker, tmp_path, monkeypatch
):
    from klayout_tools import sim_batch_service_record

    def full(*args):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(sim_batch_service_record.os, "fsync", full)

    error = refused(write_request(tmp_path), tmp_path / "out")

    assert error.code == "batch_service_record_unusable"
    assert "No space left" in str(error)
    assert worker.creates == []
    assert not list((tmp_path / "out").glob("*.tmp"))


# --------------------------------------------------------------------------- #
# Replay
# --------------------------------------------------------------------------- #


def test_a_replay_sends_the_terms_first_posted_not_todays(worker, tmp_path):
    """The service compares the whole body: a rate, margin or wait that moved
    between the runs must not turn the replay into a second request."""
    outdir = tmp_path / "out"
    worker.script("read", *INTERNAL)
    refused(write_request(tmp_path), outdir)
    worker.config["budget"]["kill_margin_s"] += 1
    worker.config["shapes"]["sim"]["max_seconds"] -= 1
    path = write_request(
        tmp_path, batch={"poll_interval_s": 0.0, "capacity_wait_s": 300}
    )

    sim.run_sim(str(path), artifacts_dir=str(outdir))

    first, second = worker.creates
    assert first == second
    assert len(worker.requests) == 1


def test_a_changed_job_waits_for_an_earlier_one_that_is_running(worker, tmp_path):
    outdir = tmp_path / "out"
    path = write_request(tmp_path)
    worker.script("read", *INTERNAL)
    refused(path, outdir)
    (stored,) = worker.requests.values()
    stored.document.update(state="active", job_status=job_status("running"))
    worker.active_reads = 99
    (tmp_path / "body.spice").write_text("R1 vdd out 2k\nC1 out 0 1n\n")

    error = refused(path, outdir)

    assert error.code == "batch_service_request_open"
    assert stored.body["job_id"] in str(error)
    assert len(worker.creates) == 1
    assert open_ids(outdir) == [stored.body["job_id"]]


def test_a_changed_job_settles_an_earlier_one_never_seen_stored(worker, tmp_path):
    """The first submit's fate is unknown: the service may hold budget for a
    request it cannot show. The same body is posted again to settle it, and
    only then withdrawn."""
    outdir = tmp_path / "out"
    path = write_request(tmp_path)
    worker.script("create", *INTERNAL)
    refused(path, outdir)
    assert worker.requests == {} and len(open_ids(outdir)) == 1
    (tmp_path / "body.spice").write_text("R1 vdd out 2k\nC1 out 0 1n\n")

    sim.run_sim(str(path), artifacts_dir=str(outdir))

    lost, settled, fresh = worker.creates
    assert lost == settled and fresh["job_id"] != lost["job_id"]
    assert worker.requests[lost["job_id"]].document["state"] == "cancelled"


def test_a_cancelled_request_is_replaced_on_the_next_run(worker, tmp_path):
    outdir = tmp_path / "out"
    path = write_request(tmp_path)
    worker.script("read", *INTERNAL)
    refused(path, outdir)
    worker.cancel(worker.creates[0]["job_id"])

    report = sim.run_sim(str(path), artifacts_dir=str(outdir))

    assert report["errored"] == 0
    assert len(worker.requests) == 2


def test_an_open_request_of_another_run_is_named(worker, tmp_path, capsys):
    outdir = tmp_path / "out"
    worker.script("read", *INTERNAL)
    refused(write_request(tmp_path), outdir)
    capsys.readouterr()

    sim.run_sim(
        str(write_request(tmp_path, corners={"temperature_c": [27]})),
        artifacts_dir=str(outdir),
    )

    assert worker.creates[0]["job_id"] in capsys.readouterr().err
    assert open_ids(outdir) == [worker.creates[0]["job_id"]]


def test_a_finished_shard_is_collected_again_not_run_again(worker, tmp_path):
    outdir = tmp_path / "out"
    path = split_in_two(worker, tmp_path)
    original = worker.read

    def lose_second(job_id):
        if job_id == worker.creates[1]["job_id"]:
            return INTERNAL
        return original(job_id)

    worker.read = lose_second
    first = sim.run_sim(str(path), artifacts_dir=str(outdir))
    worker.read = original
    assert [c["status"] for c in first["corners"]] == ["pass", "error"]
    assert open_ids(outdir) == [body["job_id"] for body in worker.creates]

    second = sim.run_sim(str(path), artifacts_dir=str(outdir))

    assert [c["status"] for c in second["corners"]] == ["pass", "pass"]
    assert len(worker.requests) == 2
    assert worker.creates[:2] == worker.creates[2:]
    assert open_ids(outdir) == []


# --------------------------------------------------------------------------- #
# Withdrawals
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    "answer", [INTERNAL, (200, {}), (200, {"id": "another", "cancel": "recorded"})]
)
def test_a_queue_timeout_claims_no_release_it_cannot_confirm(worker, tmp_path, answer):
    worker.stay_queued = True
    worker.script("cancel", *answer)
    outdir = tmp_path / "out"
    path = write_request(
        tmp_path, batch={"poll_interval_s": 0.0, "capacity_wait_s": 0.05}
    )

    error = refused(path, outdir)

    assert error.code == "batch_concurrency_cap"
    assert "holds no budget" not in str(error)
    assert "could not be withdrawn" in str(error)
    assert open_ids(outdir) == [worker.creates[0]["job_id"]]


def test_a_confirmed_withdrawal_lets_the_next_run_submit_anew(worker, tmp_path):
    """The timeout's advice is to submit again later. The withdrawn request
    is forgotten, so doing that is not answered with the cancelled one."""
    worker.stay_queued = True
    outdir = tmp_path / "out"
    path = write_request(
        tmp_path, batch={"poll_interval_s": 0.0, "capacity_wait_s": 0.05}
    )

    error = refused(path, outdir)

    assert error.code == "batch_concurrency_cap"
    assert "withdrawn and holds no budget" in str(error)
    assert open_ids(outdir) == []
    worker.stay_queued = False

    report = sim.run_sim(str(path), artifacts_dir=str(outdir))

    first, second = worker.creates
    assert second["job_id"] != first["job_id"]
    assert report["errored"] == 0
    assert worker.requests[first["job_id"]].document["state"] == "cancelled"


def test_a_recorded_cancel_is_not_yet_a_release(worker, tmp_path):
    worker.stay_queued = True
    outdir = tmp_path / "out"
    worker.cancel = lambda job_id: (200, {**fixture("cancel-recorded"), "id": job_id})
    path = write_request(
        tmp_path, batch={"poll_interval_s": 0.0, "capacity_wait_s": 0.05}
    )

    error = refused(path, outdir)

    assert "cancel is recorded, but the service has not confirmed" in str(error)
    assert open_ids(outdir) == [worker.creates[0]["job_id"]]


def test_a_lost_ready_answer_keeps_the_id_to_replay(worker, tmp_path):
    """The service took the ready and queued the job, but neither that answer
    nor the cancel got through."""
    outdir = tmp_path / "out"
    path = write_request(tmp_path)
    original = worker.ready

    def accept_then_fail(job_id, body):
        original(job_id, body)
        return INTERNAL

    worker.ready = accept_then_fail
    worker.script("cancel", *INTERNAL)
    error = refused(path, outdir)
    assert "may still run and hold budget" in str(error)
    worker.ready = original

    sim.run_sim(str(path), artifacts_dir=str(outdir))

    assert len(worker.requests) == 1


def test_inputs_already_marked_uploaded_are_not_asked_for_again(worker, tmp_path):
    outdir = tmp_path / "out"
    path = write_request(tmp_path)
    worker.script("read", *INTERNAL)
    refused(path, outdir)
    (stored,) = worker.requests.values()
    worker.script("uploads", 409, fixture("error-uploads-closed"))
    original = worker.read

    def staged(job_id):
        stored.document.update(state="active", job_status=job_status("running"))
        worker.read = original
        return original(job_id)

    worker.read = staged

    report = sim.run_sim(str(path), artifacts_dir=str(outdir))

    assert report["errored"] == 0
    assert worker.transfer_headers and not worker.called("POST", "/ready")


@pytest.mark.parametrize("cancel", [None, INTERNAL])
def test_a_refused_shard_rolls_back_its_sibling_as_far_as_confirmed(
    worker, tmp_path, capsys, cancel
):
    outdir = tmp_path / "out"
    path = split_in_two(worker, tmp_path)
    original = worker.create

    def budget_for_one(body):
        if worker.requests:
            return 402, fixture("error-budget-exceeded")
        return original(body)

    worker.create = budget_for_one
    if cancel:
        worker.script("cancel", *cancel)

    error = refused(path, outdir)

    assert error.code == "batch_budget_exceeded"
    err = capsys.readouterr().err
    first = worker.creates[0]["job_id"]
    assert ("holds no budget" in err) is (cancel is None)
    assert open_ids(outdir) == ([] if cancel is None else [first, None])


def test_cancel_needs_the_services_acknowledgement(worker, capsys):
    body = fixture("request-create-sim")
    worker.create(body)
    worker.script("cancel", 200, {})

    code = main(["sim", "--cancel", body["job_id"], "--backend", "batch-service"])

    captured = capsys.readouterr()
    assert code == 1
    assert "cancel recorded" not in captured.out
    assert "did not confirm" in captured.err


# --------------------------------------------------------------------------- #
# Results and limits
# --------------------------------------------------------------------------- #


def test_a_failing_corner_is_a_result_not_an_infrastructure_failure(worker, tmp_path):
    """The fleet marks a job whose corner failed a limit ``failed``, and the
    mirrored status says no more than that: the report decides."""
    worker.end_state, worker.end_reason = "failed", "failed"
    worker.job_status = job_status("failed")
    worker.outputs = {"report.json": sim_report(status="fail").encode()}

    report = sim.run_sim(str(write_request(tmp_path)))

    assert (report["failed"], report["errored"]) == (1, 0)
    assert len(worker.called("POST", "/outputs")) == 1


@pytest.mark.parametrize(
    "text",
    [
        sim_report(),  # a pass does not explain a non-zero exit
        "{not json",
        json.dumps({"schema_version": 2, "error": {"command": "sim", "message": "x"}}),
    ],
)
def test_a_failed_job_without_a_report_that_explains_it_stays_failed(
    worker, tmp_path, text
):
    worker.end_state, worker.end_reason = "failed", "failed"
    worker.job_status = job_status("failed")
    worker.outputs = {"report.json": text.encode()}

    assert sim.run_sim(str(write_request(tmp_path)))["errored"] == 1


def test_every_job_of_a_run_simulates_the_same_netlist(worker, tmp_path):
    path = split_in_two(worker, tmp_path)
    original = worker.create

    def edit_after_first(body):
        (tmp_path / "body.spice").write_text("R1 vdd out 9k\nC1 out 0 1n\n")
        return original(body)

    worker.create = edit_after_first

    sim.run_sim(str(path))

    netlists = {r.uploaded["netlist.cir"] for r in worker.requests.values()}
    assert len(worker.requests) == 2 and len(netlists) == 1
    assert b"9k" not in netlists.pop()


def test_the_worker_and_unit_limits_reach_the_jobs(worker, tmp_path):
    path = split_in_two(worker, tmp_path, options={"max_workers": 8})
    worker.config["limits"]["max_units"] = 64

    sim.run_sim(str(path), max_workers=2, max_units_per_job=1)

    assert [body["units"] for body in worker.creates] == [1, 1]
    for stored in worker.requests.values():
        assert (
            json.loads(stored.uploaded["request.json"])["options"]["max_workers"] == 2
        )


def test_the_concurrency_limit_bounds_the_jobs_in_flight(worker, tmp_path):
    """One at a time: the second job is staged after the first is done, and
    an expiry while it waited is renewed by posting the same body."""
    path = split_in_two(worker, tmp_path)
    original = worker.create

    def expire_while_waiting(body):
        if len(worker.creates) == 4:  # the second job's renewal
            worker.requests[body["job_id"]].document["state"] = "expired"
        return original(body)

    worker.create = expire_while_waiting

    report = sim.run_sim(str(path), max_concurrent_jobs=1)

    assert report["errored"] == 0 and len(worker.requests) == 2
    first, second = (body["job_id"] for body in worker.creates[:2])
    assert worker.requests[second].document["admission"] == 2
    assert worker.creates[2:] == worker.creates[:2]
    calls = [(method, path) for method, path, _ in worker.calls]
    assert calls.index(("POST", f"/v1/requests/{first}/outputs")) < calls.index(
        ("POST", f"/v1/requests/{second}/ready")
    )


def test_a_replay_the_service_disputes_is_replaced_once_it_is_over(worker, tmp_path):
    outdir = tmp_path / "out"
    path = write_request(tmp_path)
    worker.script("read", *INTERNAL)
    refused(path, outdir)
    worker.script("create", 409, fixture("error-idempotency-conflict"))

    sim.run_sim(str(path), artifacts_dir=str(outdir))

    first, disputed, fresh = worker.creates
    assert first == disputed and fresh["job_id"] != first["job_id"]
    assert worker.requests[first["job_id"]].document["state"] == "cancelled"
    assert open_ids(outdir) == []


def test_a_refused_replay_keeps_the_id_it_says_nothing_about(worker, tmp_path):
    """A binding refusal is made before the service looks the id up, so it
    does not say the earlier request is over."""
    outdir = tmp_path / "out"
    path = write_request(tmp_path)
    worker.script("read", *INTERNAL)
    refused(path, outdir)
    worker.script("create", 403, fixture("error-no-live-dispatch"))

    error = refused(path, outdir)

    assert error.code == "batch_binding_no_live_dispatch"
    assert open_ids(outdir) == [worker.creates[0]["job_id"]]


@pytest.mark.parametrize(
    ("status", "body", "code"),
    [
        (409, {"error": "uploads_closed"}, "batch_service_refused"),
        (409, {"error": "outputs_unavailable"}, "batch_service_unavailable"),
        (503, fixture("error-budget-unavailable"), "batch_service_unavailable"),
    ],
)
@pytest.mark.parametrize("reason", ["failed", "timeout"])
def test_a_failed_job_whose_outputs_cannot_be_fetched(
    worker, tmp_path, status, body, code, reason
):
    """Outputs nobody could read may hold the result, so the id is kept for
    the next run, whatever kept them from being read."""
    worker.end_state, worker.end_reason = "failed", reason
    worker.job_status = job_status(reason)
    worker.outputs = {"report.json": sim_report(status="fail").encode()}
    original = worker.ask_outputs
    worker.ask_outputs = lambda job_id: (status, body)
    outdir = tmp_path / "out"
    path = write_request(tmp_path)

    assert refused(path, outdir).code == code
    assert open_ids(outdir) == [worker.creates[0]["job_id"]]
    worker.ask_outputs = original
    report = sim.run_sim(str(path), artifacts_dir=str(outdir))

    assert report["failed"] + report["errored"] == 1
    assert len(worker.requests) == 1 and len(worker.called("POST", "/ready")) == 1
    assert open_ids(outdir) == []
