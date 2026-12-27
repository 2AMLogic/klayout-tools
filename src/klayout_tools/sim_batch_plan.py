"""Whole-job ceiling / split planning for ``backend: batch`` requests, and the
side-effect-free preflight ``--batch-set`` runs over every member (issue #4972).

Lives apart from :mod:`~klayout_tools.sim` and :mod:`~klayout_tools.sim_batch`
so the per-file size ratchet (``scripts/README.md``) is not asked to grow them.
"""

from __future__ import annotations

import contextlib
import io
import math
from typing import Any

from . import _warn, sim_decks_pool_width, sim_errors
from .remote_transport import CommandRunner
from .sim_batch import (
    BatchConfig,
    _apply_job_split,
    assess_job_ceiling,
    dry_run_runner_check,
    refuse_hosts_over_units,
    resolve_batch_config,
    resolve_capacity_wait_s,
)
from .sim_batch_capacity import CapacityWait
from .sim_batch_memory import assess_instance_memory, enforce_instance_memory


def deck_serial_worst_s(units: list[dict[str, Any]]) -> float:
    """Fully-serial worst case of a deck list: every unit's own ``timeout_s``,
    one after another. The single definition shared by the submit path
    (``sim_decks_batch._prepare_decks_batch``), the attach path and the
    ``--batch-set`` preflight (issue #5337), so they cannot drift."""
    return sum(unit["timeout_s"] for unit in units)


def deck_job_timeout_s(config: BatchConfig, serial_worst_s: float) -> int:
    """``job.json``'s ``timeout_seconds`` for a deck list's one batch job
    (issue #8993): the caller's stated ``batch.job_timeout_s`` (issue #5544)
    when given, else the fully-serial worst case plus ``klt`` startup slack.
    The stated bound is the one :func:`plan_deck_job` assesses and the
    default poll budget waits for, so the wall the harness kills the job at
    is the wall ``job_ceiling.job_bound_s`` reports; unset, this is the
    serial bound exactly as before."""
    if config.job_timeout_s is not None:
        return int(math.ceil(config.job_timeout_s))
    return int(math.ceil(serial_worst_s)) + 120


def deck_unit_over_bound_warning(
    units: list[dict[str, Any]], config: BatchConfig
) -> str | None:
    """The advisory for a deck list run under a stated ``batch.job_timeout_s``
    (issue #8987), or ``None`` when there is nothing to say: no bound is
    stated (the serial-bound warning is then the only signal), or every
    unit's own ``timeout_s`` is at most the bound (equal passes).

    A job is killed at its stated bound and every unit it holds is reported
    ``batch_job_timeout``, so a unit budgeted above the bound can never use
    its budget. The text names the largest such unit (ties keep request
    order) and how many are over, then the fix: lower ``decks[].timeout_s``
    to at most the bound, or raise ``batch.job_timeout_s``. A unit also above
    ``max_job_seconds`` has the first fix only -- no stated bound above the
    ceiling is accepted -- so the ceiling is named as the effective cap."""
    bound_s = config.job_timeout_s
    if bound_s is None:
        return None
    over = sorted(
        (unit for unit in units if unit["timeout_s"] > bound_s),
        key=lambda unit: unit["timeout_s"],
        reverse=True,
    )
    if not over:
        return None
    largest = over[0]
    unit_s = largest["timeout_s"]
    ceiling_s = config.max_job_seconds
    message = (
        f"decks[] unit {largest['id']!r} states timeout_s {unit_s:g}s, over the "
        f"stated batch.job_timeout_s of {bound_s:g}s ({len(over)} of {len(units)} "
        "unit(s) over the bound): a job still running at its bound is killed and "
        "every unit it holds is reported batch_job_timeout, so a unit budgeted "
        "above the bound can never use its budget -- "
    )
    if unit_s > ceiling_s:
        message += (
            f"lower decks[].timeout_s to at most {ceiling_s:g}s: the fleet's "
            f"whole-job ceiling of {ceiling_s:g}s (max_job_seconds from "
            f"{config.max_job_seconds_source}) is the effective cap, so raising "
            "batch.job_timeout_s cannot fit this unit"
        )
    else:
        message += (
            f"lower decks[].timeout_s to at most {bound_s:g}s, or raise "
            "batch.job_timeout_s (never above the fleet's max_job_seconds)"
        )
    return message


def plan_batch_job(
    config: BatchConfig,
    *,
    unit_count: int,
    timeout_s: float,
    request: dict[str, Any] | None = None,
    quiet: bool = False,
    hosts: int = 1,
    runner: CommandRunner | None = None,
    deck_list: bool = False,
) -> tuple[dict[str, Any], int]:
    """Assess one job against the fleet's whole-job ceiling and plan its split
    (issues #2833, #3446): the single implementation the submit paths use and
    ``--batch-set`` preflights with (issue #4972). Raises
    :class:`~klayout_tools.sim.SimError` for excess hosts or a ceiling or
    split-policy refusal before any S3 write. ``quiet`` suppresses the
    stderr notices (a preflight must not announce twice); it is only used
    single-threaded, before any worker starts.

    ``hosts`` is the request's resolved ``remote.hosts`` (issue #8011). A
    sharded request runs one job per shard, so the assessment sizes its bound
    by the largest shard, ``ceil(unit_count / hosts)`` units, and warns or
    refuses on *that* -- never on the whole request as one job, which the
    submit path does not run. The returned job count is then at least
    ``hosts``, and the assessment says so through its ``split`` /
    ``effective_hosts`` annotation. When the split itself raises the job
    count above ``hosts`` (a ``max_units_per_job`` cap, or
    ``job_ceiling_check: "split"``), the assessment is sized by the largest
    shard of *that* plan too (issue #9355), so the bound never describes a
    job the split does not submit.

    ``request`` is the request ``config`` was resolved from. Every submit
    path passes it, and with ``options.mem_per_worker_mb`` set the
    instance-memory assessment (issue #8457,
    :mod:`~klayout_tools.sim_batch_memory`) runs next, before the ceiling
    policy acts and under the same ``quiet``: one read-only fleet
    ``admission`` plus one EC2 lookup through ``runner``, the result nested
    as ``job_ceiling.instance_memory``, and an ``enforce`` refusal raised
    here too. Without it (a ceiling-only caller) no memory is assessed.
    ``runner`` is ``sim_batch._run_subprocess`` when not given."""
    hosts = max(1, hosts)
    refuse_hosts_over_units(hosts, unit_count)
    with (
        contextlib.redirect_stderr(io.StringIO()) if quiet else contextlib.nullcontext()
    ):
        job_ceiling = assess_job_ceiling(
            unit_count=unit_count,
            per_unit_timeout_s=timeout_s,
            config=config,
            hosts=hosts,
        )
        if (
            deck_list
            and job_ceiling["exceeds_ceiling"]
            and config.job_timeout_s is None
        ):
            overhead = job_ceiling["overhead_s"]
            ceiling = config.max_job_seconds
            remedy = (
                f"lower the sum of decks[].timeout_s to at most {ceiling - overhead:g}s"
                if ceiling > overhead
                else "the startup overhead alone leaves no time for decks[].timeout_s"
            )
            job_ceiling["warning"] = (
                f"batch job bound {job_ceiling['job_bound_s']:g}s "
                f"(serial upper bound: sum of decks[].timeout_s {timeout_s:g}s "
                f"+ {overhead:g}s startup) "
                f"exceeds the fleet's whole-job ceiling of {ceiling:g}s "
                f"(max_job_seconds from {config.max_job_seconds_source}). A job still "
                f"running at the ceiling is killed and reported batch_job_timeout. "
                f"{remedy}"
            )
        job_ceiling["image_profile"] = config.image_profile or "sim"
        instance_memory = assess_instance_memory(
            config, request, runner=runner, quiet=quiet
        )
        if instance_memory is not None:
            job_ceiling["instance_memory"] = instance_memory
            enforce_instance_memory(instance_memory, quiet=quiet)
        assessment, effective_hosts = _apply_job_split(job_ceiling, config, hosts)
        if effective_hosts > hosts and config.job_timeout_s is None:
            assessment = _reassess_raised_split(
                assessment,
                config,
                unit_count=unit_count,
                timeout_s=timeout_s,
                effective_hosts=effective_hosts,
            )
        return assessment, effective_hosts


def _reassess_raised_split(
    assessment: dict[str, Any],
    config: BatchConfig,
    *,
    unit_count: int,
    timeout_s: float,
    effective_hosts: int,
) -> dict[str, Any]:
    """Size a split plan's assessment by the shards it really submits
    (issue #9355).

    ``_apply_job_split`` raises the job count above the requested ``hosts``
    when a ``max_units_per_job`` cap or ``job_ceiling_check: "split"`` needs
    more jobs than ``remote.hosts`` asked for, but the assessment it
    annotates was sized by the requested ``hosts``: the largest shard of a
    plan nobody runs. Re-assess by ``effective_hosts`` (already known to
    exceed the requested count) and carry over what the planner nested
    (``image_profile``, ``instance_memory``) and what the split added
    (``split`` / ``effective_hosts``), in that key order. The first
    assessment stays the one ``_plan_job_split`` read, since it needs the
    unsplit ``exceeds_ceiling`` / ``max_units_per_job``. A caller-stated
    ``batch.job_timeout_s`` (issue #5544) is unit-count-independent, so
    ``plan_batch_job`` skips this there."""
    shard = assess_job_ceiling(
        unit_count=unit_count,
        per_unit_timeout_s=timeout_s,
        config=config,
        hosts=effective_hosts,
    )
    shard["image_profile"] = assessment["image_profile"]
    if "instance_memory" in assessment:
        shard["instance_memory"] = assessment["instance_memory"]
    shard["split"] = assessment["split"]
    shard["effective_hosts"] = assessment["effective_hosts"]
    return shard


def plan_deck_job(
    config: BatchConfig,
    units: list[dict[str, Any]],
    *,
    quiet: bool = False,
    request: dict[str, Any] | None = None,
    advisory_units: list[dict[str, Any]] | None = None,
    advisory_slices: list[list[dict[str, Any]]] | None = None,
) -> dict[str, Any]:
    """Assess a deck list's **one** batch job against the fleet's whole-job
    ceiling (issue #5337): :func:`plan_batch_job` with the job as a single
    unit whose timeout is :func:`deck_serial_worst_s` of ``units`` -- the
    list in worker form, as :func:`~klayout_tools.sim_decks.plan_deck_units`
    produces it. The one definition the ``--batch-set`` preflight
    (:func:`~klayout_tools.sim_decks_batch.preflight_deck_member`) and the submit path
    (:func:`~klayout_tools.sim_decks_batch._prepare_decks_batch`, issue #8243)
    share, so both refuse the same list; ``quiet`` only silences the stderr
    notices, as the preflight needs. ``request`` is passed through for the
    instance-memory assessment, as :func:`plan_batch_job` takes it.

    First, a unit whose own ``timeout_s`` is above a stated
    ``batch.job_timeout_s`` is announced (issue #8987,
    :func:`deck_unit_over_bound_warning`) unless ``quiet``. Advisory under
    every ``job_ceiling_check`` mode: it never refuses, and never reaches
    the ``job_ceiling`` assessment. A dry run counts these units across the
    whole list (``advisory_units``), even when the ceiling is per slice. An
    omitted ``options.max_workers`` then adds the pool-width estimate for one
    job's own ``units`` (issue #10710), under the same rule; a dry run of a
    split list names every planned job (``advisory_slices``)."""
    if not quiet:
        warning = deck_unit_over_bound_warning(advisory_units or units, config)
        if warning is not None:
            _warn.warn(f"klt sim: warning: {warning}")
        sim_decks_pool_width.announce_pool_width_warnings(
            advisory_slices or [units], config, request
        )
    job_ceiling, _hosts = plan_batch_job(
        config,
        unit_count=1,
        timeout_s=deck_serial_worst_s(units),
        deck_list=True,
        request=request,
        quiet=quiet,
    )
    return job_ceiling


def plan_explicit_batch_fleet(
    request: dict[str, Any],
    *,
    unit_count: int,
    timeout_s: float,
    hosts: int,
    capacity_wait_flag: float | None = None,
) -> tuple[BatchConfig, dict[str, Any], int]:
    """Resolve the launch config once and assess the outstanding shards.

    ``capacity_wait_flag`` is ``--wait-for-capacity`` as the CLI gave it, so
    the config can record where its capacity-wait budget came from (#9729)."""
    refuse_hosts_over_units(hosts, unit_count)
    config = resolve_batch_config(
        request,
        corner_count=unit_count,
        timeout_s=timeout_s,
        capacity_wait_flag=capacity_wait_flag,
        for_launch=True,
    )
    assessment, effective_hosts = plan_batch_job(
        config, unit_count=unit_count, timeout_s=timeout_s, hosts=hosts, request=request
    )
    return config, assessment, effective_hosts


def dry_run_job_ceiling(
    request: dict[str, Any],
    *,
    corner_count: int,
    timeout_s: float,
    runner_out: dict[str, Any] | None = None,
    hosts: int = 1,
) -> tuple[list[dict[str, Any]], dict[str, Any] | None]:
    """The batch half of ``klt sim --dry-run`` (issue #5674): the runner
    check (:func:`sim_batch.dry_run_runner_check`) followed by the same
    :func:`plan_batch_job` the submit path runs, so the dry run refuses what
    the submit refuses and the report can carry the assessment. Returns
    ``(prelaunch_diagnostics, job_ceiling)``: the config's pre-launch warnings,
    and ``None`` for a ceiling on a configless host or a fully resumed request.
    The plan is *not* quiet: the warn / serial-bound / split stderr notices
    are part of the submit behaviour the dry run mirrors (issue #4982), and
    this path is single-threaded, before any worker starts. ``hosts`` is the
    resolved ``remote.hosts`` (issue #8011), so a sharded request is assessed
    by its largest shard, as ``--batch-set`` and ``--submit-only`` assess it.
    """
    config_out: dict[str, BatchConfig] = {}
    dry_run_runner_check(
        request,
        corner_count=corner_count,
        timeout_s=timeout_s,
        runner_out=runner_out,
        config_out=config_out,
    )
    config = config_out.get("config")
    diagnostics = list(config.prelaunch_diagnostics()) if config else []
    if not corner_count:  # A fully resumed request has no job to assess.
        return diagnostics, None
    if config is None:
        refuse_hosts_over_units(hosts, corner_count)
        return diagnostics, None
    job_ceiling, _hosts = plan_batch_job(
        config,
        unit_count=corner_count,
        timeout_s=timeout_s,
        hosts=hosts,
        request=request,
    )
    return diagnostics, job_ceiling


def prelaunch_diagnostics_field(config: BatchConfig) -> dict[str, Any]:
    """The top-level ``diagnostics[]`` member for a document a submit path
    returns before it polls -- a corner ``--submit-only`` payload, one job or
    sharded, or a deck-list ``--dry-run`` report (issue #9040): the config's
    pre-launch ``warn`` results alone, in report order, with the fields a
    corner dry-run reports. Empty when there is none, so a document with
    nothing to report keeps its exact shape."""
    diagnostics = config.prelaunch_diagnostics()
    return {"diagnostics": list(diagnostics)} if diagnostics else {}


def print_dry_run_plan_line(report: dict[str, Any]) -> None:
    """The ``--format text`` shard plan (issue #5674): the unit count and
    the planned job count, read from the report's ``job_ceiling``
    assessment. No-op when none was made (non-batch backend,
    command-list request, unresolvable batch configuration), and for a deck
    list: its assessment sizes the whole job as one unit (issue #10488), so
    the counts here would misstate the list."""
    ceiling = report.get("job_ceiling")
    if not ceiling or report.get("mode") == "decks":
        return
    jobs = ceiling.get("effective_hosts", 1)
    units = ceiling["unit_count"]
    print(
        f"  batch plan: {units} unit(s) in {jobs} job(s) of at most "
        f"{(units + jobs - 1) // jobs} unit(s) each (bound "
        f"{ceiling['job_bound_s']:g}s of the "
        f"{ceiling['max_job_seconds']:g}s ceiling)"
    )


def preflight_batch_request(
    request_path: str,
    *,
    dry_run: bool = False,
    attach_job_id: str | None = None,
    plan_out: dict[str, Any] | None = None,
    **overrides: Any,
) -> dict[str, Any]:
    """Side-effect-free ceiling / split check for one ``backend: batch`` request
    (issue #4972): resolve it exactly as a real run would (CLI overrides
    included), then run the same :func:`plan_batch_job` the submit path runs,
    before any S3 write. Raises :class:`SimError` with the submit path's own
    code; returns the job-ceiling assessment otherwise. ``overrides`` are the
    :func:`~klayout_tools.sim.run_sim` keyword options. The member's resolved
    ``remote.hosts`` (its own, or ``--hosts``) sizes the assessed job: its
    largest shard, not the whole request as one job (issue #8011). Dry runs
    and attaches skip the environment default for launch capacity waits.
    When supplied, ``plan_out`` receives the set member's unit/shard summary."""
    from . import sim_commands
    from .sim import (
        _prepare_sim_request,
        load_request,
        with_forwarded_max_workers,
        with_pdk_root_override,
    )
    from .sim_decks_batch import preflight_deck_member
    from .sim_request_overrides import (
        _with_capacity_wait_override,
        _with_max_units_override,
    )

    request = load_request(request_path)
    sim_errors.refuse_non_finite_preflight(request)  # issue #10405
    for_launch = not dry_run and attach_job_id is None
    if "decks" in request:
        # The effective pool is assessed, as the submit path stages it:
        # `run_deck_request` writes the CLI `--max-workers` into
        # `options.max_workers` before `plan_deck_job` reads it (issue #8457).
        # Without this the preflight assessed the JSON pool, so an override
        # in either direction passed or refused a member the submit would not.
        request = with_forwarded_max_workers(
            with_pdk_root_override(request, overrides.get("pdk_root")),
            "batch",
            overrides.get("max_workers"),
        )
        request = _with_capacity_wait_override(
            request, overrides.get("capacity_wait_s")
        )
        request = _with_max_units_override(request, overrides.get("max_units_per_job"))
        return preflight_deck_member(
            request,
            request_path,
            for_launch=for_launch,
            check_budget_ceiling=attach_job_id is None,
            plan_out=plan_out,
        )
    if sim_commands.COMMANDS_FIELD in request:
        # A command list occupies one job, with no ceiling assessment (#5317).
        # Only a launch selects a capacity-wait budget (#9930).
        if for_launch:
            _resolve_commands_capacity_wait(request)
        commands = request[sim_commands.COMMANDS_FIELD]
        if plan_out is not None and isinstance(commands, list) and commands:
            plan_out.update(unit_count=len(commands), shard_count=1, warnings=[])
        return {}
    # Prepare the corner grid from the request already loaded and expanded.
    resolved = _prepare_sim_request(
        request_path,
        request=request,
        artifacts_dir=overrides.get("artifacts_dir"),
        backend="batch",
        max_workers=overrides.get("max_workers"),
        hosts=overrides.get("hosts"),
        budget_s=overrides.get("budget_s"),
        resume=overrides.get("resume"),
        plot_dir=overrides.get("plot_dir"),
        fail_fast_probe=overrides.get("fail_fast_probe"),
        fail_on_diagnostic=overrides.get("fail_on_diagnostic"),
        max_units_per_job=overrides.get("max_units_per_job"),
        max_concurrent_jobs=overrides.get("max_concurrent_jobs"),
        capacity_wait_s=overrides.get("capacity_wait_s"),
        pdk_root=overrides.get("pdk_root"),
    )
    points = resolved.corner_points
    config = resolve_batch_config(
        resolved.request,
        corner_count=len(points),
        timeout_s=resolved.timeout_s,
        check_runner=False,
        for_launch=for_launch,
        check_budget_ceiling=attach_job_id is None,
    )
    job_ceiling, hosts = plan_batch_job(
        config,
        unit_count=len(points),
        timeout_s=resolved.timeout_s,
        request=resolved.request,
        quiet=True,
        hosts=resolved.hosts,
    )
    if plan_out is not None:
        warning = job_ceiling.get("warning")
        plan_out.update(
            unit_count=len(points),
            shard_count=hosts,
            warnings=[warning] if warning else [],
        )
    return job_ceiling


def _resolve_commands_capacity_wait(request: dict[str, Any]) -> CapacityWait:
    """The capacity-wait budget a command-list launch selects (issue #9930).

    ``sim_commands._run_batch`` resolves it inside :func:`resolve_batch_config`
    with no flag, since ``--wait-for-capacity`` does not apply to command
    lists: ``batch.capacity_wait_s``, else ``$KLT_BATCH_CAPACITY_WAIT_S``, else
    ``0``. This makes the same two calls, so the preflight and the launch
    refuse the same values, and only the value that gets selected."""
    batch_spec = request.get("batch") or {}
    return CapacityWait.resolve(
        batch_spec, resolve_capacity_wait_s(batch_spec), None, env=True
    )
