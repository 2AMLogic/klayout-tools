"""The stderr progress lines of ``klt sim``'s ``batch`` backend.

Split from :mod:`klayout_tools.sim_batch` (file-size ratchet, issue #9729);
each name is re-imported there unchanged, so ``sim_batch._progress`` and a
monkeypatch of it keep working. Nothing here reads a clock or runs a command:
these are pure formatters onto ``sys.stderr``, never stdout (that carries the
JSON envelope).
"""

from __future__ import annotations

import sys
from typing import Any


def _progress(line: str) -> None:
    """One progress line on stderr (never stdout: that carries the JSON
    envelope). Resolves ``sys.stderr`` at call time so it can be captured."""
    print(line, file=sys.stderr, flush=True)


def _heartbeat(job_id: str, state: str | None, elapsed_s: float) -> None:
    """One progress line on stderr (never stdout: ``--format json`` stdout
    must stay byte-identical, issue #2978)."""
    sys.stderr.write(
        f"klt sim: batch job {job_id} state={state or 'no status.json yet'} "
        f"elapsed={elapsed_s:.0f}s\n"
    )
    sys.stderr.flush()


def _format_progress(
    job_id: str, status: dict[str, Any], state: str, elapsed_s: float
) -> str:
    """The stderr progress line for one observed ``status.json``."""
    instance = status.get("instance_id")
    return f"klt: batch job {job_id} state={state} elapsed={elapsed_s:.0f}s" + (
        f" instance={instance}" if instance else ""
    )
