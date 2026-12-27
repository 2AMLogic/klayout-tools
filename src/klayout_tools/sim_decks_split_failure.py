"""Failure reports and runner version refusals for a split deck-list run."""

from __future__ import annotations

from dataclasses import replace
from threading import Event, Lock
from typing import TYPE_CHECKING, Any

from . import sim_batch, sim_batch_launch_process, sim_decks
from .sim_batch_contract import BATCH_RUNNER_MISMATCH_CODE

if TYPE_CHECKING:
    from .sim_decks_shard_map import DeckShardManifest

#: Per-unit diagnostic code of a shard still running under ``--collect-partial``.
SHARD_UNFINISHED_CODE = "batch_shard_unfinished"


class RunnerVersionRefusal:
    """The first confirmed runner version refusal among one run's workers."""

    def __init__(self) -> None:
        self._lock = Lock()
        self._message: str | None = None

    @property
    def message(self) -> str | None:
        with self._lock:
            return self._message

    def observe(self, index: int, report: dict[str, Any]) -> None:
        if report["status"] == "pass":
            return
        for unit in report["units"]:
            for diagnostic in unit.get("diagnostics", ()):
                if diagnostic.get("runner_code") != BATCH_RUNNER_MISMATCH_CODE:
                    continue
                with self._lock:
                    if self._message is None:
                        self._message = (
                            f"Held back after the runner refused shard {index}: "
                            f"{diagnostic['message']}"
                        )
                return


def recheck_dispatch(
    refusal: RunnerVersionRefusal,
    interrupted: Event,
    manifest: DeckShardManifest,
    index: int,
    job_id: str,
) -> None:
    """Recheck both stop signals at every launch, including after backoff."""
    if (message := refusal.message) is not None:
        manifest.mark(index, "launch_skipped")
        raise sim_batch.BatchError(message, code=sim_batch.BATCH_RUNNER_MISMATCH_CODE)
    if interrupted.is_set() or sim_batch_launch_process.stop_requested():
        manifest.mark(index, "launch_skipped")
        sim_batch_launch_process.refuse_if_stopped(job_id)
        raise sim_batch.BatchError(
            "client interrupted before dispatch", code=sim_batch.BATCH_INTERRUPTED_CODE
        )


def failure_report(
    worker_request: dict[str, Any], *, code: str, message: str, outdir: str
) -> dict[str, Any]:
    return sim_decks._synthesized_deck_report(
        worker_request,
        code=code,
        message=message,
        outdir=outdir,
        environment={"provider": "aws-batch-fleet", "error": message},
    )


def unfinished_report(
    config: sim_batch.BatchConfig,
    job_id: str,
    worker_request: dict[str, Any],
    state: str,
    status: dict[str, Any] | None,
    *,
    outdir: str,
) -> dict[str, Any]:
    """The report of a shard that ``--collect-partial`` found still
    unfinished in remote state ``state``. Its decks carry
    :data:`SHARD_UNFINISHED_CODE`, and ``environment.remote`` carries what
    the one ``status.json`` read that found it observed -- state, instance
    type, elapsed seconds (issue #10200) -- beside the runner identity of a
    job collected without its artifacts, unknown. It names no
    ``worker_environment``: nothing of the worker was collected, so the
    merged report leaves the shard's worker observations ``None``. Its
    ``job.json`` was not read either, so this client's own launch limit and
    capacity are not reported as the job's (issue #10198).
    ``status`` is ``None`` when that read failed."""
    message = (
        f"shard still unfinished (--collect-partial): remote job "
        f"{job_id} is {state}; re-run --attach without --collect-partial "
        "to wait for it"
    )
    report = failure_report(
        worker_request, code=SHARD_UNFINISHED_CODE, message=message, outdir=outdir
    )
    report["environment"]["remote"].update(
        **sim_batch.batch_environment(
            replace(config, max_launch_attempts=None, capacity=None),
            job_id,
            status or {},
        ),
        **sim_batch.read_runner_identity(None),
        runner_model_inputs=None,
    )
    return report


def held_back_report(
    worker: dict[str, Any],
    message: str,
    outdir: str,
    *,
    code: str = BATCH_RUNNER_MISMATCH_CODE,
) -> dict[str, Any]:
    sim_decks._install_unit_trees(
        worker[sim_decks.DECKS_FIELD], outdir=outdir, source_root=None
    )
    return failure_report(
        worker,
        code=code,
        message=message,
        outdir=outdir,
    )
