"""One ``batch-service`` invocation's submitted jobs: stage each one's inputs,
wait out the queue, then hand the running job to the collector ``batch`` uses.
:mod:`klayout_tools.sim_batch_service_submit` builds and posts them; see
:mod:`klayout_tools.sim_batch_service` for the flow these steps belong to.
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Any

from . import sim_batch, sim_batch_receipt
from ._jsonnum import is_int
from .sim_batch_capacity import CapacityWaitObserved
from .sim_batch_contract import (
    BATCH_CONCURRENCY_CAP_CODE,
    BATCH_JOB_CANCELLED_CODE,
    BATCH_NO_CAPACITY_CODE,
    BatchError,
)
from .sim_batch_corner_jobs import attribute_to_job
from .sim_batch_interrupt import interruptible_wait
from .sim_batch_service_errors import (
    BACKEND,
    BUDGET_EXCEEDED_CODE,
    SERVICE_REFUSED_CODE,
    UPLOAD_FAILED_CODE,
    ServiceError,
    service_word,
)
from .sim_batch_service_runner import (
    _REQUEST_TERMINAL,
    _ServiceRunner,
)
from .sim_batch_service_submit import (
    COLLECTED,
    RELEASED,
    _Job,
    _job_ran,
    _Submission,
)
from .sim_batch_service_transfer import REASK_EVERY, Transfers
from .sim_batch_transport import LAUNCH_LIMIT_EXHAUSTED
from .sim_remote import ShardResult

STAGING_EXPIRED_CODE = "batch_service_staging_expired"
LAUNCH_REFUSED_CODE = "batch_service_launch_refused"

#: The service expires a request left in ``staging`` after this long; the
#: client stops waiting a little later, so the service's own verdict wins.
_STAGING_LIMIT_S = 1800.0 + 120.0


def _sleep(seconds: float) -> None:
    time.sleep(seconds)  # looked up per call, so a test can replace it


def _queue_timeout(
    job_id: str, document: dict[str, Any], waited_s: float, ending: str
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
        f"(queued {waited_s:.0f}s): {why}. {ending}. Wait longer with "
        "--wait-for-capacity or submit again later",
        code=code,
    )


@dataclass
class _Run(_Submission):
    """One ``batch-service`` invocation."""

    # -- stage and queue --------------------------------------------------- #

    def _await_start(
        self, job: _Job, transfers: Transfers
    ) -> tuple[dict[str, Any], float]:
        """Upload the inputs, then wait until the request leaves the queue.
        Returns the request and the seconds it spent queued."""
        assert job.admission is not None
        document = job.admission.document
        uploaded = False
        began = time.monotonic()
        queued_at: float | None = None
        # An earlier run's URLs may be gone, so its jobs ask for new ones first.
        polls = 0 if job.recorded is not None else 1
        while True:
            state = document.get("state")
            now = time.monotonic()
            if state == "staging":
                if not uploaded:
                    document, uploaded = self._stage(
                        job, transfers, document, ask=polls % REASK_EVERY == 0
                    )
                    if uploaded:
                        continue
                if now - began > _STAGING_LIMIT_S:
                    raise ServiceError(
                        f"job {job.job_id} was still being staged after "
                        f"{_STAGING_LIMIT_S:g}s. {self.withdraw(job)}",
                        code=STAGING_EXPIRED_CODE,
                    )
            elif state == "queued":
                queued_at = now if queued_at is None else queued_at
                if now - queued_at > self.plan.queue_budget_s:
                    raise _queue_timeout(
                        job.job_id, document, now - queued_at, self.withdraw(job)
                    )
            else:
                return document, 0.0 if queued_at is None else now - queued_at
            _sleep(self.config.poll_interval_s)
            document = transfers.read()
            polls += 1

    def _stage(
        self, job: _Job, transfers: Transfers, document: dict[str, Any], *, ask: bool
    ) -> tuple[dict[str, Any], bool]:
        """Upload the inputs if ``document`` offers URLs, asking for some first
        when ``ask``. Returns the request and whether its inputs are marked
        uploaded -- which an earlier run may have done already."""
        try:
            if ask and not document.get("uploads"):
                document = transfers.ask_uploads()
            if not document.get("uploads"):
                return document, False
            transfers.upload_inputs(job.inputs, document)
            return transfers.ready(job.inputs), True
        except ServiceError as exc:
            if exc.error == "uploads_closed":
                return document, True
            if exc.error == "admission_changed":
                raise  # The new admission is not ours to withdraw.
            raise self._abandon(job, exc) from None

    def _refuse_unstarted(
        self, job: _Job, document: dict[str, Any], waited_s: float
    ) -> None:
        """Raise for a request that ended without its job ever running."""
        state = document.get("state")
        if state not in _REQUEST_TERMINAL or _job_ran(document):
            return
        reason = service_word(document.get("end_reason"))
        refusal = document.get("last_refusal")
        refusal_class = (
            service_word(refusal.get("class")) if isinstance(refusal, dict) else None
        )
        if state == "expired":
            # Kept open: the service evaluates a replay of an expired request anew.
            if waited_s > 0 or refusal_class is not None:
                raise _queue_timeout(
                    job.job_id, document, waited_s, "The service ended it unlaunched"
                )
            raise ServiceError(
                f"job {job.job_id} expired before its inputs were staged",
                code=STAGING_EXPIRED_CODE,
            )
        job.outcome = RELEASED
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
        known = [cost for cost in costs if is_int(cost)]
        budget = document.get("budget")
        shape = document.get("shape")
        return {
            "request_id": job.job_id,
            "repo": self.repo,
            "issue": self.issue,
            "replayed": job.recorded is not None,
            "state": service_word(document.get("state")),
            "end_reason": service_word(document.get("end_reason")),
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
        if (self.plan.max_concurrent or len(self.jobs)) < len(self.jobs):
            # This job waited for others, perhaps past its staging limit. The
            # same body again renews an expired request and is a read otherwise.
            job.admission = self._post(job)
        assert job.admission is not None
        runner: _ServiceRunner | None = None
        transfers = Transfers(job.admission, interval_s=self.config.poll_interval_s)
        interrupt_message = (
            f"while waiting on job {job.job_id}. The request is left with the launch "
            "service. Run the same command again to re-attach to it, or withdraw "
            f"it with `klt sim --cancel {job.job_id} --backend {BACKEND}`"
        )
        try:
            with interruptible_wait(job.job_id, interrupt_message):
                document, waited_s = self._await_start(job, transfers)
            self._refuse_unstarted(job, document, waited_s)
            runner = _ServiceRunner(transfers, document, len(job.points))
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
                    interrupt_message=interrupt_message,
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
            if runner is not None:
                runner.close()
        corners, engine_version, environment = attribute_to_job(collected, job.job_id)
        last = runner.last
        if last.get("state") in _REQUEST_TERMINAL:
            job.outcome = COLLECTED
        fields = self._service_fields(job, last)
        return corners, engine_version, {**(environment or {}), "service": fields}
