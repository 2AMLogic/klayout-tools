"""Collect a batch deck-list job and grade its worker's PDK revision stamp.

Split out of :mod:`sim_decks` when that module reached its per-file size
ceiling (``scripts/check_file_size_baseline.py``, issue #2766), the way
:mod:`sim_decks_resume` was. :mod:`sim_decks` imports this module lazily,
inside the functions that use it; :mod:`sim_decks_split` and
:mod:`sim_decks_attach` import it at load time, and it imports
:mod:`sim_decks` at load time.

**Collection.** :func:`collect` polls one job and returns its deck report:
the worker's own report with ``environment.remote`` filled in, a recovered
report when the job failed but left a usable one (:func:`recover_failed`),
or a synthesized one naming the failure on every unit -- over which a job
killed at its ceiling keeps the decks whose completion record verifies
(:mod:`sim_decks_recovery`, issue #9412), and which carries, flagged
partial, whatever streams a unit still running had printed when the runner
died (issue #10199). A job the client gave up on while ``interrupted`` gets
the same partial streams from one best-effort download
(:func:`unpolled_report`).
:func:`read_deck_report` refuses a collected ``report.json`` that is not a
deck-list report. Unit trees are installed through
:func:`sim_decks._install_unit_trees`, and the pool and request-feature
diagnostics are attached exactly as before the move. A job the reporting
client launched also carries its ``capacity_wait`` (issue #9944): the same
``{requested_s, source, waited_s, attempts}`` object a corner job reports
(#9729), built by
:func:`~klayout_tools.sim_batch_capacity.capacity_wait_field` from what
:func:`~klayout_tools.sim_batch.launch_job` waited through.

**PDK revision gate (issue #9399).** ``options.require_pdk_match`` /
``--require-pdk-match`` on a batch ``decks[]`` request grades each collected
report against the PDK revision its worker read, reusing the corner path's
comparison (:func:`sim_batch._read_job_identity`) and diagnostic codes
(``pdk_stamp_mismatch`` / ``pdk_stamp_not_comparable``, issue #3462). The
policy is the submitter's and never travels in the uploaded worker document
(:func:`sim_decks_staging.worker_options` ships an allowlist), so the
collector re-attaches it (:func:`grading_request`) for the two reads that
need it: ``_read_job_identity`` -- which marks the comparison ``required``
and downgrades an image-only stamp (issue #7981) -- and :func:`grade`.
:func:`attach_shard_stamps` keeps every slice's stamp on a split report,
under ``remote`` on each shard the slice's own ``environment.remote``
block (issue #10200), and the ``capacity_wait`` of each slice whose launch
is known to the reporting client or recorded in the map (issue #9944).

**Launch configuration (issue #9908).** The worker's deck report records
the thread pin and the init klt generated for it
(:mod:`sim_decks_launch`); the collector reads both from the collected
report, the way a corner job does, into
``environment.remote.worker_environment.threads_per_worker`` /
``.ngspice_init`` -- for a failed job that still left a usable report too,
each slice of a split run beside its ``unit_ids``, and for a job that left
no report from the launch block of the pool record the worker wrote before
its first unit (issue #11552). Without either (an older runner) both stay
``None``: the client's own request is never the fallback.
"""

from __future__ import annotations

import copy
import os
import tempfile
from collections.abc import Callable
from typing import Any

from . import (
    sim_batch,
    sim_batch_pdk,
    sim_batch_transport,
    sim_decks,
    sim_decks_pool,
    sim_decks_pool_width,
    sim_decks_recovery,
    sim_decks_resume,
)
from .sim_batch_capacity import CapacityWaitObserved
from .sim_batch_contract import BATCH_JOB_CANCELLED_CODE
from .sim_batch_launch_fields import annotate as _annotate_capacity
from .sim_decks_batch import ClientTimestamps
from .sim_errors import request_options
from .sim_exit_reason import failed_job_detail

#: What a report without a collected worker capture grades as: no observed
#: stamp, so nothing to compare.
_UNKNOWN_WORKER: dict[str, Any] = {
    "pdk": None,
    "pdk_stamp_comparison": {
        "status": "not_comparable",
        "reason": "worker_stamp_unavailable",
    },
}


def read_deck_report(local_dir: str) -> dict[str, Any]:
    """Read a collected ``report.json`` and require it to be a deck-list
    report (a corner report in this slot would mean the runner ran
    something else entirely -- refuse rather than misreport)."""
    report = sim_batch.read_collected_report(local_dir)
    if report.get("mode") != sim_decks.DECK_MODE or not isinstance(
        report.get("units"), list
    ):
        raise sim_batch.BatchError(
            f"collected {sim_batch.BATCH_REPORT_FILENAME} is not a deck-list "
            "report -- is the fleet runner's klt new enough to know "
            "deck-list requests?"
        )
    return report


def grading_request(
    worker_request: dict[str, Any], policy: dict[str, Any] | None
) -> dict[str, Any]:
    """``worker_request`` as the collector grades it: the staged deck layout
    (whose ``includes``/``inputs`` classify an image-only stamp, issue
    #7981), plus ``options.require_pdk_match`` from the submitter's
    ``policy`` request -- the one field the uploaded worker document never
    carries. ``None``, or a policy that does not require the check, leaves
    the worker request as it is."""
    if policy is None or not sim_batch_pdk.require_pdk_match_requested(policy):
        return worker_request
    return {
        **worker_request,
        "options": {**request_options(worker_request), "require_pdk_match": True},
    }


def grade(report: dict[str, Any], request: dict[str, Any]) -> dict[str, Any]:
    """Fail every unit of a collected deck report whose worker did not pass
    a required PDK revision check (issue #9399), in place.

    A matching stamp leaves the units' own verdicts alone -- a simulation
    error stays that error. Anything else marks each unit ``error`` with the
    corner path's diagnostic (``pdk_stamp_mismatch`` for a proven different
    revision, ``pdk_stamp_not_comparable`` for missing or unusable evidence),
    the message naming the observed and expected stamps, beside whatever the
    engine reported; the streams stay evidence of what ran. The report is
    recounted. Advisory -- a no-op -- when the check is not required."""
    if not sim_batch_pdk.require_pdk_match_requested(request):
        return report
    remote = report.setdefault("environment", {}).setdefault("remote", {})
    worker = remote.get("worker_environment")
    if worker is None:
        worker = remote["worker_environment"] = copy.deepcopy(_UNKNOWN_WORKER)
    comparison = worker["pdk_stamp_comparison"]
    if comparison["status"] == "match":
        return report
    code = (
        "pdk_stamp_mismatch"
        if comparison["status"] == "mismatch"
        else "pdk_stamp_not_comparable"
    )
    message = sim_batch_pdk.failure_message(
        worker, sim_batch_pdk._client_pdk_stamp(request)
    )
    for unit in report["units"]:
        unit["status"] = "error"
        unit.setdefault("diagnostics", []).append(
            {"severity": "error", "code": code, "message": message}
        )
    sim_decks_resume._recount(report)
    return report


def attach_shard_stamps(
    shards: list[dict[str, Any]], reports: list[dict[str, Any]]
) -> None:
    """Keep, on each shard summary of a split deck report, the stamp and
    comparison of the worker that ran it (issue #9399): the merge rebuilds
    ``environment.remote`` from the summaries and would otherwise drop every
    slice's ``worker_environment``. ``shards`` and ``reports`` are the run's
    per-slice summaries and reports, in one order. A shard whose worker was
    not collected (failed, held back, unfinished) keeps ``None`` for both.
    A shard whose report carries a unit-recovery record (issue #9412) keeps
    that too, for the same reason, as one whose launch this client made
    keeps its ``capacity_wait`` (issue #9944); a shard without one -- held
    back, never launched, or collected by ``--attach`` -- gets no key. The
    worker's launch configuration, ``threads_per_worker`` and
    ``ngspice_init`` (issue #9908), is copied the same way and is ``None``
    without a collected report: one shard may pin where another did not, so
    the merged report has no single value and keeps each shard's own. The
    capacity each shard's job was selected for (issue #10198) -- the
    persisted one under ``--attach`` -- is copied the same way, ``None``
    for a shard whose job left no environment.
    Under ``remote`` each shard keeps its whole ``environment.remote``
    block, as the client that collected the job assembled it (issue #10200):
    instance type, elapsed seconds, runner identity, ``worker_environment``
    and the launch facts the map recorded -- each of the last two ``None``
    when unknown or nothing was collected. The merge keeps one ``remote``
    for the run and would otherwise drop every slice's own. Each shard's
    observed pool width is kept the same way (issue #10710)."""
    for shard, report in zip(shards, reports, strict=True):
        remote = (report.get("environment") or {}).get("remote") or {}
        worker = remote.get("worker_environment") or {}
        shard["worker_pdk"] = worker.get("pdk")
        shard["pdk_stamp_comparison"] = worker.get("pdk_stamp_comparison")
        shard["threads_per_worker"] = worker.get("threads_per_worker")
        shard["ngspice_init"] = worker.get("ngspice_init")
        shard["max_workers"] = (report.get("environment") or {}).get("max_workers")
        shard["capacity"] = remote.get("capacity")
        if "capacity_wait" in remote:
            shard["capacity_wait"] = remote["capacity_wait"]
        recovery = remote.get(sim_decks_recovery.UNIT_RECOVERY_KEY)
        if recovery:
            shard[sim_decks_recovery.UNIT_RECOVERY_KEY] = recovery
        # Always there, ``None`` when unknown: ``job_ceiling`` when the submit
        # recorded no assessment for the shard, ``worker_environment`` when
        # the job's outputs were not collected.
        shard["remote"] = {
            **remote,
            "job_ceiling": remote.get("job_ceiling"),
            "worker_environment": remote.get("worker_environment"),
        }


def recover_failed(
    config: sim_batch.BatchConfig,
    job_id: str,
    worker_request: dict[str, Any],
    status: dict[str, Any],
    *,
    outdir: str,
    read_report: Callable[[str], dict[str, Any]],
    capacity_wait: CapacityWaitObserved | None = None,
) -> dict[str, Any]:
    """Download outputs once. A usable deck report and its unit trees take
    precedence over the job's failure state; that report is graded under the
    client's PDK policy before it is returned. An attach mismatch propagates
    before installation. Without a usable report, clear stale unit trees and
    report the job failure with any recovered runner diagnostic -- a job
    killed at its ceiling keeps first the units whose completion record
    verifies (issue #9412), graded the same way, and every other unit keeps
    whatever streams the upload holds of it, flagged partial (issue #10199).
    ``capacity_wait`` is what the submitting launch waited through; ``None``
    omits the key. The worker's launch configuration (issue #9908) is read
    from the deck report it left, and -- when it left none -- from the pool
    record's launch block, which the worker wrote before its first unit
    (issue #11552); both stay unknown without that evidence. The worker's
    pool block is recovered from its record (issue #10710)."""
    units = worker_request[sim_decks.DECKS_FIELD]
    state = str(status.get("state") or "")
    code = "batch_job_timeout" if state == "timeout" else "batch_job_failed"
    detail = failed_job_detail(status)
    base_message = f"batch job {job_id} finished {state!r}" + (
        f" ({detail})" if detail else ""
    )
    runner_error: dict[str, Any] | None = None
    note: str | None = None
    recovered: dict[int, dict[str, Any]] = {}
    partial: dict[int, list[str]] = {}
    pool: dict[str, Any] | None = None
    not_installed: str | None = None
    environment: dict[str, Any] = {
        **sim_batch.batch_environment(config, job_id, status),
        **sim_batch._read_job_identity(None),
        **sim_batch.capacity_wait_field(config, capacity_wait),
    }
    try:
        with tempfile.TemporaryDirectory(prefix="klt-batch-outputs-") as collected:
            sim_batch.collect_outputs(config, job_id, collected)
            sim_decks_resume.stamp_units(units, collected, worker_request)
            report: dict[str, Any] | None = None
            try:
                report = read_report(collected)
            except sim_batch.BatchError:
                # Not a deck report: the preflight (or klt itself) writes
                # its klt error envelope to report.json, so classify that
                # before falling back to the stderr tee.
                try:
                    kind, runner_error = sim_batch.classify_collected_report(
                        sim_batch.read_collected_report(collected)
                    )
                except sim_batch.BatchError:
                    kind = "unusable"
                if kind != "error":
                    runner_error = None
            # The worker's launch configuration is read from its deck report
            # (issue #9908); a job that left none keeps it unknown.
            environment.update(
                sim_batch._read_job_identity(collected, worker_request, report=report)
            )
            if report is not None:
                sim_decks._install_unit_trees(
                    units,
                    outdir=outdir,
                    source_root=os.path.join(
                        collected, sim_batch.BATCH_ARTIFACTS_DIRNAME
                    ),
                )
                report.setdefault("environment", {})["remote"] = environment
                return grade(report, worker_request)
            if runner_error is None:
                runner_error, note = sim_batch.read_stderr_envelope(collected)
            recovered, partial, not_installed = (
                sim_decks_recovery.recover_failed_job_units(
                    units, state=state, collected=collected, outdir=outdir
                )
            )
            pool = sim_decks_pool_width.read_pool_record(collected, units)
            # With no report, the launch block of the same record is the
            # worker's evidence (issue #11552); a report above took precedence.
            environment["worker_environment"].update(
                sim_decks_pool_width.read_launch_record(collected, units)
            )
    except (sim_batch.BatchError, OSError) as exc:
        note = str(exc)
        recovered, partial = {}, {}
        sim_decks._install_unit_trees(units, outdir=outdir, source_root=None)
    message = sim_decks_recovery.failure_message(
        base_message, runner_error, note, not_installed
    )
    report = sim_decks_recovery.recovered_report(
        worker_request,
        recovered,
        code=code,
        base_message=base_message,
        message=message,
        environment=environment,
        runner_code=(runner_error or {}).get("code"),
        partial=partial,
        pool=pool,
    )
    # A recovered report is a collected one, so the client's PDK policy grades
    # it like any other (issue #9399); the all-units fallback stays as it was.
    return grade(report, worker_request) if recovered else report


def unpolled_report(
    config: sim_batch.BatchConfig,
    job_id: str,
    exc: sim_batch.BatchPollTimeout,
    worker_request: dict[str, Any],
    *,
    outdir: str,
    capacity_wait: CapacityWaitObserved | None,
    read_report: Callable[[str], dict[str, Any]] = read_deck_report,
) -> dict[str, Any]:
    """The report of a job the client stopped polling (``exc``). A plain
    poll-budget overrun on a job that is still running collects nothing,
    exactly as before. A job that stayed ``interrupted`` past its grace
    (:class:`~klayout_tools.sim_batch.BatchJobInterrupted`, a Spot reclaim)
    gets one best-effort download of whatever the harness uploaded: every
    unit directory is cleared, the streams each declared unit left are
    installed and flagged partial on that unit, with the job's failure --
    which names the streams, and whatever could not be recovered -- still its
    only verdict (issue #10199). A deck report in that download goes to
    ``read_report`` first, so attach's ID check precedes any change to
    ``outdir``. No completion record is consulted, so a unit that finished is
    not reported as finished: the fleet may re-launch the job, and this is a
    snapshot of evidence, not a result."""
    units = worker_request[sim_decks.DECKS_FIELD]
    reclaimed = exc if isinstance(exc, sim_batch.BatchJobInterrupted) else None
    code = "batch_job_interrupted" if reclaimed else "batch_poll_timeout"
    partial: dict[int, list[str]] = {}
    note: str | None = None
    if reclaimed:
        partial, note = sim_decks_recovery.recover_interrupted_streams(
            units,
            config=config,
            job_id=job_id,
            outdir=outdir,
            read_report=read_report,
        )
    else:
        sim_decks._install_unit_trees(units, outdir=outdir, source_root=None)
    report = sim_decks._synthesized_deck_report(
        worker_request,
        code=code,
        message=str(exc) + (f" [output recovery: {note}]" if note else ""),
        outdir=outdir,
        environment={
            **sim_batch._batch_job_environment(config, job_id),
            "region": config.region,
            "state": exc.last_state,
            **(
                {"interrupted_s": round(reclaimed.interrupted_s, 1)}
                if reclaimed
                else {}
            ),
            **sim_batch.capacity_wait_field(config, capacity_wait),
        },
    )
    if partial:
        sim_decks_recovery.note_recovery(
            report,
            {},
            partial,
            code=code,
            base_message=f"batch job {job_id} stayed 'interrupted'",
        )
    return report


def collect(
    config: sim_batch.BatchConfig,
    job_id: str,
    worker_request: dict[str, Any],
    *,
    outdir: str,
    timestamps: ClientTimestamps | None = None,
    prelaunch: dict[str, Any] | None = None,
    prelaunch_init: dict[str, Any] | None = None,
    prelaunch_minimum: dict[str, Any] | None = None,
    read_report: Callable[[str], dict[str, Any]] = read_deck_report,
    policy: dict[str, Any] | None = None,
    capacity_wait: CapacityWaitObserved | None = None,
    shard_map: str | None = None,
    sleep: Callable[[float], None] | None = None,
) -> dict[str, Any]:
    """Poll and collect a deck job. Transport errors raise ``BatchError``.
    Failed or timed-out jobs return a recovered or synthesized report; one
    the client stopped polling returns the unrun report every unit of
    the job's state -- with the partial streams of a Spot-reclaimed one
    (:func:`unpolled_report`). Submits pass their pre-launch diagnostics
    (``prelaunch``; ``prelaunch_minimum``, the minimum-pin warning, issue
    #11264; ``prelaunch_init``, issue #11353); single-job attaches supply a
    reader that checks deck IDs before installing artifacts.

    ``policy`` is the submitter's request: its ``options.require_pdk_match``
    (with ``models.pdk_expect``) grades every collected report (issue #9399)
    -- see :func:`grading_request`. ``None`` leaves the worker's stamp
    comparison advisory.

    ``capacity_wait`` (issue #9944) is what the submitting launch waited
    through, reported as ``environment.remote.capacity_wait`` whichever way
    the job ended; ``None`` (a job this client only collected) omits the
    key, as it does for a corner job. The worker's launch configuration
    (issue #9908) reaches ``environment.remote.worker_environment`` from the
    collected report. A job selected for on-demand capacity that its status
    observed on Spot is reported once collected (issue #10282). For a split
    run, the merge compares the capacity of each slice."""
    units = worker_request[sim_decks.DECKS_FIELD]
    timestamps = timestamps or ClientTimestamps()
    # The policy rides beside the staged layout, never inside the upload.
    grading = grading_request(worker_request, policy)
    waits: dict[str, Any] = {} if sleep is None else {"sleep": sleep}
    try:
        status = sim_batch.poll_status(config, job_id, **waits)
    except sim_batch.BatchPollTimeout as exc:
        report = unpolled_report(
            config,
            job_id,
            exc,
            worker_request,
            outdir=outdir,
            capacity_wait=capacity_wait,
            read_report=read_report,
        )
        timestamps.add_to(report)
        sim_decks_pool.hoist_batch_diagnostics(
            report, prelaunch, prelaunch_minimum=prelaunch_minimum
        )
        return report
    except sim_batch.BatchError as exc:
        if exc.code == BATCH_JOB_CANCELLED_CODE:
            timestamps.observe_terminal()
        raise
    timestamps.observe_terminal()
    if status.get("state") != "done" and (
        sim_batch.status_exit_code(status)
        not in sim_batch._BATCH_SIM_SUCCESS_EXIT_CODES
    ):
        report = recover_failed(
            config,
            job_id,
            grading,
            status,
            outdir=outdir,
            read_report=read_report,
            capacity_wait=capacity_wait,
        )
    else:
        with tempfile.TemporaryDirectory(prefix="klt-batch-outputs-") as collected:
            with sim_batch_transport.collecting_outputs(
                job_id, status.get("state"), shard_map or job_id
            ):
                sim_batch.collect_outputs(config, job_id, collected)
            timestamps.client_collected_at = sim_batch._utc_now()
            report = read_report(collected)
            sim_decks_resume.stamp_units(units, collected, grading)
            environment = {
                **sim_batch.batch_environment(config, job_id, status),
                **sim_batch._read_job_identity(collected, grading, report=report),
                **sim_batch.capacity_wait_field(config, capacity_wait),
            }
            sim_decks._install_unit_trees(
                units,
                outdir=outdir,
                source_root=os.path.join(collected, sim_batch.BATCH_ARTIFACTS_DIRNAME),
            )
        report["backend"] = "batch"
        report.setdefault("environment", {})["remote"] = environment
        grade(report, grading)
    timestamps.add_to(report)
    report["outdir"] = os.path.abspath(outdir)
    sim_decks_pool.annotate_pool(report, worker_request)
    sim_decks_pool.hoist_batch_diagnostics(
        report, prelaunch, prelaunch_init, grading, prelaunch_minimum=prelaunch_minimum
    )
    if shard_map is None:
        _annotate_capacity(report)
    return report
