"""What raises the client's interrupt in ``klt sim``'s ``batch`` backend.

The SIGINT/SIGTERM handler that ends a sharded run's wait or a job's poll,
and the check a shard runs once its run's abort flag is set: the slices of
its abortable sleep (:func:`_abortable_sleep`) and a launch queued at the
launch gate (issue #11274). Split out of
:mod:`klayout_tools.sim_batch` (file-size ratchet, issue #11274). Both also
serve :mod:`~klayout_tools.sim_batch_launch_process`: the handler ends this
process's launchers before it raises (issue #11158).
"""

from __future__ import annotations

import signal
import threading
from collections.abc import Callable
from typing import Any

from . import sim_batch_launch_process as launch_process
from .sim_batch_contract import BatchClientInterrupted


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


def _abortable_sleep(abort: threading.Event) -> Callable[[float], None]:
    """A ``sleep`` that raises :class:`BatchClientInterrupted` once ``abort``
    is set, in slices of at most one second, so a shard thread left behind by
    an absorbed interrupt exits promptly instead of holding the process open
    for its whole poll interval (issue #4018)."""
    from . import sim_batch  # its ``time``, so a patched clock is honoured

    def _sleep(seconds: float) -> None:
        deadline = sim_batch.time.monotonic() + seconds
        remaining = seconds
        while True:
            _client_interrupted(abort)
            if remaining <= 0:
                return
            step = min(1.0, remaining)
            sim_batch.time.sleep(step)
            # A late wake can spend the entire backoff in a single slice.
            remaining = min(remaining - step, deadline - sim_batch.time.monotonic())

    return _sleep


@launch_process.stops_launchers
def _raise_client_interrupted(signum: int, _frame: Any) -> None:
    raise BatchClientInterrupted(
        f"client terminated by {signal.Signals(signum).name}",
        job_id="",
        signum=signum,
    )
