"""``--resume --retry-errored`` end to end on a fake fleet (issue #11689): a
shard job the fleet reports ``failed`` / exit 4 because a unit timed out is
collected like any finished job, so a plain ``--resume`` reuses the timeout;
the opt-in re-runs only that unit, once, from a live shard map and from a
finished run's completion record. The unit-level pieces live in
test_sim_batch_errored_retry.py."""

from __future__ import annotations

import json
import re
from types import SimpleNamespace

import pytest

from helpers.subprocess_fakes import fake_completed
from klayout_tools import sim
from klayout_tools.cli import main
from klayout_tools.sim_batch_complete import COMPLETE_FILENAME
from test_sim_batch import (
    _batch_request,
    _install_fake_batch_transport,
    _status,
    _write_body,
    _write_request,
)
from test_sim_batch_corner_recovery import WorkerFleet
from test_sim_decks import _FakeFleet as _DeckFleet
from test_sim_decks import (
    batch_deck_request,
    install_fake_batch,
    write_request,
    write_stub_engine,
)

pytestmark = pytest.mark.usefixtures("bare_name_ngspice_resolution")

SHARDED = ["--hosts", "2"]


class _StatusByJob(WorkerFleet):
    """A fleet whose ``status.json`` is served per job id."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.status_by_job: dict[str, str] = {}

    def __call__(self, argv, timeout_s):
        match = re.search(r"([A-Za-z0-9._-]+)/status\.json", " ".join(argv))
        if match and match.group(1) in self.status_by_job:
            self.calls.append(list(argv))
            return fake_completed(self.status_by_job[match.group(1)])
        return super().__call__(argv, timeout_s)


def _sweep(tmp_path, monkeypatch, **request_extra):
    """Four corners on a fake fleet, a worker that stops the units
    ``fleet.stops(corner)`` names, and ``run(expected_exit, *flags)``."""
    fleet = _StatusByJob(tmp_path / "fleet", monkeypatch, "local")
    _install_fake_batch_transport(monkeypatch, runner=fleet)
    _write_body(tmp_path)
    request = _batch_request(
        tmp_path,
        corners={"temperature_c": [24, 25, 26, 27]},
        options={"keep_artifacts": False, "max_workers": 3},
        measurements=[
            {"name": "peak", "expr": "vecmax(v(out))", "limits": {"max": 29}}
        ],
    )
    request.update(request_extra)
    local = tmp_path / "client"
    fleet.stops = lambda corner: None
    grade = fleet.grade

    def grade_or_stop(**kwargs):
        corner, version = grade(**kwargs)
        code = fleet.stops(corner)
        if code is not None:
            corner["measurements"][0].update(status="error", value=None, margin=None)
            corner.update(
                status="error",
                diagnostics=[dict(code=code, severity="error", message="stopped")],
            )
        return corner, version

    def run(expected_exit, *flags):
        fleet.grades.clear()
        argv = ["sim", str(request_path), "-o", str(local), *flags]
        assert main(argv) == expected_exit
        return json.loads((local / "report.json").read_bytes())

    monkeypatch.setattr(fleet, "grade", grade_or_stop)
    request_path = _write_request(tmp_path, request)
    return SimpleNamespace(
        fleet=fleet, request=request, path=request_path, local=local, run=run
    )


@pytest.fixture
def sweep(tmp_path, monkeypatch):
    return _sweep(tmp_path, monkeypatch)


def _timeout(corner):
    return "timeout" if corner["temperature_c"] == 27 else None


def _graded(fleet):
    return {corner["temperature_c"] for corner in fleet.grades.values()}


def _launches(fleet):
    return len(fleet.argvs_matching("launch", "--apply"))


def _jobs(report):
    remote = report["environment"]["remote"]
    return remote.get("fleet") or [remote]


def _notice(stderr, job_id, unit):
    return (
        f"klt sim: batch job {job_id} returned 1 corner ({unit}) that ran and "
        "errored; a plain --resume reuses them as they are"
    ) in stderr


def _timed_out_run(sweep, *flags):
    """The first run: unit 27 times out, its job exits 4 and the fleet reports
    it ``failed``. Returns the report; nothing stops on a later run."""
    fleet = sweep.fleet
    fleet.stops = _timeout
    fleet.keep_report = True
    fleet.default = fake_completed(_status("failed", exit_code="4"))
    first = sweep.run(4, *flags)
    fleet.stops = lambda corner: None
    assert [corner["status"] for corner in first["corners"]] == ["pass"] * 3 + ["error"]
    assert first["corners"][3]["diagnostics"][0]["code"] == "timeout"
    return first


@pytest.mark.parametrize("hosts", [False, True], ids=["unsharded", "sharded"])
def test_a_plain_resume_reuses_the_timeouts_of_a_collected_exit_4_job(
    sweep, capsys, hosts
):
    """The reported symptom, as it stands: the shard is collected, the run
    finishes, and a stderr notice is all that says ``--resume`` will not
    revisit the unit."""
    flags = SHARDED if hosts else []
    first = _timed_out_run(sweep, *flags)
    unit = first["corners"][3]["corner_id"]
    job = [job for job in _jobs(first) if unit in job["corner_ids"]]
    assert len(job) == 1
    # A sharded sweep leaves its completion record; an unsharded one leaves
    # its job's receipt, which the resume re-collects.
    assert (sweep.local / COMPLETE_FILENAME).is_file() is hosts
    assert (sweep.local / "batch-shards.json").exists() is False
    launches = _launches(sweep.fleet)
    assert _notice(capsys.readouterr().err, job[0]["job_id"], unit)

    again = sweep.run(4, "--resume", *flags)

    assert again["corners"] == first["corners"]
    # The record's units count as reused; a re-collected job's do not.
    assert again["environment"]["resume"]["resumed_corners"] == (4 if hosts else 0)
    assert "retry_errored" not in again["environment"]["resume"]
    assert not sweep.fleet.grades
    assert _launches(sweep.fleet) == launches


def test_retry_errored_reruns_only_the_timed_out_unit_of_a_finished_run(sweep, capsys):
    """From the completion record (the map is already gone): one new job for
    the one errored unit, under its own id, and the record rewritten whole."""
    first = _timed_out_run(sweep, *SHARDED)
    unit = first["corners"][3]["corner_id"]
    launches = _launches(sweep.fleet)
    capsys.readouterr()

    retried = sweep.run(0, "--resume", "--retry-errored", *SHARDED)

    assert retried["passed"] == 4
    assert retried["corners"][:3] == first["corners"][:3]
    assert retried["corners"][3]["status"] == "pass"
    assert retried["corners"][3]["corner_id"] == unit
    assert _graded(sweep.fleet) == {27}
    assert _launches(sweep.fleet) == launches + 1
    resume = retried["environment"]["resume"]
    assert resume["resumed_corners"] == 3
    assert resume["retry_errored"] == {"units": [unit], "attempts": {unit: 1}}
    jobs = _jobs(retried)
    assert len(jobs) == len(_jobs(first)) + 1
    assert jobs[-1]["corner_ids"] == [unit]
    assert {j["job_id"] for j in _jobs(first)} <= {j["job_id"] for j in jobs}
    assert (
        f"--retry-errored re-runs 1 corner ({unit}) that ran and errored"
        in capsys.readouterr().err
    )
    record = json.loads((sweep.local / COMPLETE_FILENAME).read_bytes())
    assert record["retry_attempts"] == {unit: 1}
    assert [corner["status"] for corner in record["corners"]] == ["pass"] * 4
    assert not (sweep.local / "checkpoint.json").exists()
    assert not (sweep.local / "batch-shards.json").exists()

    # Nothing left to retry: the same command again re-bills nothing.
    capsys.readouterr()
    replay = sweep.run(0, "--resume", "--retry-errored", *SHARDED)
    assert replay["corners"] == retried["corners"]
    assert replay["environment"]["resume"]["retry_errored"] == {
        "units": [],
        "attempts": {unit: 1},
    }
    assert not sweep.fleet.grades
    assert _launches(sweep.fleet) == launches + 1
    assert "re-runs" not in capsys.readouterr().err


def test_retry_errored_is_refused_on_a_single_jobs_receipt(sweep, capsys):
    """An unsharded run that finished retains only its job's receipt, which a
    plain ``--resume`` re-collects: there is no retained unit to re-open, so
    the flag is refused by name instead of reporting a retry that cannot
    happen."""
    _timed_out_run(sweep)
    launches = _launches(sweep.fleet)
    sweep.fleet.grades.clear()
    capsys.readouterr()
    argv = [
        "sim",
        str(sweep.path),
        "--resume",
        "--retry-errored",
        "-o",
        str(sweep.local),
        "--format",
        "json",
    ]

    assert main(argv) == 1

    message = json.loads(capsys.readouterr().err)["error"]["message"]
    assert message.startswith("--retry-errored has nothing to re-open")
    assert "batch-receipt.json" in message
    assert _launches(sweep.fleet) == launches
    assert not sweep.fleet.grades
    assert not (sweep.local / "checkpoint.json").exists()


def test_retry_errored_reopens_an_errored_unit_an_unsharded_checkpoint_holds(sweep):
    """A sweep finished across jobs keeps a checkpoint: a unit that ran and
    errored there is re-opened like one from a shard map, beside the units
    that never ran."""
    fleet = sweep.fleet
    fleet.stops = lambda corner: "sim_failed" if corner["temperature_c"] == 26 else None
    fleet.keep_report = True
    fleet.interrupt_at = 27
    first = sweep.run(4, "--resume")
    assert [corner["status"] for corner in first["corners"]] == [
        "pass",
        "pass",
        "error",
        "error",
    ]
    assert first["corners"][2]["diagnostics"][0]["code"] == "sim_failed"
    assert first["corners"][3]["diagnostics"][0]["code"] == "batch_job_timeout"
    errored = first["corners"][2]["corner_id"]
    fleet.interrupt_at = None
    fleet.default = fake_completed(_status("done"))
    fleet.stops = lambda corner: None
    launches = _launches(fleet)

    retried = sweep.run(0, "--resume", "--retry-errored")

    assert retried["passed"] == 4
    assert _graded(fleet) == {26, 27}
    assert _launches(fleet) == launches + 1
    resume = retried["environment"]["resume"]
    assert resume["resumed_corners"] == 2
    assert resume["retry_errored"] == {"units": [errored], "attempts": {errored: 1}}
    record = json.loads((sweep.local / COMPLETE_FILENAME).read_bytes())
    assert record["retry_attempts"] == {errored: 1}


def test_retry_errored_is_bounded_when_the_unit_times_out_again(sweep, capsys):
    first = _timed_out_run(sweep, *SHARDED)
    unit = first["corners"][3]["corner_id"]
    launches = _launches(sweep.fleet)
    capsys.readouterr()

    sweep.fleet.stops = _timeout
    second = sweep.run(4, "--resume", "--retry-errored", *SHARDED)
    sweep.fleet.stops = lambda corner: None

    assert second["environment"]["resume"]["retry_errored"] == {
        "units": [unit],
        "attempts": {unit: 1},
    }
    assert _graded(sweep.fleet) == {27}
    assert _launches(sweep.fleet) == launches + 1
    assert json.loads((sweep.local / COMPLETE_FILENAME).read_bytes())[
        "retry_attempts"
    ] == {unit: 1}
    capsys.readouterr()

    third = sweep.run(4, "--resume", "--retry-errored", *SHARDED)

    assert third["corners"] == second["corners"]
    assert third["environment"]["resume"]["retry_errored"] == {
        "units": [],
        "attempts": {unit: 1},
    }
    assert not sweep.fleet.grades
    assert _launches(sweep.fleet) == launches + 1
    assert f"1 corner ({unit}) already retried are reused as they are" in (
        capsys.readouterr().err
    )


def _submit_two_shards(sweep):
    """Submit both shards without collecting (``--submit-only``), then let the
    fleet report the shard holding the timed-out unit ``failed`` with exit 4
    and the other one ``done``: a live map with a collected exit-4 shard."""
    fleet = sweep.fleet
    fleet.stops = _timeout
    fleet.keep_report = True
    sim.run_sim(
        str(sweep.path), submit_only=True, artifacts_dir=str(sweep.local), hosts=2
    )
    document = json.loads((sweep.local / "batch-shards.json").read_bytes())
    unit = next(
        unit
        for shard in document["shards"]
        for unit in shard["units"]
        if unit.endswith("/27C")
    )
    for shard in document["shards"]:
        failed = unit in shard["units"]
        fleet.status_by_job[shard["job_id"]] = _status(
            "failed" if failed else "done", exit_code="4" if failed else "0"
        )
    fleet.default = fake_completed(_status("done"))  # every later job
    fleet.stops = lambda corner: None
    return unit


@pytest.mark.parametrize("opt_in", [False, True], ids=["plain-resume", "retry"])
def test_resume_from_a_live_shard_map_with_a_collected_exit_4_shard(
    sweep, capsys, opt_in
):
    unit = _submit_two_shards(sweep)
    fleet = sweep.fleet
    assert _launches(fleet) == 2
    capsys.readouterr()

    report = sweep.run(
        0 if opt_in else 4,
        "--resume",
        *(["--retry-errored"] if opt_in else []),
        *SHARDED,
    )

    harvested = [job for job in _jobs(report) if job.get("resumed")]
    assert len(harvested) == 2
    assert _graded(fleet) == ({27} if opt_in else set())
    assert _launches(fleet) == 2 + (1 if opt_in else 0)
    assert report["corners"][3]["status"] == ("pass" if opt_in else "error")
    resume = report["environment"]["resume"]
    assert resume["resumed_corners"] == (3 if opt_in else 4)
    err = capsys.readouterr().err
    failed = [job for job in harvested if unit in job["corner_ids"]]
    assert _notice(err, failed[0]["job_id"], unit)
    if opt_in:
        assert resume["retry_errored"] == {"units": [unit], "attempts": {unit: 1}}
        assert f"--retry-errored re-runs 1 corner ({unit})" in err
        record = json.loads((sweep.local / COMPLETE_FILENAME).read_bytes())
        assert record["retry_attempts"] == {unit: 1}
    else:
        assert "retry_errored" not in resume
        assert "klt sim: --retry-errored re-runs" not in err
    assert not (sweep.local / "batch-shards.json").exists()


def test_a_retry_interrupted_before_dispatch_leaves_the_unit_outstanding(
    sweep, monkeypatch, capsys
):
    """The ledger is durable before anything is submitted and the old job's
    report is superseded: the next ``--resume`` submits the unit instead of
    harvesting that report back, and never bills a second retry."""
    unit = _submit_two_shards(sweep)
    capsys.readouterr()
    argv = [
        "sim",
        str(sweep.path),
        "--resume",
        "--retry-errored",
        "-o",
        str(sweep.local),
        *SHARDED,
    ]
    # The client stops before the dispatch records or submits anything.
    with monkeypatch.context() as stopped:
        stopped.setattr(sim, "_run_batch_fleet", _raise(sim.SimError("client stopped")))
        assert main(argv) == 1
    assert _launches(sweep.fleet) == 2
    checkpoint = json.loads((sweep.local / "checkpoint.json").read_bytes())
    assert checkpoint["retry_attempts"] == {unit: 1}
    assert unit not in checkpoint["completed"]
    assert (sweep.local / "batch-shards.json").is_file()
    capsys.readouterr()

    report = sweep.run(0, "--resume", "--retry-errored", *SHARDED)

    assert _graded(sweep.fleet) == {27}
    assert _launches(sweep.fleet) == 3
    assert report["passed"] == 4
    assert report["environment"]["resume"]["resumed_corners"] == 3
    assert report["environment"]["resume"]["retry_errored"] == {
        "units": [],
        "attempts": {unit: 1},
    }
    record = json.loads((sweep.local / COMPLETE_FILENAME).read_bytes())
    assert record["retry_attempts"] == {unit: 1}


def _raise(exc):
    def raise_it(*args, **kwargs):
        raise exc

    return raise_it


def test_retry_errored_keeps_the_units_monte_carlo_identity(tmp_path, monkeypatch):
    """A rerun-once protocol needs the same draw: corner id, sample index and
    every seed are the first attempt's."""
    sweep = _sweep(
        tmp_path,
        monkeypatch,
        corners={"temperature_c": [27]},
        monte_carlo={"n": 3, "seed": 23, "vary": "mismatch"},
    )
    sweep.fleet.stops = _sample_two
    sweep.fleet.keep_report = True
    sweep.fleet.default = fake_completed(_status("failed", exit_code="4"))
    first = sweep.run(4, *SHARDED)
    errored = [corner for corner in first["corners"] if corner["status"] == "error"]
    assert [corner["status"] for corner in first["corners"]] == [
        "pass",
        "pass",
        "error",
    ]
    unit = errored[0]["corner_id"]
    assert errored[0]["monte_carlo"]["sample_index"] == 2
    assert set(errored[0]["monte_carlo"]) == {
        "sample_index",
        "seed",
        "process_seed",
        "mismatch_seed",
    }
    sweep.fleet.stops = lambda corner: None

    retried = sweep.run(0, "--resume", "--retry-errored", *SHARDED)

    again = [corner for corner in retried["corners"] if corner["corner_id"] == unit]
    assert len(again) == 1
    assert again[0]["status"] == "pass"
    assert again[0]["monte_carlo"] == errored[0]["monte_carlo"]
    assert retried["passed"] == 3
    assert retried["environment"]["resume"]["retry_errored"] == {
        "units": [unit],
        "attempts": {unit: 1},
    }


def _sample_two(corner):
    drawn = corner.get("monte_carlo")
    return "timeout" if drawn and drawn["sample_index"] == 2 else None


@pytest.mark.parametrize(
    ("flags", "message"),
    [
        (["--retry-errored"], "--retry-errored only applies with --resume"),
        (
            ["--resume", "--retry-errored", "--backend", "local"],
            "--retry-errored applies only to the batch backend (got 'local')",
        ),
        (
            ["--resume", "--retry-errored", "--attach", "klt-sim-none"],
            "--retry-errored does not apply with --attach",
        ),
    ],
)
def test_retry_errored_misuse_is_refused_before_any_submission(
    sweep, capsys, flags, message
):
    argv = ["sim", str(sweep.path), "-o", str(sweep.local), "--format", "json", *flags]
    assert main(argv) == 1
    assert message in json.loads(capsys.readouterr().err)["error"]["message"]
    assert not sweep.fleet.argvs_matching("launch")


def test_retry_errored_is_refused_on_a_deck_list(tmp_path, monkeypatch, capsys):
    write_stub_engine(tmp_path)
    install_fake_batch(monkeypatch, _DeckFleet({"state": "done"}))
    path = write_request(tmp_path, batch_deck_request(tmp_path))
    argv = [
        "sim",
        str(path),
        "--resume",
        "--retry-errored",
        "-o",
        str(tmp_path / "out"),
        "--format",
        "json",
    ]
    assert main(argv) == 1
    assert (
        "--retry-errored only applies to corner requests"
        in json.loads(capsys.readouterr().err)["error"]["message"]
    )
