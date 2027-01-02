"""``klt sim --backend batch-service``: what a later run may start, replace or
take back. Each test drives the loopback service and checks the command's
answer and which job ids were submitted and sent to ``/ready``, which is what
the fleet may launch and the budget may pay for."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta

import pytest

from helpers import spot_launch_client
from helpers.spot_launch_client import open_ids, readied, refused, write_request
from helpers.spot_launch_fake import attempt, fixture, job_status, sim_report
from klayout_tools import sim
from klayout_tools.cli import main
from klayout_tools.sim_batch_service_errors import ServiceError
from klayout_tools.sim_batch_service_outcome import paid_attempts, status_document
from klayout_tools.sim_batch_service_record import OPEN_REQUESTS_FILENAME
from klayout_tools.sim_batch_service_request import canonical_sha256, request_digest
from klayout_tools.sim_batch_service_transfer import _final_outputs

worker = spot_launch_client.worker
no_subprocess = spot_launch_client.no_subprocess

INTERNAL = (500, {"error": "internal"})
IDS = ("default/novdd/27C", "default/novdd/125C", "default/novdd/-40C")
SIGNED = "https://store.example/out?X-Amz-Signature=0123456789abcdef"


def split(worker, tmp_path, units=2, **overrides):
    """A request of ``units`` one-unit jobs. Each answers with the corner its
    own request names."""
    worker.config["limits"]["max_units"] = 1

    def own_corner(stored):
        pushed = json.loads(stored.uploaded["request.json"])
        text = json.dumps(pushed)
        index = next(i for i, t in ((1, "125"), (2, "-40"), (0, "27")) if t in text)
        return {"report.json": sim_report((IDS[index],)).encode()}

    worker.outputs_of = own_corner
    corners = {"temperature_c": [27, 125, -40][:units]}
    return write_request(tmp_path, corners=corners, **overrides)


def change_the_netlist(tmp_path):
    (tmp_path / "body.spice").write_text("R1 vdd out 2k\nC1 out 0 1n\n")


def left_open(worker, path, outdir, **document):
    """Run ``path`` until its first poll is lost; put the request the service
    keeps in the state ``document`` says. Returns the stored request."""
    worker.script("read", *INTERNAL)
    refused(path, outdir)
    (stored,) = worker.requests.values()
    stored.document.update(document)
    return stored


# --------------------------------------------------------------------------- #
# The limit on concurrent jobs
# --------------------------------------------------------------------------- #


def lose_the_second_while_active(worker, path, outdir):
    """The first job fails its upload and is released; the second is running
    when its poll is lost. Returns the second's stored request."""
    original, ready = worker.read, worker.ready

    def read(job_id):
        stored = worker.requests[job_id]
        if stored.document["state"] == "active":
            return 400, {"error": "invalid_request"}
        return original(job_id)

    def fail_the_first(job_id, body):
        if job_id == worker.creates[0]["job_id"]:
            return 400, {"error": "invalid_request"}
        return ready(job_id, body)

    worker.read, worker.ready = read, fail_the_first
    report = sim.run_sim(str(path), artifacts_dir=str(outdir), max_concurrent_jobs=1)
    worker.read, worker.ready = original, ready
    assert report["errored"] == 2
    second = worker.creates[1]["job_id"]
    assert open_ids(outdir) == [None, second]
    return worker.requests[second]


def test_a_replacement_waits_for_a_job_still_running(worker, tmp_path):
    path, outdir = split(worker, tmp_path), tmp_path / "out"
    stored = lose_the_second_while_active(worker, path, outdir)
    original, state_at_ready = worker.ready, []

    def ready(job_id, body):
        state_at_ready.append(stored.document["state"])
        return original(job_id, body)

    worker.ready = ready

    report = sim.run_sim(str(path), artifacts_dir=str(outdir), max_concurrent_jobs=1)

    assert state_at_ready == ["done"]
    assert [c["corner_id"] for c in report["corners"]] == list(IDS[:2])
    assert report["passed"] == 2 and open_ids(outdir) == []


@pytest.mark.parametrize("marked", [True, False])
def test_a_staged_job_counts_once_its_inputs_are_marked(worker, tmp_path, marked):
    """Both jobs were left in ``staging``. Only the service knows whether the
    second was marked uploaded and may start any moment."""
    path, outdir = split(worker, tmp_path), tmp_path / "out"
    worker.read, original = (lambda job_id: INTERNAL), worker.read
    sim.run_sim(str(path), artifacts_dir=str(outdir))
    worker.read = original
    first, second = open_ids(outdir)
    if marked:
        stored = worker.requests[second]
        stored.verify_in = 2
        stored.uploaded = {"request.json": b'{"temperature_c": 125}'}
    before = len(worker.calls)

    report = sim.run_sim(str(path), artifacts_dir=str(outdir), max_concurrent_jobs=1)

    assert report["passed"] == 2
    ready = readied(worker)
    fresh = worker.creates[-1]["job_id"]
    assert ready == ([fresh] if marked else [first, fresh])
    replaced = first if marked else second
    assert worker.requests[replaced].document["state"] == "cancelled"
    asked = [c[1] for c in worker.calls[before:] if c[1].endswith("/uploads")]
    assert f"/v1/requests/{second}/uploads" in asked


def test_a_job_behind_the_limit_keeps_its_whole_queue_wait(worker, tmp_path):
    """The queue deadline runs from the submission. The first job takes twice
    the wait, and its inputs are verified after a while."""
    worker.check_deadline, worker.verify_reads = True, 2
    shift = timedelta()
    worker.now = lambda: datetime.now(UTC) + shift
    original = worker.ask_outputs

    def after_two_minutes(job_id):
        nonlocal shift
        shift += timedelta(seconds=120)
        return original(job_id)

    worker.ask_outputs = after_two_minutes
    batch = {"poll_interval_s": 0.0, "capacity_wait_s": 60, "max_concurrent_jobs": 1}
    path = split(worker, tmp_path, batch=batch)

    report = sim.run_sim(str(path), artifacts_dir=str(tmp_path / "out"))

    assert report["passed"] == 2
    deadlines = [r.document["deadline"] for r in worker.requests.values()]
    assert deadlines[0] < deadlines[1]


def test_an_uploaded_job_that_met_its_deadline_is_not_a_staging_failure(
    worker, tmp_path
):
    worker.check_deadline, worker.verify_reads = True, 1
    batch = {"poll_interval_s": 0.0, "capacity_wait_s": 1}
    path = write_request(tmp_path, batch=batch)
    original = worker.ready

    def late(job_id, body):
        worker.now = lambda: datetime.now(UTC) + timedelta(seconds=90)
        return original(job_id, body)

    worker.ready = late

    assert refused(path, tmp_path / "out").code == "batch_concurrency_cap"


# --------------------------------------------------------------------------- #
# Replacing an earlier request
# --------------------------------------------------------------------------- #


def test_an_expired_request_still_holding_budget_is_not_replaced(worker, tmp_path):
    """The service answers the replay with the expired admission itself: it
    has not released that hold yet."""
    path, outdir = write_request(tmp_path), tmp_path / "out"
    stored = left_open(worker, path, outdir, state="expired", end_reason="expired")
    original = worker.create
    worker.create = lambda body: (200, worker._view(stored))
    change_the_netlist(tmp_path)

    error = refused(path, outdir)

    assert error.code == "batch_service_request_open"
    assert {body["job_id"] for body in worker.creates} == {stored.body["job_id"]}
    assert open_ids(outdir) == [stored.body["job_id"]] and readied(worker) == []
    worker.create = original

    assert sim.run_sim(str(path), artifacts_dir=str(outdir))["passed"] == 1

    assert readied(worker) == [worker.creates[-1]["job_id"]]


def test_a_budget_refusal_met_while_settling_ends_the_run(worker, tmp_path):
    path, outdir = write_request(tmp_path), tmp_path / "out"
    stored = left_open(worker, path, outdir, state="expired", end_reason="expired")
    worker.script("create", 402, fixture("error-budget-exceeded"))
    change_the_netlist(tmp_path)

    error = refused(path, outdir)

    assert error.code == "batch_budget_exceeded"
    assert error.details["budget"]["limit_usd_micros"] == 9000000
    assert [b["job_id"] for b in worker.creates] == [stored.body["job_id"]] * 2
    assert readied(worker) == [] and open_ids(outdir) == []


def test_a_replay_newly_admitted_is_taken_back_with_its_siblings(worker, tmp_path):
    """The first submit never arrived, so posting its recorded body again is
    what creates it. The second job is then refused."""
    path, outdir = split(worker, tmp_path), tmp_path / "out"
    worker.script("create", *INTERNAL)
    refused(path, outdir)
    (first, _unsent) = open_ids(outdir)
    original = worker.create

    def budget_for_one(body):
        if worker.requests:
            return 402, fixture("error-budget-exceeded")
        return original(body)

    worker.create = budget_for_one

    assert refused(path, outdir).code == "batch_budget_exceeded"

    assert worker.requests[first].document["state"] == "cancelled"
    assert len(worker.called("DELETE")) == 1
    assert readied(worker) == [] and open_ids(outdir) == []


def test_a_refusal_leaves_an_earlier_runs_request_alone(worker, tmp_path):
    path, outdir = split(worker, tmp_path), tmp_path / "out"
    lose_the_second_while_active(worker, path, outdir)
    worker.stay_queued = True
    (_, second) = open_ids(outdir)
    original = worker.create

    def refuse_new(body):
        if body["job_id"] in worker.requests:
            return original(body)
        return 402, fixture("error-budget-exceeded")

    worker.create = refuse_new
    before = len(worker.called("DELETE"))

    assert refused(path, outdir).code == "batch_budget_exceeded"

    assert len(worker.called("DELETE")) == before
    assert open_ids(outdir) == [None, second]


# --------------------------------------------------------------------------- #
# The record of open requests
# --------------------------------------------------------------------------- #


def redigest(body):
    body["request_digest"] = request_digest(body)


@pytest.mark.parametrize(
    "edit",
    [
        lambda body: body.update(issue=413),
        lambda body: body["job"].update(cmd="true"),
        lambda body: body.update(estimate_usd_micros=1),
        lambda body: body.update(wait_seconds=5),
        # Consistent in itself, but not what this run asks for.
        lambda body: (body.update(issue=413), redigest(body)),
        lambda body: (body.update(repo="example-org/other"), redigest(body)),
    ],
)
@pytest.mark.parametrize("resealed", [False, True])
def test_an_edited_record_is_neither_replayed_nor_cancelled(
    worker, tmp_path, edit, resealed
):
    path, outdir = write_request(tmp_path), tmp_path / "out"
    worker.script("create", *INTERNAL)
    refused(path, outdir)
    record = outdir / OPEN_REQUESTS_FILENAME
    document = json.loads(record.read_text())
    ((job,),) = document["open"].values()
    edit(job["body"])
    terms_only = request_digest(job["body"]) == worker.creates[0]["request_digest"]
    if resealed and not terms_only:
        job["body_sha256"] = canonical_sha256(job["body"])
    record.write_text(json.dumps(document))
    calls = len(worker.creates)

    error = refused(path, outdir)

    assert error.code == "batch_service_record_unusable"
    assert len(worker.creates) == calls and worker.called("DELETE") == []
    assert json.loads(record.read_text()) == document


@pytest.mark.parametrize("flag", ["--estimate-only", "--dry-run"])
def test_an_estimate_cannot_replace_the_record(worker, tmp_path, capsys, flag):
    path, outdir = write_request(tmp_path), tmp_path / "out"
    left_open(worker, path, outdir)
    record = outdir / OPEN_REQUESTS_FILENAME
    before = record.read_bytes()
    argv = ["sim", str(path), flag, "-o", str(outdir), "--report-out", str(record)]

    code = main([*argv, "--format", "json"])

    assert code == 1
    assert "sim_report_out_collision" in capsys.readouterr().err
    assert record.read_bytes() == before


@pytest.mark.parametrize(
    "knob",
    [
        {"capacity_retries": 0},
        {"capacity_backoff_cap_s": 60},
        {"capacity": "spot"},
        {"launch_timeout_s": 900},
        {"image_pointer_timeout_s": 60},
        {"region": "us-west-2"},
    ],
)
def test_a_setting_of_the_batch_launcher_buys_nothing_again(worker, tmp_path, knob):
    outdir = tmp_path / "out"
    worker.script("outputs", 400, {"error": "invalid_request"})
    refused(write_request(tmp_path), outdir)
    path = write_request(tmp_path, batch={"poll_interval_s": 0.0, **knob})

    assert sim.run_sim(str(path), artifacts_dir=str(outdir))["passed"] == 1

    assert readied(worker) == [worker.creates[0]["job_id"]]
    assert open_ids(outdir) == []


# --------------------------------------------------------------------------- #
# What the service says
# --------------------------------------------------------------------------- #


def test_the_highest_numbered_paid_attempt_has_the_outputs():
    reclaimed = attempt("released", "spot_reclaim")
    final = attempt("released", "done", n=2)
    document = {"attempts": [final, reclaimed], "outputs": []}
    assert paid_attempts(document) == [reclaimed, final]
    document["outputs_reservation_id"] = reclaimed["reservation_id"]
    assert _final_outputs(document) is None
    document["outputs_reservation_id"] = final["reservation_id"]
    assert _final_outputs(document) == []


@pytest.mark.parametrize("numbers", [(1, 1), (None, 2), (0, 1), ("1", 2)])
def test_attempts_that_do_not_say_which_was_last_are_refused(numbers):
    listed = [{**attempt("released", "done"), "n": n} for n in numbers]
    with pytest.raises(ServiceError) as caught:
        paid_attempts({"attempts": listed})
    assert caught.value.code == "batch_service_bad_response"


def test_an_unknown_guest_state_is_never_repeated(worker, tmp_path, capsys):
    worker.active_reads = 99
    original = worker._advance

    def leak(stored):
        original(stored)
        if stored.document["state"] == "active":
            stored.document["job_status"] = job_status(SIGNED)

    worker._advance = leak
    outdir = tmp_path / "out"

    code = main(["sim", str(write_request(tmp_path)), "-o", str(outdir)])

    captured = capsys.readouterr()
    saved = (outdir / "report.json").read_text()
    assert code == 1 and "unrecognized" in saved
    for text in (captured.out, captured.err, saved):
        assert "X-Amz" not in text and "store.example" not in text


def test_only_the_contracts_status_fields_reach_the_collector():
    mirrored = {**job_status("running"), "detail": SIGNED, "updated_at": SIGNED}
    assert status_document({"state": "active", "job_status": mirrored}) == {
        "state": "running"
    }


# --------------------------------------------------------------------------- #
# Job limits
# --------------------------------------------------------------------------- #


def test_a_replacement_meets_the_ceiling_policy_of_this_run(worker, tmp_path):
    outdir = tmp_path / "out"
    batch = {"poll_interval_s": 0.0, "job_timeout_s": 4000}
    stored = left_open(worker, write_request(tmp_path, batch=batch), outdir)
    path = write_request(tmp_path, batch={**batch, "job_ceiling_check": "enforce"})
    change_the_netlist(tmp_path)

    assert refused(path, outdir).code == "batch_job_ceiling_exceeded"

    assert len(worker.creates) == 1 and worker.called("DELETE") == []
    assert open_ids(outdir) == [stored.body["job_id"]]


@pytest.mark.parametrize("source", ["request", "env"])
def test_the_callers_lower_ceiling_is_honoured(worker, tmp_path, monkeypatch, source):
    batch = {"poll_interval_s": 0.0}
    if source == "request":
        batch["max_job_seconds"] = 150
    else:
        monkeypatch.setenv("KLT_BATCH_MAX_JOB_SECONDS", "150")
    enforced = write_request(tmp_path, batch={**batch, "job_ceiling_check": "enforce"})

    error = refused(enforced, tmp_path / "out")

    assert error.code == "batch_job_ceiling_exceeded"
    assert "150s batch.max_job_seconds allows" in str(error)
    assert worker.creates == []

    sim.run_sim(str(write_request(tmp_path, batch=batch)))

    assert worker.creates[0]["shape"]["max_seconds"] == 150


def test_a_ceiling_below_the_services_shortest_job_is_refused(worker, tmp_path):
    batch = {"poll_interval_s": 0.0, "max_job_seconds": 30}

    error = refused(write_request(tmp_path, batch=batch), tmp_path / "out")

    assert error.code == "batch_job_ceiling_exceeded" and worker.creates == []


def test_an_estimate_is_refused_for_what_the_run_would_be(worker, tmp_path, capsys):
    models = {"pdk": "sky130A", "pdk_root": str(tmp_path)}
    path = write_request(tmp_path, models=models)

    code = main(["sim", str(path), "--estimate-only", "--format", "json"])

    assert code == 1
    assert "models_pdk_root_host_path" in capsys.readouterr().err
    assert worker.calls == []
