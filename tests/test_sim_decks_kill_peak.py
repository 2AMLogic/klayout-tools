"""Issue #12541: a deck unit reports its engine's own peak memory, and the
kill evidence and that figure travel in ``unit.json``, through ``--resume`` and
in collected and split batch reports. The stand-in engine, the synthetic host
and why some tests lower the runner's floor are in ``test_sim_decks_kill``."""

from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
from pathlib import Path

import pytest

from helpers.batch_memory_fakes import install_fake_batch
from klayout_tools import sim, sim_decks_engine
from test_sim_decks import _FakeFleet, _resume, run_local, write_request
from test_sim_decks_batch_split import _install, _MultiFleet
from test_sim_decks_kill import (
    LINUX,
    MIB,
    _fake_host,
    _killed,
    _no_runner_floor,
    _oom_kills_during_engine,
    _record,
    _request,
    linux_only,
)
from test_sim_memory_kill import GIB, KERNEL, POOL_1, TODAY


@pytest.fixture
def events(tmp_path, monkeypatch):
    return _fake_host(tmp_path, monkeypatch)


@pytest.fixture
def raw_peaks(monkeypatch):
    _no_runner_floor(monkeypatch)


# -- the engine's own peak memory -------------------------------------------- #


#: Hold and free ``argv[1]`` MiB, then run the rest of ``argv``, which starts
#: with that peak in its own ``RUSAGE_SELF``.
_CALLER = """
import subprocess, sys
block = bytearray(int(sys.argv[1]) * 1024 * 1024)
block[::4096] = b"x" * len(block[::4096])
del block
sys.exit(subprocess.run(sys.argv[2:]).returncode)
"""


@linux_only
@pytest.mark.parametrize("caller_mib", [0, 780])
def test_concurrent_units_each_report_their_own_peak(tmp_path, caller_mib):
    """A real ``klt sim``: both engines hold their memory at once, each more
    than the runner's own, and one is then killed. Each row carries the
    figure of its own engine, also in its completion record -- and also when
    whatever launched ``klt sim`` once held more than either engine, a peak
    the runner inherits and its engines do not."""
    meet = tmp_path / "meet"
    meet.mkdir()
    decks = {
        "big": f"* kill-alloc: 640\n* kill-meet: {meet} big small\n* kill-signal: 9",
        "small": f"* kill-alloc: 320\n* kill-meet: {meet} small big",
    }
    request = _request(tmp_path, decks, backend="local-parallel", max_workers=2)
    env = {k: v for k, v in os.environ.items() if k != sim.MAX_WORKERS_ENV}
    runner = subprocess.run(
        [
            sys.executable,
            "-c",
            _CALLER,
            str(caller_mib),
            sys.executable,
            "-m",
            "klayout_tools.cli",
            "sim",
            str(write_request(tmp_path, request)),
            "--backend",
            "local-parallel",
            "--format",
            "json",
            "--outdir",
            str(tmp_path / "out"),
        ],
        capture_output=True,
        text=True,
        env=env,
        timeout=120,
    )
    assert runner.returncode == 4, runner.stderr  # one unit errored
    big, small = json.loads(runner.stdout)["units"]

    assert big["exit_code"] == -signal.SIGKILL and small["exit_code"] == 0
    assert big["peak_rss_bytes"] >= 640 * MIB
    assert 320 * MIB <= small["peak_rss_bytes"] < 480 * MIB
    assert "pool width 2" in _killed(big)["message"]
    for unit in (big, small):
        recorded = _record(tmp_path, unit["id"])["result"]
        assert recorded["peak_rss_bytes"] == unit["peak_rss_bytes"]


def test_an_engine_below_the_runners_own_peak_reports_none(tmp_path, events):
    """The kernel's figure for such a child is the runner's memory, not the
    engine's, so the row says nothing rather than that."""
    decks = {"u0": "* kill-alloc: 8", "u1": "* kill-alloc: 8\n* kill-signal: 9"}
    passed, killed = run_local(tmp_path, _request(tmp_path, decks))["units"]

    assert passed["status"] == "pass" and killed["exit_code"] == -signal.SIGKILL
    assert "peak_rss_bytes" not in passed and "peak_rss_bytes" not in killed
    assert "peak_rss_bytes" not in _record(tmp_path, "u0")["result"]


def test_a_supervised_engine_reports_no_peak_but_names_its_signal(
    tmp_path, monkeypatch, events
):
    """Off Linux a supervisor stands between the runner and the engine, so
    no figure is attributable; the signal still is."""
    monkeypatch.setattr(sim_decks_engine.sys, "platform", "darwin")
    (unit,) = run_local(tmp_path, _request(tmp_path, {"u0": "* kill-signal: 9"}))[
        "units"
    ]

    assert unit["exit_code"] == -signal.SIGKILL
    assert "peak_rss_bytes" not in unit
    assert _killed(unit)["message"] == TODAY + POOL_1


@linux_only
def test_the_reap_keeps_popens_timeout_and_reports_a_killed_engine(tmp_path, raw_peaks):
    with (tmp_path / "out").open("wb") as out, (tmp_path / "err").open("wb") as err:
        process = sim_decks_engine.spawn_engine_process(
            [sys.executable, "-c", "import time; time.sleep(600)"],
            cwd=str(tmp_path),
            stdout=out,
            stderr=err,
        )
        try:
            with pytest.raises(subprocess.TimeoutExpired):
                process.wait(timeout=0.05)
            assert sim_decks_engine.engine_peak_rss_bytes(process) is None
        finally:
            process.kill()
        assert process.wait() == -signal.SIGKILL
    assert sim_decks_engine.engine_peak_rss_bytes(process) > MIB
    # Reaped: a later reap finds no child, as Popen's own does.
    assert process._try_wait(os.WNOHANG) == (process.pid, 0)
    assert process.wait() == -signal.SIGKILL


@linux_only
def test_an_engine_whose_launch_peak_is_unknown_has_no_peak(tmp_path, monkeypatch):
    assert sim_decks_engine._launch_peak_kib(b"") is None
    assert sim_decks_engine._launch_peak_kib(b"163840") == 163840
    monkeypatch.setattr(sim_decks_engine, "_launch_peak_kib", lambda reported: None)
    with (tmp_path / "out").open("wb") as out, (tmp_path / "err").open("wb") as err:
        process = sim_decks_engine.spawn_engine_process(
            [sys.executable, "-c", "pass"], cwd=str(tmp_path), stdout=out, stderr=err
        )
        assert process.wait() == 0
    assert sim_decks_engine.engine_peak_rss_bytes(process) is None


def test_a_handle_that_is_not_a_metered_child_has_no_peak(tmp_path):
    process = subprocess.Popen([sys.executable, "-c", "pass"])
    assert process.wait() == 0
    assert sim_decks_engine.engine_peak_rss_bytes(process) is None
    assert sim_decks_engine.engine_peak_rss_bytes(object()) is None


# -- unit.json, --resume and collected batch reports ------------------------- #


def test_resume_keeps_the_peak_and_accepts_a_record_without_one(
    tmp_path, events, raw_peaks
):
    request = _request(tmp_path, {"u0": "* kill-alloc: 8", "u1": "* kill-exit: 0"})
    first = _resume(tmp_path, request)["units"]
    assert [unit["resumed"] for unit in first] == [False, False]
    assert all(("peak_rss_bytes" in unit) == LINUX for unit in first)

    # u1's record as a klt from before this field wrote it.
    path = tmp_path / "out" / "u1" / "unit.json"
    record = json.loads(path.read_text())
    record["result"].pop("peak_rss_bytes", None)
    path.write_text(json.dumps(record))

    kept, older = _resume(tmp_path, request)["units"]
    assert kept["resumed"] is True and older["resumed"] is True
    assert kept.get("peak_rss_bytes") == first[0].get("peak_rss_bytes")
    assert "peak_rss_bytes" not in older


def _batch(tmp_path: Path, decks: dict[str, str]) -> dict:
    provision = tmp_path / "provision.sh"
    provision.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    provision.chmod(0o755)
    request = _request(tmp_path, decks, backend="batch")
    request["models"] = {"pdk": "sky130A"}
    request["batch"] = {"provision_script_path": str(provision), "bucket": "fake"}
    return request


def _assert_kill_evidence(unit: dict) -> None:
    assert unit["exit_code"] == -signal.SIGKILL and unit["status"] == "error"
    assert unit["memory_kill"]["basis"] == KERNEL
    # Shards run at once on one fake host, so a sibling's kill can add to it.
    assert unit["memory_kill"]["oom_kill_delta"] >= 2
    assert "reported memory kill" in _killed(unit)["message"]
    assert ("peak_rss_bytes" in unit) == LINUX


def _assert_exit_reason(remote: dict, by_status: dict, *killed: str) -> None:
    """``remote`` names why its job ended 4, over the units of that job."""
    reason = remote["exit_reason"]
    assert reason["exit_code"] == 4 and reason["report_status"] == "error"
    assert reason["units"] == {
        "total": sum(by_status.values()),
        "by_status": by_status,
        "first_not_passed": [
            {
                "id": unit_id,
                "status": "error",
                "code": "engine_exit",
                "message": "ngspice exited with code -9",
            }
            for unit_id in killed
        ],
    }


def test_a_collected_batch_report_carries_the_fields(
    tmp_path, monkeypatch, events, raw_peaks
):
    """The fake fleet runs the worker's own deck runner, so the collected
    rows are the ones a runner with this change reports."""
    _oom_kills_during_engine(monkeypatch, events)
    install_fake_batch(monkeypatch, _FakeFleet({"state": "failed", "exit_code": "4"}))
    decks = {"dead": "* kill-signal: 9", "fine": "* kill-exit: 0"}
    report = run_local(tmp_path, _batch(tmp_path, decks))

    assert report["backend"] == "batch" and report["status"] == "error"
    dead, fine = report["units"]
    _assert_kill_evidence(dead)
    assert fine["status"] == "pass" and "memory_kill" not in fine
    assert _record(tmp_path, "dead")["result"]["memory_kill"] == dead["memory_kill"]
    assert _record(tmp_path, "dead")["result"]["diagnostics"] == dead["diagnostics"]
    remote = report["environment"]["remote"]
    _assert_exit_reason(remote, {"error": 1, "pass": 1}, "dead")


def test_a_split_run_merges_the_fields_of_every_shard(
    tmp_path, monkeypatch, events, raw_peaks
):
    _oom_kills_during_engine(monkeypatch, events)
    _install(monkeypatch, _MultiFleet({"state": "failed", "exit_code": "4"}))
    decks = {"d0": "* kill-signal: 9", "d1": "* kill-exit: 0", "d2": "* kill-signal: 9"}
    path = tmp_path / "request.json"
    path.write_text(json.dumps(_batch(tmp_path, decks)), encoding="utf-8")
    report = sim.run_sim(
        str(path),
        backend="batch",
        artifacts_dir=str(tmp_path / "out"),
        max_units_per_job=1,
    )

    assert report["environment"]["remote"]["shard_count"] == 3
    first, passed, last = report["units"]
    _assert_kill_evidence(first)
    _assert_kill_evidence(last)
    assert passed["status"] == "pass" and "memory_kill" not in passed
    assert GIB * 32 == first["memory_kill"]["host_memory_bytes"]
    for shard in report["environment"]["remote"]["shards"]:
        if shard["unit_ids"] != ["d1"]:
            _assert_exit_reason(shard["remote"], {"error": 1}, *shard["unit_ids"])
