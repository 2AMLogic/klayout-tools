"""Report-file output for ``klt sim`` (issues #2975 and #5776).

Split out of ``cli/sim_cmd.py`` to keep the verb module under its per-file
size ceiling (the same move issue #4746 made with ``sim_slug.py``). The
implicit path resolves to the same per-request filename the ``--batch-set``
members write (``sim_set.REPORT_FILENAME``), so a completed single-request
run never exits 0 having put its evidence only on stdout.
"""

from __future__ import annotations

import argparse
import os

from ..sim_decks_split_submit import refuse_report_out
from ..sim_errors import SimError
from .output import emit_error, write_json_file


def _refuse_map_report_out(args: argparse.Namespace) -> int | None:
    """The exit code refusing a ``--submit-only`` whose ``--report-out`` is
    the shard map a split deck list writes (issue #9978), else ``None``.

    The submitted receipt is written to ``--report-out`` after the launch,
    so at the map's path it would replace the only map ``--attach`` can
    read. It is refused here, before the run uploads anything; the library
    plans the list as the run will, so a list that fits one job, and any
    other request, is not refused.
    """
    if not getattr(args, "submit_only", False):
        return None
    try:
        refuse_report_out(
            args.request,
            getattr(args, "report_out", None),
            outdir=getattr(args, "outdir", None),
            max_units_per_job=getattr(args, "max_units_per_job", None),
        )
    except SimError as exc:
        return emit_error("sim", str(exc), args.format, code=exc.code)
    return None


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
    """
    explicit = getattr(args, "report_out", None)
    report_out = explicit or (
        _implicit_report_out(report, args) if implicit_outdir else None
    )
    if not report_out:
        return None
    try:
        if implicit_outdir and (
            not explicit or _explicit_report_in_outdir(report, args)
        ):
            os.makedirs(args.outdir, exist_ok=True)
        write_json_file(report, report_out)
    except OSError as exc:
        return emit_error(
            "sim",
            f"could not write report to '{report_out}': {exc}",
            args.format,
        )
    return None
