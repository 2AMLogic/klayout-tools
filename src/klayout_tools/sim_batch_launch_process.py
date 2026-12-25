"""A fleet launcher lives no longer than its client (issue #11158).

``batch-fleet-provision.sh launch`` polls for admission for minutes. Run as a
plain ``subprocess.run`` child, it and its subshells outlived a terminated
client and went on retrying admission against the shared fleet budget. On
POSIX every launcher (report-only and ``--apply``) now runs under
:mod:`~klayout_tools.sim_batch_launch_supervisor`, which ends the launcher's
whole process group (SIGTERM, :data:`TERM_GRACE_S`, SIGKILL) when:

* the client goes away, by any signal -- the supervisor sees a pipe close; or
* the client stops waiting (the launch timeout, ``KeyboardInterrupt``); or
* :func:`stop_launchers` runs for a handled SIGINT/SIGTERM, which also refuses
  every later launch in this process.
"""

from __future__ import annotations

import contextlib
import functools
import io
import os
import signal
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Iterator
from typing import Any

from ._broken_pipe import print_diagnostic
from .remote_launcher import _signal_handlers_install, _signal_handlers_restore
from .sim_batch_contract import BatchClientInterrupted

#: Seconds a stopped launcher's process group has between SIGTERM and SIGKILL:
#: 2am's provisioner releases its reservation from an EXIT trap.
TERM_GRACE_S = 20.0
#: Extra wait, past that grace, for the supervisor to report back.
_REPORT_SLACK_S = 10.0

_SUPERVISOR = os.path.join(
    os.path.dirname(os.path.abspath(__file__)), "sim_batch_launch_supervisor.py"
)

#: The signal that asked this process to stop its launchers, else ``None``.
_stop_signum: int | None = None
#: The lifeline write end of each launcher running now.
_lifelines: set[io.IOBase] = set()

_Handler = Callable[[int, Any], None]


class LaunchNotStarted(BatchClientInterrupted):
    """The client was interrupted before this launcher could start."""

    #: Read by ``sim_batch_observer.launch_phase``: the job is still unlaunched.
    not_launched = True


def stop_requested() -> bool:
    return _stop_signum is not None


def reset_stop() -> None:
    """Allow launches again, in a process that outlives an interrupt."""
    global _stop_signum
    _stop_signum = None


def stop_launchers(signum: int) -> None:
    """Stop every running launcher and start no other. Safe in a signal
    handler: it takes no lock."""
    global _stop_signum
    _stop_signum = signum
    for lifeline in _lifelines.copy():
        lifeline.close()


def wait_for_launchers(timeout_s: float = TERM_GRACE_S + _REPORT_SLACK_S) -> None:
    """Block until the launchers other threads are running have ended."""
    deadline = time.monotonic() + timeout_s
    while _lifelines and time.monotonic() < deadline:
        time.sleep(0.05)


def stops_launchers(handler: _Handler) -> _Handler:
    """``handler``, run after :func:`stop_launchers`."""

    def _handle(signum: int, frame: Any) -> None:
        stop_launchers(signum)
        handler(signum, frame)

    return _handle


@contextlib.contextmanager
def interrupts(describe: Callable[[str], str], job_id: str = "") -> Iterator[None]:
    """In the main thread, turn SIGINT/SIGTERM into a stop of every launcher
    plus :class:`BatchClientInterrupted`, whose message is ``describe(signal
    name)``. It is raised for the first signal only, so a second one cannot
    cut off the report of the first. Other threads cannot install handlers:
    this does nothing there."""
    if threading.current_thread() is not threading.main_thread():
        yield
        return
    raised = False

    def _raise(signum: int, _frame: Any) -> None:
        nonlocal raised
        if not raised:
            raised = True
            name = signal.Signals(signum).name
            raise BatchClientInterrupted(describe(name), job_id=job_id, signum=signum)

    previous: dict[int, Any] = {}
    _signal_handlers_install(previous, stops_launchers(_raise))
    try:
        yield
    finally:
        _signal_handlers_restore(previous)


def interruptible(launch: Callable[..., Any]) -> Callable[..., Any]:
    """``launch(config, job_id, ...)`` for ``klt sim``: an interrupt ends the
    launcher and is reported on stderr with the job id."""

    @functools.wraps(launch)
    def _launch(config: Any, job_id: str, **kwargs: Any) -> Any:
        def describe(name: str) -> str:
            return (
                f"client terminated by {name} while launching job {job_id} "
                f"(region {config.region}); {_recovery(job_id)}"
            )

        try:
            with interrupts(describe, job_id):
                return launch(config, job_id, **kwargs)
        except BatchClientInterrupted as exc:
            named = "" if job_id in str(exc) else f"job {job_id}: "
            print_diagnostic(f"klt sim: {named}{exc}")
            raise

    return _launch


def run(
    argv: list[str], timeout_s: float, env: dict[str, str] | None
) -> subprocess.CompletedProcess[str]:
    """``subprocess.run`` with captured text, except that a launcher's process
    group is tied to this process."""
    if argv[1:3] != ["launch", "--job"] or os.name != "posix":
        return subprocess.run(
            argv, capture_output=True, text=True, timeout=timeout_s, env=env
        )
    return _run_launcher(argv, timeout_s, env)


def _recovery(job_id: str) -> str:
    return (
        "the launcher is stopped. The job may or may not have launched: check "
        f"klt sim --job-status {job_id}, withdraw it with klt sim --cancel {job_id}"
    )


def _interrupted(job_id: str, signum: int, *, started: bool) -> BatchClientInterrupted:
    name = signal.Signals(signum).name
    kind = BatchClientInterrupted if started else LaunchNotStarted
    detail = _recovery(job_id) if started else "its launcher was not started"
    return kind(
        f"client terminated by {name}; job {job_id}: {detail}",
        job_id=job_id,
        signum=signum,
    )


def _run_launcher(
    argv: list[str], timeout_s: float, env: dict[str, str] | None
) -> subprocess.CompletedProcess[str]:
    job_id = argv[3]
    lifeline_read, lifeline_write = os.pipe()
    status_read, status_write = os.pipe()
    with (
        os.fdopen(lifeline_write, "wb", buffering=0) as lifeline,
        os.fdopen(status_read, "rb") as status,
    ):
        try:
            try:
                # Registered before the check: a signal from here on closes it.
                _lifelines.add(lifeline)
                if _stop_signum is not None:
                    raise _interrupted(job_id, _stop_signum, started=False)
                supervisor = subprocess.Popen(
                    [
                        sys.executable,
                        "-I",
                        "-S",
                        _SUPERVISOR,
                        str(lifeline_read),
                        str(status_write),
                        str(TERM_GRACE_S),
                        *argv,
                    ],
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    text=True,
                    env=env,
                    pass_fds=(lifeline_read, status_write),
                    # Out of the client's group, so that killing that group
                    # leaves the supervisor to end the launcher.
                    start_new_session=True,
                )
            finally:
                os.close(lifeline_read)
                os.close(status_write)
            stdout, stderr = _communicate(supervisor, lifeline, argv, timeout_s)
            outcome = status.read().decode("ascii").split()
        finally:
            _lifelines.discard(lifeline)
    kind, value = [*outcome, "", ""][:2]
    if kind == "error":
        raise OSError(int(value), os.strerror(int(value)), argv[0])
    if kind == "done":
        returncode = int(value)
    else:  # stopped from outside, or the supervisor itself died
        returncode = supervisor.returncode or -signal.SIGTERM
    if _stop_signum is not None and returncode != 0:
        raise _interrupted(job_id, _stop_signum, started=kind != "not-started")
    return subprocess.CompletedProcess(argv, returncode, stdout, stderr)


def _communicate(
    supervisor: subprocess.Popen[str],
    lifeline: io.IOBase,
    argv: list[str],
    timeout_s: float,
) -> tuple[str, str]:
    try:
        return supervisor.communicate(timeout=timeout_s)
    except BaseException as exc:  # the launch timeout, Ctrl-C, a signal handler
        lifeline.close()
        with contextlib.suppress(subprocess.TimeoutExpired, OSError, ValueError):
            supervisor.communicate(timeout=TERM_GRACE_S + _REPORT_SLACK_S)
        if isinstance(exc, subprocess.TimeoutExpired):
            raise subprocess.TimeoutExpired(argv, timeout_s) from None
        raise
