"""``klt sim-reassess`` command: re-grade an archived ``klt sim`` report after a
``.meas`` card's ``on_unreached`` policy changed (issue #11395).

A separate verb, like ``sim-merge`` and ``sim-replay``: it reads a saved
report and the request that produced it, where ``klt sim`` takes a request
and simulates. All the substance lives in :mod:`klayout_tools.sim_reassess`;
this module owns the usage contract, the text rendering and the exit codes.
See ``docs/cli/sim-reassess.md``.

Exit codes mirror ``klt sim``'s, taken from the derived report's ``status``:

    0 - every corner passed (``pass``/``pass_partial``)
    1 - could not reassess (a request that does not correspond to the
        report, an out-of-scope request or report, an unreadable input)
    2 - usage error, including a ``--report-out`` that names an input or an
        existing file other than an earlier derived report
    3 - the derived report fails a limit
    4 - a corner errored, was graded inconclusive, or nothing was checked
"""

from __future__ import annotations

import argparse
import os
from collections.abc import Iterable

from .. import env_provenance
from ..sim_errors import SimError, keeping_request_strings
from ..sim_reassess import _read_report, reassess_report
from ._stdout_encoding import escaped
from .output import EXIT_USAGE_ERROR, emit_error, emit_success
from .sim_cmd import EXIT_CORNER_ERRORED, EXIT_MEASUREMENT_FAILED, EXIT_PASS
from .sim_error import emit_sim_error
from .sim_report_out import _write_report_out


def _overwrite_failure(
    args: argparse.Namespace, paths: Iterable[tuple[str, str]]
) -> int | None:
    """``--report-out`` may not name an input: the source report is evidence
    the reassessment never rewrites."""
    target = getattr(args, "report_out", None)
    if not target:
        return None
    resolved = os.path.realpath(target)
    try:
        target_stat = os.stat(resolved)
    except OSError:
        target_stat = None
    for label, path in paths:
        aliases = resolved == os.path.realpath(path)
        if target_stat and not aliases:
            try:
                aliases = os.path.samestat(target_stat, os.stat(path))
            except OSError:
                pass
        if aliases:
            return emit_error(
                "sim-reassess",
                f"--report-out names the {label} file itself ({path}); the "
                "reassessment preserves its inputs -- write the derived report "
                "elsewhere",
                args.format,
                exit_code=EXIT_USAGE_ERROR,
                carried=(path,),
            )
    return None


def _print_text(report: dict) -> None:
    block = report["reassess"]
    source = block["source_report"]
    print(
        f"klt sim-reassess: {report['status']} "
        f"({block['regraded']} regraded, {block['retained']} retained of "
        f'{len(block["candidates"])} candidate(s) under on_unreached "null")'
    )
    shown = escaped(env_provenance.render_path_field(source["path"]))
    print(f"  source report: {shown}")
    print(f"  source status: {source['status']}  content {source['content_hash']}")
    for row in block["measurements"]:
        status = row["status"]
        print(
            f"  {escaped(row['name'])}: {status['from']} -> {status['to']} "
            f"(request on_unreached: {row['request_on_unreached']}; "
            f"{row['regraded']} regraded, {row['retained']} retained)"
        )
    for row in block["candidates"]:
        line = (
            f"    {escaped(row['corner_id'])}: {row['measurement']} "
            f"{row['measurement_status']['from']} -> {row['measurement_status']['to']}"
            f"; corner {row['corner_status']['from']} -> {row['corner_status']['to']}"
        )
        if row["outcome"] != "regraded":
            line += f" -- retained: {row['reason']} ({escaped(row['detail'])})"
        print(line)


def _exit_code(report: dict) -> int:
    if report["status"] in {"error", "not_checked", "inconclusive"}:
        return EXIT_CORNER_ERRORED
    if report["status"] == "fail":
        return EXIT_MEASUREMENT_FAILED
    return EXIT_PASS


def run(args: argparse.Namespace) -> int:
    inputs = (("source report", args.report), ("request", args.request))
    if (failure := _overwrite_failure(args, inputs)) is not None:
        return failure
    if (failure := _existing_file_failure(args)) is not None:
        return failure
    with keeping_request_strings():
        try:
            report = reassess_report(args.request, args.report, args.on_unreached_null)
        except SimError as exc:
            return emit_sim_error(
                exc,
                args.format,
                requests=(args.request,),
                command="sim-reassess",
            )
    if (failure := _write_report_out(report, args, command="sim-reassess")) is not None:
        return failure
    emit_success(report, args.format, _print_text)
    return _exit_code(report)


def _existing_file_failure(args: argparse.Namespace) -> int | None:
    """``--report-out`` replaces only an earlier reassessment's own output.

    A report names its logs, decks and plots relative to the directory the run
    was invoked from, which it does not record, so no list of them can say
    whether an existing file is one. None of them is a derived report."""
    target = args.report_out
    if not target or not os.path.isfile(target):
        return None
    try:
        document, _ = _read_report(target)
    except SimError:
        document = {}
    if isinstance(document.get("reassess"), dict):
        return None
    return emit_error(
        "sim-reassess",
        f"--report-out names an existing file that is not a klt sim-reassess "
        f"report ({target}); it may be a source artifact, so choose a new path",
        args.format,
        exit_code=EXIT_USAGE_ERROR,
        carried=(target,),
    )
