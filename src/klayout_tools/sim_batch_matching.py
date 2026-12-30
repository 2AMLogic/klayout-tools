"""All-or-nothing collection by content identity for a blocking batch sweep."""

from __future__ import annotations

import os
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING, Any

from . import sim_batch
from .sim_batch_content_identity import NOT_ESTABLISHED, note_submission
from .sim_batch_contract import BATCH_WAITING_STATES, BatchError
from .sim_batch_find_completed import search_matches
from .sim_batch_fleet_status import read_fleet_inventory
from .sim_errors import SimError, request_options
from .sim_pin_settle import check_offhost_engine_version_pin

if TYPE_CHECKING:
    from .sim import _ResolvedSimRequest
    from .sim_batch_netlist import BatchNetlist
    from .sim_corner_point import CornerPoint


class ReuseUsageError(SimError):
    """The selected request or mode cannot use --reuse-matching."""


def check_request(
    request: dict, backend: str, resume: bool | None, other_mode: bool
) -> None:
    if "commands" in request or "decks" in request:
        raise ReuseUsageError("--reuse-matching requires a corner/sweep request")
    if backend != "batch":
        raise ReuseUsageError("--reuse-matching requires the batch backend")
    if other_mode or (
        request_options(request).get("resume") if resume is None else resume
    ):
        raise ReuseUsageError("--reuse-matching requires a fresh blocking run")


@dataclass
class MatchedJob:
    job_id: str
    points: list[CornerPoint]
    # Only these units are taken from this job if earlier selections overlap.
    assigned: list[str]


@dataclass
class ReusePlan:
    jobs: list[MatchedJob] = field(default_factory=list)
    environment: dict[str, Any] = field(default_factory=dict)
    config: sim_batch.BatchConfig | None = None

    def collect(
        self,
        resolved: _ResolvedSimRequest,
        netlist: BatchNetlist,
        measurements: list[dict],
    ) -> tuple[list[dict], str | None, dict]:
        """Collect each selected job once. There is no submission path from here."""
        assert self.config is not None and self.jobs
        rows: dict[str, dict] = {}
        fleet = []
        engine_version = None
        for job in self.jobs:
            try:
                corners, version, remote = sim_batch._run_batch_job(
                    config=self.config,
                    job_id=job.job_id,
                    attach=True,
                    corner_points=job.points,
                    request=resolved.request,
                    netlist_path=resolved.dispatch_netlist_path,
                    batch_netlist=netlist,
                    timeout_s=resolved.timeout_s,
                    keep_artifacts=resolved.keep_artifacts,
                    want_waveforms=resolved.want_waveforms,
                    artifacts_dir=os.path.join(resolved.artifacts_dir, job.job_id),
                    measurements_spec=measurements,
                    request_dir=resolved.request_dir,
                )
                check_offhost_engine_version_pin(
                    resolved.engine_version_pin,
                    "batch",
                    resolved.engine,
                    version,
                    corners,
                )
            except (BatchError, SimError) as exc:
                raise SimError(
                    f"--reuse-matching could not collect job {job.job_id}: {exc}",
                    code=exc.code,
                    details={
                        **(getattr(exc, "details", None) or {}),
                        "job_id": job.job_id,
                        "units": job.assigned,
                    },
                    carried=getattr(exc, "carried", ()),
                ) from exc
            by_id = {row["corner_id"]: row for row in corners}
            rows.update((unit, by_id[unit]) for unit in job.assigned)
            assert remote is not None
            # Downstream worker-library and init provenance join on corner_ids.
            fleet.append({**remote, "corner_ids": job.assigned})
            if version is not None:
                engine_version = version
        ordered = [rows[p.corner_id] for p in resolved.corner_points]
        return (
            ordered,
            engine_version,
            fleet[0] if len(fleet) == 1 else {"fleet": fleet},
        )


def _eligible(matches: list[dict], config: sim_batch.BatchConfig) -> Iterator[dict]:
    """Prefer results, then observed in-flight jobs. Wider slices win ties,
    then the lookup's newest-first order. Probe inventory once, only if needed."""
    widest = sorted(matches, key=lambda m: m["unit_count"], reverse=True)
    yield from (m for m in widest if m["results_available"])
    yield from (m for m in widest if m["state"] in BATCH_WAITING_STATES)
    pending = [m for m in widest if m["state"] == "pending"]
    if pending:
        allocated = {job["job_id"] for job in read_fleet_inventory(config)["jobs"]}
        yield from (m for m in pending if m["job_id"] in allocated)


def plan_reuse(
    requested: bool,
    resolved: _ResolvedSimRequest,
    fingerprint: Callable[[], str],
    netlist: Any,
) -> ReusePlan:
    """Choose the source of every unit before collecting or submitting any job."""
    if not requested:
        return ReusePlan()
    from .sim_batch_complete import single_unit_yield

    points = resolved.corner_points
    backend = single_unit_yield(
        resolved.backend,
        resolved.backend_from_host_default,
        points,
        resolved.artifacts_dir,
        resolved.resume,
    )
    if backend != "batch":
        raise ReuseUsageError(
            f"--reuse-matching requires batch (resolved to {backend!r})"
        )
    identity, reason = note_submission(resolved, backend, False, fingerprint, netlist)
    report: dict[str, Any] = {"reused": False, "input_sha256": identity}
    plan = ReusePlan(environment={"batch_reuse": report})
    if identity is None:
        report.update(reason="identity_unavailable", detail=reason)
        return plan
    config = sim_batch.resolve_batch_config(
        resolved.request,
        corner_count=len(points),
        timeout_s=resolved.timeout_s,
        check_budget_ceiling=False,
        check_runner=False,
    )
    config = replace(config, reuse_matching=True)
    matches, _ = search_matches(
        config, identity, points, sim_batch._run_subprocess, flag="--reuse-matching"
    )
    missing = {p.corner_id for p in points}
    jobs = []
    for match in _eligible(matches, config):
        start = match["unit_start"]
        sent = points[start : start + match["unit_count"]]
        assigned = [p.corner_id for p in sent if p.corner_id in missing]
        if assigned:
            jobs.append(MatchedJob(match["job_id"], sent, assigned))
            missing.difference_update(assigned)
            if not missing:
                report.update(reused=True, not_established=list(NOT_ESTABLISHED))
                return ReusePlan(jobs, plan.environment, config)
    report.update(
        reason="incomplete_coverage" if matches else "no_matches",
        missing_units=[p.corner_id for p in points if p.corner_id in missing],
    )
    return plan
