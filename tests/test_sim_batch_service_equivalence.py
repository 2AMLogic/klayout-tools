"""What a retry may launch: the same inputs never buy a second job, a job that
may have started is never cancelled for waiting, and a spent launch limit is
reported before anything replaces it."""

from __future__ import annotations

import json

import pytest

from helpers import spot_launch_client
from helpers.spot_launch_client import open_ids, readied, refused, write_request
from helpers.spot_launch_fake import attempt, job_status
from klayout_tools import sim, sim_batch_service_job
from klayout_tools.sim_batch_service_record import OPEN_REQUESTS_FILENAME
from test_sim_batch_service_replay import INTERNAL, change_the_netlist, left_open, split

worker = spot_launch_client.worker
no_subprocess = spot_launch_client.no_subprocess


def _reversed(value):
    if isinstance(value, dict):
        return {key: _reversed(value[key]) for key in reversed(value)}
    return [_reversed(item) for item in value] if isinstance(value, list) else value


def _rewrite(path, change):
    path.write_text(json.dumps(change(json.loads(path.read_text()))))


# --------------------------------------------------------------------------- #
# Equivalent inputs
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("shards", [1, 2])
@pytest.mark.parametrize("state", ["staging", "done"])
def test_reordered_keys_are_the_same_run(worker, tmp_path, shards, state):
    outdir = tmp_path / "out"
    fields = {"options": {"timeout_s": 60, "max_workers": 2}}
    path = (
        write_request(tmp_path, **fields)
        if shards == 1
        else split(worker, tmp_path, **fields)
    )
    lost = "ask_outputs" if state == "done" else "read"
    original = getattr(worker, lost)
    setattr(worker, lost, lambda job_id: INTERNAL)
    if shards == 1:
        refused(path, outdir)
    else:
        assert sim.run_sim(str(path), artifacts_dir=str(outdir))["passed"] == 0
    setattr(worker, lost, original)
    assert len(readied(worker)) == (shards if state == "done" else 0)
    posted = {body["job_id"] for body in worker.creates}
    assert set(open_ids(outdir)) == posted and len(posted) == shards
    _rewrite(path, _reversed)

    report = sim.run_sim(str(path), artifacts_dir=str(outdir))

    assert report["passed"] == shards
    assert set(readied(worker)) == posted and len(readied(worker)) == shards
    assert set(worker.requests) == posted and open_ids(outdir) == []


def test_reordered_supply_rails_are_the_same_explicit_points(worker, tmp_path):
    """A split run sends each job its own points, rails included."""
    outdir = tmp_path / "out"
    worker.config["limits"]["max_units"] = 1
    path = write_request(
        tmp_path, corners={"supply_v": {"Vdd": [1.0, 1.1], "Vref": [0.5, 0.6]}}
    )
    (tmp_path / "body.spice").write_text(
        "Vdd vdd 0 DC 1.0\nVref ref 0 DC 0.5\nR1 vdd ref 1k\n"
    )
    original, worker.read = worker.read, lambda job_id: INTERNAL
    sim.run_sim(str(path), artifacts_dir=str(outdir))
    first = open_ids(outdir)
    worker.read = original
    _rewrite(path, _reversed)

    sim.run_sim(str(path), artifacts_dir=str(outdir))

    assert sorted(readied(worker)) == sorted(first) == sorted(worker.requests)


def test_an_altered_recorded_request_is_refused(worker, tmp_path):
    path, outdir = write_request(tmp_path), tmp_path / "out"
    left_open(worker, path, outdir)
    record = outdir / OPEN_REQUESTS_FILENAME
    before = json.loads(record.read_text())
    posts = len(worker.creates)
    for text in ('{"netlist": "other.spice"}', "{"):
        document = json.loads(json.dumps(before))
        for jobs in document["open"].values():
            jobs[0]["request"] = text
        record.write_text(json.dumps(document))
        assert refused(path, outdir).code == "batch_service_record_unusable"
    assert len(worker.creates) == posts


@pytest.mark.parametrize("knob", ["max_job_seconds", "max_units_per_job"])
@pytest.mark.parametrize("source", ["added", "removed"])
def test_a_limit_the_job_already_meets_is_not_a_different_run(
    worker, tmp_path, knob, source
):
    outdir = tmp_path / "out"
    plain = {"poll_interval_s": 0.0, "job_timeout_s": 240}
    limited = {**plain, knob: 300}
    before, after = (plain, limited) if source == "added" else (limited, plain)
    worker.script("outputs", *INTERNAL)
    refused(write_request(tmp_path, batch=before), outdir)
    first = readied(worker)

    report = sim.run_sim(
        str(write_request(tmp_path, batch=after)), artifacts_dir=str(outdir)
    )

    assert report["passed"] == 1
    assert readied(worker) == first and len(worker.requests) == 1
    assert open_ids(outdir) == []


@pytest.mark.parametrize("knob", ["max_job_seconds", "max_units_per_job"])
def test_a_recorded_job_over_a_new_limit_buys_no_admission(worker, tmp_path, knob):
    outdir = tmp_path / "out"
    corners = {"temperature_c": [27, 125]}
    batch = {"poll_interval_s": 0.0, "job_timeout_s": 240}
    path = write_request(tmp_path, corners=corners, batch=batch)
    stored = left_open(worker, path, outdir, state="expired", end_reason="expired")
    lower = {"max_job_seconds": 150, "max_units_per_job": 1}[knob]
    path = write_request(tmp_path, corners=corners, batch={**batch, knob: lower})

    assert refused(path, outdir).code == "batch_job_ceiling_exceeded"

    assert worker.creates == [stored.body] and not readied(worker)
    assert open_ids(outdir) == [stored.body["job_id"]]


# --------------------------------------------------------------------------- #
# A launch limit that is spent
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    ("reason", "code"),
    [
        ("attempts_exhausted", "batch_launch_attempts_exhausted"),
        ("launch_refused", "batch_service_launch_refused"),
    ],
)
@pytest.mark.parametrize("limited", [False, True])
def test_a_launch_verdict_is_reported_before_a_job_replaces_it(
    worker, tmp_path, reason, code, limited
):
    outdir = tmp_path / "out"
    batch = {"poll_interval_s": 0.0, "max_launch_attempts": 1}
    if limited:
        batch["max_concurrent_jobs"] = 1
    path = write_request(tmp_path, batch=batch)
    original = worker.ready

    def ready_then_lose_the_read(job_id, body):
        answer = original(job_id, body)
        worker.read = lambda job_id: INTERNAL
        return answer

    read, worker.ready = worker.read, ready_then_lose_the_read
    refused(path, outdir)
    worker.read, worker.ready = read, original
    (stored,) = worker.requests.values()
    rejected = {**attempt("rejected", paid=False), "refusal_class": "other"}
    stored.document.update(state="failed", end_reason=reason, attempts=[rejected])
    first = readied(worker)
    assert open_ids(outdir) == first

    assert refused(path, outdir).code == code

    assert readied(worker) == first and len(worker.requests) == 1
    assert open_ids(outdir) == []
    # Reported, so running the command again is a decision to buy a new job.
    assert sim.run_sim(str(path), artifacts_dir=str(outdir))["passed"] == 1
    assert len(readied(worker)) == 2


def test_changed_inputs_still_replace_a_job_that_was_never_launched(worker, tmp_path):
    path, outdir = write_request(tmp_path), tmp_path / "out"
    left_open(worker, path, outdir, state="failed", end_reason="attempts_exhausted")
    change_the_netlist(tmp_path)
    assert sim.run_sim(str(path), artifacts_dir=str(outdir))["passed"] == 1
    assert len(worker.requests) == 2


# --------------------------------------------------------------------------- #
# Waits that run out
# --------------------------------------------------------------------------- #


def test_a_queue_timeout_leaves_a_job_that_just_started_alone(worker, tmp_path):
    """The fleet launches the job after the last read said ``queued``."""
    worker.stay_queued = True
    outdir = tmp_path / "out"
    batch = {"poll_interval_s": 0.0, "capacity_wait_s": 0.05}
    path = write_request(tmp_path, batch=batch)
    cancel = worker.cancel

    def launched_first(job_id):
        worker.requests[job_id].document.update(
            state="active",
            job_status=job_status("running"),
            attempts=[attempt("running")],
        )
        return cancel(job_id)

    worker.cancel = launched_first
    error = refused(path, outdir)

    assert error.code == "batch_concurrency_cap"
    assert "was not cancelled" in str(error) and "may still run" in str(error)
    (stored,) = worker.requests.values()
    assert worker.called("DELETE") == [] and not stored.document["cancel_requested"]
    first = readied(worker)
    assert open_ids(outdir) == first

    worker.stay_queued = False
    assert sim.run_sim(str(path), artifacts_dir=str(outdir))["passed"] == 1
    assert readied(worker) == first and open_ids(outdir) == []


@pytest.mark.parametrize("marked", [True, False])
def test_only_inputs_never_marked_ready_are_withdrawn(
    worker, tmp_path, monkeypatch, marked
):
    outdir = tmp_path / "out"
    worker.verify_reads = worker.mint_after = 10**6
    if marked:
        worker.mint_after, ready = 1, worker.ready

        def time_passes(job_id, body):
            monkeypatch.setattr(sim_batch_service_job, "_STAGING_LIMIT_S", 0.0)
            return ready(job_id, body)

        worker.ready = time_passes
    else:
        monkeypatch.setattr(sim_batch_service_job, "_STAGING_LIMIT_S", 0.0)

    error = refused(write_request(tmp_path), outdir)

    assert error.code == "batch_service_staging_expired"
    assert len(readied(worker)) == int(marked)
    assert len(worker.called("DELETE")) == int(not marked)
    assert open_ids(outdir) == (readied(worker) if marked else [])
