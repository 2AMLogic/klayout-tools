"""The units a ``--attach <job id>`` holds a batch job to (issue #11633).

A direct attach needs exactly one distinct row per requested unit, and each
row must agree with its unit's coordinates, under the requested ID or a
worker's own. A matching receipt or shard map says which units the job was
sent, not what its report measured, so it lifts only the check of the job's
submitted request (process sections and mismatch settings absent from the
report). Staged model files are checked either way: their bytes can change
under an unchanged request. The report records any narrowing by the shard map
or a submit receipt.

Covering by unit says which units the rows are, not what order they came in:
rows are passed on in the worker's report order. A row matched under a
worker's own ID is noted (:func:`sim_corner_report.note_row_units`) so the
statistics that join on requested IDs still find it.

Beside an adopted legacy shard map the drawn seeds have one owner,
:mod:`sim_batch_legacy_fingerprint` (issue #11555): a row under its requested
ID that differs from its unit only in the seeds is admitted here, then set
aside by that check as an unrun unit. Everywhere else it is refused.

Both facts travel by context, like a followed receipt
(:mod:`sim_batch_reattach`): collection runs synchronously in the thread
that decided them.

Split out of :mod:`sim_batch_corner_recovery`, :mod:`sim_batch_shards` and
:mod:`sim_batch_reattach`, which are at their file-size ceilings.
"""

from __future__ import annotations

import contextlib
import contextvars
import json
import os
from collections.abc import Callable, Iterator
from functools import partial
from typing import TYPE_CHECKING, Any

from . import sim_batch_legacy_fingerprint, sim_batch_receipt
from ._broken_pipe import print_diagnostic
from .sim_batch_contract import BatchError
from .sim_batch_corner_jobs import AttachEvidence
from .sim_batch_reattach import followed_job
from .sim_corner_point import CornerPoint
from .sim_corner_report import (
    UNIT_FIELDS,
    monte_carlo_report,
    note_row_units,
    unit_report_fields,
)
from .sim_errors import SimError
from .sim_netlist_scope import UNVERIFIED_CLOSURE

if TYPE_CHECKING:  # pragma: no cover - typing only
    from .sim_batch import BatchConfig
    from .sim_batch_netlist import BatchNetlist

#: The direct attach's ``(verifier, seeds_deferred)``: the check of settings the
#: row does not report, and whether an adopted map's check follows. ``None``
#: selects the fresh-submit/resume rules. Any thread-pool handoff must propagate
#: this context, or it would skip direct attach validation.
_ATTACH_SCOPE: contextvars.ContextVar[
    tuple[Callable[[list[CornerPoint], Any], None], bool] | None
] = contextvars.ContextVar("klt_batch_attach_scope", default=None)

#: ``(job id, environment.remote.shard block)`` of the attach being collected.
_SHARD_SCOPE: contextvars.ContextVar[tuple[str, dict[str, Any]] | None] = (
    contextvars.ContextVar("klt_attach_shard_scope", default=None)
)


@contextlib.contextmanager
def direct_attach_scope(
    verify_evidence: Callable[[list[CornerPoint], Any], None],
    *,
    seeds_deferred: bool = False,
) -> Iterator[None]:
    """Validate a direct attach, with or without proof of its submitted units.
    ``seeds_deferred`` only when the caller then runs
    :func:`sim_batch_legacy_fingerprint.verified_attach` on the rows."""
    token = _ATTACH_SCOPE.set((verify_evidence, seeds_deferred))
    try:
        yield
    finally:
        _ATTACH_SCOPE.reset(token)


def direct_attach() -> bool:
    """Whether a direct attach is being collected, which holds its report to
    the requested units even when there are none."""
    return _ATTACH_SCOPE.get() is not None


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


def _sample_values_match(
    corner: dict[str, Any], point: CornerPoint, seeds_deferred: bool
) -> bool:
    if point.mc_seed is None:
        return corner["monte_carlo"] is None
    sample = corner["monte_carlo"]
    drawn = sim_batch_legacy_fingerprint.seed_evidence(corner, point) is None
    if sample["sample_index"] != point.sample_index or not (drawn or seeds_deferred):
        return False
    expected = monte_carlo_report(point) or {}
    return (
        # Injected values are drawn from the seeds, so they differ with them.
        (not drawn or sample.get("injected", []) == expected.get("injected", []))
        and sample.get("mismatch_scale") == point.mc_seed.get("mismatch_scale")
        and sample.get("seed_mode", "derived")
        == point.mc_seed.get("seed_mode", "derived")
        and sample.get("seed_scope", "per_corner")
        == point.mc_seed.get("seed_scope", "per_corner")
    )


def _waveform_rails_match(corner: dict[str, Any], point: CornerPoint) -> bool:
    """Whether the row scaled the supply sources ``point`` asks to have scaled
    (``supply_waveforms``, keyed by rail). The levels are computed as the
    corner runs, so an errored row, which may never have run, can omit them."""
    rails = set(corner.get("supply_waveforms") or ())
    if not rails and corner.get("status") == "error":
        return True
    return rails == set(point.supply_waveforms)


def same_unit(
    corner: dict[str, Any], point: CornerPoint, *, seeds_deferred: bool = False
) -> bool:
    """Check the reported unit coordinates independently of its ID spelling;
    ``seeds_deferred`` leaves the drawn seeds to the adopted map's check."""
    try:
        reported = {name: corner[name] for name in UNIT_FIELDS if corner.get(name)}
        return (
            corner["process"] == point.process
            and corner["supply_v"] == point.supply_v
            and corner["temperature_c"] == point.temperature_c
            and reported == unit_report_fields(point)
            and _waveform_rails_match(corner, point)
            and corner.get("variant") == point.variant
            and _sample_values_match(corner, point, seeds_deferred)
        )
    except (KeyError, TypeError):
        return False


def _missing_problem(missing: list[str], expected: int) -> str:
    return (
        f"has no result for {len(missing)} of {expected} requested "
        f"corner(s), first {missing[0]!r}"
    )


def _contradiction_problem(contradicting: list[str], expected: int) -> str:
    return (
        f"has a row that does not match its requested unit's coordinates for "
        f"{len(contradicting)} of {expected} requested corner(s), first "
        f"{contradicting[0]!r}"
    )


def _row_count_problem(returned: int, expected: int) -> str | None:
    if returned == expected:
        return None
    return f"has {returned} corner rows for {expected} requested corner(s)"


def _match_units(
    corners: list[dict[str, Any]],
    points: list[CornerPoint],
    *,
    seeds_deferred: bool,
) -> tuple[str | None, list[tuple[dict[str, Any], str]]]:
    """Hold a direct attach's rows to ``points``, one distinct row per unit.

    Every row agrees with its unit's coordinates, under the requested ID or a
    worker's own. Returns ``(problem, pairs)``: ``pairs`` is ``(row, requested
    corner_id)`` for each row matched under a worker's ID.
    """
    rows = {
        cid: row
        for row in corners
        if isinstance(cid := row.get("corner_id"), str) and cid
    }
    if len(rows) != len(corners):
        return "has missing or duplicate corner_id values", []
    requested = {point.corner_id: point for point in points}

    # Reserve exact IDs for their corresponding points. Another row cannot
    # make up for a contradiction between a row's ID and its coordinates.
    respelled = [row for cid, row in rows.items() if cid not in requested]
    pairs = []
    missing = []
    contradicting = []
    for cid, point in requested.items():
        if cid in rows:
            if not same_unit(rows[cid], point, seeds_deferred=seeds_deferred):
                contradicting.append(cid)
            continue
        matching = [row for row in respelled if same_unit(row, point)]
        if len(matching) != 1:
            missing.append(cid)
            continue
        respelled.remove(matching[0])
        pairs.append((matching[0], cid))
    if contradicting:
        return _contradiction_problem(contradicting, len(points)), []
    if missing:
        return _missing_problem(missing, len(points)), []
    return _row_count_problem(len(corners), len(points)), pairs


def report_scope_problem(
    job_id: str,
    corners: list[dict[str, Any]],
    points: list[CornerPoint],
    *,
    environment: Any = None,
) -> str | None:
    """Describe unusable unit coverage before the report is graded."""
    direct = _ATTACH_SCOPE.get()
    if direct is not None:
        verify_evidence, seeds_deferred = direct
        problem, pairs = _match_units(corners, points, seeds_deferred=seeds_deferred)
        if problem is None:
            verify_evidence(points, environment)
            note_row_units(pairs)
        return problem

    rows = {
        cid: row
        for row in corners
        if isinstance(cid := row.get("corner_id"), str) and cid
    }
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
    artifacts_dir: str, job_id: str, request: dict[str, Any]
) -> tuple[dict[str, Any], dict[str, Any]] | None:
    """Find a shard entry for this job in a map fingerprinting this request: a
    submit-only map's request digest, or a blocking run's dispatch digest."""
    from . import sim_batch, sim_batch_shards

    try:
        path = os.path.join(artifacts_dir, sim_batch.BATCH_SHARDS_FILENAME)
        with open(path, encoding="utf-8") as handle:
            document = json.load(handle)
        if not isinstance(document, dict) or (
            sim_batch_shards.shard_map_mismatch(document, request, require_digest=True)
            is not None
        ):
            return None
        return document, next(
            e
            for e in document["shards"]
            if isinstance(e, dict) and e.get("job_id") == job_id
        )
    except (OSError, ValueError, KeyError, TypeError, StopIteration):
        return None


def map_ties_units(
    artifacts_dir: str,
    job_id: str,
    corner_points: list[CornerPoint],
    request: dict[str, Any],
) -> bool:
    """Match the original request fingerprint as well as the shard's unit IDs.
    A dispatch digest alone narrows the request but does not tie the job."""
    found = map_entry_for(artifacts_dir, job_id, request)
    return (
        found is not None
        and found[0].get("request_sha256") is not None
        and entry_matches_units(found[1], corner_points)
    )


def entry_matches_units(entry: dict[str, Any], points: list[CornerPoint]) -> bool:
    """Match the ordered ID digest and the explicit IDs when the map has both."""
    from . import sim_batch

    ids = [point.corner_id for point in points]
    return (
        entry.get("units_sha256") == sim_batch._ids_digest(ids)
        and entry.get("units", ids) == ids
    )


def note_shard_scope(
    attach_job_id: str | None,
    request_points: list[CornerPoint],
    corner_points: list[CornerPoint],
    artifacts_dir: str | None,
    *,
    from_map: bool = True,
) -> None:
    """Record that a record in ``artifacts_dir`` (the shard map if
    ``from_map``, else the job's submit receipt) narrowed ``attach_job_id``'s
    request from ``request_points`` to the job's own ``corner_points``, saying
    so on stderr; nothing to record when no job is attached or the job is held
    to the whole request."""
    # No reset token, unlike `direct_attach_scope`: the record is read after
    # this call's caller returns, so each attach clears the last one here.
    _SHARD_SCOPE.set(None)
    note_row_units([])
    if attach_job_id is None:
        return
    scope = _shard_scope(request_points, corner_points)
    if scope is None:
        return
    from . import sim_batch

    first = scope["unit_start"]
    where = (
        "not one contiguous run of the request"
        if first is None
        else f"units {first}-{first + scope['unit_count'] - 1} of the request"
    )
    record = "the shard map" if from_map else "the job's submit receipt"
    whole = (
        f"; --attach a {sim_batch.BATCH_SHARDS_FILENAME} there collects the whole "
        "request"
        if from_map
        else ""
    )
    print_diagnostic(
        f"klt sim: notice: --attach {attach_job_id}: {record} in "
        f"{artifacts_dir} narrows this request's {scope['request_unit_count']} "
        f"units to the {scope['unit_count']} that job was sent ({where}){whole}"
    )
    _SHARD_SCOPE.set((attach_job_id, scope))


def _shard_scope(
    request_points: list[CornerPoint], corner_points: list[CornerPoint]
) -> dict[str, Any] | None:
    """How ``corner_points`` narrow ``request_points``; ``None`` when they do
    not. ``unit_start`` is ``None`` for units that are not one contiguous run
    of the request, as a resumed shard map's job can be sent."""
    count = len(corner_points)
    if not count or count >= len(request_points):
        return None
    ids = [point.corner_id for point in request_points]
    wanted = [point.corner_id for point in corner_points]
    starts = range(len(ids) - count + 1)
    start = next((i for i in starts if ids[i : i + count] == wanted), None)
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


def attach_recorded_job(
    *,
    config: BatchConfig,
    job_id: str,
    attach_evidence: AttachEvidence,
    corner_points: list[Any],
    netlist_path: str,
    batch_netlist: BatchNetlist,
    timeout_s: float,
    keep_artifacts: bool,
    want_waveforms: bool,
    artifacts_dir: str,
    request: dict[str, Any],
    measurements_spec: list[dict[str, Any]],
    request_dir: str | None,
) -> tuple[list[dict[str, Any]], str | None, dict[str, Any] | None]:
    """``--attach <job_id>`` on a job or shard (issue #2978): verify the
    request against the local submit receipt -- its request digest, top-deck
    digest and, since issue #8400, include-closure key, each before any poll,
    collection or launch -- then collect the job without submitting it.
    A closure that only the nonces of worker-read includes keep from the
    receipt's is collected too, and the report names those entries as
    unverified (issue #11346). Beside an adopted map the rows then get its
    check of the drawn seeds (issue #11555).
    ``BatchError`` becomes the ``SimError`` every backend entry point raises.
    """
    from .sim_batch import _run_batch_job
    from .sim_batch_attach_process import verify_unit_evidence
    from .sim_batch_submit_contract import mapped_submission

    checked = sim_batch_receipt.check_attach_receipt(
        artifacts_dir,
        job_id,
        request,
        batch_netlist.sha256,
        batch_netlist.closure_key(),
    )
    tied = checked.receipt_matched or map_ties_units(
        artifacts_dir, job_id, corner_points, request
    )
    verify_evidence = partial(
        verify_unit_evidence,
        config,
        job_id,
        request,
        netlist_path,
        request_dir,
        batch_netlist,
        tied=tied,
    )
    # Read once: admitting other seeds and setting them aside must not disagree.
    adoption = sim_batch_legacy_fingerprint.directory_adoption(artifacts_dir)
    try:
        with direct_attach_scope(verify_evidence, seeds_deferred=adoption is not None):
            corners, engine_version, environment = _run_batch_job(
                config=config,
                job_id=job_id,
                corner_points=corner_points,
                netlist_path=netlist_path,
                timeout_s=timeout_s,
                keep_artifacts=keep_artifacts,
                want_waveforms=want_waveforms,
                artifacts_dir=artifacts_dir,
                request=request,
                measurements_spec=measurements_spec,
                request_dir=request_dir,
                attach=True,
                attach_evidence=attach_evidence,
                batch_netlist=batch_netlist,
                recorded_submission=mapped_submission(artifacts_dir, job_id),
            )
    except BatchError as exc:
        raise SimError(f"batch backend failed: {exc}", code=exc.code) from exc
    environment = shard_environment(job_id, environment)
    if checked.closure_verified:
        sim_batch_receipt.note_closure_verification(environment, "receipt")
    elif checked.unverified and environment is not None:
        environment[UNVERIFIED_CLOSURE] = list(checked.unverified)
    return sim_batch_legacy_fingerprint.verified_attach(
        (corners, engine_version, environment),
        adoption,
        corner_points,
        measurements_spec,
    )
