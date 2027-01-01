"""The submitting half of one ``batch-service`` invocation: build each job's
request from one netlist snapshot, record the run, post it, and withdraw what
will not be collected. :mod:`klayout_tools.sim_batch_service_job` stages, waits
for and collects what this half submitted.

A request holds budget until the service says otherwise, so each job ends an
invocation in one of three ways and only the last two let go of its id:
``open`` (it may still hold budget, run, or have results to fetch),
``collected`` (its result is in) or ``released`` (the service refused it
outright, or confirmed that it ended without running).
"""

from __future__ import annotations

import json
import re
import tempfile
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from . import sim_batch
from ._broken_pipe import print_diagnostic
from ._jsonnum import is_int
from .sim_batch_contract import BatchError
from .sim_batch_estimate import format_usd
from .sim_batch_service_errors import (
    BACKEND,
    BAD_RESPONSE_CODE,
    UPLOAD_FAILED_CODE,
    ServiceError,
    service_word,
)
from .sim_batch_service_http import ServiceClient
from .sim_batch_service_plan import JobPlan, Plan
from .sim_batch_service_record import OpenRequests, RecordedJob
from .sim_batch_service_request import INPUT_LIMIT_CODE, create_body, stage_inputs
from .sim_batch_service_runner import _REQUEST_TERMINAL
from .sim_batch_service_transfer import StagedInput
from .sim_errors import SimError
from .sim_remote import _points_to_push

if TYPE_CHECKING:
    from .sim_batch_contract_spec import BatchJobSpec
    from .sim_batch_netlist import BatchNetlist
    from .sim_corner_point import CornerPoint

#: An earlier run's request for different inputs is not known to be over.
REQUEST_OPEN_CODE = "batch_service_request_open"

#: How a job leaves an invocation (see the module docstring).
OPEN, COLLECTED, RELEASED = "open", "collected", "released"
#: Refusals the service makes before it would store or hold anything, beside
#: every 4xx answer but a conflict.
_POOL_REFUSALS = ("pool_disabled", "pool_draining")
_JOB_ID_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,95}")
#: ``BatchConfig`` transport fields no service run reads. The binary names no
#: program: a fleet command that escaped the seam could not be spawned.
_NO_STORE = "batch-service"
_NO_BINARY = "klt-batch-service-has-no-aws-cli"


@dataclass(eq=False)
class _Job:
    """One job of a run, from its plan to the request the service stored.
    ``recorded`` is the body an earlier run posted for it, if one did."""

    points: list[CornerPoint]
    plan: JobPlan
    recorded: dict[str, Any] | None = None
    job_id: str = ""
    sent: bool = False
    outcome: str = OPEN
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


def _ended_unrun(document: dict[str, Any]) -> bool:
    return document.get("state") in _REQUEST_TERMINAL and not _job_ran(document)


def _holds_nothing(refused: ServiceError, known: bool) -> bool:
    """Whether a refused submit proves the service holds no budget for the
    job. A budget refusal does. Any other refusal does only when nothing the
    client sent before it can have been stored: the service answers most of
    them without looking the id up."""
    if refused.error == "budget_exceeded":
        return True
    if known or refused.unsettled or refused.error == "idempotency_conflict":
        return False
    return 400 <= (refused.status or 0) < 500 or refused.error in _POOL_REFUSALS


def record_cancel(client: ServiceClient, job_id: str) -> None:
    """``DELETE /v1/requests/{id}``, requiring the service's acknowledgement
    that it recorded the cancel of this very job."""
    route = f"/v1/requests/{job_id}"
    answer = client.call("DELETE", route, what="cancel the request")[1]
    if answer.get("id") != job_id or answer.get("cancel") != "recorded":
        raise ServiceError(
            f"the launch service did not confirm that it recorded the cancel of "
            f"job {job_id}; the job may still run and hold budget",
            code=BAD_RESPONSE_CODE,
        )


def _withdrawal(job: _Job, recorded: bool) -> str:
    """What is known of a withdrawn request, for the message that reports it."""
    if job.outcome == RELEASED:
        return "It was withdrawn and holds no budget"
    known = (
        "Its cancel is recorded, but the service has not confirmed that it ended"
        if recorded
        else "It could not be withdrawn"
    )
    return (
        f"{known}, so it may still run and hold budget: run the same command "
        f"again to re-attach to it, or withdraw it with `klt sim --cancel "
        f"{job.job_id} --backend {BACKEND}`"
    )


@dataclass
class _Submission:
    """One ``batch-service`` invocation, up to its jobs being accepted."""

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
    netlist: BatchNetlist
    asked: str
    open_requests: OpenRequests
    jobs: list[_Job] = field(default_factory=list)
    saved: bool = False

    def _build(self, job: _Job) -> None:
        """Build the job's inputs and request body from the run's one netlist
        snapshot, so every job of a run simulates the same circuit."""
        job.job_id = job.job_id or sim_batch.new_job_id()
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
                self.request, job.points, job.points if len(self.jobs) > 1 else None
            ),
            request_dir=self.request_dir,
            captured_netlist=self.netlist.require_staged(),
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
        ceiling = self.limits.get("max_body_bytes")
        size = len(json.dumps(job.body).encode("utf-8"))
        if is_int(ceiling) and size > ceiling:
            raise SimError(
                f"backend 'batch-service': the request is {size} bytes, over the "
                f"launch service's limit of {ceiling}",
                code=INPUT_LIMIT_CODE,
            )

    def _post(self, job: _Job) -> dict[str, Any]:
        known = job.recorded is not None or job.sent
        job.sent = True
        try:
            document = self.client.call(
                "POST", "/v1/requests", job.body, what="submit the request"
            )[1]
        except ServiceError as exc:
            if _holds_nothing(exc, known):
                job.outcome = RELEASED
            raise
        if document.get("id") != job.job_id:
            raise ServiceError(
                "the launch service answered for a different request",
                code=BAD_RESPONSE_CODE,
            )
        return document

    def _read(self, job: _Job) -> dict[str, Any]:
        return self.client.call(
            "GET", f"/v1/requests/{job.job_id}", what="read the request"
        )[1]

    def _replace(self, job: _Job, why: str) -> None:
        """Give ``job`` a new id, once its recorded request is known to be
        over. Until then a second request would hold budget beside it."""
        try:
            document = self._read(job)
        except ServiceError as exc:
            if exc.error != "not_found":
                raise
            # Never seen stored, but budget may be held for it: posting the
            # same body again is how the service settles which.
            job.body = job.recorded or job.body
            document = {"state": "refused"}
            try:
                document = self._post(job)
            except ServiceError:
                if job.outcome != RELEASED:
                    raise
        state = document.get("state")
        ending = ""
        if state in ("staging", "queued"):
            ending = f" {self.withdraw(job)}."
        if state not in _REQUEST_TERMINAL and job.outcome != RELEASED:
            raise BatchError(
                f"job {job.job_id}, left open by an earlier run of this request, is "
                f"{service_word(state)} and {why}. Nothing new was submitted.{ending} "
                "Restore the inputs to re-attach to it, or cancel it with `klt sim "
                f"--cancel {job.job_id} --backend {BACKEND}` and run again once it "
                "has ended",
                code=REQUEST_OPEN_CODE,
            )
        job.job_id, job.recorded, job.sent, job.outcome = "", None, False, OPEN
        self._build(job)

    def prepare(self) -> None:
        """Build every job and record the run, before anything is posted. A
        recorded job sends the body it sent before, estimate and wait
        included: the service compares all of it."""
        for job in self.jobs:
            self._build(job)
            if job.recorded is None:
                continue
            if job.body["request_digest"] == job.recorded.get("request_digest"):
                job.body = job.recorded
            else:
                self._replace(job, "its inputs have changed since")
        self._save()

    def _save(self) -> None:
        held = [job for job in self.jobs if job.outcome != COLLECTED]
        self.open_requests.save(
            self.asked,
            [
                RecordedJob(len(job.points))
                if job.outcome == RELEASED or not held
                else RecordedJob(len(job.points), job.job_id, job.body)
                for job in self.jobs
            ],
        )
        self.saved = True

    def finish(self) -> None:
        """Record how the jobs ended: the run is forgotten once every result
        is in, and until then only released requests lose their ids."""
        for job in self.jobs:
            if job.staging is not None:
                job.staging.cleanup()
        if not self.saved:
            return
        try:
            self._save()
        except SimError as exc:
            # The ids on file are still good: a re-run only finds more of them.
            print_diagnostic(f"klt sim: notice: {exc}")

    def _submit(self, job: _Job) -> None:
        job.submitted_at = sim_batch._utc_now()
        replaced = ""
        try:
            job.document = self._post(job)
            if job.recorded is not None and _ended_unrun(job.document):
                if job.document.get("state") != "expired":
                    replaced = "it ended without running"
        except ServiceError as exc:
            if job.recorded is None or exc.error != "idempotency_conflict":
                raise
            replaced = "the service holds a different request under its id"
        if replaced:
            self._replace(job, replaced)
            self._save()
            job.document = self._post(job)
        held, expected = (
            job.document.get("hold_usd_micros"),
            job.body["estimate_usd_micros"],
        )
        if held != expected:
            print_diagnostic(
                f"klt sim: notice: the launch service holds "
                f"{format_usd(held if is_int(held) else None)} for job {job.job_id}, "
                f"not the {format_usd(expected)} computed here; its figure is the "
                "one charged"
            )
        verb = "accepted" if job.recorded is None else "re-attached to"
        print_diagnostic(
            f"klt sim: batch job {job.job_id} {verb} by the launch service "
            f"(state {service_word(job.document.get('state'))}); run the same command "
            f"again to re-attach, or withdraw it with `klt sim --cancel {job.job_id} "
            f"--backend {BACKEND}`"
        )

    def submit_all(self) -> None:
        """Submit every job before any is staged, so a refusal -- a spent
        budget above all -- stops the run with nothing launched. Jobs this
        invocation submitted are then withdrawn; an earlier run's are left."""
        posted: list[_Job] = []
        try:
            for job in self.jobs:
                self._submit(job)
                posted.append(job)
        except BaseException:
            for job in self.jobs:
                if job.recorded is not None:
                    continue
                if not job.sent:
                    job.outcome = RELEASED
                elif job in posted:
                    ending = self.withdraw(job)
                    print_diagnostic(f"klt sim: notice: job {job.job_id}: {ending}")
            raise

    def withdraw(self, job: _Job) -> str:
        """Cancel a request that will not be collected and say what is known
        of it. Only a request read back as ended, unrun, is released."""
        try:
            record_cancel(self.client, job.job_id)
        except BatchError:
            return _withdrawal(job, recorded=False)
        try:
            document = self._read(job)
        except BatchError:
            return _withdrawal(job, recorded=True)
        if document.get("id") == job.job_id and _ended_unrun(document):
            job.outcome = RELEASED
        return _withdrawal(job, recorded=True)

    def _abandon(self, job: _Job, failure: ServiceError) -> ServiceError:
        """``failure``, after withdrawing the job it stopped and saying how
        that went."""
        return ServiceError(
            f"{failure.detail}. {self.withdraw(job)}",
            code=failure.code or UPLOAD_FAILED_CODE,
            status=failure.status,
            error=failure.error,
            details=failure.details,
        )
