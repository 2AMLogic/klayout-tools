"""Whether a recorded deck job may still be running, and what a look at the
fleet settles about a launch that timed out (issues #10665, #10669); split out
of :mod:`sim_decks_reattach` to keep it under its file-size ceiling.

Imports :mod:`sim_decks_jobs`, which loads :mod:`sim_decks`; so, like
:mod:`sim_decks_reattach`, it is imported only from inside that import chain.
"""

from __future__ import annotations

import os
from dataclasses import replace
from datetime import datetime, timezone

from . import (
    sim_batch,
    sim_batch_async,
    sim_batch_receipt,
    sim_decks_jobs,
)
from .sim_batch_launch_record import OUTCOME_UNKNOWN, instance_listed, launch_seen
from .sim_decks_jobs import RecordedJob

#: Map entry states of a job no launch was accepted for. ``failed`` is a shard
#: held back after a runner version refusal.
NEVER_LAUNCHED = ("pending", "submitted", "failed")


def listed(config: sim_batch.BatchConfig, job_id: str) -> bool:
    """Whether the fleet's inventory shows an instance for ``job_id``."""
    return instance_listed(config, job_id, sim_batch._run_subprocess) is True


def may_still_run(config: sim_batch.BatchConfig, job_id: str) -> bool:
    """Whether nothing shows that ``job_id`` has ended or is gone. A job with
    no ``job.json`` can still hold a running instance."""
    try:
        status = sim_batch._read_status(config, job_id, sim_batch._run_subprocess)
        if status is None:
            return sim_batch.job_exists(config, job_id) or listed(config, job_id)
    except sim_batch.BatchError:
        return True
    return status.get("state") not in sim_batch.BATCH_TERMINAL_STATES


def never_started(config: sim_batch.BatchConfig, job: RecordedJob) -> bool:
    """An unknown launch outcome, no listed instance, and no status for as long
    as a poll waits for a first one (issue #9100). Never a timed-out paid
    launch, which age alone does not settle."""
    started = job.entry.get("launch_started_at")
    if job.entry.get("allocation_confirmed") is True or job.unconfirmed:
        return False  # it got an instance, or may still get one
    if job.entry["state"] != "launching" or not isinstance(started, str):
        return False
    age = datetime.now(timezone.utc) - datetime.fromisoformat(started)
    return (
        age.total_seconds() >= sim_batch._BATCH_PROVISION_SLACK_S
        and not listed(config, job.job_id)
        and sim_batch_async._job_head(
            config, job.job_id, sim_batch._run_subprocess, "status.json"
        )
        is None
    )


def occupies_slot(config: sim_batch.BatchConfig, job: RecordedJob) -> bool:
    """Whether a recorded job may still be running, whatever its results are
    worth. A location that cannot be checked counts as running."""
    if job.entry["state"] in NEVER_LAUNCHED:
        return False
    if job.reported and None not in job.inputs.values():
        return False
    try:
        sim_decks_jobs.verify_location(config, job)
        if never_started(config, job):
            return False
    except sim_batch.BatchError:
        return True
    return may_still_run(config, job.job_id)


def confirm_launch(
    outdir: str, job: RecordedJob, manifest: sim_batch._ShardManifest | None
) -> RecordedJob:
    """Record in the shard map or receipt that a timed-out launch was made, so
    that the ordinary rules apply to the job from here on."""
    index = job.entry["index"]
    if manifest is not None:
        manifest.mark(index, "allocated", job_id=job.job_id)
    facts = {"allocation_confirmed": True, OUTCOME_UNKNOWN: None}
    receipt = sim_batch_receipt._read_receipt(outdir)
    if receipt is not None and receipt.get("job_id") == job.job_id:
        sim_batch._write_batch_receipt(
            os.path.join(outdir, sim_batch.BATCH_RECEIPT_FILENAME),
            {**receipt, **facts, "launch_state": "launched"},
        )
    return replace(job, entry={**job.entry, **facts, "state": "launched"})


def reconcile_launch(
    config: sim_batch.BatchConfig, outdir: str, job: RecordedJob
) -> RecordedJob:
    """``job`` with a timed-out launch confirmed, when the inventory or its
    status shows it. One look: nothing waits or launches."""
    if not launch_seen(config, job.job_id, sim_batch._run_subprocess):
        return job
    return confirm_launch(outdir, job, job.manifest)
