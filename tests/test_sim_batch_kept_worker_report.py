"""A kept ``batch`` artifact tree never brings the worker's own ``report.json``
home (issue #11407).

The corner job runs ``klt sim --backend local-parallel --outdir
"$EDA_OUTPUT_DIR/artifacts"``, so the worker also writes
``artifacts/report.json``: a ``local-parallel`` envelope with
``engine_host: local`` and no ``environment.remote``. Installing it left a file
at the caller's ``<artifacts_dir>/report.json`` that misstated where the units
ran whenever the client's own ``batch`` report did not overwrite it -- a
``--batch-set`` member whose ``run`` raised or that the scheduler abandoned,
or a single-request run whose ``--report-out`` named another file.
"""

from __future__ import annotations

import json
import threading
from collections.abc import Callable
from functools import partial
from pathlib import Path

import pytest

from helpers.subprocess_fakes import fake_completed, job_id_of, uploaded_request_of
from klayout_tools import sim_batch as sb
from klayout_tools import sim_set, sim_set_runtime
from klayout_tools.cli import main
from klayout_tools.sim_set_runtime import _ShardTracker
from test_sim_batch import (
    _batch_request,
    _FakeRunner,
    _install_fake_batch_transport,
    _sim_report,
    _status,
    _write_body,
    _write_request,
)
from test_sim_batch_kept_artifacts import (
    REMOTE,
    _corner,
    _deck,
    _install,
    _run_kept_job,
)

RUNNER_VERSION = "0.10.0"
SLUG = "tt_1.800_0"
CAPACITY_WAIT_S = 0.2

_MEASUREMENT = {
    "name": "vout",
    "spice": ".meas tran vout FIND v(out) AT=1u",
    "limits": {"min": 0.9},
}


def _request(tmp_path, temperatures: list[int]) -> dict:
    """A measured ``tran`` request over ``temperatures``, keeping artifacts."""
    return _batch_request(
        tmp_path,
        options={"keep_artifacts": True},
        measurements=[_MEASUREMENT],
        corners={"supply_v": {"vdd": [1.8]}, "temperature_c": temperatures},
    )


def _worker_report(corner_ids=(SLUG,)) -> dict:
    """What the job instance's ``klt sim --backend local-parallel --outdir
    "$EDA_OUTPUT_DIR/artifacts"`` writes as ``artifacts/report.json``."""
    report = json.loads(_sim_report(corner_ids=corner_ids))
    report["environment"].update(
        backend={
            "resolved": "local-parallel",
            "source": "flag",
            "requested": "local-parallel",
        },
        engine_host="local",
        klt_version=RUNNER_VERSION,
    )
    for corner in report["corners"]:
        corner["measurements"] = [
            {
                "name": "vout",
                "value": 1.0,
                "status": "pass",
                "unit": None,
                "margin": 0.1,
            }
        ]
        corner["artifacts"] = {
            "log": f"{REMOTE}/{corner['corner_id']}/ngspice.log",
            "raw": None,
            "waveform": None,
            "deck": f"{REMOTE}/{corner['corner_id']}/corner.cir",
        }
    return report


def _shard_outputs(corner_ids: tuple[str, ...]) -> dict[str, str]:
    """A collected ``outputs/`` tree: the stdout report, the worker's own
    ``artifacts/report.json`` and each unit's deck and log."""
    worker = json.dumps(_worker_report(corner_ids))
    outputs = {"report.json": worker, "artifacts/report.json": worker}
    for corner_id in corner_ids:
        outputs[f"artifacts/{corner_id}/corner.cir"] = _deck()
        outputs[f"artifacts/{corner_id}/ngspice.log"] = f"log of {corner_id}"
    return outputs


def _installed_reports(directory: Path) -> list[Path]:
    """Every ``report.json`` under ``directory``, at any depth."""
    return sorted(directory.rglob(sb.BATCH_REPORT_FILENAME))


# --- the installer ------------------------------------------------------------


def test_the_workers_own_report_is_not_installed(tmp_path):
    corners = [_corner(SLUG)]
    local = _install(
        tmp_path,
        corners,
        {
            "report.json": json.dumps(_worker_report()),
            f"{SLUG}/corner.cir": _deck(),
            f"{SLUG}/ngspice.log": "log",
        },
        client_netlist=str(tmp_path / "tb.spice"),
    )

    assert not (local / "report.json").exists()
    # The unit's own files still came home, and their paths were localized.
    assert Path(corners[0]["artifacts"]["log"]) == local / SLUG / "ngspice.log"
    assert (local / SLUG / "ngspice.log").read_text() == "log"
    deck = local / SLUG / "corner.cir"
    assert Path(corners[0]["artifacts"]["deck"]) == deck
    assert f".include {tmp_path / 'tb.spice'}\n" in deck.read_text()
    assert corners[0]["diagnostics"] == []


def test_a_report_already_at_that_path_is_left_alone(tmp_path):
    client_report = {
        "status": "error",
        "environment": {"backend": {"resolved": "batch"}, "remote": {"fleet": []}},
    }
    local = tmp_path / "local"
    local.mkdir()
    (local / "report.json").write_text(json.dumps(client_report))

    _install(
        tmp_path,
        [_corner(SLUG)],
        {"report.json": json.dumps(_worker_report()), f"{SLUG}/corner.cir": _deck()},
    )

    assert json.loads((local / "report.json").read_text()) == client_report
    assert (local / SLUG / "corner.cir").is_file()


# --- one batch job, kept artifacts --------------------------------------------


def test_a_kept_batch_job_leaves_no_worker_report_in_the_artifact_dir(
    tmp_path, monkeypatch
):
    corner, environment, artifacts = _run_kept_job(tmp_path, monkeypatch, log=True)

    assert _installed_reports(artifacts) == []
    assert Path(corner["artifacts"]["log"]).read_text() == "solver output"
    assert Path(corner["artifacts"]["deck"]).is_file()
    assert environment["job_id"] == "job-1"


def test_a_single_request_with_report_out_elsewhere_leaves_no_outdir_report(
    tmp_path, monkeypatch, capsys
):
    runner = _FakeRunner()
    runner.default = fake_completed(_status("done"))
    runner.outputs = _shard_outputs((SLUG,))
    _install_fake_batch_transport(monkeypatch, runner=runner)
    _write_body(tmp_path)
    path = _write_request(tmp_path, _request(tmp_path, [0]))
    out = tmp_path / "out"
    other = out / "other.json"

    code = main(
        [
            "sim",
            str(path),
            "--backend",
            "batch",
            "-o",
            str(out),
            "--report-out",
            str(other),
            "--format",
            "json",
        ]
    )

    assert code == 0
    report = json.loads(other.read_text())
    assert report["status"] == "pass"
    assert report["environment"]["backend"]["resolved"] == "batch"
    assert report["environment"]["remote"]["job_id"].startswith("klt-sim-")
    assert json.loads(capsys.readouterr().out)["environment"]["remote"]
    assert other.is_file() and _installed_reports(out) == []
    assert (out / SLUG / "ngspice.log").read_text() == f"log of {SLUG}"
    assert Path(report["corners"][0]["artifacts"]["log"]) == out / SLUG / "ngspice.log"


# --- a sharded --batch-set member with kept artifacts -------------------------


class _FirstShardRunner(_FakeRunner):
    """A fake fleet where the first shard launched completes with kept
    artifacts and every other shard is accepted but stays ``pending`` until
    the test :meth:`fails` it."""

    def __init__(self) -> None:
        super().__init__()
        self.default = fake_completed(_status("done"))
        self.launched: list[str] = []
        self.points: dict[str, tuple[str, ...]] = {}
        self._failed: set[str] = set()
        self._lock = threading.Lock()

    @property
    def done_job(self) -> str:
        return self.launched[0]

    def fails(self, *job_ids: str) -> None:
        with self._lock:
            self._failed.update(job_ids)

    def __call__(self, argv, timeout_s):
        with self._lock:
            if argv[1:3] == ["launch", "--job"] and "--apply" in argv:
                if argv[3] not in self.launched:
                    self.launched.append(argv[3])
            if argv[-1] == "-" and argv[-2].endswith("/status.json"):
                job_id = job_id_of(argv[-2])
                if job_id in self._failed:
                    return fake_completed(_status("failed", exit_code="1"))
                if job_id in self.launched[1:]:
                    return fake_completed(_status("pending"))
        captured = uploaded_request_of(argv)
        if captured is not None:
            document, job_id = captured
            self.points[job_id] = tuple(
                f"tt_1.800_{int(point['temperature_c'])}"
                for point in document["_explicit_points"]
            )
        return super().__call__(argv, timeout_s)

    def _outputs_for(self, s3_uri: str) -> dict[str, str]:
        job_id = job_id_of(s3_uri)
        if job_id != self.done_job:
            return {}
        return _shard_outputs(self.points[job_id])

    def unit_log(self, directory: Path) -> Path:
        """The installed log of the unit the completed shard ran."""
        (corner_id,) = self.points[self.done_job]
        return directory / self.done_job / corner_id / "ngspice.log"


def _launch_gated_clock(runner: _FirstShardRunner) -> Callable[[], float]:
    """The set scheduler's clock for a member it must abandon (issue #11666).

    A shard's pending clock starts when its upload succeeds, before its launch
    command runs, so on the wall clock the scheduler could abandon the member
    while the fake fleet was still launching the very shards the assertions
    depend on. This clock holds still until both shards have launched, then
    reads past the launch budget: the abandonment is ordered after those
    launches rather than given a wider margin before them.
    """

    def now() -> float:
        return 2 * CAPACITY_WAIT_S if len(runner.launched) >= 2 else 0.0

    return now


def _two_shard_member(tmp_path, monkeypatch, runner: _FakeRunner, **poll) -> str:
    """A two-shard request (one unit each) that keeps artifacts, on ``runner``."""
    _install_fake_batch_transport(monkeypatch, runner=runner)
    monkeypatch.setattr(sim_set, "SET_POLL_INTERVAL_S", 0.01)
    _write_body(tmp_path)
    request = _request(tmp_path, [0, 1])
    request["batch"].update(capacity_retries=0, poll_interval_s=0.02, **poll)
    return str(_write_request(tmp_path, request))


def _is_batch_report(path: Path) -> bool:
    """The client's own form: it names the backend and carries ``remote``."""
    environment = json.loads(path.read_text())["environment"]
    backend = environment.get("backend") or {}
    return backend.get("resolved") == "batch" and "remote" in environment


def test_a_member_whose_other_shard_never_launched_writes_the_batch_form(
    tmp_path, monkeypatch
):
    runner = _FirstShardRunner()
    path = _two_shard_member(tmp_path, monkeypatch, runner)
    real_launch = sb.launch_job
    launched: list[str] = []

    def _launch(config, job_id, **kwargs):
        if launched:
            raise sb.BatchError("refused", code=sb.BATCH_NO_CAPACITY_CODE)
        launched.append(job_id)
        return real_launch(config, job_id, **kwargs)

    monkeypatch.setattr(sb, "launch_job", _launch)
    out = tmp_path / "out"

    envelope = sim_set.run_sim_set([path], outdir=str(out), max_units_per_job=1)

    (entry,) = envelope["requests"]
    member = out / "request"
    assert Path(entry["report"]) == member / "report.json"
    assert _is_batch_report(member / "report.json")
    report = json.loads(Path(entry["report"]).read_text())
    remote = report["environment"]["remote"]
    assert remote["unlaunched_shards"] == 1
    (ran,) = [block for block in remote["fleet"] if block]
    assert ran["job_id"] == launched[0] == runner.done_job
    # The shard's own directory holds its unit's files and nothing else.
    assert _installed_reports(member) == [member / "report.json"]
    log = runner.unit_log(member)
    assert log.read_text() == f"log of {log.parent.name}"
    corner = next(
        c for c in report["corners"] if c["corner_id"] in runner.points[ran["job_id"]]
    )
    assert Path(corner["artifacts"]["log"]) == log


@pytest.mark.parametrize(
    ("scheduler_abandons", "poll_timeout_s"), [(False, 0.8), (True, 30.0)]
)
def test_a_member_whose_other_shard_never_launches_leaves_no_worker_report(
    tmp_path, monkeypatch, scheduler_abandons, poll_timeout_s
):
    """The first shard's kept artifacts are installed while the second never
    launches. Whether ``run`` returns on its own poll timeout or the scheduler
    abandons the member first, nothing at the member's ``report.json`` is the
    worker's ``local-parallel`` report."""
    runner = _FirstShardRunner()
    path = _two_shard_member(
        tmp_path, monkeypatch, runner, poll_timeout_s=poll_timeout_s
    )
    out = tmp_path / "out"
    installed = threading.Event()
    finished = threading.Event()
    original_install = sb._install_batch_artifacts
    original = sim_set._run_one

    def install(*args, **kwargs):
        try:
            return original_install(*args, **kwargs)
        finally:
            installed.set()

    def run_one(index, *args, **kwargs):
        try:
            return original(index, *args, **kwargs)
        finally:
            finished.set()  # after whatever report it writes

    monkeypatch.setattr(sb, "_install_batch_artifacts", install)
    monkeypatch.setattr(sim_set, "_run_one", run_one)
    budget = {"capacity_wait_s": CAPACITY_WAIT_S} if scheduler_abandons else {}
    if scheduler_abandons:
        monkeypatch.setattr(
            sim_set_runtime,
            "_ShardTracker",
            partial(_ShardTracker, clock=_launch_gated_clock(runner)),
        )
    envelope = sim_set.run_sim_set(
        [path], outdir=str(out), max_units_per_job=1, **budget
    )

    (entry,) = envelope["requests"]
    member = out / "request"
    member_report = member / "report.json"
    log = runner.unit_log(member)
    if scheduler_abandons:
        # The set has exited while the member's own worker is still polling.
        assert entry["error"]["code"] == sim_set.NOT_LAUNCHED_CODE
        assert entry["report"] is None
        assert Path(entry["expected_report"]) == member_report
        assert not finished.is_set()
        assert installed.wait(10)  # the first shard's kept artifacts are home
    else:
        # ``run`` returned a report: the member's is the client's own.
        assert entry["error"] is None
        assert Path(entry["report"]) == member_report
        report = json.loads(member_report.read_text())
        assert _is_batch_report(member_report)
        assert report["environment"]["engine_host"] == "worker"
        fleet = report["environment"]["remote"]["fleet"]
        ran = next(b for b in fleet if b and b["job_id"] == runner.done_job)
        assert ran["state"] == "done"
        corner = next(c for c in report["corners"] if c["status"] == "pass")
        assert Path(corner["artifacts"]["log"]) == log
    assert log.read_text() == f"log of {log.parent.name}"
    assert _installed_reports(member) == ([] if scheduler_abandons else [member_report])

    # End the abandoned worker's poll, and wait for it before releasing the
    # fake transport. Whatever it then leaves behind names the backend.
    runner.fails(*runner.launched[1:])
    assert finished.wait(10)
    reports = _installed_reports(member)
    assert reports in ([], [member_report])
    if reports:
        assert _is_batch_report(member_report)
