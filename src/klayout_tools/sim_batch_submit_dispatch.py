"""Launch the shards of a corner ``--submit-only``, and report what it left over.

A published plan is walked by as many threads as this process runs launchers at
once (issue #12300), so a grid takes about ``shards / limit`` launch times to
submit instead of one per shard. The refusal for the shards a submit did not
launch is shared with the split deck-list submit."""

from __future__ import annotations

import threading
from collections.abc import Callable, Mapping
from functools import partial
from typing import Any

from . import remote_transport, sim_batch, sim_batch_launch, sim_batch_transport
from . import sim_batch_launch_process as launch_process
from .sim_batch_contract_spec import BatchJobSpec
from .sim_batch_refusal import (
    BatchLaunchUnknown,
    SplitSubmitUnconfirmed,
    unfinished_shard_cause,
)
from .sim_corner_point import CornerPoint
from .sim_errors import SimError


def dispatch_width() -> int:
    """How many shards a corner ``--submit-only`` uploads and launches at once:
    this process's launch limit."""
    return sim_batch_launch.launch_limit()


def dispatch_corner_shards(
    config: sim_batch.BatchConfig,
    manifest: sim_batch._ShardManifest,
    shards: list[list[CornerPoint]],
    uploads: dict[int, tuple[BatchJobSpec, str]],
    runner: remote_transport.CommandRunner | None = None,
) -> None:
    """Upload and launch every ``pending`` or ``submitted`` shard of a published
    plan, :func:`dispatch_width` at a time, taken in plan order. The launch gate
    still bounds the launcher commands and runs them one at a time after a
    capacity refusal.

    Each shard records ``launching`` in the map before its own paid command.
    Once one shard fails no further shard starts; those already started settle.
    A SIGINT or SIGTERM stops the running launchers and starts no other. Returns
    only when every shard is launched or collected, and otherwise raises for all
    of the rest (:func:`refuse_unfinished`). A ``launching`` shard an earlier
    submit left is not launched again and counts as unfinished."""
    eligible = [
        entry
        for entry in manifest._merged_entries()
        if entry.get("state") in ("pending", "submitted")
    ]
    errors: dict[int, sim_batch.BatchError | SimError] = {}
    if eligible:
        failed = threading.Event()
        # The event is never set: a handled signal's stop latch ends the wait.
        sleep = sim_batch._abortable_sleep(threading.Event())

        def launch(entry: dict[str, Any]) -> None:
            index = int(entry["index"])
            if failed.is_set() and not launch_process.stop_requested():
                return
            try:
                _launch_shard(config, manifest, shards, uploads, entry, sleep, runner)
            except (sim_batch.BatchError, SimError) as exc:
                errors[index] = exc
                failed.set()
            except BaseException:
                failed.set()
                raise

        launch_process.stoppable_map(launch, eligible, dispatch_width())
    refuse_unfinished(manifest, errors, units="corners")


def _launch_shard(
    config: sim_batch.BatchConfig,
    manifest: sim_batch._ShardManifest,
    shards: list[list[CornerPoint]],
    uploads: dict[int, tuple[BatchJobSpec, str]],
    entry: dict[str, Any],
    sleep: Callable[[float], None],
    runner: remote_transport.CommandRunner | None,
) -> None:
    index, job_id = int(entry["index"]), str(entry["job_id"])
    launch_process.refuse_if_stopped(job_id)
    with sim_batch_transport.scope_sharded_metadata_env():
        if entry["state"] == "pending":
            if index in uploads:
                spec, root = uploads[index]
                sim_batch.submit_job(
                    config,
                    job_id,
                    spec,
                    runner=runner,
                    staged_inputs_root=root,
                    unit_count=len(shards[index]),
                    shard=(index, len(shards)),
                    units_sha256=sim_batch._units_digest(shards[index]),
                )
            manifest.mark(index, "submitted")
        launch_process.interruptible(sim_batch.launch_job)(
            config,
            job_id,
            runner=runner,
            sleep=sleep,
            on_phase=partial(manifest.mark, index),
        )
    manifest.mark(index, "launched")


def refuse_unfinished(
    manifest: sim_batch._ShardManifest,
    errors: Mapping[int, sim_batch.BatchError | SimError | None],
    *,
    units: str,
) -> None:
    """Called once every launch has settled: raise, naming each shard this
    ``--submit-only`` did not leave launched, in stable shard order. ``errors``
    holds each failed shard's error by index; ``units`` (``"corners"`` or
    ``"decks"``) words the recovery of an unconfirmed launch."""
    failures = []
    causes = []
    unconfirmed = []
    for entry in manifest._merged_entries():
        error = errors.get(entry["index"])
        state = entry.get("state") or "launched"
        if state in ("launched", "collected") and error is None:
            continue
        error = unfinished_shard_cause(error, state, entry["job_id"], manifest.path)
        if state == "launching":
            unconfirmed.append(entry["job_id"])
        reason = "launch outcome unknown" if state == "launching" else state
        failures.append(
            f"shard {entry['index']} (job {entry['job_id']}): {reason}"
            + (f" ({error})" if error else "")
        )
        if error is not None:
            causes.append(error)
    if not failures:
        return
    # An unknown launch may still start, so it outranks a settled failure:
    # callers branch on the code and need that job's id.
    cause = min(causes, key=lambda e: not isinstance(e, BatchLaunchUnknown))
    code = cause.code or "batch_error"
    listed = "\n".join(failures)
    failure = f"--submit-only: {listed}\nShard map '{manifest.path}' retained."
    if unconfirmed:
        raise SplitSubmitUnconfirmed(
            failure, unconfirmed, manifest.path, code=code, units=units
        ) from cause
    raise SimError(
        f"{failure} Re-run the same --submit-only to retry eligible shards, "
        "or use --attach with --collect-partial.",
        code=code,
        carried=(manifest.path,),
    ) from cause
