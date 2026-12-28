"""A fleet launcher lives no longer than its client (issue #11158).

Real processes throughout: a fake ``batch-fleet-provision.sh`` that starts a
grandchild, a fake ``aws`` on ``PATH``, and, for the signal cases, a real
``klt sim`` client that is signalled or killed while its launchers run. Each
launcher records its own pid and its grandchild's, and "nothing survived"
means neither is still running.
"""

from __future__ import annotations

import contextlib
import errno
import json
import os
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

from helpers.batch_aws_shim import SCRIPT as _AWS
from helpers.batch_status_fakes import NO_INSTANCES
from klayout_tools import sim_batch_launch_process as launch_process
from klayout_tools import sim_batch_launch_supervisor as supervisor
from klayout_tools.sim_batch_observer import launch_phase

pytestmark = pytest.mark.skipif(os.name != "posix", reason="process groups")

#: What a test waits, at most, for a process to appear or go away.
WAIT_S = 30.0
#: The grace the tests' clients give a launcher between SIGTERM and SIGKILL.
GRACE_S = 2.0
#: Characters at the end of each captured client stream a stall report shows.
_TAIL_CHARS = 2000

_LAUNCHER = """#!/usr/bin/env bash
if [ "$1" = status ]; then cat "$FAKE_DIR/inventory.json"; exit; fi
job=""
while [ $# -gt 0 ]; do [ "$1" = --job ] && job="$2"; shift; done
echo "$job" >> "$FAKE_DIR/launches"
case "${FAKE_MODE:-hang}" in
    ok) echo "out $job"; echo "err $job" >&2; exit 0 ;;
    orphan*)  # a child that closes both capture streams and outlives its leader
        [ "$FAKE_MODE" = orphan-stubborn ] && trap '' TERM
        sleep 300 </dev/null >/dev/null 2>&1 &
        echo $$ $! > "$FAKE_DIR/pids.$job"
        exit 0 ;;
    flood) head -c 300000 /dev/zero | tr '\\0' x; exit 0 ;;
    refuse)
        echo "error: no capacity in any of the 30 pools after 3 attempt(s) -- this" \\
            "is the capacity-refusal case, and it is now visible instead of silent" >&2
        exit 75 ;;
    stubborn) trap '' TERM ;;
    *) trap 'echo released; echo "$job" >> "$FAKE_DIR/exit-traps"' EXIT ;;
esac
( sleep 300 ) &
echo $$ $! > "$FAKE_DIR/tmp.$$" && mv "$FAKE_DIR/tmp.$$" "$FAKE_DIR/pids.$job"
wait
"""

_CLIENT = """
import sys, threading
from klayout_tools import sim_batch, sim_batch_launch_process
sim_batch_launch_process.TERM_GRACE_S = float(sys.argv[1])
sim_batch._SPAWN_SEMAPHORE = threading.BoundedSemaphore(2)
from klayout_tools.cli import main
sys.exit(main(sys.argv[2:]))
"""


class _Fleet:
    """The fake fleet under one temporary directory."""

    def __init__(self, root: Path) -> None:
        self.root = root
        (root / "bin").mkdir()
        self.script = self._executable(root / "batch-fleet-provision.sh", _LAUNCHER)
        self._executable(root / "bin" / "aws", _AWS)
        (root / "inventory.json").write_text(NO_INSTANCES)

    @staticmethod
    def _executable(path: Path, text: str) -> str:
        path.write_text(text)
        path.chmod(0o755)
        return str(path)

    def env(self, mode: str) -> dict[str, str]:
        env = {
            key: value
            for key, value in os.environ.items()
            if not key.startswith("KLT_")
        }
        env["PATH"] = f"{self.root / 'bin'}{os.pathsep}{env['PATH']}"
        env["FAKE_DIR"] = str(self.root)
        env["FAKE_MODE"] = mode
        return env

    def argv(self, job_id: str = "job-1") -> list[str]:
        return [self.script, "launch", "--job", job_id, "--apply"]

    def launches(self) -> list[str]:
        log = self.root / "launches"
        return log.read_text().split() if log.exists() else []

    def running(self) -> dict[str, list[int]]:
        """Job id -> the pids its launcher recorded (itself, its grandchild)."""
        return {
            path.name.removeprefix("pids."): [int(p) for p in path.read_text().split()]
            for path in self.root.glob("pids.*")
        }

    def recorded(self) -> tuple[dict[str, list[int]], str | None]:
        """:meth:`running`, or no launchers and why their records cannot be
        read."""
        try:
            return self.running(), None
        except (OSError, ValueError) as exc:
            return {}, f"launcher state unavailable: {exc}"

    def progress(self) -> list[str]:
        """One line per recorded launcher: the state of each pid it recorded,
        or why that cannot be read."""
        recorded, problem = self.recorded()
        if problem is not None:
            return [problem]
        return [
            f"{job_id}: " + ", ".join(f"pid {pid} {_proc_state(pid)}" for pid in pids)
            for job_id, pids in recorded.items()
        ]

    def exit_traps(self) -> list[str]:
        log = self.root / "exit-traps"
        return sorted(log.read_text().split()) if log.exists() else []

    def request(self, name: str = "request", **extra) -> str:
        (self.root / "body.spice").write_text("Vdd vdd 0 DC 1\nR1 vdd 0 1k\n")
        request = {
            "netlist": "body.spice",
            "analysis": {"kind": "tran", "args": "1n 1u"},
            "models": {"pdk": "sky130A"},
            "backend": "batch",
            "batch": {
                "bucket": "klt-test-bucket",
                "region": "us-east-1",
                "provision_script_path": self.script,
                "poll_interval_s": 0.1,
                "runner_version_check": "warn",
            },
        }
        for key, value in extra.items():
            if key == "batch":
                request["batch"].update(value)
            else:
                request[key] = value
        path = self.root / f"{name}.json"
        path.write_text(json.dumps(request))
        return str(path)


@pytest.fixture
def fleet(tmp_path):
    fake = _Fleet(tmp_path)
    yield fake
    recorded, _ = fake.recorded()
    for pids in recorded.values():  # a failed test must not leak sleepers
        for pid in pids:
            if not _is_gone(pid):
                os.kill(pid, signal.SIGKILL)


def _wait_for(condition, what: str) -> None:
    deadline = time.monotonic() + WAIT_S
    while not condition():
        assert time.monotonic() < deadline, f"timed out waiting for {what}"
        time.sleep(0.05)


def _proc_state(pid: int) -> str:
    """``gone``, ``zombie``, ``running (<kernel state>)`` or ``unknown``."""
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return "gone"
    except OSError:
        return "unknown"
    try:  # a zombie still answers signal 0, but is not running
        stat = Path(f"/proc/{pid}/stat").read_text()
    except OSError:
        return "unknown"
    state = stat.rsplit(")", 1)[1].split()[0]
    return "zombie" if state == "Z" else f"running ({state})"


def _is_gone(pid: int) -> bool:
    return _proc_state(pid) in ("gone", "zombie")


def _assert_launchers_end(fleet: _Fleet) -> None:
    recorded = fleet.running()
    assert recorded, "no launcher recorded its pids"
    for job_id, pids in recorded.items():
        for pid in pids:
            _wait_for(lambda p=pid: _is_gone(p), f"process {pid} of {job_id}")


class _ClientStalled(subprocess.TimeoutExpired):
    """The timeout :meth:`_Client.finish` ran into, then what the client had
    printed, what its launchers were doing at the deadline and what the
    forced exit left behind."""

    def __init__(self, timeout: subprocess.TimeoutExpired, report: str) -> None:
        super().__init__(timeout.cmd, timeout.timeout, timeout.output, timeout.stderr)
        self.original = timeout
        self.report = report

    def __str__(self) -> str:
        return f"{self.original}\n{self.report}"


class _Client:
    """A real ``klt sim`` process in a process group of its own."""

    def __init__(
        self, fleet: _Fleet, args: list[str], *, mode: str = "hang", grace=GRACE_S
    ) -> None:
        self.fleet = fleet
        self.stdout = fleet.root / "client.out"
        self.stderr = fleet.root / "client.err"
        with self.stdout.open("w") as out, self.stderr.open("w") as err:
            self.process = subprocess.Popen(
                [sys.executable, "-c", _CLIENT, str(grace), "sim", *args],
                cwd=fleet.root,
                env=fleet.env(mode),
                stdout=out,
                stderr=err,
                start_new_session=True,
            )

    def running_until(self, condition, what: str) -> None:
        def ready() -> bool:
            assert self.process.poll() is None, self.stderr.read_text()
            return condition()

        _wait_for(ready, what)

    def finish(self, timeout_s: float = WAIT_S) -> tuple[int, str, str]:
        """The client's exit code and captured output. A client still running
        after ``timeout_s`` is killed with its launchers and reaped, and the
        timeout is raised with what it had printed and what they were doing
        at the deadline; with none of that readable, as it was."""
        try:
            code = self.process.wait(timeout=timeout_s)
        except subprocess.TimeoutExpired as exc:
            at_deadline = None
            with contextlib.suppress(OSError):
                at_deadline = self._at_deadline()
            left = self._force_exit(timeout_s)
            if at_deadline is None:
                raise
            raise _ClientStalled(exc, f"{at_deadline}\n{left}") from exc
        finally:
            if self.process.poll() is None:
                _kill_group(self.process)
        return code, self.stdout.read_text(), self.stderr.read_text()

    def _at_deadline(self) -> str:
        """The client, its launchers and its output as they were when the
        wait ran out, read before anything is killed."""
        pid = self.process.pid
        return "\n".join(
            [
                f"client pid {pid} {_proc_state(pid)}; launchers at the deadline:",
                *(self.fleet.progress() or ["no launcher recorded its pids"]),
                f"client stdout (last {_TAIL_CHARS} characters):\n{_tail(self.stdout)}",
                f"client stderr (last {_TAIL_CHARS} characters):\n{_tail(self.stderr)}",
            ]
        )

    def _force_exit(self, timeout_s: float) -> str:
        """SIGKILL the client's group and reap it, then every recorded
        launcher; what is left once that is done."""
        _kill_group(self.process)
        code = self.process.wait()
        recorded, _ = self.fleet.recorded()
        pids = [pid for group in recorded.values() for pid in group]
        for pid in pids:
            with contextlib.suppress(ProcessLookupError):
                os.kill(pid, signal.SIGKILL)
        deadline = time.monotonic() + timeout_s
        while any(not _is_gone(pid) for pid in pids) and time.monotonic() < deadline:
            time.sleep(0.05)
        left = [f"pid {pid} {_proc_state(pid)}" for pid in pids if not _is_gone(pid)]
        return "\n".join(
            [
                f"after SIGKILL: client reaped with code {code};",
                *(left or ["every recorded launcher is gone"]),
            ]
        )


def _kill_group(process: subprocess.Popen) -> None:
    """SIGKILL a session-leading process with its whole group."""
    with contextlib.suppress(ProcessLookupError):
        os.killpg(process.pid, signal.SIGKILL)


def _tail(path: Path) -> str:
    """The last ``_TAIL_CHARS`` of a captured stream, saying how much was cut."""
    text = path.read_text(errors="replace")
    cut = len(text) - _TAIL_CHARS
    return f"[... {cut} more characters]\n{text[-_TAIL_CHARS:]}" if cut > 0 else text


def _launchers_up(client: _Client, fleet: _Fleet, count: int) -> None:
    client.running_until(lambda: len(fleet.running()) == count, f"{count} launcher(s)")


def _assert_no_later_launch(fleet: _Fleet, before: list[str]) -> None:
    time.sleep(0.5)
    assert fleet.launches() == before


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


def _run(fleet: _Fleet, mode: str, timeout_s: float = 30.0):
    return launch_process.run(fleet.argv(), timeout_s, fleet.env(mode))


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


@pytest.fixture
def lifeline(fleet, monkeypatch):
    """A lifeline pipe for an in-process supervisor, and the fake fleet's
    environment for the launcher it starts. ``close`` cuts the lifeline."""
    for key, value in fleet.env("hang").items():
        monkeypatch.setenv(key, value)
    handled = (signal.SIGINT, signal.SIGTERM, signal.SIGHUP)
    previous = {signum: signal.getsignal(signum) for signum in handled}
    read_fd, write_fd = os.pipe()
    write = os.fdopen(write_fd, "wb", buffering=0)
    yield read_fd, write.close
    write.close()
    os.close(read_fd)
    for signum, handler in previous.items():
        signal.signal(signum, handler)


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
