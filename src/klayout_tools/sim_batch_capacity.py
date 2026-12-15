"""Capacity wait for ``klt sim``'s ``batch`` backend: the setting, the backoff
schedule, and the evidence a launched job reports (issue #9729).

``environment.backend`` records which backend ran a sweep and where that
choice came from. The capacity wait had no such record: ``--wait-for-capacity``
is folded into ``request.batch.capacity_wait_s`` before the batch backend sees
the request (issue #3564), so a committed report could not say whether the
submit was asked to wait for fleet capacity, for how long, or by whom -- a
flag, the request file, or nothing at all -- nor what the waiting cost. A
``0`` that was asked for read exactly like a setting that was never given.

Split out of :mod:`klayout_tools.sim_batch` (file-size ratchet):

* :class:`CapacityWait` -- the budget as configured and its source, carried on
  :class:`~klayout_tools.sim_batch.BatchConfig` beside the per-launch
  ``capacity_wait_s`` that a shard may have had reduced under a shared
  deadline;
* :meth:`CapacityWait.resolve <CapacityWait.resolve>` -- how the folded request
  and the CLI flag resolve to it;
* :class:`CapacityWaitObserved` -- what a job waited through, and
  :class:`CapacityWaitLedger` -- the per-job running total that carries it
  across the ``launch_job`` calls of one invocation (``--capacity-retries``
  passes launch an exhausted shard's job id again);
* :func:`capacity_wait_field` -- the additive ``capacity_wait`` object a job
  launched by the reporting client carries in ``environment.remote``;
* :func:`_capacity_backoff_s` -- the schedule those waits sleep by (moved
  here unchanged; ``sim_batch._capacity_backoff_s`` re-exports it).
"""

from __future__ import annotations

import threading
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from .sim_batch_contract import (
    _CAPACITY_BACKOFF_BASE_S,
    _CAPACITY_BACKOFF_CAP_S,
    BatchError,
)

if TYPE_CHECKING:  # pragma: no cover - typing only
    from collections.abc import Callable

    from .sim_batch import BatchConfig


@dataclass(frozen=True)
class CapacityWait:
    """The capacity-wait budget as configured, and where it came from.

    ``requested_s`` is the budget in seconds, before any shard's share of a
    run-wide deadline. ``source`` is ``"flag"`` (``--wait-for-capacity``),
    ``"request"`` (``batch.capacity_wait_s`` in the request file) or
    ``"default"`` (neither was given): a ``0`` is a setting that was asked
    for under the first two and means "not asked" only under the third.
    """

    requested_s: float = 0.0
    source: str = "default"

    @classmethod
    def resolve(
        cls, batch_spec: dict[str, Any], requested_s: float, flag: float | None
    ) -> CapacityWait:
        """The setting for a request whose flag is already folded in.

        ``requested_s`` is the budget ``batch_spec`` resolved to. ``flag`` is
        ``--wait-for-capacity`` as the CLI gave it (``None`` when it was not
        passed): it wins over the request field even at ``0``, a request value
        is ``"request"`` even at ``0``, and with neither the source is
        ``"default"``.
        """
        if flag is not None:
            return cls(requested_s, "flag")
        if "capacity_wait_s" in batch_spec:
            return cls(requested_s, "request")
        return cls(requested_s, "default")


@dataclass(frozen=True)
class CapacityWaitObserved:
    """What a job waited through for capacity: ``waited_s`` is the backoff
    sleep that elapsed after retryable capacity refusals and ``attempts`` the
    re-launches that followed those sleeps. Both are zero when the first
    launch succeeded."""

    waited_s: float = 0.0
    attempts: int = 0


@dataclass
class CapacityWaitTally:
    """One job's running :class:`CapacityWaitObserved`, grown a sleep at a time."""

    waited_s: float = 0.0
    attempts: int = 0

    def slept(self, seconds: float) -> None:
        """Count one backoff sleep and the re-launch that follows it."""
        self.waited_s += seconds
        self.attempts += 1

    def observed(self) -> CapacityWaitObserved:
        return CapacityWaitObserved(self.waited_s, self.attempts)


class CapacityWaitLedger:
    """What the reporting invocation has waited for each job's capacity, by
    job id.

    A ``launch_job`` call that exhausts its budget raises and returns nothing,
    yet ``--capacity-retries`` launches the same job id again in a later pass.
    Passing every call for a job the same ledger makes each call add its
    sleeps to the job's tally as it makes them, so the call that finally
    launches reports the job's whole wait, not just its own. Shards launch on
    their own threads, but a job id is only ever launched by one at a time, so
    the lock guards the map and a tally has a single writer.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._tallies: dict[str, CapacityWaitTally] = {}

    def tally(self, job_id: str) -> CapacityWaitTally:
        with self._lock:
            return self._tallies.setdefault(job_id, CapacityWaitTally())


def capacity_wait_field(
    config: BatchConfig, observed: CapacityWaitObserved | None
) -> dict[str, Any]:
    """The ``capacity_wait`` object for a job the reporting client launched.

    ``requested_s`` and ``waited_s`` are seconds, ``attempts`` a count.
    ``{}`` when ``observed`` is ``None``: a job this client only collected
    (attached, or harvested by ``--resume``) has no original provenance, so
    the key is omitted rather than guessed.
    """
    if observed is None:
        return {}
    setting = config.capacity_wait
    return {
        "capacity_wait": {
            "requested_s": setting.requested_s,
            "source": setting.source,
            "waited_s": round(observed.waited_s, 3),
            "attempts": observed.attempts,
        }
    }


def _capacity_backoff_s(retry_index: int, jitter: Callable[[], float]) -> float:
    """The jittered, capped delay before capacity re-launch ``retry_index``
    (``0`` = the first re-launch). ``jitter`` returns a float in ``[0, 1)``.

    Moved from :mod:`klayout_tools.sim_batch` (issue #9729) so its size
    ratchet stays green; re-imported there under the same name, unchanged."""
    nominal = min(
        _CAPACITY_BACKOFF_CAP_S, _CAPACITY_BACKOFF_BASE_S * (2.0**retry_index)
    )
    return nominal * (0.5 + 0.5 * jitter())


def remaining_capacity_wait(
    exc: BatchError, budget_s: float, elapsed_s: float, attempts: int
) -> float:
    """Return the time left after a capacity refusal, or raise that refusal."""
    if budget_s <= 0:
        raise exc
    remaining = budget_s - elapsed_s
    if remaining <= 0:
        raise BatchError(
            f"{exc} (capacity wait budget of {budget_s:g}s "
            f"exhausted after {attempts} launch attempt(s))",
            code=exc.code,
        ) from exc
    return remaining
