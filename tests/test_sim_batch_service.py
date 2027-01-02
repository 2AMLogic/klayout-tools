"""``klt sim --backend batch-service`` end to end against a local launch
service (``helpers.spot_launch_fake``) that serves the vendored contract
fixtures: submit, stage by presigned URL, wait, collect, and the replay,
estimate and cancel paths. Refusals are in
``test_sim_batch_service_refusals.py``."""

from __future__ import annotations

import json

import jsonschema
import pytest

from helpers import spot_launch_client
from helpers.spot_launch_client import REPO, write_request
from helpers.spot_launch_fake import KEY, fixture, schema, sim_report
from klayout_tools import sim
from klayout_tools.cli import main
from klayout_tools.sim_batch_service_record import OPEN_REQUESTS_FILENAME
from klayout_tools.sim_batch_service_request import canonical_sha256

# The fake launch service, and the guard that no subprocess is run.
worker = spot_launch_client.worker
no_subprocess = spot_launch_client.no_subprocess


def test_happy_path_submits_stages_waits_and_collects(worker, tmp_path, capsys):
    report = sim.run_sim(str(write_request(tmp_path)))

    assert [corner["corner_id"] for corner in report["corners"]] == [
        "default/novdd/27C"
    ]
    assert report["errored"] == 0
    (body,) = worker.creates
    jsonschema.validate(body, schema("request-create"))
    assert (body["repo"], body["issue"]) == (REPO, 412)
    assert body["idempotency_key"] == body["job_id"]
    # job_bound_s: options.timeout_s (120) x 1 unit + klt startup (120).
    assert body["shape"] == {
        "name": "sim",
        "capacity_class": "spot",
        "max_seconds": 240,
        "can_checkpoint": False,
    }
    assert body["units"] == body["instances"] == 1
    assert "wait_seconds" not in body
    # Every declared input reached the store, byte for byte, then `ready`.
    stored = worker.requests[body["job_id"]]
    assert sorted(stored.uploaded) == sorted(i["path"] for i in body["inputs"])
    (ready,) = worker.called("POST", "/ready")
    jsonschema.validate(ready[2], schema("request-ready"))
    assert len(worker.called("POST", "/outputs")) == 1
    service = report["environment"]["remote"]["service"]
    assert service["request_id"] == body["job_id"]
    assert (service["state"], service["replayed"]) == ("done", False)
    # The hold is shown before anything is submitted.
    err = capsys.readouterr().err
    assert err.index("holds up to $0.91") < err.index("accepted by the launch")
    assert body["estimate_usd_micros"] == 904400
    # The key goes to the service and nowhere else.
    assert worker.transfer_headers
    assert all("Authorization" not in h for h in worker.transfer_headers)
    assert all("If-Match" not in h for h in worker.transfer_headers)
    assert KEY not in err and KEY not in json.dumps(report)
    # No presigned URL is printed either.
    assert "/store/" not in err


def test_backend_is_selected_by_the_host_default(worker, tmp_path, monkeypatch):
    path = write_request(tmp_path)
    request = json.loads(path.read_text())
    del request["backend"]
    request["corners"] = {"temperature_c": [0, 27]}
    path.write_text(json.dumps(request))
    monkeypatch.setenv("KLT_SIM_BACKEND", "batch-service")
    worker.outputs = {
        "report.json": sim_report(("default/novdd/0C", "default/novdd/27C")).encode()
    }

    report = sim.run_sim(str(path))

    assert len(report["corners"]) == 2
    assert worker.creates[0]["units"] == 2


def test_replay_sends_the_same_key_and_digest(worker, tmp_path):
    """A run that lost the service part-way leaves its request open; the
    same command again re-attaches to it instead of holding budget twice."""
    path = write_request(tmp_path)
    outdir = tmp_path / "out"
    worker.script("read", 500, {"error": "internal"})

    with pytest.raises(sim.SimError) as refused:
        sim.run_sim(str(path), artifacts_dir=str(outdir))
    assert refused.value.code == "batch_service_refused"
    open_requests = json.loads((outdir / OPEN_REQUESTS_FILENAME).read_text())["open"]
    ((job,),) = open_requests.values()
    assert json.loads(job.pop("request"))["netlist"] == "body.spice"
    assert job == {
        "units": 1,
        "job_id": worker.creates[0]["job_id"],
        "body": worker.creates[0],
        "body_sha256": canonical_sha256(worker.creates[0]),
    }

    report = sim.run_sim(str(path), artifacts_dir=str(outdir))

    first, second = worker.creates
    assert second["idempotency_key"] == first["idempotency_key"]
    assert second["request_digest"] == first["request_digest"]
    assert second == first
    assert len(worker.requests) == 1
    assert report["environment"]["remote"]["service"]["replayed"] is True
    # Collected, so the request is no longer open.
    assert json.loads((outdir / OPEN_REQUESTS_FILENAME).read_text())["open"] == {}


def test_a_changed_job_under_an_open_id_is_resubmitted_under_a_new_one(
    worker, tmp_path
):
    path = write_request(tmp_path)
    outdir = tmp_path / "out"
    worker.script("read", 500, {"error": "internal"})
    with pytest.raises(sim.SimError):
        sim.run_sim(str(path), artifacts_dir=str(outdir))
    (tmp_path / "body.spice").write_text("R1 vdd out 2k\nC1 out 0 1n\n")

    sim.run_sim(str(path), artifacts_dir=str(outdir))

    first, fresh = worker.creates
    assert fresh["job_id"] != first["job_id"]
    assert fresh["request_digest"] != first["request_digest"]
    # The first one was withdrawn, and read back as over, before the second
    # was sent: the two never held budget together.
    assert worker.requests[first["job_id"]].document["state"] == "cancelled"
    calls = [(method, path.rsplit("/", 1)[-1]) for method, path, _ in worker.calls]
    cancelled = calls.index(("DELETE", first["job_id"]))
    assert calls[cancelled + 1] == ("GET", first["job_id"])
    assert calls[cancelled + 2] == ("POST", "requests")


def test_request_unknown_is_retried_with_the_same_key(worker, tmp_path):
    unknown = fixture("error-request-unknown")
    worker.script("create", 503, unknown)
    worker.script("create", 503, unknown)

    report = sim.run_sim(str(write_request(tmp_path)))

    assert len(report["corners"]) == 1
    first, second, third = worker.creates
    assert first == second == third
    assert len(worker.requests) == 1


def test_units_over_the_request_limit_are_split_into_jobs(worker, tmp_path, capsys):
    worker.config["limits"]["max_units"] = 2
    worker.outputs_by_units = {
        2: {
            "report.json": sim_report(
                ("default/novdd/-40C", "default/novdd/27C")
            ).encode()
        },
        1: {"report.json": sim_report(("default/novdd/125C",)).encode()},
    }
    path = write_request(tmp_path, corners={"temperature_c": [-40, 27, 125]})

    report = sim.run_sim(str(path))

    assert [corner["corner_id"] for corner in report["corners"]] == [
        "default/novdd/-40C",
        "default/novdd/27C",
        "default/novdd/125C",
    ]
    assert sorted(body["units"] for body in worker.creates) == [1, 2]
    # Both are submitted before either is staged.
    methods = [(method, path.rsplit("/", 1)[-1]) for method, path, _ in worker.calls]
    assert methods[:3] == [
        ("GET", "config"),
        ("POST", "requests"),
        ("POST", "requests"),
    ]
    assert "2 jobs hold up to" in capsys.readouterr().err


def test_estimate_only_prints_the_hold_and_submits_nothing(
    worker, tmp_path, monkeypatch, capsys
):
    monkeypatch.delenv("LOOM_ISSUE")
    path = write_request(tmp_path)

    code = main(["sim", str(path), "--estimate-only", "--format", "json"])

    captured = capsys.readouterr()
    assert code == 0
    report = json.loads(captured.out)
    assert report["dry_run"] is True
    estimate = report["batch_service"]["estimate"]
    assert estimate["hold_usd_micros"] == 904400
    assert estimate["jobs"] == [
        {
            "units": 1,
            "shape": "sim",
            "max_seconds": 240,
            "kill_seconds": 1140,
            "attempts_allowed": 2,
            "per_attempt_usd_micros": 452200,
            "hold_usd_micros": 904400,
        }
    ]
    assert "holds up to $0.91" in captured.err
    assert [(method, path) for method, path, _ in worker.calls] == [
        ("GET", "/v1/config")
    ]


def test_estimate_only_text_and_a_plain_dry_run_reads_nothing(worker, tmp_path, capsys):
    path = write_request(tmp_path)

    assert main(["sim", str(path), "--estimate-only"]) == 0
    assert "batch-service hold: up to $0.91 (1 job(s), shape sim)" in (
        capsys.readouterr().out
    )
    worker.calls.clear()
    assert main(["sim", str(path), "--dry-run", "--format", "json"]) == 0
    assert "batch_service" not in json.loads(capsys.readouterr().out)
    assert worker.calls == []
    assert main(["sim", str(path), "--estimate-only", "--cancel", "klt-sim-x"]) == 2


@pytest.mark.parametrize(
    "mode",
    [
        ["--batch-set"],
        ["--find-completed"],
        ["--list-jobs"],
        ["--op-lint"],
        ["--check"],
        ["--compare-decks", "other.json"],
    ],
)
def test_estimate_only_is_refused_before_a_mode_that_ignores_it(
    worker, tmp_path, monkeypatch, capsys, mode
):
    """``--batch-set`` submits members of its own: reaching it with
    ``--estimate-only`` would launch what the flag promises not to."""
    from klayout_tools.cli import sim_cmd

    def entered(*args, **kwargs):
        raise AssertionError("the mode was dispatched")

    for name in ("run_sim_set", "run_find_completed", "run_job_list", "run_op_sanity"):
        monkeypatch.setattr(sim_cmd, name, entered)
    monkeypatch.setenv("KLT_SIM_BACKEND", "batch-service")

    code = main(["sim", *mode, str(write_request(tmp_path)), "--estimate-only"])

    assert code == 2
    assert f"cannot be combined with {mode[0]}" in capsys.readouterr().err
    assert worker.calls == []


def test_cancel_records_the_cancel_and_claims_no_termination(
    worker, tmp_path, monkeypatch, capsys
):
    body = fixture("request-create-sim")
    worker.create(body)
    worker.requests[body["job_id"]].document["admission"] = 7

    code = main(
        ["sim", "--cancel", body["job_id"], "--backend", "batch-service"]
        + ["--format", "json"]
    )

    out = json.loads(capsys.readouterr().out)
    jsonschema.validate(fixture("cancel-recorded"), schema("cancel"))
    assert code == 0
    assert out["cancel"] == "recorded" and out["job_id"] == body["job_id"]
    assert [(verb, path) for verb, path, _ in worker.calls] == [
        (verb, f"/v1/requests/{body['job_id']}") for verb in ("GET", "DELETE")
    ]
    assert worker.requests[body["job_id"]].document["cancel_requested"] is True
    # The host default selects the same route, and the text claims no kill.
    monkeypatch.setenv("KLT_SIM_BACKEND", "batch-service")
    assert main(["sim", "--cancel", body["job_id"]]) == 0
    text = capsys.readouterr().out
    assert (
        text.startswith("cancel recorded: ") and "terminated" not in text.split(";")[0]
    )
    assert len(worker.called("DELETE", body["job_id"])) == 2


def test_cancel_of_an_unknown_job_reports_the_refusal(worker, capsys):
    code = main(
        ["sim", "--cancel", "klt-sim-nope", "--backend", "batch-service"]
        + ["--format", "json"]
    )

    captured = capsys.readouterr()
    assert code == 1
    envelope = json.loads(captured.out or captured.err)
    assert envelope["error"]["code"] == "batch_service_refused"
    assert not worker.called("DELETE")


def test_wait_for_capacity_is_sent_as_the_requests_wait(worker, tmp_path):
    path = write_request(tmp_path)

    main(["sim", str(path), "--wait-for-capacity", "300", "--format", "json"])

    (body,) = worker.creates
    assert body["wait_seconds"] == 300
