"""``--reuse-matching``: recovery state, unusable results, late evidence, the
polling budget and source-job provenance (issue #12157)."""

# ruff: noqa: F811 (fixtures from the lookup suite)
from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path

import pytest

from helpers.subprocess_fakes import fake_completed
from klayout_tools import sim, sim_batch, sim_batch_transport, sim_step_tline
from test_sim_batch_find_completed import (
    _edit,
    _points,
    _request,
    _submit,
    finished,  # noqa: F401 -- fixture
    store,  # noqa: F401
)
from test_sim_batch_fleet_status import inventory
from test_sim_batch_matching import _finish_new_jobs, _ids, _run


def _set_report(store, job, change):
    key = f"jobs/{job}/outputs/report.json"
    worker = json.loads(store.objects[key])
    change(worker["corners"][0])
    store.objects[key] = json.dumps(worker)


@pytest.mark.parametrize("hosts", [1, 2])
def test_resume_replays_the_reused_verdict(tmp_path, store, monkeypatch, hosts):
    path = _request(tmp_path / "req")
    _finish_new_jobs(store, monkeypatch)
    outdir = tmp_path / "out"
    first = sim.run_sim(path, artifacts_dir=str(outdir), hosts=hosts)
    for _, old in _ids(first):
        store.objects.pop(f"jobs/{old}/outputs/report.json", None)
    (job,) = _submit(path, tmp_path / "other")
    _set_report(store, job, lambda row: row.update(status="fail"))

    reused = _run(path, outdir)
    store.calls.clear()
    resumed = sim.run_sim(path, resume=True, artifacts_dir=str(outdir))

    assert reused["status"] == resumed["status"] == "fail"
    assert _ids(resumed) == [(p.corner_id, job) for p in _points()]
    assert store.writes() == []


@pytest.mark.parametrize("hosts", [1, 2])
def test_another_requests_live_jobs_stay_recoverable(tmp_path, store, finished, hosts):
    path, _ = finished
    other = _request(tmp_path / "q", corners={"temperature_c": [10, 20]})
    outdir = tmp_path / "out"
    _submit(other, outdir, hosts=hosts)
    before = {p.name: p.read_bytes() for p in outdir.glob("batch-[rs]*.json")}

    _run(path, outdir)

    assert before
    assert {p.name: p.read_bytes() for p in outdir.glob("batch-[rs]*.json")} == before
    assert not (outdir / "batch-complete.json").exists()


@pytest.mark.parametrize(
    "change",
    [
        lambda row: row.update(status="incomplete"),
        lambda row: row.pop("status"),
        lambda row: row.pop("diagnostics"),
        lambda row: row.update(measurements=[{"name": "v", "status": "incomplete"}]),
        lambda row: row.update(measurements=["v"]),
    ],
)
def test_ungradable_row_is_a_collection_failure(tmp_path, store, finished, change):
    path, job = finished
    _set_report(store, job, change)

    with pytest.raises(sim.SimError, match=_points()[0].corner_id) as exc:
        _run(path, tmp_path / "new")

    assert exc.value.code == "batch_report_invalid"
    assert exc.value.details["job_id"] == job
    assert exc.value.details["units"] == [p.corner_id for p in _points()]
    assert store.writes() == []


def test_gradable_measurement_rows_are_collected(tmp_path, store, finished):
    path, job = finished
    rows = [
        {"name": "v", "value": 1.0, "status": "pass", "margin": None},
        {"name": "w", "status": "absent"},
    ]
    _set_report(store, job, lambda row: row.update(measurements=rows))

    report = _run(path, tmp_path / "new")

    assert report["corners"][0]["measurements"] == rows


def test_pending_job_that_finishes_before_inventory_is_collected(
    tmp_path, store, monkeypatch
):
    path = _request(tmp_path / "req")
    (job,) = _submit(path, tmp_path / "first")
    store.calls.clear()

    def run(argv, timeout):
        if "status" in argv:
            store.finish(job, _points())
            return fake_completed(json.dumps(inventory()))
        return store(argv, timeout)

    monkeypatch.setattr(sim_batch, "_run_subprocess", run)
    report = _run(path, tmp_path / "new")

    assert _ids(report) == [(p.corner_id, job) for p in _points()]
    assert store.writes() == []


@pytest.mark.parametrize("status", [{"state": ["running"]}, {"state": "wat"}, {}])
def test_unrecognised_state_stops_before_submission(tmp_path, store, status):
    path = _request(tmp_path / "req")
    (job,) = _submit(path, tmp_path / "first")
    store.objects[f"jobs/{job}/status.json"] = json.dumps(status)
    store.calls.clear()

    with pytest.raises(sim.SimError, match="unreadable state"):
        _run(path, tmp_path / "new")

    assert store.writes() == []


@pytest.mark.parametrize("failure", ["slow", "credentials"])
def test_status_reads_and_retries_share_the_poll_budget(
    store, finished, monkeypatch, failure
):
    path, job = finished
    config = sim_batch.resolve_batch_config(
        json.loads(Path(path).read_text()),
        corner_count=4,
        timeout_s=10.0,
        check_budget_ceiling=False,
        check_runner=False,
    )
    config = replace(config, reuse_matching=True, poll_timeout_s=0.05)
    clock, budgets, backoffs = [0.0], [], []
    monkeypatch.setattr(sim_batch_transport, "sleep", backoffs.append)

    def run(argv, timeout):
        budgets.append(timeout)
        if failure == "credentials":
            clock[0] += 0.01
            return fake_completed(
                returncode=255,
                stderr="IMDS request timed out",
            )
        if "cp" in argv:
            clock[0] += 0.2
        return store(argv, timeout)

    def advance(seconds):
        clock[0] += seconds

    with pytest.raises(sim_batch.BatchPollTimeout, match=job):
        sim_batch.poll_status(
            config,
            job,
            runner=run,
            sleep=advance,
            monotonic=lambda: clock[0],
            progress=False,
        )

    assert budgets and max(budgets) <= 0.05
    assert backoffs == []


@pytest.mark.parametrize("stored", [True, False])
def test_provenance_is_the_source_jobs_not_the_callers(tmp_path, store, stored):
    path = _request(tmp_path / "req")
    (job,) = _submit(path, tmp_path / "first", max_workers=1)
    store.finish(job, _points())
    if not stored:
        del store.objects[f"jobs/{job}/inputs/request.json"]
    script = json.loads(Path(path).read_text())["batch"]["provision_script_path"]
    Path(script).with_name("batch-fleet.env").write_text(
        "BATCH_MAX_JOB_SECONDS=3600\nBATCH_SIMLONG_MAX_JOB_SECONDS=7200\n"
    )
    _edit(path, batch__image_profile="simlong")

    remote = _run(path, tmp_path / "new", max_workers=3)["environment"]["remote"]

    assert remote["image_profile"] == "sim"
    assert remote["requested_max_workers"] == (1 if stored else None)


def test_launch_only_check_waits_for_a_miss(tmp_path, store, finished, monkeypatch):
    path, job = finished

    def refuse(*args, **kwargs):
        raise sim.SimError("repeated tran", code="tline_repeated_tran")

    monkeypatch.setattr(sim_step_tline, "validate_netlist", refuse)

    assert _ids(_run(path, tmp_path / "hit"))[0][1] == job

    del store.objects[f"jobs/{job}/outputs/report.json"]
    store.calls.clear()
    with pytest.raises(sim.SimError, match="repeated tran"):
        _run(path, tmp_path / "miss")
    assert store.writes() == []
