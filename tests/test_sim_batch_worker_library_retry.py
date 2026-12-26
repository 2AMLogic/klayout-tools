"""Batch-set retries keep worker-read library results within one invocation (#10632)."""

import json
from concurrent.futures import ThreadPoolExecutor
from functools import partial
from pathlib import Path

import pytest

from helpers.subprocess_fakes import fake_completed, job_id_of, uploaded_request_of
from klayout_tools import sim, sim_set
from klayout_tools import sim_batch as sb
from klayout_tools.cli import main, sim_cmd
from klayout_tools.output_lock import OutputDirLockedError
from klayout_tools.sim_batch_complete import COMPLETE_FILENAME
from test_sim_batch import (
    _batch_request,
    _FakeRunner,
    _install_fake_batch_transport,
    _sim_report,
    _status,
)
from test_sim_batch_worker_library import (
    REFUSED,
    WORKER,
    _finished,
    _fleet,
    _reused,
    _write_deck,
)

pytestmark = pytest.mark.usefixtures("bare_name_ngspice_resolution")


@pytest.mark.parametrize("resume", [False, True], ids=["fresh", "resume-without-map"])
def test_batch_set_retry_never_restores_an_earlier_invocations_checkpoint(
    tmp_path, monkeypatch, capsys, resume
):
    runner, _, submitted, _, _ = _fleet(tmp_path, monkeypatch, WORKER[0])
    path = tmp_path / "request.json"
    request = json.loads(path.read_text())
    request["batch"]["interrupted_grace_s"] = 0.001
    path.write_text(json.dumps(request))
    monkeypatch.setattr(sb, "_RESUME_INTERRUPTED_GRACE_S", 0.001)
    inner = sb._run_subprocess
    interrupted = set()
    phase = "seed"
    interrupted_first_voltages = {
        "seed": {2.0},
        "first_attempt": {1.6, 2.0} if resume else {1.6},
        "retry": set(),
    }

    def transport(argv, timeout_s):
        if argv[-1] == "-" and argv[-2].endswith("/status.json"):
            if argv[-2].split("/")[-2] in interrupted:
                return fake_completed(_status("interrupted"))
        result = inner(argv, timeout_s)
        if captured := uploaded_request_of(argv):
            document, job = captured
            first = document["_explicit_points"][0]["supply_v"]["vdd"]
            if first in interrupted_first_voltages[phase]:
                interrupted.add(job)
            if phase != "seed":
                report = json.loads(runner.outputs_by_job[job]["report.json"])
                report.update(status="fail", passed=0, failed=len(report["corners"]))
                report["corners"] = [
                    {**corner, "status": "fail"} for corner in report["corners"]
                ]
                runner.outputs_by_job[job]["report.json"] = json.dumps(report)
        return result

    monkeypatch.setattr(sb, "_run_subprocess", transport)
    argv = ["sim", "--batch-set", str(path), "--hosts", "2", "--format", "json"]

    def invoke(outdir, *flags):
        code = main([*argv, "-o", str(outdir), *flags])
        (entry,) = json.loads(capsys.readouterr().out)["requests"]
        assert entry["error"] is None
        report = Path(entry["report"])
        return code, report.parent, json.loads(report.read_text())

    outdir = tmp_path / "set"
    code, artifacts, _ = invoke(outdir, "--resume")
    assert code == 4
    checkpoint = artifacts / "checkpoint.json"
    saved = checkpoint.read_bytes()
    old = json.loads(saved)["completed"]
    assert len(old) == 2 and all(c["status"] == "pass" for c in old.values())
    if resume:
        (artifacts / sb.BATCH_SHARDS_FILENAME).unlink()

    def retry(_):
        nonlocal phase
        # Neither a non-resuming run nor a fully interrupted attempt has
        # written a new checkpoint. The stale file is still on disk.
        assert checkpoint.read_bytes() == saved
        phase = "retry"
        submitted.clear()

    monkeypatch.setattr(
        sim_cmd, "run_sim_set", partial(sim_set.run_sim_set, sleep=retry)
    )
    phase = "first_attempt"
    flags = ["--retry-interrupted", "1"] + (["--resume"] if resume else [])
    code, _, report = invoke(outdir, *flags)

    assert code == 3
    assert [c["status"] for c in report["corners"]] == ["fail"] * 4
    assert _reused(report) == (0 if resume else 2)
    assert {unit for shard in submitted for unit in shard} == (
        {c["corner_id"] for c in report["corners"]} if resume else set(old)
    )


SUPPLIES = (1.6, 1.8, 2.0, 2.2)


class _RetryFleet(_FakeRunner):
    """The interrupted job stays interrupted. Only the retry measures 0.75 V."""

    def __init__(self):
        super().__init__()
        self.default = fake_completed(_status("done"))
        self.phase = "seed"
        self.jobs = {}
        self.states = {}

    def __call__(self, argv, timeout_s):
        if argv[-1] == "-" and argv[-2].endswith("/status.json"):
            if state := self.states.get(job_id_of(argv[-2])):
                self.calls.append(list(argv))
                return fake_completed(state)
        if captured := uploaded_request_of(argv):
            self.register(*captured)
        return super().__call__(argv, timeout_s)

    def register(self, document, job):
        self.jobs[job] = self.phase
        points = document.get("_explicit_points")
        ids = (
            [p.corner_id for p in sim._corner_points_from_wire(points)]
            if points
            else [f"default/{voltage:.3f}V/27C" for voltage in SUPPLIES]
        )
        if self.phase == "seed" and ids[0] == "default/2.000V/27C":
            self.states[job] = _status("failed", exit_code="1")
        elif self.phase == "first_attempt":
            self.states[job] = _status("interrupted")

        report = json.loads(_sim_report(corner_ids=ids))
        value = 0.75 if self.phase == "retry" else 0.50
        result = "fail" if value > 0.6 else "pass"
        if result == "fail":
            report.update(status=result, passed=0, failed=len(ids))
        for corner in report["corners"]:
            corner["status"] = result
            corner["measurements"] = [
                {
                    "name": "vout",
                    "value": value,
                    "unit": "V",
                    "status": result,
                    "margin": 0.6 - value,
                }
            ]
        self.outputs_by_job[job] = {"report.json": json.dumps(report)}


@pytest.fixture
def retrying_member(tmp_path, monkeypatch, capsys):
    models, _ = _write_deck(tmp_path, monkeypatch, WORKER[0])
    request = _batch_request(
        tmp_path,
        models=models,
        corners={"supply_v": {"vdd": list(SUPPLIES)}},
        measurements=[
            {"name": "vout", "expr": "v(out)", "unit": "V", "limits": {"max": 0.6}}
        ],
    )
    request["batch"]["interrupted_grace_s"] = 0.001
    path = tmp_path / "request.json"
    path.write_text(json.dumps(request))
    member = tmp_path / "set" / "request"
    fleet = _install_fake_batch_transport(monkeypatch, runner=_RetryFleet())
    monkeypatch.setattr(sb, "_RESUME_INTERRUPTED_GRACE_S", 0.001)

    def invoke(*flags, during_backoff):
        def backoff(_):
            during_backoff()
            fleet.phase = "retry"

        monkeypatch.setattr(
            sim_cmd, "run_sim_set", partial(sim_set.run_sim_set, sleep=backoff)
        )
        fleet.phase = "first_attempt"
        code = main(
            [
                "sim",
                "--batch-set",
                str(path),
                "--hosts",
                "1",
                "--format",
                "json",
                "-o",
                str(member.parent),
                "--retry-interrupted",
                "1",
                *flags,
            ]
        )
        captured = capsys.readouterr()
        (entry,) = json.loads(captured.out)["requests"]
        assert entry["interrupted_retries"] == 1
        return code, entry, captured.err

    return path, member, fleet, invoke


def test_one_host_retry_refuses_an_earlier_invocations_shard_map(retrying_member):
    path, member, fleet, invoke = retrying_member
    seed = sim.run_sim(str(path), artifacts_dir=str(member), hosts=2)
    assert [c["status"] for c in seed["corners"][:2]] == ["pass"] * 2
    shard_map = member / sb.BATCH_SHARDS_FILENAME
    saved_map = shard_map.read_bytes()
    seed_jobs = list(fleet.jobs)
    fleet.calls.clear()

    def check_map():
        assert shard_map.read_bytes() == saved_map

    _, entry, _ = invoke(during_backoff=check_map)

    assert entry["error"] is not None, entry
    assert entry["error"]["code"] == REFUSED
    assert str(shard_map) in entry["error"]["message"]
    assert shard_map.read_bytes() == saved_map
    assert not any(fleet.argvs_matching(job) for job in seed_jobs)
    assert "retry" not in fleet.jobs.values()


@pytest.mark.parametrize(
    "competing_hosts", [None, 1, 2], ids=["clean", "receipt", "completion"]
)
def test_one_host_retry_keeps_its_output_lock(retrying_member, competing_hosts):
    path, member, fleet, invoke = retrying_member
    denied = []

    def try_competing_run():
        if competing_hosts is None:
            return
        fleet.phase = "competing"
        # The public entry point would write a competing receipt (one host)
        # or completion record (two hosts) if the member dropped its lock.
        with ThreadPoolExecutor(max_workers=1) as executor:
            future = executor.submit(
                sim.run_sim, str(path), artifacts_dir=str(member), hosts=competing_hosts
            )
            try:
                future.result(timeout=10)
            except OutputDirLockedError as exc:
                denied.append(exc.directory)

    code, entry, stderr = invoke("--resume", during_backoff=try_competing_run)

    assert code == 3, entry
    report = json.loads(Path(entry["report"]).read_text())
    assert [c["measurements"][0]["value"] for c in report["corners"]] == [0.75] * 4
    (interrupted_job,) = (
        job for job, owner in fleet.jobs.items() if owner == "first_attempt"
    )
    assert f"--resume re-attaching to batch job {interrupted_job}" in stderr
    assert list(fleet.jobs.values()) == ["first_attempt", "retry"]
    assert denied == ([str(member)] if competing_hosts is not None else [])
    assert not (member / COMPLETE_FILENAME).exists()


@pytest.mark.parametrize("resume", [False, True])
def test_retry_interrupted_keeps_the_units_its_own_run_finished(
    tmp_path, monkeypatch, resume
):
    runner, _, submitted, _, _ = _fleet(tmp_path, monkeypatch, WORKER[0], cut_off=True)
    path = tmp_path / "request.json"
    out = tmp_path / "set"
    real_run = sim.run_sim
    attempts = []

    def first_attempt_is_interrupted(*args, **kwargs):
        report = real_run(*args, **kwargs)
        attempts.append(kwargs.get("resume"))
        if len(attempts) == 1:
            if resume:
                # Require checkpoint reuse without a shard map to harvest.
                (Path(kwargs["artifacts_dir"]) / sb.BATCH_SHARDS_FILENAME).unlink()
            for corner in report["corners"]:
                for diagnostic in corner["diagnostics"]:
                    diagnostic["code"] = sb.BATCH_JOB_INTERRUPTED_CODE
        return report

    def run_set(**kwargs):
        return sim_set.run_sim_set(
            [str(path)],
            outdir=str(out),
            run=first_attempt_is_interrupted,
            hosts=2,
            sleep=lambda _: None,
            **kwargs,
        )

    entry = run_set(retry_interrupted=1, resume=resume)["requests"][0]

    assert entry["error"] is None and entry["interrupted_retries"] == 1
    assert attempts == [resume, True]
    report = json.loads(Path(entry["report"]).read_text())
    assert _finished(report) and _reused(report) == 2

    # A later `--resume` of the same set is not that run any more.
    submitted.clear()
    entry = run_set(resume=True)["requests"][0]
    assert entry["error"]["code"] == REFUSED and submitted == []


def _assert_unpublished_shard_retry(entry, submitted, foreign_pending):
    assert entry["interrupted_retries"] == 1
    if foreign_pending:
        assert entry["error"]["code"] == REFUSED
        assert "owns this state" in entry["error"]["message"]
        assert submitted == []
        return
    assert entry["error"] is None, entry
    assert sorted(unit for shard in submitted for unit in shard) == [
        "default/2.000V/27C",
        "default/2.200V/27C",
    ]
    assert _finished(json.loads(Path(entry["report"]).read_text()))


@pytest.mark.parametrize("foreign_pending", [False, True], ids=["own", "foreign"])
def test_interruption_retry_checks_ownership_of_unpublished_shard(
    tmp_path, monkeypatch, foreign_pending
):
    _, _, submitted, _, _ = _fleet(tmp_path, monkeypatch, WORKER[0], hosts=4)
    path = tmp_path / "request.json"
    request = json.loads(path.read_text())
    request["batch"]["interrupted_grace_s"] = 0.001
    path.write_text(json.dumps(request))
    monkeypatch.setattr(sb, "_RESUME_INTERRUPTED_GRACE_S", 0.001)
    out = tmp_path / "set"
    transport = sb._run_subprocess
    interrupted = set()
    unpublished = set()
    foreign_job = sb.new_job_id()
    retry = False

    def simulate(argv, timeout_s):
        if captured := uploaded_request_of(argv):
            document, job = captured
            voltage = document["_explicit_points"][0]["supply_v"]["vdd"]
            if not retry and voltage == 2.2:
                unpublished.add(job)
                return fake_completed(returncode=1, stderr="upload failed")
            if not retry and voltage == 2.0:
                interrupted.add(job)
        if argv[-1] == "-" and argv[-2].endswith("/status.json"):
            if job_id_of(argv[-2]) in interrupted:
                return fake_completed(_status("interrupted"))
        if "head-object" in argv and any(job in " ".join(argv) for job in unpublished):
            return fake_completed(returncode=1, stderr="(404) Not Found")
        return transport(argv, timeout_s)

    def backoff(_):
        nonlocal retry
        shard_map = out / "request" / sb.BATCH_SHARDS_FILENAME
        document = json.loads(shard_map.read_text())
        rows = document["shards"]
        assert sorted(row["state"] for row in rows) == [
            "collected",
            "collected",
            "launched",
            "pending",
        ]
        (pending,) = (row for row in rows if row["state"] == "pending")
        assert unpublished == {pending["job_id"]}
        if foreign_pending:
            pending["job_id"] = foreign_job
            shard_map.write_text(json.dumps(document))
        submitted.clear()
        retry = True

    monkeypatch.setattr(sb, "_run_subprocess", simulate)
    entry = sim_set.run_sim_set(
        [str(path)], outdir=str(out), hosts=4, retry_interrupted=1, sleep=backoff
    )["requests"][0]

    _assert_unpublished_shard_retry(entry, submitted, foreign_pending)
