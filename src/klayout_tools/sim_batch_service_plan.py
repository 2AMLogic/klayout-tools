"""Plan a ``batch-service`` submission from the service's published limits.

The launch service publishes, per shape, the longest a job may run and what an
hour of it costs, and a ceiling on the units of one request. From those and
the request this module decides, before anything is sent:

* **how many jobs.** One, unless the request has more units than one request
  may carry or ``batch.max_units_per_job`` allows, or its fully-serial bound
  (``options.timeout_s`` x units + klt startup) does not fit the shape's
  longest job. Then it is split into balanced jobs that do fit, as
  ``remote.hosts`` splits a ``batch`` run;
* **each job's bound,** which the service enforces by killing the job at it;
* **each job's hold** (:mod:`klayout_tools.sim_batch_estimate`), which is what
  ``klt sim`` prints before submitting and what ``--estimate-only`` stops at;
* **how long to wait for capacity.** Every request queues for fleet headroom,
  so the wait is not optional here: ``--wait-for-capacity`` /
  ``batch.capacity_wait_s`` / ``$KLT_BATCH_CAPACITY_WAIT_S`` set it, and unset
  or ``0`` takes the service's default.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from ._jsonnum import is_int
from .sim_batch_capacity import CapacityWait
from .sim_batch_contract import (
    _BATCH_JOB_OVERHEAD_S,
    BATCH_JOB_CEILING_CODE,
    SIM_IMAGE_PROFILES,
)
from .sim_batch_contract_jobspec import job_timeout_seconds
from .sim_batch_estimate import (
    EstimateError,
    Hold,
    compute_hold,
    describe,
    format_usd,
    resolved_shape,
    shape_entry,
    shape_max_seconds,
)
from .sim_batch_job_timeout import (
    _resolve_job_ceiling_check,
    _resolve_max_units_per_job,
    resolve_job_timeout_s,
)
from .sim_batch_knobs import (
    _resolve_capacity,
    _resolve_image_profile,
    _resolve_max_concurrent_jobs,
    _resolve_max_launch_attempts,
    resolve_capacity_wait_s,
)
from .sim_batch_service_errors import BAD_RESPONSE_CODE, UNSUPPORTED_CODE
from .sim_errors import SimError

SHAPE_UNAVAILABLE_CODE = "batch_service_shape_unavailable"

_FALLBACK_WAIT_S = 3600.0


@dataclass(frozen=True)
class JobPlan:
    """One job of the plan: its unit count, enforced bound and hold."""

    units: int
    max_seconds: int
    hold: Hold


@dataclass(frozen=True)
class Plan:
    """A planned submission. ``shape`` is the one the request names;
    ``priced_shape`` the one the service runs it on and prices it by."""

    shape: str
    priced_shape: str
    jobs: tuple[JobPlan, ...]
    max_launch_attempts: int | None
    job_timeout_s: float | None
    capacity_wait: CapacityWait
    #: Sent as the request's ``wait_seconds``; ``None`` takes the service's.
    wait_seconds: int | None
    #: How long this client lets a job sit queued before withdrawing it.
    queue_budget_s: float
    #: The most jobs staged, queued or running at once; ``None`` for no bound.
    max_concurrent: int | None = None
    notices: tuple[str, ...] = ()

    @property
    def hold_usd_micros(self) -> int:
        return sum(job.hold.hold_usd_micros for job in self.jobs)

    def as_report(self) -> dict[str, Any]:
        """The ``estimate`` object of a ``--estimate-only`` report."""
        return {
            "shape": self.priced_shape,
            "hold_usd_micros": self.hold_usd_micros,
            "jobs": [{"units": job.units, **job.hold.as_fields()} for job in self.jobs],
            "notices": list(self.notices),
        }

    def lines(self) -> list[str]:
        """What is printed before anything is submitted."""
        lines = []
        many = len(self.jobs) > 1
        for index, job in enumerate(self.jobs, start=1):
            label = f"job {index} of {len(self.jobs)}" if many else "the job"
            lines.append(
                f"klt sim: batch-service: {label} ({job.units} unit(s)) "
                f"{describe(job.hold)}"
            )
        if many:
            lines.append(
                f"klt sim: batch-service: {len(self.jobs)} jobs hold up to "
                f"{format_usd(self.hold_usd_micros)} in all"
            )
        lines.extend(f"klt sim: notice: {notice}" for notice in self.notices)
        return lines


def _limit(limits: Any, key: str) -> int | None:
    value = limits.get(key) if isinstance(limits, dict) else None
    return value if is_int(value) and value > 0 else None


def balanced_sizes(units: int, jobs: int) -> list[int]:
    """Unit counts of ``jobs`` contiguous, balanced slices of ``units`` --
    the sizes :func:`klayout_tools.sim_remote._shard_corner_points` cuts."""
    base, remainder = divmod(units, jobs)
    return [base + (1 if index < remainder else 0) for index in range(jobs)]


def _capacity_wait(
    batch_spec: dict[str, Any], flag: float | None, limits: Any
) -> tuple[CapacityWait, int | None, float, list[str]]:
    wait = CapacityWait.resolve(
        batch_spec, resolve_capacity_wait_s(batch_spec), flag, env=True
    )
    default_s = float(_limit(limits, "default_wait_s") or _FALLBACK_WAIT_S)
    if wait.requested_s <= 0:
        return wait, None, default_s, []
    notices = []
    asked_s = wait.requested_s
    longest = _limit(limits, "max_wait_s")
    if longest is not None and asked_s > longest:
        notices.append(
            f"the capacity wait of {asked_s:g}s is over the launch service's "
            f"longest of {longest}s and is shortened to it"
        )
        asked_s = float(longest)
    return wait, math.ceil(asked_s), asked_s, notices


def _enforce_ceiling(check: str, units: int, bound: int, ceiling: int) -> None:
    """Refuse a job whose bound is over the shape's longest, unless the
    request settles for a notice (``job_ceiling_check: "warn"``)."""
    if bound <= ceiling or check == "warn":
        return
    raise SimError(
        f"backend 'batch-service' refused before submission: a job of {units} "
        f"unit(s) is bounded at {bound}s, over the {ceiling}s its shape allows, and "
        f"request.batch.job_ceiling_check is {check!r}. Lower options.timeout_s or "
        "batch.job_timeout_s, use request.batch.image_profile 'simlong', or set "
        f'job_ceiling_check to "warn" to have the job killed at {ceiling}s',
        code=BATCH_JOB_CEILING_CODE,
    )


def plan_request(
    request: dict[str, Any],
    config: dict[str, Any],
    *,
    units: int,
    timeout_s: float,
    hosts: int = 1,
    capacity_wait_flag: float | None = None,
    recorded: Sequence[tuple[int, int | None]] = (),
) -> Plan:
    """Plan ``units`` units of ``request`` against the service's ``config``.
    ``recorded`` is the split an earlier run of the same request left open, as
    ``(units, max_seconds)``: it is kept whatever the service publishes now.
    Raises :class:`~klayout_tools.sim.SimError` for a request the service
    would refuse outright, so the refusal costs no submission."""
    batch_spec = request.get("batch") or {}
    shape = _resolve_image_profile(batch_spec, SIM_IMAGE_PROFILES) or "sim"
    if _resolve_capacity(batch_spec) != "spot":
        raise SimError(
            "backend 'batch-service' launches Spot capacity only; "
            "request.batch.capacity 'on-demand' is not available through it yet",
            code=UNSUPPORTED_CODE,
        )
    attempts = _resolve_max_launch_attempts(batch_spec)
    job_timeout_s = resolve_job_timeout_s(batch_spec)
    ceiling_check = _resolve_job_ceiling_check(batch_spec)
    asked_per_job = _resolve_max_units_per_job(batch_spec, ceiling_check)
    max_concurrent = _resolve_max_concurrent_jobs(batch_spec)
    priced = resolved_shape(shape, (request.get("models") or {}).get("pdk"))
    limits = config.get("limits")
    try:
        if shape_entry(config, priced).get("enabled") is not True:
            raise SimError(
                f"backend 'batch-service': shape {priced!r} is not available "
                "through the launch service",
                code=SHAPE_UNAVAILABLE_CODE,
            )
        ceiling = shape_max_seconds(config, priced)
        floor = _limit(limits, "min_max_seconds") or 1
        per_job = _limit(limits, "max_units") or max(1, units)
        if asked_per_job is not None:
            per_job = min(per_job, asked_per_job)
        if job_timeout_s is None and timeout_s > 0:
            fit = int((ceiling - _BATCH_JOB_OVERHEAD_S) // timeout_s)
            per_job = max(1, min(per_job, fit))
        count = min(max(1, units), max(hosts, math.ceil(units / per_job)))
        notices: list[str] = []
        jobs = []
        split = recorded or [(n, None) for n in balanced_sizes(max(1, units), count)]
        for size, posted_bound in split:
            bound = job_timeout_seconds(job_timeout_s, size, timeout_s)
            # A job an earlier run posted is re-attached to, not decided again.
            check = "warn" if posted_bound else ceiling_check
            _enforce_ceiling(check, size, bound, ceiling)
            if bound > ceiling and not notices:
                notices.append(
                    f"a job bounded at {bound}s is over the {ceiling}s shape "
                    f"{priced!r} allows and is killed at {ceiling}s; units without "
                    "a completion record by then are reported batch_job_timeout "
                    "(lower options.timeout_s or batch.job_timeout_s, or use "
                    "request.batch.image_profile 'simlong')"
                )
            max_seconds = posted_bound or min(max(bound, floor), ceiling)
            jobs.append(
                JobPlan(
                    size,
                    max_seconds,
                    compute_hold(config, priced, max_seconds, attempts),
                )
            )
    except EstimateError as exc:
        raise SimError(
            f"backend 'batch-service': {exc}", code=BAD_RESPONSE_CODE
        ) from None
    if recorded:
        notices.append(
            f"re-attaching to the {len(jobs)} job(s) an earlier run of this request "
            "left open, split and bounded as that run posted them"
        )
    elif count > 1:
        notices.append(
            f"{units} units are sent as {count} jobs of at most {jobs[0].units} "
            "units each (the launch service's per-request limits, --hosts or "
            "--max-units-per-job)"
        )
    wait, wait_seconds, queue_budget_s, wait_notices = _capacity_wait(
        batch_spec, capacity_wait_flag, limits
    )
    return Plan(
        shape=shape,
        priced_shape=priced,
        jobs=tuple(jobs),
        max_launch_attempts=attempts,
        job_timeout_s=job_timeout_s,
        capacity_wait=wait,
        wait_seconds=wait_seconds,
        queue_budget_s=queue_budget_s,
        max_concurrent=max_concurrent,
        notices=(*notices, *wait_notices),
    )
