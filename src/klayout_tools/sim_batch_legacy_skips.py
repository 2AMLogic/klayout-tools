"""Retained state that counts a worker-skipped corner as finished (#10610).

Older clients saved such corners in ``checkpoint.json`` and, after a fail-fast
probe skip, in ``batch-complete.json``. A resume keeps the corners that ran,
and keeps a skip only while the limit that caused it still binds.
"""

from __future__ import annotations

import json
import os
from typing import Any

from . import sim_batch, sim_batch_resume
from ._broken_pipe import print_diagnostic
from .sim_batch_worker_skips import legacy_probe_skips


def discard_checkpoint_skips(
    pre_completed: dict[str, dict[str, Any]], checkpoint: Any
) -> None:
    """Drop the worker skips an older batch checkpoint counted as completed."""
    for unit, corner in list(pre_completed.items()):
        if not sim_batch_resume._corner_ran(corner):
            del pre_completed[unit]
            checkpoint.completed.pop(unit, None)
            checkpoint.worker_models_lib.pop(unit, None)


def holds_skips(path: str) -> bool:
    """Whether a completion record at ``path`` holds a corner that never ran.
    Current writers leave no record while one is outstanding. ``False`` when
    there is no readable record."""
    try:
        with open(path, encoding="utf-8") as handle:
            corners = json.load(handle)["corners"]
        return not all(map(sim_batch_resume._corner_ran, corners))
    except (OSError, ValueError, KeyError, TypeError):
        return False


def _names_request(path: str) -> bool:
    with open(path, encoding="utf-8") as handle:
        return "request_sha256" in json.load(handle)


def restore_record(
    path: str,
    loaded: tuple[Any, ...],
    pre_completed: dict[str, dict[str, Any]],
    checkpoint: Any,
    request: dict[str, Any],
    timeout_s: float,
) -> bool:
    """Apply the completion record ``sim_batch_complete.load`` read. ``False``
    when a retained shard map must be harvested before the dispatch is known."""
    corners, version, remote, _, libraries = loaded
    ran = {u: c for u, c in corners.items() if sim_batch_resume._corner_ran(c)}
    if len(ran) == len(corners):
        pre_completed.update(corners)
        # The record covers every corner, so it also replaces whatever a
        # leftover checkpoint.json said about them (issue #10653).
        checkpoint.worker_models_lib = libraries
        print_diagnostic(
            f"klt sim: --resume reused all {len(corners)} unit(s) of a "
            f"completed run from {path}; nothing submitted"
        )
        return True
    recovered = [(u, c) for u, c in ran.items() if u not in pre_completed]
    pre_completed.update(recovered)
    # The rewritten record may name a request only if this one did.
    if not _names_request(path):
        checkpoint.request_sha256 = None
    checkpoint.record_many(
        recovered, version, {u: libraries[u] for u, _ in recovered if u in libraries}
    )
    # A later retry may have published a new map. Harvest its jobs before
    # deciding whether any of the old skips still applies.
    directory = os.path.dirname(path)
    if os.path.isfile(os.path.join(directory, sim_batch.BATCH_SHARDS_FILENAME)):
        return False
    for unit, corner in legacy_probe_skips(corners, remote, request, timeout_s).items():
        pre_completed.setdefault(unit, corner)
    return True
