"""``--attach <job id>`` on a deck list: the request check that precedes any
change to the outdir (issue #9140).

Collecting a job (:func:`sim_decks._collect_decks_batch`) installs its unit
trees under ``outdir``: it removes each of the request's unit directories
first, on every path -- a poll that times out and a failed job clear them
too. The request used to be compared with the job only after that, so one
shard of a split run, attached by its job id with the whole request, removed
its sibling shards' unit directories before failing. A job's own
``inputs/request.json`` names its decks before anything is polled: it is
read first (:func:`refuse_mismatched_job`), and a job submitted from another
deck list is refused with :data:`ATTACH_MISMATCH_CODE` while ``outdir`` is
still untouched. The collected report is checked again on collection
(:func:`refuse_mismatched_report`).

Imports :mod:`sim_batch` and :mod:`sim_decks` at load time;
:mod:`sim_decks_split` imports this module at load time.
"""

from __future__ import annotations

import json
from typing import Any

from . import remote_transport, sim_batch, sim_decks
from .sim_errors import SimError

ATTACH_MISMATCH_CODE = "attach_request_mismatch"


def _mismatch_message(job_id: str, ran: list[str], expected: list[str]) -> str:
    """The ``attach_request_mismatch`` message for a job that ran decks
    ``ran`` under a request declaring ``expected``."""
    return (
        f"batch job {job_id!r} ran decks {ran} but this request declares "
        f"{expected}: --attach needs the request the job was submitted from"
    )


def _submitted_deck_ids(config: sim_batch.BatchConfig, job_id: str) -> list[str]:
    """The deck ids ``job_id`` was submitted with, read from the job's own
    ``inputs/request.json``. Raises :class:`~klayout_tools.sim_batch.BatchError`
    when that request cannot be read or is not a deck-list request."""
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
    return [deck["id"] for deck in decks]


def refuse_mismatched_job(
    config: sim_batch.BatchConfig, job_id: str, expected: list[str]
) -> None:
    """Refuse ``job_id`` unless it was submitted with exactly the decks
    ``expected``, in order, before it is polled. A job whose request cannot
    be read, or is not a deck-list request, raises
    :class:`~klayout_tools.sim_batch.BatchError` (the caller's ``batch
    backend failed``): a job that cannot say which decks it was submitted
    with is not attached either."""
    ran = _submitted_deck_ids(config, job_id)
    if ran != expected:
        raise SimError(
            f"{_mismatch_message(job_id, ran, expected)} (refused before the "
            "output directory was modified)",
            code=ATTACH_MISMATCH_CODE,
        )


def refuse_mismatched_report(
    job_id: str, report: dict[str, Any], expected: list[str]
) -> None:
    """Refuse a collected ``report`` whose units are not exactly ``expected``:
    the same check on what the job says it ran, once
    :func:`refuse_mismatched_job` has matched what it was submitted with."""
    ran = [unit.get("id") for unit in report["units"]]
    if ran != expected:
        raise SimError(
            _mismatch_message(job_id, ran, expected), code=ATTACH_MISMATCH_CODE
        )
