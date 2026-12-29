"""A fleet launcher lives no longer than its client (issue #11158).

Real processes throughout: a fake ``batch-fleet-provision.sh`` that starts a
grandchild, a fake ``aws`` on ``PATH``, and, for the signal cases, a real
``klt sim`` client that is signalled or killed while its launchers run. Each
launcher records its own pid and its grandchild's, and "nothing survived"
means neither is still running.
"""

from __future__ import annotations

import errno
import json
import os
import signal
import subprocess
import threading
import time
from types import SimpleNamespace

import pytest

from helpers import batch_launch_harness as harness
from helpers.batch_launch_harness import (
    GRACE_S,
    WAIT_S,
    _assert_launchers_end,
    _assert_no_later_launch,
    _Client,
    _Fleet,
    _is_gone,
    _launchers_up,
    _proc_state,
    _run,
    _wait_for,
)
from klayout_tools import sim_batch_launch_process as launch_process
from klayout_tools import sim_batch_launch_supervisor as supervisor
from klayout_tools.sim_batch_observer import launch_phase

pytestmark = pytest.mark.skipif(os.name != "posix", reason="process groups")

fleet, lifeline = harness.fleet, harness.lifeline  # its fixtures


@pytest.mark.parametrize("signum", [signal.SIGTERM, signal.SIGINT])
def test_signalled_single_job_client_ends_its_launcher(fleet, signum):
    args = [fleet.request(), "--backend", "batch", "--format", "json"]
    client = _Client(fleet, args)
    _launchers_up(client, fleet, 1)
    client.process.send_signal(signum)  # the client alone, not its group
    code, out, err = client.finish()

    [job_id] = fleet.launches()
    assert code == 1, err
    assert "batch_client_interrupted" in out + err
    assert job_id in err
    assert "Traceback" not in err
    _assert_launchers_end(fleet)
    # SIGTERM came first, so the launcher's own exit handler ran.
    assert fleet.exit_traps() == [job_id]
    _assert_no_later_launch(fleet, [job_id])


@pytest.mark.parametrize("whole_group", [False, True])
def test_killed_client_takes_its_launcher_with_it(fleet, whole_group):
    client = _Client(fleet, [fleet.request(), "--backend", "batch"])
    _launchers_up(client, fleet, 1)
    if whole_group:
        os.killpg(client.process.pid, signal.SIGKILL)
    else:
        client.process.kill()
    client.finish()

    _assert_launchers_end(fleet)
    _wait_for(lambda: fleet.exit_traps() == fleet.launches(), "the exit handler")


def test_launcher_ignoring_sigterm_is_killed_after_the_grace(fleet):
    client = _Client(fleet, [fleet.request(), "--backend", "batch"], mode="stubborn")
    _launchers_up(client, fleet, 1)
    signalled = time.monotonic()
    client.process.send_signal(signal.SIGTERM)
    code, _, err = client.finish()

    assert code == 1, err
    assert time.monotonic() - signalled >= GRACE_S
    _assert_launchers_end(fleet)


def test_interrupt_during_capacity_backoff_launches_nothing_more(fleet):
    args = [fleet.request(), "--backend", "batch", "--format", "json"]
    client = _Client(fleet, [*args, "--wait-for-capacity", "600"], mode="refuse")
    client.running_until(
        lambda: "waiting for capacity" in client.stderr.read_text(), "a refusal"
    )
    client.process.send_signal(signal.SIGTERM)
    code, out, err = client.finish()

    assert code == 1, err
    assert "batch_client_interrupted" in out + err
    assert fleet.launches()[0] in err
    assert "Traceback" not in err
    _assert_no_later_launch(fleet, fleet.launches())


def test_interrupted_sharded_run_ends_every_launcher(fleet):
    request = fleet.request(
        corners={"temperature_c": [-40, 27, 125]}, remote={"hosts": 3}
    )
    out_dir = str(fleet.root / "out")
    client = _Client(fleet, [request, "-o", out_dir, "--format", "json"])
    # Two spawn slots: the third shard is queued behind the two launchers.
    _launchers_up(client, fleet, 2)
    client.process.send_signal(signal.SIGTERM)
    code, out, err = client.finish()

    launched = fleet.launches()
    assert code != 0 and len(launched) == 2, err
    for job_id in launched:
        assert job_id in err
    assert "its launcher was not started" in err
    assert "Traceback" not in err
    assert len(json.loads(out)["corners"]) == 3
    _assert_launchers_end(fleet)
    _assert_no_later_launch(fleet, launched)
    shard_map = json.loads((fleet.root / "out" / "batch-shards.json").read_text())
    states = [shard["state"] for shard in shard_map["shards"]]
    # The queued shard is still known to be unlaunched, so --resume launches it.
    assert sorted(states) == ["launching", "launching", "submitted"]


@pytest.mark.parametrize("signum", [signal.SIGTERM, signal.SIGINT])
def test_interrupted_batch_set_reports_and_ends_every_launcher(fleet, signum):
    requests = [fleet.request(name) for name in ("a", "b", "c")]
    args = ["--batch-set", *requests, "--max-in-flight", "3"]
    client = _Client(fleet, [*args, "-o", str(fleet.root / "out"), "--format", "json"])
    _launchers_up(client, fleet, 2)
    client.process.send_signal(signum)
    code, out, err = client.finish()

    launched = fleet.launches()
    assert code != 0 and len(launched) == 2, err
    report = json.loads(out)
    assert [r["error"]["code"] for r in report["requests"]] == ["set_interrupted"] * 3
    for job_id in launched:
        assert job_id in err
    assert "Traceback" not in err
    _assert_launchers_end(fleet)
    _assert_no_later_launch(fleet, launched)


def test_interrupted_submit_only_names_the_job(fleet):
    args = [fleet.request(), "--backend", "batch", "--submit-only"]
    client = _Client(fleet, [*args, "-o", str(fleet.root / "out")])
    _launchers_up(client, fleet, 1)
    client.process.send_signal(signal.SIGTERM)
    code, out, err = client.finish()

    assert code == 1, err
    assert fleet.launches()[0] in err and "Traceback" not in err
    _assert_launchers_end(fleet)


@pytest.mark.parametrize("launched", [True, False])
def test_a_frozen_client_outlives_its_wait_is_ended_and_reported(fleet, launched):
    client = _Client(fleet, [fleet.request(), "--backend", "batch", "--format", "json"])
    if launched:
        _launchers_up(client, fleet, 1)
    client.process.send_signal(signal.SIGSTOP)  # frozen: it never ends a launcher
    with pytest.raises(subprocess.TimeoutExpired) as caught:
        client.finish(timeout_s=0.5)

    report = str(caught.value)
    assert "timed out after 0.5 seconds" in report
    assert f"client pid {client.process.pid} running (T)" in report
    assert "client reaped with code -9" in report
    assert client.process.returncode == -signal.SIGKILL
    if not launched:
        assert "no launcher recorded its pids" in report
        return
    [job_id] = fleet.launches()
    [launcher, sleeper] = fleet.running()[job_id]
    assert f"{job_id}: pid {launcher} running" in report
    assert f"pid {sleeper} running" in report
    assert f"submitting to s3://<bucket>/jobs/{job_id}" in report
    assert "every recorded launcher is gone" in report
    assert all(_is_gone(pid) for pid in (launcher, sleeper))


def test_an_unreadable_client_stream_leaves_the_timeout_as_it_was(fleet):
    client = _Client(fleet, [fleet.request(), "--backend", "batch", "--format", "json"])
    _launchers_up(client, fleet, 1)
    client.process.send_signal(signal.SIGSTOP)
    client.stderr = fleet.root  # a directory: the capture cannot be read
    with pytest.raises(subprocess.TimeoutExpired) as caught:
        client.finish(timeout_s=0.5)

    assert (
        type(caught.value) is subprocess.TimeoutExpired
        and caught.value.__cause__ is None
    )
    assert "timed out after 0.5 seconds" in str(caught.value)
    assert "launchers at the deadline" not in str(caught.value)
    assert client.process.returncode == -signal.SIGKILL
    _assert_launchers_end(fleet)


_NO_PID = 999_999_999  # above any pid_max, so it names no process


def _stalled_report(fleet, monkeypatch, readings: list[str]) -> str:
    """The report on a stalled client with one recorded launcher pid, which
    reads ``readings`` in turn and ``gone`` from then on."""
    script, real = iter(readings), harness._proc_state
    monkeypatch.setattr(
        harness,
        "_proc_state",
        lambda pid: next(script, "gone") if pid == _NO_PID else real(pid),
    )
    (fleet.root / "pids.job-1").write_text(str(_NO_PID))
    client = _Client.__new__(_Client)  # a stand-in: no ``klt sim`` behind it
    client.fleet = fleet
    client.stdout = client.stderr = fleet.root / "client.out"
    client.stdout.touch()
    client.process = subprocess.Popen(["sleep", "300"], start_new_session=True)
    with pytest.raises(subprocess.TimeoutExpired) as caught:
        client.finish(timeout_s=0.0)
    return str(caught.value)


# Wherever among the readings the launcher's exit lands, it is waited for,
# though the client's own wait was zero, and never listed as left over.
@pytest.mark.parametrize("alive_readings", range(1, 7))
def test_an_exiting_launcher_is_waited_for_not_listed_as_left(
    fleet, monkeypatch, alive_readings
):
    readings = ["running (R)"] * alive_readings
    report = _stalled_report(fleet, monkeypatch, readings)

    assert report.endswith(
        "client reaped with code -9;\nevery recorded launcher is gone"
    )


def test_a_launcher_outlasting_the_wait_is_named_with_its_state(fleet, monkeypatch):
    monkeypatch.setattr(harness, "WAIT_S", 0.0)
    # One reading at the deadline and one after SIGKILL: a second one there to
    # describe the pid would answer ``gone``.
    report = _stalled_report(fleet, monkeypatch, ["running (D)"] * 2)

    assert report.endswith(f"client reaped with code -9;\npid {_NO_PID} running (D)")


def test_launcher_progress_names_each_pid_or_why_it_cannot(fleet):
    live = subprocess.Popen(["sleep", "300"])
    dead = subprocess.Popen(["true"])
    _wait_for(lambda: _proc_state(dead.pid) == "zombie", "the exited process")
    (fleet.root / "pids.job-1").write_text(f"{live.pid} {dead.pid}")
    [line] = fleet.progress()
    assert line.startswith(f"job-1: pid {live.pid} running (")
    assert line.endswith(f", pid {dead.pid} zombie")
    live.kill()
    live.wait()
    dead.wait()
    assert fleet.progress() == [f"job-1: pid {live.pid} gone, pid {dead.pid} gone"]
    (fleet.root / "pids.job-1").write_text("half wr")
    assert fleet.progress() == [
        "launcher state unavailable: invalid literal for int() with base 10: 'half'"
    ]


# The launcher was not read as gone, and has exited by the time it is killed.
def test_fleet_teardown_kills_past_a_pid_gone_at_the_kill(tmp_path, monkeypatch):
    teardown = harness.fleet._get_wrapped_function()(tmp_path)
    fake = next(teardown)
    sleeper = subprocess.Popen(["sleep", "300"])
    (fake.root / "pids.job-1").write_text(f"{_NO_PID} {sleeper.pid}")
    monkeypatch.setattr(harness, "_proc_state", lambda pid: "unknown")
    try:
        assert next(teardown, None) is None
        assert sleeper.wait(timeout=WAIT_S) == -signal.SIGKILL
    finally:
        sleeper.kill()
        sleeper.wait()


def test_fleet_teardown_lets_a_permission_error_through(tmp_path, monkeypatch):
    def refuse(pid, signum):
        raise PermissionError(errno.EPERM, "not ours")

    teardown = harness.fleet._get_wrapped_function()(tmp_path)
    (next(teardown).root / "pids.job-1").write_text(str(_NO_PID))
    monkeypatch.setattr(harness, "os", SimpleNamespace(kill=refuse))
    with pytest.raises(PermissionError):
        next(teardown)


def _stub_probes(monkeypatch, signal_0: list, stat) -> None:
    """Make signal 0 raise ``signal_0`` in turn (``None``: it answers) and the
    ``/proc`` read return ``stat``, or raise it."""
    answers = iter(signal_0)

    def kill(pid, signum):
        error = next(answers)
        if error is not None:
            raise error

    def read_text():
        if isinstance(stat, str):
            return stat
        raise stat

    monkeypatch.setattr(harness, "os", SimpleNamespace(kill=kill))
    monkeypatch.setattr(
        harness, "Path", lambda path: SimpleNamespace(read_text=read_text)
    )


# ``/proc/<pid>/stat`` fails with ENOENT once reaped, ESRCH if opened just before.
@pytest.mark.parametrize("read_error", [FileNotFoundError, ProcessLookupError])
@pytest.mark.parametrize(
    "second_answer, state",
    [(ProcessLookupError, "gone"), (None, "unknown"), (PermissionError, "unknown")],
)
def test_a_failed_stat_read_asks_the_process_again(
    monkeypatch, read_error, second_answer, state
):
    _stub_probes(monkeypatch, [None, second_answer], read_error)

    assert _proc_state(_NO_PID) == state


@pytest.mark.parametrize(
    "kernel_state, state",
    [("X", "gone"), ("Z", "zombie"), ("S", "running (S)")],
)
def test_proc_state_reads_the_kernel_state(monkeypatch, kernel_state, state):
    _stub_probes(monkeypatch, [None], f"1 (a) b) {kernel_state} 0")

    assert _proc_state(_NO_PID) == state


@pytest.mark.parametrize(
    "mode, code, out, err",
    [
        ("ok", 0, "out job-1\n", "err job-1\n"),
        ("flood", 0, "x" * 300000, ""),
    ],
)
def test_finished_launcher_reports_its_output(fleet, mode, code, out, err):
    result = _run(fleet, mode)
    assert (result.returncode, result.stdout, result.stderr) == (code, out, err)
    assert result.args == fleet.argv()


def test_refusing_launcher_keeps_its_exit_status(fleet):
    result = _run(fleet, "refuse")
    assert result.returncode == 75
    assert "no capacity" in result.stderr


def test_missing_launcher_is_a_spawn_error(fleet):
    argv = [str(fleet.root / "absent.sh"), "launch", "--job", "job-1"]
    with pytest.raises(FileNotFoundError):
        launch_process.run(argv, 30.0, None)


def test_launch_timeout_ends_the_whole_group(fleet, monkeypatch):
    monkeypatch.setattr(launch_process, "TERM_GRACE_S", GRACE_S)
    with pytest.raises(subprocess.TimeoutExpired) as caught:
        _run(fleet, "hang", timeout_s=2.0)
    assert caught.value.cmd == fleet.argv()
    _assert_launchers_end(fleet)
    assert fleet.exit_traps() == ["job-1"]


def test_a_launcher_never_started_leaves_its_phase_unlaunched():
    phases: list[str] = []
    with pytest.raises(launch_process.LaunchNotStarted):
        with launch_phase(phases.append):
            raise launch_process.LaunchNotStarted("x", job_id="j", signum=15)
    assert phases == ["launching", "launch_skipped"]


# --------------------------------------------------------------------------- #
# The supervisor itself, run in this process
# --------------------------------------------------------------------------- #


def _when_up(fleet: _Fleet, action) -> threading.Thread:
    def wait_then_act() -> None:
        _wait_for(fleet.running, "the launcher")
        action()

    thread = threading.Thread(target=wait_then_act)
    thread.start()
    return thread


def test_supervisor_relays_a_finished_launcher(fleet, lifeline, monkeypatch, capfd):
    monkeypatch.setenv("FAKE_MODE", "ok")
    assert supervisor.supervise(lifeline[0], GRACE_S, fleet.argv()) == "done 0"
    assert capfd.readouterr() == ("out job-1\n", "err job-1\n")


def test_supervisor_starts_nothing_for_a_client_already_gone(fleet, lifeline):
    read_fd, close = lifeline
    close()
    assert supervisor.supervise(read_fd, GRACE_S, fleet.argv()) == "not-started"
    assert fleet.launches() == []


@pytest.mark.parametrize("stop", ["lifeline", "signal"])
def test_supervisor_starts_nothing_withdrawn_just_before_the_spawn(
    fleet, lifeline, monkeypatch, stop
):
    """The stop lands after every check the supervisor itself can make and
    before the launcher exists."""
    read_fd, close = lifeline
    spawn = subprocess.Popen

    def stopped_first(*args, **kwargs):
        if stop == "lifeline":
            close()
        else:
            os.kill(os.getpid(), signal.SIGTERM)
        return spawn(*args, **kwargs)

    monkeypatch.setattr(supervisor.subprocess, "Popen", stopped_first)
    assert supervisor.supervise(read_fd, GRACE_S, fleet.argv()) == "not-started"
    assert fleet.launches() == []


def test_supervisor_reports_a_spawn_error(fleet, lifeline):
    argv = [str(fleet.root / "absent.sh")]
    status = supervisor.supervise(lifeline[0], GRACE_S, argv)
    assert status == f"error {errno.ENOENT}"


@pytest.mark.parametrize("mode", ["hang", "stubborn"])
def test_supervisor_ends_the_group_when_the_lifeline_closes(
    fleet, lifeline, monkeypatch, mode
):
    monkeypatch.setenv("FAKE_MODE", mode)
    read_fd, close = lifeline
    closer = _when_up(fleet, close)
    assert supervisor.supervise(read_fd, GRACE_S, fleet.argv()) == "stopped"
    closer.join()
    _assert_launchers_end(fleet)


def test_supervisor_ends_the_group_when_signalled_itself(fleet, lifeline, capfd):
    signaller = _when_up(fleet, lambda: os.kill(os.getpid(), signal.SIGHUP))
    assert supervisor.supervise(lifeline[0], GRACE_S, fleet.argv()) == "stopped"
    signaller.join()
    _assert_launchers_end(fleet)
    assert capfd.readouterr().out == "released\n"


def test_supervisor_drains_a_launcher_whose_client_cannot_read(
    fleet, lifeline, monkeypatch
):
    monkeypatch.setenv("FAKE_MODE", "flood")
    read_end, broken = os.pipe()
    os.close(read_end)
    saved = os.dup(1)
    os.dup2(broken, 1)
    try:
        status = supervisor.supervise(lifeline[0], GRACE_S, fleet.argv())
    finally:
        os.dup2(saved, 1)
        os.close(saved)
        os.close(broken)
    assert status == "done 0"
