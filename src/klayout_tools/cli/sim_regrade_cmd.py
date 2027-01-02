"""``klt sim --regrade <report>`` dispatch (issue #6778).

Kept out of :mod:`klayout_tools.cli.sim_cmd` (at its size ceiling), like
``sim_check_cmd`` before it: the parser points ``func`` at
:mod:`sim_check_cmd`, which routes a ``--regrade`` invocation here. All the
substance lives in :mod:`klayout_tools.sim_regrade`; this module owns the
CLI usage contract, the text rendering and the exit codes.

Exit codes mirror the sweep's own meanings:

    0 - every selected unit's tightened re-run passed its limits
    1 - the re-run could not be attempted at all (bad selection, undeclared
        settings, unreadable source report, refused submit) -- ``emit_error``
    3 - at least one completed tightened re-run still failed a limit (the
        failure survived; the record keeps both observations)
    4 - at least one unit is unresolved (timed out, errored, missing a
        usable measurement) or the selection was empty (``status:
        "not_checked"``) -- the outcome is not evidence for a PASS
"""

from __future__ import annotations

import argparse
from contextlib import ExitStack

from ..output_lock import OutputLockError
from ..sim_errors import SimError, keeping_request_strings
from ..sim_regrade_run import run_regrade
from ..sim_report_destination import report_delivered, track_report_destination
from . import _sim_portable
from .output import EXIT_USAGE_ERROR, emit_error, emit_success
from .sim_error import emit_sim_error
from .sim_report_out import _write_report_out

EXIT_PASS = 0
EXIT_MEASUREMENT_FAILED = 3
EXIT_CORNER_ERRORED = 4

#: What a regrade reads itself or passes on to its re-run. Any other flag would
#: be dropped in silence, and one of them -- ``--cancel`` -- asks for the
#: opposite of a new job.
_SUPPORTED = frozenset(
    {
        "regrade",
        "check_id",
        "corners",
        "backend",
        "outdir",
        "report_out",
        "portable_paths",
        "dry_run",
        "timeout_s",
        "budget_s",
        "wait_for_capacity",
        "max_workers",
        "max_units_per_job",
        "max_concurrent_jobs",
        "service_repo",
        "service_issue",
    }
)


def _unsupported_flag(args: argparse.Namespace) -> str | None:
    """The first flag given that a regrade would not act on."""
    for dest, (flag, default) in args.request_argv_flags.items():
        value = getattr(args, dest, default)
        if dest in _SUPPORTED or value == default:
            continue
        if dest == "hosts" and value == 1:
            continue  # What a regrade uses.
        return flag
    return None


def _usage_error(args: argparse.Namespace) -> int | None:
    """The regrade form's own usage failures (``None`` = fine)."""
    if args.request is None:
        return emit_error(
            "sim",
            "--regrade requires the positional request file whose first pass "
            "produced the report",
            args.format,
            exit_code=EXIT_USAGE_ERROR,
        )
    if args.check_id is None:
        return emit_error(
            "sim",
            "--regrade requires --check-id naming the failed check this re-run grades",
            args.format,
            exit_code=EXIT_USAGE_ERROR,
        )
    if (flag := _unsupported_flag(args)) is not None:
        return emit_error(
            "sim",
            f"{flag} cannot be combined with --regrade",
            args.format,
            exit_code=EXIT_USAGE_ERROR,
        )
    return None


def _tightened_text(tightened: dict) -> str:
    terms = []
    if tightened.get("tmax"):
        terms.append(f"tmax={tightened['tmax']}")
    terms.extend(
        f"{name}={value}"
        for name, value in sorted((tightened.get("ngspice_options") or {}).items())
    )
    return ", ".join(terms)


def _print_regrade_text(record: dict) -> None:
    source = record["source_report"]
    print(
        f"klt sim --regrade: {record['status']} "
        f"({record['passed']} pass, {record['failed']} fail, "
        f"{record['unresolved']} unresolved of {record['selected']} selected)"
    )
    print(f"  check: {record['check_id']}")
    print(f"  source report: {source['path']} (status {source['status']})")
    print(f"  tightened: {_tightened_text(record['tightened'])}")
    for unit in record["units"]:
        line = f"  {unit['corner_id']}: {unit['grade']}"
        if unit.get("grade_reason"):
            line += f" -- {unit['grade_reason']}"
        print(line)
        first, tightened = unit["first"], unit["tightened"]
        first_values = {
            m["name"]: m["value"] for m in (first or {}).get("measurements", [])
        }
        new_values = {
            m["name"]: (m["value"], m["status"])
            for m in (tightened or {}).get("measurements", [])
        }
        for name, first_value in first_values.items():
            if name in new_values:
                value, status = new_values[name]
                print(f"    {name}: {first_value} -> {value} ({status})")
    for warning in record.get("warnings", []):
        print(f"  warning: {warning}")


@keeping_request_strings()
def run(args: argparse.Namespace) -> int:
    if (failure := _usage_error(args)) is not None:
        return failure
    with ExitStack() as ownership, track_report_destination(args.report_out):
        return _run(args, ownership)


def _run(args: argparse.Namespace, ownership: ExitStack) -> int:
    try:
        record = run_regrade(
            args.request,
            args.regrade,
            args.check_id,
            args.corners or [],
            backend=args.backend,
            artifacts_dir=args.outdir,
            timeout_s=args.timeout_s,
            budget_s=args.budget_s,
            capacity_wait_s=args.wait_for_capacity,
            limits={
                "max_workers": args.max_workers,
                "max_units_per_job": args.max_units_per_job,
                "max_concurrent_jobs": args.max_concurrent_jobs,
            },
            dry_run=getattr(args, "dry_run", False),
            _ownership=ownership,
        )
    except OSError as exc:
        return emit_error("sim", f"could not write regrade: {exc}", args.format)
    except (SimError, OutputLockError) as exc:
        return emit_sim_error(exc, args.format, requests=(args.request,))
    if record.get("dry_run"):
        # The validated selection preview: no dispatch, no companion record.
        from .sim_dry_run_text import print_dry_run_text

        preview = _sim_portable.apply(record, args)  # like any dry run
        emit_success(preview, args.format, print_dry_run_text)
        return EXIT_PASS
    # The durable copy is <regrade dir>/regrade.json (written by run_regrade
    # beside the re-run's artifacts); an explicit --report-out adds another.
    # The implicit <outdir>/report.json write is deliberately skipped: -o is
    # the artifacts *base* here, and it is usually the first pass's own
    # directory, whose report.json must not be clobbered.
    if (
        write_failure := _write_report_out(record, args, implicit_outdir=False)
    ) is not None:
        return write_failure
    if emit_success(record, args.format, _print_regrade_text):
        report_delivered()
    if record["status"] == "pass":
        return EXIT_PASS
    if record["status"] == "fail":
        return EXIT_MEASUREMENT_FAILED
    return EXIT_CORNER_ERRORED
