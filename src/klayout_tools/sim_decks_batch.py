"""Submit a deck-list job to the ``batch`` backend (2am's EDA fleet).

Split out of :mod:`sim_decks` when that module reached its per-file size
ceiling (``scripts/check_file_size_baseline.py``) as the capacity-wait
record was threaded through the submit (issue #9944), the way
:mod:`sim_decks_collect` and :mod:`sim_decks_resume` were. This module
imports :mod:`sim_decks` at load time; :mod:`sim_decks` imports it lazily,
inside the functions that use it, and :mod:`sim_decks_split` at load time.

**What to submit.** :func:`sim_decks_split_plan.run_pending` selects jobs to
collect and slices to submit.

**One submit.** :func:`_prepare_decks_batch` resolves the launch config,
assesses the deck ceiling and builds the job spec around
:func:`_deck_batch_command` -- the job's shell, kept here beside its only
caller. Every slice of a split run goes through it too.
:func:`assess_deck_list` checks the planned slices for dry runs and batch-set
preflight, :func:`describe_deck_units` gives the assessment its unit
description, and :func:`dry_run_fields` is what the dry-run report adds on top
of that preflight. :func:`_run_decks_batch` submits, launches and
collects the one job under the request's PDK policy (issue #9399), handing
:func:`sim_decks_collect.collect` what :func:`sim_batch.launch_job` waited
through for capacity, so the report carries the same ``capacity_wait``
object a corner job does (issue #9944). :func:`_submit_decks_batch_only`
is the ``--submit-only`` leg (issue #3958).
"""

from __future__ import annotations

import json
import math
import os
from dataclasses import asdict, dataclass
from typing import Any, cast

from . import (
    _provenance,
    remote_transport,
    sim_batch,
    sim_batch_async,
    sim_batch_plan,
    sim_batch_verified_input,
    sim_deck_init_provenance,
    sim_decks,
    sim_decks_pool_width,
    sim_decks_reduce,
    sim_decks_resume,
    sim_decks_thread_pin,
    sim_remote,
    sim_staging,
)
from .remote_launcher import ASSUMED_THREADS_PER_CORNER
from .sim_batch_contract_jobspec import physical_cores_worker_flag
from .sim_batch_knobs import dry_run_batch_fields
from .sim_batch_refusal import BatchLaunchUnknown
from .sim_corner_keys import remote_key_warnings
from .sim_decks import DECKS_FIELD
from .sim_decks_timeout import unit_budget_s
from .sim_errors import SimError
from .sim_report_destination import enable_error_report


@dataclass
class ClientTimestamps:
    """Phases observed by this client for one deck-list batch job."""

    client_submitted_at: str | None = None
    client_launched_at: str | None = None
    client_status_terminal_at: str | None = None
    client_collected_at: str | None = None

    def observe_terminal(self) -> None:
        # A partial attach may have seen terminal status before the blocking poll.
        if self.client_status_terminal_at is None:
            self.client_status_terminal_at = sim_batch._utc_now()

    def add_to(self, report: dict[str, Any]) -> None:
        report["environment"]["remote"].update(asdict(self))


def _deck_batch_command(
    version_check: str, worker_request: dict[str, Any], model_names: list[str]
) -> str:
    """The batch job command for a deck-list request: the same preflight +
    ``klt sim --backend local-parallel`` invocation the corner job builds --
    worker count included (issue #10710) -- with ``--outdir`` pointed into
    ``$EDA_OUTPUT_DIR`` **unconditionally** (unit streams are the result, not
    an opt-in artifact) and the report redirected to ``report.json`` (stdout
    is not a clean channel back -- see ``sim_batch._build_batch_job_spec``).
    Includes the #5328 capture and the registry feature gate the corner job
    carries (issue #9032). A request stating no ``options.max_workers`` asks
    for ``--max-workers "$EDA_PHYSICAL_CORES"``, the pool ``sim.md``
    documents for any ``batch`` job; one that states it is forwarded as is,
    and the host and memory caps stay the worker's. The worker records its
    pool in the job's output root, beside the report it may not live to
    write. A job in scope of the implicit thread pin also carries the step
    that supplies it to a runner predating it (issue #11748,
    :func:`sim_decks_thread_pin.job_step`)."""
    return (
        sim_batch._job_stderr_capture_prefix()
        + sim_batch.runner_preflight_script(
            _provenance.klt_version(),
            enforce=version_check == "enforce",
            capture=sim_batch._worker_capture_command(worker_request, model_names),
            required_features=tuple(sim_batch._request_features(worker_request)),
        )
        + sim_batch._deck_preflight_lines()
        + sim_decks_thread_pin.job_step(worker_request, version_check)
        + f'{sim_decks_pool_width.POOL_RECORD_DIR_ENV}="$EDA_OUTPUT_DIR" '
        + f'klt sim "$EDA_INPUT_DIR/{remote_transport.REMOTE_REQUEST_FILENAME}" '
        "--backend local-parallel --format json"
        + sim_decks_reduce.job_flag(worker_request)
        + physical_cores_worker_flag(worker_request.get("options"))
        + f' --outdir "$EDA_OUTPUT_DIR/{sim_batch.BATCH_ARTIFACTS_DIRNAME}"'
        f' > "$EDA_OUTPUT_DIR/{sim_batch.BATCH_REPORT_FILENAME}"'
    )


def balanced_slices(
    config: sim_batch.BatchConfig, units: list[dict[str, Any]]
) -> list[list[dict[str, Any]]]:
    """Use an explicit count cap first, or fit balanced jobs to the time ceiling."""

    def partition(jobs: int) -> list[list[dict[str, Any]]]:
        # The corner slicer only partitions the sequence, irrespective of item type.
        return cast(
            "list[list[dict[str, Any]]]",
            sim_remote._shard_corner_points(cast("Any", units), jobs),
        )

    if config.max_units_per_job is not None:
        return partition(math.ceil(len(units) / config.max_units_per_job))
    if config.job_ceiling_check != "split" or config.job_timeout_s is not None:
        return [units]

    def fits(timeout_s: float) -> bool:
        return (
            sim_batch.default_batch_job_timeout_s(1, timeout_s)
            <= config.max_job_seconds
        )

    serial = sim_batch_plan.deck_serial_worst_s
    if fits(serial(units)):
        return [units]
    if fits(max(map(unit_budget_s, units))):
        # Boundaries move with the job count, so a binary search could skip
        # the first fitting partition when neighboring decks have unequal budgets.
        for jobs in range(2, len(units)):
            slices = partition(jobs)
            if all(fits(serial(chunk)) for chunk in slices):
                return slices
    # The per-job assessment will name a deck that exceeds the ceiling alone.
    return partition(len(units))


def assess_deck_list(
    request: dict[str, Any],
    units: list[dict[str, Any]],
    *,
    check_runner: bool,
    for_launch: bool,
    check_budget_ceiling: bool = True,
) -> tuple[sim_batch.BatchConfig, dict[str, Any]]:
    """Check every planned job and return the largest bound, as submit-only does."""
    config = sim_batch.resolve_batch_config(
        request,
        corner_count=1,
        timeout_s=sim_batch_plan.deck_serial_worst_s(units),
        check_runner=check_runner,
        for_launch=for_launch,
        check_budget_ceiling=check_budget_ceiling,
    )
    sim_batch._assess_deck_support(request, config)
    sim_deck_init_provenance.from_config(request, config)
    slices = balanced_slices(config, units)
    config = sim_decks_thread_pin.assess_prelaunch(
        config,
        request.get("options") or {},
        slices,
        lambda ref: sim_decks_thread_pin.read_file(ref["staged"]),
    )
    # Ceiling and memory policy are common to all slices. Match the receipt:
    # take the first slice with the greatest job_bound_s. Adding startup slack
    # can make different serial sums tie, and a stated timeout ties every slice.
    largest = (
        slices[0]
        if config.job_timeout_s is not None
        else max(
            slices,
            key=lambda chunk: sim_batch.default_batch_job_timeout_s(
                1, sim_batch_plan.deck_serial_worst_s(chunk)
            ),
        )
    )
    job_ceiling = sim_batch_plan.plan_deck_job(
        config,
        largest,
        request=request,
        quiet=not check_runner,
        advisory_units=units,
        advisory_slices=slices,
    )
    config.announce_held()  # every deck refusal has passed
    return config, job_ceiling


def preflight_deck_member(
    request: dict[str, Any],
    request_path: str,
    *,
    for_launch: bool,
    check_budget_ceiling: bool,
    plan_out: dict[str, Any] | None,
) -> dict[str, Any]:
    """Check the image and each planned job for a deck-list ``--batch-set``
    member. A dry run's ``plan_out`` receives the member's plan."""
    from .sim_set_dry_run import deck_plan

    units = sim_decks.plan_deck_units(
        request,
        request_dir=os.path.dirname(os.path.abspath(request_path)),
        allow_worker_form=False,
    )
    if check_budget_ceiling:  # not an attach, which collects and runs nothing
        # The set takes no --command-approvals: the environment governs.
        sim_decks_reduce.approve(units, None, backend="batch")
    config, largest = assess_deck_list(
        request,
        units,
        check_runner=False,
        for_launch=for_launch,
        check_budget_ceiling=check_budget_ceiling,
    )
    if plan_out is not None:
        plan_out.update(deck_plan(units, config, largest))
        plan_out["warnings"][:0] = remote_key_warnings(request)  # issue #12019
    return largest


def describe_deck_units(
    job_ceiling: dict[str, Any],
    units: list[dict[str, Any]],
    config: sim_batch.BatchConfig,
) -> dict[str, Any]:
    """A deck job's ceiling assessment that describes the units the job
    holds (issue #11342). :func:`sim_batch_plan.plan_deck_job` assesses a
    deck job as one unit whose timeout is the list's serial worst case, and
    the policy is read off that -- the bound, the verdict,
    ``recommended_hosts``, ``split`` / ``effective_hosts`` and the refusals
    -- because the split planner takes ``unit_count`` and
    ``max_units_per_job`` from the assessment while deck slicing is
    :func:`balanced_slices`'. Those fields are kept as they are. Only the
    description is replaced, with what :func:`sim_batch.assess_job_ceiling`
    says of the real units at their largest ``timeout_s`` -- the corner
    meaning: ``unit_count`` and ``job_unit_count`` are the decks in the job,
    ``per_unit_timeout_s`` the largest ``timeout_s`` among them (never the
    sum, which is no unit's timeout) and ``max_units_per_job`` the number of
    such units that fit the ceiling. Under a stated ``batch.job_timeout_s``
    the last is the unit count, or ``0`` over the ceiling, and
    ``job_unit_count`` stays absent, as it does for a corner request."""
    described = sim_batch.assess_job_ceiling(
        unit_count=len(units),
        per_unit_timeout_s=max(map(unit_budget_s, units)),
        config=config,
    )
    fields = ("unit_count", "job_unit_count", "per_unit_timeout_s", "max_units_per_job")
    return job_ceiling | {key: described[key] for key in fields if key in described}


def _job_input(item: sim_staging.StagedFile, expected: dict[str, str]) -> Any:
    """A staged file as a job input. Its staged copy is verified when a capacity
    retry recorded a digest for the source in ``expected``
    (:func:`sim_decks_resume.tracked_source_digests`)."""
    digest = expected.get(item.local_path) if item.local_path is not None else None
    if digest is None:
        return sim_batch.BatchJobInput(
            name=item.staged_name, label=item.label, local_path=item.local_path
        )
    return sim_batch_verified_input.VerifiedBatchInput(
        name=item.staged_name,
        label=item.label,
        local_path=item.local_path,
        sha256=digest,
    )


def _prepare_decks_batch(
    request: dict[str, Any],
    files: list[sim_staging.StagedFile],
    worker_request: dict[str, Any],
    *,
    capacity_wait_flag: float | None = None,
) -> tuple[sim_batch.BatchConfig, sim_batch.BatchJobSpec, dict[str, Any]]:
    """Resolve launch config, assess the deck ceiling and build the job spec.

    ``capacity_wait_flag`` is ``--wait-for-capacity`` as the CLI gave it
    (issue #9944). It is already folded into ``request.batch.capacity_wait_s``
    (#3564); passed on, it keeps the report's ``capacity_wait.source`` at
    ``flag`` rather than ``request``, as a corner job's does (#9729)."""
    units = worker_request[DECKS_FIELD]
    serial_worst_s = sim_batch_plan.deck_serial_worst_s(units)
    config = sim_batch.resolve_batch_config(
        request,
        corner_count=1,
        timeout_s=serial_worst_s,
        capacity_wait_flag=capacity_wait_flag,
        for_launch=True,
    )
    sim_batch._assess_deck_support(request, config)
    sim_deck_init_provenance.from_config(request, config)
    local_paths = {item.staged_name: str(item.local_path) for item in files}
    config = sim_decks_thread_pin.assess_prelaunch(
        config,
        request.get("options") or {},
        [units],
        lambda ref: sim_decks_thread_pin.read_file(local_paths[ref["staged"]]),
    )
    job_ceiling = sim_batch_plan.plan_deck_job(config, units, request=request)
    expected = sim_decks_resume.tracked_source_digests()
    spec = sim_batch.BatchJobSpec(
        cmd=_deck_batch_command(
            config.runner_version_check,
            worker_request,
            [item.staged_name for item in files if item.label.startswith("model ")],
        ),
        tool=sim_batch._batch_job_tool_label(worker_request),
        pdk_variant=(request.get("models") or {}).get("pdk"),
        pdk_root=(request.get("models") or {}).get("pdk_root"),
        cores_per_job=ASSUMED_THREADS_PER_CORNER,
        timeout_seconds=sim_batch_plan.deck_job_timeout_s(config, serial_worst_s),
        max_launch_attempts=config.max_launch_attempts,
        inputs=(
            *(_job_input(item, expected) for item in files),
            *sim_decks_reduce.job_inputs(units, local_paths),
            sim_batch.BatchJobInput(
                name=remote_transport.REMOTE_REQUEST_FILENAME,
                label="request",
                content=json.dumps(worker_request),
            ),
        ),
    )
    return config, spec, job_ceiling


def prelaunch_diagnostics_field(
    request: dict[str, Any], config: sim_batch.BatchConfig
) -> dict[str, Any]:
    """:func:`sim_batch_plan.prelaunch_diagnostics_field` for a deck list, whose
    ``--dry-run`` report and ``--submit-only`` payload also carry the
    init-recording gap finding (issue #11353), a warning under ``enforce``
    too. Still empty when there is nothing to report."""
    field = sim_batch_plan.prelaunch_diagnostics_field(config)
    gap = sim_deck_init_provenance.from_config(request, config)
    if gap is None:
        return field
    return {"diagnostics": [*field.get("diagnostics", []), gap]}


def dry_run_fields(
    request: dict[str, Any],
    config: sim_batch.BatchConfig,
    job_ceiling: dict[str, Any],
) -> dict:
    """The top-level fields a deck-list ``--dry-run --backend batch`` report
    adds once its batch preflight resolved: the whole-job-ceiling assessment
    that preflight made, as ``--submit-only`` reports it (issue #10488), the
    pre-launch ``warn`` feature diagnostic, when there is one (#9040), the
    deck-list init-recording gap likewise (issue #11353), and the ``batch``
    object every dry run carries -- the resolved ``capacity`` (issue #10198)
    and an explicit launch limit, as the corner dry run reports them. It also
    carries ``request_sha256`` (issue #12423): the digest ``config`` would
    store with every job it staged, which ``--job-status`` reads back. That
    is the request file as loaded, not what a submit payload hashes."""
    return prelaunch_diagnostics_field(request, config) | {
        "batch": dry_run_batch_fields(request.get("batch") or {}),
        "job_ceiling": job_ceiling,
        "request_sha256": config.request_listing_sha256,
    }


def _run_decks_batch(
    request: dict[str, Any],
    files: list[sim_staging.StagedFile],
    worker_request: dict[str, Any],
    *,
    outdir: str,
    capacity_wait_flag: float | None = None,
    attach_deck_ids: tuple[str, ...] = (),
) -> dict[str, Any]:
    """Submit one deck-list job and collect its report with the request's
    PDK policy (issue #9399). The report carries the launch's
    ``capacity_wait`` (issue #9944). The submit receipt holds a digest of
    every deck as uploaded, for a ``--resume`` to find the job by (issue
    #10669); the job is not launched when the receipt cannot be written."""
    from . import sim_decks_collect, sim_decks_inputs, sim_decks_jobs

    config, spec, job_ceiling = _prepare_decks_batch(
        request, files, worker_request, capacity_wait_flag=capacity_wait_flag
    )
    job_id = sim_batch.new_job_id()
    try:
        timestamps = ClientTimestamps()
        with sim_decks_inputs.upload_snapshot(spec) as (root, deck_inputs):
            receipt = sim_decks_jobs.JobReceipt(
                outdir, config, job_id, request, deck_inputs
            )
            enable_error_report()
            timestamps.client_submitted_at = sim_batch._utc_now()
            sim_batch.submit_job(
                config,
                job_id,
                spec,
                staged_inputs_root=root,
                unit_count=len(worker_request[DECKS_FIELD]),
            )
        observed = sim_batch.launch_single_job(config, job_id, on_phase=receipt.mark)
        timestamps.client_launched_at = sim_batch._utc_now()
        receipt.mark("launched")
        report = sim_decks_collect.collect(
            config,
            job_id,
            worker_request,
            outdir=outdir,
            timestamps=timestamps,
            prelaunch=config.feature_diagnostic,
            prelaunch_minimum=config.engine_minimum_diagnostic,
            prelaunch_init=sim_deck_init_provenance.from_config(request, config),
            policy=request,
            capacity_wait=observed,
        )
        report["environment"]["remote"]["job_ceiling"] = job_ceiling
        sim_decks_jobs.settle_receipt(outdir, job_id, report)
        return report
    except sim_batch.BatchError as exc:
        if isinstance(exc, BatchLaunchUnknown):
            exc.deck_ids = attach_deck_ids
        raise SimError(f"batch backend failed: {exc}", code=exc.code) from exc


def _submit_decks_batch_only(
    request: dict[str, Any],
    files: list[sim_staging.StagedFile],
    worker_request: dict[str, Any],
    *,
    outdir: str,
    submit_token: str | None = None,
) -> dict[str, Any]:
    """``--submit-only`` for a deck list (issue #3958): upload and launch the
    one deck job and return its identity, ceiling assessment included (#8243).
    The payload carries the pre-launch ``warn`` feature diagnostic as a
    top-level ``diagnostics[]`` when there is one (issue #9032)."""
    from . import sim_decks_inputs, sim_decks_jobs

    job_id = sim_batch.new_job_id()
    try:
        config, spec, job_ceiling = _prepare_decks_batch(request, files, worker_request)
        with sim_decks_inputs.upload_snapshot(spec) as (root, deck_inputs):
            receipt = sim_decks_jobs.JobReceipt(
                outdir, config, job_id, request, deck_inputs
            )
            enable_error_report()
            payload = sim_batch_async.launch_prepared_job(
                config=config,
                spec=spec,
                job_id=job_id,
                unit_count=len(worker_request[DECKS_FIELD]),
                job_ceiling=job_ceiling,
                receipt_identity={
                    "request_sha256": sim_batch_async.request_sha256(request),
                    **sim_decks_jobs.job_fields(config, deck_inputs),
                },
                artifacts_dir=outdir,
                submit_extra={"staged_inputs_root": root},
                launch_extra={"on_phase": receipt.mark},
                on_capacity_refused=receipt.capacity_refused,
                submit_token=submit_token,
            )
    except sim_batch.BatchError as exc:
        raise SimError(f"batch backend failed: {exc}", code=exc.code) from exc
    return payload | prelaunch_diagnostics_field(request, config)
