"""The units a ``--attach <job id>`` holds a batch job to (issue #11633).

A direct attach needs exactly one distinct row per requested unit. A row
using the requested ID must agree with its coordinates. Without a matching
receipt or shard map, a row with a worker-specific ID also needs matching
coordinates. With either record, a complete report can use worker-specific
IDs throughout. The report records any narrowing by the shard map.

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

#: Whether a direct attach is tied to the requested units. ``None`` selects
#: the fresh-submit/resume rules. Any thread-pool handoff must propagate this
#: context, or it would skip direct attach validation.
_ATTACH_TIE: contextvars.ContextVar[bool | None] = contextvars.ContextVar(
    "klt_batch_attach_tie", default=None
)

#: ``(job id, environment.remote.shard block)`` of the attach being collected.
_SHARD_SCOPE: contextvars.ContextVar[tuple[str, dict[str, Any]] | None] = (
    contextvars.ContextVar("klt_attach_shard_scope", default=None)
)


@contextlib.contextmanager
def direct_attach_scope(tied: bool) -> Iterator[None]:
    """Validate a direct attach, with or without proof of its submitted units."""
    token = _ATTACH_TIE.set(tied)
    try:
        yield
    finally:
        _ATTACH_TIE.reset(token)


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
    """Check the reported unit coordinates independently of its ID spelling."""
    try:
        return (
            corner["process"] == point.process
            and corner["supply_v"] == point.supply_v
            and corner["temperature_c"] == point.temperature_c
            and corner.get("params", {}) == point.params
            and corner.get("options", {}) == point.options
            and corner.get("variant") == point.variant
            and matches_sample(corner, point)
        )
    except (KeyError, TypeError):
        return False


def _consume_unit(rows: list[dict[str, Any]], point: CornerPoint) -> bool:
    matching = [index for index, row in enumerate(rows) if same_unit(row, point)]
    if len(matching) != 1:
        return False
    del rows[matching[0]]
    return True


def _missing_problem(missing: list[str], expected: int) -> str:
    return (
        f"has no result for {len(missing)} of {expected} requested "
        f"corner(s), first {missing[0]!r}"
    )


def _row_count_problem(returned: int, expected: int) -> str | None:
    if returned == expected:
        return None
    return f"has {returned} corner rows for {expected} requested corner(s)"


def _direct_attach_problem(
    rows: dict[str, dict[str, Any]],
    row_count: int,
    points: list[CornerPoint],
    *,
    tied: bool,
) -> str | None:
    if len(rows) != row_count:
        return "has missing or duplicate corner_id values"
    requested = {point.corner_id: point for point in points}
    if tied and requested.keys().isdisjoint(rows):
        return _row_count_problem(row_count, len(points))

    # Reserve exact IDs for their corresponding points. Another row cannot
    # make up for a contradiction between a row's ID and its coordinates.
    respelled = (
        [] if tied else [row for cid, row in rows.items() if cid not in requested]
    )
    missing = []
    for cid, point in requested.items():
        row = rows.get(cid)
        covered = (
            same_unit(row, point)
            if row is not None
            else _consume_unit(respelled, point)
        )
        if not covered:
            missing.append(cid)
    if missing:
        return _missing_problem(missing, len(points))
    return _row_count_problem(row_count, len(points))


def report_scope_problem(
    job_id: str, corners: list[dict[str, Any]], points: list[CornerPoint]
) -> str | None:
    """Describe unusable unit coverage before the report is graded."""
    rows = {
        cid: row
        for row in corners
        if isinstance(cid := row.get("corner_id"), str) and cid
    }
    tied = _ATTACH_TIE.get()
    if tied is not None:
        return _direct_attach_problem(rows, len(corners), points, tied=tied)

    missing = [point.corner_id for point in points if point.corner_id not in rows]
    if not missing:
        return None
    if len(missing) == len(points):
        followed = followed_job(job_id)
        complete = len(rows) == len(corners) == len(points)
        if followed is None or (complete and not followed.require_corner_ids):
            return None
    return _missing_problem(missing, len(points))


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
