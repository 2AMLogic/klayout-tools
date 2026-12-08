"""Recovering the finished decks of a batch job killed at the fleet's ceiling
(issue #9412).

A deck-list job on ``batch`` that is still running at its whole-job bound is
killed by 2am's harness (``status.json``: ``state: "timeout"``, ``exit_code:
124``) before ``klt sim`` writes ``report.json``. The client used to report
every deck of such a job as an unrun ``batch_job_timeout`` unit, the decks
that had finished minutes earlier included, so a caller sizing a retry lost
the measured durations, verdicts and streams of exactly the work that
completed (the issue: 368 decks, one hour, nothing reported).

Each finished deck does leave evidence the kill cannot take back:
:func:`klayout_tools.sim_decks.run_deck_unit` writes ``<unit>/unit.json``
atomically once the unit's streams and declared outputs are final, and the
harness uploads the output tree before it posts the timeout. For a terminal
job whose collected outputs hold no usable deck report,
:func:`recover_failed_job_units` clears the stale unit trees and, for a
``timeout``, reads those records from the fresh download, and
:func:`recovered_report` puts each verified deck's recorded result back in
the report, in request order, with the job's own failure as the outcome.

Validation is the resume reader's (:func:`verified_unit_record`, shared with
``sim_decks._load_complete_unit``): a record must parse, be this record
version, be the expected unit's, and still agree with the tree beside it --
every recorded output with its hash, both streams. Resume keeps accepting
``pass`` only; recovery also reports a deck whose own engine error or unit
timeout was recorded, because that verdict is evidence too. A deck without a
valid record stays on the ``batch_job_timeout`` fallback exactly as before,
independently of the others.

Imports :mod:`sim_decks` at load time; :mod:`sim_decks` imports this module
lazily, inside the functions that use it.
"""

from __future__ import annotations

import json
import os
from typing import Any

from . import _provenance, sim_batch, sim_decks

#: ``environment.remote`` key holding a recovered report's recovery record.
UNIT_RECOVERY_KEY = "unit_recovery"

#: Recorded statuses collection accepts: the unit reached a verdict.
_COMPLETED_STATUSES = ("pass", "error", "timeout")


def verified_unit_record(
    unit: dict[str, Any], *, unit_dir: str, statuses: tuple[str, ...]
) -> dict[str, Any] | None:
    """``<unit_dir>/unit.json`` when it is verifiably this ``unit``'s complete
    record, else ``None``. Complete means the record parses, is this record
    version, names ``unit["id"]``, recorded one of ``statuses``, and still
    agrees with the tree beside it: the recorded hashes cover exactly the
    reported ``outputs``, those and ``missing_outputs`` partition the unit's
    declared outputs, every hashed output is there with its hash, and both
    streams exist. Anything missing, partial, unparseable or mismatched is
    simply "not complete": nothing is deleted here and nothing raises."""
    try:
        with open(
            os.path.join(unit_dir, sim_decks.UNIT_RECORD_FILENAME), encoding="utf-8"
        ) as handle:
            record = json.load(handle)
        result = record["result"]
        hashes = record["output_sha256"]
        if (
            record["record_version"] != sim_decks.UNIT_RECORD_VERSION
            or result["id"] != unit["id"]
            or result["status"] not in statuses
            or sorted(hashes) != sorted(result["outputs"])
            or sorted([*result["outputs"], *result["missing_outputs"]])
            != sorted(unit.get("outputs", ()))
        ):
            return None
        for relative, digest in hashes.items():
            if _provenance.sha256_file(os.path.join(unit_dir, relative)) != digest:
                return None
        for stream in (sim_decks.DECK_STDOUT_FILENAME, sim_decks.DECK_STDERR_FILENAME):
            if not os.path.isfile(os.path.join(unit_dir, stream)):
                return None
        return record
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return None


def recover_failed_job_units(
    units: list[dict[str, Any]], *, state: str, collected: str, outdir: str
) -> dict[int, dict[str, Any]]:
    """Leave under ``outdir`` only the unit trees of this job that verify,
    and return index -> recorded result for each. Every unit directory of
    the request is cleared first (the fallback's own discipline), so a stale
    local tree or an uploaded tree without a valid record is never left to
    read as this run's evidence. A job killed at its ceiling
    (``state == "timeout"``) then gets the tree of each unit whose
    completion record in the fresh download (``collected``) verifies
    installed; any other terminal state recovers nothing, and so does every
    unit without a valid record. A unit the request does not declare is
    ignored, never installed. Only the installation itself can raise (the
    caller then clears and falls back for the whole job)."""
    recovered: dict[int, dict[str, Any]] = {}
    source_root = os.path.join(collected, sim_batch.BATCH_ARTIFACTS_DIRNAME)
    if state == "timeout":
        for index, unit in enumerate(units):
            record = verified_unit_record(
                unit,
                unit_dir=os.path.join(source_root, unit["id"]),
                statuses=_COMPLETED_STATUSES,
            )
            if record is not None:
                recovered[index] = record["result"]
    sim_decks._install_unit_trees(units, outdir=outdir, source_root=None)
    sim_decks._install_unit_trees(
        [units[index] for index in recovered], outdir=outdir, source_root=source_root
    )
    return recovered


def recovered_report(
    worker_request: dict[str, Any],
    recovered: dict[int, dict[str, Any]],
    *,
    code: str,
    base_message: str,
    message: str,
    environment: dict[str, Any],
    runner_code: str | None,
) -> dict[str, Any]:
    """The report of a job that wrote no deck report. With nothing in
    ``recovered`` it is exactly :func:`sim_decks._synthesized_deck_report`:
    every unit the unrun shape under ``code``. Otherwise -- ``recovered``
    being index into the request's decks -> its verified recorded result --
    those units are reported from their records instead and the counts are
    recomputed over the result, while the job's own failure stays the
    outcome: ``status`` is ``"error"`` even when every unit verifies, because
    the job was still killed before it published its report.
    ``environment.remote.unit_recovery`` then says which units came from
    where, in the terms of ``base_message`` (the job's own failure)."""
    report = sim_decks._synthesized_deck_report(
        worker_request,
        code=code,
        message=message,
        outdir="",
        environment=environment,
        runner_code=runner_code,
    )
    if not recovered:
        return report
    filled = report["units"]
    for index, result in recovered.items():
        filled[index] = result
    report.update(
        passed=sum(1 for item in filled if item["status"] == "pass"),
        errored=sum(1 for item in filled if item["status"] == "error"),
        timed_out=sum(1 for item in filled if item["status"] == "timeout"),
    )
    report["environment"]["engine_version"] = next(
        (item["engine_version"] for item in filled if item["engine_version"]), None
    )
    ids = [unit["id"] for unit in worker_request[sim_decks.DECKS_FIELD]]
    total, found = len(ids), len(recovered)
    report["environment"]["remote"][UNIT_RECOVERY_KEY] = {
        "code": code,
        "severity": "error",
        "message": (
            f"{base_message}: the job published no deck-list report; {found} of "
            f"{total} unit(s) are reported from the completion records the worker "
            "wrote before the job was killed"
            + (
                f"; the other {total - found} unit(s) have no valid record and are "
                f"reported {code}"
                if found < total
                else " -- the job's failure is still the run's outcome"
            )
        ),
        "recovered_ids": [ids[index] for index in sorted(recovered)],
        "unrecovered_ids": [
            unit_id for index, unit_id in enumerate(ids) if index not in recovered
        ],
    }
    return report


def carry_unit_recovery(
    reports: list[dict[str, Any]], shards: list[dict[str, Any]]
) -> bool:
    """For a merged split report, whose ``environment.remote`` is rebuilt from
    the shard summaries: attach each shard's ``unit_recovery`` record to its
    summary, and return whether any shard's job failed. Before recovery a
    failed shard always showed on its own units; a shard whose job was killed
    after every one of its decks verified does not, and the merged ``status``
    must still say ``error`` for it."""
    for report, shard in zip(reports, shards, strict=True):
        recovery = ((report.get("environment") or {}).get("remote") or {}).get(
            UNIT_RECOVERY_KEY
        )
        if recovery:
            shard[UNIT_RECOVERY_KEY] = recovery
    return any(shard["state"] == "failed" for shard in shards)
