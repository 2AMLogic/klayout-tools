"""Dispatch a prepared sweep to its backend or collect jobs selected for reuse."""

from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from . import sim_batch_service
from .sim_batch_netlist import BatchNetlist
from .sim_batch_plan import plan_explicit_batch_fleet
from .sim_echo_checks import OFFHOST_BACKENDS

if TYPE_CHECKING:
    from .sim import _ResolvedSimRequest
    from .sim_batch_corner_jobs import AttachEvidence
    from .sim_batch_matching import ReusePlan
    from .sim_corner_point import CornerPoint
    from .sim_environment_report import NetlistDigests


def dispatch_corners(
    resolved: _ResolvedSimRequest,
    backend_kwargs: dict[str, Any],
    *,
    backend: str,
    points: list[CornerPoint],
    hosts: int,
    fleet_hosts: int,
    attach: str | None,
    attach_evidence: AttachEvidence,
    fingerprint: Callable[[], str],
    netlist: NetlistDigests,
    capacity_wait_s: float | None,
    resume: bool,
    resume_subset: bool,
    reuse_plan: ReusePlan,
) -> tuple[list[dict], str | None, dict | None]:
    from . import sim

    measurements = backend_kwargs["measurements_spec"]
    if reuse_plan.jobs:
        assert isinstance(netlist, BatchNetlist)
        return reuse_plan.collect(resolved, netlist, measurements)
    if not points and backend in OFFHOST_BACKENDS and attach is None:
        return [], None, None  # An all-covered resume dispatches nothing.
    service = backend == sim_batch_service.BACKEND
    if service:
        # One call plans its own jobs: `hosts` is the least it may use.
        backend_kwargs.update(
            hosts=fleet_hosts,
            capacity_wait_flag=capacity_wait_s,
            batch_netlist=netlist,
            monte_carlo_stats=resolved.monte_carlo_stats,
        )
    if service or hosts == 1 or attach is not None:
        if backend == "batch":
            backend_kwargs.update(
                shard_fingerprint=fingerprint,
                batch_netlist=netlist,
                capacity_wait_flag=capacity_wait_s,
                attach_evidence=attach_evidence,
                recovery_check=resolved.recovery_check,
                explicit_points=points if resume_subset else None,
            )
        return sim._BACKENDS[backend](corner_points=points, **backend_kwargs)
    if backend in OFFHOST_BACKENDS:
        fleet = sim._run_remote_fleet if backend == "remote" else sim._run_batch_fleet
        shard_kwargs: dict[str, Any] = {}
        if backend == "batch":
            config, ceiling, fleet_hosts = plan_explicit_batch_fleet(
                resolved.request,
                unit_count=len(points),
                timeout_s=resolved.timeout_s,
                hosts=fleet_hosts,
                capacity_wait_flag=capacity_wait_s,
            )
            shard_kwargs.update(
                config=config,
                job_ceiling=ceiling,
                shard_fingerprint=fingerprint,
                host_budget=hosts,
                resume=bool(resume),
                batch_netlist=netlist,
            )
        corners, version, remote = fleet(
            corner_points=points,
            netlist_path=resolved.dispatch_netlist_path,
            timeout_s=resolved.timeout_s,
            keep_artifacts=resolved.keep_artifacts,
            want_waveforms=resolved.want_waveforms,
            artifacts_dir=resolved.artifacts_dir,
            request=resolved.request,
            hosts=fleet_hosts,
            measurements_spec=measurements,
            request_dir=resolved.request_dir,
            **shard_kwargs,
        )
        if shard_kwargs.get("job_ceiling") and remote is not None:
            remote = {**remote, "job_ceiling": ceiling}
        return corners, version, remote

    def run_shard(
        shard: list[CornerPoint],
    ) -> tuple[list[dict], str | None, dict | None]:
        return sim._BACKENDS[backend](
            corner_points=shard, concurrent_shards=len(points) > 1, **backend_kwargs
        )

    return sim._run_sharded(
        shard_runner=run_shard,
        corner_points=points,
        hosts=hosts,
        measurements_spec=measurements,
    )
