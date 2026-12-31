"""Report-file output for ``klt sim`` (issues #2975 and #5776).

Split out of ``cli/sim_cmd.py`` to keep the verb module under its per-file
size ceiling (the same move issue #4746 made with ``sim_slug.py``). The
implicit path resolves to the same per-request filename the ``--batch-set``
members write (``sim_set.REPORT_FILENAME``), so a completed single-request
run never exits 0 having put its evidence only on stdout. Once a run passes
preflight, a terminal error uses the same destinations (issue #11288).
"""

from __future__ import annotations

import argparse
import json
import os
from contextlib import AbstractContextManager, nullcontext
from typing import Any

from ..output_lock import OutputLockError, hold_output_dir
from ..sim_batch_refusal import RETRYABLE_LAUNCH_CODES
from ..sim_errors import SimError
from ..sim_report_destination import (
    error_report_enabled,
    track_report_destination,
    validate_report_path,
)
from .output import emit_error, write_json_file
from .sim_error import emit_sim_error, sim_error_envelope
from .sim_job_text import launch_recovery


def _implicit_report_out(report: dict, args: argparse.Namespace) -> str | None:
    """The implicit ``<outdir>/report.json`` path (issue #5776), or ``None``.

    Completed runs and eligible terminal errors publish to an explicit
    ``-o``. A submission can only refresh an existing file (#12371).
    The writer checks the saved report's state while holding its lock.
    """
    if not getattr(args, "outdir", None) or report.get("dry_run"):
        return None
    path = os.path.join(args.outdir, "report.json")
    if report.get("status") == "submitted" and not os.path.isfile(path):
        return None
    return path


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


def _track_error_report(args: argparse.Namespace) -> AbstractContextManager[None]:
    target = _report_target({}, args, implicit_outdir=True)
    return track_report_destination(target[0] if target else None)


def _require_caller_path(path: str) -> None:
    """Raise :class:`OSError` for a ``path`` the kernel cannot write a file at.
    ``realpath`` drops a trailing slash and collapses ``file/..``, so the
    resolved target alone could replace a file the caller did not name."""
    try:
        try:
            os.stat(path)
        except FileNotFoundError:
            if not os.path.basename(path):
                raise
            os.stat(os.path.dirname(path) or os.curdir)
    except OSError as exc:
        raise OSError(exc.errno, exc.strerror) from exc


def _can_refresh_submission(path: str) -> bool:
    """Only replace a previous submission state or a retryable launch refusal."""
    if not os.path.isfile(path):
        return False
    try:
        with open(path, encoding="utf-8") as handle:
            previous = json.load(handle)
    except (FileNotFoundError, ValueError, RecursionError):
        return False
    if not isinstance(previous, dict):
        return False
    if "status" in previous:
        return previous["status"] == "submitted"
    error = previous.get("error")
    if not isinstance(error, dict) or error.get("command") != "sim":
        return False
    code = error.get("code")
    return isinstance(code, str) and code in RETRYABLE_LAUNCH_CODES


def _submission_state(report: dict) -> dict:
    """Keep only job identities and status in the implicit evidence file."""
    state = {"schema_version": report["schema_version"], "status": "submitted"}
    if report.get("sharded"):
        return {
            **state,
            "sharded": True,
            "shards": [
                {"index": shard["index"], "job_id": shard["job_id"]}
                for shard in report["shards"]
            ],
        }
    return {**state, "job_id": report["job_id"]}


def _write_report(
    report: dict,
    target: tuple[str, str | None],
    *,
    lock: bool = True,
    refresh_submission: bool = False,
) -> None:
    path, outdir = target
    # A ".." after a symlink names the link target's parent; the lock's own
    # canonicalization would collapse it first, so resolve before locking.
    # Take the file as the lock leaf. This excludes owners of its ancestors
    # without contending with our own artifact root when it is a sibling.
    with (
        hold_output_dir(os.path.realpath(path)) if lock else nullcontext(path)
    ) as resolved:
        validate_report_path(resolved)
        if refresh_submission:
            if not _can_refresh_submission(resolved):
                return
            report = _submission_state(report)
        if outdir is not None:
            os.makedirs(outdir, exist_ok=True)
        _require_caller_path(path)
        # Write the file that was locked and checked; compression follows
        # the name the caller passed, which an alias may spell differently.
        write_json_file(report, resolved, compress=path.endswith(".gz"))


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
    refresh_submission = report.get("status") == "submitted" and not getattr(
        args, "report_out", None
    )
    try:
        _write_report(
            report, target, lock=implicit_outdir, refresh_submission=refresh_submission
        )
    except (OSError, OutputLockError, SimError) as exc:
        report_out = target[0]
        return emit_error(
            "sim",
            f"could not write report to '{report_out}': {exc}",
            args.format,
            code=getattr(exc, "code", None),
            carried=(report_out, str(exc)),
        )
    return None


def _save_error_report(
    exc: SimError | OutputLockError,
    args: argparse.Namespace,
    *,
    details: dict[str, Any],
    recovery: str,
) -> tuple[str, str] | None:
    """Save an eligible error and return the destination and reason on write failure."""
    if isinstance(exc, OutputLockError) or not error_report_enabled():
        return None
    envelope = sim_error_envelope(exc, details=details, recovery=recovery)
    target = _report_target(envelope, args, implicit_outdir=True)
    if target is None:
        return None
    try:
        _write_report(envelope, target)
    except (OSError, OutputLockError, SimError) as write_error:
        return target[0], str(write_error)
    return None


def emit_sweep_error(exc: SimError | OutputLockError, args: argparse.Namespace) -> int:
    """Publish a single-request refusal and include any save failure on stderr."""
    launch = launch_recovery(exc, args)
    unsaved = _save_error_report(exc, args, **launch)
    return emit_sim_error(
        exc, args.format, requests=(args.request,), unsaved=unsaved, **launch
    )
