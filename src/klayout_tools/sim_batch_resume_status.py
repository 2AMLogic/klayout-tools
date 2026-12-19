"""One-read status reuse for the ``--resume`` harvest (issue #8441).

The harvest probes a shard's ``status.json`` to learn whether the job is
terminal, then collects a terminal one through the attach machinery -- whose
poll opens by reading the same ``status.json`` again. :func:`reusing_status`
answers that first poll read from the status the probe already holds, so each
launched shard costs one remote read, not two. Done through the command-runner
seam rather than a new parameter threaded down the poll path: ``sim_batch`` is
at its file-size ceiling and cannot take the plumbing."""

from __future__ import annotations

import json
import subprocess
from typing import Any

from . import remote_transport, sim_batch


def reusing_status(
    status: dict[str, Any] | None, job_id: str
) -> remote_transport.CommandRunner:
    """A command runner that serves ``job_id``'s *first* ``status.json`` read
    from ``status`` and sends every other call -- later status reads, the job
    and output transfers -- to the live transport. Without a ``status`` (the
    probe read nothing) it serves nothing and is the live transport.

    The live transport is looked up per call, so a patched
    ``sim_batch._run_subprocess`` is honoured exactly as for the default
    runner. A read that does not match (a different job, or an argv shape this
    does not recognise) is simply not served: the cost is the extra read this
    exists to save, never a wrong answer."""
    suffix = f"/{job_id}/status.json"
    pending = [status is not None]

    def run(argv: list[str], timeout_s: float) -> subprocess.CompletedProcess[str]:
        if (
            pending[0]
            and len(argv) >= 2
            and argv[-1] == "-"
            and argv[-2].endswith(suffix)
        ):
            pending[0] = False
            return subprocess.CompletedProcess(argv, 0, json.dumps(status), "")
        return sim_batch._run_subprocess(argv, timeout_s)

    return run
