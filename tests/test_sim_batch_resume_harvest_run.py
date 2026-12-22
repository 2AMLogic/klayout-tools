"""`--resume`'s harvest of a retained batch shard map, end to end through
`run_sim` (issue #5775): a partial sharded run leaves its shard map behind,
and the `--resume` rerun reuses the collected shard's units, submits only the
outstanding ones, and merges the full matrix back in order. Split out of
test_sim_batch_resume_harvest.py (which covers `harvest_resume_shards`
itself) to keep both modules under the per-file size ratchet."""

from __future__ import annotations

import json
from datetime import datetime

import pytest

from helpers.subprocess_fakes import _stub_subprocess_run, fake_completed
from klayout_tools import sim
from klayout_tools import sim_batch as sb
from test_sim_batch import (
    _batch_request,
    _capture,
    _Clock,
    _FakeRunner,
    _install_fake_batch_transport,
    _launches,
    _sim_report,
    _status,
    _write_body,
    _write_request,
    uploaded_request_of,
)

pytestmark = pytest.mark.usefixtures("bare_name_ngspice_resolution")

_CAPACITY_WAIT_S = [None, 600]
_PROVENANCE = {
    "request": {"resolved": "batch", "source": "request", "requested": "batch"},
    "env": {"resolved": "batch", "source": "env", "requested": "batch"},
}
_LOG = "  Measurements for Transient Analysis\n\nv                 =  1.00000e+00\n"


def _must_not_dispatch(backend: str):
    def guard(*args, **kwargs):
        raise AssertionError(f"the {backend} backend must not be reached")

    return guard


def _harvest_run_fixture(
    tmp_path,
    monkeypatch,
    *,
    fail_second_shard,
    max_launch_attempts=None,
    host_default=False,
    supplies=(1.6, 1.8, 2.0, 2.2),
    hosts=2,
):
    """A run_sim-level sharded batch run over `len(supplies)` units / `hosts`
    shards against the fake S3 transport, sharing one artifacts dir. The
    second shard's job reports terminally failed when `fail_second_shard`
    (exit code 1), so the first run ends partial: the other shards are
    collected and that shard's units are unrun.

    `host_default` (issue #8915) leaves the request with no `backend` field,
    so only `$KLT_SIM_BACKEND=batch` selects the backend on both runs, and
    swaps the `local` backend for a guard, so no corner runs on this host.
    `run(outdir=...)` sends one run to another output directory."""
    runner = _FakeRunner()
    runner.default = fake_completed(_status("done"))
    _install_fake_batch_transport(monkeypatch, runner=runner)
    submitted: list[list[str]] = []
    shard_count = {"n": 0}
    failed_jobs: set[str] = set()
    inner = sb._run_subprocess

    def _shard_status(argv, timeout_s):
        joined = " ".join(argv)
        if joined.endswith("status.json -") and any(
            job in joined for job in failed_jobs
        ):
            return fake_completed(_status("failed", exit_code="1"))
        return inner(argv, timeout_s)

    def _register_shard_report(argv, timeout_s):
        if "launch" in argv and "--apply" not in argv:
            return fake_completed(f"launch attempts: 0 of {max_launch_attempts}")
        captured = uploaded_request_of(argv)
        if captured is not None:
            document, job_id = captured
            ids = [
                point.corner_id
                for point in sim._corner_points_from_wire(document["_explicit_points"])
            ]
            runner.outputs_by_job[job_id] = {
                "report.json": _sim_report(corner_ids=tuple(ids)),
                "worker_environment.json": _capture(cpu_model=job_id),
            }
            submitted.append(ids)
            shard_count["n"] += 1
            if fail_second_shard and shard_count["n"] == 2:
                failed_jobs.add(job_id)
        return _shard_status(argv, timeout_s)

    monkeypatch.setattr(sb, "_run_subprocess", _register_shard_report)
    _write_body(tmp_path)
    request = _batch_request(
        tmp_path,
        corners={"supply_v": {"vdd": list(supplies)}, "temperature_c": [27]},
    )
    if max_launch_attempts is not None:
        request["batch"]["max_launch_attempts"] = max_launch_attempts
    if host_default:
        del request["backend"]
        monkeypatch.setenv(sim.BACKEND_ENV, "batch")
        monkeypatch.setitem(sim._BACKENDS, "local", _must_not_dispatch("local"))
    path = _write_request(tmp_path, request)
    artifacts = tmp_path / "artifacts"

    def run(outdir=None, **kwargs):
        return sim.run_sim(
            str(path), artifacts_dir=str(outdir or artifacts), hosts=hosts, **kwargs
        )

    return runner, run, submitted, artifacts


@pytest.mark.parametrize("capacity_wait_s", _CAPACITY_WAIT_S, ids=["plain", "capacity"])
@pytest.mark.parametrize("host_default", [False, True], ids=["request", "env"])
def test_run_sim_resume_harvests_a_retained_shard_map(
    tmp_path, monkeypatch, capsys, host_default, capacity_wait_s
):
    """Issue #5775 end to end: a partial sharded run without `--resume`
    writes no checkpoint, so the `--resume` rerun must harvest the retained
    shard map -- reusing the collected shard's units, submitting only the
    outstanding ones, and merging the full matrix back in order.

    With `host_default` only `$KLT_SIM_BACKEND` names the backend on both
    runs (issue #8915): the retained map keeps the resume on `batch`, with
    or without `--wait-for-capacity`, instead of stepping back to `local`."""
    runner, run, submitted, artifacts = _harvest_run_fixture(
        tmp_path,
        monkeypatch,
        fail_second_shard=True,
        max_launch_attempts=2,
        host_default=host_default,
    )
    source = "env" if host_default else "request"
    first = run(capacity_wait_s=capacity_wait_s)
    ids = [c["corner_id"] for c in first["corners"]]
    lost_ids = sorted(c["corner_id"] for c in first["corners"] if c["status"] != "pass")
    assert first["status"] == "error"
    assert len(lost_ids) == 2
    manifest_path = artifacts / sb.BATCH_SHARDS_FILENAME
    assert manifest_path.exists()
    assert not (artifacts / "checkpoint.json").exists()
    assert first["environment"]["remote"]["resumable"] is True
    first_jobs = [
        entry["job_id"] for entry in json.loads(manifest_path.read_text())["shards"]
    ]
    harvested_job = next(
        entry["job_id"]
        for entry in json.loads(manifest_path.read_text())["shards"]
        if entry["state"] == "collected"
    )
    submitted.clear()
    launches_before = len(_launches(runner))

    second = run(resume=True, capacity_wait_s=capacity_wait_s)

    assert first["environment"]["backend"] == _PROVENANCE[source]
    assert second["environment"]["backend"] == _PROVENANCE[source]
    # Only the two outstanding (unrun) units were submitted, as one 1-unit
    # shard each under hosts=2; the collected shard's job was never
    # re-submitted or re-launched.
    assert sorted(map(tuple, submitted)) == [(unit,) for unit in lost_ids]
    new_launches = _launches(runner)[launches_before:]
    assert all(job not in " ".join(argv) for job in first_jobs for argv in new_launches)
    assert [c["corner_id"] for c in second["corners"]] == ids
    assert all(c["status"] == "pass" for c in second["corners"])
    assert second["environment"]["resume"]["resumed_corners"] == 2
    assert second["environment"]["models_lib_sha256_scope"] == "client"
    fleet = second["environment"]["remote"]["fleet"]
    # The fake serves a legacy uncapped contract for the recovered job.
    assert "max_launch_attempts" not in fleet[0]
    assert [entry["max_launch_attempts"] for entry in fleet[1:]] == [2, 2]
    assert "max_launch_attempts" not in second["environment"]["remote"]
    summary = second["environment"]["remote"]["run"]
    assert summary["declared_hosts"] == 2
    assert summary["rounds"] == 2
    assert summary["observed_launched_jobs"] == 4
    assert summary["first_launch"] <= summary["last_terminal"]
    assert summary["completed_units"] == summary["total_units"] == 4
    assert summary["complete"] is True
    assert first["environment"]["remote"]["run"]["completed_units"] == 2
    assert first["environment"]["remote"]["run"]["complete"] is False
    assert len(fleet) == 3  # harvested shard plus the two replacement shards
    assert fleet[0]["job_id"] == harvested_job
    assert set(first_jobs) & {entry["job_id"] for entry in fleet} == {harvested_job}
    assert [entry["resumed"] for entry in fleet] == [True, False, False]
    assert len({entry["job_id"] for entry in fleet}) == 3
    assert all("instance_id" not in entry for entry in fleet)
    assert fleet[0]["worker_environment"]["cpu_model"] == harvested_job
    assert all(entry["worker_environment"]["capture"] == "ok" for entry in fleet)
    assert fleet[0]["client_submitted_at"] is None
    assert all(entry["client_collected_at"] for entry in fleet)
    assert "harvested 2 already-completed unit(s) from 1 shard(s)" in (
        capsys.readouterr().err
    )
    # The completed sweep leaves nothing to resume from.
    assert not manifest_path.exists()
    assert not (artifacts / "checkpoint.json").exists()


@pytest.mark.parametrize("capacity_wait_s", _CAPACITY_WAIT_S, ids=["plain", "capacity"])
@pytest.mark.parametrize("host_default", [False, True], ids=["request", "env"])
def test_run_sim_resume_with_every_shard_done_dispatches_nothing(
    tmp_path, monkeypatch, capsys, host_default, capacity_wait_s
):
    """The all-done edge of the harvest (issue #5775): the first run ended
    partial with the map retained, and by the time `--resume` runs every
    recorded job is terminal -- so the harvest covers the whole matrix, the
    dispatch set is empty, and the rerun is equivalent to a plain attach.

    Under the host default alone (issue #8915) an empty dispatch set is the
    single-unit case too, and the fully harvested map still launches nothing."""
    runner, run, submitted, artifacts = _harvest_run_fixture(
        tmp_path,
        monkeypatch,
        fail_second_shard=True,
        max_launch_attempts=2,
        host_default=host_default,
    )
    source = "env" if host_default else "request"
    first = run(capacity_wait_s=capacity_wait_s)
    ids = [c["corner_id"] for c in first["corners"]]
    lost_ids = {c["corner_id"] for c in first["corners"] if c["status"] != "pass"}
    assert len(lost_ids) == 2
    manifest_path = artifacts / sb.BATCH_SHARDS_FILENAME
    shards = json.loads(manifest_path.read_text())["shards"]
    for shard in shards:
        runner.queue(
            f"/{shard['job_id']}/job.json -",
            fake_completed(json.dumps({"cmd": "true", "max_launch_attempts": 2})),
        )
    failed_job = next(
        entry["job_id"] for entry in shards if entry["state"] != "collected"
    )
    # The interrupted shard's job later finished on the fleet (the fleet has
    # no cancel): its status now reads done, persistently.
    inner = sb._run_subprocess

    def _finished(argv, timeout_s):
        joined = " ".join(argv)
        if joined.endswith("status.json -") and failed_job in joined:
            return fake_completed(_status("done"))
        return inner(argv, timeout_s)

    monkeypatch.setattr(sb, "_run_subprocess", _finished)
    submitted.clear()
    launches_before = len(_launches(runner))

    second = run(resume=True, capacity_wait_s=capacity_wait_s)

    assert second["environment"]["backend"] == _PROVENANCE[source]
    summary = second["environment"]["remote"]["run"]
    assert summary["rounds"] == 2 and summary["observed_launched_jobs"] == 2
    assert summary["complete"] and summary["completed_units"] == 4
    first_summary = first["environment"]["remote"]["run"]
    assert summary["first_launch"] == first_summary["first_launch"]
    # The formerly failed job reached a new terminal state on this harvest.
    assert summary["last_terminal"] > first_summary["last_terminal"]
    assert submitted == []  # nothing left to dispatch
    assert len(_launches(runner)) == launches_before
    assert [c["corner_id"] for c in second["corners"]] == ids
    assert all(c["status"] == "pass" for c in second["corners"])
    assert second["environment"]["resume"]["resumed_corners"] == 4
    assert second["environment"]["models_lib_sha256_scope"] == "client"
    fleet = second["environment"]["remote"]["fleet"]
    assert [entry["max_launch_attempts"] for entry in fleet] == [2, 2]
    assert second["environment"]["remote"]["max_launch_attempts"] == 2
    assert [entry["job_id"] for entry in fleet] == [
        entry["job_id"] for entry in first["environment"]["remote"]["fleet"]
    ]
    assert all(entry["resumed"] for entry in fleet)
    assert all(entry["client_collected_at"] for entry in fleet)
    assert all(entry["client_submitted_at"] is None for entry in fleet)
    assert all(entry["client_launched_at"] is None for entry in fleet)
    assert all("instance_id" not in entry for entry in fleet)
    assert all(entry["worker_environment"]["capture"] == "ok" for entry in fleet)
    assert all(
        entry["worker_environment"]["cpu_model"] == entry["job_id"] for entry in fleet
    )
    assert "harvested 4 already-completed unit(s) from 2 shard(s)" in (
        capsys.readouterr().err
    )
    assert not manifest_path.exists()
    assert not (artifacts / "checkpoint.json").exists()


@pytest.mark.parametrize("capacity_wait_s", _CAPACITY_WAIT_S, ids=["plain", "capacity"])
def test_env_selected_resume_keeps_a_single_outstanding_unit_on_batch(
    tmp_path, monkeypatch, capsys, capacity_wait_s
):
    """Issue #8915, the yield after the harvest: one unit does not repay a
    Spot boot for a *fresh* run, but the last unit of a batch run is still
    dispatched on `batch` -- the host default must not pull it back onto the
    submitting host once the retained map has identified the recovery path.
    Three 1-unit shards; the failed one leaves exactly one unit outstanding."""
    runner, run, submitted, artifacts = _harvest_run_fixture(
        tmp_path,
        monkeypatch,
        fail_second_shard=True,
        host_default=True,
        supplies=(1.6, 1.8, 2.0),
        hosts=3,
    )
    first = run(capacity_wait_s=capacity_wait_s)
    lost_ids = sorted(c["corner_id"] for c in first["corners"] if c["status"] != "pass")
    assert len(lost_ids) == 1
    assert (artifacts / sb.BATCH_SHARDS_FILENAME).exists()
    submitted.clear()
    launches_before = len(_launches(runner))

    second = run(resume=True, capacity_wait_s=capacity_wait_s)

    assert second["environment"]["backend"] == _PROVENANCE["env"]
    assert submitted == [lost_ids]  # one 1-unit job, submitted to the fleet
    assert len(_launches(runner)) == launches_before + 1
    assert [c["corner_id"] for c in second["corners"]] == [
        c["corner_id"] for c in first["corners"]
    ]
    assert all(c["status"] == "pass" for c in second["corners"])
    assert second["environment"]["resume"]["resumed_corners"] == 2
    assert "harvested 2 already-completed unit(s) from 2 shard(s)" in (
        capsys.readouterr().err
    )


def test_checkpoint_only_resume_stays_local_under_a_batch_host_default(
    tmp_path, monkeypatch, stub_sim_build
):
    """Issue #8915's control: only retained *batch* state selects the batch
    recovery path. An output directory that holds a local checkpoint and no
    shard map, receipt or completion record resumes on this host, where its
    checkpointed corners were computed. The setup run names `local` itself:
    with nothing to resume yet, `options.resume` alone goes to `batch`
    (issue #8949)."""
    monkeypatch.setenv(sim.BACKEND_ENV, "batch")
    monkeypatch.setitem(sim._BACKENDS, "batch", _must_not_dispatch("batch"))
    _write_body(tmp_path)
    path = _write_request(
        tmp_path,
        {
            "netlist": "body.spice",
            "corners": {"temperature_c": [-40, 27, 125]},
            "analysis": {"kind": "tran", "args": "1n 1u"},
            "measurements": [{"name": "v", "spice": ".meas tran v FIND v(out) AT=1u"}],
            "options": {"resume": True, "wall_clock_budget_s": 1},
        },
    )
    _stub_subprocess_run(monkeypatch, log_text=_LOG)
    stub_run = sim.subprocess.run
    clock = _Clock()
    monkeypatch.setattr(sim, "time", clock)

    def timed_run(cmd, **kwargs):
        result = stub_run(cmd, **kwargs)
        if "-o" in cmd:
            clock.sleep(2)  # The first corner finishes after the budget expires.
        return result

    monkeypatch.setattr(sim.subprocess, "run", timed_run)
    artifacts = tmp_path / "artifacts"
    first = sim.run_sim(str(path), artifacts_dir=str(artifacts), backend="local")
    assert [c["status"] for c in first["corners"]] == ["pass", "error", "error"]
    assert [entry.name for entry in artifacts.iterdir()] == ["checkpoint.json"]

    second = sim.run_sim(str(path), artifacts_dir=str(artifacts), budget_s=3600)

    assert second["environment"]["backend"] == {
        "resolved": "local",
        "source": "env",
        "requested": "batch",
    }
    assert second["environment"]["resume"]["resumed_corners"] == 1
    assert [c["status"] for c in second["corners"]] == ["pass", "pass", "pass"]


@pytest.mark.parametrize("legacy", ["missing", "malformed"])
def test_resume_without_history_uses_retained_evidence(tmp_path, monkeypatch, legacy):
    _, run, _, artifacts = _harvest_run_fixture(
        tmp_path, monkeypatch, fail_second_shard=True
    )
    run()
    shards = json.loads((artifacts / sb.BATCH_SHARDS_FILENAME).read_text())["shards"]
    stamps = [row["launched_at"] for row in shards]
    stamps.extend(
        json.loads(path.read_text())["launched_at"]
        for path in artifacts.glob("batch-receipt-*.json")
    )
    journal = artifacts / "batch-run-history.json"
    if legacy == "missing":
        journal.unlink()
    else:
        journal.write_text("[]")
    resumed = run(resume=True)["environment"]["remote"]["run"]
    assert resumed["history_coverage"] == "partial"
    assert resumed["observed_rounds"] == 1
    assert resumed["rounds"] is None and resumed["declared_hosts"] is None
    assert resumed["observed_launched_jobs"] == 4
    assert datetime.fromisoformat(resumed["first_launch"]) == min(
        map(datetime.fromisoformat, stamps)
    )
    assert resumed["complete"] and resumed["total_units"] == 4
    # Independent run in the same directory with the same request and old receipts.
    fresh = run()["environment"]["remote"]["run"]
    assert fresh["history_coverage"] == "from_start"
    assert fresh["rounds"] == 1 and fresh["observed_launched_jobs"] == 2


@pytest.mark.parametrize("with_params", [True, False], ids=["params", "plain"])
def test_resume_single_job_keeps_outstanding_draws(tmp_path, monkeypatch, with_params):
    runner = _FakeRunner()
    runner.default = fake_completed(_status("done"))
    _install_fake_batch_transport(monkeypatch, runner=runner)
    transport = sb._run_subprocess
    failed_jobs = set()
    uploads = []
    resuming = False

    def worker(argv, timeout_s):
        payload = uploaded_request_of(argv)
        if payload is not None:
            document, job = payload
            wire = document["_explicit_points"]
            uploads.append(wire)
            assert not {"corners", "monte_carlo", "exclude"}.intersection(document)
            points = sim._corner_points_from_wire(wire)
            if not resuming and any(p.sample_index == 29 for p in points):
                failed_jobs.add(job)
            report = json.loads(_sim_report([p.corner_id for p in points]))
            for corner, point in zip(report["corners"], points, strict=True):
                corner.update(
                    params=point.params,
                    monte_carlo={
                        "sample_index": point.sample_index,
                        "seed": point.mc_seed["rndseed"],
                    },
                    runtime_s=2.0 if resuming else 1.0,
                    measurements=[
                        dict(name="vout", value=1.0, margin=None, status="pass")
                    ],
                )
            runner.outputs_by_job[job] = {"report.json": json.dumps(report)}
        elif "cp" in argv and any(
            job + "/outputs" in " ".join(argv) for job in failed_jobs
        ):
            return fake_completed(
                "", returncode=1, stderr="NoSuchKey: lost shard outputs"
            )
        return transport(argv, timeout_s)

    monkeypatch.setattr(sb, "_run_subprocess", worker)
    deck = _write_body(tmp_path)
    deck.write_text(".param rval=1000\n" + deck.read_text())
    request = _batch_request(
        tmp_path,
        corners={"params": {"rval": [1000]}} if with_params else {},
        monte_carlo={"n": 30, "seed": 42, "vary": "process"},
        measurements=[{"name": "vout", "expr": "v(out)", "reduce": "max"}],
    )
    request["batch"].update(max_units_per_job=10, max_concurrent_jobs=1)
    path = str(_write_request(tmp_path, request))
    artifacts = str(tmp_path / "artifacts")
    first = sim.run_sim(path, artifacts_dir=artifacts)
    completed = {c["corner_id"]: c for c in first["corners"] if c["status"] == "pass"}
    lost = [c for c in first["corners"] if c["corner_id"] not in completed]
    assert len(completed) == 20 and len(lost) == 10
    assert all(any(d["code"] == "lost_shard" for d in c["diagnostics"]) for c in lost)
    assert len(uploads) == 3
    original = next(
        wire for wire in uploads if any(p["sample_index"] == 29 for p in wire)
    )

    resuming = True
    uploads.clear()
    resumed = sim.run_sim(path, artifacts_dir=artifacts, resume=True)
    assert uploads == [original]
    assert resumed["status"] == "pass"
    assert resumed["environment"]["resume"]["resumed_corners"] == 20
    assert resumed["measurements"][0]["monte_carlo"]["n"] == 30
    corners = resumed["corners"]
    assert [c["corner_id"] for c in corners] == [
        c["corner_id"] for c in first["corners"]
    ]
    assert [c["monte_carlo"]["sample_index"] for c in corners] == list(range(30))
    assert {
        c["corner_id"]: c for c in corners if c["corner_id"] in completed
    } == completed
