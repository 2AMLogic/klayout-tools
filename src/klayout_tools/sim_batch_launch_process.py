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
  every later launch of the interrupted run (:func:`stop_scope`).
"""

from __future__ import annotations

import contextlib
import contextvars
import functools
import io
import os
import select
import signal
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Iterable, Iterator
from concurrent.futures import ThreadPoolExecutor
from typing import Any, ParamSpec, TypeVar

from . import sim_batch_launch_bounds as launch_bounds
from ._broken_pipe import print_diagnostic
from .remote_launcher import _signal_handlers_install, _signal_handlers_restore
from .sim_batch_contract import BatchClientInterrupted
from .sim_batch_observer import ignore_phase

#: Seconds a stopped launcher's process group has between SIGTERM and SIGKILL:
#: 2am's provisioner releases its reservation from an EXIT trap.
TERM_GRACE_S = 20.0
#: Extra wait, past that grace, for the supervisor to report back.
_REPORT_SLACK_S = 10.0

_SUPERVISOR = os.path.join(
    os.path.dirname(os.path.abspath(__file__)), "sim_batch_launch_supervisor.py"
)


class _StopScope:
    """One interruptible run's stop latch."""

    #: The signal that asked the run to stop its launchers, else ``None``.
    signum: int | None = None


#: The run this thread launches for, ``None`` outside every run.
_scope: contextvars.ContextVar[_StopScope | None] = contextvars.ContextVar(
    "klt_sim_batch_stop_scope", default=None
)
#: The job whose upload this thread is making under :func:`stoppable_transfers`.
_transfer_job: contextvars.ContextVar[str | None] = contextvars.ContextVar(
    "klt_sim_batch_transfer_job", default=None
)
#: The lifeline write end of each supervised command running now.
_lifelines: set[io.IOBase] = set()

_Handler = Callable[[int, Any], None]
_P = ParamSpec("_P")
_R = TypeVar("_R")
_T = TypeVar("_T")


class LaunchNotStarted(BatchClientInterrupted):
    """The client was interrupted before this launcher could start."""

    #: Read by ``sim_batch_observer.launch_phase``: the job is still unlaunched.
    not_launched = True


def stop_signum() -> int | None:
    """The signal that stopped this thread's run, else ``None``."""
    scope = _scope.get()
    return None if scope is None else scope.signum


def stop_requested() -> bool:
    return stop_signum() is not None


@contextlib.contextmanager
def stop_scope() -> Iterator[None]:
    """One interruptible run: a stop requested inside it refuses every later
    launch of that run, on its threads too (:func:`scoped`), and of no later
    one. Joins the run this thread already belongs to."""
    if _scope.get() is not None:
        yield
        return
    token = _scope.set(_StopScope())
    try:
        yield
    finally:
        _scope.reset(token)


def scoped(target: Callable[_P, _R]) -> Callable[_P, _R]:
    """``target``, for another thread to run as part of the caller's run."""
    scope = _scope.get()

    def _target(*args: _P.args, **kwargs: _P.kwargs) -> _R:
        token = _scope.set(scope)
        try:
            return target(*args, **kwargs)
        finally:
            _scope.reset(token)

    return _target


@contextlib.contextmanager
def stoppable_transfers(job_id: str) -> Iterator[None]:
    """Supervise this thread's transfer commands for ``job_id`` like a launcher
    (on POSIX), so that a stopped run ends an upload part-way through instead of
    waiting for it (issue #12300)."""
    token = _transfer_job.set(job_id)
    try:
        yield
    finally:
        _transfer_job.reset(token)


def stop_launchers(signum: int) -> None:
    """Stop every running launcher; the current run starts no other. Safe in
    a signal handler: it takes no lock."""
    if (scope := _scope.get()) is not None:
        scope.signum = signum
    for lifeline in _lifelines.copy():
        lifeline.close()


def refuse_if_stopped(job_id: str) -> None:
    """Raise :class:`LaunchNotStarted` once this run has been stopped: the
    check of a queued job before it is uploaded or launched."""
    if (signum := stop_signum()) is not None:
        raise _interrupted(job_id, signum, started=False)


@contextlib.contextmanager
def stopping_dispatch() -> Iterator[None]:
    """One run that launches from worker threads (:func:`scoped`): in the main
    thread, SIGINT/SIGTERM stop its launchers and raise nothing, so the
    dispatcher stays to report what each worker ended with."""
    with stop_scope():
        if threading.current_thread() is not threading.main_thread():
            yield
            return
        previous: dict[int, Any] = {}
        _signal_handlers_install(previous, lambda num, _frame: stop_launchers(num))
        try:
            yield
        finally:
            _signal_handlers_restore(previous)


def stoppable_map(
    worker: Callable[[_T], _R], items: Iterable[_T], width: int
) -> tuple[list[_R], dict[str, bool]]:
    """``worker`` over ``items`` on ``width`` threads as one stoppable run
    (:func:`stopping_dispatch`): the results, and :func:`interrupted_fields`."""
    with stopping_dispatch(), ThreadPoolExecutor(max_workers=width) as pool:
        results = list(pool.map(scoped(worker), items))
        return results, interrupted_fields()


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


class _Delivery:
    """When the signal one :func:`interrupts` block catches is raised."""

    def __init__(self, error: Callable[[int], BatchClientInterrupted]) -> None:
        self._error = error
        self._caught = self._holding = False
        self._pending: int | None = None

    def catch(self, signum: int, _frame: Any) -> None:
        if not self._caught:
            self._caught = True
            self._pending = signum
            if not self._holding:
                self._raise_pending()

    @contextlib.contextmanager
    def holding(self, hold: bool) -> Iterator[None]:
        before, self._holding = self._holding, hold
        try:
            if not hold:
                self._raise_pending()
            yield
        except BatchClientInterrupted:
            self._pending = None  # the one on its way out reports the signal
            raise
        finally:
            self._holding = before
            # Also when the block failed some other way: the launchers are
            # already stopped, so the interrupt wins over that error, which
            # stays on it as ``__context__``.
            if not before:
                self._raise_pending()

    def _raise_pending(self) -> None:
        signum, self._pending = self._pending, None
        if signum is not None:
            raise self._error(signum)


#: The delivery of the :func:`interrupts` block the main thread is in.
_delivery: contextvars.ContextVar[_Delivery | None] = contextvars.ContextVar(
    "klt_sim_batch_signal_delivery", default=None
)


def signals_held(hold: bool = True) -> contextlib.AbstractContextManager[None]:
    """Within :func:`interrupts`, raise a caught signal only when this block
    ends, so that it cannot land part-way through a change of state; launchers
    are stopped at once either way. ``hold=False`` lifts that inside such a
    block, for a read that records nothing and can take minutes."""
    delivery = _delivery.get()
    return contextlib.nullcontext() if delivery is None else delivery.holding(hold)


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

    def _error(signum: int) -> BatchClientInterrupted:
        name = signal.Signals(signum).name
        return BatchClientInterrupted(describe(name), job_id=job_id, signum=signum)

    delivery = _Delivery(_error)
    previous: dict[int, Any] = {}
    with stop_scope():
        token = _delivery.set(delivery)
        _signal_handlers_install(previous, stops_launchers(delivery.catch))
        try:
            yield
        finally:
            _signal_handlers_restore(previous)
            _delivery.reset(token)


def report_interrupt(job_id: str, exc: BaseException) -> None:
    """Name on stderr the job whose launch or wait ``exc`` interrupted, once:
    a launch wrapped by :func:`interruptible` reports before its shard does."""
    if isinstance(exc, BatchClientInterrupted) and not getattr(exc, "reported", False):
        exc.__dict__["reported"] = True
        named = "" if job_id in str(exc) else f"job {job_id}: "
        print_diagnostic(f"klt sim: {named}{exc}")


def interrupted_fields() -> dict[str, bool]:
    """``environment.remote``'s ``interrupted``, once this run was stopped."""
    return {"interrupted": True} if stop_requested() else {}


def interruptible(launch: Callable[..., Any]) -> Callable[..., Any]:
    """Stop the launcher on interrupt and report recovery for its job ID.

    Once ``launching`` is recorded, only a refusal or a skipped launch
    rules out a paid attempt reaching the fleet.
    """

    @functools.wraps(launch)
    def _launch(
        config: Any,
        job_id: str,
        *,
        on_phase: Callable[[str], None] = ignore_phase,
        **kwargs: Any,
    ) -> Any:
        phase = "submitted"

        def record_phase(state: str) -> None:
            nonlocal phase
            # The record and the phase ``describe`` reads change as one step.
            with signals_held():
                on_phase(state)
                phase = state
                if state == "launching" and stop_requested():
                    # Stopped before dispatch: put the earlier record back.
                    on_phase("launch_skipped")
                    phase = "launch_skipped"
                    refuse_if_stopped(job_id)

        def describe(name: str) -> str:
            outstanding = phase not in ("submitted", "launch_refused", "launch_skipped")
            recovery = _recovery(job_id, outstanding=outstanding)
            return (
                f"client terminated by {name} for job {job_id} "
                f"(region {config.region}). {recovery}"
            )

        try:
            with interrupts(describe, job_id):
                return launch(config, job_id, on_phase=record_phase, **kwargs)
        except BatchClientInterrupted as exc:
            report_interrupt(job_id, exc)
            raise

    return _launch


def run(
    argv: list[str], timeout_s: float, env: dict[str, str] | None
) -> subprocess.CompletedProcess[str]:
    """``subprocess.run`` with captured text, except that the process group of a
    launcher, or of a :func:`stoppable_transfers` command, is tied to this
    process."""
    timeout_s = launch_bounds.capped_timeout(argv, timeout_s)
    supervised = argv[1:3] == ["launch", "--job"] or _transfer_job.get() is not None
    if not supervised or os.name != "posix":
        return subprocess.run(
            argv, capture_output=True, text=True, timeout=timeout_s, env=env
        )
    return _run_launcher(argv, timeout_s, env)


def _recovery(job_id: str, *, outstanding: bool) -> str:
    if not outstanding:
        return "No launch is outstanding."
    return (
        "The launcher is stopped. The job may or may not have launched: check "
        f"klt sim --job-status {job_id}, withdraw it with klt sim --cancel {job_id}"
    )


def _interrupted(
    job_id: str, signum: int, *, started: bool, paid: bool = True
) -> BatchClientInterrupted:
    name = signal.Signals(signum).name
    kind = BatchClientInterrupted if started else LaunchNotStarted
    detail = _recovery(job_id, outstanding=started and paid)
    if not started:
        detail = f"its launcher was not started. {detail}"
    return kind(
        f"client terminated by {name}; job {job_id}: {detail}",
        job_id=job_id,
        signum=signum,
    )


def _withdrawn(
    status: io.BufferedIOBase | io.RawIOBase, wait_s: float | None = None
) -> bool:
    """Whether the supervisor of an interrupted launch confirms that its
    launcher never ran; ``False`` when it cannot say."""
    if wait_s is None:
        wait_s = TERM_GRACE_S + _REPORT_SLACK_S
    if not select.select([status], [], [], wait_s)[0]:
        return False
    return os.read(status.fileno(), 64) == b"not-started"


def _refuse_lapsed(kind: str, timeout_s: float, admit_by: float) -> None:
    """Raise for a launcher the supervisor refused because ``admit_by`` passed."""
    if kind == "not-started" and time.monotonic() >= admit_by:
        if expired := launch_bounds.never_sent(timeout_s, lapsed=True):
            raise expired


def _run_launcher(
    argv: list[str], timeout_s: float, env: dict[str, str] | None
) -> subprocess.CompletedProcess[str]:
    job_id = _transfer_job.get() or argv[3]
    lifeline_read, lifeline_write = os.pipe()
    status_read, status_write = os.pipe()
    admit_by = launch_bounds.admit_by()
    with (
        os.fdopen(lifeline_write, "wb", buffering=0) as lifeline,
        os.fdopen(status_read, "rb") as status,
    ):
        try:
            try:
                # Registered before the check: a signal from here on closes it.
                _lifelines.add(lifeline)
                refuse_if_stopped(job_id)
                supervisor = subprocess.Popen(
                    [
                        sys.executable,
                        "-I",
                        "-S",
                        _SUPERVISOR,
                        str(lifeline_read),
                        str(status_write),
                        str(TERM_GRACE_S),
                        str(admit_by),
                        *argv,
                    ],
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    env=env,
                    pass_fds=(lifeline_read, status_write),
                    # Out of the client's group, so that killing that group
                    # leaves the supervisor to end the launcher.
                    start_new_session=True,
                )
            finally:
                os.close(lifeline_read)
                os.close(status_write)
            try:
                stdout, stderr = _communicate(supervisor, lifeline, argv, timeout_s)
            except subprocess.TimeoutExpired:
                # ``_communicate`` already waited for the supervisor, so its
                # receipt is in the pipe by now if it could write one.
                if supervisor.poll() is not None and _withdrawn(status, 0):
                    lapsed = time.monotonic() >= admit_by
                    if expired := launch_bounds.never_sent(timeout_s, lapsed):
                        raise expired from None
                raise
            outcome = status.read().decode("ascii").split()
        except BatchClientInterrupted as exc:
            # A signal handler raised past the status read below. Keep what the
            # supervisor confirmed: the job is then safe to launch again.
            lifeline.close()
            if isinstance(exc, LaunchNotStarted) or not _withdrawn(status):
                raise
            raise _interrupted(job_id, exc.signum, started=False) from exc
        finally:
            _lifelines.discard(lifeline)
    kind, value = [*outcome, "", ""][:2]
    if kind == "error":
        raise OSError(int(value), os.strerror(int(value)), argv[0])
    if kind == "done":
        returncode = int(value)
    else:  # stopped from outside, or the supervisor itself died
        returncode = supervisor.returncode or -signal.SIGTERM
    if (signum := stop_signum()) is not None and returncode != 0:
        raise _interrupted(
            job_id,
            signum,
            started=kind != "not-started",
            paid="--apply" in argv,
        )
    _refuse_lapsed(kind, timeout_s, admit_by)
    # Read the supervisor's receipt before decoding either stream. A broken
    # encoding must not hide a confirmed withdrawal or a spawn failure.
    return subprocess.CompletedProcess(
        argv, returncode, _decode_output(stdout), _decode_output(stderr)
    )


def _decode_output(data: bytes) -> str:
    """Keep the universal newlines of subprocess text mode."""
    return data.decode().replace("\r\n", "\n").replace("\r", "\n")


def _communicate(
    supervisor: subprocess.Popen[bytes],
    lifeline: io.IOBase,
    argv: list[str],
    timeout_s: float,
) -> tuple[bytes, bytes]:
    try:
        return launch_bounds.communicate(supervisor, timeout_s)
    except BaseException as exc:  # the launch timeout, Ctrl-C, a signal handler
        lifeline.close()
        if isinstance(exc, subprocess.TimeoutExpired):
            launch_bounds.stopping()
        output = None
        with contextlib.suppress(subprocess.TimeoutExpired, OSError, ValueError):
            output = supervisor.communicate(timeout=TERM_GRACE_S + _REPORT_SLACK_S)
        if isinstance(exc, subprocess.TimeoutExpired):
            stdout, stderr = output or (exc.output, exc.stderr)
            raise subprocess.TimeoutExpired(argv, timeout_s, stdout, stderr) from None
        raise
