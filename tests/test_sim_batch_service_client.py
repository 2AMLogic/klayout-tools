"""Pieces of ``klt sim --backend batch-service`` below the end-to-end runs:
the service client's retries, how a request is read as a job status, who a
run is charged to, the record of open requests, and the requests that end
without their job ever running."""

from __future__ import annotations

import json
import socket

import pytest

from helpers import spot_launch_client
from helpers.spot_launch_client import write_request
from helpers.spot_launch_fake import KEY, fixture, job_status
from klayout_tools import sim
from klayout_tools.sim_batch_service_errors import ServiceError, refusal
from klayout_tools.sim_batch_service_http import (
    RETRY_ATTEMPTS,
    ServiceClient,
    load_settings,
)
from klayout_tools.sim_batch_service_request import (
    OpenRequests,
    canonical_sha256,
    resolve_issue,
    resolve_repo,
    service_options,
)
from klayout_tools.sim_batch_service_runner import status_document

# The fake launch service, and the guard that no subprocess is run.
worker = spot_launch_client.worker
no_subprocess = spot_launch_client.no_subprocess


def test_an_unreachable_service_is_retried_then_reported_without_its_address(
    worker, monkeypatch
):
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        closed_port = probe.getsockname()[1]
    monkeypatch.setenv("KLT_BATCH_SERVICE_URL", f"http://127.0.0.1:{closed_port}/x")
    client = ServiceClient(load_settings())

    with pytest.raises(ServiceError) as caught:
        client.call("GET", "/v1/config", what="read its configuration")

    assert caught.value.code == "batch_service_unreachable"
    assert caught.value.details == {"attempts": RETRY_ATTEMPTS}
    assert str(closed_port) not in str(caught.value) and KEY not in str(caught.value)
    assert repr(client) == "ServiceClient(<launch service>)"
    assert KEY not in repr(load_settings())


def test_the_services_retry_hint_sets_the_pause(worker, monkeypatch):
    import time

    pauses: list[float] = []
    monkeypatch.setattr(time, "sleep", pauses.append)
    worker.script("config", 503, fixture("error-request-unknown"))
    worker.script("config", 429, {"error": "rate_limited"})

    status, config = ServiceClient(load_settings()).call(
        "GET", "/v1/config", what="read its configuration"
    )

    assert status == 200 and config["stage"] == 1
    assert pauses[0] == fixture("error-request-unknown")["retry_after_s"]
    assert 0 < pauses[1] <= 30


def test_an_answer_that_is_not_json_is_a_bad_response(worker):
    worker.script("config", 200, [])  # type: ignore[arg-type]

    with pytest.raises(ServiceError) as caught:
        ServiceClient(load_settings()).call("GET", "/v1/config", what="read")

    assert caught.value.code == "batch_service_bad_response"


def test_a_refusal_bounds_and_flattens_what_the_service_said():
    error = refusal(403, {"error": "not_owner", "message": "x\ny " * 400}, "read it")

    assert error.code == "batch_service_refused"
    assert (error.status, error.error) == (403, "not_owner")
    assert "\n" not in str(error) and len(str(error)) < 600
    assert refusal(500, None, "read it").error == "http_500"


# --------------------------------------------------------------------------- #
# The request as a job status
# --------------------------------------------------------------------------- #


def test_a_live_request_shows_the_fleets_own_status():
    assert status_document(fixture("request-accepted")) is None
    active = status_document(fixture("request-active"))
    assert active == fixture("request-active")["job_status"]


def test_a_finished_request_is_terminal_whatever_the_mirror_says():
    done = fixture("request-done-after-reclaim")
    assert status_document(done)["state"] == "done"
    killed = {**done, "state": "failed", "end_reason": "timeout"}
    killed["job_status"] = job_status("running")
    assert status_document(killed)["state"] == "timeout"
    assert "timeout" in status_document(killed)["detail"]
    lost = {**done, "state": "failed", "end_reason": "spot_reclaim", "job_status": None}
    assert status_document(lost)["state"] == "failed"
    cancelled = {**done, "state": "cancelled", "end_reason": None}
    cancelled["job_status"] = job_status("running")
    assert status_document(cancelled)["state"] == "cancelled"


# --------------------------------------------------------------------------- #
# Who the run is charged to
# --------------------------------------------------------------------------- #


def test_issue_comes_from_the_flag_then_the_environment(monkeypatch):
    monkeypatch.setenv("LOOM_ISSUE", "#31")
    assert resolve_issue() == 31
    with service_options(issue=7):
        assert resolve_issue() == 7
    for bad in ("0", "-4", "12abc", "１２"):
        monkeypatch.setenv("LOOM_ISSUE", bad)
        with pytest.raises(sim.SimError) as caught:
            resolve_issue()
        assert caught.value.code == "batch_service_issue_required"


def test_repo_must_be_owner_slash_name(monkeypatch, tmp_path):
    monkeypatch.setenv("LOOM_REPO", "not a repo")
    with pytest.raises(sim.SimError) as caught:
        resolve_repo(str(tmp_path))
    assert caught.value.code == "batch_service_repo_required"
    monkeypatch.delenv("LOOM_REPO")
    monkeypatch.setenv("GIT_CEILING_DIRECTORIES", str(tmp_path.parent))
    with pytest.raises(sim.SimError, match="--repo"):
        resolve_repo(str(tmp_path))
    with service_options(repo="example-org/example"):
        assert resolve_repo(str(tmp_path)) == "example-org/example"


# --------------------------------------------------------------------------- #
# Open requests
# --------------------------------------------------------------------------- #


def test_open_requests_reuse_an_id_until_it_is_closed(tmp_path):
    minted = iter(["klt-sim-a", "klt-sim-b", "klt-sim-c"])
    record = OpenRequests(str(tmp_path / "out"))

    assert record.job_id("asked-1", lambda: next(minted)) == ("klt-sim-a", False)
    # A second client of the same directory finds it.
    again = OpenRequests(str(tmp_path / "out"))
    assert again.job_id("asked-1", lambda: next(minted)) == ("klt-sim-a", True)
    assert again.job_id("asked-2", lambda: next(minted)) == ("klt-sim-b", False)
    again.close("asked-1")
    again.close("never-opened")
    assert record.job_id("asked-1", lambda: next(minted)) == ("klt-sim-c", False)


def test_open_requests_survive_a_damaged_record_and_no_directory(tmp_path):
    out = tmp_path / "out"
    out.mkdir()
    (out / "batch-service-requests.json").write_text("{not json")
    assert OpenRequests(str(out)).job_id("a", lambda: "klt-sim-a")[1] is False
    (out / "batch-service-requests.json").write_text(json.dumps({"open": [1]}))
    assert OpenRequests(str(out)).job_id("a", lambda: "klt-sim-a")[1] is False
    memory = OpenRequests(None)
    assert memory.job_id("a", lambda: "klt-sim-a") == ("klt-sim-a", False)
    assert memory.job_id("a", lambda: "klt-sim-b") == ("klt-sim-a", True)


def test_the_digest_ignores_key_order():
    assert canonical_sha256({"a": 1, "b": [2]}) == canonical_sha256({"b": [2], "a": 1})
    assert canonical_sha256({"a": 1}) != canonical_sha256({"a": 2})


# --------------------------------------------------------------------------- #
# Requests that end before their job runs
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    ("ending", "code"),
    [
        (
            {"state": "failed", "end_reason": "upload_failed"},
            "batch_service_upload_failed",
        ),
        (
            {"state": "failed", "end_reason": "attempts_exhausted"},
            "batch_launch_attempts_exhausted",
        ),
        (
            {"state": "failed", "end_reason": "launch_refused"},
            "batch_service_launch_refused",
        ),
        ({"state": "refused", "end_reason": None}, "batch_service_refused"),
        (
            {
                "state": "refused",
                "last_refusal": fixture("request-refused-budget")["last_refusal"],
            },
            "batch_budget_exceeded",
        ),
    ],
)
def test_a_request_that_ends_unlaunched_says_why(worker, tmp_path, ending, code):
    original = worker.ready

    def ready_then_end(job_id, body):
        original(job_id, body)
        stored = worker.requests[job_id]
        stored.document.update(ending)
        return 200, worker._view(stored)

    worker.ready = ready_then_end

    with pytest.raises(sim.SimError) as caught:
        sim.run_sim(str(write_request(tmp_path)))

    assert caught.value.code == code
    assert not worker.called("POST", "/outputs")


def test_a_request_that_expired_before_staging_finished(worker, tmp_path):
    original = worker.ready

    def expire(job_id, body):
        original(job_id, body)
        stored = worker.requests[job_id]
        stored.document.update(state="expired", last_refusal=None)
        return 200, worker._view(stored)

    worker.ready = expire

    with pytest.raises(sim.SimError) as caught:
        sim.run_sim(str(write_request(tmp_path)))

    assert caught.value.code == "batch_service_staging_expired"


def test_inputs_over_the_services_limits_are_refused_before_submitting(
    worker, tmp_path
):
    worker.config["limits"]["max_input_bytes"] = 10

    with pytest.raises(sim.SimError) as caught:
        sim.run_sim(str(write_request(tmp_path)))

    assert caught.value.code == "batch_service_input_limit"
    assert worker.creates == []
