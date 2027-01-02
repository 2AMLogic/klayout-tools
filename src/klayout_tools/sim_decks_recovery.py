"""Recovering the finished decks, and the partial streams, of a batch job
that ended without a deck report (issues #9412 and #10199).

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

**Partial streams (issue #10199).** A unit still running when the runner
died -- the ceiling kill, an OOM, a Spot reclaim -- wrote no completion
record, and its transcript used to die with the runner's memory. The worker
now writes ``stdout.bin`` / ``stderr.bin`` as the engine prints
(:func:`klayout_tools.sim_decks._spawn_engine`), so the uploaded tree holds
what it had printed. For a unit without a verified record,
:func:`recover_failed_job_units` (a job whose report is unusable) and
:func:`recover_interrupted_streams` (a job still ``interrupted`` when the
client gave up, :class:`~klayout_tools.sim_batch.BatchJobInterrupted`)
install just those streams under ``outdir``, and :func:`mark_partial_streams`
flags each on the unit -- ``stdout_partial`` / ``stderr_partial``:
completion was not verified, so the transcript may be incomplete. No
verdict, duration, exit code or output is inferred from them; the unit keeps
the job's own failure as its diagnostic, which names the streams that came
back. A unit with a verified record is reported from it, streams whole, with
no partial marker. Records are consulted only for a ceiling kill, so on the
other paths a unit that did finish is flagged the same way.

Imports :mod:`sim_decks` at load time; :mod:`sim_decks` imports this module
lazily, inside the functions that use it, and :mod:`sim_decks_collect` -- whose
:func:`~klayout_tools.sim_decks_collect.recover_failed` is the caller, and
grades the result under the client's PDK policy like any collected report --
at load time.
"""

from __future__ import annotations

import contextlib
import os
import shutil
import tempfile
from collections.abc import Callable
from typing import Any

from . import sim_batch, sim_decks
from .sim_decks_record import fill_missing_row_hashes, verified_unit_record
from .sim_errors import ensure_outdir

#: ``environment.remote`` key holding a recovered report's recovery record.
UNIT_RECOVERY_KEY = "unit_recovery"

#: The stream files a unit cut off mid-run may have left in the upload, and
#: the unit-report marker each carries when it is recovered without a
#: verified completion record (issue #10199).
_PARTIAL_MARKERS = {
    sim_decks.DECK_STDOUT_FILENAME: "stdout_partial",
    sim_decks.DECK_STDERR_FILENAME: "stderr_partial",
}


def uploaded_streams(unit_dir: str) -> list[str]:
    """The stream files a fresh download holds under ``unit_dir``, stdout
    first: what a unit still running when the runner died had printed
    (issue #10199). Empty for a unit the runner never got as far as
    spawning an engine for, which therefore has no streams, or no tree."""
    return [
        name
        for name in _PARTIAL_MARKERS
        if os.path.isfile(os.path.join(unit_dir, name))
    ]


def install_partial_streams(
    units: list[dict[str, Any]],
    *,
    skip: set[int],
    collected: str,
    outdir: str,
) -> tuple[dict[int, list[str]], str | None]:
    """For every unit whose index is not in ``skip``, copy the streams the
    fresh download (``collected``) holds into a new directory under
    ``outdir``. Only the streams are installed: a record that does not
    verify and a declared output cut mid-write are not evidence of a
    completed unit. A directory still there from before (its cleanup
    failed) gets nothing, so this job's streams never sit beside another
    run's files, and a stream whose copy fails leaves no file. Returns index
    -> the stream names actually installed, and a note naming what was not
    (``None`` when nothing failed). A failure here costs only its own
    stream or unit, never the units reported from their records."""
    source_root = os.path.join(collected, sim_batch.BATCH_ARTIFACTS_DIRNAME)
    partial: dict[int, list[str]] = {}
    failures: list[str] = []
    for index, unit in enumerate(units):
        if index in skip:
            continue
        source = os.path.join(source_root, unit["id"])
        names = uploaded_streams(source)
        if not names:
            continue
        target = os.path.join(outdir, unit["id"])
        ensure_outdir(outdir)
        try:
            os.makedirs(target)
        except OSError as exc:
            failures.append(
                f"no stream of {unit['id']} was installed, its directory could "
                f"not be cleared and made afresh ({exc})"
            )
            continue
        for name in names:
            try:
                _install_stream(os.path.join(source, name), os.path.join(target, name))
            except OSError as exc:
                failures.append(f"{unit['id']}/{name} was not installed ({exc})")
            else:
                partial.setdefault(index, []).append(name)
        if index not in partial:
            with contextlib.suppress(OSError):
                os.rmdir(target)
    return partial, "; ".join(failures) or None


def _install_stream(source: str, destination: str) -> None:
    """Copy ``source`` to ``destination`` whole or not at all."""
    staged = f"{destination}.tmp"
    try:
        shutil.copyfile(source, staged)
        os.replace(staged, destination)
    finally:
        with contextlib.suppress(OSError):
            os.remove(staged)


def recover_failed_job_units(
    units: list[dict[str, Any]], *, state: str, collected: str, outdir: str
) -> tuple[dict[int, dict[str, Any]], dict[int, list[str]], str | None]:
    """Leave under ``outdir`` the unit trees of this job that verify and the
    partial streams of the rest, and return index -> recorded result, index
    -> stream names, and the note of :func:`install_partial_streams`. Every
    unit directory of the request is cleared first (the fallback's own
    discipline), so a stale local tree or an uploaded tree without a valid
    record is never left to read as this run's evidence. A job killed at its
    ceiling (``state == "timeout"``) then gets the tree of each unit whose
    completion record in the fresh download (``collected``) verifies
    installed; any other terminal state recovers no record, and so does
    every unit without a valid record. Whatever streams the upload holds for
    each of those other units are installed as partial (issue #10199),
    whatever the state. A unit the request does not declare is ignored,
    never installed. Only installing the verified trees can raise (the
    caller then clears and falls back for the whole job)."""
    recovered: dict[int, dict[str, Any]] = {}
    source_root = os.path.join(collected, sim_batch.BATCH_ARTIFACTS_DIRNAME)
    if state == "timeout":
        for index, unit in enumerate(units):
            record = verified_unit_record(
                unit,
                unit_dir=os.path.join(source_root, unit["id"]),
            )
            if record is not None:
                recovered[index] = record["result"]
    sim_decks._install_unit_trees(units, outdir=outdir, source_root=None)
    sim_decks._install_unit_trees(
        [units[index] for index in recovered], outdir=outdir, source_root=source_root
    )
    partial, note = install_partial_streams(
        units, skip=set(recovered), collected=collected, outdir=outdir
    )
    return recovered, partial, note


def install_report_trees(
    report: dict[str, Any],
    units: list[dict[str, Any]],
    *,
    collected: str,
    outdir: str,
) -> None:
    """Check the reported outputs and fill missing hashes from the fresh
    download before replacing any unit tree in the shared ``outdir``."""
    source_root = os.path.join(collected, sim_batch.BATCH_ARTIFACTS_DIRNAME)
    # Only use paths from the validated request. A file the worker listed in
    # missing_outputs was never available to download.
    reported = {row.get("id"): row.get("outputs", ()) for row in report["units"]}
    for unit in units:
        unit_id = unit["id"]
        for name in unit.get("outputs", ()):
            if name in reported.get(unit_id, ()) and not os.path.isfile(
                os.path.join(source_root, unit_id, name)
            ):
                raise sim_batch.BatchError(
                    f"worker reported {sim_batch.BATCH_ARTIFACTS_DIRNAME}/{unit_id}/"
                    f"{name} but the download did not contain it."
                )
    fill_missing_row_hashes(report, units, collected_root=source_root)
    sim_decks._install_unit_trees(units, outdir=outdir, source_root=source_root)


def recover_interrupted_streams(
    units: list[dict[str, Any]],
    *,
    config: sim_batch.BatchConfig,
    job_id: str,
    outdir: str,
    read_report: Callable[[str], dict[str, Any]],
) -> tuple[dict[int, list[str]], str | None]:
    """Best-effort snapshot of a job the client gave up on while it was
    still ``interrupted`` (issue #10199): download the job's outputs once,
    then clear every unit directory (the fallback's own discipline) and
    install whatever streams the declared units left. A deck report in the
    snapshot is first put to ``read_report``, so an attach's ID check refuses
    one naming other decks (``SimError``) with ``outdir`` untouched; a
    missing or unreadable report is still a snapshot. No completion record
    is consulted and nothing is reported as completed -- the fleet may
    re-launch the job, so this is evidence, not a verdict. Returns index ->
    stream names, and a note saying what could not be recovered (``None``
    when nothing failed). A client interrupt during the download is the
    client's, and propagates."""
    try:
        with tempfile.TemporaryDirectory(prefix="klt-batch-outputs-") as collected:
            sim_batch.collect_outputs(config, job_id, collected)
            with contextlib.suppress(sim_batch.BatchError):
                read_report(collected)
            sim_decks._install_unit_trees(units, outdir=outdir, source_root=None)
            return install_partial_streams(
                units, skip=set(), collected=collected, outdir=outdir
            )
    except sim_batch.BatchClientInterrupted:
        raise
    except (sim_batch.BatchError, OSError) as exc:
        sim_decks._install_unit_trees(units, outdir=outdir, source_root=None)
        return {}, str(exc)


def recovered_report(
    worker_request: dict[str, Any],
    recovered: dict[int, dict[str, Any]],
    *,
    code: str,
    base_message: str,
    message: str,
    environment: dict[str, Any],
    runner_code: str | None,
    partial: dict[int, list[str]] | None = None,
    pool: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """The report of a job that wrote no deck report. With nothing in
    ``recovered`` or ``partial`` it is exactly
    :func:`sim_decks._synthesized_deck_report`: every unit the unrun shape
    under ``code``. Otherwise -- ``recovered`` being index into the
    request's decks -> its verified recorded result -- those units are
    reported from their records instead and the counts are recomputed over
    the result, while the job's own failure stays the outcome: ``status`` is
    ``"error"`` even when every unit verifies, because the job was still
    killed before it published its report. ``partial`` (index -> stream
    names, :func:`install_partial_streams`) marks each recovered transcript on its
    unit (:func:`mark_partial_streams`). ``environment.remote.unit_recovery``
    then says which units came from where (:func:`note_recovery`), in the
    terms of ``base_message`` (the job's own failure). ``pool`` is the
    worker's pool block recovered from its record (issue #10710), whether
    or not any unit was: it is the width the decks ran at, and a job killed
    under its first deck leaves that record and nothing else."""
    report = sim_decks._synthesized_deck_report(
        worker_request,
        code=code,
        message=message,
        outdir="",
        environment=environment,
        runner_code=runner_code,
    )
    if pool:
        report["environment"].update(pool)
    partial = partial or {}
    if not recovered and not partial:
        return report
    filled = report["units"]
    for index, result in recovered.items():
        filled[index] = result
    if recovered:
        report.update(
            passed=sum(1 for item in filled if item["status"] == "pass"),
            errored=sum(1 for item in filled if item["status"] == "error"),
            timed_out=sum(1 for item in filled if item["status"] == "timeout"),
        )
        report["environment"]["engine_version"] = next(
            (item["engine_version"] for item in filled if item["engine_version"]),
            None,
        )
    note_recovery(report, recovered, partial, code=code, base_message=base_message)
    return report


def note_recovery(
    report: dict[str, Any],
    recovered: dict[int, dict[str, Any]],
    partial: dict[int, list[str]],
    *,
    code: str,
    base_message: str,
) -> None:
    """Attach ``environment.remote.unit_recovery`` -- the job's failure in
    the terms of ``base_message``, which units are reported from their
    completion records (``recovered``, index -> result), which are not, and
    which streams came back partial for which unit -- and flag each partial
    stream on its unit (:func:`mark_partial_streams`), in place. A report
    that consulted no record (``recovered`` empty) still gets the record
    when a stream came back, so the recovery is said once, at the run
    level, as well as on each unit."""
    report["environment"]["remote"][UNIT_RECOVERY_KEY] = _recovery_record(
        code=code,
        base_message=base_message,
        ids=[unit["id"] for unit in report["units"]],
        recovered=recovered,
        partial=partial,
    )
    mark_partial_streams(report, partial)


def _recovery_record(
    *,
    code: str,
    base_message: str,
    ids: list[str],
    recovered: dict[int, dict[str, Any]],
    partial: dict[int, list[str]],
) -> dict[str, Any]:
    """``environment.remote.unit_recovery``: the job's failure in the terms
    of ``base_message``, which units are reported from their completion
    records, which are not, and -- when any came back -- which streams were
    recovered for which unit (``partial_streams``, unit id -> stream
    names), as what the engine had printed, not as a result."""
    record: dict[str, Any] = {
        "code": code,
        "severity": "error",
        "message": _records_sentence(code, base_message, ids, recovered)
        + _partial_sentence(ids, partial),
        "recovered_ids": [ids[index] for index in sorted(recovered)],
        "unrecovered_ids": [
            unit_id for index, unit_id in enumerate(ids) if index not in recovered
        ],
    }
    if partial:
        record["partial_streams"] = {
            ids[index]: names for index, names in sorted(partial.items())
        }
    return record


def _records_sentence(
    code: str, base_message: str, ids: list[str], recovered: dict[int, Any]
) -> str:
    """What became of the job's completion records: how many units are
    reported from one, and what the rest -- or every unit, without one or
    where records are not read at all -- are reported as."""
    total, found = len(ids), len(recovered)
    if code != "batch_job_timeout":
        return (
            f"{base_message}: completion records are read only for a job killed "
            "at its ceiling, so no unit's completion was verified for this "
            f"collection and every unit is reported {code}"
        )
    if not found:
        return (
            f"{base_message}: no unit has a valid completion record, so every "
            f"unit is reported {code}"
        )
    return (
        f"{base_message}: the job published no deck-list report; {found} of "
        f"{total} unit(s) are reported from the completion records the worker "
        "wrote before the job was killed"
        + (
            f"; the other {total - found} unit(s) have no valid record and are "
            f"reported {code}"
            if found < total
            else " -- the job's failure is still the run's outcome"
        )
    )


def _partial_sentence(ids: list[str], partial: dict[int, list[str]]) -> str:
    """; partial streams were recovered for <unit> (<streams>), ...``, or
    nothing when none came back."""
    if not partial:
        return ""
    named = ", ".join(
        f"{ids[index]} ({', '.join(names)})" for index, names in sorted(partial.items())
    )
    return (
        f"; partial streams were recovered from the job's uploaded output for "
        f"{len(partial)} unit(s): {named} -- completion was not verified for "
        "this collection, so each stream may be incomplete"
    )


def mark_partial_streams(report: dict[str, Any], partial: dict[int, list[str]]) -> None:
    """Flag each recovered, possibly incomplete, transcript on its unit, in place
    (issue #10199): ``stdout_partial: true`` / ``stderr_partial: true`` for
    the files actually recovered, and the job's own diagnostic on the unit
    -- the one reporting the job's failure -- extended to name them. The
    unit's verdict, ``duration_s``, ``exit_code`` and outputs are left as
    the failure report wrote them: such a transcript is evidence of how far
    the engine printed, never of a result."""
    for index, names in partial.items():
        unit = report["units"][index]
        for name in names:
            unit[_PARTIAL_MARKERS[name]] = True
        unit["diagnostics"][0]["message"] += (
            " (partial streams recovered from the job's uploaded output: "
            + ", ".join(names)
            + " -- completion was not verified for this collection, so a stream "
            "may be incomplete; not a completed result)"
        )


def failure_message(
    base_message: str,
    runner_error: dict[str, Any] | None,
    note: str | None,
    not_installed: str | None,
) -> str:
    """The diagnostic of a failed job's unrun units: the job's failure, with
    what its own ``klt`` reported -- else why its output could not be read
    (``note``) -- and any stream recovery could not install
    (``not_installed``)."""
    message = base_message
    if runner_error is not None:
        message += f": the job's klt reported: {runner_error['message']}"
        if "missing required field: netlist" in str(runner_error["message"]):
            message += (
                " -- a deck-list request read as a corner request: the fleet "
                "runner's klt predates decks[] support (rebuild the runner image)"
            )
    elif note:
        message += (
            f" [output recovery: {note} -- see harness.log under the job's S3 prefix]"
        )
    if not_installed:
        message += f" [output recovery: {not_installed}]"
    return message
