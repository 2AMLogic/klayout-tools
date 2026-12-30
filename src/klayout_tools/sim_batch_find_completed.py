"""``klt sim <request> --find-completed``: the batch jobs that already ran a
request, found by its content identity (issue #12097).

Read only. It prepares the request the way a submit does, computes its
identity (:mod:`sim_batch_content_identity`), lists the job prefixes that carry
that identity (never the whole store, which holds tens of thousands of jobs),
and then reads only those jobs: ``job.json``'s
metadata, ``status.json`` and the runner identity file. No job's inputs are
downloaded, nothing is written to the store and nothing is launched.

A match is a job the listing found, whose ``job.json`` records the same
identity and whose units are a run of this request's. Everything else the
listing turned up is in ``not_matched`` with the reason. A request split over
several jobs is complete only when the matches that hold results cover every
unit.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from functools import partial
from typing import TYPE_CHECKING, Any

from . import (
    sim_batch,
    sim_batch_job_identity,
    sim_batch_pdk,
    sim_errors,
    sim_include_reader,
)
from ._batch_common import is_job_id
from .sim_batch_content_identity import (
    NOT_ESTABLISHED,
    content_identity,
    unit_slice,
)
from .sim_batch_contract import (
    _BATCH_SIM_SUCCESS_EXIT_CODES,
    BATCH_REPORT_FILENAME,
    BATCH_RUNNER_IDENTITY_FILENAME,
    BATCH_TERMINAL_STATES,
    BATCH_WAITING_STATES,
    BatchError,
)
from .sim_batch_netlist import BatchNetlist
from .sim_batch_read import read_job_object
from .sim_batch_transport import _run_checked
from .sim_errors import SimError
from .sim_exit_reason import status_exit_code
from .sim_request_overrides import _ignored_capacity_wait_note
from .sim_run_fingerprint import run_fingerprint

if TYPE_CHECKING:  # pragma: no cover - typing only
    from . import remote_transport
    from .sim_batch import BatchConfig
    from .sim_corner_point import CornerPoint

SCHEMA_VERSION = 1

#: ``error.code`` for a request kind the lookup does not cover.
UNSUPPORTED_CODE = "find_completed_unsupported_request"
#: ``error.code`` for a store that could not be listed or read.
STORE_UNREADABLE_CODE = "find_completed_store_unreadable"

#: What the lookup cannot see, said in every report.
SCOPE_NOTE = (
    "only jobs staged with a content identity are searched: a job staged by an "
    "earlier klt release, or from a request whose identity could not be "
    "established, carries none and is never reported"
)

#: Budget for the listing of the identity's job prefix.
_LIST_TIMEOUT_S = 600.0
#: Matching jobs read at a time.
_READ_WIDTH = 8


@sim_include_reader.scoped_deck_env
def _prepare(
    request_path: str,
    *,
    require_pdk_match: bool | None,
    pdk_root: str | None,
    timeout_s: float | None,
    budget_s: float | None,
    max_workers: int | None,
) -> tuple[Any, str | None, str | None]:
    """``(prepared request, identity, why there is none)``: the steps a
    ``--backend batch`` submit takes to its identity, and no further."""
    from . import sim  # the orchestrator: unloaded until a lookup runs

    request = sim_batch_pdk.apply_request_gate(
        sim.load_request(request_path), require_pdk_match
    )
    for field, kind in (("decks", "deck-list"), ("commands", "command-list")):
        if field in request:
            raise SimError(
                f"--find-completed does not support {kind} (`{field}`) requests",
                code=UNSUPPORTED_CODE,
            )
    sim_errors.refuse_non_finite_remote(request)
    resolved = sim._prepare_sim_request(
        request_path,
        request=request,
        artifacts_dir=None,
        backend="batch",
        max_workers=max_workers,
        hosts=None,
        budget_s=budget_s,
        resume=False,
        plot_dir=None,
        fail_fast_probe=None,
        fail_on_diagnostic=None,
        max_units_per_job=None,
        max_concurrent_jobs=None,
        capacity_wait_s=None,
        pdk_root=pdk_root,
        timeout_s=timeout_s,
    )
    sim_include_reader.set_deck_pdk_root((resolved.provenance_pdk or {}).get("root"))
    fingerprint, netlist, _, _ = run_fingerprint(resolved, resolved.corner_points)
    assert isinstance(netlist, BatchNetlist)  # what the batch backend captures
    identity, reason = content_identity(resolved, fingerprint, netlist)
    return resolved, identity, reason


def _list_identified_jobs(
    config: BatchConfig, identity: str, run: remote_transport.CommandRunner
) -> list[str]:
    """The ids of the jobs whose id carries ``identity``."""
    root = f"{config.jobs_prefix}/"
    prefix = root + sim_batch_job_identity.identity_job_prefix(identity)
    argv = sim_batch._aws_argv(
        config,
        "--output",
        "json",
        "s3api",
        "list-objects-v2",
        "--bucket",
        config.bucket,
        "--prefix",
        prefix,
        "--delimiter",
        "/",
        "--query",
        "CommonPrefixes[].Prefix",
    )
    what = "aws s3api list-objects-v2 (job prefixes)"
    result = _run_checked(run, argv, _LIST_TIMEOUT_S, what, redact=config.bucket)
    text = (result.stdout or "").strip()
    try:
        # No job under the prefix gives ``null``, or no output.
        found = json.loads(text) if text else None
    except ValueError as exc:
        raise BatchError(f"{what} gave unreadable output") from exc
    if found is None:
        return []
    if not isinstance(found, list) or not all(isinstance(p, str) for p in found):
        raise BatchError(f"{what} gave unreadable output")
    ids = {p[len(root) :].rstrip("/") for p in found if p.startswith(prefix)}
    return sorted(filter(is_job_id, ids))


def _head(
    config: BatchConfig, job_id: str, name: str, run: remote_transport.CommandRunner
) -> dict[str, Any] | None:
    from .sim_batch_async import _job_head  # imports sim_batch at load time

    head = _job_head(config, job_id, run, name=name)
    if head == {} and config.reuse_matching:
        raise BatchError(f"unreadable metadata for job {job_id}/{name}")
    return head


def read_document(
    config: BatchConfig, job_id: str, name: str, run: remote_transport.CommandRunner
) -> dict[str, Any] | None:
    """A job's JSON object ``name``: ``None`` when it is absent, ``{}`` when it
    is no JSON object. A store failure raises :class:`BatchError`; reuse also
    requires a readable document."""
    if _head(config, job_id, name, run) is None:
        return None
    text = read_job_object(config, job_id, name, "-", runner=run).stdout
    try:
        document = json.loads(text or "")
    except ValueError:
        document = None
    if isinstance(document, dict):
        return document
    if config.reuse_matching:
        raise BatchError(f"unreadable document for job {job_id}/{name}")
    return {}


def _job_results(
    config: BatchConfig, job_id: str, run: remote_transport.CommandRunner
) -> dict[str, Any]:
    """A matched job's state, runner release and whether it holds results.
    "Holds results" is what a collection accepts: ``done``, or ``failed`` on
    one of ``klt sim``'s own verdict exit codes, with a report to collect."""
    status = read_document(config, job_id, "status.json", run)
    reported = "pending" if status is None else status.get("state")
    known = (*BATCH_WAITING_STATES, *BATCH_TERMINAL_STATES, "pending")
    if config.reuse_matching and reported not in known:
        raise BatchError(f"unreadable state for job {job_id}/status.json")
    state = str(reported or "unknown")
    exit_code = status_exit_code(status or {})
    finished = state == "done" or (
        state == "failed" and exit_code in _BATCH_SIM_SUCCESS_EXIT_CODES
    )
    identity_name = f"outputs/{BATCH_RUNNER_IDENTITY_FILENAME}"
    runner_doc = read_document(config, job_id, identity_name, run) or {}
    version = runner_doc.get("runner_klt_version")
    report_name = f"outputs/{BATCH_REPORT_FILENAME}"
    return {
        "state": state,
        "exit_code": exit_code,
        "results_available": finished
        and _head(config, job_id, report_name, run) is not None,
        "runner_klt_version": version.strip()
        if isinstance(version, str) and version.strip()
        else None,
    }


def _examine(
    config: BatchConfig,
    identity: str,
    points: list[CornerPoint],
    run: remote_transport.CommandRunner,
    job_id: str,
) -> tuple[bool, dict[str, Any]]:
    """``(matched, entry)`` for one job the listing found."""

    def refused(reason: str) -> tuple[bool, dict[str, Any]]:
        return False, {"job_id": job_id, "reason": reason}

    head = _head(config, job_id, "job.json", run)
    if head is None:
        return refused("no job.json: the submit did not finish")
    metadata = sim_batch_job_identity._metadata_of(head)
    fields = sim_batch_job_identity.content_fields(metadata)
    if fields.get("input_sha256") != identity:
        return refused("job.json does not record this content identity")
    count = fields.get("unit_count")
    found = None
    if count and "units_sha256" in fields:
        found = unit_slice(points, count, fields["units_sha256"])
    if found is None:
        return refused("the job's units are not a run of this request's units")
    staged_at = head.get("LastModified")
    return True, {
        "job_id": job_id,
        **_job_results(config, job_id, run),
        "staged_at": staged_at if isinstance(staged_at, str) else None,
        "shard_index": fields.get("shard_index"),
        "shard_count": fields.get("shard_count"),
        "unit_start": found[0],
        "unit_count": count,
    }


def _splits(matches: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Per shard count among the matches, the shards found and missing."""
    found: dict[int, set[int]] = {}
    for match in matches:
        count = match["shard_count"]
        if count is None or count < 2 or match["shard_index"] is None:
            continue
        shards = found.setdefault(count, set())
        if match["results_available"]:
            shards.add(match["shard_index"])
    return [
        {
            "shard_count": count,
            "shards_found": sorted(shards),
            "shards_missing": sorted(set(range(count)) - shards),
        }
        for count, shards in sorted(found.items())
    ]


def _coverage(
    points: list[CornerPoint], matches: list[dict[str, Any]]
) -> dict[str, Any]:
    covered: set[int] = set()
    for match in matches:
        if match["results_available"]:
            start = match["unit_start"]
            covered.update(range(start, start + match["unit_count"]))
    missing = [p.corner_id for i, p in enumerate(points) if i not in covered]
    return {
        "unit_count": len(points),
        "complete": bool(points) and not missing,
        "missing_units": missing,
    }


@contextmanager
def _store_errors(config: BatchConfig, flag: str) -> Iterator[None]:
    try:
        yield
    except BatchError as exc:
        detail = str(exc).replace(config.bucket, "<bucket>")
        raise SimError(
            f"{flag} could not read the batch job store: {detail}",
            code=exc.code or STORE_UNREADABLE_CODE,
        ) from exc


def reread_results(
    config: BatchConfig,
    match: dict[str, Any],
    run: remote_transport.CommandRunner,
    *,
    flag: str,
) -> dict[str, Any]:
    """``match`` with its job's state and result evidence read again."""
    with _store_errors(config, flag):
        return {**match, **_job_results(config, match["job_id"], run)}


def search_matches(
    config: BatchConfig,
    identity: str,
    points: list[CornerPoint],
    run: remote_transport.CommandRunner,
    *,
    flag: str = "--find-completed",
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """``(matches, not matched)``, newest match first."""
    examine = partial(_examine, config, identity, points, run)
    with _store_errors(config, flag):
        job_ids = _list_identified_jobs(config, identity, run)
        with ThreadPoolExecutor(max_workers=_READ_WIDTH) as pool:
            examined = list(pool.map(examine, job_ids))
    matches = [entry for matched, entry in examined if matched]
    matches.sort(key=lambda m: (m["staged_at"] or "", m["job_id"]), reverse=True)
    return matches, [entry for matched, entry in examined if not matched]


def find_completed(
    request_path: str,
    *,
    require_pdk_match: bool | None = None,
    pdk_root: str | None = None,
    timeout_s: float | None = None,
    budget_s: float | None = None,
    max_workers: int | None = None,
    capacity_wait_s: float | None = None,
    runner: remote_transport.CommandRunner | None = None,
) -> dict[str, Any]:
    """The report of ``klt sim <request> --find-completed``.

    The keyword arguments are the ``klt sim`` flags that reach the request, so
    a job submitted with one is looked up with the same one.
    ``capacity_wait_s`` is ignored with a note: nothing is launched."""
    notes = []
    if capacity_wait_s is not None:
        reason = "--find-completed only reads, so there is no capacity to wait for"
        notes.append(_ignored_capacity_wait_note(capacity_wait_s, reason))
    resolved, identity, reason = _prepare(
        request_path,
        require_pdk_match=require_pdk_match,
        pdk_root=pdk_root,
        timeout_s=timeout_s,
        budget_s=budget_s,
        max_workers=max_workers,
    )
    points = resolved.corner_points
    matches: list[dict[str, Any]] = []
    not_matched: list[dict[str, Any]] = []
    if identity is not None:
        config = sim_batch.resolve_batch_config(
            resolved.request,
            corner_count=0,
            timeout_s=0.0,
            check_runner=False,
            check_budget_ceiling=False,
        )
        run = runner if runner is not None else sim_batch._run_subprocess
        matches, not_matched = search_matches(config, identity, points, run)
    report = {
        "schema_version": SCHEMA_VERSION,
        "lookup": "find_completed",
        "content_identity": {"sha256": identity, "unavailable_reason": reason},
        "searched": identity is not None,
        **_coverage(points, matches),
        "matches": matches,
        "splits": _splits(matches),
        "not_matched": not_matched,
        "not_established": list(NOT_ESTABLISHED),
        "scope": SCOPE_NOTE,
    }
    if notes:
        report["diagnostics"] = notes
    return report
