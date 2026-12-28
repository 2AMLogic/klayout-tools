"""The driver-exit wait of the OpenROAD container-lifetime harness
(issue #9711): it outlasts the engine's own bounded cleanup, and a driver
that does not act on the signal fails with the evidence and is reaped. Its
emergency teardown also reaches the wrapper however the handshake ended, and
the stub's call attribution survives a host without procfs. A wrapper the
teardown killed counts as gone the moment the kernel says so, even while its
reaper is still collecting it (issue #10017)."""

from __future__ import annotations

import json
import os
import shutil
import signal
import subprocess
import time
from pathlib import Path

import pytest

import _openroad_driver_support
from _openroad_driver_support import (
    DRIVER_EXIT_TIMEOUT_S,
    DriverRun,
    alive,
    describe,
)
from test_install_openroad_docker import STUB_CID, _install, _wrapper_env

_SIGTERM_IGNORED = "import signal; signal.signal(signal.SIGTERM, signal.SIG_IGN)\n"
_STUB = Path(__file__).parent / "fixtures/openroad_wrapper/docker_stub.sh"
_FAKE_PID = 4242
#: Above the kernel's PID ceiling, so no host has a task or group with it.
_NO_SUCH_PID = 1 << 22


def _gone(pid: int, timeout_s: float) -> bool:
    """Whether ``pid`` is no longer a live process, allowing it to be reaped.

    Decided by the first reading that says gone. A process does not come
    back from ``Z``, so a second look could only catch its reaper collecting
    it -- the moment procfs reports ``X`` (issue #10017).
    """
    deadline = time.monotonic() + timeout_s
    while alive(pid):
        if time.monotonic() >= deadline:
            return False
        time.sleep(0.01)
    return True


def _assert_wrapper_reaped(
    wrapper_pid: int, teardown: list[str], *, timeout_s: float = 5.0
) -> None:
    """The wrapper did not outlive the teardown; a survivor is reported with
    what the kernel still says about it and what ``reap`` did to its group."""
    assert _gone(wrapper_pid, timeout_s), (
        f"the wrapper outlived the test -- {describe(wrapper_pid)}; "
        f"teardown: {'; '.join(teardown)}"
    )
    group = f"wrapper group {wrapper_pid}"
    assert f"{group}: SIGKILL sent" in teardown or f"{group}: ESRCH" in teardown, (
        teardown
    )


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
    _assert_wrapper_reaped(wrapper_pid, run.teardown)
    assert f"driver group {run.driver.pid}: SIGKILL sent" in run.teardown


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
    _assert_wrapper_reaped(wrapper_pid, run.teardown)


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
    _assert_wrapper_reaped(wrapper_pid, run.teardown)


def _fake_procfs(tmp_path: Path, state: str, *, comm: str = "bash") -> None:
    """A procfs tree holding one task in the scheduler ``state``."""
    pid = _FAKE_PID
    task = tmp_path / str(pid)
    task.mkdir()
    (task / "stat").write_text(
        f"{pid} ({comm}) {state} 1 {pid} {pid} 0 -1 4194560 1 0 0 0 0 0 0 0 0 0 0 0 1\n"
    )


@pytest.mark.parametrize(
    ("state", "expected"),
    [("R", True), ("S", True), ("D", True), ("T", True), ("Z", False), ("X", False)],
)
def test_alive_reads_a_zombie_being_collected_as_gone(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, state: str, expected: bool
) -> None:
    """``X`` is what procfs reports for a zombie between its reaper claiming
    it and letting go of it (issue #10017): dead like ``Z`` and never to run
    again, so a liveness check must not report it as a survivor."""
    _fake_procfs(tmp_path, state)
    monkeypatch.setattr(_openroad_driver_support, "_PROCFS", tmp_path)
    assert alive(_FAKE_PID) is expected


def test_gone_trusts_the_first_gone_reading(monkeypatch: pytest.MonkeyPatch) -> None:
    """A wrapper its reaper collects between two polls reads ``Z`` and then
    ``X`` (issue #10017): once read gone it is gone, and a second look calls
    the collected zombie a survivor."""
    readings = iter([False, True])
    polls: list[int | None] = []

    def alive_once(pid: int | None) -> bool:
        polls.append(pid)
        return next(readings)

    monkeypatch.setitem(globals(), "alive", alive_once)
    assert _gone(_FAKE_PID, timeout_s=0)
    assert polls == [_FAKE_PID]


def test_survivor_report_names_the_task_and_the_kills(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A failed group signal leaves the survivor and signal outcome visible."""
    _fake_procfs(tmp_path, "S", comm="wrapper(old)")
    monkeypatch.setattr(_openroad_driver_support, "_PROCFS", tmp_path)
    outcome = f"wrapper group {_FAKE_PID}: EPERM"
    with pytest.raises(AssertionError, match="the wrapper outlived the test") as failed:
        _assert_wrapper_reaped(_FAKE_PID, [outcome], timeout_s=0)
    report = str(failed.value)
    assert (
        f"pid {_FAKE_PID} (wrapper(old)): state S, ppid 1, "
        f"pgrp {_FAKE_PID}, session {_FAKE_PID}"
    ) in report
    assert outcome in report
    assert describe(_NO_SUCH_PID) == f"pid {_NO_SUCH_PID}: ENOENT"
    assert describe(None) == "no pid"


def test_reap_accepts_an_already_empty_wrapper_group() -> None:
    outcome = DriverRun._kill_group(_NO_SUCH_PID, "wrapper group")
    assert outcome == f"wrapper group {_NO_SUCH_PID}: ESRCH"
    _assert_wrapper_reaped(_NO_SUCH_PID, [outcome], timeout_s=0)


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
