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
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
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
    _resolve_max_job_seconds,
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
    #: Plans a new job of so many units under the request's own limits, for one
    #: that replaces a recorded job. Raises where a first submission would.
    fresh: Callable[[int], JobPlan] = field(repr=False, compare=False)
    #: The most jobs staged, queued or running at once; ``None`` for no bound.
    max_concurrent: int | None = None
    notices: tuple[str, ...] = ()

    def check_replay(self, job: JobPlan) -> None:
        """A replay can buy a new admission with the *original* bound.
        Shortening that bound would change the identity of the request."""
        current = self.fresh(job.units)
        if job.max_seconds > current.max_seconds:
            raise SimError(
                f"backend 'batch-service': the recorded job's {job.max_seconds}s "
                f"bound exceeds the current {current.max_seconds}s limit. "
                "The original request cannot be replayed with a shorter bound. "
                "No new admission was requested",
                code=BATCH_JOB_CEILING_CODE,
            )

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
                f"klt sim: batch-service: {label} ({job.units} unit(s), "
                f"bound {job.max_seconds}s) {describe(job.hold)}"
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


def _ceiling(
    batch_spec: dict[str, Any], shape: str, longest: int, floor: int
) -> tuple[int, str]:
    """The longest a job may run, and whose limit that is: the shape's, or the
    caller's own where ``batch.max_job_seconds`` / its environment variable
    asks for less. The caller's cannot raise the shape's."""
    value, source = _resolve_max_job_seconds(batch_spec, {})
    if source not in ("request", "env") or value >= longest:
        return longest, f"shape {shape!r} allows"
    if value < floor:
        raise SimError(
            f"backend 'batch-service': batch.max_job_seconds {value:g} is under the "
            f"{floor}s the launch service sets as a job's shortest bound",
            code=BATCH_JOB_CEILING_CODE,
        )
    return int(value), "batch.max_job_seconds allows"


def _enforce_ceiling(
    check: str, units: int, bound: int, ceiling: int, limit: str
) -> None:
    """Refuse a job whose bound is over the longest it may run, unless the
    request settles for a notice (``job_ceiling_check: "warn"``)."""
    if bound <= ceiling or check == "warn":
        return
    raise SimError(
        f"backend 'batch-service' refused before submission: a job of {units} "
        f"unit(s) is bounded at {bound}s, over the {ceiling}s {limit}, and "
        f"request.batch.job_ceiling_check is {check!r}. Lower options.timeout_s or "
        "batch.job_timeout_s, use request.batch.image_profile 'simlong', or set "
        f'job_ceiling_check to "warn" to have the job killed at {ceiling}s',
        code=BATCH_JOB_CEILING_CODE,
    )


@dataclass(frozen=True)
class _Terms:
    """What bounds and prices each job of one request."""

    config: dict[str, Any]
    shape: str
    attempts: int | None
    job_timeout_s: float | None
    timeout_s: float
    check: str
    floor: int
    ceiling: int
    #: Whose limit ``ceiling`` is, for a message.
    limit: str
    #: ``batch.max_units_per_job``, which a recorded split may not respect.
    max_units: int | None

    def _bound(self, units: int) -> int:
        return job_timeout_seconds(self.job_timeout_s, units, self.timeout_s)

    def posted(self, units: int, max_seconds: int) -> JobPlan:
        """A job bounded at ``max_seconds``. One an earlier run posted is
        re-attached to with the bound it has, not decided again."""
        hold = compute_hold(self.config, self.shape, max_seconds, self.attempts)
        return JobPlan(units, max_seconds, hold)

    def fresh(self, units: int) -> JobPlan:
        """A job to be posted for the first time, or the refusal of one."""
        if self.max_units is not None and units > self.max_units:
            raise SimError(
                f"backend 'batch-service': an earlier run of this request recorded a "
                f"job of {units} units, over the {self.max_units} "
                "batch.max_units_per_job allows now. Nothing new was submitted. "
                "Collect it under the earlier limit, or cancel it and use another "
                "output directory",
                code=BATCH_JOB_CEILING_CODE,
            )
        bound = self._bound(units)
        _enforce_ceiling(self.check, units, bound, self.ceiling, self.limit)
        return self.posted(units, min(max(bound, self.floor), self.ceiling))

    def notices(self, sizes: Sequence[int]) -> list[str]:
        """What to say of jobs bounded over the ceiling, once for all."""
        over = [bound for bound in map(self._bound, sizes) if bound > self.ceiling]
        if not over:
            return []
        return [
            f"a job bounded at {over[0]}s is over the {self.ceiling}s {self.limit} "
            f"and is killed at {self.ceiling}s; units without "
            "a completion record by then are reported batch_job_timeout "
            "(lower options.timeout_s or batch.job_timeout_s, or use "
            "request.batch.image_profile 'simlong')"
        ]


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
        floor = _limit(limits, "min_max_seconds") or 1
        ceiling, limit = _ceiling(
            batch_spec, priced, shape_max_seconds(config, priced), floor
        )
        per_job = _limit(limits, "max_units") or max(1, units)
        if asked_per_job is not None:
            per_job = min(per_job, asked_per_job)
        if job_timeout_s is None and timeout_s > 0:
            fit = int((ceiling - _BATCH_JOB_OVERHEAD_S) // timeout_s)
            per_job = max(1, min(per_job, fit))
        count = min(max(1, units), max(hosts, math.ceil(units / per_job)))
        terms = _Terms(
            config=config,
            shape=priced,
            attempts=attempts,
            job_timeout_s=job_timeout_s,
            timeout_s=timeout_s,
            check=ceiling_check,
            floor=floor,
            ceiling=ceiling,
            limit=limit,
            max_units=asked_per_job,
        )
        split = recorded or [(n, None) for n in balanced_sizes(max(1, units), count)]
        jobs = [
            terms.fresh(size) if posted is None else terms.posted(size, posted)
            for size, posted in split
        ]
        notices = terms.notices([size for size, posted in split if posted is None])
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
        fresh=terms.fresh,
        max_concurrent=max_concurrent,
        notices=(*notices, *wait_notices),
    )
