"""``klt sim --cancel <dir>/batch-shards.json``: cancel every uncollected job a
shard map records (issue #12375).

The whole map is checked before the first cancel
(:mod:`klayout_tools.sim_batch_cancel_checks`): its shape, job ids and saved
records, the destination it records and, when a request is supplied, the request
identity it records. Each job is then cancelled through the single-job path
(:func:`~klayout_tools.sim_batch_cancel.cancel_job_with_config`). One
job's failure does not stop the rest, and a run sends each cancel once.

Each outcome is written to its map row as ``cancel``: as ``unknown`` before the
command is sent, then with the result, so an interrupted run leaves a true
record. No other field changes, so ``--attach`` and ``--resume`` read the map as
before. The record authorizes nothing: ``--resume`` still replaces a cancelled
job only once the fleet inventory lists no instance for it.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
from datetime import UTC, datetime
from typing import Any

from . import (
    sim_batch,
    sim_batch_shard_map,
    sim_batch_shards,
)
from ._broken_pipe import print_diagnostic
from .output_lock import hold_output_dir
from .sim_batch_cancel import (
    BatchCancelDestinationMismatch,
    BatchCancelNothingToCancel,
    cancel_job_with_config,
    job_already_finished,
    resolve_cancel_config,
)
from .sim_batch_cancel_checks import (
    CANCEL_FIELD,
    CANCELLABLE,
    RECORD_KEYS,
    binding,
    check_destination,
    check_request,
    read_map,
    refusal,
    settled,
    verify_legacy_bucket,
)
from .sim_batch_errored_retry import SUPERSEDED_FIELD
from .sim_errors import SimError

#: Schema version of the map-cancel envelope (a new document, so it starts at 1).
CANCEL_MAP_SCHEMA_VERSION = 1

_EXIT_STATUS = re.compile(r"failed \(exit (-?\d+)\)")


def cancel_shard_map(
    request: dict[str, Any] | None, path: str
) -> tuple[dict[str, Any], str]:
    """Cancel the jobs the shard map at ``path`` records as possibly live, and
    return (envelope, provisioner profile).

    ``request`` is the loaded request with any run overrides folded in, or
    ``None`` for a request-less cancel. It resolves the destination as for a
    single-job cancel.

    Raises :class:`SimError` before any fleet mutation for a map that is
    missing, malformed, unsupported or inconsistent, that records another
    destination or request, or when no region is established for the sends,
    and
    :class:`~klayout_tools.output_lock.OutputLockError` while a run on this
    host owns the map's directory.
    """
    sim_batch_shards.check_shard_map_filename(path, flag="--cancel")
    target = os.path.realpath(path)
    with hold_output_dir(os.path.dirname(target)):
        try:
            document = read_map(path)
            if request is not None:
                check_request(path, document, request)
            config = resolve_cancel_config(request or {})
            if config.region is None:
                # Each send would let the provisioner pick its region again.
                raise refusal(
                    path,
                    "needs one region for all its cancels. Set request.batch.region, "
                    "KLT_BATCH_REGION or a literal BATCH_REGION in batch-fleet.env "
                    "to the region the jobs were launched in. A map recording no "
                    "region is cancelled one job at a time with --cancel JOB_ID",
                )
            check_destination(document, config)
        except ValueError as exc:
            raise refusal(path, str(exc)) from exc
        verify_legacy_bucket(path, document, request or {}, config)
        rows, skipped = _plan(document)
        jobs = []
        for number, row in enumerate(rows, start=1):
            report = _cancel_row(
                config, target, binding(document), row, f"{number}/{len(rows)}"
            )
            if "reason" in report:
                skipped.append(report)
            else:
                jobs.append(report)
    unresolved = sum(not job["resolved"] for job in jobs)
    unrecorded = [job["job_id"] for job in jobs if not job["recorded"]]
    envelope = {
        "schema_version": CANCEL_MAP_SCHEMA_VERSION,
        "manifest_path": path,
        "status": "incomplete" if unresolved or unrecorded else "complete",
        "bucket": config.bucket,
        "region": config.region,
        "attempted": sum(job["attempted"] for job in jobs),
        "unresolved": unresolved,
        "unrecorded_job_ids": unrecorded,
        "jobs": jobs,
        "skipped": skipped,
    }
    return envelope, config.profile


def _skip_reason(
    row: dict[str, Any], hosts: int, replaced: frozenset[str]
) -> str | None:
    if row["job_id"] in replaced:
        return "replaced"
    if row["index"] >= hosts or row.get(SUPERSEDED_FIELD):
        return "retired"
    state = row.get("state") or "launched"  # an older map's launched shard
    return None if state in CANCELLABLE else state


def _plan(
    document: dict[str, Any],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """The rows to cancel, in shard order, and what is left alone and why."""
    rows: list[dict[str, Any]] = []
    skipped: dict[str, dict[str, Any]] = {}
    replaced = sim_batch_shard_map.replacement_job_ids(document)
    for row in sorted(document["shards"], key=lambda row: row["index"]):
        reason = _skip_reason(row, document["hosts"], replaced)
        if reason is None:
            rows.append(row)
            continue
        job = row["job_id"]
        state = row.get("state") or "launched"
        skipped.setdefault(job, _skipped(job, row["index"], state, reason))
    for job in sorted(replaced - skipped.keys()):
        skipped[job] = _skipped(job, None, None, "replaced")
    # An active row takes priority over a retired copy of the same ID.
    taken = {row["job_id"] for row in rows}
    return rows, [item for job, item in skipped.items() if job not in taken]


def _skipped(
    job_id: str, index: int | None, state: str | None, reason: str
) -> dict[str, Any]:
    return {"index": index, "job_id": job_id, "shard_state": state, "reason": reason}


def _cancel_row(
    config: sim_batch.BatchConfig,
    path: str,
    validated: dict[str, Any],
    row: dict[str, Any],
    progress: str,
) -> dict[str, Any]:
    """Cancel one row's job unless an earlier run settled it, and record it."""
    job_id = row["job_id"]
    report: dict[str, Any] = {
        "index": row["index"],
        "job_id": job_id,
        "shard_state": row.get("state") or "launched",
        "job_uri": sim_batch.job_uri(config, job_id),
    }
    try:
        document = read_map(path)
        if binding(document) != validated:
            raise ValueError(
                "the shard map fingerprint, request or destination changed "
                "before cancellation"
            )
        check_destination(document, config)
        current = _current_row(document, row)
        reason = _skip_reason(
            current,
            document["hosts"],
            sim_batch_shard_map.replacement_job_ids(document),
        )
        if reason is not None:
            return _skipped(
                job_id, current["index"], current.get("state") or "launched", reason
            )
        if current.get("state") != row.get("state"):
            raise ValueError("the shard state changed before cancellation")
    except (SimError, ValueError) as exc:
        return {
            **report,
            "outcome": "failed",
            "attempted": False,
            "resolved": False,
            "recorded": False,
            "record_error": str(exc),
        }
    previous = current.get(CANCEL_FIELD)
    if previous is not None and previous["job_id"] == job_id:
        if settled(previous):
            kept = {key: previous[key] for key in RECORD_KEYS if key in previous}
            return {
                **report,
                **kept,
                "attempted": False,
                "resolved": True,
                "recorded": True,
            }
        report["previous_outcome"] = previous["outcome"]
    # One cancel can take minutes (the provisioner waits out an in-flight launch).
    print_diagnostic(
        f"klt sim: --cancel: shard {row['index']} job {job_id} ({progress})"
    )
    record: dict[str, Any] = {
        "job_id": job_id,
        "attempted_at": datetime.now(UTC).isoformat(),
    }
    # Written first: a client stopped mid-command leaves the outcome unknown.
    # A failure here is reported by the write of the result below.
    current[CANCEL_FIELD] = {
        **record,
        "outcome": "unknown",
        "detail": "sent; no result was recorded",
    }
    try:
        sim_batch_shard_map._publish_batch_json(path, document)
    except OSError:
        # The row was verified. Still try the cancel and the final write.
        pass
    result = _attempt(config, job_id)
    attempted = result.pop("attempted", True)
    error = _persist(path, validated, row, {**record, **result})
    resolved = settled(result)
    report.update(
        result,
        attempted_at=record["attempted_at"],
        attempted=attempted,
        resolved=resolved,
        recorded=error is None,
    )
    if error is not None:
        report["record_error"] = error
    return report


def _attempt(config: sim_batch.BatchConfig, job_id: str) -> dict[str, Any]:
    """One cancel of ``job_id``, as the outcome fields of its record."""
    try:
        envelope = cancel_job_with_config(config, job_id)[0]
    except BatchCancelDestinationMismatch as exc:
        return {"outcome": "failed", "detail": str(exc), "attempted": False}
    except BatchCancelNothingToCancel as exc:
        hint = {"hint": exc.hint} if exc.hint else {}
        return {
            "outcome": "nothing_to_cancel",
            "detail": str(exc),
            "status_state": exc.status_state,
            **hint,
        }
    except SimError as exc:
        if job_already_finished(job_id, str(exc)):
            outcome = "finished"
        else:
            outcome = "unknown" if _outcome_unknown(exc) else "failed"
        code = {"error_code": exc.code} if exc.code else {}
        return {"outcome": outcome, "detail": str(exc), **code}
    except Exception as exc:  # The remaining jobs must still be cancelled.
        return {"outcome": "unknown", "detail": f"unexpected {type(exc).__name__}"}
    left = envelope.get("unterminated_instances")
    return {
        "outcome": "unterminated" if left else "cancelled",
        **{
            key: envelope[key]
            for key in ("warnings", "unterminated_instances")
            if key in envelope
        },
    }


def _outcome_unknown(exc: BaseException) -> bool:
    """Whether the cancel command ended without saying what it did: it timed
    out or was killed by a signal, rather than refusing."""
    cause: BaseException | None = exc
    while cause is not None:
        if isinstance(cause, subprocess.TimeoutExpired):
            return True
        cause = cause.__cause__
    status = _EXIT_STATUS.search(str(exc))
    return status is not None and not 0 <= int(status[1]) < 128


def _current_row(document: dict[str, Any], row: dict[str, Any]) -> dict[str, Any]:
    """Only the original shard can receive this job's cancellation record."""
    for current in document["shards"]:
        if current["index"] == row["index"] and current["job_id"] == row["job_id"]:
            if current["units_sha256"] != row["units_sha256"]:
                raise ValueError("the shard's units changed before cancellation")
            if current.get("location") != row.get("location"):
                raise ValueError("the shard's location changed before cancellation")
            return current
    raise ValueError("the shard map no longer lists this job at its original index")


def _persist(
    path: str,
    validated: dict[str, Any],
    row: dict[str, Any],
    record: dict[str, Any],
) -> str | None:
    """Merge the result into the latest map, preserving changes during the call.
    A map now bound to another request or destination is left as it is."""
    try:
        with open(path, encoding="utf-8") as handle:
            document = json.load(handle)
        if binding(document) != validated:
            return (
                "the shard map fingerprint, request or destination changed "
                "during cancellation; the result was not written"
            )
        _current_row(document, row)[CANCEL_FIELD] = record
        sim_batch_shard_map._publish_batch_json(path, document)
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
        return f"could not write the shard map: {exc}"
    return None
