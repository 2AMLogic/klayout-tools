"""A ceiling kill between a graded corner and the aggregate report."""

import contextlib
import json
import os
import shutil
import threading
from pathlib import Path

import pytest

from helpers.subprocess_fakes import fake_completed, inputs_upload_of, job_id_of
from helpers.tool_probes import SKIP_NO_NGSPICE
from klayout_tools import sim
from klayout_tools import sim_batch as sb
from klayout_tools import sim_batch_corner_recovery as recovery
from test_sim_batch import (
    _batch_request,
    _FakeRunner,
    _install_fake_batch_transport,
    _status,
    _write_body,
    _write_request,
)

pytestmark = pytest.mark.usefixtures("bare_name_ngspice_resolution")


class WorkerKilled(Exception):
    """Simulate a unit cut off before the runner returns a verdict."""


class WorkerFleet(_FakeRunner):
    """Run the uploaded request and collect its outputs after dropping the aggregate."""

    def __init__(self, root, monkeypatch, backend="local-parallel"):
        super().__init__()
        self.root = root
        self.monkeypatch = monkeypatch
        self.backend = backend
        self.worker_lock = threading.Lock()
        self.grades = {}
        self.contracts = {}
        self.inits = {}
        self.interrupt_at = None
        self.real_engine = False
        self.keep_report = False
        self.default = fake_completed(
            _status("timeout", exit_code="124", concurrency="1")
        )

    def __call__(self, argv, timeout_s):
        uploaded = inputs_upload_of(argv)
        if uploaded:
            source, uri = uploaded
            shutil.copytree(source, self.root / job_id_of(uri) / "inputs")
        if "cp" in argv:
            source, dest = argv[argv.index("cp") + 1 : argv.index("cp") + 3]
            if dest.startswith("s3:") and dest.endswith("/job.json"):
                job = job_id_of(dest)
                self.contracts[job] = Path(source).read_text()
                self.run_worker(job, json.loads(self.contracts[job]))
            if source.startswith("s3:") and source.endswith("/job.json"):
                super().__call__(argv, timeout_s)
                return fake_completed(self.contracts[job_id_of(source)])
            if source.startswith("s3:") and "/outputs/" in source:
                shutil.copytree(
                    self.root / job_id_of(source) / "outputs", dest, dirs_exist_ok=True
                )
        return super().__call__(argv, timeout_s)

    def run_worker(self, job_id, spec):
        outputs = self.root / job_id / "outputs"
        inputs = outputs.parent / "inputs"
        report = None
        # Shards launch from threads, and these patches are process-wide: two
        # overlapping workers would restore each other's fake and leave it set.
        with self.worker_lock, self.monkeypatch.context() as worker:
            identity = next(
                (
                    line.partition("=")[2]
                    for line in spec["cmd"].splitlines()
                    if line.startswith("export KLT_BATCH_CORNER_IDENTITY=")
                ),
                "",
            )
            worker.setenv("KLT_BATCH_CORNER_IDENTITY", identity)
            worker.setenv("KLT_SIM_MAX_WORKERS", "2")
            if not self.real_engine:
                worker.setattr(sim, "_run_corner_with_retry", self.grade)
            with contextlib.suppress(WorkerKilled):
                report = sim.run_sim(
                    str(inputs / "request.json"),
                    backend=self.backend,
                    artifacts_dir=str(outputs / "artifacts"),
                )
        outputs.mkdir(exist_ok=True, parents=True)
        (outputs / "report.json").write_text(
            json.dumps(report) if self.keep_report else ""
        )

    def grade(self, *, point, artifacts_dir, keep_artifacts, netlist_path, **kwargs):
        temp = point.temperature_c
        if temp == self.interrupt_at:
            raise WorkerKilled
        status = "fail" if temp == 30 else "pass"
        artifacts = dict.fromkeys(("log", "raw", "waveform", "deck"))
        if keep_artifacts:
            directory = Path(artifacts_dir, point.slug)
            directory.mkdir(parents=True)
            (directory / "ngspice.log").write_text("current log")
            (directory / "corner.cir").write_text(f'.include "{netlist_path}"\n')
            artifacts.update(
                log=str(directory / "ngspice.log"), deck=str(directory / "corner.cir")
            )
        result = dict(
            corner_id=point.corner_id,
            process=point.process,
            supply_v=point.supply_v,
            temperature_c=temp,
            runtime_s=temp + 0.25,
            status=status,
            measurements=[
                dict(
                    name="peak",
                    value=temp,
                    margin=29 - temp,
                    status=status,
                    limits={"max": 29},
                )
            ],
            diagnostics=[dict(code="example", severity="info", message="from worker")],
            artifacts=artifacts,
            monte_carlo=None,
        )
        if point.mc_seed:
            result["monte_carlo"] = dict(
                sample_index=point.sample_index,
                seed=point.mc_seed["rndseed"],
                process_seed=point.mc_seed["process_seed"],
                mismatch_seed=point.mc_seed["mismatch_seed"],
            )
        self.grades[point.corner_id] = result
        self.inits[point.corner_id] = list(kwargs.get("ngspice_init") or ())
        return result, "47"


def setup_job(
    tmp_path, monkeypatch, *, temps=(27, 30, 40), keep=True, backend="local-parallel"
):
    fleet = WorkerFleet(tmp_path / "fleet", monkeypatch, backend)
    _install_fake_batch_transport(monkeypatch, runner=fleet)
    _write_body(tmp_path)
    request = _batch_request(
        tmp_path,
        corners={"temperature_c": list(temps)},
        options={"keep_artifacts": keep, "max_workers": 3},
        measurements=[
            {"name": "peak", "expr": "vecmax(v(out))", "limits": {"max": 29}}
        ],
    )
    return fleet, _write_request(tmp_path, request)


@pytest.mark.parametrize("backend,width", [("local", 1), ("local-parallel", 2)])
def test_mixed_corner_timeout(tmp_path, monkeypatch, backend, width):
    fleet, request = setup_job(tmp_path, monkeypatch, backend=backend)
    fleet.interrupt_at = 40
    local = tmp_path / "client"
    submitted = sim.run_sim(str(request), submit_only=True, artifacts_dir=str(local))
    job = submitted["job_id"]
    outputs = fleet.root / job / "outputs"
    slug = sim.CornerPoint(None, {}, 40).slug
    assert not (outputs / "corner-results" / f"{slug}.json").exists()
    (local / slug).mkdir()
    (local / slug / "ngspice.log").write_text("old run")
    foreign = outputs / "artifacts" / "0-foreign"
    foreign.mkdir()
    (foreign / "ngspice.log").write_text("foreign unit")
    report = sim.run_sim(str(request), attach_job_id=job, artifacts_dir=str(local))

    assert [c["status"] for c in report["corners"]] == ["pass", "fail", "error"]
    assert (report["passed"], report["failed"], report["errored"]) == (1, 1, 1)
    assert report["status"] == "error"
    for corner in report["corners"][:2]:
        graded = fleet.grades[corner["corner_id"]]
        assert corner["runtime_s"] == graded["runtime_s"]
        assert corner["measurements"] == graded["measurements"]
        assert corner["diagnostics"] == graded["diagnostics"]
        assert Path(corner["artifacts"]["log"]).read_text() == "current log"
        assert (
            str(tmp_path / "body.spice")
            in Path(corner["artifacts"]["deck"]).read_text()
        )
    missing = report["corners"][2]
    assert missing["diagnostics"][0]["code"] == "batch_job_timeout"
    assert missing["artifacts"]["log"] is None
    assert "foreign unit" not in str(missing)
    assert "current log" not in str(missing)
    assert not (local / foreign.name).exists()
    remote = report["environment"]["remote"]
    assert (remote["state"], remote["concurrency"]) == ("timeout", "1")
    assert (remote["requested_max_workers"], remote["worker_max_workers"]) == (3, width)


def test_blocking_timeout_after_every_unit_finished(tmp_path, monkeypatch):
    _, request = setup_job(tmp_path, monkeypatch, temps=(27, 28), keep=False)
    report = sim.run_sim(str(request), artifacts_dir=str(tmp_path / "client"))
    assert report["passed"] == report["corner_count"] == 2
    assert report["errored"] == 0
    assert report["status"] == "error"
    assert report["environment"]["remote"]["state"] == "timeout"
    assert report["environment"]["engine_version"] == "47"


def test_invalid_evidence_is_isolated(tmp_path, monkeypatch):
    fleet, request = setup_job(tmp_path, monkeypatch, temps=range(16))
    local = tmp_path / "client"
    job = sim.run_sim(str(request), artifacts_dir=str(local), submit_only=True)[
        "job_id"
    ]
    outputs = fleet.root / job / "outputs"

    def record_path(temp):
        return (
            outputs
            / "corner-results"
            / (sim.CornerPoint(None, {}, temp).slug + ".json")
        )

    def change(temp, field, value, *, result=False):
        path = record_path(temp)
        record = json.loads(path.read_bytes())
        payload = record["payload"]
        (payload["result"] if result else payload)[field] = value
        record["payload_sha256"] = recovery._digest(payload)
        path.write_text(json.dumps(record))

    record_path(1).write_text("{")
    record_path(2).write_text('{"record_version": 3, "payload": {}}')
    record_path(3).unlink()
    change(4, "identity", "another job")
    change(5, "corner_id", "another corner", result=True)
    change(6, "measurements", [], result=True)
    change(7, "runtime_s", -1, result=True)
    change(8, "diagnostics", [42], result=True)
    change(9, "files", {})
    change(10, "max_workers", True)
    slug = sim.CornerPoint(None, {}, 11).slug
    (outputs / "artifacts" / slug / "corner.cir").write_text("changed after grading")
    slug = sim.CornerPoint(None, {}, 12).slug
    (outputs / "artifacts" / slug / "ngspice.log").unlink()
    (local / slug).mkdir()
    (local / slug / "ngspice.log").write_text("previous run")
    record = json.loads(record_path(13).read_bytes())
    record["payload"]["result"]["status"] = "fail"
    record_path(13).write_text(json.dumps(record))
    change(14, "artifact_root", "/other/artifacts")
    change(15, "artifacts", {"log": None}, result=True)

    report = sim.run_sim(str(request), artifacts_dir=str(local), attach_job_id=job)
    assert (report["passed"], report["errored"]) == (1, 15)
    assert report["corners"][0]["temperature_c"] == 0
    for corner in report["corners"][1:]:
        assert corner["diagnostics"][0]["code"] == "batch_job_timeout"
        assert corner["runtime_s"] == 0
        assert corner["artifacts"]["log"] is None


def test_terminal_shard_attach_recovers_its_own_monte_carlo_samples(
    tmp_path, monkeypatch
):
    fleet, request = setup_job(tmp_path, monkeypatch, temps=(27,), keep=False)
    spec = json.loads(request.read_bytes())
    spec["monte_carlo"] = {"n": 4, "seed": 23, "vary": "mismatch"}
    request.write_text(json.dumps(spec))
    local = str(tmp_path / "client")
    submitted = sim.run_sim(
        str(request), artifacts_dir=local, submit_only=True, hosts=2
    )
    first, second = [
        fleet.root / row["job_id"] / "outputs" / "corner-results"
        for row in submitted["shards"]
    ]
    victim = sorted(second.glob("*.json"))[0]
    # A current upload containing a different shard's completed record.
    victim.write_bytes(next(first.glob("*.json")).read_bytes())
    report = sim.run_sim(
        str(request), artifacts_dir=local, attach_job_id=submitted["manifest_path"]
    )
    assert [c["status"] for c in report["corners"]] == ["pass", "pass", "error", "pass"]
    assert report["status"] == "error"
    for c in report["corners"]:
        if c["status"] == "pass":
            assert c["monte_carlo"] == fleet.grades[c["corner_id"]]["monte_carlo"]
    assert [
        e["recovered_corners"] for e in report["environment"]["remote"]["fleet"]
    ] == [2, 1]


@pytest.mark.parametrize("partial", [False, True], ids=["all-reused", "mixed"])
@pytest.mark.parametrize("collect", ["attach", "resume"])
def test_split_size_retry_recovers_the_results_of_each_uploaded_job(
    tmp_path, monkeypatch, partial, collect
):
    fleet, request = setup_job(
        tmp_path, monkeypatch, temps=(27, 30, 35, 40), keep=False
    )
    local = str(tmp_path / "client")
    manifest = Path(local, sb.BATCH_SHARDS_FILENAME)
    submit_job = sb.submit_job

    def stop_after_first(*args, **kwargs):
        if fleet.contracts:
            raise sb.BatchError("stopped before second upload")
        submit_job(*args, **kwargs)

    def submit(split_size):
        return sim.run_sim(
            str(request),
            artifacts_dir=local,
            submit_only=True,
            max_units_per_job=split_size,
            max_concurrent_jobs=2,
        )

    with monkeypatch.context() as first:
        if partial:
            first.setattr(sb, "submit_job", stop_after_first)
            with pytest.raises(sim.SimError, match="stopped before second upload"):
                submit(2)
        else:
            submit(2)
    original_ids = [row["job_id"] for row in json.loads(manifest.read_text())["shards"]]
    monkeypatch.setattr(
        sb, "job_exists", lambda config, job, **kwargs: job in fleet.contracts
    )

    retried = submit(4)
    assert [row["job_id"] for row in retried["shards"]] == original_ids
    assert list(fleet.contracts) == original_ids
    assert len(fleet.argvs_matching("launch", "--apply")) == 2

    collection = (
        {"attach_job_id": str(manifest)} if collect == "attach" else {"resume": True}
    )
    report = sim.run_sim(
        str(request), artifacts_dir=local, max_units_per_job=4, **collection
    )

    assert [c["status"] for c in report["corners"]] == ["pass", "fail", "pass", "pass"]
    assert list(fleet.contracts) == original_ids
    assert len(fleet.argvs_matching("launch", "--apply")) == 2


@SKIP_NO_NGSPICE
def test_engine_graded_result_survives_before_aggregate(tmp_path, monkeypatch):
    fleet, request = setup_job(tmp_path, monkeypatch, temps=(27,))
    fleet.real_engine = True
    report = sim.run_sim(str(request), artifacts_dir=str(tmp_path / "client"))
    (corner,) = report["corners"]
    assert corner["status"] == "pass"
    assert corner["measurements"][0]["value"] == pytest.approx(1)
    assert Path(corner["artifacts"]["log"]).is_file()
    assert report["status"] == "error"


def test_receiptless_attach_checks_staged_inputs(tmp_path, monkeypatch):
    fleet, request = setup_job(tmp_path, monkeypatch, temps=(27,), keep=False)
    job = sim.run_sim(
        str(request), artifacts_dir=str(tmp_path / "first"), submit_only=True
    )["job_id"]
    original = tmp_path / "body.spice"
    original.write_text(original.read_text() + "\n* changed after submit\n")
    report = sim.run_sim(
        str(request), artifacts_dir=str(tmp_path / "other"), attach_job_id=job
    )
    assert report["corners"][0]["diagnostics"][0]["code"] == "batch_job_timeout"
    assert report["environment"]["remote"]["worker_max_workers"] is None
    assert len(fleet.argvs_matching("launch", "--apply")) == 1


@pytest.mark.parametrize("width", [2, None])
def test_aggregate_reports_observed_width(tmp_path, monkeypatch, width):
    from test_sim_batch import _sim_report

    runner = _FakeRunner()
    _install_fake_batch_transport(monkeypatch, runner=runner)
    runner.default = fake_completed(_status("done", concurrency="1"))
    runner.outputs = {"report.json": _sim_report(max_workers=width)}
    _write_body(tmp_path)
    request = _write_request(
        tmp_path, _batch_request(tmp_path, options={"max_workers": 4})
    )
    report = sim.run_sim(str(request))
    remote = report["environment"]["remote"]
    assert remote["worker_max_workers"] == width
    assert remote["requested_max_workers"] == 4
    assert remote["concurrency"] == "1"
    assert report["corners"][0]["status"] == "pass"


class WorkerDied(BaseException):
    """The worker process is gone: no handler of the publisher gets to run."""


def test_record_reaches_its_path_only_by_rename(tmp_path, monkeypatch):
    """A kill before the rename leaves no record. A direct write would leave one."""
    point = sim.CornerPoint(None, {}, 27)
    graded, version = WorkerFleet(tmp_path, monkeypatch).grade(
        point=point, artifacts_dir=None, keep_artifacts=False, netlist_path=None
    )
    outputs = tmp_path / "outputs"
    final = outputs / "corner-results" / f"{point.slug}.json"

    def read_back():
        return recovery.recover(
            str(outputs),
            [point],
            [{"name": "peak"}],
            lambda: "this job",
            artifacts_dir=None,
            client_netlist="",
            include_sources=dict,
            job_id="job",
        )

    def die_before_rename(source, target):
        assert Path(target) == final
        assert not final.exists()
        raise WorkerDied

    with monkeypatch.context() as patch, pytest.raises(WorkerDied):
        patch.setattr(os, "replace", die_before_rename)
        recovery.publish(
            "this job", point, graded, version, str(outputs / "artifacts"), 2
        )
    assert not final.exists()
    assert read_back() == ({}, {})

    (staged,) = final.parent.iterdir()
    staged.replace(final)
    assert read_back() == (
        {0: graded},
        dict(worker_max_workers=2, runner_engine_version="47", recovered_corners=1),
    )


@pytest.mark.parametrize(
    "backend,error",
    [
        ("local", RuntimeError("unexpected")),
        ("local-parallel", RuntimeError("unexpected")),
        ("local", KeyError("artifacts")),
        ("local-parallel", TypeError("not serializable")),
    ],
)
def test_publication_failure_never_ends_the_corner_run(
    tmp_path, monkeypatch, capsys, backend, error
):
    from klayout_tools import sim_batch_shard_map

    fleet, request = setup_job(tmp_path, monkeypatch, backend=backend)
    publish = sim_batch_shard_map._publish_batch_json

    def refuse_corner_records(path, document):
        if Path(path).parent.name == "corner-results":
            raise error
        publish(path, document)

    monkeypatch.setattr(
        sim_batch_shard_map, "_publish_batch_json", refuse_corner_records
    )
    report = sim.run_sim(str(request), artifacts_dir=str(tmp_path / "client"))

    assert len(fleet.grades) == report["corner_count"] == 3
    warnings = capsys.readouterr().err
    for corner in report["corners"]:
        assert corner["diagnostics"][0]["code"] == "batch_job_timeout"
        assert (
            f"could not record completed corner {corner['corner_id']}: "
            f"{type(error).__name__}: " in warnings
        )


def test_unexpected_result_shape_never_ends_the_corner_run(
    tmp_path, monkeypatch, capsys
):
    fleet, request = setup_job(tmp_path, monkeypatch, backend="local")
    grade = fleet.grade

    def grade_with_a_non_path_artifact(**kwargs):
        result, version = grade(**kwargs)
        result["artifacts"]["points"] = 3
        return result, version

    fleet.grade = grade_with_a_non_path_artifact
    report = sim.run_sim(str(request), artifacts_dir=str(tmp_path / "client"))

    assert len(fleet.grades) == 3
    assert report["errored"] == 3
    assert capsys.readouterr().err.count("could not record completed corner") == 3


def test_timeout_note_with_other_units_logs_collected(tmp_path, monkeypatch):
    """Kept artifacts: two units' logs came back, the unfinished unit wrote none."""
    fleet, request = setup_job(tmp_path, monkeypatch)
    fleet.interrupt_at = 40
    local = tmp_path / "client"
    job = sim.run_sim(str(request), submit_only=True, artifacts_dir=str(local))[
        "job_id"
    ]
    artifacts = fleet.root / job / "outputs" / "artifacts"
    assert len(list(artifacts.glob("*/ngspice.log"))) == 2
    nested = artifacts / sim.CornerPoint(None, {}, 40).slug / "pass-1"
    nested.mkdir(parents=True)
    (nested / "ngspice.log").write_text("nested log")
    report = sim.run_sim(str(request), attach_job_id=job, artifacts_dir=str(local))

    message = report["corners"][2]["diagnostics"][0]["message"]
    assert (
        "[engine log unavailable: none of the 3 ngspice.log/xyce.log file(s) in "
        "the collected outputs is a regular file directly in an unfinished "
        "unit's directory]" in message
    )
    assert "artifacts are kept" not in message
    assert "nested log" not in message and "current log" not in message
