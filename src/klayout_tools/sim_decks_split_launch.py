"""Launching the shards of a split deck-list run, and what each phase tells
the shard map and stderr (issue #9904).

:class:`SplitLaunchWatch` carries the upload and the launch of one shard's
job beside one :class:`sim_batch._CapacityWatch` for the whole run, fed the
way a sharded corner run feeds its own: every shard's launch phase, each
capacity refusal a shard waits out -- naming the shard, its job and the
capacity-wait budget it draws on -- and every refusal that ends with the
shard still unlaunched. Stderr only; stdout carries the JSON envelope.
Shared by the blocking run (:mod:`sim_decks_split`) and ``--submit-only``
(:mod:`sim_decks_split_submit`).

A shard a refusal leaves unlaunched stays ``submitted`` in the shard map.
:data:`UNLAUNCHED_REMEDY` names how it is started: ``--attach`` launches
nothing, so the request is re-run with ``--submit-only``, which reuses the
map and the job id.
"""

from __future__ import annotations

import os
import sys
from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING, Any

from . import sim_batch, sim_batch_shards, sim_batch_transport
from ._digest import sha256_file_required
from .sim_batch_contract import CANCELLED_STATE
from .sim_errors import SimError

if TYPE_CHECKING:
    from collections.abc import Callable

    from .sim_batch import BatchConfig, BatchJobSpec, _ShardManifest

#: How a shard the map records as ``submitted`` (uploaded, never launched) is
#: started: ``--attach`` launches nothing.
UNLAUNCHED_REMEDY = (
    "re-run --submit-only with the same request and -o to launch it under the "
    "same job id, then --attach again"
)
INPUT_CHANGED_CODE = "batch_deck_inputs_changed"
#: A launch command ran and the map never recorded how it ended.
LAUNCH_UNKNOWN_CODE = "batch_launch_outcome_unknown"
#: These fleet states prove a worker ran. A queue entry can be cancelled before launch.
WORKER_STATES = frozenset(
    sim_batch.BATCH_WAITING_STATES + sim_batch.BATCH_TERMINAL_STATES
) - {CANCELLED_STATE}


@dataclass(frozen=True)
class _VerifiedInput(sim_batch.BatchJobInput):
    sha256: str = field(kw_only=True)

    def materialize(self, inputs_root: str) -> None:
        super().materialize(inputs_root)
        if sha256_file_required(os.path.join(inputs_root, self.name)) != self.sha256:
            raise SimError(
                f"staged input {self.label} changed before upload",
                code=INPUT_CHANGED_CODE,
            )


def pin_staged_inputs(
    spec: BatchJobSpec, worker: dict[str, Any], digests: dict[str, str]
) -> tuple[BatchJobSpec, str]:
    """Hash the staged file bytes and the worker's mapping of files to decks."""
    inputs = []
    files = {}
    for item in spec.inputs:
        if item.local_path is not None:
            path = os.path.realpath(item.local_path)
            if path not in digests:
                try:
                    digests[path] = sha256_file_required(path)
                except OSError as exc:
                    raise SimError(
                        f"could not hash staged input {item.label}: {exc}",
                        code=INPUT_CHANGED_CODE,
                    ) from exc
            files[item.name] = digests[path]
            item = _VerifiedInput(
                item.name, item.label, local_path=path, sha256=digests[path]
            )
        inputs.append(item)
    return replace(spec, inputs=tuple(inputs)), sim_batch_shards._canonical_sha256(
        [worker, files]
    )


def note_unlaunched_shard(index: int, job_id: str, state: str) -> None:
    """Tell a plain attach which shard needs a renewed submission."""
    phase = (
        "was submitted but never launched"
        if state == "submitted"
        else "is pending launch"
    )
    print(
        f"klt sim: notice: shard {index} ({job_id}) {phase}; {UNLAUNCHED_REMEDY}",
        file=sys.stderr,
    )


class SplitLaunchWatch:
    """One shard's S3 writes and the capacity-wait view of the whole run:
    what each phase tells the shard map and the launch-progress lines."""

    def __init__(self, total: int) -> None:
        self.watch = sim_batch._CapacityWatch(total)

    def submit(
        self,
        config: BatchConfig,
        job_id: str,
        spec: BatchJobSpec,
        *,
        manifest: _ShardManifest,
        index: int,
    ) -> None:
        """Upload shard ``index``'s job and record it ``submitted``."""
        with sim_batch_transport.scope_sharded_metadata_env():
            sim_batch.submit_job(config, job_id, spec)
        manifest.mark(index, "submitted")

    def phase(
        self,
        manifest: _ShardManifest,
        index: int,
        job_id: str,
        record_state: Callable[[str], None] | None = None,
    ) -> Callable[[str], None]:
        """``launch_job``'s ``on_phase`` for shard ``index``: the shard map's
        state and the launch-progress view's."""

        def _on_phase(state: str) -> None:
            manifest.mark(index, state)
            if record_state is not None:
                record_state(state)
            self.watch.phase(index, state, job_id)
            if state == "launched":
                self.watch.launched(index)

        return _on_phase

    def launch_kwargs(
        self, index: int, job_id: str, config: BatchConfig
    ) -> dict[str, Any]:
        """``launch_job`` keyword arguments: the refusal heartbeat, at the
        watch's cadence, naming the shard and the budget it waits on."""
        return {
            "on_refusal": lambda exc, _attempt: self.watch.refused(
                index, exc, job_id=job_id, capacity_wait_s=config.capacity_wait_s
            )
        }

    def launch(
        self,
        config: BatchConfig,
        job_id: str,
        *,
        manifest: _ShardManifest,
        index: int,
        record_state: Callable[[str], None] | None = None,
    ) -> None:
        """Launch shard ``index``'s submitted job and record it ``launched``.
        A capacity refusal that ends the launch is named before it
        propagates: the shard stays ``submitted`` in the map, for a re-run of
        ``--submit-only``."""
        on_phase = self.phase(manifest, index, job_id, record_state)
        try:
            with sim_batch_transport.scope_sharded_metadata_env():
                sim_batch.launch_job(
                    config,
                    job_id,
                    on_phase=on_phase,
                    **self.launch_kwargs(index, job_id, config),
                )
            on_phase("launched")
        except sim_batch.BatchError as exc:
            if exc.code in sim_batch_transport._RETRYABLE_LAUNCH_CODES:
                self.watch.launch_abandoned(index, job_id, exc, config)
            raise

    def finished(self, index: int, *, collected: bool = True) -> None:
        """The shard reached the end of what this run does with it. A run
        that collects nothing (``--submit-only``) passes ``collected=False``
        so a launched shard keeps reading launched."""
        self.watch.finished(index, collected=collected)

    def close(self, manifest: _ShardManifest) -> None:
        """The end-of-run lines: the launch summary with the shards that
        never launched counted on their own, and how to launch them."""
        self.watch.summary()
        warn_unlaunched(manifest)


def warn_unlaunched(manifest: _ShardManifest) -> None:
    """Name the shards the run left submitted but never launched, and the way
    to launch them under the same job ids: the same request re-run with
    ``--submit-only`` and the same ``-o``, which reuses this shard map
    (``--attach`` launches nothing)."""
    count = manifest.unlaunched()
    if not count:
        return
    print(
        f"klt sim: {count} deck shard(s) were submitted but never launched; "
        "re-run the same request with --submit-only and the same -o to launch "
        "them under the same job ids, then --attach the shard map "
        f"(shard map: {manifest.path})",
        file=sys.stderr,
    )
