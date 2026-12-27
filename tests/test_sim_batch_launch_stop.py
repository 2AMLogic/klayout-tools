"""Withdrawn launches, left-behind children and the end of a stop (issue
#11158), on the fake fleet of ``test_sim_batch_launch_process``.
"""

from __future__ import annotations

import os
import signal
import threading
import time
from pathlib import Path

import pytest

import test_sim_batch_launch_process as fake_fleet
from klayout_tools import sim_batch as sb
from klayout_tools import sim_batch_launch_process as launch_process
from klayout_tools import sim_batch_launch_supervisor as supervisor
from klayout_tools.sim_set import run_sim_set
from test_sim_batch_capacity_retry import _NO_CAPACITY
from test_sim_batch_launch_process import (
    GRACE_S,
    WAIT_S,
    _assert_launchers_end,
    _run,
)
from test_sim_decks_batch_split import _request, _staged_ids
from test_sim_decks_batch_split import _run as _run_decks
from test_sim_decks_split_capacity import _fleet

pytestmark = pytest.mark.skipif(os.name != "posix", reason="process groups")

fleet, lifeline = fake_fleet.fleet, fake_fleet.lifeline  # its fixtures


@pytest.mark.parametrize("mode", ["orphan", "orphan-stubborn"])
def test_a_child_left_behind_is_gone_when_the_launch_is_reported(
    fleet, monkeypatch, mode
):
    monkeypatch.setattr(launch_process, "TERM_GRACE_S", GRACE_S)
    started = time.monotonic()
    assert _run(fleet, mode).returncode == 0
    if mode == "orphan-stubborn":
        assert time.monotonic() - started >= GRACE_S
    _assert_launchers_end(fleet)


def test_admission_refuses_a_cut_lifeline_or_a_signal(lifeline):
    """``_admit`` itself: in a real launch it runs in the forked child."""
    read_fd, close = lifeline
    assert supervisor._admit(read_fd, []) is None
    with pytest.raises(RuntimeError, match="withdrawn"):
        supervisor._admit(read_fd, [signal.SIGTERM])
    close()
    with pytest.raises(RuntimeError, match="withdrawn"):
        supervisor._admit(read_fd, [])


def test_a_second_batch_set_runs_and_the_interrupted_one_stays_stopped(tmp_path):
    paths = [str(tmp_path / f"{name}.json") for name in ("a", "b")]
    for path in paths:
        Path(path).write_text("{}")
    release, finished = threading.Event(), threading.Event()
    stale: list[bool] = []

    def interrupted_run(path, **kwargs):
        os.kill(os.getpid(), signal.SIGINT)
        assert release.wait(WAIT_S)  # outlives its interrupted run
        stale.append(launch_process.stop_requested())
        finished.set()
        return {"status": "pass"}

    first = run_sim_set(paths, run=interrupted_run, max_in_flight=1)
    codes = [entry["error"]["code"] for entry in first["requests"]]
    assert codes == ["set_interrupted"] * 2

    def healthy_run(path, **kwargs):
        release.set()  # the old worker looks while the new run is live
        assert finished.wait(WAIT_S)
        assert not launch_process.stop_requested()
        return {"status": "pass"}

    # A regression hangs the second set, so a second signal ends the wait.
    watchdog = threading.Timer(WAIT_S, os.kill, (os.getpid(), signal.SIGINT))
    watchdog.start()
    try:
        second = run_sim_set(paths, run=healthy_run, max_in_flight=1)
    finally:
        watchdog.cancel()
    assert [entry["status"] for entry in second["requests"]] == ["pass", "pass"]
    assert stale == [True]


def test_no_launcher_starts_after_a_stop(fleet):
    with launch_process.stop_scope():
        launch_process.stop_launchers(signal.SIGTERM)
        with pytest.raises(launch_process.LaunchNotStarted, match="job-1"):
            _run(fleet, "ok")
    assert fleet.launches() == []
    assert _run(fleet, "ok").returncode == 0  # the stop ended with its run


def test_a_handled_signal_ends_the_split_deck_retry_backoff(tmp_path, monkeypatch):
    decks, clock = _fleet(monkeypatch)
    request = _request(tmp_path, count=2, max_units_per_job=1)
    decks.launcher.refuse = lambda job, attempt: (
        _NO_CAPACITY if "d0" in _staged_ids(decks.specs[job]) else None
    )

    def terminate_while_asleep(seconds):
        clock.sleep(seconds)
        signal.raise_signal(signal.SIGTERM)

    # The only wait here is the backoff before the retry pass.
    monkeypatch.setattr(sb.time, "sleep", terminate_while_asleep)
    remote = _run_decks(tmp_path, request)["environment"]["remote"]
    assert clock.sleeps == [1.0]  # one slice, not the whole backoff
    assert remote["interrupted"]
    assert remote["capacity_retry_passes"] == {"0": 0, "1": 0}
    assert list(decks.launcher.attempts.values()) == [1, 1]


def test_an_interrupted_job_is_named_on_stderr_once(capsys):
    stopped = launch_process.BatchClientInterrupted(
        "client terminated by SIGINT", job_id="job-1", signum=signal.SIGINT
    )
    launch_process.report_interrupt("job-1", stopped)  # by the launch wrapper
    launch_process.report_interrupt("job-1", stopped)  # by its shard
    assert capsys.readouterr().err.count("client terminated") == 1
