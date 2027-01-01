"""``--attach <job id>`` on a deck list: the request check that precedes any
change to the outdir (issue #9140), and the collection of that one job
(issue #3958).

Collecting a job (:func:`sim_decks_collect.collect`) installs its unit
trees under ``outdir``: it removes each of the request's unit directories
first, on every path -- a poll that times out and a failed job clear them
too. The request used to be compared with the job only after that, so one
shard of a split run, attached by its job id with the whole request, removed
its sibling shards' unit directories before failing. A job's own
``inputs/request.json`` names its decks before anything is polled: it is
read first (:func:`refuse_mismatched_job`), and a job submitted from another
deck list is refused with :data:`ATTACH_MISMATCH_CODE` while ``outdir`` is
still untouched. :func:`read_attached_report` checks the downloaded report
while its unit trees are still in the temporary collection directory.

Imports :mod:`sim_batch`, :mod:`sim_decks` and :mod:`sim_decks_collect` at
load time; :mod:`sim_decks_split` imports this module at load time.
"""

from __future__ import annotations

import json
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager, nullcontext
from dataclasses import dataclass, field
from functools import partial
from typing import Any

from . import (
    remote_transport,
    sim_batch,
    sim_batch_observer,
    sim_batch_plan,
    sim_decks,
    sim_decks_attach_files,
    sim_decks_collect,
    sim_decks_jobs,
    sim_decks_reattach,
)
from .sim_batch_cancel import terminal_or_cancelled
from .sim_decks_attach_files import ATTACH_MISMATCH_CODE as ATTACH_MISMATCH_CODE
from .sim_decks_batch import ClientTimestamps
from .sim_decks_shard_map import DeckShardManifest
from .sim_decks_split_failure import unfinished_report
from .sim_errors import SimError, request_options
from .sim_report_destination import enable_error_report, track_report_destination


def _require_matching_ids(job_id: str, ran: list[str], expected: list[str]) -> None:
    if ran != expected:
        raise SimError(
            f"batch job {job_id!r} ran decks {ran} but this request declares "
            f"{expected}: --attach needs the request the job was submitted from "
            "(refused before the output directory was modified)",
            code=ATTACH_MISMATCH_CODE,
        )


def _submitted_request(config: sim_batch.BatchConfig, job_id: str) -> dict[str, Any]:
    """The request ``job_id`` was submitted with: the job's own
    ``inputs/request.json``. Raises :class:`~klayout_tools.sim_batch.BatchError`
    when it cannot be read or is not a deck-list request."""
    inputs = f"{sim_batch.job_uri(config, job_id)}/inputs"
    result = sim_batch._run_checked(
        sim_batch._run_subprocess,
        sim_batch._aws_argv(
            config,
            "s3",
            "cp",
            f"{inputs}/{remote_transport.REMOTE_REQUEST_FILENAME}",
            "-",
        ),
        sim_batch._BATCH_AWS_TIMEOUT_S,
        "aws s3 cp (submitted request.json)",
        aws_transfer=True,
        redact=config.bucket,
    )
    try:
        document = json.loads(result.stdout)
    except ValueError as exc:
        raise sim_batch.BatchError(
            f"the request submitted with job {job_id!r} is not valid JSON: {exc}"
        ) from exc
    decks = document.get(sim_decks.DECKS_FIELD) if isinstance(document, dict) else None
    if not isinstance(decks, list) or not all(
        isinstance(deck, dict) and isinstance(deck.get("id"), str) for deck in decks
    ):
        raise sim_batch.BatchError(
            f"batch job {job_id!r} was not submitted from a deck-list request"
        )
    return document


def refuse_mismatched_job(
    config: sim_batch.BatchConfig, job_id: str, expected: list[str]
) -> dict[str, Any]:
    """Refuse ``job_id`` unless it was submitted with exactly the decks
    ``expected``, in order, before it is polled. A job whose request cannot
    be read, or is not a deck-list request, raises
    :class:`~klayout_tools.sim_batch.BatchError` (the caller's ``batch
    backend failed``): a job that cannot say which decks it was submitted
    with is not attached either. Returns the job's own request."""
    document = _submitted_request(config, job_id)
    ran = [deck["id"] for deck in document[sim_decks.DECKS_FIELD]]
    _require_matching_ids(job_id, ran, expected)
    return document


def _with_submitted_init(
    worker_request: dict[str, Any], submitted: dict[str, Any]
) -> dict[str, Any]:
    """``worker_request`` declaring ``options.ngspice_init`` as the job was
    submitted with it. The local request may have been edited since, and the
    collected report's runner evidence describes the job (issue #11353)."""
    options = {**request_options(worker_request)}
    options.pop("ngspice_init", None)
    ran = request_options(submitted)
    if "ngspice_init" in ran:
        options["ngspice_init"] = ran["ngspice_init"]
    return {**worker_request, "options": options}


def read_attached_report(
    job_id: str, expected: list[str], local_dir: str
) -> dict[str, Any]:
    """Read the downloaded deck report and verify its IDs before installation."""
    report = sim_decks_collect.read_deck_report(local_dir)
    ran = [unit.get("id") for unit in report["units"]]
    _require_matching_ids(job_id, ran, expected)
    return report


def attach_single_job(
    request: dict[str, Any],
    worker_request: dict[str, Any],
    job_id: str,
    *,
    request_dir: str,
    outdir: str,
) -> dict[str, Any]:
    """``--attach <job_id>`` for a deck list (issue #3958): stage, upload and
    launch nothing; confirm the job exists and was submitted from this
    request, then poll and collect it exactly as a blocking run would. The
    request names the unit directories installed under ``outdir``, so a job
    submitted from another deck list is refused before it is polled
    (issue #9140), and its collected report is checked again. So is one
    submitted with other deck, input or include files than the local ones
    (issue #12422, :mod:`sim_decks_attach_files`). The request's
    own PDK policy grades the collected report (issue #9399): repeat
    ``--require-pdk-match`` at attach for a flag-only policy. Its init lines
    are not used: the job's own are (:func:`_with_submitted_init`). The
    pre-launch runner gates do not run (issue #11251): the job was submitted,
    so what it ran on is read from its own report."""
    units = worker_request[sim_decks.DECKS_FIELD]
    expected = [unit["id"] for unit in units]
    serial_worst_s = sim_batch_plan.deck_serial_worst_s(units)
    try:
        config = sim_batch.resolve_batch_config(
            request,
            corner_count=1,
            timeout_s=serial_worst_s,
            check_runner=False,
            check_budget_ceiling=False,
        )
        sim_batch.require_recorded_job(config, job_id)
        submitted = sim_batch._submitted_job_config(config, job_id)
        job_request = refuse_mismatched_job(submitted, job_id, expected)
        checks = sim_decks_attach_files.refuse_changed(
            request,
            submitted,
            job_id,
            job_request,
            request_dir=request_dir,
            outdir=outdir,
        )
        reader = partial(read_attached_report, job_id, expected)

        if not checks.pending:
            sim_decks_jobs.keep_reported_job(request, outdir)
            enable_error_report()
        with track_report_destination(None) if checks.pending else nullcontext():
            report = sim_decks_collect.collect(
                submitted,
                job_id,
                _with_submitted_init(worker_request, job_request),
                outdir=outdir,
                read_report=partial(checks.read_report, job_id, reader)
                if checks.pending
                else reader,
                policy=request,
            )
        if checks.pending:
            sim_decks_jobs.keep_reported_job(request, outdir)
            enable_error_report()
        sim_decks_reattach.settle_receipt(outdir, job_id, report)
        return checks.note_uncompared(report)
    except sim_batch.BatchError as exc:
        raise SimError(f"batch backend failed: {exc}", code=exc.code) from exc


def unfinished_shard(
    config: sim_batch.BatchConfig,
    manifest: DeckShardManifest | sim_batch._ShardManifest,
    entry: dict[str, Any],
    timestamps: ClientTimestamps,
    worker: dict[str, Any],
    outdir: str,
) -> tuple[dict[str, Any], str] | None:
    """Read one shard status for partial attach. Terminal jobs proceed to collection."""
    job_id = str(entry["job_id"])
    try:
        status = sim_batch._read_status(config, job_id, sim_batch._run_subprocess)
    except Exception:  # An unreadable status is "unknown".
        status = None
    # Record terminal IDs even when cancellation ends collection before polling.
    state = str((status or {}).get("state") or "unknown")
    on_state = sim_batch_observer.observed_state_hook(job_id)
    if state in sim_batch.BATCH_TERMINAL_STATES:
        timestamps.observe_terminal()
        if on_state is not None:
            on_state(state)
    terminal_or_cancelled(job_id, status or {})
    if (
        state in sim_batch.BATCH_WAITING_STATES
        or state in sim_batch.BATCH_TERMINAL_STATES
    ):
        # The worker ran. Even if collection fails, a submit retry must skip it.
        manifest.mark(entry["index"], "launched")
    elif entry.get("state") == "submitted":
        state = "unlaunched"
    if state in sim_batch.BATCH_TERMINAL_STATES:
        return None
    report = unfinished_report(config, job_id, worker, state, status, outdir=outdir)
    if state != "unlaunched":
        timestamps.add_to(report)
    return report, state


@dataclass
class StagedShards:
    """Hold exactly the trees and receipt updates that collection would install."""

    root: str
    checks: sim_decks_attach_files.Comparison
    units: list[dict[str, Any]] = field(default_factory=list)
    receipts: list[tuple[str, dict[str, Any]]] = field(default_factory=list)

    def publish(self, outdir: str) -> None:
        self.checks.refuse_differences()
        sim_decks._install_unit_trees(self.units, outdir=outdir, source_root=self.root)
        for job_id, report in self.receipts:
            sim_decks_reattach.settle_receipt(outdir, job_id, report)


@contextmanager
def collecting_shards(
    request: dict[str, Any],
    manifest: DeckShardManifest,
    slices: list[list[str]],
    *,
    request_dir: str,
    outdir: str,
) -> Iterator[StagedShards | None]:
    """Collect directly when uploads suffice. Otherwise delay all publication,
    including partial-state map updates and the CLI's implicit error report."""
    checks = sim_decks_attach_files.refuse_changed_shards(
        request, manifest, slices, request_dir=request_dir
    )
    if not checks.pending:
        yield None
        return
    with (
        tempfile.TemporaryDirectory(prefix="klt-attach-shards-") as root,
        manifest.defer_updates(),
        track_report_destination(None),
    ):
        staged = StagedShards(root, checks)
        try:
            yield staged
        except SimError:
            # A later transport error must not hide a proven mismatch.
            checks.refuse_differences()
            raise
        staged.publish(outdir)
    enable_error_report()
