"""``klt liberty check`` (issue #9384) and ``klt liberty merge`` (#11916).

The exit codes, the output envelope and the text renderings live here; the
work itself is :mod:`klayout_tools.liberty_check` and
:mod:`klayout_tools.liberty_merge_files`, so each report (and its
``schema_version``) is built without the CLI layer, and the argument
registration is :mod:`klayout_tools.cli.parsers.liberty`.

``merge`` exits 0 once the output is written and 1 on a refusal (error shape
on stderr). ``check`` exit codes (see ``docs/cli/liberty.md``):
    0 - the report was emitted and contains no finding
    1 - the report was emitted and contains at least one finding; or the
        command failed before there was a report (an unreadable ``--lef``
        or invalid area options), in which case the documented error shape
        is on stderr
(2 is argparse's usage error, as with every other ``klt`` subcommand.)
"""

from __future__ import annotations

import argparse

from ..liberty_check import DEFAULT_AREA_TOLERANCE, LibertyCheckError, check_liberty
from ..liberty_merge import LibertyMergeError
from ..liberty_merge_files import merge_liberty_files
from .output import emit_error, emit_success


def run_check(args: argparse.Namespace) -> int:
    tolerance = args.area_tolerance
    if tolerance is not None and not args.check_area:
        return emit_error(
            "liberty check", "--area-tolerance requires --check-area", args.format
        )
    if args.check_area and tolerance is None:
        tolerance = DEFAULT_AREA_TOLERANCE
    try:
        report = check_liberty(args.files, lef=args.lef, area_tolerance=tolerance)
    except LibertyCheckError as exc:
        return emit_error("liberty check", str(exc), args.format)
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


def run_merge(args: argparse.Namespace) -> int:
    try:
        report = merge_liberty_files(args.files, args.output)
    except LibertyMergeError as exc:
        return emit_error("liberty merge", str(exc), args.format)
    emit_success(report, args.format, _print_merge_text)
    return 0


def _print_merge_text(report: dict) -> None:
    print(
        f"merged {len(report['inputs'])} file(s), {report['cell_count']} cell(s): "
        f"{report['output']}"
    )
