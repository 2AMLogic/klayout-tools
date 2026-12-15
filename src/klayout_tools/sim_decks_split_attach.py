"""``--attach <shard map>`` for a split deck list (issues #5378, #9904).

Split from :mod:`sim_decks_split` when that module reached its file-size
ceiling. Attaching is collect-only: every shard the map records is
collected and merged like the blocking run, and nothing is launched -- a
shard still awaiting launch after checking the fleet needs the request
re-run with ``--submit-only`` (:mod:`sim_decks_split_submit`), which
launches it under the same job id. A plain attach says so before it waits
on such a shard; ``--collect-partial`` reports it unlaunched with the same
remedy. A deck of the request that no shard carries (a blocking ``--resume``
skipped it on a verified completion record) comes back from that record, in
request order; one with no usable record is reported as an error unit.
"""

from __future__ import annotations

import json
import os
import sys
from functools import partial
from typing import TYPE_CHECKING, Any

from . import (
    output_lock,
    sim_batch,
    sim_batch_plan,
    sim_batch_shards,
    sim_decks,
    sim_decks_attach,
    sim_decks_collect,
    sim_decks_resume,
    sim_decks_split,
)
from .output_lock import OutputLockError
from .sim_batch_cancel import terminal_or_cancelled
from .sim_batch_contract import BATCH_JOB_CANCELLED_CODE, CANCELLED_STATE
from .sim_batch_transport import PENDING_STATE
from .sim_decks_split_failure import failure_report, held_back_report
from .sim_decks_split_launch import (
    ENDED_STATES,
    UNLAUNCHED_REMEDY,
    WORKER_STATES,
    note_unlaunched_shard,
    read_shard_state,
    reported_fleet_state,
)
from .sim_decks_split_manifest import SLICES_KEY, record_evidence, takes_evidence
from .sim_errors import SimError

if TYPE_CHECKING:
    from collections.abc import Callable
    from contextlib import ExitStack

#: Per-unit diagnostic code of a shard still running under ``--collect-partial``.
SHARD_UNFINISHED_CODE = "batch_shard_unfinished"
#: Per-unit diagnostic code of a shard whose job is gone / never submitted.
SHARD_LOST_CODE = "lost_shard"
#: Per-unit diagnostic code of a deck that no shard of the map carries and no
#: verified completion record covers.
DECK_NOT_SUBMITTED_CODE = "batch_deck_not_submitted"


def own_deck_output(
    ownership: ExitStack, outdir: str, attach_job_id: str | None
) -> None:
    """Use the map directory lock when it covers the output directory.

    Taking the ancestor lock covers both directories. Separate roots only need
    the map lock while writing evidence.
    """
    root = output_lock.canonical_dir(outdir)
    if attach_job_id is not None and attach_job_id.endswith(".json"):
        map_dir = output_lock.canonical_dir(os.path.dirname(attach_job_id))
        if os.path.commonpath((map_dir, root)) == map_dir:
            root = map_dir
    ownership.enter_context(output_lock.hold_output_dir(root))


def attach(
    request: dict[str, Any],
    worker_request: dict[str, Any],
    attach_job_id: str,
    *,
    request_dir: str,
    outdir: str,
    collect_partial: bool,
    units: list[dict[str, Any]],
) -> dict[str, Any]:
    """``--attach`` for a deck list: a shard map (``*.json``) collects every
    shard of a split run; anything else is the one job id of an unsplit run.
    ``units`` is the request's planned decks, in request order."""
    if attach_job_id.endswith(".json"):
        report = attach_split(
            request,
            attach_job_id,
            request_dir=request_dir,
            outdir=outdir,
            collect_partial=collect_partial,
        )
        return _fold_unsubmitted_decks(
            report, units, request_dir=request_dir, outdir=outdir
        )
    return sim_decks_attach.attach_single_job(
        request, worker_request, attach_job_id, outdir=outdir
    )


def _fold_unsubmitted_decks(
    report: dict[str, Any],
    units: list[dict[str, Any]],
    *,
    request_dir: str,
    outdir: str,
) -> dict[str, Any]:
    """Complete a split report with the decks the shard map does not carry.

    A blocking ``--resume`` submits only the decks without a verified
    completion record, so the map it leaves covers just those. Every other deck
    of the request is read back from its record under ``outdir``, as the
    blocking run reads it, and the report returns to request order. A deck with
    no usable record is reported as an error unit: an attach never passes with
    a requested deck missing."""
    covered = {unit["id"] for unit in report["units"]}
    missing = [unit for unit in units if unit["id"] not in covered]
    if not missing:
        return report
    # The fleet's engine cannot be probed here, so records match on the rest of
    # their key, as in a blocking batch resume.
    found = sim_decks_resume._find_resumable(
        missing, staging_root=request_dir, outdir=outdir, engine_version=None
    )
    recovered = {missing[index]["id"]: record for index, record in found.items()}
    lost = [unit for unit in missing if unit["id"] not in recovered]
    if lost:
        message = (
            f"deck(s) {', '.join(unit['id'] for unit in lost)} are in no shard of "
            "the map and have no verified completion record under the output "
            "directory; run them again, with --resume and the same -o"
        )
        report["units"] = [
            *report["units"],
            *(
                sim_decks._failed_deck_unit(unit, DECK_NOT_SUBMITTED_CODE, message)
                for unit in lost
            ),
        ]
    resumed = {
        index: recovered[unit["id"]]
        for index, unit in enumerate(units)
        if unit["id"] in recovered
    }
    return sim_decks_resume._apply_resume(report, units, resumed)


def attach_split(
    request: dict[str, Any],
    manifest_path: str,
    *,
    request_dir: str,
    outdir: str,
    collect_partial: bool,
) -> dict[str, Any]:
    """``--attach <shard map>`` for a split deck list: collect every shard
    the map records and merge them like the blocking run. The map must belong
    to this request; with ``collect_partial`` each shard's ``status.json`` is
    read once and a shard not in a terminal state reports its decks as
    unfinished instead of being waited for."""
    slices, entries = _load_shard_map(request, manifest_path)
    reports: list[dict[str, Any]] = []
    shards: list[dict[str, Any]] = []
    unfinished: list[dict[str, Any]] = []
    for index, ids in enumerate(slices):
        entry = entries[index]
        job_id = str(entry["job_id"])
        sub = sim_decks_split._slice_request(request, ids)
        _files, worker = sim_decks.stage_deck_job(sub, request_dir=request_dir)
        units = worker[sim_decks.DECKS_FIELD]
        record = partial(_record_evidence, manifest_path, index, entry)
        try:
            config = sim_batch.resolve_batch_config(
                sub,
                corner_count=1,
                timeout_s=sim_batch_plan.deck_serial_worst_s(units),
            )
            report, state = _attach_shard(
                config, job_id, entry, worker, outdir, collect_partial, request, record
            )
        except sim_batch.BatchError as exc:
            if exc.code != BATCH_JOB_CANCELLED_CODE:
                raise SimError(f"batch backend failed: {exc}", code=exc.code) from exc
            # The poll hook has recorded it; a poll stand-in without one has not.
            record(CANCELLED_STATE)
            sim_decks._install_unit_trees(units, outdir=outdir, source_root=None)
            report = failure_report(
                worker, code=exc.code, message=str(exc), outdir=outdir
            )
            state = "failed"
        if state not in ("collected", "failed"):
            unfinished.append(
                {"index": index, "job_id": job_id, "state": state, "unit_ids": ids}
            )
        reports.append(report)
        summary = sim_decks_split._shard_summary(index, ids, job_id, state)
        remote = report["environment"]["remote"]
        if "max_launch_attempts" in remote:
            summary["max_launch_attempts"] = remote["max_launch_attempts"]
        shards.append(summary)
    extra = config.launch_environment(shards=shards)
    if unfinished:
        extra.update(unfinished_shards=unfinished, resumable=True)
    return sim_decks_split.merge_reports(
        reports, shards, outdir=outdir, shard_map=manifest_path, extra_remote=extra
    )


def _load_shard_map(
    request: dict[str, Any], manifest_path: str
) -> tuple[list[list[str]], dict[int, dict[str, Any]]]:
    """Read and validate a deck-list shard map against ``request``; return its
    deck-id slices and per-shard entries."""
    sim_batch_shards.check_shard_map_filename(manifest_path)
    try:
        with open(manifest_path, encoding="utf-8") as handle:
            document = json.load(handle)
        slices = [list(ids) for ids in document[SLICES_KEY]]
        entries = {int(e["index"]): e for e in document["shards"]}
        for index, ids in enumerate(slices):
            if entries[index]["units_sha256"] != sim_batch._ids_digest(ids):
                raise ValueError(f"shard {index} digest does not match its decks")
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise SimError(
            f"--attach: shard map {manifest_path} is not a deck-list shard map "
            f"or is unreadable ({exc})",
            code=sim_batch.BATCH_SHARD_MANIFEST_CODE,
        ) from exc
    mismatch = sim_batch_shards.shard_map_mismatch(document, request)
    if mismatch is not None:
        raise SimError(
            f"--attach: shard map {manifest_path} was submitted from a "
            f"different request ({mismatch}); pass the request the shards "
            "were submitted from",
            code=sim_batch.BATCH_SHARD_MANIFEST_CODE,
        )
    known = {d.get("id") for d in request[sim_decks.DECKS_FIELD]}
    missing = sorted({i for ids in slices for i in ids} - known)
    if missing:
        raise SimError(
            f"--attach: shard map {manifest_path} names decks {missing} that "
            "this request does not declare",
            code="attach_request_mismatch",
        )
    return slices, entries


def _attach_shard(
    config: Any,
    job_id: str,
    entry: dict[str, Any],
    worker: dict[str, Any],
    outdir: str,
    collect_partial: bool,
    policy: dict[str, Any] | None,
    record: Callable[..., None],
) -> tuple[dict[str, Any], str]:
    """Collect one recorded shard; returns its report and its state
    (``collected`` / ``failed`` / the non-terminal state that was found).
    ``policy`` is the submitter's request, whose PDK policy grades a
    collected shard (issue #9399). ``record`` saves into the shard map what
    the fleet showed for the shard, as soon as it is seen."""
    if entry.get("state") == "failed" and (
        message := entry.get("runner_version_refusal")
    ):
        return held_back_report(worker, message, outdir), "failed"
    if collect_partial or entry.get("state") in (
        "pending",
        "submitted",
        CANCELLED_STATE,
    ):
        state = _attach_state(config, job_id, entry, record)
        if collect_partial and state not in sim_batch.BATCH_TERMINAL_STATES:
            return _unfinished_report(worker, job_id, state, outdir), state
        if state == "unlaunched":
            note_unlaunched_shard(int(entry["index"]), job_id, entry["state"])
    if not sim_batch.job_exists(config, job_id):
        message = f"no batch job {job_id!r} for this shard (expired or wrong bucket)"
        return (
            failure_report(
                worker, code=SHARD_LOST_CODE, message=message, outdir=outdir
            ),
            "failed",
        )
    submitted = sim_batch._submitted_job_config(config, job_id)
    # The poll is where a worker, or a cancellation, can first be seen; it is
    # recorded then, so a download that fails afterwards cannot lose it.
    report = sim_decks_collect.collect(
        submitted,
        job_id,
        worker,
        outdir=outdir,
        policy=policy,
        on_state=partial(_note_polled_state, record),
    )
    # A job collected after it ended no longer holds a launch slot; one the
    # poll only ran out on does.
    if reported_fleet_state(report) in ENDED_STATES:
        record("collected")
    return report, ("collected" if report.get("status") == "pass" else "failed")


def _note_polled_state(record: Callable[..., None], state: str) -> None:
    """``on_state`` of the collection poll: keep the first sight of a worker
    on the job, or of its cancellation."""
    if state == CANCELLED_STATE:
        record(CANCELLED_STATE)
    elif state in WORKER_STATES:
        record("launched")


def _record_evidence(
    manifest_path: str, index: int, entry: dict[str, Any], *states: str
) -> None:
    """Keep what this attach saw of a shard, so a later ``--submit-only``
    cannot launch it again once its status object is unreadable or gone, and
    does not count a job it has collected against ``max_concurrent_jobs``.
    Collecting never fails for want of the write."""
    states = tuple(s for s in states if takes_evidence(entry.get("state"), s))
    if not states:
        return
    try:
        record_evidence(manifest_path, index, str(entry["job_id"]), *states)
    except (OutputLockError, SimError, OSError, ValueError) as exc:
        print(
            f"klt sim: notice: could not record the fleet state of shard {index} "
            f"in {manifest_path}: {exc}",
            file=sys.stderr,
        )


def _attach_state(
    config: Any, job_id: str, entry: dict[str, Any], record: Callable[..., None]
) -> str:
    """Prefer worker evidence over an older client-side launch phase."""
    awaiting_launch = entry.get("state") in ("pending", "submitted")
    state = read_shard_state(config, job_id, missing_as_pending=awaiting_launch)
    if state in WORKER_STATES:
        record("launched")
        return state
    if state == CANCELLED_STATE or entry.get("state") == CANCELLED_STATE:
        record(CANCELLED_STATE)
        terminal_or_cancelled(job_id, {"state": CANCELLED_STATE})
    if state == PENDING_STATE and awaiting_launch:
        return "unlaunched"
    return state


def _unfinished_report(
    worker: dict[str, Any], job_id: str, state: str, outdir: str
) -> dict[str, Any]:
    """The report of a shard ``--collect-partial`` found unfinished, saying
    what to do about it: an unlaunched shard needs a renewed
    ``--submit-only``; any other, an ``--attach`` that waits for it."""
    remedy = (
        UNLAUNCHED_REMEDY
        if state == "unlaunched"
        else "re-run --attach without --collect-partial to wait for it"
    )
    message = (
        f"shard still unfinished (--collect-partial): remote job {job_id} is "
        f"{state}; {remedy}"
    )
    return failure_report(
        worker, code=SHARD_UNFINISHED_CODE, message=message, outdir=outdir
    )
