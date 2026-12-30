"""Capacity retries retain completed units and only withdraw the current attempt."""

import json
from functools import partial
from pathlib import Path

import pytest

from helpers.batch_memory_fakes import deck_fleet_read
from helpers.subprocess_fakes import fake_completed
from klayout_tools import sim, sim_batch_reattach, sim_set, sim_set_runtime
from klayout_tools import sim_batch as sb
from klayout_tools.cli import main
from klayout_tools.sim_batch_observer import FleetAllocations, observe_batch_jobs
from klayout_tools.sim_corners import expand_corners
from klayout_tools.sim_set_tracker import _ShardTracker
from test_sim_batch import (
    _CAPACITY_REFUSAL,
    _batch_request,
    _config,
    _FakeClock,
    _FakeRunner,
    _install_fake_batch_transport,
    _sim_report,
    _status,
    _write_body,
    _write_request,
    job_id_of,
)
from test_sim_batch_fleet_status import inventory
from test_sim_batch_init_observed import HOME, NONE
from test_sim_batch_launch_credentials import _sharded_request
from test_sim_decks import write_request, write_stub_engine
from test_sim_decks_batch_split import _install, _MultiFleet, _request, _staged_ids
from test_sim_set_stall_retry import BUDGET_S, _fast_scan, _fleet_job_store, _shards
from test_sim_set_unsupported_withdrawal import UNKNOWN_VERB


def test_attachment_rechecks_job_allocation_after_waiting_for_spawn_slot(
    tmp_path, monkeypatch
):
    shared = FleetAllocations()
    owner = _ShardTracker(inventory=shared)
    peer = _ShardTracker(inventory=shared)
    config = _config(tmp_path)
    job = "original"
    phases = []
    commands = []
    owner.on_job(job)

    def run(argv, **kwargs):
        commands.append(argv)
        if argv[-2].endswith("/status.json"):
            return fake_completed(returncode=1, stderr="NoSuchKey")
        return fake_completed()

    class Slot:
        def __enter__(self):
            if phases == ["launching"]:
                peer.on_inventory(config, {job})

        def __exit__(self, *args):
            pass

    monkeypatch.setattr(sb, "_SPAWN_SEMAPHORE", Slot())
    monkeypatch.setattr(sb.subprocess, "run", run)
    with observe_batch_jobs(owner.observer("request", owner.on_job, 1, None)):
        result = sim_batch_reattach._launch_attached_if_unlaunched(
            config,
            job,
            runner=None,
            now=lambda: "now",
            notify=phases.append,
            record=(str(tmp_path / "receipt.json"), None),
        )

    assert result == (None, None)
    assert phases == ["launching", "launched"]
    assert len(commands) == 1 and commands[0][-2].endswith(f"/{job}/status.json")


def _refused_status(argv, refused, cancelled, *, pending=False):
    if not argv[-2].endswith("/status.json"):
        return None
    job = job_id_of(argv[-2])
    if job in cancelled:
        return fake_completed(_status("cancelled"))
    if job in refused:
        if pending:
            return fake_completed(_status("pending"))
        return fake_completed(returncode=1, stderr="NoSuchKey")
    return None


@pytest.mark.parametrize("manual_cleanup", [True, False])
def test_legacy_withdrawal_only_probes_the_current_attempt(
    tmp_path, monkeypatch, manual_cleanup
):
    jobs = []
    cleaned = set()
    runner = _FakeRunner()
    runner.default = fake_completed(_status("done"))
    runner.outputs = {"report.json": _sim_report()}
    withdrawals = []

    def transport(argv, timeout):
        if argv[1] == "launch" and "--apply" in argv:
            jobs.append(argv[3])
            if len(jobs) <= 2:
                return fake_completed(returncode=75, stderr=_CAPACITY_REFUSAL)
        if argv[1] == "cancel-queued":
            withdrawals.append(argv[2])
            return fake_completed(returncode=2, stderr=UNKNOWN_VERB)
        if argv[1:3] == ["status", "--json"]:
            return fake_completed(json.dumps(inventory()))
        if (status := _refused_status(argv, jobs[:2], cleaned)) is not None:
            return status
        return runner(argv, timeout)

    _install_fake_batch_transport(monkeypatch, runner=runner)
    monkeypatch.setattr(sb, "_run_subprocess", transport)
    _write_body(tmp_path)
    path = _write_request(tmp_path, _batch_request(tmp_path))
    _fleet_job_store(tmp_path)

    def backoff(_):
        if manual_cleanup:
            cleaned.update(jobs)

    envelope = sim_set.run_sim_set(
        [str(path)],
        outdir=str(tmp_path / "out"),
        capacity_wait_s=0,
        capacity_retries=2,
        sleep=backoff,
    )
    (entry,) = envelope["requests"]
    assert len(jobs) == 3 and withdrawals == jobs[:2]
    assert entry["capacity_retries"] == 2 and entry["job_ids"] == jobs[-1:]
    assert _shards(entry) == dict(
        zip(jobs, ["pending", "pending", "done"], strict=True)
    )


def _corner_fleet(tmp_path, monkeypatch, retries, *, worker_init=None):
    runner = _FakeRunner()
    runner.default = fake_completed(_status("done"))
    submitted = {}
    jobs = []
    cancelled = []
    collected = []

    def transport(argv, timeout):
        joined = " ".join(argv)
        if "s3 cp " in joined and "/inputs" in joined and "--recursive" in joined:
            source, dest = argv[argv.index("cp") + 1 : argv.index("cp") + 3]
            job = job_id_of(dest)
            worker = json.loads((Path(source) / "request.json").read_text())
            wire = worker.get("_explicit_points")  # absent for a whole grid
            points = (
                sim._corner_points_from_wire(wire)
                if wire
                else expand_corners(worker["corners"], [])
            )
            submitted[job] = [point.corner_id for point in points]
            environment = {} if worker_init is None else {"ngspice_init": worker_init}
            if options := worker.get("options", {}).get("ngspice_options"):
                environment["ngspice_options"] = options
            runner.outputs_by_job[job] = {
                "report.json": _sim_report(submitted[job], **environment)
            }
        if argv[1] == "launch" and "--apply" in argv:
            jobs.append(argv[3])
            if 2 <= len(jobs) <= retries + 1:
                return fake_completed(returncode=75, stderr=_CAPACITY_REFUSAL)
        if argv[1:3] == ["status", "--json"]:
            return fake_completed(json.dumps(inventory()))
        if (
            status := _refused_status(argv, jobs[1 : retries + 1], cancelled)
        ) is not None:
            return status
        if "outputs/" in joined and "--recursive" in joined:
            job = job_id_of(argv[argv.index("cp") + 1])
            assert job not in collected, "completed shard was collected again"
            collected.append(job)
        if argv[1] == "cancel-queued":
            cancelled.append(argv[2])
        return runner(argv, timeout)

    _install_fake_batch_transport(monkeypatch, runner=runner)
    monkeypatch.setattr(sb, "_run_subprocess", transport)
    _write_body(tmp_path)
    path = _write_request(tmp_path, _sharded_request(tmp_path, max_concurrent_jobs=1))
    _fleet_job_store(tmp_path)
    return path, submitted, jobs, cancelled


@pytest.mark.parametrize("retries", [1, 2])
def test_split_corner_retry_preserves_the_collected_sibling(
    tmp_path, monkeypatch, capsys, retries
):
    path, submitted, jobs, cancelled = _corner_fleet(
        tmp_path, monkeypatch, retries, worker_init=NONE
    )
    envelope = sim_set.run_sim_set(
        [str(path)],
        outdir=str(tmp_path / "out"),
        capacity_wait_s=0,
        capacity_retries=retries,
        member_capacity_retries=0,
        sleep=lambda _: None,
    )
    (entry,) = envelope["requests"]
    assert entry["error"] is None and entry["capacity_retries"] == retries, entry
    assert len(jobs) == retries + 2 and cancelled == jobs[1:-1]
    assert list(submitted.values()) == [submitted[jobs[0]]] + [submitted[jobs[1]]] * (
        retries + 1
    )
    assert entry["job_ids"] == [jobs[0], jobs[-1]]
    assert _shards(entry) == dict(
        zip(jobs, ["done"] + ["cancelled"] * retries + ["done"], strict=True)
    )
    report = json.loads(Path(entry["report"]).read_text())
    assert [unit["corner_id"] for unit in report["corners"]] == [
        *submitted[jobs[0]],
        *submitted[jobs[1]],
    ]
    # The first attempt kept no checkpoint, so its own jobs are the evidence.
    assert report["environment"]["ngspice_init"]["observed"] == NONE
    assert capsys.readouterr().err.count("read no init file") == 1


@pytest.mark.parametrize(
    "worker_init, warnings", [(NONE, 2), (HOME, 0)], ids=["none", "home"]
)
def test_interrupted_set_warns_once_per_member_and_again_on_replay(
    tmp_path, monkeypatch, capsys, worker_init, warnings
):
    path, _, jobs, _ = _corner_fleet(tmp_path, monkeypatch, 0, worker_init=worker_init)
    request = json.loads(path.read_text())
    request["batch"]["interrupted_grace_s"] = 0.05
    request["options"] = {"ngspice_options": {"reltol": 0.0001}}
    path.write_text(json.dumps(request))
    sibling = path.with_name("sibling.json")
    sibling.write_text(path.read_text())
    monkeypatch.setattr(sb, "_RESUME_INTERRUPTED_GRACE_S", 0.01)
    monkeypatch.setattr(sim_set, "CAPACITY_RETRY_BACKOFF_S", 0)
    read = sb._read_status

    def read_status(config, job_id, run):
        if len(jobs) >= 2 and job_id == jobs[1]:
            return {"state": "interrupted"}
        return read(config, job_id, run)

    monkeypatch.setattr(sb, "_read_status", read_status)
    argv = [
        "sim",
        "--batch-set",
        str(path),
        str(sibling),
        "--resume",
        "--retry-interrupted",
        "1",
        "--max-in-flight",
        "1",
        "--format",
        "json",
        "-o",
        str(tmp_path / "out"),
    ]
    for retry_count in (1, 0):
        code = main(argv)
        captured = capsys.readouterr()
        first, second = json.loads(captured.out)["requests"]
        assert first.get("interrupted_retries", 0) == retry_count
        assert "interrupted_retries" not in second
        # No measurements were requested, so successful corners are not graded.
        assert code == 4 and first["status"] == second["status"] == "not_checked"
        for entry in (first, second):
            report = json.loads(Path(entry["report"]).read_text())
            assert [unit["status"] for unit in report["corners"]] == ["pass", "pass"]
            assert report["environment"]["ngspice_options"] == {"reltol": 0.0001}
        assert len(jobs) == 5
        assert captured.err.count("read no init file") == warnings
        assert "built-in defaults" not in captured.err


@pytest.mark.parametrize("resume", [False, True])
def test_changed_corner_inputs_cannot_seed_the_next_resume(
    tmp_path, monkeypatch, resume
):
    path, submitted, jobs, cancelled = _corner_fleet(tmp_path, monkeypatch, 1)
    root = tmp_path / "out"
    directory = root / path.stem
    checkpoint = directory / "checkpoint.json"
    before_retry = None

    def change_netlist(_):
        nonlocal before_retry
        before_retry = checkpoint.read_bytes() if checkpoint.exists() else None
        netlist = tmp_path / "body.spice"
        netlist.write_text(netlist.read_text().replace("1k", "2k"))

    (entry,) = sim_set.run_sim_set(
        [str(path)],
        outdir=str(root),
        capacity_retries=1,
        member_capacity_retries=0,
        capacity_wait_s=0,
        sleep=change_netlist,
        resume=resume,
    )["requests"]
    assert entry["error"]["code"] == "resume_fingerprint_mismatch", entry
    assert cancelled == jobs[1:] and len(jobs) == 2
    assert (checkpoint.read_bytes() if checkpoint.exists() else None) == before_retry

    shard_map = directory / sb.BATCH_SHARDS_FILENAME
    shard_map.rename(directory / "old-shards.json")
    report = sim.run_sim(
        str(path), backend="batch", artifacts_dir=str(directory), resume=True
    )
    assert len(report["corners"]) == 2 and report["errored"] == 0
    assert [submitted[j] for j in jobs[2:]] == [submitted[j] for j in jobs[:2]]


def _deck_fleet(tmp_path, monkeypatch, refusals):
    fleet = _MultiFleet()
    poll = sb.poll_status
    _install(monkeypatch, fleet)
    monkeypatch.setattr(sb, "poll_status", poll)
    launches = []
    cancelled = []

    def launch(config, job_id, **kwargs):
        launches.append(job_id)
        if len(launches) in refusals:
            raise sb.BatchError("fleet at capacity", code="batch_no_capacity")

    def transport(argv, timeout):
        if argv[1:3] == ["status", "--json"]:
            return fake_completed(json.dumps(inventory()))
        if (
            status := _refused_status(
                argv,
                [j for i, j in enumerate(launches, 1) if i in refusals],
                cancelled,
                pending=True,
            )
        ) is not None:
            return status
        if argv[-2].endswith("/status.json"):
            return fake_completed(_status("done"))
        if argv[1] == "cancel-queued":
            cancelled.append(argv[2])
            return fake_completed(json.dumps({"job_id": argv[2], "state": "cancelled"}))
        return deck_fleet_read(argv, fleet.specs)

    monkeypatch.setattr(sb, "launch_job", launch)
    monkeypatch.setattr(sb, "_run_subprocess", transport)
    write_stub_engine(tmp_path)
    request = _request(tmp_path, count=2, max_units_per_job=1, max_concurrent_jobs=1)
    (tmp_path / "batch-fleet.env").write_text(
        "BATCH_JOB_BUCKET=fake-bucket\nBATCH_JOBS_PREFIX=jobs\n"
    )
    return fleet, request, launches, cancelled


@pytest.mark.parametrize("retries", [1, 2])
def test_split_deck_retry_preserves_the_collected_sibling(
    tmp_path, monkeypatch, retries
):
    fleet, request, launches, cancelled = _deck_fleet(
        tmp_path, monkeypatch, range(2, retries + 2)
    )
    path = write_request(tmp_path, request)
    envelope = sim_set.run_sim_set(
        [str(path)],
        outdir=str(tmp_path / "out"),
        capacity_wait_s=0,
        capacity_retries=retries,
        sleep=lambda _: None,
    )
    (entry,) = envelope["requests"]
    assert entry["status"] == "pass" and entry["capacity_retries"] == retries, entry
    assert len(launches) == retries + 2 and cancelled == launches[1:-1]
    assert [_staged_ids(spec) for spec in fleet.specs.values()] == [["d0"]] + [
        ["d1"]
    ] * (retries + 1)
    assert entry["job_ids"] == [launches[0], launches[-1]]
    report = json.loads(Path(entry["report"]).read_text())
    assert [unit["id"] for unit in report["units"]] == ["d0", "d1"]
    assert [unit["status"] for unit in report["units"]] == ["pass", "pass"]
    assert _shards(entry) == dict(
        zip(launches, ["done"] + ["cancelled"] * retries + ["done"], strict=True)
    )
    manifest = json.loads(
        (Path(entry["report"]).parent / sb.BATCH_SHARDS_FILENAME).read_text()
    )
    assert manifest["deck_slices"] == [["d0"], ["d1"]]
    assert [row["job_id"] for row in manifest["shards"]] == entry["job_ids"]


def test_changed_decks_cannot_be_combined_with_a_retained_pass(tmp_path, monkeypatch):
    fleet, request, launches, cancelled = _deck_fleet(tmp_path, monkeypatch, {2})
    first, second = tmp_path / "first.spice", tmp_path / "second.spice"
    for unit, deck, code in zip(request["decks"], (first, second), (0, 1), strict=True):
        unit["deck"] = deck.name
        deck.write_text(f"* stub-exit: {code}\n")
    path = write_request(tmp_path, request)

    def swap_exits(_):
        first.write_text("* stub-exit: 1\n")
        second.write_text("* stub-exit: 0\n")

    (entry,) = sim_set.run_sim_set(
        [str(path)],
        outdir=str(tmp_path / "out"),
        capacity_wait_s=0,
        capacity_retries=1,
        sleep=swap_exits,
    )["requests"]
    assert (
        entry["status"] == "error"
        and entry["error"]["code"] == "resume_fingerprint_mismatch"
    ), entry
    assert [_staged_ids(spec) for spec in fleet.specs.values()] == [["d0"], ["d1"]]
    assert cancelled == launches[1:]


@pytest.mark.parametrize("source", ["input", "include"])
def test_changed_pending_deck_dependency_stops_the_retry(tmp_path, monkeypatch, source):
    fleet, request, _, cancelled = _deck_fleet(tmp_path, monkeypatch, {2})
    dependency = tmp_path / "device.inc"
    dependency.write_text("R1 a b 1k\n")
    pending = request["decks"][1]
    if source == "input":
        pending["inputs"] = [dependency.name]
    else:
        pending["deck"] = "second.spice"
        (tmp_path / "second.spice").write_text('.include "model.inc"\n')
        (tmp_path / "model.inc").write_text('.include "device.inc"\n')
    path = write_request(tmp_path, request)

    (entry,) = sim_set.run_sim_set(
        [str(path)],
        outdir=str(tmp_path / "out"),
        capacity_wait_s=0,
        capacity_retries=1,
        sleep=lambda _: dependency.write_text("R1 a b 2k\n"),
    )["requests"]
    assert entry["error"]["code"] == "resume_fingerprint_mismatch", entry
    assert len(fleet.specs) == 2 and len(cancelled) == 1


def test_resumed_deck_retry_keeps_the_single_job_report_shape(tmp_path, monkeypatch):
    fleet, request, launches, cancelled = _deck_fleet(tmp_path, monkeypatch, set())
    path = write_request(tmp_path, request)
    dest = tmp_path / "out" / path.stem
    seed = write_request(
        tmp_path, {**request, "decks": request["decks"][:1]}, name="seed.json"
    )
    sim.run_sim(str(seed), backend="local", artifacts_dir=str(dest))
    held = _fast_scan(monkeypatch)
    clock = _FakeClock()
    monkeypatch.setattr(
        sim_set_runtime, "_ShardTracker", partial(_ShardTracker, clock=clock.monotonic)
    )
    real_poll = sb.poll_status

    def poll(config, job_id, **kwargs):
        if len(launches) == 1:
            # Expire the queued attempt at its first poll. Keep the replacement's
            # budget independent of how long CI takes to schedule the worker.
            clock.now = 2 * BUDGET_S
            assert held.wait(5)
            raise sb.BatchPollTimeout("job remains queued", last_state="pending")
        return real_poll(config, job_id, **kwargs)

    # The independent pre-withdrawal status read must also see the queued job.
    transport = sb._run_subprocess

    def pending_status(argv, timeout):
        status = _refused_status(argv, launches[:1], cancelled, pending=True)
        return status if status is not None else transport(argv, timeout)

    monkeypatch.setattr(sb, "poll_status", poll)
    monkeypatch.setattr(sb, "_run_subprocess", pending_status)
    (entry,) = sim_set.run_sim_set(
        [str(path)],
        outdir=str(dest.parent),
        capacity_wait_s=BUDGET_S,
        capacity_retries=1,
        resume=True,
        sleep=lambda _: None,
    )["requests"]
    assert entry["status"] == "pass" and entry["capacity_retries"] == 1, entry
    assert [_staged_ids(spec) for spec in fleet.specs.values()] == [["d1"], ["d1"]]
    assert cancelled == launches[:1] and entry["job_ids"] == launches[1:]
    report = json.loads(Path(entry["report"]).read_text())
    assert [(u["id"], u["resumed"]) for u in report["units"]] == [
        ("d0", True),
        ("d1", False),
    ]
    assert report["environment"]["remote"]["job_id"] == launches[-1]
    assert "shards" not in report["environment"]["remote"]
