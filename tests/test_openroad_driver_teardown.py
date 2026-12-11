"""The driver-exit wait of the OpenROAD container-lifetime harness
(issue #9711): it outlasts the engine's own bounded cleanup, and a driver
that does not act on the signal fails with the evidence and is reaped. Its
emergency teardown also reaches the wrapper however the handshake ended, and
the stub's call attribution survives a host without procfs."""

from __future__ import annotations

import json
import os
import shutil
import signal
import subprocess
import time
from pathlib import Path

import pytest

from _openroad_driver_support import DRIVER_EXIT_TIMEOUT_S, DriverRun, alive
from test_install_openroad_docker import STUB_CID, _install, _wrapper_env

_SIGTERM_IGNORED = "import signal; signal.signal(signal.SIGTERM, signal.SIG_IGN)\n"
_STUB = Path(__file__).parent / "fixtures/openroad_wrapper/docker_stub.sh"


def _gone(pid: int, timeout_s: float = 5.0) -> bool:
    """Whether ``pid`` is no longer a live process, allowing it to be reaped."""
    deadline = time.monotonic() + timeout_s
    while alive(pid) and time.monotonic() < deadline:
        time.sleep(0.01)
    return not alive(pid)


def test_driver_exit_wait_outlasts_a_slow_bounded_cleanup(tmp_path: Path) -> None:
    """With the stub delaying both teardown calls the cleanup takes ~1 s
    instead of ~15 ms; the wait covers it and every assertion still holds."""
    _install(tmp_path, {})
    run = DriverRun.start(
        tmp_path,
        _wrapper_env(
            tmp_path,
            {
                "DOCKER_HOLD_S": "30",
                "DOCKER_INSPECT_DELAY_S": "0.5",
                "DOCKER_KILL_DELAY_S": "0.5",
            },
        ),
        2.0,
    )
    try:
        run.wait_for_wrapper(STUB_CID, recorded=True)
        elapsed = run.signal(signal.SIGTERM)
        assert run.driver.returncode == -signal.SIGTERM
        assert 1.0 <= elapsed < DRIVER_EXIT_TIMEOUT_S
        assert not run.running.exists(), "the container survived the driver"
        record = json.loads(
            next(run.cwd.glob("openroad-logs/*/invocation.json")).read_text()
        )
        assert (record["outcome"], record["container_id"]) == ("interrupted", STUB_CID)
        # Ownership inspection and container kill ran from both the engine
        # and the wrapper's trap: the evidence a timeout report lists.
        assert sorted(run.calls()[run.calls_at_signal :]) == [
            "[engine] container inspect",
            f"[engine] kill {STUB_CID[:12]}…",
            "[wrapper trap] container inspect",
            f"[wrapper trap] kill {STUB_CID[:12]}…",
        ]
    finally:
        run.reap()


def test_driver_exit_wait_reports_evidence_and_reaps_a_stuck_driver(
    tmp_path: Path,
) -> None:
    """A driver that does not act on the signal -- as one whose SIGTERM
    lands microseconds before it blocks does not -- fails the wait with the
    evidence naming the stalled step, and nothing outlives the test."""
    _install(tmp_path, {})
    run = DriverRun.start(
        tmp_path, _wrapper_env(tmp_path, {"DOCKER_HOLD_S": "30"}), 2.0, _SIGTERM_IGNORED
    )
    try:
        wrapper_pid = run.wait_for_wrapper(STUB_CID, recorded=True)
        with pytest.raises(
            pytest.fail.Exception, match="driver still alive 2s"
        ) as failed:
            run.signal(signal.SIGTERM, timeout_s=2.0)
        report = str(failed.value)
        assert "wrapper alive, container running" in report
        assert "'outcome': 'running'" in report
        assert "calls since the signal:\n  <none>" in report
        assert "never started its termination cleanup" in report
    finally:
        run.reap()
    assert run.driver.returncode == -signal.SIGKILL
    assert _gone(wrapper_pid), "the wrapper outlived the test"


def test_reap_kills_the_wrapper_of_a_failed_handshake(tmp_path: Path) -> None:
    """A handshake that times out has still seen the wrapper's running
    marker, so ``reap`` has its pid -- the wrapper leads its own session and
    would otherwise outlive the killed driver group."""
    _install(tmp_path, {})
    run = DriverRun.start(
        tmp_path, _wrapper_env(tmp_path, {"DOCKER_HOLD_S": "30"}), 2.0
    )
    try:
        with pytest.raises(AssertionError, match="never reported the container"):
            run.wait_for_wrapper("absent-id", recorded=True, timeout_s=2.0)
        wrapper_pid = run.wrapper_pid
        assert wrapper_pid is not None, "the marker's pid was dropped"
        assert alive(wrapper_pid)
    finally:
        run.reap()
    assert _gone(wrapper_pid), "the wrapper outlived the test"


def test_reap_kills_the_wrapper_after_its_marker_is_gone(tmp_path: Path) -> None:
    """The stub's running marker says what the stub last did, not whether the
    wrapper survives: with it removed, ``reap`` still takes the wrapper out."""
    _install(tmp_path, {})
    run = DriverRun.start(
        tmp_path, _wrapper_env(tmp_path, {"DOCKER_HOLD_S": "30"}), 2.0
    )
    try:
        wrapper_pid = run.wait_for_wrapper(STUB_CID, recorded=True)
        run.running.unlink()
        assert alive(wrapper_pid)
    finally:
        run.reap()
    assert _gone(wrapper_pid), "the wrapper outlived the test"


@pytest.mark.parametrize(
    "stat_file",
    [
        pytest.param(None, id="procfs"),
        pytest.param(
            "/nonexistent/stat",
            id="no-procfs",
            marks=pytest.mark.skipif(shutil.which("ps") is None, reason="needs ps"),
        ),
    ],
)
def test_stub_activity_log_names_the_callers_group_without_procfs(
    tmp_path: Path, stat_file: str | None
) -> None:
    """The stub's issuer attribution comes from ``ps`` when the procfs read
    is unavailable, so a host without ``/proc`` still tags engine and wrapper
    calls instead of logging ``?``."""
    env = dict(
        os.environ,
        DOCKER_ARGV_LOG=str(tmp_path / "argv.log"),
        DOCKER_ACTIVITY_LOG=str(tmp_path / "activity.log"),
    )
    env.pop("DOCKER_PGRP_STAT_FILE", None)
    if stat_file is not None:
        env["DOCKER_PGRP_STAT_FILE"] = stat_file
    subprocess.run(["bash", str(_STUB), "version"], env=env, check=True)
    assert (tmp_path / "activity.log").read_text() == f"{os.getpgrp()} version\n"
