"""The submitting half of one ``batch-service`` invocation: build each job's
request from one netlist snapshot, record the run, post it, and withdraw what
will not be collected. :mod:`klayout_tools.sim_batch_service_job` stages, waits
for and collects what this half submitted.

A request holds budget until the service says otherwise, so each job ends an
invocation in one of three ways and only the last two let go of its id:
``open`` (it may still hold budget, run, or have results to fetch),
``collected`` (its result is in) or ``released`` (the service refused it
outright, or confirmed that it ended and no result of it is coming). A
collected job's id goes only when every job's result is in **and** the report
made of them has reached the caller: until then this record is all that is
left of a result already paid for.

Under a limit on concurrent jobs a job is submitted when its turn comes, not
before: the service counts its queue time from the submission.
"""

from __future__ import annotations

import json
import re
import tempfile
import threading
from collections.abc import Sequence
from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING, Any

from . import sim_batch
from ._broken_pipe import print_diagnostic
from ._jsonnum import is_int
from .sim_batch_contract import BatchError
from .sim_batch_estimate import format_usd
from .sim_batch_service_admission import Admission
from .sim_batch_service_errors import (
    BACKEND,
    UPLOAD_FAILED_CODE,
    ServiceError,
    service_word,
)
from .sim_batch_service_http import ServiceClient
from .sim_batch_service_outcome import ended, launched, replaceable
from .sim_batch_service_plan import JobPlan, Plan
from .sim_batch_service_record import OpenRequests, RecordedJob
from .sim_batch_service_request import (
    INPUT_LIMIT_CODE,
    create_body,
    execution_request,
    stage_inputs,
)
from .sim_batch_service_transfer import StagedInput
from .sim_errors import SimError
from .sim_remote import _points_to_push
from .sim_report_destination import enable_error_report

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
#: Recorded body keys a changed input may change. Every other one is settled by
#: what the run asks for, so a difference there is a damaged record.
_MAY_CHANGE = ("job", "inputs", "request_digest", "estimate_usd_micros", "wait_seconds")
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
    changed: bool = False
    sent: bool = False
    #: On record, or to be recorded because it is about to be posted.
    due: bool = False
    #: This invocation created the request's admission, so it may take it back.
    acquired: bool = False
    previous_admission: int = 0
    #: This invocation marked the inputs uploaded.
    staged: bool = False
    outcome: str = OPEN
    spec: BatchJobSpec | None = None
    explicit_points: bool = False
    inputs: list[StagedInput] = field(default_factory=list)
    body: dict[str, Any] = field(default_factory=dict)
    admission: Admission | None = None
    submitted_at: str = ""
    staging: Any = None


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
    #: The jobs in the order they are to be run. Results keep ``jobs``' order.
    order: list[_Job] = field(default_factory=list)

    def __post_init__(self) -> None:
        self.request = execution_request(self.request)
        self._saving = threading.Lock()

    @property
    def _limit(self) -> int:
        """How many of the run's jobs may be with the fleet at once."""
        return min(self.plan.max_concurrent or len(self.jobs), len(self.jobs))

    def _build(self, job: _Job) -> None:
        """Build the job's inputs and request body from the run's one netlist
        snapshot, so every job of a run simulates the same circuit."""
        job.job_id = job.job_id or sim_batch.new_job_id()
        explicit = _points_to_push(
            self.request, job.points, job.points if len(self.jobs) > 1 else None
        )
        job.explicit_points = explicit is not None
        job.spec = sim_batch._prepare_batch_job_spec(
            self.request,
            self.netlist_path,
            config=self.config,
            job_id=job.job_id,
            corner_count=len(job.points),
            timeout_s=self.timeout_s,
            keep_artifacts=self.keep_artifacts,
            want_waveforms=self.want_waveforms,
            explicit_points=explicit,
            request_dir=self.request_dir,
            captured_netlist=self.netlist.require_staged(),
        )
        if job.staging is not None:
            job.staging.cleanup()
        job.staging = tempfile.TemporaryDirectory(prefix="klt-batch-service-")
        job.inputs = stage_inputs(job.spec, job.staging.name, self.limits)
        # Preserve the spelling covered by the original request digest.
        repo = job.recorded.get("repo") if job.recorded else self.repo
        if not isinstance(repo, str) or repo.lower() != self.repo.lower():
            raise self.open_requests.not_this_run()
        job.body = create_body(
            job_id=job.job_id,
            repo=repo,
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

    def _post(self, job: _Job) -> Admission:
        known = job.recorded is not None or job.sent
        job.sent = True
        enable_error_report()  # From here on the run has reached the service.
        try:
            _, document = self.client.call(
                "POST", "/v1/requests", job.body, what="submit the request"
            )
        except ServiceError as exc:
            if _holds_nothing(exc, known):
                job.outcome = RELEASED
            raise
        # A lost 201 can be followed by a 200 for the very same new hold.
        admission = Admission(self.client, job.job_id, document)
        job.acquired = (
            admission.number > job.previous_admission
            and document["state"] == "staging"
            and not launched(document)
        )
        return admission

    def _previous(self, job: _Job) -> Admission | None:
        prior = Admission.visible(self.client, job.job_id)
        job.previous_admission = prior.number if prior else 0
        return prior.confirmed() if prior else None

    def _inspect(self, job: _Job) -> None:
        """Count prior admissions without buying one. A missing or expired
        row can hide a hold. Only a replay in an available slot can settle it."""
        # Even a single replay may need rollback if saving the record fails.
        previous = self._previous(job)
        try:
            self.plan.check_replay(job.plan)
        except SimError:
            if previous is None:
                raise
        else:
            if not job.changed and self._limit == len(self.jobs):
                return
        if previous is not None:
            job.admission = previous
            job.submitted_at = sim_batch._utc_now()
            enable_error_report()

    def _replace(self, job: _Job, why: str) -> None:
        """Give ``job`` a new id, once its recorded request is known to hold
        nothing. Until then a second request would hold budget beside it. The
        replacement meets the limits of a first submission, and is refused by
        them before the earlier request is touched."""
        plan = self.plan.fresh(len(job.points))
        admission = job.admission
        assert admission is not None
        state = admission.document.get("state")
        ending = ""
        if state in ("staging", "queued") and not launched(admission.document):
            ending = f" {self.withdraw(job)}."
        if state == "expired":
            raise BatchError(
                f"job {job.job_id}, left open by an earlier run of this request, has "
                f"expired and {why}, but the launch service has not released its "
                "budget yet. Nothing new was submitted. Run the same command again "
                "in a minute",
                code=REQUEST_OPEN_CODE,
            )
        last = admission.document  # As the withdrawal left it.
        if not ended(last) or last.get("state") == "expired":
            raise BatchError(
                f"job {job.job_id}, left open by an earlier run of this request, is "
                f"{service_word(state)} and {why}. Nothing new was submitted.{ending} "
                "Restore the inputs to re-attach to it, or cancel it with `klt sim "
                f"--cancel {job.job_id} --backend {BACKEND}` and run again once it "
                "has ended",
                code=REQUEST_OPEN_CODE,
            )
        job.changed = False
        job.previous_admission = 0
        job.job_id, job.recorded, job.sent, job.outcome = "", None, False, OPEN
        job.admission, job.due, job.acquired, job.plan = None, False, False, plan
        self._build(job)

    def prepare(self) -> None:
        """Check every record before acting on any of them. Keep the exact
        original body even when replay is only needed to settle a hold."""
        for job in self.jobs:
            self._build(job)
            if job.recorded is None:
                continue
            job.due = True
            if any(
                job.recorded.get(key) != value
                for key, value in job.body.items()
                if key not in _MAY_CHANGE
            ):
                raise self.open_requests.not_this_run()
            job.changed = job.body["request_digest"] != job.recorded["request_digest"]
            if job.changed:
                self.plan.fresh(len(job.points))
            job.body = job.recorded
        for job in self.jobs:
            if job.recorded is not None:
                self._inspect(job)
        for job in self.jobs:
            if job.admission is not None:
                self._use_admission(job)

    def _use_admission(self, job: _Job) -> None:
        assert job.admission is not None
        if job.changed:
            self._replace(job, "its inputs have changed since")
        elif replaceable(job.admission.document):
            self._replace(job, "it ended without running")
        else:
            self._announce(job)

    def _save(self, *, delivered: bool = False) -> None:
        """Record the run, or forget it once it was ``delivered``. Jobs still
        waiting for their turn were never posted and are recorded without an
        id."""
        sent = json.dumps(self.request)
        with self._saving:
            self.open_requests.save(
                self.asked,
                [
                    RecordedJob(
                        len(job.points), job.job_id, job.recorded or job.body, sent
                    )
                    if job.due and not delivered and job.outcome != RELEASED
                    else RecordedJob(len(job.points))
                    for job in self.jobs
                ],
            )

    def _save_ending(self, *, delivered: bool) -> None:
        try:
            self._save(delivered=delivered)
        except SimError as exc:
            # The ids on file are still good: a re-run only finds more of them.
            print_diagnostic(f"klt sim: notice: {exc}")

    def finish(self) -> None:
        """Record how the jobs ended. Only released requests lose their ids."""
        for job in self.jobs:
            if job.staging is not None:
                job.staging.cleanup()
            job.due = job.recorded is not None or job.sent
        self._save_ending(delivered=False)

    def settle(self, delivered: bool) -> None:
        """Forget the run if every result is in and its report was
        ``delivered``. Otherwise the ids stay, and a re-run collects."""
        if any(job.outcome != COLLECTED for job in self.jobs):
            return
        if delivered:
            self._save_ending(delivered=True)
            return
        print_diagnostic(
            "klt sim: notice: the results were collected but no report of them was "
            f"delivered, so {', '.join(job.job_id for job in self.jobs)} stay on "
            "record: the same command collects them again and runs nothing. To run "
            "them anew, use another output directory"
        )

    def _reattach(self, job: _Job) -> None:
        """Replay the original body once a slot is available."""
        job.submitted_at = sim_batch._utc_now()
        try:
            job.admission = self._post(job)
        except ServiceError as exc:
            if exc.error != "idempotency_conflict":
                raise
            job.admission = self._previous(job)
            if job.admission is None:
                raise
            self._replace(job, "the service holds a different request under its id")
            return
        self._use_admission(job)

    def _submit(self, jobs: Sequence[_Job]) -> None:
        """Reconcile recorded bodies first, then persist any replacements
        and new jobs before posting them. Each job here has a free slot."""
        for job in jobs:
            if job.recorded is not None:
                self._reattach(job)
        jobs = [job for job in jobs if job.admission is None]
        for job in jobs:
            job.due = True
        self._update_estimate()
        self._save()
        for job in jobs:
            job.submitted_at = sim_batch._utc_now()
            job.admission = self._post(job)
            self._announce(job)

    def _update_estimate(self) -> None:
        """Reconciliation may replace a recorded bound, even in a later slot."""
        with self._saving:
            plans = tuple(job.plan for job in self.jobs)
            if plans != self.plan.jobs:
                self.plan = replace(self.plan, jobs=plans, notices=())
                print_diagnostic("klt sim: revised estimate after replacing jobs")
                for line in self.plan.lines():
                    print_diagnostic(line)

    def _announce(self, job: _Job) -> None:
        assert job.admission is not None
        document = job.admission.document
        held = document["hold_usd_micros"]
        expected = job.body["estimate_usd_micros"]
        if held != expected:
            print_diagnostic(
                f"klt sim: notice: the launch service holds "
                f"{format_usd(held)} for job {job.job_id}, "
                f"not the {format_usd(expected)} computed here; its figure is the "
                "one charged"
            )
        verb = "accepted" if job.recorded is None else "re-attached to"
        print_diagnostic(
            f"klt sim: batch job {job.job_id} {verb} by the launch service "
            f"(state {service_word(document.get('state'))}); run the same command "
            f"again to re-attach, or withdraw it with `klt sim --cancel {job.job_id} "
            f"--backend {BACKEND}`"
        )

    def _may_run(self, job: _Job) -> bool:
        """Whether the fleet may be running, or about to run, a job an earlier
        run posted. In ``staging`` only the service knows if its inputs were
        already marked uploaded, and it says so when asked for upload URLs."""
        if job.admission is None or ended(job.admission.document):
            return False
        if job.admission.document.get("state") != "staging":
            return True
        if self._limit == len(self.jobs):
            return False
        try:
            job.admission.post("uploads", what="ask for upload URLs")
        except ServiceError as exc:
            if exc.error == "uploads_closed":
                return True
            raise
        return False

    def _line_up(self) -> list[_Job]:
        """Put the jobs in running order and return those to submit now. What
        the fleet may already be running takes up the limit first. A job that
        has to wait is not left admitted meanwhile, because its queue deadline
        would pass before its turn."""
        running = [job for job in self.jobs if self._may_run(job)]
        over = [
            job
            for job in self.jobs
            if job.admission is not None and ended(job.admission.document)
        ]
        unstarted = [job for job in self.jobs if job not in running + over]
        unstarted.sort(key=lambda job: job.admission is None)
        free = max(0, self._limit - len(running))
        now, later = unstarted[:free], unstarted[free:]
        for job in later:
            if job.admission is not None:
                self._replace(job, "it has to wait for the run's other jobs")
        self.order = [*running, *now, *over, *later]
        return [job for job in now if job.admission is None]

    def submit_all(self) -> None:
        """Settle what an earlier run left open, then submit every job that
        may start now, before any is staged: a refusal -- a spent budget above
        all -- stops the run with nothing launched. What this invocation was
        granted is then withdrawn; requests an earlier run holds are left."""
        try:
            self._submit(self._line_up())
        except BaseException:
            for job in self.jobs:
                if job.acquired and job.admission is not None:
                    ending = self.withdraw(job)
                    print_diagnostic(f"klt sim: notice: job {job.job_id}: {ending}")
            raise

    def withdraw(self, job: _Job) -> str:
        """Cancel a request that will not be collected and say what is known
        of it. Only a request read back as ended, unrun, is released."""
        assert job.admission is not None
        enable_error_report()
        job.acquired = False  # Asked for once, however it is answered.
        unrun, message = job.admission.withdraw()
        if unrun:
            job.outcome = RELEASED
        return message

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
