"""One ``batch-service`` invocation's jobs: build and submit each request,
stage its inputs, wait out the queue, then hand the running job to the
collector ``batch`` uses. See :mod:`klayout_tools.sim_batch_service` for the
flow these steps belong to.
"""

from __future__ import annotations

import contextlib
import re
import tempfile
import time
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from . import sim_batch, sim_batch_receipt
from ._broken_pipe import print_diagnostic
from .sim_batch_capacity import CapacityWaitObserved
from .sim_batch_contract import (
    BATCH_CONCURRENCY_CAP_CODE,
    BATCH_JOB_CANCELLED_CODE,
    BATCH_NO_CAPACITY_CODE,
    BatchError,
)
from .sim_batch_corner_jobs import attribute_to_job
from .sim_batch_estimate import format_usd
from .sim_batch_service_errors import (
    BACKEND,
    BAD_RESPONSE_CODE,
    BUDGET_EXCEEDED_CODE,
    SERVICE_REFUSED_CODE,
    SERVICE_UNAVAILABLE_CODE,
    SERVICE_UNREACHABLE_CODE,
    UPLOAD_FAILED_CODE,
    ServiceError,
)
from .sim_batch_service_http import ServiceClient
from .sim_batch_service_plan import JobPlan, Plan
from .sim_batch_service_request import (
    OpenRequests,
    create_body,
    stage_inputs,
)
from .sim_batch_service_runner import (
    _REQUEST_TERMINAL,
    _interruptible,
    _ServiceRunner,
)
from .sim_batch_service_transfer import StagedInput, Transfers
from .sim_batch_transport import LAUNCH_LIMIT_EXHAUSTED
from .sim_remote import ShardResult, _points_to_push

if TYPE_CHECKING:
    from .sim_batch_contract_spec import BatchJobSpec
    from .sim_corner_point import CornerPoint

STAGING_EXPIRED_CODE = "batch_service_staging_expired"
LAUNCH_REFUSED_CODE = "batch_service_launch_refused"

#: The service expires a request left in ``staging`` after this long; the
#: client stops waiting a little later, so the service's own verdict wins.
_STAGING_LIMIT_S = 1800.0 + 120.0
#: Failures of a submit after which the service may still hold the request.
_MAY_BE_STORED = (SERVICE_UNAVAILABLE_CODE, SERVICE_UNREACHABLE_CODE)
_JOB_ID_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,95}")
#: ``BatchConfig`` transport fields no service run reads. The binary names no
#: program: a fleet command that escaped the seam could not be spawned.
_NO_STORE = "batch-service"
_NO_BINARY = "klt-batch-service-has-no-aws-cli"


def _sleep(seconds: float) -> None:
    time.sleep(seconds)  # looked up per call, so a test can replace it


@dataclass
class _Job:
    """One job of a run, from its plan to the request the service stored."""

    points: list[CornerPoint]
    plan: JobPlan
    asked: str
    job_id: str = ""
    replayed: bool = False
    spec: BatchJobSpec | None = None
    inputs: list[StagedInput] = field(default_factory=list)
    body: dict[str, Any] = field(default_factory=dict)
    document: dict[str, Any] = field(default_factory=dict)
    submitted_at: str = ""
    staging: Any = None


def _job_ran(document: dict[str, Any]) -> bool:
    """Whether an instance ever reported for the request's job."""
    return (
        document.get("state") in ("active", "done")
        or isinstance(document.get("job_status"), dict)
        or document.get("end_reason") in ("done", "failed", "timeout")
    )


def _queue_timeout(
    job_id: str, document: dict[str, Any], waited_s: float
) -> BatchError:
    """A queue wait that ran out, under the code ``batch`` gives the same
    cause: a Spot shortage, or the fleet's shared vCPU ceiling."""
    refusal = document.get("last_refusal")
    shortage = isinstance(refusal, dict) and refusal.get("class") == "capacity"
    code = BATCH_NO_CAPACITY_CODE if shortage else BATCH_CONCURRENCY_CAP_CODE
    why = (
        "the fleet found no Spot capacity for it"
        if shortage
        else "the fleet's shared vCPU headroom stayed in use"
    )
    return BatchError(
        f"job {job_id} was not launched within its capacity wait "
        f"(queued {waited_s:.0f}s): {why}. It was withdrawn and holds no budget; "
        "wait longer with --wait-for-capacity or submit again later",
        code=code,
    )


@dataclass
class _Run:
    """One ``batch-service`` invocation."""

    client: ServiceClient
    repo: str
    issue: int
    plan: Plan
    config: sim_batch.BatchConfig
    limits: dict[str, Any]
    request: dict[str, Any]
    netlist_path: str
    timeout_s: float
    keep_artifacts: bool
    want_waveforms: bool
    artifacts_dir: str
    measurements_spec: list[dict[str, Any]]
    request_dir: str | None
    open_requests: OpenRequests

    # -- submit ------------------------------------------------------------ #

    def _build(self, job: _Job, explicit: bool) -> None:
        job.job_id, job.replayed = self.open_requests.job_id(
            job.asked, sim_batch.new_job_id
        )
        job.spec = sim_batch._prepare_batch_job_spec(
            self.request,
            self.netlist_path,
            config=self.config,
            job_id=job.job_id,
            corner_count=len(job.points),
            timeout_s=self.timeout_s,
            keep_artifacts=self.keep_artifacts,
            want_waveforms=self.want_waveforms,
            explicit_points=_points_to_push(
                self.request, job.points, job.points if explicit else None
            ),
            request_dir=self.request_dir,
        )
        if job.staging is not None:
            job.staging.cleanup()
        job.staging = tempfile.TemporaryDirectory(prefix="klt-batch-service-")
        job.inputs = stage_inputs(job.spec, job.staging.name, self.limits)
        job.body = create_body(
            job_id=job.job_id,
            repo=self.repo,
            issue=self.issue,
            shape=self.plan.shape,
            max_seconds=job.plan.max_seconds,
            units=len(job.points),
            spec=job.spec,
            inputs=job.inputs,
            hold=job.plan.hold,
            wait_seconds=self.plan.wait_seconds,
        )

    def _post(self, job: _Job) -> dict[str, Any]:
        try:
            document = self.client.call(
                "POST", "/v1/requests", job.body, what="submit the request"
            )[1]
        except ServiceError as exc:
            if exc.code not in _MAY_BE_STORED and exc.error != "idempotency_conflict":
                # A final refusal: there is no request to re-attach to.
                self.open_requests.close(job.asked)
            raise
        if document.get("id") != job.job_id:
            raise ServiceError(
                "the launch service answered for a different request",
                code=BAD_RESPONSE_CODE,
            )
        return document

    def submit(self, job: _Job, explicit: bool) -> None:
        """Build and post one job. A reused id whose job has since changed
        is a conflict at the service; it is retired and the job posted once
        more under a new id."""
        self._build(job, explicit)
        job.submitted_at = sim_batch._utc_now()
        try:
            job.document = self._post(job)
        except ServiceError as exc:
            if not (job.replayed and exc.error == "idempotency_conflict"):
                raise
            self.open_requests.close(job.asked)
            self._build(job, explicit)
            job.document = self._post(job)
        held = job.document.get("hold_usd_micros")
        if held != job.plan.hold.hold_usd_micros:
            print_diagnostic(
                f"klt sim: notice: the launch service holds {format_usd(held)} "
                f"for job {job.job_id}, not the "
                f"{format_usd(job.plan.hold.hold_usd_micros)} computed here; its "
                "figure is the one charged"
            )
        verb = "re-attached to" if job.replayed else "accepted"
        print_diagnostic(
            f"klt sim: batch job {job.job_id} {verb} by the launch service "
            f"(state {job.document.get('state')}); run the same command again to "
            f"re-attach, or withdraw it with `klt sim --cancel {job.job_id} "
            f"--backend {BACKEND}`"
        )

    def withdraw(self, job: _Job) -> None:
        """Best-effort cancel of a request that will not be collected."""
        with contextlib.suppress(BatchError):
            self.client.call(
                "DELETE", f"/v1/requests/{job.job_id}", what="cancel the request"
            )

    # -- stage and queue --------------------------------------------------- #

    def _await_start(
        self, job: _Job, transfers: Transfers
    ) -> tuple[dict[str, Any], float]:
        """Upload the inputs, then wait until the request leaves the queue.
        Returns the request and the seconds it spent queued."""
        document = job.document
        uploaded = False
        began = time.monotonic()
        queued_at: float | None = None
        while True:
            state = document.get("state")
            now = time.monotonic()
            if state == "staging":
                if not uploaded and document.get("uploads"):
                    try:
                        transfers.upload_inputs(job.inputs, document)
                        document = transfers.ready(job.inputs)
                    except ServiceError:
                        self.withdraw(job)
                        self.open_requests.close(job.asked)
                        raise
                    uploaded = True
                    continue
                if now - began > _STAGING_LIMIT_S:
                    self.withdraw(job)
                    raise ServiceError(
                        f"job {job.job_id} was still being staged after "
                        f"{_STAGING_LIMIT_S:g}s and was withdrawn",
                        code=STAGING_EXPIRED_CODE,
                    )
            elif state == "queued":
                queued_at = now if queued_at is None else queued_at
                if now - queued_at > self.plan.queue_budget_s:
                    self.withdraw(job)
                    raise _queue_timeout(job.job_id, document, now - queued_at)
            else:
                return document, 0.0 if queued_at is None else now - queued_at
            _sleep(self.config.poll_interval_s)
            document = transfers.read()

    def _refuse_unstarted(
        self, job: _Job, document: dict[str, Any], waited_s: float
    ) -> None:
        """Raise for a request that ended without its job ever running."""
        state = document.get("state")
        if state not in _REQUEST_TERMINAL or _job_ran(document):
            return
        reason = document.get("end_reason")
        refusal = document.get("last_refusal")
        refusal_class = refusal.get("class") if isinstance(refusal, dict) else None
        if state == "expired":
            # Kept open: the service evaluates a replay of an expired request anew.
            if waited_s > 0 or refusal_class is not None:
                raise _queue_timeout(job.job_id, document, waited_s)
            raise ServiceError(
                f"job {job.job_id} expired before its inputs were staged",
                code=STAGING_EXPIRED_CODE,
            )
        self.open_requests.close(job.asked)
        if state == "cancelled":
            raise BatchError(
                f"job {job.job_id} was cancelled before it ran; nothing is "
                "re-launched and no results are coming",
                code=BATCH_JOB_CANCELLED_CODE,
            )
        if reason == "upload_failed":
            raise ServiceError(
                f"job {job.job_id}: the fleet could not verify the uploaded inputs",
                code=UPLOAD_FAILED_CODE,
            )
        if reason == "attempts_exhausted":
            raise BatchError(
                f"job {job.job_id} used up its launch attempts without running",
                code=LAUNCH_LIMIT_EXHAUSTED,
            )
        code = SERVICE_REFUSED_CODE if state == "refused" else LAUNCH_REFUSED_CODE
        if refusal_class == "budget":
            code = BUDGET_EXCEEDED_CODE
        raise ServiceError(
            f"job {job.job_id} was not launched: the request ended {state} "
            f"({reason or refusal_class or 'no reason given'})",
            code=code,
            details={"refusal_class": refusal_class, "end_reason": reason},
        )

    # -- run and collect --------------------------------------------------- #

    def _service_fields(self, job: _Job, document: dict[str, Any]) -> dict[str, Any]:
        attempts = document.get("attempts")
        attempts = attempts if isinstance(attempts, list) else []
        costs = [a.get("cost_usd_micros") for a in attempts if isinstance(a, dict)]
        known = [cost for cost in costs if isinstance(cost, int)]
        budget = document.get("budget")
        shape = document.get("shape")
        return {
            "request_id": job.job_id,
            "repo": self.repo,
            "issue": self.issue,
            "replayed": job.replayed,
            "state": document.get("state"),
            "end_reason": document.get("end_reason"),
            "shape": shape.get("name") if isinstance(shape, dict) else None,
            "max_seconds": job.plan.max_seconds,
            "hold_usd_micros": document.get("hold_usd_micros"),
            "attempts_allowed": document.get("attempts_allowed"),
            "attempts": len(attempts),
            # ``None`` when any attempt's cost is unread: never a partial sum.
            "cost_usd_micros": sum(known)
            if len(known) == len(costs) and costs
            else None,
            "month": budget.get("month") if isinstance(budget, dict) else None,
        }

    def run(self, job: _Job) -> ShardResult:
        """Stage, wait for and collect one submitted job."""
        assert job.spec is not None
        spec = job.spec
        transfers = Transfers(
            self.client, job.job_id, interval_s=self.config.poll_interval_s
        )
        try:
            with _interruptible(job.job_id):
                document, waited_s = self._await_start(job, transfers)
            self._refuse_unstarted(job, document, waited_s)
            runner = _ServiceRunner(transfers, document)
            expected = sim_batch_receipt.submitted_digests(spec)
            try:
                collected = sim_batch._poll_and_collect(
                    config=self.config,
                    job_id=job.job_id,
                    attach_target=job.job_id,
                    corner_points=job.points,
                    keep_artifacts=self.keep_artifacts,
                    artifacts_dir=self.artifacts_dir,
                    request=self.request,
                    measurements_spec=self.measurements_spec,
                    runner=runner,
                    sleep=_sleep,
                    timestamps={
                        "client_submitted_at": job.submitted_at,
                        "client_launched_at": sim_batch._utc_now(),
                        "client_status_terminal_at": None,
                        "client_collected_at": None,
                    },
                    expected_inputs=lambda: expected,
                    client_netlist=self.netlist_path,
                    include_sources=lambda: spec.include_sources,
                    now=sim_batch._utc_now,
                    capacity_wait=CapacityWaitObserved(waited_s, 0, True),
                )
            except BatchError as exc:
                # A failed download of a finished job is re-raised by the
                # collector with `batch`'s own recovery advice; keep ours.
                cause = exc.__cause__
                if isinstance(cause, ServiceError):
                    raise cause from None
                raise
        finally:
            job.staging.cleanup()
        corners, engine_version, environment = attribute_to_job(collected, job.job_id)
        last = runner.last
        if last.get("state") in ("done", "failed", "cancelled"):
            self.open_requests.close(job.asked)
        fields = self._service_fields(job, last)
        return corners, engine_version, {**(environment or {}), "service": fields}
