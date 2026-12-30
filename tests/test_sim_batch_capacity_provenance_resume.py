"""``environment.remote.capacity_wait`` on ``--resume`` (issue #9729): a launch
this client made is reported, a job it only collected is not.

Split from ``test_sim_batch_capacity_provenance`` (file-size ceiling); its
clock helper and report shape are imported from there.
"""

from __future__ import annotations

from helpers.subprocess_fakes import fake_completed, uploaded_request_of
from klayout_tools import sim_batch as sb
from test_sim_batch import (
    FAKE_BUCKET,
    _FakeClock,
    _provision_script,
    _shard_resume_fixture,
    _status,
    _unlaunch,
)
from test_sim_batch_capacity_provenance import _on_clock, _wait
from test_sim_batch_capacity_retry import _NO_CAPACITY


def _fleet_request(tmp_path, **batch) -> dict:
    return {
        "netlist": "body.spice",
        "batch": {
            "bucket": FAKE_BUCKET,
            "provision_script_path": str(_provision_script(tmp_path)),
            "poll_interval_s": 0.0,
            **batch,
        },
    }


def test_resume_reports_the_launch_it_made_and_omits_the_job_it_only_collected(
    tmp_path, monkeypatch
):
    runner, fleet, manifest_path = _shard_resume_fixture(tmp_path, monkeypatch)
    clock = _FakeClock()
    _on_clock(monkeypatch, clock)
    monkeypatch.setattr(sb, "_abortable_sleep", lambda abort: clock.sleep)
    request = _fleet_request(tmp_path, capacity_wait_s=600)

    _, _, first = fleet(request=request)
    assert [entry["capacity_wait"] for entry in first["fleet"]] == [
        _wait(requested_s=600.0, source="request")
    ] * 2

    # Shard 1 was submitted but never launched; resume launches it.
    job_id = _unlaunch(manifest_path, 1, "submitted")
    runner.queue(
        f"{job_id}/status.json", fake_completed(returncode=1, stderr="NoSuchKey")
    )
    _, _, environment = fleet(request=request, resume=True)

    assert "capacity_wait" not in environment["fleet"][0]  # collected only
    assert environment["fleet"][1]["capacity_wait"] == _wait(
        requested_s=600.0, source="request"
    )
    assert environment["fleet"][1]["client_launched_at"]


def test_a_collection_only_resume_omits_the_field_for_every_job(tmp_path, monkeypatch):
    runner, fleet, _manifest_path = _shard_resume_fixture(tmp_path, monkeypatch)
    _on_clock(monkeypatch, _FakeClock())
    request = _fleet_request(tmp_path, capacity_wait_s=600)
    fleet(request=request)

    _, _, environment = fleet(request=request, resume=True)

    assert [entry["resumed"] for entry in environment["fleet"]] == [True, True]
    assert all("capacity_wait" not in entry for entry in environment["fleet"])


def test_a_shard_resubmitted_under_a_spent_deadline_reports_the_configured_budget(
    tmp_path, monkeypatch
):
    # Uncapped two-shard resume, batch.capacity_wait_s = 600. Shard 1's old job
    # polls ``running`` four times (each read costs 100 s of clock) and then
    # fails, so the shard is submitted afresh with only the tail of the
    # run-wide deadline left, and that launch is refused once. The report
    # shows the configured 600 s and what the launch waited.
    runner, fleet, manifest_path = _shard_resume_fixture(tmp_path, monkeypatch)
    clock = _FakeClock()
    _on_clock(monkeypatch, clock)
    monkeypatch.setattr(sb, "_abortable_sleep", lambda abort: clock.sleep)
    request = _fleet_request(tmp_path, capacity_wait_s=600)
    fleet(request=request)
    old_job = _unlaunch(manifest_path, 1, "launched")
    del runner.outputs_by_job[old_job]  # gone with the failed instance
    for _ in range(4):
        runner.queue(f"{old_job}/status.json", fake_completed(_status("running")))
    runner.queue(
        f"{old_job}/status.json",
        fake_completed(_status("failed", exit_code="1", detail="job command exited 1")),
    )
    inner = sb._run_subprocess
    index_of: dict[str, int] = {}
    refused: set[str] = set()

    def _run(argv, timeout_s):
        captured = uploaded_request_of(argv)
        if captured is not None:
            document, job_id = captured
            first = document["_explicit_points"][0]["temperature_c"]
            index_of[job_id] = int(first) // 2  # 4 units over 2 hosts
        if f"{old_job}/status.json" in " ".join(argv):
            clock.now += 100.0
        if "launch" in argv:
            job_id = argv[argv.index("--job") + 1]
            if index_of.get(job_id) == 1 and job_id not in refused:
                refused.add(job_id)
                runner.calls.append(list(argv))
                return fake_completed(returncode=1, stderr=_NO_CAPACITY)
        return inner(argv, timeout_s)

    budgets: dict[str, float] = {}
    real_launch = sb.launch_job

    def _launch(config, job_id, **kwargs):
        budgets[job_id] = kwargs["deadline"] - clock.now
        assert config.capacity_wait_s == 600.0
        return real_launch(config, job_id, **kwargs)

    monkeypatch.setattr(sb, "_run_subprocess", _run)
    monkeypatch.setattr(sb, "launch_job", _launch)

    _, _, environment = fleet(request=request, resume=True)

    (budget,) = budgets.values()
    assert 0.0 < budget < 600.0  # the shared deadline had eaten into it
    assert environment["fleet"][1]["resumed"] is False
    assert environment["fleet"][1]["capacity_wait"] == _wait(
        requested_s=600.0,
        source="request",
        waited_s=min(30.0, budget),
        attempts=1,
    )
    assert "capacity_wait" not in environment["fleet"][0]
