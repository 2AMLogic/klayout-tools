"""Submit a deck-list job to the ``batch`` backend (2am's EDA fleet).

Split out of :mod:`sim_decks` when that module reached its per-file size
ceiling (``scripts/check_file_size_baseline.py``) as the capacity-wait
record was threaded through the submit (issue #9944), the way
:mod:`sim_decks_collect` and :mod:`sim_decks_resume` were. This module
imports :mod:`sim_decks` at load time; :mod:`sim_decks` imports it lazily,
inside the functions that use it, and :mod:`sim_decks_split` at load time.

**One submit.** :func:`_prepare_decks_batch` resolves the launch config,
assesses the deck ceiling and builds the job spec around
:func:`sim_decks._deck_batch_command`; a ``--dry-run`` and every slice of a
split run go through it too, and :func:`dry_run_fields` is what the dry-run
report adds on top of that preflight. :func:`_run_decks_batch` submits,
launches and
collects the one job under the request's PDK policy (issue #9399), handing
:func:`sim_decks_collect.collect` what :func:`sim_batch.launch_job` waited
through for capacity, so the report carries the same ``capacity_wait``
object a corner job does (issue #9944). :func:`_submit_decks_batch_only`
is the ``--submit-only`` leg (issue #3958).
"""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass
from typing import Any

from . import (
    remote_transport,
    sim_batch,
    sim_batch_async,
    sim_batch_plan,
    sim_batch_verified_input,
    sim_decks,
    sim_decks_resume,
    sim_staging,
)
from .remote_launcher import ASSUMED_THREADS_PER_CORNER
from .sim_batch_knobs import dry_run_batch_fields
from .sim_decks import DECKS_FIELD
from .sim_errors import SimError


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
    dry_run: bool = False,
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
        for_launch=not dry_run,
    )
    sim_batch._assess_deck_support(request, config)
    job_ceiling = sim_batch_plan.plan_deck_job(config, units, request=request)
    expected = sim_decks_resume.tracked_source_digests()
    spec = sim_batch.BatchJobSpec(
        cmd=sim_decks._deck_batch_command(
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
            sim_batch.BatchJobInput(
                name=remote_transport.REMOTE_REQUEST_FILENAME,
                label="request",
                content=json.dumps(worker_request),
            ),
        ),
    )
    return config, spec, job_ceiling


def dry_run_fields(request: dict[str, Any], config: sim_batch.BatchConfig) -> dict:
    """The top-level fields a deck-list ``--dry-run --backend batch`` report
    adds once its batch preflight resolved: the pre-launch ``warn`` feature
    diagnostic, when there is one (#9040), and the ``batch`` object every
    dry run carries -- the resolved ``capacity`` (issue #10198) and an
    explicit launch limit, as the corner dry run reports them."""
    return sim_batch_plan.prelaunch_diagnostics_field(config) | {
        "batch": dry_run_batch_fields(request.get("batch") or {})
    }


def _run_decks_batch(
    request: dict[str, Any],
    files: list[sim_staging.StagedFile],
    worker_request: dict[str, Any],
    *,
    outdir: str,
    capacity_wait_flag: float | None = None,
) -> dict[str, Any]:
    """Submit one deck-list job and collect its report with the request's
    PDK policy (issue #9399). The report carries the launch's
    ``capacity_wait`` (issue #9944)."""
    from . import sim_decks_collect

    config, spec, job_ceiling = _prepare_decks_batch(
        request, files, worker_request, capacity_wait_flag=capacity_wait_flag
    )
    job_id = sim_batch.new_job_id()
    try:
        timestamps = ClientTimestamps(client_submitted_at=sim_batch._utc_now())
        sim_batch.submit_job(config, job_id, spec)
        observed = sim_batch.launch_job(config, job_id)
        timestamps.client_launched_at = sim_batch._utc_now()
        report = sim_decks_collect.collect(
            config,
            job_id,
            worker_request,
            outdir=outdir,
            timestamps=timestamps,
            prelaunch=config.feature_diagnostic,
            policy=request,
            capacity_wait=observed,
        )
        report["environment"]["remote"]["job_ceiling"] = job_ceiling
        return report
    except sim_batch.BatchError as exc:
        raise SimError(f"batch backend failed: {exc}", code=exc.code) from exc


def _submit_decks_batch_only(
    request: dict[str, Any],
    files: list[sim_staging.StagedFile],
    worker_request: dict[str, Any],
    *,
    artifacts_dir: str | None,
) -> dict[str, Any]:
    """``--submit-only`` for a deck list (issue #3958): upload and launch the
    one deck job and return its identity, ceiling assessment included (#8243).
    The payload carries the pre-launch ``warn`` feature diagnostic as a
    top-level ``diagnostics[]`` when there is one (issue #9032)."""
    try:
        config, spec, job_ceiling = _prepare_decks_batch(request, files, worker_request)
    except sim_batch.BatchError as exc:
        raise SimError(f"batch backend failed: {exc}", code=exc.code) from exc
    return sim_batch_async.launch_prepared_job(
        request=request,
        config=config,
        spec=spec,
        unit_count=len(worker_request[DECKS_FIELD]),
        job_ceiling=job_ceiling,
        artifacts_dir=artifacts_dir,
    ) | sim_batch_plan.prelaunch_diagnostics_field(config)
