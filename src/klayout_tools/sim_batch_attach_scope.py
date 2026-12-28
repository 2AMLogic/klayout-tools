"""The units a ``--attach <job id>`` holds a batch job to (issue #11633).

A job attached by id is tied to the request only by what this client has on
record for it: a submit receipt whose digest matched, or a shard map listing
the job with these units. With a tie, the worker's own spelling of every id
is read as the complete report, as for a job this run submitted. Without
one, the report must cover the requested units by identity -- each requested
``corner_id`` in it, or each row the very unit a requested point names --
since an equal row count never establishes that. A shard map that narrows the
request to the job's own units is reported, so the change of scope is never
silent.

Covering by unit says which units the rows are, not what order they came in:
rows are passed on in the worker's report order.

Both facts travel by context, like a followed receipt
(:mod:`sim_batch_reattach`): collection runs synchronously in the thread
that decided them.

Split out of :mod:`sim_batch_corner_recovery` and :mod:`sim_batch_shards`,
which are at their file-size ceilings.
"""

from __future__ import annotations

import contextlib
import contextvars
import json
import os
from collections.abc import Iterator
from typing import Any

from ._broken_pipe import print_diagnostic
from .sim_batch_reattach import followed_job
from .sim_corner_point import CornerPoint

#: Whether the job being collected is tied to the units it is held to. The
#: default is "tied", so it fails open: a future thread-pool handoff of
#: collection must propagate its context.
_UNITS_TIED: contextvars.ContextVar[bool] = contextvars.ContextVar(
    "klt_batch_units_tied", default=True
)

#: ``(job id, environment.remote.shard block)`` of the attach being collected.
_SHARD_SCOPE: contextvars.ContextVar[tuple[str, dict[str, Any]] | None] = (
    contextvars.ContextVar("klt_attach_shard_scope", default=None)
)


@contextlib.contextmanager
def units_tied(tied: bool) -> Iterator[None]:
    """Collect a job whose tie to the requested units is ``tied``."""
    token = _UNITS_TIED.set(tied)
    try:
        yield
    finally:
        _UNITS_TIED.reset(token)


def matches_sample(corner: dict[str, Any], point: CornerPoint) -> bool:
    """Whether a report row is ``point``'s Monte Carlo sample (both unsampled,
    or the same sample index and drawn seeds)."""
    sample = corner["monte_carlo"]
    if point.mc_seed is None:
        return sample is None
    return (
        sample["sample_index"] == point.sample_index
        and sample["seed"] == point.mc_seed["rndseed"]
        and sample["process_seed"] == point.mc_seed["process_seed"]
        and sample["mismatch_seed"] == point.mc_seed["mismatch_seed"]
    )


def same_unit(corner: dict[str, Any], point: CornerPoint) -> bool:
    """Whether a report row ran ``point``, judged by the axes every
    ``corner_id`` spelling agrees on: process, supplies, temperature and the
    Monte Carlo sample. A row without them identifies no unit."""
    try:
        return (
            corner["process"] == point.process
            and corner["supply_v"] == point.supply_v
            and corner["temperature_c"] == point.temperature_c
            and matches_sample(corner, point)
        )
    except (KeyError, TypeError):
        return False


def covers_by_unit(corners: list[dict[str, Any]], points: list[CornerPoint]) -> bool:
    """Whether ``corners`` are ``points`` one for one. Two points that share
    those axes (a variant or a parameter apart) want the same row, so their
    ids are required."""
    rows = list(corners)
    for point in points:
        found = [row for row in rows if same_unit(row, point)]
        if len(found) != 1:
            return False
        rows.remove(found[0])
    return not rows


def _reported_ids(corners: list[dict[str, Any]]) -> set[str]:
    return {
        cid for row in corners if isinstance(cid := row.get("corner_id"), str) and cid
    }


def _unreported(points: list[CornerPoint], reported: set[str]) -> list[str]:
    return [p.corner_id for p in points if p.corner_id not in reported]


def missing_corner_ids(
    job_id: str, corners: list[dict[str, Any]], points: list[CornerPoint]
) -> list[str]:
    """The requested corner ids a collected report does not cover.

    An attached job no receipt or shard map ties to the request must cover it
    by unit, so a report for other corners is refused rather than graded as
    the request's own (issue #11633). Any other job may return its worker's
    own spelling of the ids only when it spells *every* one its own way: a
    report naming some requested ids and not others is refused. A followed
    job must also return one distinct id per unit, and one joined to its
    shard siblings or to checkpointed rows needs each requested id itself."""
    reported = _reported_ids(corners)
    missing = _unreported(points, reported)
    if not missing:
        return []
    followed = followed_job(job_id)
    if followed is None and not _UNITS_TIED.get():
        return [] if covers_by_unit(corners, points) else missing
    if len(missing) != len(points):
        return missing
    if followed is None:
        return []
    complete = len(reported) == len(corners) == len(points)
    return [] if complete and not followed.require_corner_ids else missing


def map_entry_for(
    artifacts_dir: str, job_id: str
) -> tuple[dict[str, Any], dict[str, Any]] | None:
    """The shard map in ``artifacts_dir`` and its entry for ``job_id``, or
    ``None`` when there is no readable map there or none lists the job."""
    from . import sim_batch

    try:
        path = os.path.join(artifacts_dir, sim_batch.BATCH_SHARDS_FILENAME)
        with open(path, encoding="utf-8") as handle:
            document = json.load(handle)
        return document, next(
            e for e in document["shards"] if e.get("job_id") == job_id
        )
    except (OSError, ValueError, KeyError, TypeError, StopIteration):
        return None


def map_ties_units(
    artifacts_dir: str, job_id: str, corner_points: list[CornerPoint]
) -> bool:
    """Whether the shard map in ``artifacts_dir`` lists ``job_id`` as having
    been sent exactly ``corner_points``, by their digest and their ids."""
    from . import sim_batch

    found = map_entry_for(artifacts_dir, job_id)
    if found is None:
        return False
    units = [point.corner_id for point in corner_points]
    entry = found[1]
    return (
        entry.get("units_sha256") == sim_batch._units_digest(corner_points)
        and entry.get("units", units) == units
    )


def note_shard_scope(
    attach_job_id: str | None,
    request_points: list[CornerPoint],
    corner_points: list[CornerPoint],
    artifacts_dir: str | None,
) -> None:
    """Record that the shard map narrowed ``attach_job_id``'s request from
    ``request_points`` to the job's own ``corner_points``, saying so on
    stderr; nothing to record when no job is attached or the job is held to
    the whole request."""
    _SHARD_SCOPE.set(None)
    if attach_job_id is None:
        return
    scope = _shard_scope(request_points, corner_points)
    if scope is None:
        return
    from . import sim_batch

    first = scope["unit_start"]
    last = first + scope["unit_count"] - 1
    print_diagnostic(
        f"klt sim: notice: --attach {attach_job_id}: the shard map in "
        f"{artifacts_dir} narrows this request's {scope['request_unit_count']} "
        f"units to the {scope['unit_count']} that job was sent (units "
        f"{first}-{last} of the request); --attach a "
        f"{sim_batch.BATCH_SHARDS_FILENAME} there collects the whole request"
    )
    _SHARD_SCOPE.set((attach_job_id, scope))


def _shard_scope(
    request_points: list[CornerPoint], corner_points: list[CornerPoint]
) -> dict[str, Any] | None:
    """Where ``corner_points`` sit in ``request_points``, when a strict
    contiguous slice of it; ``None`` otherwise."""
    count = len(corner_points)
    if not count or count >= len(request_points):
        return None
    ids = [point.corner_id for point in request_points]
    wanted = [point.corner_id for point in corner_points]
    starts = range(len(ids) - count + 1)
    start = next((i for i in starts if ids[i : i + count] == wanted), None)
    if start is None:
        return None
    return {
        "unit_start": start,
        "unit_count": count,
        "request_unit_count": len(request_points),
    }


def shard_environment(
    job_id: str, environment: dict[str, Any] | None
) -> dict[str, Any] | None:
    """``environment`` with the ``shard`` block of the narrowed attach to
    ``job_id``, if that is the attach being collected."""
    recorded = _SHARD_SCOPE.get()
    if environment is None or recorded is None or recorded[0] != job_id:
        return environment
    return {**environment, "shard": recorded[1]}
