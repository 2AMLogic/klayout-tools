"""Recover a corner submit-only plan and locate its jobs in the original request."""

from __future__ import annotations

import os
from typing import Any

from . import sim_batch, sim_batch_shard_map
from .sim_batch_shards import (
    SUBMIT_ONLY_UNSUPPORTED_CODE,
    ShardFingerprint,
    refuse_capped_submit,
    resolve_fingerprint,
)
from .sim_corner_point import CornerPoint
from .sim_errors import SimError


def open_submit_manifest(
    artifacts_dir: str | None,
    shard_fingerprint: ShardFingerprint | None,
    config: sim_batch.BatchConfig,
    request: dict[str, Any],
    *,
    hosts: int | None = None,
) -> sim_batch._ShardManifest | None:
    """Read a retry's plan before dispatch, or prepare a fresh map for ``hosts``."""
    if hosts is None and (
        artifacts_dir is None
        or not os.path.isfile(
            os.path.join(artifacts_dir, sim_batch.BATCH_SHARDS_FILENAME)
        )
    ):
        return None
    fingerprint = resolve_fingerprint(shard_fingerprint)
    if artifacts_dir is None or fingerprint is None:
        raise SimError(
            "--submit-only on a sharded request needs an artifacts dir and a "
            "request fingerprint to write the shard map",
            code=SUBMIT_ONLY_UNSUPPORTED_CODE,
        )
    return sim_batch._open_shard_manifest(
        artifacts_dir,
        fingerprint,
        hosts or 1,
        resume=True,
        config=config,
        submit_request=request,
    )


def recorded_submit_shards(
    manifest: sim_batch._ShardManifest,
    corner_points: list[CornerPoint],
    cap: int | None,
) -> list[list[CornerPoint]]:
    """Recover the stored dispatch slots. An attach's leftover group has no job."""
    hosts = manifest.hosts
    refuse_capped_submit(hosts, cap, "a request")
    sim_batch.refuse_hosts_over_units(hosts, len(corner_points))
    recorded = sim_batch_shard_map.recorded_shards(manifest.prior, corner_points, hosts)
    if len(recorded) == hosts and all(recorded):
        return recorded
    if len(manifest.prior) < hosts:
        # Older writers published individual rows of the balanced partition.
        # Fill missing slots only if every recorded job agrees at its own index.
        balanced = sim_batch._shard_corner_points(corner_points, hosts)
        if all(recorded[int(i)] == balanced[int(i)] for i in manifest.prior):
            return balanced
    raise SimError(
        f"--submit-only: cannot recover the {hosts} recorded shards from "
        f"{manifest.path}; use --resume to recover the outstanding units",
        code=sim_batch.BATCH_SHARD_MANIFEST_CODE,
    )


def receipt_unit_starts(
    corner_points: list[CornerPoint], shards: list[list[CornerPoint]]
) -> list[int]:
    """Resolve every receipt range before a job is staged or the map is written."""
    positions = {point.corner_id: i for i, point in enumerate(corner_points)}
    starts = []
    for index, points in enumerate(shards):
        start = positions[points[0].corner_id]
        if corner_points[start : start + len(points)] != points:
            raise SimError(
                f"--submit-only: recorded shard {index} is not a contiguous slice "
                "of the original request; use --attach on the shard map or --resume",
                code=SUBMIT_ONLY_UNSUPPORTED_CODE,
            )
        starts.append(start)
    return starts
