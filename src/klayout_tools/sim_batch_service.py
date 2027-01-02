"""``klt sim``'s ``batch-service`` backend: the batch fleet through its launch
service, with no AWS credential on the submitting host.

``batch`` (:mod:`klayout_tools.sim_batch`) writes a job to S3 and runs the
fleet's launch script itself, so the submitter holds a credential that can
launch instances. This backend runs the same job on the same fleet and holds
none. It asks a launch service, which decides whether the request may run,
charges it to the requesting repo's monthly compute budget and has the
fleet's own launcher do the launching:

1. read   ``GET /v1/config`` (shapes, rates, limits);
2. plan   the jobs and print what each can cost (``--estimate-only`` stops here);
3. submit ``POST /v1/requests`` naming the repo and the issue the run is for;
4. stage  every input to the presigned URL the service relays, then
   ``POST /v1/requests/{id}/ready``;
5. wait   while the request queues for fleet headroom, then while it runs;
6. collect through presigned URLs from ``POST /v1/requests/{id}/outputs``.

The job is the one ``batch`` builds (:func:`sim_batch._prepare_batch_job_spec`)
and its result is read the way ``batch`` reads it
(:func:`sim_batch._poll_and_collect`): step 5's second half and step 6 run
behind the command-runner seam that function already takes, with
:class:`_ServiceRunner` answering its two fleet reads from the service. The
subprocess runner is never called, so neither is the ``aws`` CLI nor the
launch script.

Refusals are terminal and say why: a spent budget is
``batch_budget_exceeded``, a failed repo binding names the check that failed.
A queue wait that runs out keeps ``batch``'s ``batch_no_capacity`` /
``batch_concurrency_cap`` codes. Settings are ``$KLT_BATCH_SERVICE_URL`` and
``$KLT_BATCH_SERVICE_KEY_FILE`` (:mod:`klayout_tools.sim_batch_service_http`).

Not served yet, and refused by name: deck-list and command-list requests,
``--resume``, ``--attach``, ``--submit-only`` and ``--reuse-matching``.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from . import sim_batch
from ._broken_pipe import print_diagnostic
from .sim_batch_contract import (
    BatchError,
)
from .sim_batch_contract_jobspec import _default_batch_poll_timeout_s
from .sim_batch_interrupt import interruptible_wait
from .sim_batch_job_timeout import resolve_poll_interval_s, resolve_poll_timeout_s
from .sim_batch_knobs import _resolve_interrupted_grace_s, _resolve_runner_version_check
from .sim_batch_models import _validate_batch_models_lib, _validate_batch_pdk_root
from .sim_batch_netlist import BatchNetlist, job_netlist
from .sim_batch_service_admission import Admission
from .sim_batch_service_errors import (
    BACKEND,
)
from .sim_batch_service_http import ServiceClient, load_settings
from .sim_batch_service_job import _Run
from .sim_batch_service_plan import Plan, plan_request
from .sim_batch_service_record import OpenRequests
from .sim_batch_service_request import (
    asked_key,
    current_options,
    execution_request,
    ordered_points,
    resolve_issue,
    resolve_repo,
)
from .sim_batch_service_submit import (
    _JOB_ID_RE,
    _NO_BINARY,
    _NO_STORE,
    _Job,
)
from .sim_errors import SimError
from .sim_remote import ShardResult, _run_sharded
from .sim_report_destination import on_delivery

if TYPE_CHECKING:
    from .sim_corner_point import CornerPoint


_SPLIT_INTERRUPTED = (
    "while waiting on the run's jobs. Nothing more is submitted, and the requests "
    "already made are left with the launch service and on record. Run the same "
    "command again to re-attach to them, or withdraw one with `klt sim --cancel "
    f"JOB_ID --backend {BACKEND}`"
)


def as_sim_error(exc: BatchError) -> SimError:
    return SimError(
        f"batch-service backend failed: {exc}",
        code=exc.code,
        details=getattr(exc, "details", None),
    )


def _open_client() -> ServiceClient:
    return ServiceClient(load_settings())


def read_config(client: ServiceClient) -> dict[str, Any]:
    return client.call("GET", "/v1/config", what="read its configuration")[1]


def _refuse_locally(request: dict[str, Any], hosts: int, units: int) -> None:
    """Every refusal that needs neither the network nor the charge, so that an
    estimate is refused for what the run itself would be."""
    sim_batch._validate_batch_request_knobs(request.get("batch") or {})
    sim_batch._validate_batch_pdk(request, True)
    _validate_batch_models_lib(request)
    _validate_batch_pdk_root(request)
    sim_batch.refuse_hosts_over_units(hosts, units)


def with_estimate(
    report: dict[str, Any], request: dict[str, Any], timeout_s: float, hosts: int
) -> dict[str, Any]:
    """Add the hold to a dry-run ``report`` under ``--estimate-only``: one
    read of the service's configuration, nothing submitted. Any other dry
    run is returned as it is and reads nothing."""
    if not current_options().estimate_only:
        return report
    if report.get("backend") != BACKEND:
        raise SimError(
            "--estimate-only requires backend 'batch-service' "
            f"(got '{report.get('backend')}')"
        )
    _refuse_locally(request, hosts, report["unit_count"])
    try:
        config = read_config(_open_client())
    except BatchError as exc:
        raise as_sim_error(exc) from exc
    plan = plan_request(
        request, config, units=report["unit_count"], timeout_s=timeout_s, hosts=hosts
    )
    for line in plan.lines():
        print_diagnostic(line)
    return {**report, "batch_service": {"estimate": plan.as_report()}}


def cancel_request(job_id: str) -> dict[str, Any]:
    """Read the current admission and request its cancellation. The service
    acknowledges the request. Only the fleet's launcher can stop the job."""
    if not _JOB_ID_RE.fullmatch(job_id):
        raise SimError(f"{job_id!r} is not a batch job id")
    try:
        Admission.current(_open_client(), job_id).cancel()
    except BatchError as exc:
        raise as_sim_error(exc) from exc
    return {"job_id": job_id, "backend": BACKEND, "cancel": "recorded"}


def _service_config(
    request: dict[str, Any], plan: Plan, *, units: int, timeout_s: float
) -> sim_batch.BatchConfig:
    """A :class:`~klayout_tools.sim_batch.BatchConfig` for the shared job
    builder and collector: the request's polling and job knobs, and no store,
    profile or launch script."""
    batch_spec = request.get("batch") or {}
    largest = max(job.units for job in plan.jobs)
    default_poll_s = _default_batch_poll_timeout_s(
        largest, timeout_s, job_timeout_s=plan.job_timeout_s
    )
    return sim_batch.BatchConfig(
        provision_script="",
        bucket=_NO_STORE,
        jobs_prefix="jobs",
        profile=BACKEND,
        region=None,
        poll_interval_s=resolve_poll_interval_s(batch_spec),
        poll_timeout_s=resolve_poll_timeout_s(batch_spec, default_poll_s),
        aws_binary=_NO_BINARY,
        capacity_wait_s=plan.capacity_wait.requested_s,
        capacity_wait=plan.capacity_wait,
        runner_version_check=_resolve_runner_version_check(batch_spec),
        max_job_seconds=float(max(job.max_seconds for job in plan.jobs)),
        max_job_seconds_source="service",
        job_timeout_s=plan.job_timeout_s,
        interrupted_grace_s=_resolve_interrupted_grace_s(batch_spec),
        image_profile=plan.shape,
        max_launch_attempts=plan.max_launch_attempts,
        capacity="spot",
    )


def run_batch_service(
    *,
    corner_points: list[CornerPoint],
    netlist_path: str,
    measurements_spec: list[dict[str, Any]],
    timeout_s: float,
    keep_artifacts: bool,
    want_waveforms: bool,
    artifacts_dir: str,
    request: dict[str, Any],
    request_dir: str | None = None,
    capacity_wait_flag: float | None = None,
    hosts: int = 1,
    batch_netlist: BatchNetlist | None = None,
    monte_carlo_stats: dict[str, Any] | None = None,
    **_local_only: Any,
) -> ShardResult:
    """Run the matrix on the batch fleet through the launch service.

    The arguments are those every ``klt sim`` backend takes; the ones that
    only steer a run on this host are accepted and unused. Everything that
    can be refused without the network is refused first: an unsupported PDK
    or model path, a missing issue or repo, and missing settings."""
    _refuse_locally(request, hosts, len(corner_points))
    corner_points = ordered_points(corner_points)
    issue = resolve_issue()
    repo = resolve_repo(request_dir)
    client = _open_client()
    open_requests = OpenRequests(artifacts_dir)
    asked = asked_key(
        repo, issue, request, hosts, [point.corner_id for point in corner_points]
    )
    recorded = open_requests.recorded(asked, len(corner_points))
    if others := open_requests.others(asked):
        print_diagnostic(
            "klt sim: notice: this output directory also records requests left open "
            f"by a different run, which may still hold budget: {', '.join(others)}"
        )
    try:
        config = read_config(client)
        plan = plan_request(
            request,
            config,
            units=len(corner_points),
            timeout_s=timeout_s,
            hosts=hosts,
            capacity_wait_flag=capacity_wait_flag,
            recorded=[
                (job.units, job.body["shape"]["max_seconds"] if job.body else None)
                for job in recorded
            ],
        )
        for line in plan.lines():
            print_diagnostic(line)
        limits = config.get("limits")
        run = _Run(
            client=client,
            repo=repo,
            issue=issue,
            plan=plan,
            config=_service_config(
                request, plan, units=len(corner_points), timeout_s=timeout_s
            ),
            limits=limits if isinstance(limits, dict) else {},
            request=open_requests.original(recorded, execution_request(request)),
            netlist_path=netlist_path,
            timeout_s=timeout_s,
            keep_artifacts=keep_artifacts,
            want_waveforms=want_waveforms,
            artifacts_dir=artifacts_dir,
            measurements_spec=measurements_spec,
            monte_carlo_stats=monte_carlo_stats,
            request_dir=request_dir,
            netlist=job_netlist(request, netlist_path, batch_netlist, None),
            asked=asked,
            open_requests=open_requests,
        )
        start = 0
        for index, job_plan in enumerate(plan.jobs):
            body = recorded[index].body if recorded else None
            points = corner_points[start : start + job_plan.units]
            start += job_plan.units
            run.jobs.append(
                _Job(points, job_plan, body, body["job_id"] if body else "")
            )
        return _run_jobs(run, measurements_spec)
    except BatchError as exc:
        raise as_sim_error(exc) from exc


def _run_jobs(run: _Run, measurements_spec: list[dict[str, Any]]) -> ShardResult:
    """Record and submit the run's jobs, then run them: one directly, several
    side by side (``batch.max_concurrent_jobs`` at once) and merged in unit
    order, whatever order they ran in."""
    by_points = {id(job.points): job for job in run.jobs}
    answers: dict[int, ShardResult | Exception] = {}

    def run_shard(points: list[CornerPoint]) -> ShardResult:
        try:
            answer = answers[id(points)] = run.run(by_points[id(points)])
        except Exception as exc:
            answers[id(points)] = exc
            raise
        return answer

    def replay_shard(points: list[CornerPoint]) -> ShardResult:
        answer = answers[id(points)]
        if isinstance(answer, Exception):
            raise answer
        return answer

    def merge(
        runner: Callable[[list[CornerPoint]], ShardResult], jobs: list[_Job]
    ) -> ShardResult:
        return _run_sharded(
            shard_runner=runner,
            corner_points=[point for job in jobs for point in job.points],
            hosts=len(jobs),
            measurements_spec=measurements_spec,
            max_concurrent=run.plan.max_concurrent,
            shards=[job.points for job in jobs],
        )

    try:
        run.prepare()
        run.submit_all()
        if len(run.jobs) == 1:
            result = run.run(run.jobs[0])
        else:
            # An interrupt ends the run, as it does a single job's: the workers
            # stop where they are and every id is kept for the next run.
            with interruptible_wait("", _SPLIT_INTERRUPTED, run.client.stop.set):
                result = merge(run_shard, run.order)
                if run.order != run.jobs:
                    result = merge(replay_shard, run.jobs)
        if run.refused is not None:
            # A merged report would call it one lost shard among good ones. The
            # finished jobs keep their ids, so a re-run collects them again.
            raise run.refused
    finally:
        run.finish()
    on_delivery(run.settle)
    return result
