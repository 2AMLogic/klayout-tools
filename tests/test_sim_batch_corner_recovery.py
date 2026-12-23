"""A ceiling kill between a graded corner and the aggregate report."""

import contextlib
import json
import shutil
from pathlib import Path

import pytest

from helpers.subprocess_fakes import fake_completed, inputs_upload_of, job_id_of
from helpers.tool_probes import SKIP_NO_NGSPICE
from klayout_tools import sim
from klayout_tools import sim_batch_corner_recovery as recovery
from klayout_tools.cli import main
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
        self.grades = {}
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
            if dest == "-" and source.endswith("/inputs/request.json"):
                return fake_completed(
                    (self.root / job_id_of(source) / "inputs/request.json").read_text()
                )
            if dest.startswith("s3:") and dest.endswith("/job.json"):
                self.run_worker(job_id_of(dest), json.loads(Path(source).read_text()))
            if source.startswith("s3:") and "/outputs/" in source:
                shutil.copytree(
                    self.root / job_id_of(source) / "outputs", dest, dirs_exist_ok=True
                )
        return super().__call__(argv, timeout_s)

    def run_worker(self, job_id, spec):
        outputs = self.root / job_id / "outputs"
        inputs = outputs.parent / "inputs"
        report = None
        with self.monkeypatch.context() as worker:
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


@pytest.mark.parametrize("raised", [False, True], ids=["unchanged", "raised"])
@pytest.mark.parametrize("legacy", [False, True], ids=["current", "legacy"])
@pytest.mark.parametrize(
    "code,first_skipped,option",
    [
        ("timeout_budget_unreachable", 26, "timeout_s"),
        ("timeout_budget_unreachable", 24, "timeout_s"),
        ("budget_exceeded", 24, "wall_clock_budget_s"),
    ],
)
def test_resume_wholly_skipped_shards(
    tmp_path, monkeypatch, code, first_skipped, option, raised, legacy
):
    fleet, request = setup_job(
        tmp_path, monkeypatch, temps=range(24, 28), keep=False, backend="local"
    )
    fleet.keep_report = True
    spec = json.loads(request.read_bytes())
    spec["batch"]["max_concurrent_jobs"] = 1  # workers patch the same process
    spec["options"][option] = 60
    request.write_text(json.dumps(spec))
    local = tmp_path / "client"
    argv = ["sim", str(request), "--hosts", "2", "-o", str(local), "--resume"]
    grade = fleet.grade
    attempted = []

    def grade_with_limit(*, point, measurements_spec, netlist_path, **kwargs):
        attempted.append(point.corner_id)
        submitted = json.loads(
            Path(netlist_path).with_name("request.json").read_bytes()
        )
        if submitted["options"][option] == 60 and point.temperature_c >= first_skipped:
            return sim._unrun_corner_report(point, measurements_spec, code), None
        return grade(
            point=point,
            measurements_spec=measurements_spec,
            netlist_path=netlist_path,
            **kwargs,
        )

    monkeypatch.setattr(fleet, "grade", grade_with_limit)
    fleet.default = fake_completed(_status("done", exit_code="4"))
    with monkeypatch.context() as first_run:
        if legacy and code == "timeout_budget_unreachable":
            # The old client counted a probe skip as a completed corner and
            # replaced the shard map with a completion record.
            finish = sim.sim_batch_complete.finish

            def complete_despite_skips(*args, **kwargs):
                kwargs["outstanding"] = 0
                return finish(*args, **kwargs)

            first_run.setattr(sim.sim_batch_complete, "finish", complete_despite_skips)
        assert main(argv) == 4
    first = json.loads((local / "report.json").read_bytes())["corners"]
    if legacy and code == "timeout_budget_unreachable":
        (local / "checkpoint.json").unlink(missing_ok=True)
    skipped = [c["corner_id"] for c in first if c["diagnostics"][0]["code"] == code]
    assert skipped == [
        c["corner_id"] for c in first if c["temperature_c"] >= first_skipped
    ]
    assert len(fleet.argvs_matching("launch", "--apply")) == 2
    if legacy and code == "budget_exceeded":
        # Earlier clients included budget skips in the checkpoint.
        shard_map = json.loads((local / "batch-shards.json").read_bytes())
        (local / "checkpoint.json").write_text(
            json.dumps(
                {
                    "fingerprint": shard_map["fingerprint"],
                    "completed": {c["corner_id"]: c for c in first},
                }
            )
        )

    attempted.clear()
    if raised:
        spec["options"][option] = 999 if option == "timeout_s" else 6000
        request.write_text(json.dumps(spec))
        fleet.default = fake_completed(_status("done"))
    assert main(argv) == (0 if raised else 4)
    resumed = json.loads((local / "report.json").read_bytes())
    assert sorted(attempted) == (sorted(skipped) if raised else [])
    assert len(fleet.argvs_matching("launch", "--apply")) == (4 if raised else 2)
    assert resumed["passed"] == (4 if raised else 4 - len(skipped))
    assert [c["corner_id"] for c in resumed["corners"]] == [
        c["corner_id"] for c in first
    ]
    for old, new in zip(first, resumed["corners"], strict=True):
        if not raised or old["corner_id"] not in skipped:
            assert old == new


def test_wholly_orphaned_shard_can_retry_with_same_request(tmp_path, monkeypatch):
    fleet, request = setup_job(
        tmp_path, monkeypatch, temps=range(24, 28), keep=False, backend="local"
    )
    fleet.keep_report = True
    spec = json.loads(request.read_bytes())
    spec["batch"]["max_concurrent_jobs"] = 1
    request.write_text(json.dumps(spec))
    argv = [
        "sim",
        str(request),
        "--resume",
        "--hosts",
        "2",
        "-o",
        str(tmp_path / "client"),
    ]
    fleet.default = fake_completed(_status("done", exit_code="4"))
    with monkeypatch.context() as first:

        def orphan(*, point, measurements_spec, **kwargs):
            return sim._unrun_corner_report(point, measurements_spec, "orphaned"), None

        first.setattr(fleet, "grade", orphan)
        assert main(argv) == 4
    fleet.default = fake_completed(_status("done"))
    assert main(argv) == 0
    assert len(fleet.grades) == 4
    assert len(fleet.argvs_matching("launch", "--apply")) == 4
