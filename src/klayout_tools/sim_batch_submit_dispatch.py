"""Launch the shards of a corner ``--submit-only``, and report what it left over.

A published plan is walked by as many threads as this process runs launchers at
once (issue #12300), so a grid takes about ``shards / limit`` launch times to
submit instead of one per shard. The refusal for the shards a submit did not
launch is shared with the split deck-list submit."""

from __future__ import annotations

import os
import signal
import threading
from collections.abc import Callable, Mapping
from functools import partial
from typing import Any

from . import remote_transport, sim_batch, sim_batch_launch, sim_batch_transport
from . import sim_batch_launch_process as launch_process
from .sim_batch_contract import BATCH_INTERRUPTED_CODE
from .sim_batch_contract_spec import BatchJobSpec
from .sim_batch_refusal import (
    LAUNCH_UNKNOWN,
    RETRYABLE_LAUNCH_CODES,
    SplitSubmitUnconfirmed,
    unfinished_shard_cause,
)
from .sim_batch_transport import LAUNCH_LIMIT_EXHAUSTED
from .sim_corner_point import CornerPoint
from .sim_errors import SimError

#: Every state a shard map row is written in. A row without one is an older
#: map's launched shard.
_ROW_STATES = ("pending", "submitted", "launching", "launched", "collected")


def refuse_unknown_states(manifest: sim_batch._ShardManifest) -> None:
    """Refuse a map with a row in any other state, before anything is probed,
    uploaded or paid."""
    for entry in manifest.prior.values():
        state = entry.get("state") or "launched"
        if state not in _ROW_STATES:
            raise SimError(
                f"--submit-only: shard map {manifest.path}: shard "
                f"{entry.get('index')} (job {entry.get('job_id')}) has "
                f"unrecognized state {state!r}, so nothing was launched; restore "
                "the map, or use a distinct -o directory",
                code=sim_batch.BATCH_SHARD_MANIFEST_CODE,
            )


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
    A SIGINT or SIGTERM stops the running uploads and launchers and starts no
    other. A ``launching`` shard an earlier submit left is not launched again and
    counts as unfinished.

    Returns only when every shard is launched or collected, the map on disk says
    so and no signal was handled. Otherwise raises, for the unfinished shards
    first (:func:`refuse_unfinished`)."""
    eligible = [
        entry
        for entry in manifest._merged_entries()
        if entry.get("state") in ("pending", "submitted")
    ]
    errors: dict[int, sim_batch.BatchError | SimError] = {}
    signum: int | None = None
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

        with launch_process.stop_scope():
            launch_process.stoppable_map(launch, eligible, dispatch_width())
            # Read once the handlers are gone, so no handled signal is missed.
            signum = launch_process.stop_signum()
    if manifest.unsaved:
        manifest.flush()  # a write that failed once may succeed now
    refuse_unfinished(manifest, errors, units="corners")
    _refuse_unreported(manifest, signum)


def _refuse_unreported(manifest: sim_batch._ShardManifest, signum: int | None) -> None:
    """Every shard is launched: raise instead of returning a receipt the map on
    disk does not back, or one for a client that was told to stop."""
    if not manifest.unsaved and signum is None:
        return
    jobs = ", ".join(str(entry["job_id"]) for entry in manifest._merged_entries())
    if manifest.unsaved:
        failure = (
            f"every shard was launched, but the shard map {manifest.path} could "
            "not be written and may still record some as launching. Make "
            f"{os.path.dirname(manifest.path) or '.'} writable, with free space, "
            "then"
        )
        code = sim_batch.BATCH_SHARD_MANIFEST_CODE
    else:
        assert signum is not None
        failure = (
            f"client terminated by {signal.Signals(signum).name} after every "
            f"shard was launched; shard map '{manifest.path}' retained. To finish,"
        )
        code = BATCH_INTERRUPTED_CODE
    raise SimError(
        f"--submit-only: {failure} re-run the same --submit-only, which launches "
        "no job twice, or collect with --attach on the map. Launched job(s): "
        f"{jobs}.",
        code=code,
        carried=(manifest.path,),
    )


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
                # A stop ends the transfer; the row stays pending under its ID.
                with launch_process.stoppable_transfers(job_id):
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


def _submit_failure(
    causes: Mapping[str, sim_batch.BatchError | SimError], unconfirmed: list[str]
) -> tuple[sim_batch.BatchError | SimError, str]:
    """Select the cause and public code from failures in shard order."""
    if not unconfirmed:
        first = next(iter(causes.values()))
        return first, first.code or "batch_error"

    # Even an ordinary launcher error can leave a paid job outstanding.
    # Preserve an interruption, and distinguish exit 76, which launches nothing.
    for cause in causes.values():
        if cause.code == BATCH_INTERRUPTED_CODE:
            return cause, BATCH_INTERRUPTED_CODE
    first = causes[unconfirmed[0]]
    if all(causes[job].code == LAUNCH_LIMIT_EXHAUSTED for job in unconfirmed):
        return first, LAUNCH_LIMIT_EXHAUSTED
    return first, LAUNCH_UNKNOWN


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
    causes = {}
    unconfirmed = []
    launched = []
    for entry in manifest._merged_entries():
        error = errors.get(entry["index"])
        state = entry.get("state") or "launched"
        if state == "launched":
            launched.append(entry["job_id"])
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
            causes[entry["job_id"]] = error
    if not failures:
        return
    cause, code = _submit_failure(causes, unconfirmed)
    listed = "\n".join(failures)
    failure = f"--submit-only: {listed}\nShard map '{manifest.path}' retained."
    if unconfirmed:
        raise SplitSubmitUnconfirmed(
            failure, unconfirmed, manifest.path, code=code, units=units
        ) from cause
    details = None
    if launched and code in RETRYABLE_LAUNCH_CODES:
        details = {"launched_job_ids": launched}
        failure += (
            f" Some shards already launched (job IDs {', '.join(launched)}). "
            "A fresh directory can duplicate work and incur extra charges."
        )
    raise SimError(
        f"{failure} Re-run the same --submit-only in the same -o directory "
        "to retry eligible shards, or use --attach with --collect-partial.",
        code=code,
        carried=(manifest.path,),
        details=details,
    ) from cause
