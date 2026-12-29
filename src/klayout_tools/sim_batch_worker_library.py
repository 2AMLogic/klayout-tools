"""``--resume`` on a ``batch`` deck whose ``.lib`` the worker resolves (#10632).

A netlist ``.lib <file> <section>`` under ``models.pdk_root`` or the
submitter's ``$PDK_ROOT`` is read from the worker's own PDK. This host never
sees the file, so it cannot tell whether results kept from an earlier
invocation came from the library a new job would read: a changed runner image
used to leave corners of both versions in one report. ``--resume`` therefore
reuses nothing for such a deck, as for an ``.include`` the worker resolves.

The shared resume key does not say so by itself. A worker-resolved include is
keyed under a nonce, which also refuses ``--attach``; a ``.lib`` stays out of
the key so that ``--attach`` still collects an unchanged submission. The check
is made here instead, on the deck being resumed, at each place ``--resume``
would reuse something: the checkpoint, the completion record, the shard map
and the submit receipt. State written before the check existed is covered too.

A retry inside one invocation is not a resume of earlier results. The
``--capacity-retries`` and ``--retry-interrupted`` passes of a batch set
continue the run they belong to and keep its finished units.
"""

from __future__ import annotations

import os
from typing import Any

from . import _warn, sim_batch_observer
from .sim_batch_netlist import BatchNetlist
from .sim_checkpoint_file import _Checkpoint, _load_checkpoint
from .sim_errors import SimError


def _worker_libraries(netlist: Any) -> tuple[str, ...]:
    if not isinstance(netlist, BatchNetlist) or netlist.staged is None:
        return ()  # an unresolved scan has a fresh checkpoint/shard fingerprint
    return netlist.staged.worker_libraries


def _describe(libraries: tuple[str, ...]) -> str:
    return (
        "this host cannot verify the netlist .lib dependencies used by the worker "
        f"({', '.join(libraries)})"
    )


def open_worker_checkpoint(
    path: str, fingerprint: str, netlist: Any, request_sha256: str
) -> _Checkpoint | None:
    """For a worker-read library, only use a checkpoint held by this member.

    An attempt without ``--resume`` or without completed corners can leave
    an older checkpoint file untouched. Keep our checkpoint in memory across
    attempts so a retry never treats that file as its own progress.
    """
    libraries = _worker_libraries(netlist)
    if not libraries:
        return None
    observer = sim_batch_observer.current_job_observer()
    retry = observer.retry_checkpoint if observer else None
    if retry is not None and retry.saved is not None:
        saved_path, checkpoint = retry.saved
        if saved_path == path and checkpoint.fingerprint == fingerprint:
            return checkpoint

    # Count the matching file's corners before any reuse filters discard them.
    # A worker-only library rules out all of them, including legacy corners.
    loaded = _load_checkpoint(path, fingerprint)
    completed = loaded.completed
    if completed:
        _warn.warn(
            f"klt sim: notice: --resume does not reuse {len(completed)} "
            f"checkpointed corner(s): {_describe(libraries)}"
        )
    checkpoint = _Checkpoint(path, fingerprint)
    checkpoint.request_sha256 = request_sha256
    checkpoint.retried_units = dict(
        loaded.retry_attempts
    )  # the retry bound outlives the corners
    if retry is not None:
        retry.saved = path, checkpoint
    return checkpoint


def refuse_retained_results(
    netlist: Any,
    record: str,
    artifacts_dir: str,
    fingerprint: str,
    request: dict[str, Any],
    *,
    run: Any = None,
) -> None:
    """Refuse ``--resume`` over a finished run's completion ``record`` or a
    cut-off run's shard map, before any remote read. An automatic retry can
    use a map when its jobs belong to this member. It cannot use a completion
    record, since an attempt with outstanding units does not write one.
    An unreadable or mismatched map keeps its own refusal (``run``, the run's
    own ``RunFingerprint``, words it, issue #11581)."""
    from . import sim_batch, sim_batch_shards

    libraries = _worker_libraries(netlist)
    if not libraries:
        return
    shard_map = os.path.join(artifacts_dir, sim_batch.BATCH_SHARDS_FILENAME)
    if os.path.isfile(record):
        path, collect = record, ""
    elif (
        loaded := sim_batch_shards.load_resume_shard_map(
            shard_map, fingerprint, request, run=run
        )
    ) is not None and any(
        not sim_batch_observer.owns_retry_job(row["job_id"]) for row in loaded[1]
    ):
        path = shard_map
        collect = (
            f"; --attach {shard_map} --collect-partial still reports the jobs "
            "that finished"
        )
    else:
        return
    observer = sim_batch_observer.current_job_observer()
    remedy = (
        "the retry could not establish that its batch-set member owns this state; "
        "use a new output directory to run every unit again"
        if observer is not None and observer.retry_jobs
        else "delete it or drop --resume to run every unit again"
    )
    raise SimError(
        f"--resume: cannot reuse the results in {path}: {_describe(libraries)}; "
        f"{remedy}{collect}",
        code=sim_batch.BATCH_SHARD_MANIFEST_CODE,
    )


def refuse_unverified_receipt(
    netlist: BatchNetlist | None, receipt: dict[str, Any], job_id: str
) -> None:
    """Refuse automatic reuse of a receipt on either dispatch path."""
    from .sim_batch import BATCH_SHARD_MANIFEST_CODE

    if netlist is None:
        return
    staged = netlist.staged
    if staged is None:
        # Legacy receipts have no closure key to compare against the new nonce.
        error = netlist.closure["netlist_closure_error"]
        reason = f"this host cannot verify the netlist closure: {error}"
    elif sim_batch_observer.owns_retry_job(job_id):
        return
    elif staged.worker_libraries:
        reason = _describe(staged.worker_libraries)
    elif staged.host_resolved_includes and "netlist_closure" not in receipt:
        targets = ", ".join(target for target, _ in staged.host_resolved_includes)
        reason = f"this host cannot verify the netlist include closure ({targets})"
    else:
        # Modern receipts with these includes have their own resume policy.
        return
    raise SimError(
        f"--resume: cannot reuse batch job {job_id}: {reason}; "
        f"use --attach {job_id} with the original request to collect it, "
        "or drop --resume to submit a new job",
        code=BATCH_SHARD_MANIFEST_CODE,
    )
