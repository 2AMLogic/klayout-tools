"""Retained state around worker-skipped and orphaned corners (#10610).

Older clients saved such corners as finished in ``checkpoint.json`` and, after
a fail-fast probe skip, in ``batch-complete.json``. A resume keeps the corners
that ran, and keeps a skip only while the limit that caused it still binds. A
later retry that is skipped again is saved back into that record, and a
receipt whose job orphaned its units is not re-attached.
"""

from __future__ import annotations

import json
import os
from typing import Any

from . import (
    sim_batch,
    sim_batch_history,
    sim_batch_receipt,
    sim_batch_resume,
    sim_batch_reuse,
    sim_batch_shard_map,
    sim_batch_shards,
)
from ._broken_pipe import print_diagnostic
from .sim_batch_fleet_rollups import job_records
from .sim_batch_shard_map import _publish_batch_json
from .sim_batch_worker_skips import WORKER_SKIP_CODES, legacy_probe_skips


def discard_checkpoint_skips(
    pre_completed: dict[str, dict[str, Any]], checkpoint: Any
) -> None:
    """Drop the worker skips an older batch checkpoint counted as completed."""
    for unit, corner in list(pre_completed.items()):
        if not sim_batch_resume._corner_ran(corner):
            del pre_completed[unit]
            checkpoint.completed.pop(unit, None)
            checkpoint.worker_models_lib.pop(unit, None)
            checkpoint.worker_ngspice_init.pop(unit, None)


def holds_skips(path: str) -> bool:
    """Whether a completion record at ``path`` holds a corner that never ran.
    Current writers create none while one is outstanding, and only update such
    an older one. ``False`` when there is no readable record."""
    try:
        with open(path, encoding="utf-8") as handle:
            corners = json.load(handle)["corners"]
        return not all(map(sim_batch_resume._corner_ran, corners))
    except (OSError, ValueError, KeyError, TypeError):
        return False


def _names_request(path: str) -> bool:
    with open(path, encoding="utf-8") as handle:
        return "request_sha256" in json.load(handle)


def _mapped_units(
    directory: str,
    checkpoint: Any,
    corner_points: list[Any],
    request: dict[str, Any],
) -> set[str] | None:
    """The units a retained shard map lists, or ``None`` without a usable map.
    Refuses the maps the harvest refuses, before anything else is read."""
    loaded = sim_batch_shards.load_resume_shard_map(
        os.path.join(directory, sim_batch.BATCH_SHARDS_FILENAME),
        checkpoint.fingerprint,
        request,
        run=getattr(checkpoint, "keyed_by", None),
    )
    if loaded is None:
        return None
    _, entries, hosts = loaded
    sim_batch_shard_map.recover_legacy_units(entries, corner_points, hosts)
    return {
        unit
        for entry in entries
        for unit in sim_batch_shard_map.recorded_units(entry) or ()
    }


def restore_record(
    path: str,
    loaded: tuple[Any, ...] | None,
    pre_completed: dict[str, dict[str, Any]],
    checkpoint: Any,
    corner_points: list[Any],
    harvest_kwargs: dict[str, Any],
) -> tuple[str | None, dict[str, Any] | None, dict[str, Any] | None] | None:
    """Apply the completion record ``sim_batch_complete.load`` read and return
    the engine version, remote environment and history the resume reports, the
    last marked when units are still to be dispatched. ``None`` when there is no
    record or a retained shard map must be harvested before the dispatch is
    known; the record still decides the skips of units that map does not list."""
    if loaded is None:
        return None
    corners, version, remote, history, libraries, inits = loaded
    ran = {u: c for u, c in corners.items() if sim_batch_resume._corner_ran(c)}
    if len(ran) == len(corners):
        pre_completed.update(corners)
        # The record covers every corner, so it also replaces whatever a
        # leftover checkpoint.json said about them (issue #10653).
        checkpoint.worker_models_lib = libraries
        checkpoint.worker_ngspice_init = inits
        print_diagnostic(
            f"klt sim: --resume reused all {len(corners)} unit(s) of a "
            f"completed run from {path}; nothing submitted"
        )
        return version, remote, history
    recovered = [(u, c) for u, c in ran.items() if u not in pre_completed]
    pre_completed.update(recovered)
    # The rewritten record may name a request only if this one did.
    if not _names_request(path):
        checkpoint.request_sha256 = None
    checkpoint.record_many(
        recovered,
        version,
        {u: libraries[u] for u, _ in recovered if u in libraries},
        inits,
    )
    # A later retry may have published a map. It is newer than the record, so
    # its harvest decides the units it lists.
    directory = os.path.dirname(path)
    mapped = _mapped_units(
        directory, checkpoint, corner_points, harvest_kwargs["request"]
    )
    if mapped is None:
        retire_orphaned_job(directory, list(corners.values()), remote)
    # A later retry may already have finished a unit the record shows skipped.
    decided = set(pre_completed) | (mapped or set())
    pre_completed.update(
        legacy_probe_skips(
            {u: c for u, c in corners.items() if u not in decided},
            remote,
            history,
            harvest_kwargs["request"],
            harvest_kwargs["timeout_s"],
            path,
        )
    )
    if mapped is not None:
        return None
    if len(pre_completed) < len(corner_points):
        history = {**(history or {}), sim_batch_history.REDISPATCH: True}
    return version, remote, history


def retire_orphaned_job(
    artifacts_dir: str,
    corners: list[dict[str, Any]],
    remote: dict[str, Any] | None,
) -> None:
    """Stop ``--resume`` re-attaching to the receipt's job once every unit it
    ran is orphaned: its report cannot change, so only a new job can run them."""
    path = os.path.join(artifacts_dir, sim_batch.BATCH_RECEIPT_FILENAME)
    receipt = sim_batch_receipt._read_receipt_file(path)
    if receipt is None:
        return
    orphaned = {
        corner["corner_id"]
        for corner in corners
        if any(d["code"] == "orphaned" for d in corner["diagnostics"])
    }
    for job in job_records(remote):
        if job and job.get("job_id") == receipt.get("job_id"):
            ids = job.get("corner_ids")
            if ids and orphaned.issuperset(ids):
                sim_batch._write_batch_receipt(
                    path, {**receipt, "units_orphaned": True}
                )


def note_skipped_retry(
    path: str,
    corners: list[dict[str, Any]],
    remote: dict[str, Any] | None,
    checkpoint: Any,
    history: dict[str, Any] | None,
) -> None:
    """Save a retry the worker skipped again into the older record it came from.

    One job leaves no shard map, so the record would go on naming the earlier
    attempt and its limits. A retry with a lost unit is not saved: its job is
    still to be collected through the receipt."""
    if not holds_skips(path) or os.path.isfile(
        os.path.join(os.path.dirname(path), sim_batch.BATCH_SHARDS_FILENAME)
    ):
        return
    if not all(
        sim_batch_resume._corner_ran(corner)
        or any(d["code"] in WORKER_SKIP_CODES for d in corner["diagnostics"])
        for corner in corners
    ):
        return
    with open(path, encoding="utf-8") as handle:
        document = json.load(handle)
    known = {job.get("job_id") for job in job_records(document.get("remote")) if job}
    if all(job.get("job_id") in known for job in job_records(remote) if job):
        return
    document.update(corners=corners, remote=remote)
    if history is not None:
        # A later retry under another limit cannot read this round's journal.
        document["history"] = history
    if checkpoint is not None:
        units = {corner["corner_id"] for corner in corners}
        # Replace the evidence whole: an entry left from the earlier attempt
        # would be read as this one's (issues #10653, #11663).
        document.pop(sim_batch_reuse.RECORDED_LIBRARIES, None)
        document.pop(sim_batch_reuse.RECORDED_NGSPICE_INIT, None)
        document.update(
            sim_batch_reuse.recorded_payload(checkpoint.worker_models_lib, units)
        )
        document.update(
            sim_batch_reuse.recorded_init_payload(checkpoint.worker_ngspice_init, units)
        )
    try:
        _publish_batch_json(path, document)
    except OSError as exc:
        print_diagnostic(
            f"klt sim: warning: could not update completion record {path} ({exc}); "
            "a later --resume will judge these skips by the earlier job's limits"
        )
