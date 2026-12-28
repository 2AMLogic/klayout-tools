"""The completion-record step of a ``batch`` ``--resume``, split out of
:func:`sim_batch_complete.reuse_or_harvest` to keep that function within its
complexity budget (issue #11689).

A finished sweep's ``batch-complete.json`` supplies every corner offline, so
nothing is submitted. A record that ``--resume --retry-errored`` re-opened
(:mod:`sim_batch_errored_retry`) lacks those units' corners: the rest is reused
the same way, the re-opened ones stay outstanding, and the caller goes on to
harvest the retained shard map for them and to dispatch what it does not find.
The record's jobs stay listed in the merged ``fleet[]``.
"""

from __future__ import annotations

import os
from typing import TYPE_CHECKING, Any, NamedTuple

from ._broken_pipe import print_diagnostic

if TYPE_CHECKING:  # pragma: no cover - typing only
    from .sim_checkpoint_file import _Checkpoint
    from .sim_corner_point import CornerPoint


class ReusedRecord(NamedTuple):
    """What a completion record supplied to a resume: its engine version,
    provenance and history, and how many units a retry re-opened (``0`` for
    a record that covers the whole sweep)."""

    version: str | None
    remote: dict[str, Any] | None
    history: dict[str, Any] | None
    reopened: int


def reuse_record(
    artifacts_dir: str,
    checkpoint: _Checkpoint,
    corner_points: list[CornerPoint],
    netlist_sha: str | None,
    request: dict[str, Any],
    pre_completed: dict[str, dict[str, Any]],
) -> ReusedRecord | None:
    """Load the completion record under ``artifacts_dir`` into
    ``pre_completed`` and the checkpoint, or ``None`` when there is none (an
    unsharded run's partial checkpoint is then prepared as before). A record
    is admitted by :func:`sim_batch_complete.load`: every unit it covers, or
    re-opened by a retry, belongs to this sweep."""
    from . import sim_batch, sim_batch_complete, sim_batch_shards  # deferred

    path = sim_batch_complete.record_path(artifacts_dir)
    loaded = sim_batch_complete.load(
        path, checkpoint.fingerprint, corner_points, netlist_sha, request
    )
    if loaded is None:
        map_path = os.path.join(artifacts_dir, sim_batch.BATCH_SHARDS_FILENAME)
        if not os.path.isfile(map_path):
            sim_batch_shards.prepare_unsharded_checkpoint(
                pre_completed, checkpoint, corner_points
            )
        return None
    corners, engine_version, remote, history, libraries, attempts = loaded
    pre_completed.update(corners)
    # The record covers every corner, so it also replaces whatever a leftover
    # checkpoint.json said about them (issue #10653).
    checkpoint.worker_models_lib = libraries
    checkpoint.retried_units = attempts
    reopened = len(corner_points) - len(corners)
    if reopened:
        print_diagnostic(
            f"klt sim: --resume reused {len(corners)} of {len(corner_points)} "
            f"unit(s) of a completed run from {path}; {reopened} re-opened "
            "unit(s) stay outstanding"
        )
    else:
        print_diagnostic(
            f"klt sim: --resume reused all {len(corners)} unit(s) of a "
            f"completed run from {path}; nothing submitted"
        )
    return ReusedRecord(engine_version, remote, history, reopened)


def carry(
    record: ReusedRecord | None,
    version: str | None,
    environment: dict[str, Any] | None,
) -> tuple[str | None, dict[str, Any] | None, None]:
    """What ``reuse_or_harvest`` returns once its harvest ran: ``(version,
    environment, history)`` unchanged without a re-opened record; otherwise
    the record's engine version when the harvest brought none, and its jobs
    ahead of the harvested and dispatched ones in one ``fleet[]``, as a live
    shard map's are. The history starts afresh, as for any run that submits."""
    if record is None:
        return version, environment, None
    from .sim_batch_resume import merge_resume_environment  # deferred

    remote = record.remote
    if remote is not None:
        remote = {**remote, "fleet": remote.get("fleet") or [remote]}
    return (
        version or record.version,
        merge_resume_environment(remote, environment),
        None,
    )
