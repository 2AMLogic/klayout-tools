"""Launch a deck engine with the runner's lifetime on POSIX, and grade how
it ended."""

from __future__ import annotations

import hashlib
import os
import subprocess
import sys
from collections.abc import Mapping
from typing import Any, BinaryIO

# Run in a fresh interpreter before exec, since preexec_fn is unsafe in the
# runner's thread pool. The parent's launch-error pipe closes at exec, just as
# Popen's own does, so even a missing shebang interpreter remains a spawn error.
_EXEC_WITH_PARENT_DEATH = """
import ctypes
import os
import resource
import signal
import sys

parent, error_fd = map(int, sys.argv[1:3])
argv = sys.argv[3:]
os.set_inheritable(error_fd, False)
try:
    libc = ctypes.CDLL(None, use_errno=True)
    PR_SET_PDEATHSIG = 1
    if libc.prctl(PR_SET_PDEATHSIG, signal.SIGKILL, 0, 0, 0) != 0:
        errno = ctypes.get_errno()
        raise OSError(errno, os.strerror(errno))
    # The runner may have died between Popen and prctl.
    if os.getppid() != parent:
        os._exit(1)
    # Restore the signals Popen would reset before exec (Python ignores them).
    for name in ('SIGPIPE', 'SIGXFZ', 'SIGXFSZ'):
        if hasattr(signal, name):
            signal.signal(getattr(signal, name), signal.SIG_DFL)
    # What the kernel already holds against this process, and keeps across exec.
    peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    os.write(error_fd, f'{peak}\\n'.encode('ascii'))
    os.execvpe(argv[0], argv, os.environ)
except OSError as exc:
    os.write(error_fd, str(exc.errno).encode('ascii'))
    os._exit(127)
"""


def spawn_engine_process(
    argv: list[str],
    *,
    cwd: str,
    stdout: BinaryIO,
    stderr: BinaryIO,
    env: Mapping[str, str] | None = None,
) -> subprocess.Popen | _SupervisedEngine:
    """Start the engine with file-backed streams and a wait/kill handle.
    ``env`` is the engine's environment; ``None`` inherits this process's."""
    if sys.platform != "linux":
        if os.name == "posix":
            return _spawn_supervised(
                argv, cwd=cwd, stdout=stdout, stderr=stderr, env=env
            )
        return subprocess.Popen(argv, cwd=cwd, stdout=stdout, stderr=stderr, env=env)
    read_fd, write_fd = os.pipe()
    with os.fdopen(read_fd, "rb") as launch:
        try:
            process = subprocess.Popen(
                [
                    sys.executable,
                    "-I",
                    "-S",
                    "-c",
                    _EXEC_WITH_PARENT_DEATH,
                    str(os.getpid()),
                    str(write_fd),
                    *argv,
                ],
                cwd=cwd,
                stdout=stdout,
                stderr=stderr,
                pass_fds=(write_fd,),
                env=env,
            )
        finally:
            os.close(write_fd)
        # The caller can stop the engine only once it holds the handle.
        try:
            # The launcher's peak and a newline, then the errno of a failed
            # exec; the errno alone when it failed before reading its peak.
            peak, _, error = launch.read().rpartition(b"\n")
            if error:
                errno = int(error)
                raise OSError(errno, os.strerror(errno), argv[0])
            metered: Any = process
            metered._try_wait = _PeakRss(process.pid, _launch_peak_kib(peak))
        except BaseException:
            process.kill()
            process.wait()
            raise
        return process


def _launch_peak_kib(reported: bytes) -> int | None:
    """The peak RSS the launcher read for itself right before ``exec``, in the
    kernel's KiB; ``None`` when it exited without reporting one."""
    return int(reported) if reported else None


class _PeakRss:
    """Stands in for one Linux engine's ``Popen._try_wait``, the call every
    ``Popen.wait`` reaps through: the same reap made with ``os.wait4``, which
    also returns the kernel's peak RSS for that child alone (issue #12541).
    The timeout and cancellation of ``Popen.wait`` are untouched.

    The kernel starts a child's figure at the peak of the memory it was
    launched from, and keeps it across ``exec``: an engine that stays below
    this runner's memory reads as the runner's. ``floor`` is that starting
    figure in KiB, read by the launcher in the engine's own process right
    before ``exec``, and the figure is the engine's own only above it. This
    runner's ``RUSAGE_SELF`` is not that floor: it also holds the peak of
    whatever launched the runner, which the engine does not inherit. At or
    below the floor, or without one, ``bytes`` stays unset, as it does for a
    child reaped any other way, such as a ``poll`` that finds it gone."""

    def __init__(self, pid: int, floor: int | None) -> None:
        self._pid = pid
        self._floor = floor
        self.bytes: int | None = None

    def __call__(self, wait_flags: int) -> tuple[int, int]:
        try:
            pid, status, usage = os.wait4(self._pid, wait_flags)
        except ChildProcessError:  # as Popen does: the status is gone
            return self._pid, 0
        floor = self._floor
        if pid == self._pid and floor is not None and usage.ru_maxrss > floor:
            self.bytes = usage.ru_maxrss * 1024  # KiB on Linux
        return pid, status


def engine_peak_rss_bytes(process: Any) -> int | None:
    """Peak resident memory of the one engine ``process`` launched, once it
    is reaped; ``None`` where it is not known to be that engine's own. Known
    on Linux, where the engine is this runner's own child, for an engine
    that used more than the runner had (:class:`_PeakRss`). Elsewhere a
    supervisor stands between the two, or the platform reports nothing per
    child."""
    meter = getattr(process, "_try_wait", None)
    return meter.bytes if isinstance(meter, _PeakRss) else None


class EngineSpawn:
    """What one engine invocation produced: raw stream bytes (empty on a
    spawn failure), the exit code (``None`` when it never ran), whether the
    unit's timeout killed it, and the engine's own peak RSS where known
    (:func:`engine_peak_rss_bytes`)."""

    def __init__(
        self,
        *,
        stdout: bytes | None,
        stderr: bytes | None,
        exit_code: int | None,
        timed_out: bool,
        peak_rss_bytes: int | None = None,
    ) -> None:
        self.stdout = stdout or b""
        self.stderr = stderr or b""
        self.stdout_sha256 = (
            hashlib.sha256(stdout).hexdigest() if stdout is not None else None
        )
        self.stderr_sha256 = (
            hashlib.sha256(stderr).hexdigest() if stderr is not None else None
        )
        self.exit_code = exit_code
        self.timed_out = timed_out
        self.peak_rss_bytes = peak_rss_bytes


class _SupervisedEngine:
    """Closing the runner's pipe asks the supervisor to kill and reap its child."""

    def __init__(self, supervisor: subprocess.Popen, stop: BinaryIO) -> None:
        self._supervisor = supervisor
        self._stop = stop
        self._returncode: int | None = None

    def kill(self) -> None:
        self._stop.close()

    def wait(self, timeout: float | None = None) -> int:
        if self._returncode is None:
            code = self._supervisor.wait(timeout=timeout)
            self._stop.close()
            assert self._supervisor.stdout is not None
            with self._supervisor.stdout as status:
                # On orderly exit the supervisor reports the engine's actual
                # exit status, including negative signal numbers.
                self._returncode = code or int(status.readline())
        return self._returncode


def spawn_reducer_process(
    argv: list[str],
    *,
    cwd: str,
    stdout: BinaryIO,
    stderr: BinaryIO,
    env: Mapping[str, str] | None = None,
) -> subprocess.Popen | _SupervisedEngine:
    """Start a deck reducer (issue #12336) leading its own process group.

    The handle's ``kill``, a cancelling signal, the runner's death and the
    reducer's own exit each kill the whole group, so work a reducer delegated
    to children stops with it. A child that starts its own session escapes.
    Without POSIX process groups only the reducer itself is killed."""
    if os.name != "posix":
        return subprocess.Popen(argv, cwd=cwd, stdout=stdout, stderr=stderr, env=env)
    return _spawn_supervised(
        argv,
        cwd=cwd,
        stdout=stdout,
        stderr=stderr,
        env=env,
        own_group=True,
    )


def _spawn_supervised(
    argv: list[str],
    *,
    cwd: str,
    stdout: BinaryIO,
    stderr: BinaryIO,
    env: Mapping[str, str] | None = None,
    own_group: bool = False,
) -> _SupervisedEngine:
    read_fd, write_fd = os.pipe()
    stop = os.fdopen(write_fd, "wb")
    supervisor = None
    try:
        with os.fdopen(read_fd, "rb"):
            supervisor = subprocess.Popen(
                [
                    sys.executable,
                    "-I",
                    "-S",
                    __file__,
                    str(read_fd),
                    str(stdout.fileno()),
                    "group" if own_group else "child",
                    *argv,
                ],
                cwd=cwd,
                stdout=subprocess.PIPE,
                stderr=stderr,
                pass_fds=(read_fd, stdout.fileno()),
                env=env,  # the engine inherits the supervisor's
            )
        assert supervisor.stdout is not None
        error = supervisor.stdout.readline()
        if not error:
            raise ChildProcessError("deck engine supervisor exited during launch")
        if errno := int(error):
            raise OSError(errno, os.strerror(errno), argv[0])
        return _SupervisedEngine(supervisor, stop)
    except BaseException:
        stop.close()
        if supervisor is not None:
            supervisor.wait()
            assert supervisor.stdout is not None
            supervisor.stdout.close()
        raise


def _supervise(
    stop_fd: int, stdout_fd: int, argv: list[str], wake_fd: int | None = None
) -> None:
    """Run ``argv`` until it exits or ``stop_fd`` closes. With ``wake_fd``
    (a reducer) it leads its own session, and a byte there -- a cancelling
    signal -- stops it too; every stop kills its whole process group."""
    import select
    import signal
    from contextlib import suppress
    from threading import Thread

    grouped = wake_fd is not None

    # Only the runner owns the write end. Neither the engine nor a sibling
    # unit inherits it. EOF therefore works even after a runner-only SIGKILL.
    try:
        engine = subprocess.Popen(
            argv,
            stdout=stdout_fd,
            stdin=subprocess.DEVNULL if grouped else None,
            start_new_session=grouped,
        )
    except OSError as exc:
        os.write(1, f"{exc.errno}\n".encode("ascii"))
        return

    def kill() -> None:
        if not grouped:
            engine.kill()
            return
        # Members can outlive the leader; an empty group is not an error.
        with suppress(ProcessLookupError, PermissionError):
            os.killpg(engine.pid, signal.SIGKILL)

    def watch_runner() -> None:
        if wake_fd is None:
            os.read(stop_fd, 1)
        else:
            select.select([stop_fd, wake_fd], [], [])
        kill()

    try:
        Thread(target=watch_runner, daemon=True).start()
        os.write(1, b"0\n")
        code = engine.wait()
        os.write(1, f"{code}\n".encode("ascii"))
    finally:
        kill()
        engine.wait()


def unit_status(spawn: Any, diagnostics: list[dict[str, str]]) -> str:
    """Evidence-first grading: a timeout is its own status, a nonzero
    engine exit is an error (with the code on a diagnostic), exit 0 is a
    pass. The raw streams remain the caller's real evidence either way --
    klt never grades the circuit."""
    if spawn.timed_out:
        return "timeout"
    if spawn.exit_code == 0:
        return "pass"
    if spawn.exit_code is not None:
        diagnostics.append(
            {
                "severity": "error",
                "code": "engine_exit",
                "message": f"ngspice exited with code {spawn.exit_code}",
            }
        )
    return "error"


#: Bytes of each captured stream read for failure classification, and the
#: size of the fallback tail when nothing classifies (issue #4603).
_ENGINE_FAILURE_HEAD_BYTES = 256 * 1024
_ENGINE_FAILURE_TAIL_LINES = 12
_ENGINE_FAILURE_TAIL_CHARS = 1500


def engine_failure_diagnostics(spawn: Any) -> list[dict[str, str]]:
    """Evidence for a non-zero engine exit (issue #4603): the ngspice
    deck-abort diagnostics ``classify_diagnostics`` finds in the captured
    streams, else a bounded tail of stderr (then stdout) so the cause is
    never only in ``stderr.bin``. Evidence only -- grading is unchanged."""
    from .sim import _NGSPICE_FATAL_CODES, classify_diagnostics

    def decode(payload: bytes) -> str:
        return payload[:_ENGINE_FAILURE_HEAD_BYTES].decode("utf-8", errors="replace")

    stderr_text, stdout_text = decode(spawn.stderr), decode(spawn.stdout)
    combined = f"{stderr_text}\n{stdout_text}"
    fatal = [
        d
        for d in classify_diagnostics(combined)
        if d.get("code") in _NGSPICE_FATAL_CODES
    ]
    if fatal:
        return fatal
    for label, text in (("stderr", stderr_text), ("stdout", stdout_text)):
        lines = [line.rstrip() for line in text.splitlines() if line.strip()]
        if lines:
            tail = "\n".join(lines[-_ENGINE_FAILURE_TAIL_LINES:])
            tail = tail[-_ENGINE_FAILURE_TAIL_CHARS:]
            return [
                {
                    "severity": "error",
                    "code": "engine_output_tail",
                    "message": f"ngspice {label} tail: {tail}",
                }
            ]
    return []


def grade_unit(
    spawn: Any,
    diagnostics: list[dict[str, Any]],
    killed: dict[str, str] | None = None,
) -> str:
    """Grade how the engine ended and add the evidence its streams hold: the
    cause of a non-zero exit, then (issue #12487) a timestep abort and (issue
    #12424) a transient operating-point fallback ngspice reported on either
    stream. Those two are evidence on any status and change none. ``killed``
    (issue #12541, :mod:`sim_decks_kill`) is the ``engine_killed`` diagnostic
    of an engine a signal ended; it follows ``engine_exit``."""
    # Imported here: this file also runs as the supervisor's own script.
    from . import sim_decks_abort
    from .sim_homotopy import deck_transient_op_diagnostic

    status = unit_status(spawn, diagnostics)
    if killed is not None:
        diagnostics.append(killed)
    if status == "error" and spawn.exit_code is not None:
        diagnostics.extend(engine_failure_diagnostics(spawn))
    # ngspice reports an abort on stderr: its first line there is described.
    if abort := sim_decks_abort.diagnostic(spawn.stderr, spawn.stdout):
        diagnostics.append(abort)
    if fallback := deck_transient_op_diagnostic(spawn.stdout, spawn.stderr):
        diagnostics.append(fallback)
    return status


if __name__ == "__main__":
    import signal

    # A group signal reaches the engine directly. Keep its supervisor alive
    # to reap it or enforce cancellation. Caught handlers reset on exec. A
    # reducer is in its own group, so its supervisor passes the signal on.
    for sig in (signal.SIGINT, signal.SIGHUP, signal.SIGTERM):
        if signal.getsignal(sig) != signal.SIG_IGN:
            signal.signal(sig, lambda *_: None)

    wake_fd = None
    if sys.argv[3] == "group":  # buffered, so no signal is lost before select
        wake_fd, signalled = os.pipe()
        os.set_blocking(signalled, False)
        signal.set_wakeup_fd(signalled)

    # A dead runner has also closed the reader for launch/exit status.
    try:
        _supervise(int(sys.argv[1]), int(sys.argv[2]), sys.argv[4:], wake_fd)
    except BrokenPipeError:
        pass
