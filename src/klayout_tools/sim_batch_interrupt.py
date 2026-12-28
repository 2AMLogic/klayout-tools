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


@launch_process.stops_launchers
def _raise_client_interrupted(signum: int, _frame: Any) -> None:
    raise BatchClientInterrupted(
        f"client terminated by {signal.Signals(signum).name}",
        job_id="",
        signum=signum,
    )
