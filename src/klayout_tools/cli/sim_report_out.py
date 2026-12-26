"""Report-file output for ``klt sim`` (issues #2975 and #5776).

Split out of ``cli/sim_cmd.py`` to keep the verb module under its per-file
size ceiling (the same move issue #4746 made with ``sim_slug.py``). The
implicit path resolves to the same per-request filename the ``--batch-set``
members write (``sim_set.REPORT_FILENAME``), so a completed single-request
run never exits 0 having put its evidence only on stdout. A run the batch
backend ends in an error saves the error envelope to the same destinations
(issue #11288), so that run leaves the same evidence as a completed one.
"""

from __future__ import annotations

import argparse
import contextlib
import os
from typing import Any, TypeVar

from ..output_lock import OutputLockError
from ..sim_batch import BATCH_SHARDS_FILENAME
from ..sim_batch_contract import BatchError
from ..sim_errors import SimError
from .output import emit_error, write_json_file
from .sim_error import sim_error_envelope

_T = TypeVar("_T")


class RunOwnership(contextlib.ExitStack):
    """The output-directory locks of one CLI run, held by the CLI so they
    outlast ``run_sim`` and cover the report write (issue #11288). ``owned``
    is set once the run holds one: from then on it has a report destination
    of its own."""

    owned = False

    def enter_context(self, cm: contextlib.AbstractContextManager[_T]) -> _T:
        entered = super().enter_context(cm)
        self.owned = True
        return entered


def _implicit_report_out(report: dict, args: argparse.Namespace) -> str | None:
    """The implicit ``<outdir>/report.json`` path (issue #5776), or ``None``.

    An explicit ``-o`` on a single-request sweep now also receives the
    report envelope -- the same filename ``--batch-set`` members write
    (``sim_set.py``) -- so a completed run can no longer exit 0 having put
    its evidence only on stdout. A run that only validated or only
    submitted (``--dry-run``/``--submit-only``) has no completed envelope
    to save and writes nothing.
    """
    if not getattr(args, "outdir", None):
        return None
    if report.get("dry_run") or report.get("status") == "submitted":
        return None
    return os.path.join(args.outdir, "report.json")


def _explicit_report_in_outdir(report: dict, args: argparse.Namespace) -> bool:
    """True when ``--report-out`` names a file directly inside ``-o`` for a
    completed run (issue #8908), i.e. its directory *is* the requested
    output directory. Paths are compared fully resolved, so a relative
    ``-o run`` and an absolute ``--report-out`` still match."""
    explicit = getattr(args, "report_out", None)
    if not explicit or not _implicit_report_out(report, args):
        return False
    return os.path.realpath(os.path.dirname(explicit)) == os.path.realpath(args.outdir)


def _report_target(
    report: dict, args: argparse.Namespace, *, implicit_outdir: bool
) -> tuple[str, str | None] | None:
    """Where ``report`` is written: ``(path, outdir)``, the file and the
    ``-o`` directory to create for it first (``None`` when it is not
    created), or ``None`` when no report is written.

    An explicit ``--report-out`` always wins and keeps its parent's
    creation to the caller -- except (issue #8908) a file directly inside
    ``-o``, which gets that directory created as the implicit
    ``<outdir>/report.json`` does. With ``implicit_outdir`` unset only the
    explicit destination is written (``--batch-set`` members write their
    own ``report.json``).
    """
    explicit = getattr(args, "report_out", None)
    report_out = explicit or (
        _implicit_report_out(report, args) if implicit_outdir else None
    )
    if not report_out:
        return None
    if implicit_outdir and (not explicit or _explicit_report_in_outdir(report, args)):
        return report_out, args.outdir
    return report_out, None


def _write_report(report: dict, target: tuple[str, str | None]) -> None:
    """Write ``report`` to a :func:`_report_target` destination; raises
    :class:`OSError` when it cannot be written."""
    path, outdir = target
    if outdir is not None:
        os.makedirs(outdir, exist_ok=True)
    write_json_file(report, path)


def _write_report_out(
    report: dict, args: argparse.Namespace, *, implicit_outdir: bool = False
) -> int | None:
    """Write the ``--report-out`` file copy; return an exit code only on failure.

    Issue #2975: an additive file copy of the envelope; stdout is unchanged.
    Written before emitting so an unwritable path fails cleanly with the error
    envelope rather than after a full report.

    Issue #5776: with ``implicit_outdir`` (the single-request sweep only --
    ``--batch-set`` members already write their own ``report.json``), an
    explicit ``-o`` without ``--report-out`` writes ``<outdir>/report.json``
    as well, creating the directory if missing. A write failure there is the
    same error envelope a ``--report-out`` failure is, never a silent skip.

    Issue #8908: an explicit ``--report-out`` naming a file directly inside
    ``-o`` (``-o run --report-out run/report.json``) gets that directory
    created too, so a completed run's failure envelope is saved where the
    caller asked instead of being lost behind a write error. Any other
    explicit destination keeps its parent's creation to the caller.

    Issue #10770: the error of a failed write names ``report_out``, a path
    the caller passed, and so does the writer's own message. Both are
    carried, so the ``--format text`` line shows a control character in
    either as an escape.
    """
    target = _report_target(report, args, implicit_outdir=implicit_outdir)
    if target is None:
        return None
    try:
        _write_report(report, target)
    except OSError as exc:
        report_out = target[0]
        return emit_error(
            "sim",
            f"could not write report to '{report_out}': {exc}",
            args.format,
            carried=(report_out, str(exc)),
        )
    return None


def _backend_ended_run(exc: BaseException) -> bool:
    """True when the batch backend ended the run: a :class:`BatchError` is
    ``exc`` or a cause of it. An error ``klt`` raises itself -- a bad request,
    a destination conflict, a lock -- has none."""
    cause: BaseException | None = exc
    while cause is not None and not isinstance(cause, BatchError):
        cause = cause.__cause__
    return cause is not None


def _is_shard_map(path: str, args: argparse.Namespace) -> bool:
    """True when ``path`` is a shard map, which an error must not replace:
    ``--attach`` needs it to collect the jobs already launched."""
    real = os.path.realpath(path)
    attached = getattr(args, "attach_job_id", None)
    return os.path.basename(real) == BATCH_SHARDS_FILENAME or (
        attached is not None and real == os.path.realpath(attached)
    )


def _save_error_report(
    exc: SimError | OutputLockError,
    args: argparse.Namespace,
    ownership: RunOwnership,
    *,
    details: dict[str, Any],
) -> tuple[str, str] | None:
    """Issue #11288: save the error envelope of a run the batch backend ended
    where a completed run's report goes -- ``--report-out`` alone,
    ``<outdir>/report.json`` for ``-o`` alone, the directory created as on the
    completed path, nothing with neither.

    Nothing is written unless the run holds its output directory: one refused
    before that, or refused the lock, has no destination of its own. Returns
    ``(path, reason)`` when the write fails, for the caller to report beside
    the run's error; the write is the completed run's, so whatever was at the
    path is left as it was.
    """
    if not (ownership.owned and _backend_ended_run(exc)):
        return None
    envelope = sim_error_envelope(exc, details=details)
    target = _report_target(envelope, args, implicit_outdir=True)
    if target is None or _is_shard_map(target[0], args):
        return None
    try:
        _write_report(envelope, target)
    except OSError as write_error:
        return target[0], str(write_error)
    return None
