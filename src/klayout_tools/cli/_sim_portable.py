"""``klt sim --portable-paths`` plumbing (issues #10937, #10968).

Kept out of :mod:`.sim_cmd`, which is at its file-size ceiling, like
:mod:`._drc_portable`: the one place a finished single-request report is
handed to :mod:`klayout_tools.sim_portable` for rewriting. The rewrite itself
lives there; ``klt sim --batch-set`` reaches the same function through
:func:`klayout_tools.sim_set_runtime.write_member_report`.
"""

from __future__ import annotations

import argparse
import os
from collections.abc import Callable
from typing import Any

from .. import sim_portable


def apply(report: dict[str, Any], args: argparse.Namespace) -> dict[str, Any]:
    """``report`` with its host paths made portable when ``args.portable_paths``
    is set; ``report`` itself otherwise, so a default run's bytes are
    unchanged. The request's checkout is what the paths are measured against
    and ``-o`` the directory the kept artifacts were written to (the default
    ``.klt/sim`` beside the request when unset), so the rewrite needs nothing
    the run itself did not resolve."""
    if not getattr(args, "portable_paths", False):
        return report
    return sim_portable.portable_report(
        report,
        enabled=True,
        request=args.request,
        backend=args.backend,
        outdir=args.outdir,
    )


def text_printer(
    printer: Callable[[dict], None], args: argparse.Namespace, report: dict[str, Any]
) -> Callable[[dict], None]:
    """Save plot locations before rewriting the report for JSON output.

    The text renderer links to the original files from the invocation directory.
    """
    if args.format == "json" or not getattr(args, "portable_paths", False):
        return printer
    plots = [entry.get("plot") for entry in report.get("measurements", ())]

    def invocation_path(plot: str) -> str:
        full = os.path.realpath(plot)
        # Another Windows drive has no relative spelling: keep the full path.
        same_drive = os.path.splitdrive(full)[0] == os.path.splitdrive(os.getcwd())[0]
        return os.path.relpath(full) if same_drive else full

    def render(report: dict) -> None:
        measurements = [
            {**entry, "plot": invocation_path(plot)} if isinstance(plot, str) else entry
            for entry, plot in zip(report["measurements"], plots, strict=True)
        ]
        printer({**report, "measurements": measurements})

    return render
