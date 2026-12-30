"""Which of a ``klt sim --batch-set`` member's jobs counts as stalled (issues
#5324, #9993); split out of :mod:`klayout_tools.sim_set_tracker` (file-size
ratchet)."""

from __future__ import annotations

from typing import Any, Literal, NamedTuple

from .sim_batch_refusal import LAUNCH_UNKNOWN

RetrySignal = Literal["launch_refusal", "reported_refusal", "poll_timeout"]


class _Stall(NamedTuple):
    job_id: str
    held: bool
    failure: tuple[str, dict[str, Any]] | None


def _unallocated_pending(job: dict[str, Any]) -> bool:
    """A timed-out paid launch can still start despite a missing status."""
    return (
        job["last_state"] == "pending"
        and not job.get("allocation_confirmed")
        and job.get("launch_error") != LAUNCH_UNKNOWN
    )
