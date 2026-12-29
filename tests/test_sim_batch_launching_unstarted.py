"""Bounded unstarted wait for a shard left in ``launching`` (issue #9100).

A sharded ``--submit-only`` interrupted mid-launch leaves that shard in state
``launching`` (outcome unknown, ``job.json`` uploaded). Re-running submit does
not launch it again (#4686); ``--attach`` must bound the no-``status.json``
wait to ``_LAUNCHING_UNSTARTED_LIMIT_S`` rather than the full
``poll_timeout_s``, while leaving ``launched`` / ``submitted`` / ``collected``
shards and any ``launching`` shard that publishes a ``status.json`` on their
full poll budget. Under ``--resume`` such a shard is launched again under its
recorded id once its launch can no longer land (#11574); until then it is
polled with the same bound.

Lives beside ``tests/test_sim_batch_async.py`` rather than inside it: that
module sits at its file-size ratchet ceiling.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from datetime import datetime
from pathlib import Path

import pytest

from helpers.subprocess_fakes import fake_completed
from klayout_tools import sim
from klayout_tools import sim_batch as sb
from klayout_tools import sim_batch_launch_record as record
from klayout_tools.cli.sim_cmd import _exit_code_for
from test_sim_batch import (
    _CLIENT_VERSION,
    _batch_request,
    _Clock,
    _config,
    _FakeRunner,
    _identity,
    _install_fake_batch_transport,
    _pin_client_version,
    _sim_report,
    _status,
    _write_body,
    _write_request,
    uploaded_request_of,
)

POLL_INTERVAL_S = 30.0
# Below _BATCH_PROVISION_SLACK_S (1800 s), above _LAUNCHING_UNSTARTED_LIMIT_S
# (600 s): the exact window where the old poller waited out poll_timeout_s.
POLL_TIMEOUT_S = 1500.0


def _install_per_job_clocks(monkeypatch) -> dict[str, _Clock]:
    """Give every ``poll_status`` call its own deterministic fake clock."""
    clocks: dict[str, _Clock] = {}
    real_poll = sb.poll_status

    def _poll(config, job_id, **kwargs):
        clock = _Clock()
        clocks[job_id] = clock
        kwargs["monotonic"] = clock.monotonic
        kwargs["sleep"] = clock.sleep
        return real_poll(config, job_id, **kwargs)

    monkeypatch.setattr(sb, "poll_status", _poll)
    return clocks


def _hide_status_for(monkeypatch, job_id: str) -> None:
    """Keep ``job.json`` present for ``job_id`` while ``status.json`` 404s."""
    inner = sb._run_subprocess

    def _no_status(argv, timeout_s):
        joined = " ".join(argv)
        if f"{job_id}/status.json" in joined:
            return fake_completed("", returncode=1, stderr="404 Not Found")
        return inner(argv, timeout_s)

    monkeypatch.setattr(sb, "_run_subprocess", _no_status)


def _submit_two_shards_with_shard1_state(tmp_path, monkeypatch, state: str):
    """Submit 8 units across 2 shards via ``run_sim(submit_only=True)`` and
    rewrite shard 1's map state."""
    _pin_client_version(monkeypatch)
    runner = _FakeRunner()
    runner.default = fake_completed(_status("done"))
    _install_fake_batch_transport(monkeypatch, runner=runner)

    def _capture(argv, timeout_s):
        captured = uploaded_request_of(argv)
        if captured is not None:
            document, job_id = captured
            points = document["_explicit_points"]
            worker = json.loads(
                _sim_report(
                    corner_ids=tuple(
                        f"default/1.800V/{int(p['temperature_c'])}C" for p in points
                    )
                )
            )
            for corner in worker["corners"]:
                corner["measurements"] = [
                    {
                        "name": "vout",
                        "value": 1.0,
                        "status": "pass",
                        "unit": None,
                        "margin": 0.1,
                    }
                ]
            runner.outputs_by_job[job_id] = {
                "report.json": json.dumps(worker),
                "runner_identity.json": _identity(_CLIENT_VERSION),
            }
        return runner(argv, timeout_s)

    monkeypatch.setattr(sb, "_run_subprocess", _capture)
    monkeypatch.delenv(sb.MAX_JOB_SECONDS_ENV, raising=False)

    _write_body(tmp_path)
    request = _batch_request(
        tmp_path,
        measurements=[
            {
                "name": "vout",
                "spice": ".meas tran vout FIND v(out) AT=1u",
                "limits": {"min": 0.9},
            }
        ],
        corners={
            "supply_v": {"vdd": [1.8]},
            "temperature_c": list(range(8)),
        },
    )
    request["batch"]["max_units_per_job"] = 4
    request["batch"]["poll_interval_s"] = POLL_INTERVAL_S
    request["batch"]["poll_timeout_s"] = POLL_TIMEOUT_S

    req_path = _write_request(tmp_path, request)
    artifacts_dir = str(tmp_path / "artifacts")
    payload = sim.run_sim(str(req_path), artifacts_dir=artifacts_dir, submit_only=True)
    manifest_path = payload["manifest_path"]
    doc = json.loads(open(manifest_path, encoding="utf-8").read())
    doc["shards"][1]["state"] = state
    with open(manifest_path, "w", encoding="utf-8") as handle:
        json.dump(doc, handle)
    return runner, req_path, artifacts_dir, manifest_path, payload["shards"]


def test_poll_status_unstarted_limit_raises_before_poll_timeout(tmp_path):
    """Test plan (a): unstarted_limit_s bounds a status-less job and names the limit."""
    runner = _FakeRunner()
    runner.default = fake_completed("", returncode=1, stderr="404")
    clock = _Clock()
    config = _config(
        tmp_path,
        poll_interval_s=POLL_INTERVAL_S,
        poll_timeout_s=POLL_TIMEOUT_S,
        unstarted_limit_s=240.0,
    )

    with pytest.raises(sb.BatchPollTimeout, match="never started") as excinfo:
        sb.poll_status(
            config,
            "job-unstarted",
            runner=runner,
            sleep=clock.sleep,
            monotonic=clock.monotonic,
            progress=False,
        )

    assert excinfo.value.last_state is None
    assert "no status.json after 240s" in str(excinfo.value)
    assert clock.now == 240.0


def test_poll_status_shorter_poll_timeout_still_wins_over_unstarted_limit(tmp_path):
    """A tight caller poll_timeout_s is never extended by unstarted_limit_s."""
    runner = _FakeRunner()
    runner.default = fake_completed("", returncode=1, stderr="404")
    clock = _Clock()
    config = _config(
        tmp_path,
        poll_interval_s=POLL_INTERVAL_S,
        poll_timeout_s=120.0,
        unstarted_limit_s=600.0,
    )

    with pytest.raises(sb.BatchPollTimeout, match="did not reach") as excinfo:
        sb.poll_status(
            config,
            "job-short-budget",
            runner=runner,
            sleep=clock.sleep,
            monotonic=clock.monotonic,
            progress=False,
        )

    assert excinfo.value.last_state is None
    assert clock.now == 120.0


def test_attach_launching_shard_without_status_stops_at_launching_limit(
    tmp_path, monkeypatch, capsys
):
    """Test plan (b): shard 1 in `launching` with no status.json stops at
    _LAUNCHING_UNSTARTED_LIMIT_S while shard 0 collects normally."""
    runner, req_path, artifacts_dir, manifest_path, shards = (
        _submit_two_shards_with_shard1_state(tmp_path, monkeypatch, "launching")
    )
    shard1_job = shards[1]["job_id"]
    _hide_status_for(monkeypatch, shard1_job)
    clocks = _install_per_job_clocks(monkeypatch)
    launches_before = len(runner.argvs_matching("launch"))

    report = sim.run_sim(
        str(req_path),
        artifacts_dir=artifacts_dir,
        attach_job_id=manifest_path,
    )

    assert _exit_code_for(report, False) == 4
    assert report["schema_version"] == sim.SCHEMA_VERSION
    assert len(runner.argvs_matching("launch")) == launches_before
    assert clocks[shard1_job].now == sb._LAUNCHING_UNSTARTED_LIMIT_S
    assert clocks[shards[0]["job_id"]].now == 0.0

    by_id = {c["corner_id"]: c for c in report["corners"]}
    for i in range(4):
        assert by_id[f"default/1.800V/{i}C"]["status"] == "pass"
    for i in range(4, 8):
        corner = by_id[f"default/1.800V/{i}C"]
        assert corner["status"] == "error"
        diag = corner["diagnostics"][0]
        assert diag["code"] == "batch_poll_timeout"
        assert (
            f"no status.json after {sb._LAUNCHING_UNSTARTED_LIMIT_S:g}s"
            in (diag["message"])
        )
    assert "4 unit(s) never ran" in capsys.readouterr().err


@pytest.mark.parametrize("state", ["launched", "submitted", "collected"])
def test_attach_non_launching_shard_keeps_full_poll_budget(
    tmp_path, monkeypatch, state
):
    """Test plan (c): launched, submitted and collected shards keep poll_timeout_s."""
    _runner, req_path, artifacts_dir, manifest_path, shards = (
        _submit_two_shards_with_shard1_state(tmp_path, monkeypatch, state)
    )
    shard1_job = shards[1]["job_id"]
    _hide_status_for(monkeypatch, shard1_job)
    clocks = _install_per_job_clocks(monkeypatch)

    report = sim.run_sim(
        str(req_path),
        artifacts_dir=artifacts_dir,
        attach_job_id=manifest_path,
    )

    assert clocks[shard1_job].now == POLL_TIMEOUT_S
    unrun = [c for c in report["corners"] if c["status"] == "error"]
    assert len(unrun) == 4
    assert f"within {POLL_TIMEOUT_S:g}s" in unrun[0]["diagnostics"][0]["message"]


def test_attach_launching_shard_that_publishes_status_keeps_full_budget(
    tmp_path, monkeypatch
):
    """Test plan (d): once status.json appears before the limit, the shard
    runs past _LAUNCHING_UNSTARTED_LIMIT_S and collects under poll_timeout_s."""
    _runner, req_path, artifacts_dir, manifest_path, shards = (
        _submit_two_shards_with_shard1_state(tmp_path, monkeypatch, "launching")
    )
    shard1_job = shards[1]["job_id"]
    clocks = _install_per_job_clocks(monkeypatch)
    inner = sb._run_subprocess

    def _slow_start_then_done(argv, timeout_s):
        joined = " ".join(argv)
        if f"{shard1_job}/status.json" in joined:
            elapsed = clocks[shard1_job].now
            if elapsed < 120.0:
                return fake_completed("", returncode=1, stderr="404 Not Found")
            if elapsed < 900.0:
                return fake_completed(_status("running", job_id=shard1_job))
            return fake_completed(_status("done", job_id=shard1_job))
        return inner(argv, timeout_s)

    monkeypatch.setattr(sb, "_run_subprocess", _slow_start_then_done)

    report = sim.run_sim(
        str(req_path),
        artifacts_dir=artifacts_dir,
        attach_job_id=manifest_path,
    )

    assert clocks[shard1_job].now == 900.0
    assert _exit_code_for(report, False) == 0
    assert all(c["status"] == "pass" for c in report["corners"])


def test_resume_relaunches_a_launching_shard_under_its_recorded_id(
    tmp_path, monkeypatch, capsys
):
    """Test plan (e), since #11574: under --resume, a ``launching`` shard
    whose launch left a known outcome and no instance is launched again under
    its recorded job id, once its launch can no longer land -- here 1800 s
    after it began, because the inventory cannot be read. The job is then
    polled like a fresh one, under ``poll_timeout_s`` and not the 600 s bound,
    and a later --resume polls it again: nothing is submitted under a new id.
    Before #11574 the first resume waited 600 s, stamped the shard, and the
    second submitted its units again."""
    runner, req_path, artifacts_dir, manifest_path, shards = (
        _submit_two_shards_with_shard1_state(tmp_path, monkeypatch, "launching")
    )
    shard0_job = shards[0]["job_id"]
    shard1_job = shards[1]["job_id"]
    # Freeze the launch-age clock at shard 1's recorded launch: its age is zero
    # however long setup took, so the reported wait is exactly 1800 s (#12008).
    mapped = json.loads(Path(manifest_path).read_text(encoding="utf-8"))
    began = datetime.fromisoformat(mapped["shards"][1]["launch_started_at"])
    monkeypatch.setattr(record, "_utc_now", lambda: began)
    clocks = _install_per_job_clocks(monkeypatch)
    inner = sb._run_subprocess
    # Keep shard 0 `running` on the harvest probe so both shards enter
    # _BatchFleetRun._run_one_shard under --resume, then let shard 0 finish.
    shard0_reads = {"n": 0}

    def _shard0_finishes_shard1_never_starts(argv, timeout_s):
        joined = " ".join(argv)
        if f"{shard1_job}/status.json" in joined:
            return fake_completed("", returncode=1, stderr="404 Not Found")
        if f"{shard0_job}/status.json" in joined:
            shard0_reads["n"] += 1
            if shard0_reads["n"] == 1:
                return fake_completed(_status("running", job_id=shard0_job))
            return fake_completed(_status("done", job_id=shard0_job))
        return inner(argv, timeout_s)

    monkeypatch.setattr(sb, "_run_subprocess", _shard0_finishes_shard1_never_starts)
    launches = len(runner.argvs_matching("launch", "--apply"))

    first = sim.run_sim(str(req_path), artifacts_dir=artifacts_dir, resume=True)

    assert _exit_code_for(first, False) == 4
    assert "waiting up to 1800s for it before launching it again" in (
        capsys.readouterr().err
    )
    relaunched = runner.argvs_matching("launch", "--apply")[launches:]
    assert [argv[3] for argv in relaunched] == [shard1_job]
    # Shard 1 keeps its job_id, now as a job this resume paid for.
    retained = json.loads(open(manifest_path, encoding="utf-8").read())
    assert retained["shards"][1]["job_id"] == shard1_job
    assert retained["shards"][1]["state"] == "launched"
    assert clocks[shard1_job].now == POLL_TIMEOUT_S

    # A job that never starts after its relaunch is polled, not replaced.
    second = sim.run_sim(str(req_path), artifacts_dir=artifacts_dir, resume=True)

    assert _exit_code_for(second, False) == 4
    assert len(runner.argvs_matching("launch", "--apply")) == launches + 1
    assert os.path.exists(manifest_path)


def test_attach_then_resume_harvests_late_terminal_launching_shard_by_id(
    tmp_path, monkeypatch
):
    """Risk check: if a `launching` shard timed out at 600 s on `--attach`
    because its Spot boot was slow and later finishes `done`, `--resume`
    harvests it by its preserved `job_id` without re-submitting."""
    runner, req_path, artifacts_dir, manifest_path, shards = (
        _submit_two_shards_with_shard1_state(tmp_path, monkeypatch, "launching")
    )
    shard1_job = shards[1]["job_id"]
    clocks = _install_per_job_clocks(monkeypatch)
    inner = sb._run_subprocess
    late_done = {"ready": False}

    def _late_finish(argv, timeout_s):
        joined = " ".join(argv)
        if f"{shard1_job}/status.json" in joined and not late_done["ready"]:
            return fake_completed("", returncode=1, stderr="404 Not Found")
        return inner(argv, timeout_s)

    monkeypatch.setattr(sb, "_run_subprocess", _late_finish)
    launches_before = len(runner.argvs_matching("launch", "--apply"))

    attached = sim.run_sim(
        str(req_path), artifacts_dir=artifacts_dir, attach_job_id=manifest_path
    )
    assert _exit_code_for(attached, False) == 4
    assert clocks[shard1_job].now == sb._LAUNCHING_UNSTARTED_LIMIT_S

    late_done["ready"] = True
    resumed = sim.run_sim(str(req_path), artifacts_dir=artifacts_dir, resume=True)
    assert _exit_code_for(resumed, False) == 0
    assert all(c["status"] == "pass" for c in resumed["corners"])
    assert len(runner.argvs_matching("launch", "--apply")) == launches_before


@pytest.mark.parametrize(
    "statement",
    [
        "import klayout_tools.sim_batch_unstarted",
        "import klayout_tools.sim_batch; import klayout_tools.sim_batch_unstarted",
        "import klayout_tools.sim_batch_unstarted; import klayout_tools.sim_batch",
    ],
)
def test_sim_batch_unstarted_imports_in_either_order(statement):
    """``sim_batch`` imports ``sim_batch_unstarted`` at module level, so the
    latter must reach ``sim_batch`` (for ``_BATCH_PROVISION_SLACK_S``) through
    a function-local import: a top-level ``from . import sim_batch`` made a
    fresh interpreter importing it first fail with a circular ``ImportError``
    (#9100)."""
    out = subprocess.run(
        [sys.executable, "-c", statement],
        capture_output=True,
        text=True,
        env={
            **os.environ,
            "PYTHONPATH": str(Path(sb.__file__).parents[1]),
        },
        check=False,
    )
    assert out.returncode == 0, out.stderr
