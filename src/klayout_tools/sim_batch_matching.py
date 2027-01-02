"""All-or-nothing collection by content identity for a blocking batch sweep."""

from __future__ import annotations

import contextlib
import os
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING, Any

from . import sim_batch, sim_batch_pdk
from .sim_batch_content_identity import NOT_ESTABLISHED, note_submission
from .sim_batch_contract import (
    BATCH_RECEIPT_FILENAME,
    BATCH_REQUEST_FILENAME,
    BATCH_WAITING_STATES,
    BatchError,
)
from .sim_batch_find_completed import read_document, reread_results, search_matches
from .sim_batch_fleet_status import read_fleet_inventory
from .sim_batch_instance_time import attach_remote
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
    #: The output directory names another request's jobs, still to be collected.
    other_work: bool = False

    def collect(
        self,
        resolved: _ResolvedSimRequest,
        netlist: BatchNetlist,
        measurements: list[dict],
    ) -> tuple[list[dict], str | None, dict]:
        """Collect each selected job once. There is no submission path from here."""
        from .sim_batch_complete import record_path
        from .sim_batch_history import discard

        assert self.config is not None and self.jobs
        # As a fresh dispatch does: ``--resume`` must not replay an older result.
        outdir = resolved.artifacts_dir
        discard(outdir, record_path(outdir), keep_history=self.other_work)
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
            remote = _as_submitted(remote, self.config, job.job_id)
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


def _as_submitted(remote: dict, config: sim_batch.BatchConfig, job_id: str) -> dict:
    """``remote`` with the submit settings the job itself recorded in place of
    this caller's. A setting that cannot be read is ``None``."""

    def stored(name: str) -> dict | None:
        with contextlib.suppress(BatchError):
            return read_document(config, job_id, name, sim_batch._run_subprocess)
        return None

    job = stored("job.json")
    request = stored(f"inputs/{BATCH_REQUEST_FILENAME}")
    callers = ("image_profile", "capacity", "max_launch_attempts")
    kept = {key: value for key, value in remote.items() if key not in callers}
    if job is not None:
        kept.update((key, job[key]) for key in callers if key in job)
    # ``job.json`` names no profile for the default one.
    kept["image_profile"] = None if job is None else job.get("image_profile", "sim")
    options = None if request is None else request.get("options") or {}
    kept["requested_max_workers"] = (
        None if options is None else options.get("max_workers")
    )
    return kept


def _holds_other_work(
    artifacts_dir: str, fingerprint: Callable[[], str], request: dict
) -> bool:
    """Whether a shard map or submit receipt here names another request's jobs."""
    from .sim_batch_receipt import _read_receipt_file
    from .sim_batch_resume_receipt import runs_units_of

    shard_map = _read_receipt_file(
        os.path.join(artifacts_dir, sim_batch.BATCH_SHARDS_FILENAME)
    )
    if shard_map is not None and shard_map.get("fingerprint") != fingerprint():
        return True
    receipt = _read_receipt_file(os.path.join(artifacts_dir, BATCH_RECEIPT_FILENAME))
    if receipt is None:
        return False
    named = {"request_sha256", "units_request_sha256"} & receipt.keys()
    return bool(named) and not runs_units_of(receipt, request)


def finish_run(
    plan: ReusePlan,
    artifacts_dir: str,
    fingerprint: Callable[[], str],
    *args: Any,
    **kwargs: Any,
) -> bool:
    """:func:`sim_batch_complete.finish`, for a run that may have collected
    matches. No map or receipt names a collected sweep, so only a completion
    record can answer a later ``--resume``. Another request's map or receipt
    stays usable: no record is written over it and the checkpoint is kept.

    The jobs this invocation followed first get the fleet's instance time
    (issue #12524) unless the run's history already read it, so the record
    keeps the reading and a later replay of it re-emits the report as it
    was, without asking the fleet again."""
    attach_remote(kwargs["remote"], kwargs["request"], kwargs["backend"])
    return _finish_run(plan, artifacts_dir, fingerprint, *args, **kwargs)


def _finish_run(
    plan: ReusePlan,
    artifacts_dir: str,
    fingerprint: Callable[[], str],
    *args: Any,
    **kwargs: Any,
) -> bool:
    from .sim_batch_complete import finish

    if plan.jobs:
        if _holds_other_work(artifacts_dir, fingerprint, kwargs["request"]):
            return False
        if kwargs["outstanding"]:
            return True  # The checkpoint keeps what was collected.
        kwargs["resume_subset"] = True
    return finish(artifacts_dir, fingerprint, *args, **kwargs)


def _eligible(matches: list[dict], config: sim_batch.BatchConfig) -> Iterator[dict]:
    """Prefer results, then observed in-flight jobs. Wider slices win ties,
    then the lookup's newest-first order. Probe inventory once, only if needed,
    and re-read a pending job it does not list before that job is passed over."""
    widest = sorted(matches, key=lambda m: m["unit_count"], reverse=True)
    yield from (m for m in widest if m["results_available"])
    yield from (m for m in widest if m["state"] in BATCH_WAITING_STATES)
    pending = [m for m in widest if m["state"] == "pending"]
    if pending:
        allocated = {job["job_id"] for job in read_fleet_inventory(config)["jobs"]}
        yield from (m for m in pending if m["job_id"] in allocated)
        # It may have published and left the fleet since its status was read.
        for match in pending:
            if match["job_id"] not in allocated:
                latest = reread_results(
                    config, match, sim_batch._run_subprocess, flag="--reuse-matching"
                )
                if (
                    latest["results_available"]
                    or latest["state"] in BATCH_WAITING_STATES
                ):
                    yield latest


def plan_reuse(
    requested: bool,
    resolved: _ResolvedSimRequest,
    fingerprint: Callable[[], str],
    netlist: Any,
) -> ReusePlan:
    """Choose the source of every unit before collecting or submitting any job."""
    if not requested:
        return ReusePlan()
    plan = _select_jobs(resolved, fingerprint, netlist)
    plan.other_work = bool(plan.jobs) and _holds_other_work(
        resolved.artifacts_dir, fingerprint, resolved.request
    )
    if not plan.jobs:
        # Launch-only refusals, deferred so they cannot block a collection.
        sim_batch_pdk.require_expected_stamp(resolved.request, False, None)
        if resolved.recovery_check is not None:
            resolved.recovery_check()
    return plan


def _select_jobs(
    resolved: _ResolvedSimRequest, fingerprint: Callable[[], str], netlist: Any
) -> ReusePlan:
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
