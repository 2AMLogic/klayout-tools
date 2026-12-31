"""``klt sim --cancel <dir>/batch-shards.json``: cancel every uncollected job a
shard map records (issue #12375).

The whole map is checked before the first cancel: its shape and job ids, the
destination it records and, when a request is supplied, the request identity it
records. Each job is then cancelled through the single-job path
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
    sim_batch_pdk,
    sim_batch_shard_map,
    sim_batch_shards,
    sim_commands,
    sim_decks,
    sim_decks_shard_map,
)
from ._batch_common import is_job_id
from ._broken_pipe import print_diagnostic
from .output_lock import hold_output_dir
from .sim_batch_cancel import (
    BatchCancelDestinationMismatch,
    BatchCancelNothingToCancel,
    cancel_job_with_config,
    job_already_finished,
    resolve_cancel_config,
)
from .sim_batch_errored_retry import SUPERSEDED_FIELD
from .sim_errors import SimError
from .sim_staging_data import STAGED_DATA_FILES_FIELD

#: Schema version of the map-cancel envelope (a new document, so it starts at 1).
CANCEL_MAP_SCHEMA_VERSION = 1

#: The map row key holding the last cancel of that row's job.
CANCEL_FIELD = "cancel"

#: Row states that name a job which may be live.
_CANCELLABLE = ("submitted", "launching", "launched")

#: Recorded outcomes a repeat does not send again.
_SETTLED = ("cancelled", "finished")

#: The outcome fields carried between the map record and the report.
_RECORD_KEYS = (
    "outcome",
    "attempted_at",
    "detail",
    "error_code",
    "hint",
    "status_state",
    "warnings",
    "unterminated_instances",
)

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
    missing, malformed, unsupported or inconsistent, or that records another
    destination or request, and
    :class:`~klayout_tools.output_lock.OutputLockError` while a run on this
    host owns the map's directory.
    """
    sim_batch_shards.check_shard_map_filename(path, flag="--cancel")
    target = os.path.realpath(path)
    with hold_output_dir(os.path.dirname(target)):
        try:
            document = _read(path)
            if request is not None:
                _check_request(path, document, request)
            config = resolve_cancel_config(request or {})
            _check_destination(document, config)
        except ValueError as exc:
            raise _refusal(path, str(exc)) from exc
        rows, skipped = _plan(document)
        jobs = []
        for number, row in enumerate(rows, start=1):
            report = _cancel_row(
                config, target, document["fingerprint"], row, f"{number}/{len(rows)}"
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


def _refusal(path: str, reason: str) -> SimError:
    return SimError(
        f"--cancel: shard map {path} {reason}. Nothing was cancelled",
        code=sim_batch.BATCH_SHARD_MANIFEST_CODE,
    )


def _read(path: str) -> dict[str, Any]:
    try:
        with open(path, encoding="utf-8") as handle:
            document = json.load(handle)
        if isinstance(document, dict) and document.get("mode") == sim_decks.DECK_MODE:
            # Validate the same deck document whose rows we will act on.
            document = sim_decks_shard_map.read_document(path, action="--cancel")
        _check_shape(document)
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise ValueError(
            f"is missing, unreadable, unsupported or inconsistent ({exc})"
        ) from exc
    return document


def _check_shape(document: Any) -> None:
    if not isinstance(document, dict):
        raise ValueError("not a JSON object")
    version = document["schema_version"]
    if type(version) is not int or version != 1:
        raise ValueError("unsupported schema_version")
    if not (isinstance(document["fingerprint"], str) and document["fingerprint"]):
        raise ValueError("invalid fingerprint")
    hosts = document["hosts"]
    if type(hosts) is not int or hosts < 1:
        raise ValueError("invalid hosts")
    rows = document["shards"]
    if not isinstance(rows, list) or not all(isinstance(row, dict) for row in rows):
        raise ValueError("shards must be a list of objects")
    states: tuple[str | None, ...] = (None, "pending", "collected", *_CANCELLABLE)
    is_deck_map = document.get("mode") == sim_decks.DECK_MODE
    if is_deck_map != (sim_decks_shard_map.SLICES_KEY in document):
        raise ValueError("deck mode and deck_slices must agree")
    if is_deck_map:
        states = (*states, "failed")  # a deck shard held back before launch
    for row in rows:
        _check_row(row, states)
    sim_batch_shard_map.replacement_job_ids(document)
    sim_batch_shard_map.active_entries(document, hosts)  # no duplicate slot or job


def _check_row(row: dict[str, Any], states: tuple[str | None, ...]) -> None:
    index = row["index"]
    if type(index) is not int or index < 0:
        raise ValueError(f"invalid shard index {index!r}")
    if not is_job_id(row["job_id"]):
        raise ValueError(f"invalid recorded job ID {row['job_id']!r}")
    if not isinstance(row["units_sha256"], str):
        raise ValueError(f"shard {index} has no units_sha256")
    if row.get("state") not in states:
        raise ValueError(f"shard {index} has unrecognized state {row.get('state')!r}")
    if not isinstance(row.get("location", {}), dict):
        raise ValueError(f"shard {index} has an invalid location")


def _check_request(
    path: str, document: dict[str, Any], request: dict[str, Any]
) -> None:
    """Refuse a request other than the one the map's jobs were submitted from,
    as far as the map records it. An older map records no request digest."""
    slices = document.get(sim_decks_shard_map.SLICES_KEY)
    decks = request.get(sim_decks.DECKS_FIELD)
    other_kind = sim_commands.COMMANDS_FIELD in request or (slices is None) != (
        decks is None
    )
    if other_kind:
        raise _refusal(path, "records a different kind of request from the one given")
    if slices is not None:
        known = {deck.get("id") for deck in decks or () if isinstance(deck, dict)}
        missing = sorted({i for ids in slices for i in ids} - known)
        if missing:
            raise _refusal(path, f"names decks {missing} the request does not declare")
    digests = ("request_sha256", sim_batch_shard_map.DISPATCH_DIGEST_FIELD)
    if not any(key in document for key in digests):
        return
    # None of these changes which jobs a request names: the PDK gate (its flag
    # is refused with ``--cancel``), the client switch ``options.resume``, and
    # the marker a submit adds for a netlist that ships data files.
    forms = [
        {**form, **marker}
        for base in (request, sim_batch_pdk.apply_request_gate(request, True))
        for form in sim_decks_shard_map.resume_switch_forms(base)
        for marker in ({}, {STAGED_DATA_FILES_FIELD: True})
    ]
    if all(
        sim_batch_shards.shard_map_mismatch(document, form, require_digest=True)
        is not None
        for form in forms
    ):
        raise _refusal(
            path,
            "was submitted from a different request. Pass the request file and "
            "run overrides it was submitted with, or omit the request to cancel "
            "what the map records",
        )


def _check_destination(document: dict[str, Any], config: sim_batch.BatchConfig) -> None:
    """Every part of the destination the map records, in its header or in a
    row, must be the one this command resolves to."""
    resolved = sim_decks_shard_map.job_location(config)
    records = [document, *(row.get("location", {}) for row in document["shards"])]
    differ = sorted(
        {
            key
            for record in records
            for key, value in resolved.items()
            if key in record and record[key] != value
        }
    )
    if differ:
        raise ValueError(
            f"records a different batch {', '.join(differ)} from the one this "
            "command resolves to. Pass the request file the jobs were submitted "
            "with, or restore its KLT_BATCH_* settings",
        )


def _skip_reason(
    row: dict[str, Any], hosts: int, replaced: frozenset[str]
) -> str | None:
    if row["job_id"] in replaced:
        return "replaced"
    if row["index"] >= hosts or row.get(SUPERSEDED_FIELD):
        return "retired"
    state = row.get("state") or "launched"  # an older map's launched shard
    return None if state in _CANCELLABLE else state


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
    fingerprint: str,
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
        document = _read(path)
        if document["fingerprint"] != fingerprint:
            raise ValueError("the shard map fingerprint changed before cancellation")
        _check_destination(document, config)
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
    if isinstance(previous, dict) and previous.get("job_id") == job_id:
        if previous.get("outcome") in _SETTLED:
            kept = {key: previous[key] for key in _RECORD_KEYS if key in previous}
            return {
                **report,
                **kept,
                "attempted": False,
                "resolved": True,
                "recorded": True,
            }
        report["previous_outcome"] = previous.get("outcome")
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
    error = _persist(path, fingerprint, row, {**record, **result})
    resolved = result["outcome"] in _SETTLED or (
        result["outcome"] == "nothing_to_cancel"
        and result["status_state"] in sim_batch.BATCH_TERMINAL_STATES
    )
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
            return current
    raise ValueError("the shard map no longer lists this job at its original index")


def _persist(
    path: str, fingerprint: str, row: dict[str, Any], record: dict[str, Any]
) -> str | None:
    """Merge the result into the latest map, preserving changes during the call."""
    try:
        with open(path, encoding="utf-8") as handle:
            document = json.load(handle)
        if document["fingerprint"] != fingerprint:
            return "the shard map fingerprint changed during cancellation"
        _current_row(document, row)[CANCEL_FIELD] = record
        sim_batch_shard_map._publish_batch_json(path, document)
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
        return f"could not write the shard map: {exc}"
    return None
