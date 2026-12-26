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

from . import _warn, sim_batch_observer, sim_batch_receipt
from .sim_batch_netlist import BatchNetlist
from .sim_checkpoint import _Checkpoint, restore_checkpoint
from .sim_errors import SimError


def _worker_libraries(netlist: Any) -> tuple[str, ...]:
    if not isinstance(netlist, BatchNetlist) or netlist.staged is None:
        return ()  # an unresolved closure already matches no earlier run
    return netlist.staged.worker_libraries


def _libraries_blocking_job_reuse(netlist: Any) -> tuple[str, ...]:
    """A set retry can collect the jobs its own previous attempt started."""
    observer = sim_batch_observer.current_job_observer()
    if observer is not None and (
        observer.retry_report is not None or observer.same_run_retry
    ):
        return ()
    return _worker_libraries(netlist)


def _describe(libraries: tuple[str, ...]) -> str:
    return (
        "the netlist loads .lib file(s) the worker reads from its own PDK "
        f"({', '.join(libraries)}), and this host cannot tell whether they changed"
    )


def open_worker_checkpoint(
    path: str, fingerprint: str, netlist: Any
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

    completed, _, checkpoint = restore_checkpoint(path, fingerprint)
    if completed:
        _warn.warn(
            f"klt sim: notice: --resume does not reuse {len(completed)} "
            f"checkpointed corner(s): {_describe(libraries)}"
        )
    checkpoint.completed.clear()
    checkpoint.engine_version = None
    # A rerun corner must not inherit the models.lib hash of the run set aside.
    checkpoint.worker_models_lib.clear()
    if retry is not None:
        retry.saved = path, checkpoint
    return checkpoint


def refuse_retained_results(
    netlist: Any,
    record: str,
    artifacts_dir: str,
    fingerprint: str,
    request: dict[str, Any],
) -> None:
    """Refuse ``--resume`` over a finished run's completion ``record`` or a
    cut-off run's shard map, before any remote read. A map that cannot be read
    or belongs to another request keeps its own refusal, and one that lists no
    shards holds nothing to reuse."""
    from . import sim_batch, sim_batch_shards

    libraries = _libraries_blocking_job_reuse(netlist)
    if not libraries:
        return
    shard_map = os.path.join(artifacts_dir, sim_batch.BATCH_SHARDS_FILENAME)
    if os.path.isfile(record):
        path, collect = record, ""
    elif sim_batch_shards.load_resume_shard_map(shard_map, fingerprint, request):
        path = shard_map
        collect = (
            f"; --attach {shard_map} --collect-partial still reports the jobs "
            "that finished"
        )
    else:
        return
    raise SimError(
        f"--resume: cannot reuse the results in {path}: {_describe(libraries)}; "
        f"delete it or drop --resume to run every unit again{collect}",
        code=sim_batch.BATCH_SHARD_MANIFEST_CODE,
    )


def may_reattach(checkpoint: Any, netlist: Any, artifacts_dir: str) -> bool:
    """Refuse an unverifiable receipt before polling or submitting a job."""
    from . import sim_batch

    if checkpoint is None:
        return False
    libraries = _libraries_blocking_job_reuse(netlist)
    if not libraries:
        return True
    job_id = (sim_batch_receipt._read_receipt(artifacts_dir) or {}).get("job_id")
    if isinstance(job_id, str) and job_id:
        raise SimError(
            f"--resume: cannot reuse batch job {job_id}: {_describe(libraries)}; "
            f"use --attach {job_id} with the original request to collect it, "
            "or drop --resume to submit a new job",
            code=sim_batch.BATCH_SHARD_MANIFEST_CODE,
        )
    return False
