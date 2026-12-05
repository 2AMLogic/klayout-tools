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

from .remote_transport import CommandRunner
from .sim_batch import (
    BatchConfig,
    _apply_job_split,
    _assess_deck_support,
    assess_job_ceiling,
    dry_run_runner_check,
    refuse_hosts_over_units,
    resolve_batch_config,
)
from .sim_batch_memory import assess_instance_memory, enforce_instance_memory


def deck_serial_worst_s(units: list[dict[str, Any]]) -> float:
    """Fully-serial worst case of a deck list: every unit's own ``timeout_s``,
    one after another. The single definition shared by the submit path
    (``sim_decks._prepare_decks_batch``), the attach path and the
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


def plan_batch_job(
    config: BatchConfig,
    *,
    unit_count: int,
    timeout_s: float,
    request: dict[str, Any] | None = None,
    quiet: bool = False,
    hosts: int = 1,
    runner: CommandRunner | None = None,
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
    ``effective_hosts`` annotation.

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
        job_ceiling["image_profile"] = config.image_profile or "sim"
        instance_memory = assess_instance_memory(
            config, request, runner=runner, quiet=quiet
        )
        if instance_memory is not None:
            job_ceiling["instance_memory"] = instance_memory
            enforce_instance_memory(instance_memory, quiet=quiet)
        return _apply_job_split(job_ceiling, config, hosts)


def plan_deck_job(
    config: BatchConfig,
    serial_worst_s: float,
    *,
    quiet: bool = False,
    request: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Assess a deck list's **one** batch job against the fleet's whole-job
    ceiling (issue #5337): :func:`plan_batch_job` with the job as a single
    unit whose timeout is :func:`deck_serial_worst_s`. The one definition the
    ``--batch-set`` preflight (:func:`_preflight_decks_request`) and the
    submit path (:func:`~klayout_tools.sim_decks._prepare_decks_batch`,
    issue #8243) share, so both refuse the same list; ``quiet`` only silences
    the stderr notices, as the preflight needs. ``request`` is passed through
    for the instance-memory assessment, as :func:`plan_batch_job` takes it."""
    job_ceiling, _hosts = plan_batch_job(
        config, unit_count=1, timeout_s=serial_worst_s, request=request, quiet=quiet
    )
    return job_ceiling


def plan_explicit_batch_fleet(
    request: dict[str, Any], *, unit_count: int, timeout_s: float, hosts: int
) -> tuple[BatchConfig, dict[str, Any], int]:
    """Resolve the launch config once and assess the outstanding shards."""
    refuse_hosts_over_units(hosts, unit_count)
    config = resolve_batch_config(request, corner_count=unit_count, timeout_s=timeout_s)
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
) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    """The batch half of ``klt sim --dry-run`` (issue #5674): the runner
    check (:func:`sim_batch.dry_run_runner_check`) followed by the same
    :func:`plan_batch_job` the submit path runs, so the dry run refuses what
    the submit refuses and the report can carry the assessment. Returns
    ``(feature_diagnostic, job_ceiling)``; the ceiling is ``None`` when the
    host has no resolvable batch configuration or the resume checkpoint
    already covers every unit. The plan is *not* quiet: the warn / serial-bound /
    split stderr notices are part of the submit behaviour the dry run
    mirrors (issue #4982), and this path is single-threaded, before any
    worker starts. ``hosts`` is the resolved ``remote.hosts`` (issue #8011),
    so a sharded request is assessed by its largest shard, as the
    ``--batch-set`` preflight and ``--submit-only`` assess it.
    """
    config_out: dict[str, BatchConfig] = {}
    diagnostic = dry_run_runner_check(
        request,
        corner_count=corner_count,
        timeout_s=timeout_s,
        runner_out=runner_out,
        config_out=config_out,
    )
    config = config_out.get("config")
    if not corner_count:  # A fully resumed request has no job to assess.
        return diagnostic, None
    if config is None:
        refuse_hosts_over_units(hosts, corner_count)
        return diagnostic, None
    job_ceiling, _hosts = plan_batch_job(
        config,
        unit_count=corner_count,
        timeout_s=timeout_s,
        hosts=hosts,
        request=request,
    )
    return diagnostic, job_ceiling


def print_dry_run_plan_line(report: dict[str, Any]) -> None:
    """The ``--format text`` shard plan (issue #5674): the unit count and
    the planned job count, read from the report's ``job_ceiling``
    assessment. No-op when none was made (non-batch backend, decks or
    command-list request, unresolvable batch configuration)."""
    ceiling = report.get("job_ceiling")
    if not ceiling:
        return
    jobs = ceiling.get("effective_hosts", 1)
    units = ceiling["unit_count"]
    print(
        f"  batch plan: {units} unit(s) in {jobs} job(s) of at most "
        f"{(units + jobs - 1) // jobs} unit(s) each (bound "
        f"{ceiling['job_bound_s']:g}s of the "
        f"{ceiling['max_job_seconds']:g}s ceiling)"
    )


def preflight_batch_request(request_path: str, **overrides: Any) -> dict[str, Any]:
    """Side-effect-free ceiling / split check for one ``backend: batch`` request
    (issue #4972): resolve it exactly as a real run would (CLI overrides
    included), then run the same :func:`plan_batch_job` the submit path runs,
    before any S3 write. Raises :class:`SimError` with the submit path's own
    code; returns the job-ceiling assessment otherwise. ``overrides`` are the
    :func:`~klayout_tools.sim.run_sim` keyword options. The member's resolved
    ``remote.hosts`` (its own, or ``--hosts``) sizes the assessed job: its
    largest shard, not the whole request as one job (issue #8011)."""
    from . import sim_commands
    from .sim import (
        _prepare_sim_request,
        load_request,
        with_forwarded_max_workers,
        with_pdk_root_override,
    )

    request = load_request(request_path)
    if "decks" in request:
        # The effective pool is assessed, as the submit path stages it:
        # `run_deck_request` writes the CLI `--max-workers` into
        # `options.max_workers` before `plan_deck_job` reads it (issue #8457).
        # Without this the preflight assessed the JSON pool, so an override
        # in either direction passed or refused a member the submit would not.
        return _preflight_decks_request(
            with_forwarded_max_workers(
                with_pdk_root_override(request, overrides.get("pdk_root")),
                "batch",
                overrides.get("max_workers"),
            ),
            request_path,
        )
    if sim_commands.COMMANDS_FIELD in request:
        # Command-list members (issue #5317) carry no corner grid: one command
        # list is one batch job, never sharded, so there is no ceiling to assess.
        return {}
    # Anything else is a corner request: `load_request` already guarantees
    # `netlist` (and `analysis`) are present, so no further shape check is needed.
    # The loaded request is handed to `_prepare_sim_request` so the file is
    # read and expanded once per preflight, never re-read.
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
    )
    job_ceiling, _hosts = plan_batch_job(
        config,
        unit_count=len(points),
        timeout_s=resolved.timeout_s,
        request=resolved.request,
        quiet=True,
        hosts=resolved.hosts,
    )
    return job_ceiling


def _preflight_decks_request(
    request: dict[str, Any], request_path: str
) -> dict[str, Any]:
    """Ceiling check for a ``decks[]`` member (issue #5337): a deck list is one
    batch job whose bound is the serial worst case of its units, sized exactly
    as :func:`~klayout_tools.sim_decks._prepare_decks_batch` sizes it, via the
    shared :func:`deck_serial_worst_s`, and runs the same image-support
    assessment the submit path does."""
    import os

    from . import sim_decks

    units = sim_decks.plan_deck_units(
        request,
        request_dir=os.path.dirname(os.path.abspath(request_path)),
        allow_worker_form=False,
    )
    serial_worst_s = deck_serial_worst_s(units)
    config = resolve_batch_config(
        request, corner_count=1, timeout_s=serial_worst_s, check_runner=False
    )
    _assess_deck_support(request, config)
    return plan_deck_job(config, serial_worst_s, quiet=True, request=request)
