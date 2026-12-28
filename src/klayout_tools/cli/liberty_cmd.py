"""``klt liberty check``: standalone Liberty validation (issue #9384).

The exit code, the output envelope and the text rendering live here; the
check itself is :mod:`klayout_tools.liberty_check`, so the report (and its
``schema_version``) is built without the CLI layer, and the argument
registration is :mod:`klayout_tools.cli.parsers.liberty`.

Exit codes (see ``docs/cli/liberty.md``):
    0 - the report was emitted and contains no finding
    1 - the report was emitted and contains at least one finding; or the
        command failed before there was a report (an unreadable ``--lef``, or
        ``--check-area`` / ``--area-tolerance`` given without the option it
        needs), in which case the documented error shape is on stderr
(2 is argparse's usage error, as with every other ``klt`` subcommand.)
"""

from __future__ import annotations

import argparse
import math

from ..liberty_check import DEFAULT_AREA_TOLERANCE, check_liberty
from .output import emit_error, emit_success


def run_check(args: argparse.Namespace) -> int:
    if args.check_area and args.lef is None:
        return emit_error("liberty check", "--check-area requires --lef", args.format)
    tolerance = args.area_tolerance
    if tolerance is not None and not args.check_area:
        return emit_error(
            "liberty check", "--area-tolerance requires --check-area", args.format
        )
    if tolerance is not None and (math.isnan(tolerance) or tolerance < 0):
        return emit_error(
            "liberty check",
            "--area-tolerance must be a non-negative fraction of the LEF area",
            args.format,
        )
    if args.check_area and tolerance is None:
        tolerance = DEFAULT_AREA_TOLERANCE
    try:
        report = check_liberty(args.files, lef=args.lef, area_tolerance=tolerance)
    except OSError as exc:
        return emit_error(
            "liberty check", f"could not read LEF '{args.lef}': {exc}", args.format
        )
    emit_success(report, args.format, _print_text)
    return 1 if report["findings"] else 0


def _print_text(report: dict) -> None:
    print(f"{report['file_count']} file(s) checked: {report['status']}")
    for finding in report["findings"]:
        print(f"  {finding['code']}  {finding['path']}: {finding['message']}")
