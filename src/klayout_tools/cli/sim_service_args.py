"""``klt sim`` with ``--backend batch-service``: the options that say who a
run is charged to, the ``--estimate-only`` mode, and ``--cancel`` through the
launch service. Kept out of :mod:`.parsers.sim` and :mod:`.sim_cmd`, which
are at their size ceilings.
"""

from __future__ import annotations

import argparse
import functools
from collections.abc import Callable
from typing import Any

from .. import sim_batch_service
from ..sim import SimError, load_request, resolve_backend
from ..sim_batch_estimate import format_usd
from ..sim_batch_service_request import service_options
from ..sim_report_destination import delivery_scope
from .output import EXIT_USAGE_ERROR, emit_error, emit_success

#: Modes that estimate nothing: each submits nothing, or (``--batch-set``)
#: submits members of its own without going through an estimate.
_NO_ESTIMATE_MODES = (
    ("--submit-only", "submit_only"),
    ("--attach", "attach_job_id"),
    ("--cancel", "cancel"),
    ("--job-status", "job_status"),
    ("--batch-set", "batch_set"),
    ("--check-models", "check_models"),
    ("--find-completed", "find_completed"),
    ("--list-jobs", "list_jobs"),
    ("--op-lint", "op_lint"),
)


def add_service_args(sim_parser: argparse.ArgumentParser) -> None:
    sim_parser.add_argument(
        "--repo",
        dest="service_repo",
        metavar="OWNER/NAME",
        default=None,
        help=(
            "with --backend batch-service, the repository the run is charged "
            "to (default: $LOOM_REPO, else the origin remote of the request's "
            "directory). See docs/cli/sim.md 'Batch service backend'."
        ),
    )
    sim_parser.add_argument(
        "--issue",
        dest="service_issue",
        metavar="NUMBER",
        type=int,
        default=None,
        help=(
            "with --backend batch-service, the issue or pull request the run "
            "is for (default: $LOOM_ISSUE). Required: the launch service "
            "checks it and records a budget refusal on it."
        ),
    )
    sim_parser.add_argument(
        "--estimate-only",
        dest="estimate_only",
        action="store_true",
        default=False,
        help=(
            "with --backend batch-service, validate the request as --dry-run "
            "does, print the most the run could be charged (its hold) and "
            "exit without submitting anything."
        ),
    )


def estimate_only_misuse(args: argparse.Namespace) -> str | None:
    """The usage error for ``--estimate-only`` where nothing would be
    estimated, or ``None`` when it is absent or usable."""
    if not getattr(args, "estimate_only", False):
        return None
    for flag, dest in _NO_ESTIMATE_MODES:
        value = getattr(args, dest, None)
        if value is not None and value is not False:
            return f"--estimate-only cannot be combined with {flag}"
    return None


def reject_estimate_only(args: argparse.Namespace) -> int | None:
    """Refuse ``--estimate-only`` with a mode it does not cover, before any
    mode is dispatched: one that ignored the flag could submit real jobs."""
    misuse = estimate_only_misuse(args)
    if misuse is None:
        return None
    return emit_error("sim", misuse, args.format, exit_code=EXIT_USAGE_ERROR)


def with_service_options(
    run: Callable[..., int],
) -> Callable[..., int]:
    """Run a ``klt sim`` sweep with its ``--repo`` / ``--issue`` /
    ``--estimate-only`` in scope. ``--estimate-only`` is a dry run that also
    reads the launch service's rates. The sweep says when its report is out
    (:func:`~klayout_tools.sim_report_destination.report_delivered`)."""

    @functools.wraps(run)
    def wrapper(args: argparse.Namespace, *rest: Any, **kwargs: Any) -> int:
        estimate_only = getattr(args, "estimate_only", False)
        if estimate_only:
            args.dry_run = True
        with (
            service_options(
                getattr(args, "service_repo", None),
                getattr(args, "service_issue", None),
                estimate_only,
            ),
            delivery_scope(returning_delivers=False),
        ):
            return run(args, *rest, **kwargs)

    return wrapper


def print_estimate_text(report: dict[str, Any]) -> None:
    """The ``--estimate-only`` lines of a dry-run report, when it has them."""
    estimate = (report.get("batch_service") or {}).get("estimate")
    if not estimate:
        return
    jobs = estimate["jobs"]
    print(
        f"  batch-service hold: up to {format_usd(estimate['hold_usd_micros'])} "
        f"({len(jobs)} job(s), shape {estimate['shape']})"
    )
    for job in jobs:
        print(
            f"    {job['units']} unit(s): {job['attempts_allowed']} attempt(s) x "
            f"{format_usd(job['per_attempt_usd_micros'])}, killed after "
            f"{job['kill_seconds']}s"
        )
    for notice in estimate.get("notices", ()):
        print(f"  notice: {notice}")


def cancel_through_service(args: argparse.Namespace) -> int | None:
    """``klt sim --cancel JOB_ID`` when the backend is ``batch-service``:
    record the cancel with the launch service. ``None`` for any other
    backend, which the caller then handles."""
    try:
        request = load_request(args.request) if args.request is not None else {}
        if resolve_backend(args.backend, request)[0] != sim_batch_service.BACKEND:
            return None
        result = sim_batch_service.cancel_request(args.cancel)
    except SimError as exc:
        return emit_error("sim", str(exc), args.format, code=exc.code)
    emit_success(
        result,
        args.format,
        lambda payload: print(
            f"cancel recorded: {payload['job_id']}  (the fleet stops the job on "
            "its next pass; nothing is terminated from here)"
        ),
    )
    return 0
