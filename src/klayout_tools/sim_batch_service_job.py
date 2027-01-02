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
    BAD_RESPONSE_CODE,
    BUDGET_EXCEEDED_CODE,
    ISSUE_NOT_FOUND_CODE,
    NO_LIVE_DISPATCH_CODE,
    SERVICE_REFUSED_CODE,
    UPLOAD_FAILED_CODE,
    ServiceError,
    service_month,
    service_word,
)
from .sim_batch_service_outcome import (
    attempts,
    ended,
    ended_unrun,
    launched,
    past_deadline,
)
from .sim_batch_service_runner import _ServiceRunner
from .sim_batch_service_submit import (
    COLLECTED,
    OPEN,
    RELEASED,
    _Job,
    _Submission,
)
from .sim_batch_service_transfer import REASK_EVERY, Transfers
from .sim_batch_transport import LAUNCH_LIMIT_EXHAUSTED
from .sim_remote import ShardResult

STAGING_EXPIRED_CODE = "batch_service_staging_expired"
LAUNCH_REFUSED_CODE = "batch_service_launch_refused"
LAUNCH_UNCONFIRMED_CODE = "batch_service_launch_unconfirmed"
#: Refusals that hold for every job of a run, not only the one that met them:
#: the repo's budget is spent, or the run may not be charged to it.
_RUN_ENDING_CODES = (
    BUDGET_EXCEEDED_CODE,
    NO_LIVE_DISPATCH_CODE,
    ISSUE_NOT_FOUND_CODE,
)

#: The service expires a request left in ``staging`` after this long; the
#: client stops waiting a little later, so the service's own verdict wins.
_STAGING_LIMIT_S = 1800.0 + 120.0


def _sleep(seconds: float) -> None:
    time.sleep(seconds)  # looked up per call, so a test can replace it


def _left_open(job_id: str) -> str:
    """What is said of a request given up on that the fleet may be starting."""
    return (
        "It was not cancelled, because the fleet may be launching it now, so it may "
        "still run and hold budget. The launch service ends it at its queue "
        "deadline if it is never launched. Run the same command again to re-attach "
        f"to it, or withdraw it with `klt sim --cancel {job_id} --backend {BACKEND}`"
    )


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
        f"(queued {waited_s:.0f}s): {why}. {ending}",
        code=code,
    )


@dataclass
class _Spent:
    """Where a request's time before its launch went: queued in all, and in
    the launch attempt it is in now."""

    since: float
    state: Any = None
    queued_s: float = 0.0
    launching_s: float = 0.0

    def note(self, state: Any, now: float) -> None:
        """Book the time since the last read to the state that read found."""
        elapsed = now - self.since
        self.queued_s += elapsed if self.state == "queued" else 0.0
        self.launching_s += elapsed if self.state == "active" else -self.launching_s
        self.since, self.state = now, state


@dataclass
class _Run(_Submission):
    """One ``batch-service`` invocation."""

    monte_carlo_stats: dict[str, Any] | None = None
    #: A refusal that ends the whole run, raised once its jobs have stopped.
    refused: BatchError | None = None
    #: Why no further job of the run may start.
    halted: str | None = None

    # -- stage and queue --------------------------------------------------- #

    def _await_start(
        self, job: _Job, transfers: Transfers
    ) -> tuple[dict[str, Any], float]:
        """Upload the inputs, then wait until an instance was started for the
        job or the request is over. Returns the request and the seconds it
        spent queued.

        ``active`` alone is neither: the service can grant an attempt and take
        it back, so the request may return to the queue and expire there. Only
        queued time counts against the capacity wait, and only until the first
        instance: after that the service holds the job's retry, whatever the
        wait was, and it is the collector's to follow."""
        assert job.admission is not None
        document = job.admission.document
        uploaded = False
        began = time.monotonic()
        spent = _Spent(began)
        # An earlier run's URLs may be gone, so its jobs ask for new ones first.
        polls = 0 if job.recorded is not None else 1
        while True:
            state = document.get("state")
            now = time.monotonic()
            spent.note(state, now)
            if launched(document) or ended(document):
                return document, spent.queued_s
            if state == "staging":
                if not uploaded:
                    document, uploaded = self._stage(
                        job, transfers, document, ask=polls % REASK_EVERY == 0
                    )
                    if uploaded:
                        job.staged = True
                        continue
                if now - began > _STAGING_LIMIT_S:
                    # Once marked ready it can be launched at any moment.
                    ending = _left_open(job.job_id) if uploaded else self.withdraw(job)
                    raise ServiceError(
                        f"job {job.job_id} was still being staged after "
                        f"{_STAGING_LIMIT_S:g}s. {ending}",
                        code=STAGING_EXPIRED_CODE,
                    )
            elif state == "queued":
                if spent.queued_s > self.plan.queue_budget_s:
                    # A cancel cannot be made to depend on the job still being
                    # queued, so one sent now could stop a job just launched.
                    raise _queue_timeout(
                        job.job_id, document, spent.queued_s, _left_open(job.job_id)
                    )
            elif spent.launching_s > self.config.poll_timeout_s:
                raise BatchError(
                    f"job {job.job_id}: the launch service did not say within "
                    f"{spent.launching_s:.0f}s whether its instance was started. The "
                    "request is left open: run the same command again to re-attach",
                    code=LAUNCH_UNCONFIRMED_CODE,
                )
            self._pause(self.config.poll_interval_s)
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
            self.plan.check_replay(job.plan)
            transfers.upload_inputs(job.inputs, document)
        except ServiceError as exc:
            if exc.error == "uploads_closed":
                return document, True
            if exc.error == "admission_changed" or exc.code == BAD_RESPONSE_CODE:
                raise
            raise self._abandon(job, exc) from None
        try:
            return transfers.ready(job.inputs), True
        except ServiceError as exc:
            if exc.error == "admission_changed" or exc.code == BAD_RESPONSE_CODE:
                raise
            if not exc.unsettled and exc.status is not None and 400 <= exc.status < 500:
                raise self._abandon(job, exc) from None
            # The acknowledgement may be lost after the fleet started work.
            # Read under the same admission fence. Even staging is ambiguous:
            # the launcher could still be verifying inputs after accepting ready.
            current = transfers.read()
            if current["state"] == "staging":
                raise ServiceError(
                    f"{exc.detail}. Job {job.job_id} may still run and hold budget. "
                    "Run the same command again to re-attach",
                    code=exc.code or UPLOAD_FAILED_CODE,
                    details=exc.details,
                ) from None
            return current, True

    def _refuse_unstarted(
        self, job: _Job, document: dict[str, Any], waited_s: float
    ) -> None:
        """Raise for a request that ended without its job ever running."""
        state = document.get("state")
        if not ended_unrun(document):
            return
        reason = service_word(document.get("end_reason"))
        refusal = document.get("last_refusal")
        refusal_class = (
            service_word(refusal.get("class")) if isinstance(refusal, dict) else None
        )
        if state == "expired":
            # Kept open: the service evaluates a replay of an expired request anew.
            queued = waited_s > 0 or refusal_class is not None or attempts(document)
            if queued or (job.staged and past_deadline(document)):
                raise _queue_timeout(
                    job.job_id,
                    document,
                    waited_s,
                    "The service ended it unlaunched. Submit again later",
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
        tried = attempts(document)
        costs = [attempt.get("cost_usd_micros") for attempt in tried]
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
            "shape": service_word(shape.get("name"))
            if isinstance(shape, dict)
            else None,
            "max_seconds": job.plan.max_seconds,
            "hold_usd_micros": document["hold_usd_micros"],
            "attempts_allowed": document["attempts_allowed"],
            "attempts": len(tried),
            # ``None`` when any attempt's cost is unread: never a partial sum.
            "cost_usd_micros": sum(known)
            if len(known) == len(costs) and costs
            else None,
            "month": service_month(budget.get("month"))
            if isinstance(budget, dict)
            else None,
        }

    def run(self, job: _Job) -> ShardResult:
        """Run one submitted job, unless an earlier one left no room for it.

        The concurrency limit counts what the fleet runs, not what this client
        still watches. A job given up on while its request is not over keeps
        its place, so nothing more is started; the rest keep their ids."""
        if self.halted is not None:
            # One an earlier run posted may be running: only its result is missing.
            missed = "started" if job.admission is None else "collected"
            raise BatchError(f"job {job.job_id} was not {missed}: {self.halted}")
        try:
            return self._run(job)
        except BatchError as exc:
            if exc.code in _RUN_ENDING_CODES and self.refused is None:
                self.refused = exc
                self.halted = (
                    f"the launch service refused job {job.job_id} ({exc.code})"
                )
            raise
        finally:
            unresolved = job.admission is None or not ended(job.admission.document)
            if self._limit < len(self.jobs) and job.outcome == OPEN and unresolved:
                self.halted = self.halted or (
                    f"job {job.job_id} may still be running and counts against "
                    "the limit on concurrent jobs. Run the same command again to "
                    "continue"
                )

    def _pause(self, seconds: float) -> None:
        self.client.stop.sleep(seconds, _sleep)

    def _run(self, job: _Job) -> ShardResult:
        """Stage, wait for and collect one submitted job."""
        self.client.stop.check()
        if job.admission is None:
            self._submit([job])  # It waited for others; its turn starts here.
        assert job.spec is not None
        spec = job.spec
        assert job.admission is not None
        runner: _ServiceRunner | None = None
        transfers = Transfers(
            job.admission,
            interval_s=self.config.poll_interval_s,
            stop=self.client.stop,
        )
        interrupt_message = (
            f"while waiting on job {job.job_id}. The request is left with the launch "
            "service. Run the same command again to re-attach to it, or withdraw "
            f"it with `klt sim --cancel {job.job_id} --backend {BACKEND}`"
        )
        try:
            with interruptible_wait(job.job_id, interrupt_message):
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
                    require_exact_units=True,
                    keep_artifacts=self.keep_artifacts,
                    artifacts_dir=self.artifacts_dir,
                    request=self.request,
                    measurements_spec=self.measurements_spec,
                    runner=runner,
                    interrupt_message=interrupt_message,
                    sleep=self._pause,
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
                if runner.last.get("state") == "cancelled":
                    job.outcome = RELEASED  # Reported now; nothing is left to fetch.
                raise
            if runner.unread is not None:
                # The collector explains a failed job without its outputs. They
                # may hold the result, so the job stays open until they are read.
                raise runner.unread
        finally:
            job.staging.cleanup()
            if runner is not None:
                runner.close()
        corners, engine_version, environment = attribute_to_job(collected, job.job_id)
        runner.check_result(
            corners,
            job.points,
            self.measurements_spec,
            capture_only=(self.request.get("options") or {}).get("capture_only", False),
            # Explicit points replace the population axes in the worker request.
            stats=None if job.explicit_points else self.monte_carlo_stats,
        )
        last = runner.last
        if ended(last) and not runner.invalid_report:
            job.outcome = COLLECTED
        fields = self._service_fields(job, last)
        return corners, engine_version, {**(environment or {}), "service": fields}
