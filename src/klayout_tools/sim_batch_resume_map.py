"""What a fleet run and ``--resume`` record on, and read back from, the retained
shard map (``batch-shards.json``, issues #3896 and #10613). Split out of
:mod:`sim_batch` and :mod:`sim_batch_resume`, which re-import these under the
same names, to keep those modules under their file-size ceilings."""

from __future__ import annotations

import os
from datetime import datetime, timezone
from typing import TYPE_CHECKING, Any

from .sim_batch_launch_seen import publish_shard_map

if TYPE_CHECKING:  # pragma: no cover - typing only
    from .sim_batch import _ShardManifest
    from .sim_batch_shards import ShardFingerprint

_ShardResult = tuple[list[dict[str, Any]], str | None, dict[str, Any] | None]


def _entry_index(entry: dict[str, Any]) -> int:
    """A shard map entry's index (``0`` when absent or malformed)."""
    return int(entry.get("index") or 0)


def _mark_collected(
    manifest: _ShardManifest | None, index: int, result: _ShardResult
) -> None:
    """Record a shard whose outputs were actually collected (issue #3896);
    a failed or timed-out job returns unrun corners and stays ``launched``."""
    environment = result[2]
    if manifest is not None and environment and environment.get("client_collected_at"):
        manifest.mark(index, "collected")


def _mark_map_collected(
    path: str, document: dict[str, Any], indexes: list[int]
) -> None:
    """Stamp ``collected`` on the harvested map entries, exactly as the
    fleet's own collect path would (issue #5775), so the map a resumed run
    leaves behind does not list as outstanding a shard whose outputs this
    run already took."""
    wanted = set(indexes)
    for entry in document.get("shards") or ():
        if _entry_index(entry) not in wanted:
            continue
        if entry.get("state") == "collected":
            continue
        entry["state"] = "collected"
        if not entry.get("collected_at"):
            entry["collected_at"] = datetime.now(timezone.utc).isoformat()
    publish_shard_map(path, document)


def _mark_unstarted_waited(
    manifest: _ShardManifest | None,
    index: int,
    prior: dict[str, Any] | None,
    result: _ShardResult,
) -> None:
    """Record a resumed re-attach that waited a ``launching`` shard out
    without one ``status.json`` to show (issue #10613): nothing was collected
    and no state was ever observed. A job that showed a state -- running, then
    a poll that gave up -- is never stamped, and neither is a shard in any
    other map state: a ``launched`` job was paid for, so one still queued, or
    whose status reads fail, is polled again by every later ``--resume``."""
    environment = result[2]
    if manifest is None or prior is None or environment is None:
        return
    if prior.get("state") != "launching":
        return
    if not environment.get("client_collected_at") and environment.get("state") is None:
        manifest.mark_unstarted_waited(index)


def _mark_resumed(result: _ShardResult, resumed: bool) -> _ShardResult:
    """Stamp the additive ``resumed`` flag on a shard's ``fleet[]`` entry."""
    corners, engine_version, environment = result
    if environment is not None:
        environment = {**environment, "resumed": resumed}
    return corners, engine_version, environment


def reattach_entry(
    manifest: _ShardManifest | None, index: int, points: list[Any]
) -> dict[str, Any] | None:
    """The matching prior job, unless the harvest already confirmed it missing."""
    from .sim_batch import _units_digest

    if manifest is None:
        return None
    entry = manifest.prior.get(str(index))
    if entry is None or entry["job_id"] in manifest.missing_jobs:
        return None
    return entry if entry["units_sha256"] == _units_digest(points) else None


def kept_groups(
    prior: dict[str, dict[str, Any]],
    probed: dict[str, Any],
    corner_points: list[Any],
    missing_jobs: frozenset[str] = frozenset(),
) -> tuple[list[list[Any]], list[Any]]:
    """Keep running jobs intact and replace each missing job's outstanding
    units together. Return the groups in map order and the unclaimed units."""
    from . import sim_batch_shard_map as shard_map

    kept: list[list[Any]] = []
    taken: set[str] = set()
    by_id = {point.corner_id: point for point in corner_points}
    for key in sorted(prior, key=int):
        entry = prior[key]
        if entry["job_id"] in missing_jobs:
            # One replacement for the missing shard's outstanding units.
            points = [
                by_id[u]
                for u in shard_map.recorded_units(entry) or []
                if u in by_id and u not in taken
            ]
        elif shard_map.attached(entry, probed):
            points = shard_map._entry_points(entry, by_id, taken) or []
        else:
            continue
        if points:
            kept.append(points)
            taken.update(point.corner_id for point in points)
    return kept, [point for point in corner_points if point.corner_id not in taken]


def resumes_a_recorded_shard(
    artifacts_dir: str,
    shard_fingerprint: ShardFingerprint | None,
    checkpoint: Any,
    corner_points: list[Any],
) -> bool:
    """Use fleet dispatch for a recorded group even when one host suffices.
    This preserves running jobs and replaces a missing shard as a group.
    An unsharded run needs no shard fingerprint."""
    from . import sim_batch
    from .sim_batch_shards import resolve_fingerprint

    path = os.path.join(artifacts_dir, sim_batch.BATCH_SHARDS_FILENAME)
    if checkpoint is None or not os.path.isfile(path):
        return False
    fingerprint = resolve_fingerprint(shard_fingerprint) or checkpoint.fingerprint
    manifest = sim_batch._ShardManifest.open(artifacts_dir, fingerprint, 1, resume=True)
    kept, _ = kept_groups(
        manifest.prior, manifest.probed, corner_points, manifest.missing_jobs
    )
    return bool(kept)
