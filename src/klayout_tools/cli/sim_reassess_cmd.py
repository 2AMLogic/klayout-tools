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
    2 - usage error, including a ``--report-out`` that names an existing path
    3 - the derived report fails a limit
    4 - a corner errored, was graded inconclusive, or nothing was checked
"""

from __future__ import annotations

import argparse
import contextlib
import os
import shutil
import tempfile

from .. import env_provenance
from ..sim_errors import SimError, keeping_request_strings
from ..sim_reassess import reassess_report
from ._stdout_encoding import escaped
from .output import EXIT_USAGE_ERROR, emit_error, emit_success, write_json_file
from .sim_cmd import EXIT_CORNER_ERRORED, EXIT_MEASUREMENT_FAILED, EXIT_PASS
from .sim_error import emit_sim_error


def _refuse_existing(args: argparse.Namespace) -> int:
    """``--report-out`` creates a file and never replaces one.

    A report names its logs, decks and plots relative to a directory it does
    not record, and another run may publish to the same path at any time, so
    nothing that exists is safe to overwrite -- the inputs included."""
    target = args.report_out
    return emit_error(
        "sim-reassess",
        f"--report-out names an existing path ({target}); the reassessment never "
        "replaces a file -- choose a new path",
        args.format,
        exit_code=EXIT_USAGE_ERROR,
        carried=(target,),
    )


def _publish(report: dict, args: argparse.Namespace) -> int | None:
    """Write the ``--report-out`` copy, still refusing a path that was taken
    while the reassessment ran."""
    target = args.report_out
    if not target:
        return None
    try:
        parent = os.path.dirname(os.path.abspath(target))
        with tempfile.TemporaryDirectory(dir=parent) as scratch:
            staged = os.path.join(scratch, os.path.basename(target))
            write_json_file(report, staged)
            _create(staged, target)
    except FileExistsError:
        return _refuse_existing(args)
    except OSError as exc:
        return emit_error(
            "sim-reassess",
            f"could not write report to '{target}': {exc}",
            args.format,
            carried=(target, str(exc)),
        )
    return None


def _create(staged: str, target: str) -> None:
    """``target`` with ``staged``'s bytes, or :class:`FileExistsError`."""
    try:
        os.link(staged, target)  # atomic, and fails rather than replaces
    except FileExistsError:
        raise
    except OSError:  # a filesystem without hard links
        _copy_new(staged, target)


def _copy_new(staged: str, target: str) -> None:
    """Exclusive create and copy. A failed copy removes the file it created, so
    the same destination can be retried."""
    with open(staged, "rb") as source:
        sink = open(target, "xb")
        created = os.fstat(sink.fileno())
        try:
            with sink:
                shutil.copyfileobj(source, sink)
        except BaseException:
            with contextlib.suppress(OSError):
                # Unless another writer has since put its own file there.
                if os.path.samestat(created, os.lstat(target)):
                    os.unlink(target)
            raise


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
    if args.report_out and os.path.lexists(args.report_out):
        return _refuse_existing(args)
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
    if (failure := _publish(report, args)) is not None:
        return failure
    emit_success(report, args.format, _print_text)
    return _exit_code(report)
