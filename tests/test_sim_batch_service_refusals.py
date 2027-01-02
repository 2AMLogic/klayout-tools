"""``klt sim --backend batch-service``: what the launch service refuses and
what the client refuses before it ever calls. Each refusal is terminal, names
its cause in ``error.code``, and leaves nothing launched."""

from __future__ import annotations

import json

import jsonschema
import pytest

from helpers import spot_launch_client
from helpers.spot_launch_client import REPO, write_request
from helpers.spot_launch_fake import KEY, fixture, job_status, schema
from klayout_tools import sim, sim_batch_service_http
from klayout_tools.cli import main

# The fake launch service, and the guard that no subprocess is run.
worker = spot_launch_client.worker
no_subprocess = spot_launch_client.no_subprocess


def refused(path, **kwargs) -> sim.SimError:
    with pytest.raises(sim.SimError) as caught:
        sim.run_sim(str(path), **kwargs)
    return caught.value


def test_budget_refusal_is_terminal_and_names_repo_month_and_totals(worker, tmp_path):
    body = fixture("error-budget-exceeded")
    jsonschema.validate(body, schema("error"))
    worker.script("create", 402, body)
    # A capacity wait does not turn a spent budget into something to wait on.
    path = write_request(
        tmp_path, batch={"poll_interval_s": 0.0, "capacity_wait_s": 600}
    )

    error = refused(path)

    assert error.code == "batch_budget_exceeded"
    message = str(error)
    assert REPO in message and "2027-01" in message
    assert "$8.40 of $9.00" in message
    assert "$3.10 settled, $5.30 held" in message
    assert error.details["budget"]["month_to_date_usd_micros"] == 8400000
    assert len(worker.creates) == 1
    assert not worker.called("POST", "/ready")
    # Nothing is left to re-attach to: the next run is a new request.
    record = tmp_path / ".klt" / "sim" / "batch-service-requests.json"
    assert json.loads(record.read_text())["open"] == {}


def test_budget_refusal_reaches_the_cli_envelope(worker, tmp_path, capsys):
    worker.script("create", 402, fixture("error-budget-exceeded"))

    code = main(["sim", str(write_request(tmp_path)), "--format", "json"])

    captured = capsys.readouterr()
    envelope = json.loads(captured.err[captured.err.index("{") :])
    assert code == 1
    assert captured.out == ""
    assert envelope["error"]["code"] == "batch_budget_exceeded"
    assert len(worker.creates) == 1


@pytest.mark.parametrize(
    ("status", "name", "code"),
    [
        (403, "error-no-live-dispatch", "batch_binding_no_live_dispatch"),
        (422, "error-issue-not-found", "batch_binding_issue_not_found"),
    ],
)
def test_binding_refusal_says_which_check_failed(worker, tmp_path, status, name, code):
    worker.script("create", status, fixture(name))

    error = refused(write_request(tmp_path))

    assert error.code == code
    assert error.details["check"] == fixture(name)["error"]
    assert "Nothing was held or launched" in str(error)
    assert len(worker.creates) == 1


@pytest.mark.parametrize(
    "name", ["error-binding-unverified", "error-budget-unavailable"]
)
def test_not_now_answers_are_retried_with_the_same_request(worker, tmp_path, name):
    worker.script("create", 503, fixture(name))

    report = sim.run_sim(str(write_request(tmp_path)))

    assert len(report["corners"]) == 1
    first, second = worker.creates
    assert first == second


def test_not_now_retries_are_bounded(worker, tmp_path):
    for _ in range(sim_batch_service_http.RETRY_ATTEMPTS + 5):
        worker.script("create", 503, fixture("error-budget-unavailable"))

    error = refused(write_request(tmp_path))

    assert error.code == "batch_service_unavailable"
    assert len(worker.creates) <= sim_batch_service_http.RETRY_ATTEMPTS


def test_other_refusals_are_not_retried(worker, tmp_path):
    worker.script("create", 403, fixture("error-repo-not-admitted"))

    error = refused(write_request(tmp_path))

    assert error.code == "batch_service_refused"
    assert "repo_not_admitted" in str(error)
    assert len(worker.creates) == 1


@pytest.mark.parametrize(
    ("last_refusal", "code"),
    [
        (None, "batch_concurrency_cap"),
        ({"class": "quota", "at": "2027-01-06T12:00:00Z"}, "batch_concurrency_cap"),
        ({"class": "capacity", "at": "2027-01-06T12:00:00Z"}, "batch_no_capacity"),
    ],
)
def test_queue_wait_timeout_keeps_the_batch_codes(worker, tmp_path, last_refusal, code):
    worker.stay_queued = True
    worker.last_refusal = last_refusal
    path = write_request(
        tmp_path, batch={"poll_interval_s": 0.0, "capacity_wait_s": 0.05}
    )

    error = refused(path)

    assert error.code == code
    (body,) = worker.creates
    assert body["wait_seconds"] == 1
    # The request is withdrawn, so it holds no budget and cannot launch later.
    assert worker.called("DELETE", body["job_id"])
    assert worker.requests[body["job_id"]].document["state"] == "cancelled"


def test_a_request_the_service_expired_in_the_queue_is_a_capacity_timeout(
    worker, tmp_path
):
    worker.end_state, worker.end_reason, worker.job_status = "expired", None, None
    worker.queue_reads = worker.active_reads = 0
    worker.last_refusal = {"class": "capacity", "at": "2027-01-06T12:00:00Z"}
    path = write_request(tmp_path)
    original = worker._advance

    def expire_when_queued(stored):
        if stored.document["state"] == "queued":
            stored.document.update(state="expired", last_refusal=worker.last_refusal)
            return
        original(stored)

    worker._advance = expire_when_queued

    assert refused(path).code == "batch_no_capacity"


def test_a_job_cancelled_while_queued_is_reported_cancelled(worker, tmp_path):
    path = write_request(tmp_path)
    original = worker.ready

    def ready_then_cancel(job_id, body):
        answer = original(job_id, body)
        worker.cancel(job_id)
        return answer

    worker.ready = ready_then_cancel

    assert refused(path).code == "batch_job_cancelled"


def test_a_job_that_failed_on_the_fleet_reports_its_units_errored(worker, tmp_path):
    worker.end_state, worker.end_reason = "failed", "failed"
    worker.job_status = job_status("failed")
    worker.outputs = {}

    report = sim.run_sim(str(write_request(tmp_path)))

    assert report["errored"] == 1
    assert report["environment"]["remote"]["service"]["state"] == "failed"


def test_a_job_killed_at_its_bound_with_no_status_of_its_own(worker, tmp_path):
    """The service ended the request (`timeout`) while the mirrored status
    still says running: the run ends instead of polling on."""
    worker.end_state, worker.end_reason = "failed", "timeout"
    worker.job_status = job_status("running")
    worker.outputs = {}

    report = sim.run_sim(str(write_request(tmp_path)))

    assert report["errored"] == 1
    assert report["environment"]["remote"]["state"] == "timeout"


# --------------------------------------------------------------------------- #
# Refused before any call
# --------------------------------------------------------------------------- #


def test_missing_issue_fails_before_any_network_call(worker, tmp_path, monkeypatch):
    monkeypatch.delenv("LOOM_ISSUE")

    error = refused(write_request(tmp_path))

    assert error.code == "batch_service_issue_required"
    assert "--issue" in str(error)
    assert worker.calls == []


def test_repo_and_issue_flags_override_the_environment(worker, tmp_path):
    path = write_request(tmp_path)

    main(["sim", str(path), "--repo", "other-org/other", "--issue", "7"])

    (body,) = worker.creates
    assert (body["repo"], body["issue"]) == ("other-org/other", 7)


def test_empty_explicit_repo_cannot_charge_the_environment(worker, tmp_path):
    path = write_request(tmp_path)
    assert main(["sim", str(path), "--repo", "", "--issue", "7"]) == 1
    assert not worker.calls


def test_repo_falls_back_to_the_origin_remote(worker, tmp_path, monkeypatch):
    import subprocess

    monkeypatch.delenv("LOOM_REPO")
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    subprocess.run(
        ["git", "-C", str(tmp_path), "remote", "add", "origin"]
        + ["git@github.com:remote-org/remote-repo.git"],
        check=True,
    )

    sim.run_sim(str(write_request(tmp_path)))

    assert worker.creates[0]["repo"] == "remote-org/remote-repo"


@pytest.mark.parametrize(
    "variable", ["KLT_BATCH_SERVICE_URL", "KLT_BATCH_SERVICE_KEY_FILE"]
)
def test_missing_setting_fails_before_any_network_call(
    worker, tmp_path, monkeypatch, variable
):
    monkeypatch.delenv(variable)

    error = refused(write_request(tmp_path))

    assert error.code == "batch_service_unconfigured"
    assert variable in str(error)
    assert worker.calls == []


def test_unusable_key_file_fails_before_any_network_call(worker, tmp_path, monkeypatch):
    path = write_request(tmp_path)
    key_file = tmp_path / "service.key"

    key_file.chmod(0o644)
    loose = refused(path)
    monkeypatch.setenv("KLT_BATCH_SERVICE_KEY_FILE", str(tmp_path / "absent.key"))
    absent = refused(path)

    assert loose.code == absent.code == "batch_service_unconfigured"
    assert "chmod 600" in str(loose)
    assert KEY not in str(loose) and KEY not in str(absent)
    assert worker.calls == []


def test_a_plain_http_service_url_is_refused(worker, tmp_path, monkeypatch):
    monkeypatch.setenv("KLT_BATCH_SERVICE_URL", "http://service.example.invalid")

    error = refused(write_request(tmp_path))

    assert error.code == "batch_service_unconfigured"
    assert "https" in str(error)
    assert "service.example.invalid" not in str(error)


def test_a_wrong_key_is_refused_without_echoing_it(worker, tmp_path):
    (tmp_path / "service.key").write_text("another-key-0123456789\n")

    error = refused(write_request(tmp_path))

    assert error.code == "batch_service_refused"
    assert "another-key" not in str(error)
    assert len(worker.calls) == 1


@pytest.mark.parametrize(
    ("overrides", "kwargs", "needle"),
    [
        ({"batch": {"capacity": "on-demand"}}, {}, "Spot capacity only"),
        ({}, {"resume": True}, "resume"),
        ({}, {"submit_only": True}, "submit-only"),
        ({}, {"attach_job_id": "klt-sim-0123456789ab"}, "attach"),
    ],
)
def test_modes_not_served_yet_are_refused_by_name(
    worker, tmp_path, overrides, kwargs, needle
):
    error = refused(write_request(tmp_path, **overrides), **kwargs)

    assert needle in str(error)
    assert worker.creates == []


@pytest.mark.parametrize("extra", [[], ["--estimate-only"]])
@pytest.mark.parametrize("selection", [["--shard", "0/2"], ["--units", "0:1"]])
def test_a_unit_slice_is_refused_before_any_network_call(
    worker, tmp_path, capsys, selection, extra
):
    """A slice runs on this host only. Submitting the whole request, or
    estimating it, would answer for units the caller did not select."""
    path = write_request(tmp_path, corners={"temperature_c": [27, 85]})

    code = main(["sim", str(path), *selection, *extra, "--format", "json"])

    captured = capsys.readouterr()
    message = json.loads(captured.err[captured.err.index("{") :])["error"]["message"]
    assert code == 1
    assert " ".join(selection) in message and "`batch-service`" in message
    assert worker.calls == []


def test_deck_list_requests_are_refused_by_name(worker, tmp_path):
    (tmp_path / "a.cir").write_text("* deck\n.end\n")
    path = tmp_path / "decks.json"
    path.write_text(
        json.dumps(
            {"backend": "batch-service", "decks": [{"id": "a", "deck": "a.cir"}]}
        )
    )

    error = refused(path)

    assert error.code == "batch_service_unsupported"
    assert "deck-list" in str(error)
    assert worker.calls == []


def test_a_disabled_shape_is_refused_before_submitting(worker, tmp_path):
    worker.config["shapes"]["sim"]["enabled"] = False

    error = refused(write_request(tmp_path))

    assert error.code == "batch_service_shape_unavailable"
    assert worker.creates == []


def test_estimate_only_needs_the_service_backend(worker, tmp_path, capsys):
    path = write_request(tmp_path, backend="local")

    assert main(["sim", str(path), "--estimate-only"]) == 1
    assert "--estimate-only requires backend 'batch-service'" in capsys.readouterr().err
