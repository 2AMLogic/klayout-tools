"""Re-run, on a ``batch`` ``--resume``, the units a job ran and left ``error``
(issue #11689).

A collected exit-4 job is a completed run: its errored units -- a ``timeout``
included -- are checkpointed, replayed from the completion record and never
dispatched again. That is right for a plain ``--resume``. A rerun-once
protocol ("transient or deterministic?") needs an opt-in: ``--resume
--retry-errored`` re-opens each unit that ran and ended ``status: "error"``
and submits only those units plus any that never ran. A dispatch always takes
a unit's identity from the request, so ``corner_id``, the sample index and the
Monte Carlo seeds are unchanged. Units that passed, failed a check or were
graded ``inconclusive`` are never re-run.

Supersession is per *job*, never per unit (:func:`_supersede_jobs`): the jobs
retained as having reported a re-opened unit are marked
:data:`SUPERSEDED_FIELD` and never collected or re-attached again, while the
retry's own job stays harvestable by a later ``--resume`` like any other.

The bound is durable before anything is submitted and auditable afterwards:
:data:`ATTEMPTS_KEY` (``{corner_id: attempts}``) is written to
``checkpoint.json`` while the sweep is outstanding and to
``batch-complete.json`` once it finishes. A unit is re-opened at most
:data:`MAX_ATTEMPTS` times however often the command is repeated; one at the
bound is reused as it is. A completion record whose re-opened units were
dropped from its ``corners`` is still admitted by :func:`sim_batch_complete.load`
-- every unit it lacks is one the ledger names -- and is rewritten whole when
the retry finishes (:func:`sim_batch_complete.finish`).
"""

from __future__ import annotations

import json
import os
from datetime import datetime, timezone
from typing import TYPE_CHECKING, Any

from ._broken_pipe import print_diagnostic
from .sim_batch_reuse import (
    RECORDED_LIBRARIES,
    RECORDED_NGSPICE_INIT,
    _corners,
    recorded_init_payload,
    recorded_libraries,
    recorded_ngspice_init,
    recorded_payload,
)
from .sim_errors import SimError

if TYPE_CHECKING:  # pragma: no cover - typing only
    from .sim_checkpoint_file import _Checkpoint
    from .sim_corner_point import CornerPoint

#: A retained file could not record the retry before submission.
RECORD_CODE = "batch_retry_record_failed"

#: The ledger key of ``checkpoint.json`` and ``batch-complete.json``:
#: ``{corner_id: attempts}`` -- how many times ``--retry-errored`` has
#: re-opened each unit. Absent while nothing was retried.
ATTEMPTS_KEY = "retry_attempts"

#: How many times ``--retry-errored`` re-runs one unit, counted across every
#: resume of the sweep: the rerun-once protocol.
MAX_ATTEMPTS = 1

#: Stamped on a shard map entry, or a submit receipt, whose job's reports a
#: retry replaces (:func:`_supersede_jobs`).
SUPERSEDED_FIELD = "retry_superseded_at"


def ran_and_errored(corner: dict[str, Any]) -> bool:
    """Whether ``corner`` is a unit the worker ran and left ``status: "error"``
    (a ``timeout`` included) -- never a synthesized report for a unit that
    never ran, which a resume dispatches again anyway."""
    from .sim_batch_resume import NEVER_RAN_CODES  # deferred: it imports sim_batch

    return corner.get("status") == "error" and not any(
        diag.get("code") in NEVER_RAN_CODES for diag in corner.get("diagnostics") or ()
    )


def errored_ids(corners: list[dict[str, Any]]) -> list[str]:
    """The ids of the units in ``corners`` that ran and errored, in order."""
    return [corner["corner_id"] for corner in corners if ran_and_errored(corner)]


def note_collected(job_id: str, corners: list[dict[str, Any]]) -> int:
    """The collection-time notice (issue #11689): one stderr line naming the
    units a job ran and left ``error`` -- a bounded list plus the count -- and
    saying a plain ``--resume`` reuses them. Returns the count; nothing is
    printed for a job with no such unit."""
    ids = errored_ids(corners)
    if ids:
        print_diagnostic(
            f"klt sim: batch job {job_id} returned {_corners(ids)} that ran "
            "and errored; a plain --resume reuses them as they are "
            "(--resume --retry-errored re-runs each unit at most once)"
        )
    return len(ids)


def attempts_in(document: Any) -> dict[str, int]:
    """``{corner_id: attempts}`` a checkpoint or completion record ``document``
    kept under :data:`ATTEMPTS_KEY`; ``{}`` when it kept none or an entry is
    not a positive integer."""
    recorded = document.get(ATTEMPTS_KEY) if isinstance(document, dict) else None
    if not isinstance(recorded, dict):
        return {}
    return {
        str(unit): count
        for unit, count in recorded.items()
        if type(count) is int and count >= 1
    }


def recorded_attempts(checkpoint: _Checkpoint | None) -> dict[str, Any]:
    """The :data:`ATTEMPTS_KEY` keys a checkpoint or completion record written
    for ``checkpoint`` carries, or ``{}`` when nothing was retried."""
    attempts = checkpoint.retried_units if checkpoint is not None else {}
    return {ATTEMPTS_KEY: dict(attempts)} if attempts else {}


def covers(recorded: set[str], units: set[str], attempts: dict[str, int]) -> bool:
    """Whether a completion record's corner ids ``recorded`` account for every
    unit of the sweep: each one present, or re-opened for a retry the ledger
    ``attempts`` names (its retry is outstanding, so it is not in the record)."""
    return recorded <= units and units - recorded <= attempts.keys()


def record_lacks_units(path: str, units: set[str]) -> bool:
    """Whether the completion record at ``path`` exists and names a corner
    that is not a unit of this sweep, or lacks one that is: a record
    ``--retry-errored`` re-opened, which the run that finished the re-opened
    units replaces. ``False`` for no record, or an unreadable one, which is
    left as it is (the resume path refuses such a record by name)."""
    try:
        with open(path, encoding="utf-8") as handle:
            recorded = {str(c["corner_id"]) for c in json.load(handle)["corners"]}
    except (OSError, ValueError, KeyError, TypeError):
        return False
    return not recorded <= units or not units <= recorded


def retryable(
    completed: dict[str, dict[str, Any]], attempts: dict[str, int]
) -> frozenset[str]:
    """The units of ``completed`` that ran, errored and still have a retry."""
    return frozenset(
        unit
        for unit, corner in completed.items()
        if ran_and_errored(corner) and attempts.get(unit, 0) < MAX_ATTEMPTS
    )


def require_resolved(
    entry: dict[str, Any], contested: frozenset[str], replacement_jobs: set[str]
) -> None:
    """Called for a shard map ``entry`` the harvest could not collect. Its job
    may have run a ``contested`` unit again since the retained result, so it
    owns that unit until it is collected or known gone: refuse before the
    retry selects the unit, supersedes the job and pays a second time."""
    from .sim_batch_contract import BATCH_POLL_TIMEOUT_CODE  # deferred
    from .sim_batch_shard_map import recorded_units

    job_id = str(entry.get("job_id"))
    if (
        contested.isdisjoint(recorded_units(entry) or ())
        or entry.get("state") in {"pending", "submitted"}
        or entry.get(SUPERSEDED_FIELD)
        or job_id in replacement_jobs
    ):
        return
    raise SimError(
        f"--retry-errored: batch job {job_id} holds errored unit(s) and could "
        "not be collected (it may still be running). No new job was submitted. "
        "Re-run with --resume --retry-errored to collect it before retrying.",
        code=BATCH_POLL_TIMEOUT_CODE,
    )


def refuse_set_member(path: str, kwargs: dict[str, Any], directory: str) -> None:
    """``--batch-set`` preflight's form of the ``--retry-errored`` refusals, so
    a set with one ineligible member submits nothing. ``kwargs`` are the
    member's run options and ``directory`` its artifacts directory."""
    if not kwargs.get("retry_errored"):
        return
    from .sim import load_request  # deferred: it imports this module
    from .sim_batch_complete import record_path
    from .sim_checkpoint import _checkpoint_path
    from .sim_request_overrides import refuse_corner_only_flags

    request = load_request(path)
    refuse_corner_only_flags(request, None, None, False, retry_errored=True)
    if not (kwargs.get("resume") or (request.get("options") or {}).get("resume")):
        raise SimError("--retry-errored only applies with --resume")
    if kwargs.get("attach_job_id") is not None:
        raise SimError("--retry-errored does not apply with --attach")
    # A checkpoint means there may be a retained unit; the run itself decides.
    checkpointed = os.path.isfile(_checkpoint_path(directory))
    _refuse_receipt_only(directory, checkpointed, record_path(directory))


def reopen(
    requested: bool,
    dry_run: bool,
    pre_completed: dict[str, dict[str, Any]],
    checkpoint: _Checkpoint | None,
    corner_points: list[CornerPoint],
    *,
    harvested: dict[str, Any] | None = None,
) -> list[str]:
    """``--resume --retry-errored``'s selection step, run once ``pre_completed``
    holds everything the resume reused. Re-opens the units that ran and
    errored and are under :data:`MAX_ATTEMPTS`, in request order: each leaves
    ``pre_completed`` and the checkpoint, its ledger entry is bumped and the
    ledger is made durable -- the retained jobs marked superseded, the
    completion record rewritten without the unit when there is one, then
    ``checkpoint.json`` -- before the dispatch can submit anything. Returns the
    re-opened ids; ``[]`` and no write when
    nothing is requested, ``dry_run`` keeps every artifact as it is, or nothing
    is left to retry. The directory is the checkpoint's own; one that retains
    a single job's receipt and nothing else is refused by name
    (:func:`_refuse_receipt_only`)."""
    if not requested or dry_run or checkpoint is None:
        return []
    from .sim_batch_complete import record_path  # deferred: it imports this module

    artifacts_dir = checkpoint.directory
    record = record_path(artifacts_dir)
    attempts = checkpoint.retried_units
    if not attempts:
        _refuse_receipt_only(artifacts_dir, pre_completed, record)
    errored = [
        point.corner_id
        for point in corner_points
        if point.corner_id in pre_completed
        and ran_and_errored(pre_completed[point.corner_id])
    ]
    selected = [unit for unit in errored if attempts.get(unit, 0) < MAX_ATTEMPTS]
    if selected:
        _supersede_jobs(artifacts_dir, set(selected), harvested)
        for unit in selected:
            del pre_completed[unit]
            checkpoint.completed.pop(unit, None)
            checkpoint.worker_models_lib.pop(unit, None)
            checkpoint.worker_ngspice_init.pop(unit, None)
            attempts[unit] = attempts.get(unit, 0) + 1
        if os.path.isfile(record):
            _reopen_record(record, set(selected), attempts)
        checkpoint.flush()
    spent = [unit for unit in errored if unit not in selected]
    if selected or spent:
        _note(selected, spent)
    return selected


def _note(selected: list[str], spent: list[str]) -> None:
    """One stderr line for the selection: what this run re-runs, and which
    errored units stay as they are because they already had their retry."""
    parts = []
    if selected:
        parts.append(
            f"--retry-errored re-runs {_corners(selected)} that ran and errored "
            f"under their own corner ids and seeds (attempt {MAX_ATTEMPTS} of "
            f"{MAX_ATTEMPTS})"
        )
    if spent:
        parts.append(f"{_corners(spent)} already retried are reused as they are")
    print_diagnostic("klt sim: " + "; ".join(parts))


def _refuse_receipt_only(artifacts_dir: str, has_results: object, record: str) -> None:
    """An unsharded run that finished retains its job's receipt alone: a plain
    ``--resume`` re-collects that job, so there is no retained unit to
    re-open. Say so rather than report a retry that cannot happen."""
    from . import sim_batch  # deferred: it imports this module

    def retained(name: str) -> bool:
        return os.path.isfile(os.path.join(artifacts_dir, name))

    if (
        not has_results
        and retained(sim_batch.BATCH_RECEIPT_FILENAME)
        and not retained(sim_batch.BATCH_SHARDS_FILENAME)
        and not os.path.isfile(record)
    ):
        raise SimError(
            "--retry-errored has nothing to re-open: "
            f"{os.path.join(artifacts_dir, sim_batch.BATCH_RECEIPT_FILENAME)} is a "
            "single job's receipt, which --resume re-collects as it is. Run the "
            "sweep sharded (--hosts N, or batch.max_units_per_job) so its shard "
            "map or completion record holds each unit's result, or drop --resume "
            "to run the whole request again",
            carried=(artifacts_dir,),
        )


def _supersede_jobs(
    artifacts_dir: str, reopened: set[str], harvested: dict[str, Any] | None
) -> None:
    """Mark, before the ledger is written, each retained job whose report of a
    re-opened unit the retry replaces. Neither the harvest nor the dispatch
    takes a marked job up again; the retry's job is recorded unmarked.

    A single-job receipt is marked only when collection or the completion
    record identifies its job as a source of a reopened result. In particular,
    a receipt for different units may still be needed to recover paid work."""
    from . import sim_batch  # deferred: it imports this module
    from .sim_batch_shard_map import _publish_batch_json, recorded_units

    stamp = datetime.now(timezone.utc).isoformat()
    remote = harvested or {}
    receipt_sources = {
        job.get("job_id")
        for job in remote.get("fleet", [remote])
        if job and not reopened.isdisjoint(job.get("corner_ids") or ())
    }
    for name, what in (
        (sim_batch.BATCH_SHARDS_FILENAME, "shard map"),
        (sim_batch.BATCH_RECEIPT_FILENAME, "submit receipt"),
    ):
        path = os.path.join(artifacts_dir, name)
        if not os.path.isfile(path):
            continue
        try:
            with open(path, encoding="utf-8") as handle:
                document = json.load(handle)
            if what == "shard map":
                for entry in document["shards"]:
                    if not reopened.isdisjoint(recorded_units(entry) or ()):
                        entry[SUPERSEDED_FIELD] = stamp
            elif document.get("job_id") in receipt_sources:
                document[SUPERSEDED_FIELD] = stamp
            else:
                continue
            _publish_batch_json(path, document)
        except (OSError, ValueError, KeyError, TypeError) as exc:
            raise record_error(path, exc, what) from exc


def map_defers_to_receipt(path: str, units: set[str]) -> bool:
    """Whether the only jobs the shard map at ``path`` retains for ``units``
    are ones a retry superseded. A retry sent as a single job is recorded in
    the submit receipt alone, so a sharded ``--resume`` must consult that
    receipt although a map is on disk. ``False`` for any other map."""
    from .sim_batch_shard_map import recorded_units  # deferred: it imports this module

    try:
        with open(path, encoding="utf-8") as handle:
            entries = json.load(handle)["shards"]
        found = False
        for entry in entries:
            group = recorded_units(entry) if isinstance(entry, dict) else None
            if group is None:
                return False
            if not units.isdisjoint(group):
                if not entry.get(SUPERSEDED_FIELD):
                    return False
                found = True
        return found
    except (OSError, ValueError, KeyError, TypeError):
        return False


def _reopen_record(path: str, dropped: set[str], attempts: dict[str, int]) -> None:
    """Drop the re-opened units from the completion record at ``path`` and
    record the ledger, so a later ``--resume`` finds them outstanding and
    never replays their superseded reports. A record that cannot be rewritten
    stops the run before anything is submitted."""
    from .sim_batch_complete import _write  # deferred: it imports this module

    try:
        with open(path, encoding="utf-8") as handle:
            document = json.load(handle)
        corners = [c for c in document["corners"] if c["corner_id"] not in dropped]
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise record_error(path, exc) from exc
    document["corners"] = corners
    document[ATTEMPTS_KEY] = dict(attempts)
    # Worker evidence goes with the report it describes (#10653, #11663).
    ran = {corner["corner_id"] for corner in corners}
    evidence = {
        **recorded_payload(recorded_libraries(document), ran),
        **recorded_init_payload(recorded_ngspice_init(document), ran),
    }
    document.pop(RECORDED_LIBRARIES, None)
    document.pop(RECORDED_NGSPICE_INIT, None)
    document.update(evidence)
    if not _write(path, document):  # it reports its own OSError
        raise record_error(path, None)


def record_error(
    path: str, exc: BaseException | None, what: str = "completion record"
) -> SimError:
    detail = f" ({exc})" if exc is not None else ""
    remedy = (
        "Make the record writable, or drop it to run the request again,"
        if what == "completion record"
        else f"Make the {what} and its directory writable"
    )
    return SimError(
        f"--retry-errored: {what} {path} cannot record the retry{detail}; "
        f"nothing was submitted. {remedy} and rerun with --resume --retry-errored",
        code=RECORD_CODE,
        carried=(path,),
    )


def environment(
    requested: bool, selected: list[str], checkpoint: _Checkpoint | None
) -> dict[str, Any]:
    """The ``environment.resume.retry_errored`` block, empty unless
    ``--retry-errored`` was requested: ``units`` are the ones this run
    re-opened, ``attempts`` the whole ledger, so a report shows which units
    were retried and how many times."""
    if not requested:
        return {}
    attempts = checkpoint.retried_units if checkpoint is not None else {}
    return {"units": list(selected), "attempts": dict(sorted(attempts.items()))}


def refuse_misuse(
    requested: bool, resolved: Any, attach_job_id: str | None, submit_only: bool
) -> None:
    """Refuse ``--retry-errored`` where it has nothing to act on, by name and
    before any artifact is written: without ``--resume`` (``resolved.resume``
    also covers the request's own ``options.resume``), off the ``batch``
    backend, or with ``--attach``/``--submit-only``."""
    if not requested:
        return
    if not resolved.resume:
        raise SimError("--retry-errored only applies with --resume")
    if resolved.backend != "batch":
        backend = resolved.backend
        raise SimError(
            f"--retry-errored applies only to the batch backend (got {backend!r})"
        )
    if attach_job_id is not None:
        raise SimError("--retry-errored does not apply with --attach")
    if submit_only:
        raise SimError("--retry-errored does not apply with --submit-only")
