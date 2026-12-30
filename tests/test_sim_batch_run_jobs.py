"""`environment.remote.run.jobs[]`: a `--resume` report lists the earlier
rounds' jobs with the records those rounds observed (issue #12137)."""

from __future__ import annotations

import json

import pytest

from helpers.subprocess_fakes import fake_completed
from klayout_tools import sim
from klayout_tools import sim_batch as sb
from klayout_tools import sim_batch_history as history
from klayout_tools import sim_batch_run_jobs as run_jobs
from test_sim_batch import (
    _batch_request,
    _capture,
    _FakeRunner,
    _install_fake_batch_transport,
    _launches,
    _sim_report,
    _status,
    _write_body,
    _write_request,
    uploaded_request_of,
)
from test_sim_batch_resume_harvest_run import _harvest_run_fixture

pytestmark = pytest.mark.usefixtures("bare_name_ngspice_resolution")

#: The per-job fields a record that was never retained reports as ``None``.
_PER_JOB = (
    "state",
    "runner_klt_version",
    "client_submitted_at",
    "client_launched_at",
    "client_status_terminal_at",
    "client_collected_at",
    "corner_ids",
    "worker_environment",
)


def _three_jobs(tmp_path, monkeypatch, **kwargs):
    """Three 1-unit shards of which the second submitted job fails."""
    return _harvest_run_fixture(
        tmp_path,
        monkeypatch,
        fail_second_shard=True,
        supplies=(1.6, 1.8, 2.0),
        hosts=3,
        **kwargs,
    )


def _by_id(entries):
    listed = {entry["job_id"]: entry for entry in entries}
    assert len(listed) == len(entries), "a job is listed twice"
    return listed


def _jobs(report):
    return _by_id(report["environment"]["remote"]["run"]["jobs"])


def _assert_carries(job, entry):
    """``job`` gives every field of the ``fleet[]`` entry, with its value."""
    assert {key: job.get(key) for key in entry} == entry
    assert job["record_status"] == "observed"


def test_resume_report_lists_every_contributing_job_once(tmp_path, monkeypatch):
    runner, run, _, _ = _three_jobs(tmp_path, monkeypatch)
    first = run(resume=True)
    earlier = _by_id(first["environment"]["remote"]["fleet"])
    assert len(earlier) == 3

    second = run(resume=True)

    (new,) = second["environment"]["remote"]["fleet"]  # this invocation's, as before
    jobs = _jobs(second)
    assert jobs.keys() == earlier.keys() | {new["job_id"]}
    contributed = {job for job, row in jobs.items() if row["contributed_units"]}
    assert contributed == {corner["job_id"] for corner in second["corners"]}
    assert len(contributed) == 3 and new["job_id"] in contributed
    # The failed shard launched, so it is listed, as having contributed none.
    (failed,) = jobs.keys() - contributed
    assert jobs[failed]["contributed_units"] == 0 and jobs[failed]["state"] == "failed"
    assert second["environment"]["remote"]["run"]["unattributed_units"] == 0
    for job_id, entry in {**earlier, new["job_id"]: new}.items():
        _assert_carries(jobs[job_id], entry)
        assert set(_PER_JOB) - {"corner_ids", "client_collected_at"} <= entry.keys()

    launched = len(_launches(runner))
    third = run(resume=True)  # re-reports batch-complete.json
    assert len(_launches(runner)) == launched
    assert third["environment"]["remote"]["run"]["jobs"] == list(jobs.values())


def test_a_resume_harvest_keeps_what_the_first_round_observed(tmp_path, monkeypatch):
    """Without a checkpoint the resume collects the earlier jobs again. A
    re-attach never sees their submit time; the job list still has it."""
    _, run, _, _ = _three_jobs(tmp_path, monkeypatch)
    first = run()
    assert "jobs" not in first["environment"]["remote"]["run"]  # not a resume
    earlier = _by_id(first["environment"]["remote"]["fleet"])

    second = run(resume=True)

    harvested = [e for e in second["environment"]["remote"]["fleet"] if e["resumed"]]
    assert len(harvested) == 2
    jobs = _jobs(second)
    for entry in harvested:
        assert entry["client_submitted_at"] is None
        assert earlier[entry["job_id"]]["client_submitted_at"]
        _assert_carries(jobs[entry["job_id"]], earlier[entry["job_id"]])


@pytest.mark.parametrize("artifacts_from", ["no-records", "no-history"])
def test_an_unretained_record_is_marked_unknown(tmp_path, monkeypatch, artifacts_from):
    """An artifact directory written before records were retained."""
    _, run, _, artifacts = _three_jobs(tmp_path, monkeypatch)
    first = run(resume=True)
    earlier = _by_id(first["environment"]["remote"]["fleet"])
    journal = artifacts / "batch-run-history.json"
    if artifacts_from == "no-history":
        journal.unlink()
    else:
        document = json.loads(journal.read_text())
        for row in document["jobs"]:
            del row["record"]
        journal.write_text(json.dumps(document))

    second = run(resume=True)

    jobs = _jobs(second)
    (new,) = second["environment"]["remote"]["fleet"]
    assert jobs.keys() == earlier.keys() | {new["job_id"]}
    _assert_carries(jobs[new["job_id"]], new)
    for job_id in earlier:
        job = jobs[job_id]
        assert job["record_status"] == "unknown"
        assert [job[key] for key in _PER_JOB] == [None] * len(_PER_JOB)
        assert job["runner_compatibility"] == "unknown"
        assert "models_lib_comparison" not in job  # nothing was compared
        assert job["launched_at"]  # the map and receipts recorded it
    assert sorted(job["contributed_units"] for job in jobs.values()) == [0, 1, 1, 1]
    # A re-report invents nothing either.
    assert run(resume=True)["environment"]["remote"]["run"]["jobs"] == list(
        jobs.values()
    )


def test_a_resume_restoring_every_unit_lists_the_jobs(tmp_path, monkeypatch):
    """The second round collects the last unit into the checkpoint and stops
    before reporting, so the third restores every unit and harvests nothing."""
    _, run, submitted, artifacts = _three_jobs(tmp_path, monkeypatch)
    first = run(resume=True)
    earlier = _by_id(first["environment"]["remote"]["fleet"])
    (failed,) = [job for job, e in earlier.items() if e["state"] == "failed"]
    inner = sb._run_subprocess

    def _finished(argv, timeout_s):
        joined = " ".join(argv)
        if joined.endswith("status.json -") and failed in joined:
            return fake_completed(_status("done"))
        return inner(argv, timeout_s)

    def _stop(*args, **kwargs):
        raise KeyboardInterrupt

    monkeypatch.setattr(sb, "_run_subprocess", _finished)
    with monkeypatch.context() as stopped:
        stopped.setattr(history, "finish", _stop)
        with pytest.raises(KeyboardInterrupt):
            run(resume=True)
    submitted.clear()

    third = run(resume=True)

    assert submitted == [] and "fleet" not in third["environment"]["remote"]
    jobs = _jobs(third)
    assert jobs.keys() == earlier.keys()
    assert [job["contributed_units"] for job in jobs.values()] == [1, 1, 1]
    for job_id in earlier.keys() - {failed}:
        _assert_carries(jobs[job_id], earlier[job_id])


def _one_job_at_a_time(tmp_path, monkeypatch, *, skip_in_first_job):
    """An unsharded run of four units. With ``skip_in_first_job`` the first
    job's worker runs out of budget before its last unit."""
    runner = _FakeRunner()
    runner.default = fake_completed(_status("done"))
    _install_fake_batch_transport(monkeypatch, runner=runner)
    inner = sb._run_subprocess
    supplies = (1.6, 1.8, 2.0, 2.2)
    uploads: list[str] = []

    def _worker(argv, timeout_s):
        captured = uploaded_request_of(argv)
        if captured is not None:
            document, job_id = captured
            ids = [f"default/{vdd:.3f}V/27C" for vdd in supplies]
            if "_explicit_points" in document:
                wire = document["_explicit_points"]
                ids = [p.corner_id for p in sim._corner_points_from_wire(wire)]
            report = json.loads(_sim_report(ids))
            if skip_in_first_job and not uploads:
                report["corners"][-1].update(
                    status="error",
                    diagnostics=[
                        dict(code="budget_exceeded", severity="error", message="skip")
                    ],
                )
            uploads.append(job_id)
            runner.outputs_by_job[job_id] = {
                "report.json": json.dumps(report),
                "worker_environment.json": _capture(cpu_model=job_id),
            }
        return inner(argv, timeout_s)

    monkeypatch.setattr(sb, "_run_subprocess", _worker)
    _write_body(tmp_path)
    corners = {"supply_v": {"vdd": list(supplies)}, "temperature_c": [27]}
    path = _write_request(tmp_path, _batch_request(tmp_path, corners=corners))
    artifacts = tmp_path / "artifacts"

    def run(**kwargs):
        return sim.run_sim(str(path), artifacts_dir=str(artifacts), **kwargs)

    return run, artifacts


@pytest.mark.parametrize("retained", [True, False], ids=["retained", "older"])
def test_resumed_single_job_run_lists_both_jobs(tmp_path, monkeypatch, retained):
    run, artifacts = _one_job_at_a_time(tmp_path, monkeypatch, skip_in_first_job=True)
    first = run(resume=True)
    block = first["environment"]["remote"]
    assert "run" not in block  # one ordinary job reports as it did
    journal = artifacts / "batch-run-history.json"
    assert journal.exists()
    if not retained:
        journal.unlink()

    second = run(resume=True)

    remote = second["environment"]["remote"]
    jobs = _jobs(second)
    assert jobs.keys() == {block["job_id"], remote["job_id"]}
    assert jobs[block["job_id"]]["contributed_units"] == 3
    assert jobs[remote["job_id"]]["contributed_units"] == 1
    assert jobs[remote["job_id"]]["record_status"] == "observed"
    if retained:
        # The unfinished-run annotations are the report's, not the job's.
        about_the_report = {"unrun_units", "resumable", "shard_map"}
        assert about_the_report <= block.keys()
        entry = {k: v for k, v in block.items() if k not in about_the_report}
        _assert_carries(jobs[block["job_id"]], entry)
        assert remote["run"]["rounds"] == 2
    else:
        assert jobs[block["job_id"]]["record_status"] == "unknown"
        assert remote["run"]["history_coverage"] == "partial"
    third = run(resume=True)
    assert third["environment"]["remote"]["run"]["jobs"] == list(jobs.values())


def test_a_fresh_run_discards_the_earlier_history(tmp_path, monkeypatch):
    run, artifacts = _one_job_at_a_time(tmp_path, monkeypatch, skip_in_first_job=True)
    run(resume=True)
    assert (artifacts / "batch-run-history.json").exists()

    fresh = run()

    assert "run" not in fresh["environment"]["remote"]
    assert not (artifacts / "batch-run-history.json").exists()


def test_a_resume_with_nothing_earlier_adds_nothing(tmp_path, monkeypatch):
    run, artifacts = _one_job_at_a_time(tmp_path, monkeypatch, skip_in_first_job=False)
    report = run(resume=True)
    assert "run" not in report["environment"]["remote"]
    assert not (artifacts / "batch-run-history.json").exists()


def test_history_of_another_request_is_not_listed(tmp_path):
    root = str(tmp_path)
    launched = {"job_id": "other", "client_launched_at": "2026-01-01T00:00:00Z"}
    lost = [{"diagnostics": [{"code": "lost_shard"}]}]
    state = history.begin(root, "fp", {"analysis": 1}, 2, True, False, None)
    history.finish(state, {"fleet": [launched]}, lost, 1)

    resumed = history.begin(root, "fp", {"analysis": 2}, 2, True, False, None)

    assert history.finish(resumed, None, lost, 1)["run"]["jobs"] == []


def test_a_later_observation_completes_a_record_without_erasing_it():
    row: dict = {"job_id": "a"}
    polled = {
        "job_id": "a",
        "state": "running",
        "client_submitted_at": "s1",
        "client_launched_at": "l1",
        "client_status_terminal_at": None,
        "run": {"jobs": []},
    }
    run_jobs.retain(row, polled)
    assert "run" not in row["record"]
    attached = {
        "job_id": "a",
        "state": "done",
        "client_submitted_at": None,
        "client_launched_at": None,
        "client_status_terminal_at": "t2",
        "client_collected_at": None,
    }
    run_jobs.retain(row, attached)
    assert row["record"]["state"] == "done"
    assert row["record"]["client_submitted_at"] == "s1"
    assert row["record"]["client_launched_at"] == "l1"
    run_jobs.retain(row, {**attached, "client_status_terminal_at": "t3"})
    assert row["record"]["client_status_terminal_at"] == "t2"
    run_jobs.retain(row, {**attached, "client_collected_at": "c4"})
    collected = dict(row["record"])
    # The round that collected the outputs is the record.
    run_jobs.retain(row, {**attached, "client_collected_at": "c5", "resumed": True})
    assert row["record"] == collected and collected["client_collected_at"] == "c4"


def test_job_list_needs_launch_evidence_and_admits_what_it_cannot_say():
    rows = {
        "submitted-only": {"job_id": "submitted-only"},
        "idle": {"job_id": "idle", "launched": True},
        "named": {"job_id": "named", "launched": True},
    }
    ran = {"job_id": "named", "diagnostics": []}
    old = {"job_id": "older-checkpoint", "diagnostics": []}
    jobs, unattributed = run_jobs.listing(rows, [ran, old])
    assert unattributed == 0
    assert [(j["job_id"], j["contributed_units"]) for j in jobs] == [
        ("idle", 0),
        ("named", 1),
        ("older-checkpoint", 1),
    ]
    jobs, unattributed = run_jobs.listing(rows, [ran, {"diagnostics": []}])
    assert unattributed == 1
    assert [j["contributed_units"] for j in jobs] == [None, 1]
