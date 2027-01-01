"""What a ``klt sim --job-status`` read measures against its own clock: the
``stale`` verdict (issues #4616, #9712) and ``running_seconds`` (issue
#12458).

Split out of :mod:`klayout_tools.sim_batch_async` so that module stays under
its per-file size ratchet -- the same shape as
:mod:`klayout_tools.sim_batch_unstarted`, the payload's other derived fields.

The fleet harness writes ``status.json`` at state transitions only, so the
age of a record alone cannot tell a lost job from a slow one. Every
non-terminal record is therefore stale past :data:`STALE_AFTER_S` -- except
the one a healthy job holds for as long as its command runs. The harness
writes ``running`` / ``executing`` immediately before it starts that command
under ``job.json``'s ``timeout_seconds``, and a unit that legitimately
outlives :data:`STALE_AFTER_S` (2717 s and 2564 s under a 3000 s per-unit
bound, issue #9712) is then the normal reading of a healthy job. So for that
record, and only once :data:`STALE_AFTER_S` would already call it stale, the
submitted timeout moves the threshold out to the job's own budget.

The result is a stale-*record* heuristic, not a liveness check: an absent
``stale`` flag is not proof that the worker is alive. The harness clamps a
submitted timeout above the fleet's ceiling down to it, and it uploads
artifacts before it publishes the terminal state, so the record also stays
frozen for that upload once the command has ended.

That frozen record is also why ``running_seconds`` exists. The harness samples
``elapsed_seconds`` when it writes, so through a long command the field holds
the few seconds before the command started. ``running_seconds`` is the span
from the same ``started_at`` to the read instead. It is a clock reading and
nothing more: it advances the same for a job whose instance was lost.
"""

from __future__ import annotations

import json
import re
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

from ._jsonnum import is_finite_number, is_int
from .sim_batch import _aws_argv, job_uri
from .sim_batch_contract import BATCH_TERMINAL_STATES

if TYPE_CHECKING:  # pragma: no cover - typing only
    from .remote_transport import CommandRunner
    from .sim_batch import BatchConfig

#: A non-terminal job whose ``updated_at`` is older than this many seconds is
#: reported ``stale: true`` (three :data:`~klayout_tools.sim_batch.
#: BATCH_HEARTBEAT_INTERVAL_S` periods): a live runner that has not rewritten
#: its status in that long is far likelier lost with its instance than slow.
STALE_AFTER_S = 900.0

#: How long after ``job.json``'s ``timeout_seconds`` the fleet harness lets a
#: job command that ignored ``SIGTERM`` run before killing it (2am's
#: ``batch-fleet-harness.sh`` starts the command under ``timeout -k 30``).
KILL_GRACE_S = 30.0

#: The ``(state, detail)`` the harness writes immediately before it starts
#: the job command under the job's ``timeout_seconds``: the one record a
#: healthy job holds, frozen, for as long as its own budget.
_EXECUTING = ("running", "executing")

#: The one state that carries ``running_seconds``. ``interrupted`` has no
#: command running, and a terminal job's duration is the runner's own
#: ``elapsed_seconds``, which must not move between reads.
_RUNNING_STATE = "running"

#: The form a ``started_at`` must have to be measured from: a date, a time to
#: the second and, when it names a zone, ``Z`` or an offset within 23:59.
#: ``datetime.fromisoformat`` alone is too lenient for a duration: it reads a
#: bare date as midnight, a bare hour as ``:00:00`` and ``+00:99`` as
#: ``+01:39``, each of which is hours of run time nobody recorded.
_START_STAMP = re.compile(
    r"[0-9]{4}-[0-9]{2}-[0-9]{2}[T ][0-9]{2}:[0-9]{2}:[0-9]{2}(?:\.[0-9]+)?"
    r"(?:Z|[+-](?:[01][0-9]|2[0-3])(?::?[0-5][0-9])?)?"
)

#: States never reported stale whatever their age: the terminal ones, and
#: the ``pending`` state :func:`~klayout_tools.sim_batch_async.read_job_status`
#: reports for a job with no ``status.json`` yet.
_NEVER_STALE_STATES = frozenset(BATCH_TERMINAL_STATES) | {"pending"}

#: Bound of the one ``job.json`` read, the same as the payload's other
#: best-effort enrichment reads.
_SPEC_READ_TIMEOUT_S = 60.0


def clock_fields(
    config: BatchConfig,
    job_id: str,
    state: str,
    document: dict[str, Any],
    run: CommandRunner,
    now: datetime | None,
) -> dict[str, Any]:
    """:func:`running_fields` and :func:`stale_fields` of one read, measured
    against one sample of the clock so the two ages in a payload agree."""
    now = now or datetime.now(UTC)
    return {
        **running_fields(state, document, now),
        **stale_fields(config, job_id, state, document, run, now),
    }


def running_fields(
    state: str, document: dict[str, Any], now: datetime | None
) -> dict[str, Any]:
    """``{"running_seconds": age}`` for a ``running`` job, else ``{}``: the
    wall time from the record's ``started_at`` to this read.

    ``elapsed_seconds`` is the same span as the runner measured it at its last
    write; it is passed through untouched and this field is reported beside
    it. Nothing is claimed without a usable start: a ``started_at`` that is
    missing, not a full timestamp (:data:`_START_STAMP`) or later than the
    read gives ``{}``, not a negative duration or a stand-in zero. Every other
    state gives ``{}`` too.
    """
    started_at = document.get("started_at")
    if state != _RUNNING_STATE or not isinstance(started_at, str):
        return {}
    if not _START_STAMP.fullmatch(started_at):
        return {}
    age_s = _age_s(started_at, now)
    if age_s is None or age_s < 0:
        return {}
    return {"running_seconds": round(age_s, 1)}


def stale_fields(
    config: BatchConfig,
    job_id: str,
    state: str,
    document: dict[str, Any],
    run: CommandRunner,
    now: datetime | None,
) -> dict[str, Any]:
    """``{"stale": True, "stale_seconds": age}`` for a non-terminal job whose
    ``updated_at`` is older than its staleness threshold, else ``{}``.

    The threshold is :data:`STALE_AFTER_S`. A ``running`` / ``executing``
    record older than that is instead measured against the job's own budget
    (:func:`_executing_stale_after_s`): the later of :data:`STALE_AFTER_S`
    and the submitted ``timeout_seconds`` plus :data:`KILL_GRACE_S`, so a
    slow unit and a lost one read differently. The age is that of the
    record's own ``updated_at``, so time before that write -- queueing, an
    earlier attempt, fetching inputs -- spends none of the budget, and
    ``stale_seconds`` is the age itself, never the amount past the threshold.
    """
    age_s = _record_age_s(state, document.get("updated_at"), now)
    if age_s is None:
        return {}
    stale_after_s = STALE_AFTER_S
    if age_s > stale_after_s and (state, document.get("detail")) == _EXECUTING:
        stale_after_s = _executing_stale_after_s(config, job_id, run)
    if age_s <= stale_after_s:
        return {}
    return {"stale": True, "stale_seconds": round(age_s, 1)}


def _record_age_s(state: str, updated_at: Any, now: datetime | None) -> float | None:
    """Age in seconds of ``updated_at`` for a job that can be stale at all;
    ``None`` for a terminal or pending job and for a missing or unparseable
    ``updated_at`` -- never a stale claim without evidence."""
    if state in _NEVER_STALE_STATES:
        return None
    return _age_s(updated_at, now)


def _age_s(stamp: Any, now: datetime | None) -> float | None:
    """Seconds from the ISO-8601 ``stamp`` (UTC when it names no zone) to
    ``now``, negative for a stamp ahead of it; ``None`` when the stamp is
    missing, not a string or unparseable."""
    if not isinstance(stamp, str):
        return None
    try:
        parsed = datetime.fromisoformat(stamp.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return ((now or datetime.now(UTC)) - parsed).total_seconds()


def _executing_stale_after_s(
    config: BatchConfig, job_id: str, run: CommandRunner
) -> float:
    """The age a ``running`` / ``executing`` record must exceed to be stale:
    the later of :data:`STALE_AFTER_S` and the submitted ``timeout_seconds``
    plus :data:`KILL_GRACE_S` -- or :data:`STALE_AFTER_S` alone when the job
    spec states no timeout the harness would have run the job under."""
    timeout_s = _submitted_timeout_s(_read_job_spec(config, job_id, run))
    if timeout_s is None:
        return STALE_AFTER_S
    return max(STALE_AFTER_S, timeout_s + KILL_GRACE_S)


def _read_job_spec(
    config: BatchConfig, job_id: str, run: CommandRunner
) -> dict[str, Any] | None:
    """``job.json`` of ``job_id`` from one bounded read: ``None`` when the
    object is missing or unreadable, or is not a JSON object. Never raises
    -- a budget lookup must not fail a status read that succeeded."""
    argv = _aws_argv(config, "s3", "cp", f"{job_uri(config, job_id)}/job.json", "-")
    try:
        result = run(argv, _SPEC_READ_TIMEOUT_S)
        if result.returncode != 0:
            return None
        spec = json.loads(result.stdout or "")
    except Exception:  # timeout, spawn failure, not JSON
        return None
    return spec if isinstance(spec, dict) else None


def _submitted_timeout_s(spec: dict[str, Any] | None) -> float | None:
    """``job.json``'s ``timeout_seconds`` when it is a positive integer -- the
    form ``klt`` submits -- and ``None`` for any other value, which keeps
    :data:`STALE_AFTER_S` in force."""
    value = (spec or {}).get("timeout_seconds")
    if not (is_int(value) and is_finite_number(value)) or value <= 0:
        return None
    return float(value)
