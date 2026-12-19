"""Failure reports and runner version refusals for a split deck-list run."""

from __future__ import annotations

from threading import Lock
from typing import Any

from . import sim_decks
from .sim_batch_contract import BATCH_RUNNER_MISMATCH_CODE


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


def held_back_report(
    worker: dict[str, Any], message: str, outdir: str
) -> dict[str, Any]:
    sim_decks._install_unit_trees(
        worker[sim_decks.DECKS_FIELD], outdir=outdir, source_root=None
    )
    return failure_report(
        worker,
        code=BATCH_RUNNER_MISMATCH_CODE,
        message=message,
        outdir=outdir,
    )
