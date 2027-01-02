"""What raises the client's interrupt in ``klt sim``'s ``batch`` backend.

The SIGINT/SIGTERM handler that ends a sharded run's wait or a job's poll,
and the check a shard runs once its run's abort flag is set: the slices of
its abortable sleep (:func:`klayout_tools.sim_batch._abortable_sleep`) and a
launch queued at the launch gate (issue #11274). Split out of
:mod:`klayout_tools.sim_batch` (file-size ratchet, issue #11274). Both also
serve :mod:`~klayout_tools.sim_batch_launch_process`: the handler ends this
process's launchers before it raises (issue #11158).
"""

from __future__ import annotations

import signal
import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from typing import Any

from . import sim_batch_launch_process as launch_process
from ._broken_pipe import print_diagnostic
from .remote_launcher import _signal_handlers_install, _signal_handlers_restore
from .sim_batch_contract import BatchClientInterrupted


class RunStop:
    """Whether the client was told to stop, read by every thread working for
    its run. A plain flag: a signal handler sets it, and one that had to take
    a lock could meet the same lock held by the code it interrupted."""

    def __init__(self) -> None:
        self._stopped = False

    def set(self) -> None:
        self._stopped = True

    def check(self) -> None:
        """Raise :class:`BatchClientInterrupted` once the run is to stop."""
        if self._stopped:
            raise BatchClientInterrupted(
                "client interrupted; its request is left with the launch service",
                job_id="",
                signum=signal.SIGINT,
            )

    def sleep(self, seconds: float, sleep: Callable[[float], None]) -> None:
        """``sleep`` for ``seconds``, a second at a time, and raise within one
        of them when the run is stopped."""
        remaining = seconds
        while True:
            self.check()
            step = min(1.0, remaining)
            sleep(step)
            remaining -= step
            if remaining <= 0:
                return


@contextmanager
def interruptible_wait(
    job_id: str, message: str, on_signal: Callable[[], None] | None = None
) -> Iterator[None]:
    """Interrupt a wait with the backend's recovery instructions. Only the
    main thread can install signal handlers, so shard workers poll unwrapped.
    ``on_signal`` runs in the handler, before anything unwinds: what has to
    reach the workers cannot wait for a pool that is waiting for them."""
    if threading.current_thread() is not threading.main_thread():
        yield
        return

    def _handle(signum: int, _frame: Any) -> None:
        if on_signal is not None:
            on_signal()
        raise BatchClientInterrupted(
            f"client terminated by {signal.Signals(signum).name} {message}",
            job_id=job_id,
            signum=signum,
        )

    previous: dict[int, Any] = {}
    _signal_handlers_install(previous, _handle)
    try:
        yield
    except BatchClientInterrupted as exc:
        print_diagnostic(f"klt sim: {exc}")
        raise
    finally:
        _signal_handlers_restore(previous)


def _client_interrupted(abort: threading.Event) -> None:
    """Raise :class:`BatchClientInterrupted` once the run's ``abort`` is set
    or a handled signal has stopped the launchers (issue #11158)."""
    if abort.is_set() or launch_process.stop_requested():
        raise BatchClientInterrupted(
            "client interrupted; shard abandoned (its job, if "
            "launched, keeps running; see klt sim --cancel)",
            job_id="",
            signum=signal.SIGINT,
        )


@launch_process.stops_launchers
def _raise_client_interrupted(signum: int, _frame: Any) -> None:
    raise BatchClientInterrupted(
        f"client terminated by {signal.Signals(signum).name}",
        job_id="",
        signum=signum,
    )
