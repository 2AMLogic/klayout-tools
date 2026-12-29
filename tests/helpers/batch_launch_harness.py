"""The fake fleet and the real ``klt sim`` client of the fleet-launcher tests
(issue #11158), shared by the ``test_sim_batch_launch_*`` modules.

Real processes throughout: a fake ``batch-fleet-provision.sh`` that starts a
grandchild, a fake ``aws`` on ``PATH`` and a client in a process group of its
own. Each launcher records its own pid and its grandchild's.
"""

from __future__ import annotations

import contextlib
import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest

from helpers.batch_aws_shim import SCRIPT as _AWS
from helpers.batch_status_fakes import NO_INSTANCES
from klayout_tools import sim_batch_launch_process as launch_process

#: What a test waits, at most, for a process to appear or go away.
WAIT_S = 30.0
#: The grace the tests' clients give a launcher between SIGTERM and SIGKILL.
GRACE_S = 2.0
#: Characters at the end of each captured client stream a stall report shows.
_TAIL_CHARS = 2000
#: The :func:`_proc_state` readings of a process that has exited.
_ENDED = ("gone", "zombie")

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
            _sigkill(pid)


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


def _wait_for(condition, what: str) -> None:
    deadline = time.monotonic() + WAIT_S
    while not condition():
        assert time.monotonic() < deadline, f"timed out waiting for {what}"
        time.sleep(0.05)


def _proc_state(pid: int) -> str:
    """``gone``, ``zombie``, ``running (<kernel state>)`` or ``unknown``."""
    try:
        os.kill(pid, 0)
        try:  # a zombie still answers signal 0, but is not running
            stat = Path(f"/proc/{pid}/stat").read_text()
        except OSError:
            # Reaped since the probe, or /proc unreadable: asking again tells.
            os.kill(pid, 0)
            return "unknown"
    except ProcessLookupError:
        return "gone"
    except OSError:
        return "unknown"
    state = stat.rsplit(")", 1)[1].split()[0]
    if state == "X":  # dead: reaped, on its way out of the process table
        return "gone"
    return "zombie" if state == "Z" else f"running ({state})"


def _is_gone(pid: int) -> bool:
    return _proc_state(pid) in _ENDED


def _sigkill(pid: int) -> None:
    """SIGKILL ``pid``, which may exit at any moment before the signal."""
    with contextlib.suppress(ProcessLookupError):
        os.kill(pid, signal.SIGKILL)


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
            left = self._force_exit()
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

    def _force_exit(self) -> str:
        """SIGKILL the client's group and reap it, then every recorded
        launcher; what is left once that is done. The launchers get ``WAIT_S``
        to exit, however short the wait for the client was."""
        _kill_group(self.process)
        code = self.process.wait()
        recorded, _ = self.fleet.recorded()
        pids = [pid for group in recorded.values() for pid in group]
        for pid in pids:
            _sigkill(pid)
        deadline = time.monotonic() + WAIT_S
        while True:
            # One reading per pid both filters and describes it: a launcher
            # can exit between two.
            left = [
                f"pid {pid} {state}"
                for pid in pids
                if (state := _proc_state(pid)) not in _ENDED
            ]
            if not left or time.monotonic() >= deadline:
                break
            time.sleep(0.05)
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


def _run(fleet: _Fleet, mode: str, timeout_s: float = 30.0):
    return launch_process.run(fleet.argv(), timeout_s, fleet.env(mode))
