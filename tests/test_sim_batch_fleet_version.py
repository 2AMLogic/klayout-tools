"""Runner version refusals during synchronous corner and Monte Carlo fleets."""

from __future__ import annotations

import json
from threading import Barrier, Event

import pytest

from helpers.subprocess_fakes import fake_completed, uploaded_request_of
from klayout_tools import sim
from klayout_tools import sim_batch as sb
from test_sim_batch import (
    _CLIENT_VERSION,
    _batch_request,
    _corner_points,
    _envelope,
    _FakeRunner,
    _identity,
    _pin_client_version,
    _publish_manifest,
    _shard_resume_fixture,
    _sim_report,
    _status,
    _write_body,
    _write_request,
    job_id_of,
)
from test_sim_batch_capacity_retry import _NO_CAPACITY, _fleet, _refuse_version


@pytest.mark.parametrize("envelope", [True, False], ids=["runner-error", "identity"])
def test_confirmed_version_refusal_holds_back_fresh_shards(
    tmp_path, monkeypatch, envelope
):
    _pin_client_version(monkeypatch)
    _publish_manifest(tmp_path, monkeypatch, [])

    def refuse(runner):
        runner.default = fake_completed(_status("failed", exit_code="87"))
        runner.outputs = {"runner_identity.json": _identity("0.7.0")}
        if envelope:
            runner.outputs["report.json"] = _envelope(
                "version skew", code=sb.BATCH_RUNNER_MISMATCH_CODE
            )

    runner, _, (corners, _, remote) = _fleet(
        tmp_path, monkeypatch, setup=refuse, wait_s=2700
    )
    shards = json.loads(
        (tmp_path / "artifacts" / sb.BATCH_SHARDS_FILENAME).read_text()
    )["shards"]
    assert len(runner.argvs_matching("/inputs", "--recursive")) == 1
    assert len(runner.argvs_matching("launch", "--apply")) == 1
    assert [s["state"] for s in shards] == ["launched", "pending", "pending"]
    assert [c["corner_id"] for c in corners] == [p.corner_id for p in _corner_points(3)]
    assert corners[0]["diagnostics"][0]["runner_code"] == sb.BATCH_RUNNER_MISMATCH_CODE
    assert remote["fleet"][1:] == [None, None]
    for row in corners[1:]:
        (diagnostic,) = row["diagnostics"]
        assert diagnostic["code"] == "lost_shard"
        assert diagnostic["runner_code"] == sb.BATCH_RUNNER_MISMATCH_CODE
        assert shards[0]["job_id"] in diagnostic["message"]
        assert "update the runner image" in diagnostic["message"]
        assert row["runtime_s"] == 0 and row["engine_exit_code"] is None


@pytest.mark.parametrize(
    ("state", "exit_code", "version", "runner_code"),
    [
        ("failed", "1", "0.7.0", None),
        ("timeout", "1", None, None),
        ("failed", "87", None, None),
        ("failed", "87", None, sb.BATCH_RUNNER_UNKNOWN_CODE),
        ("done", "0", "0.7.0", None),
    ],
    ids=[
        "ordinary-failure",
        "timeout",
        "unclassified-87",
        "unknown-version",
        "warn-skew",
    ],
)
def test_other_outcomes_allow_queued_shards(
    tmp_path, monkeypatch, state, exit_code, version, runner_code
):
    _pin_client_version(monkeypatch)

    def setup(runner):
        runner.default = fake_completed(_status(state, exit_code=exit_code))
        runner.outputs = {"runner_identity.json": _identity(version)}
        if runner_code:
            runner.outputs["report.json"] = _envelope(
                "unknown runner", code=runner_code
            )
        if state == "done":
            runner.outputs["report.json"] = _sim_report()

    runner, _, (corners, _, remote) = _fleet(
        tmp_path,
        monkeypatch,
        setup=setup,
        runner_version_check="warn" if state == "done" else "enforce",
    )
    assert len(runner.argvs_matching("/inputs", "--recursive")) == 3
    assert len(runner.argvs_matching("launch", "--apply")) == 3
    assert all(entry is not None for entry in remote["fleet"])
    if state == "done":
        assert all(
            entry["runner_compatibility"] == "mismatch" for entry in remote["fleet"]
        )
        assert all(corner["status"] == "pass" for corner in corners)


def test_refusal_launching_a_submitted_job_on_resume_keeps_other_jobs(
    tmp_path, monkeypatch
):
    _fleet(tmp_path, monkeypatch, hosts=4, refusals=[_NO_CAPACITY] * 4)
    path = tmp_path / "artifacts" / sb.BATCH_SHARDS_FILENAME
    old = json.loads(path.read_text())["shards"]
    assert [s["state"] for s in old] == ["submitted"] * 4
    jobs = [s["job_id"] for s in old]

    def setup(runner):
        _refuse_version(runner)
        # Two mapped jobs launched since the map was written. Read both after
        # the refusal: keep the successful result and hold the failed job's fallback.
        runner.launched.update(jobs[2:])
        for _ in range(2):  # the launch check, then collection
            runner.queue(f"/{jobs[2]}/status.json -", fake_completed(_status("done")))
        runner.outputs_by_job[jobs[2]] = {"report.json": _sim_report(old[2]["units"])}

    runner, _, (corners, _, remote) = _fleet(
        tmp_path, monkeypatch, hosts=4, setup=setup, resume=True
    )
    assert not runner.argvs_matching("/inputs", "--recursive")
    launches = runner.argvs_matching("launch", "--apply")
    assert [a[a.index("--job") + 1] for a in launches] == [jobs[0]]
    assert corners[0]["diagnostics"][0]["code"] == "batch_job_failed"
    assert remote["fleet"][0]["job_id"] == jobs[0]
    for index in (1, 3):
        (diagnostic,) = corners[index]["diagnostics"]
        assert diagnostic["code"] == "lost_shard"
        assert diagnostic["runner_code"] == sb.BATCH_RUNNER_MISMATCH_CODE
        assert jobs[0] in diagnostic["message"]
        assert remote["fleet"][index] is None
    assert corners[2]["status"] == "pass"
    assert remote["fleet"][2]["client_launched_at"] is None
    new = json.loads(path.read_text())["shards"]
    assert [s["job_id"] for s in new] == jobs
    assert new[1] == old[1]
    assert [s["state"] for s in new] == [
        "launched",
        "submitted",
        "collected",
        "launched",
    ]


def test_resume_preserves_mapped_job_when_refused_during_replacement_preparation(
    tmp_path, monkeypatch
):
    _fleet(tmp_path, monkeypatch, hosts=2, refusals=[_NO_CAPACITY] * 2)
    path = tmp_path / "artifacts" / sb.BATCH_SHARDS_FILENAME
    old = json.loads(path.read_text())["shards"]
    assert [s["state"] for s in old] == ["submitted", "submitted"]

    def setup(runner):
        _refuse_version(runner)
        runner.launched.add(old[1]["job_id"])  # Failed since the map was written.

    preparing = Event()
    refused = Event()
    prepare = sb._prepare_batch_job_spec
    observe = sb.FleetVersionRefusal.observe

    def prepare_replacement(*args, **kwargs):
        preparing.set()
        assert refused.wait(5)
        return prepare(*args, **kwargs)

    def observe_refusal(gate, index, result):
        assert index == 0 and preparing.wait(5)
        observe(gate, index, result)
        refused.set()

    monkeypatch.setattr(sb, "_prepare_batch_job_spec", prepare_replacement)
    monkeypatch.setattr(sb.FleetVersionRefusal, "observe", observe_refusal)
    runner, _, (corners, _, remote) = _fleet(
        tmp_path, monkeypatch, hosts=2, max_concurrent=2, setup=setup, resume=True
    )
    assert not runner.argvs_matching("/inputs", "--recursive")
    (launch,) = runner.argvs_matching("launch", "--apply")
    assert launch[launch.index("--job") + 1] == old[0]["job_id"]
    (diagnostic,) = corners[1]["diagnostics"]
    assert diagnostic["code"] == "lost_shard"
    assert diagnostic["runner_code"] == sb.BATCH_RUNNER_MISMATCH_CODE
    assert old[0]["job_id"] in diagnostic["message"]
    assert remote["fleet"][1] is None
    mapped = json.loads(path.read_text())["shards"][1]
    assert mapped["job_id"] == old[1]["job_id"]
    assert mapped["state"] == "launched"
    assert mapped["launched_at"] is not None


def test_admitted_resume_replacement_is_mapped_before_upload(tmp_path, monkeypatch):
    runner, fleet, path = _shard_resume_fixture(tmp_path, monkeypatch)
    fleet()
    old = json.loads(path.read_text())["shards"][1]
    missing = fake_completed(returncode=254, stderr="404 Not Found")
    runner.queue(f"/{old['job_id']}/job.json", missing)
    at_upload = []
    submit = sb.submit_job

    def observe_submit(config, job_id, spec, **kwargs):
        at_upload.append((job_id, json.loads(path.read_text())["shards"][1]))
        return submit(config, job_id, spec, **kwargs)

    monkeypatch.setattr(sb, "submit_job", observe_submit)
    fleet(resume=True)
    ((job_id, entry),) = at_upload
    assert job_id != old["job_id"]
    assert entry["job_id"] == job_id
    assert entry["state"] == "pending"
    assert entry["units"] == old["units"]


def test_submission_in_progress_stays_submitted_when_launch_is_held(
    tmp_path, monkeypatch
):
    # Both uploads finish before the first worker launches. The second worker
    # remains between submit and launch until the first has collected its refusal.
    uploaded = Barrier(2, timeout=5)
    collected = Event()
    run_shard = sb._BatchFleetRun.run_shard_points

    def after_upload(job_id):
        if not collected.is_set() and uploaded.wait() == 1:
            assert collected.wait(5)

    def after_collection(fleet, points):
        result = run_shard(fleet, points)
        if result[2] is not None:
            collected.set()
        return result

    monkeypatch.setattr(sb.sim_batch_observer, "report_submitted", after_upload)
    monkeypatch.setattr(sb._BatchFleetRun, "run_shard_points", after_collection)
    runner, _, (corners, _, remote) = _fleet(
        tmp_path, monkeypatch, max_concurrent=2, setup=_refuse_version
    )
    assert len(runner.argvs_matching("/inputs", "--recursive")) == 2
    assert len(runner.argvs_matching("launch", "--apply")) == 1
    shards = json.loads(
        (tmp_path / "artifacts" / sb.BATCH_SHARDS_FILENAME).read_text()
    )["shards"]
    assert sorted(s["state"] for s in shards) == ["launched", "pending", "submitted"]
    assert sum(entry is None for entry in remote["fleet"]) == 2
    assert all(
        c["diagnostics"][0]["runner_code"] == sb.BATCH_RUNNER_MISMATCH_CODE
        for c in corners
    )


def _unit_index(point):
    return (
        int(point.temperature_c) if point.sample_index is None else point.sample_index
    )


class _ResumableRunner(_FakeRunner):
    """Keep unit 1 in flight until a worker picks up unit 2 after the refusal."""

    def __init__(self):
        super().__init__()
        self.default = fake_completed(_status("done"))
        self.first_round = True
        self.submitted = {}
        self.refused_jobs = set()
        self.both_launched = Barrier(2, timeout=5)
        self.queued_worker_started = Event()

    def _record_upload(self, document, job_id):
        (point,) = sim._corner_points_from_wire(document["_explicit_points"])
        self.submitted[job_id] = point
        if self.first_round and _unit_index(point) == 0:
            self.refused_jobs.add(job_id)
            report = _envelope(
                "update the runner image", code=sb.BATCH_RUNNER_MISMATCH_CODE
            )
        else:
            report = json.loads(_sim_report([point.corner_id]))
            row = report["corners"][0]
            row["temperature_c"] = point.temperature_c
            if point.sample_index is not None:
                row["monte_carlo"] = {
                    "sample_index": point.sample_index,
                    "seed": point.mc_seed["rndseed"],
                }
            report = json.dumps(report)
        self.outputs_by_job[job_id] = {
            "report.json": report,
            "runner_identity.json": _identity(
                "0.7.0" if job_id in self.refused_jobs else _CLIENT_VERSION
            ),
        }

    def __call__(self, argv, timeout_s):
        captured = uploaded_request_of(argv)
        if captured is not None:
            self._record_upload(*captured)
        if argv[-1] == "-" and argv[-2].endswith("/status.json"):
            job_id = job_id_of(argv[-2])
            if self.first_round and _unit_index(self.submitted[job_id]) < 2:
                self.both_launched.wait()
                if _unit_index(self.submitted[job_id]) == 1:
                    assert self.queued_worker_started.wait(5)
            if job_id in self.refused_jobs:
                return fake_completed(_status("failed", exit_code="87"))
        if "head-object" in argv and argv[-1].split("/")[-2] not in self.submitted:
            return fake_completed(returncode=1, stderr="404")
        return super().__call__(argv, timeout_s)


@pytest.mark.usefixtures("bare_name_ngspice_resolution")
@pytest.mark.parametrize("mc", [False, True], ids=["corners", "monte-carlo"])
def test_inflight_shard_finishes_and_resume_reuses_it(tmp_path, monkeypatch, mc):
    _pin_client_version(monkeypatch)
    _publish_manifest(tmp_path, monkeypatch, [])
    _write_body(tmp_path)
    axes = (
        {"monte_carlo": {"n": 3, "seed": 42, "vary": "process"}}
        if mc
        else {"corners": {"temperature_c": [0, 1, 2]}}
    )
    request = _batch_request(tmp_path, **axes)
    request["batch"].update(max_units_per_job=1, max_concurrent_jobs=2)
    path = str(_write_request(tmp_path, request))
    artifacts = tmp_path / "artifacts"

    runner = _ResumableRunner()
    run_shard = sb._BatchFleetRun.run_shard_points

    def observe_worker(fleet, points):
        if _unit_index(points[0]) == 2:
            runner.queued_worker_started.set()
        return run_shard(fleet, points)

    monkeypatch.setattr(sb, "_run_subprocess", runner)
    monkeypatch.setattr(sb._BatchFleetRun, "run_shard_points", observe_worker)
    first = sim.run_sim(path, artifacts_dir=str(artifacts), resume=True)
    corners = first["corners"]
    assert [c["status"] for c in corners] == ["error", "pass", "error"]
    assert sorted(_unit_index(p) for p in runner.submitted.values()) == [0, 1]
    assert len(runner.argvs_matching("launch", "--apply")) == 2
    assert first["environment"]["remote"]["unrun_units"] == 2
    assert first["environment"]["remote"]["resumable"] is True
    assert list(
        json.loads((artifacts / "checkpoint.json").read_text())["completed"]
    ) == [corners[1]["corner_id"]]
    if mc:
        assert [c["monte_carlo"]["sample_index"] for c in corners] == [0, 1, 2]
    else:
        assert [c["temperature_c"] for c in corners] == [0, 1, 2]
    first_jobs = set(runner.submitted)
    runner.first_round = False
    resumed = sim.run_sim(path, artifacts_dir=str(artifacts), resume=True)
    assert all(c["status"] == "pass" for c in resumed["corners"])
    assert sorted(
        _unit_index(runner.submitted[job])
        for job in runner.submitted.keys() - first_jobs
    ) == [
        0,
        2,
    ]
    assert len(runner.argvs_matching("launch", "--apply")) == 4
    assert resumed["environment"]["resume"]["resumed_corners"] == 1
    assert resumed["environment"]["remote"]["runner_compatibility"] == "match"
    assert [c["corner_id"] for c in resumed["corners"]] == [
        c["corner_id"] for c in corners
    ]
    assert resumed["corners"][1] == corners[1]
