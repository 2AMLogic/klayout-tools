"""``klt place-and-route``'s submit-and-collect-later flags (issue #9761):
``--submit-only``, ``--attach MANIFEST`` and ``--job-status JOB_ID``, split out
of ``place_and_route_cmd.py`` to keep that module under its per-file size
ceiling (the move ``sim_job_status.py`` made for ``klt sim``).

The flow itself lives in :mod:`klayout_tools.place_and_route_batch_async`; this
module owns the flag registration, the combinations refused before a request
is read, and the two renderings of a submit and a status read.

Exit codes follow the verb's table: ``0`` for a submit that launched and
wrote its manifest, and for a status read that succeeded (whatever state the
*job* is in -- the exit code reports this read, ``state`` reports the job);
``1`` for any refusal or failure, with an ``error.code`` in the envelope.
"""

from __future__ import annotations

import argparse
from collections.abc import Callable

from ..output_lock import OutputLockError
from ..place_and_route import PlaceAndRouteError, load_request
from ..place_and_route_batch_async import (
    ASYNC_UNSUPPORTED_CODE,
    job_status,
    run_place_and_route_async,
)
from .output import emit_error, emit_success
from .sim_job_text import print_job_status_text


def add_async_arguments(parser: argparse.ArgumentParser) -> None:
    """Register the three flags on ``klt place-and-route``."""
    parser.add_argument(
        "--submit-only",
        dest="submit_only",
        action="store_true",
        default=False,
        help=(
            "with an explicit --backend batch and a single unit, upload and "
            "launch the job, write .klt/place-and-route/par-submit.json and "
            "exit 0 immediately -- no polling, no collection (issue #9761). "
            "Read the job later with --job-status, collect it with --attach. "
            "Refused with --resume, --check, --from-def, a multi-corner "
            "pdk.rebuild_corners, or a local backend. See "
            "docs/cli/place-and-route.md, 'Submit now, collect later'"
        ),
    )
    parser.add_argument(
        "--attach",
        dest="attach_manifest",
        metavar="MANIFEST",
        default=None,
        help=(
            "collect a --submit-only run: wait for the job the "
            "par-submit.json MANIFEST records (bounded by the request's "
            "`batch.poll_timeout_s`), install its artifacts into "
            ".klt/place-and-route/ and report as a blocking run would. Pass "
            "the request the job was submitted from, with --backend batch; "
            "never launches a job. See docs/cli/place-and-route.md, 'Submit "
            "now, collect later'"
        ),
    )
    parser.add_argument(
        "--job-status",
        dest="job_status",
        metavar="JOB_ID",
        default=None,
        help=(
            "read one batch job's state by id (one status.json read; state "
            "`pending` before the instance writes one) and exit. The request "
            "supplies the bucket/region/profile. Submits and launches "
            "nothing. See docs/cli/place-and-route.md, 'Submit now, collect "
            "later'"
        ),
    )


def async_conflict(args: argparse.Namespace) -> str | None:
    """Why the async flags cannot run with the other flags given, or ``None``.
    Everything that needs the request (backend, units, ``outputs.dir``) is
    refused later, by :func:`klayout_tools.place_and_route_batch_async.run_async`."""
    used = [
        flag
        for flag, active in (
            ("--submit-only", getattr(args, "submit_only", False)),
            ("--attach", getattr(args, "attach_manifest", None) is not None),
            ("--job-status", getattr(args, "job_status", None) is not None),
        )
        if active
    ]
    if not used:
        return None
    first = used[0]
    if len(used) > 1:
        return f"{first} cannot be combined with {used[1]}"
    for flag, active in (
        ("--check", args.check is not None),
        ("--rerun", bool(args.rerun)),
        ("--from-def", args.from_def is not None),
        ("--resume", bool(args.resume)),
        ("--route-checkpoint", getattr(args, "route_checkpoint", None) is not None),
    ):
        if active:
            return f"{first} cannot be combined with {flag}"
    if first == "--job-status":
        if getattr(args, "wait_for_capacity", None) is not None:
            return (
                "--job-status cannot be combined with --wait-for-capacity: "
                "it launches nothing"
            )
        if args.backend not in (None, "batch"):
            return f"--job-status reads a batch job (got --backend {args.backend})"
    return None


def emit_conflict(message: str, fmt: str) -> int:
    return emit_error("place-and-route", message, fmt, code=ASYNC_UNSUPPORTED_CODE)


def handle_async_flags(
    args: argparse.Namespace, emit_report: Callable[[dict, str], int]
) -> int | None:
    """The exit code when ``args`` carry an async flag, else ``None`` and the
    verb carries on: a refused combination, a ``--job-status`` read, or the
    ``--submit-only`` / ``--attach`` run. ``emit_report`` renders an attached
    run's report exactly as a blocking run's is (the verb's own emitter)."""
    message = async_conflict(args)
    if message is not None:
        return emit_conflict(message, args.format)
    if getattr(args, "job_status", None) is not None:
        return run_job_status(args)
    submit = getattr(args, "submit_only", False)
    attach = getattr(args, "attach_manifest", None)
    if not submit and attach is None:
        return None
    try:
        report = run_place_and_route_async(
            args.request,
            submit_only=submit,
            attach=attach,
            pdk_variant=args.pdk,
            pdk_root=args.pdk_root,
            backend=args.backend,
            threads=getattr(args, "threads", None),
            resume=args.resume,
            capacity_wait_s=getattr(args, "wait_for_capacity", None),
        )
    except (PlaceAndRouteError, OutputLockError) as exc:
        return _emit_failure(exc, args.format)
    if submit:
        return emit_submitted(report, args.format)
    return emit_report(report, args.format)


def run_job_status(args: argparse.Namespace) -> int:
    """``klt place-and-route REQUEST --job-status JOB_ID``: one state read."""
    try:
        request = load_request(args.request)
        status = job_status(request, args.job_status, pdk_variant=args.pdk)
    except PlaceAndRouteError as exc:
        return _emit_failure(exc, args.format)
    emit_success(status, args.format, print_job_status_text)
    return 0


def _emit_failure(exc: PlaceAndRouteError | OutputLockError, fmt: str) -> int:
    """``emit_error`` carrying the batch ``code``/``details`` an error has
    (an :class:`OutputLockError` has a code and no details)."""
    return emit_error(
        "place-and-route",
        str(exc),
        fmt,
        code=exc.code,
        details=getattr(exc, "details", None),
    )


def emit_submitted(payload: dict, fmt: str) -> int:
    """Emit a ``--submit-only`` payload: the job was launched, so exit 0."""
    emit_success(payload, fmt, _print_submitted_text)
    return 0


def _print_submitted_text(payload: dict) -> None:
    print(f"job: {payload['job_id']}  status: {payload['status']}")
    print(f"target_stage: {payload['target_stage']}")
    print(f"launched_at: {payload['launched_at']}")
    print(f"job_uri: {payload['job_uri']}")
    print(f"manifest: {payload['manifest_path']}")
    print()
    print(f"read it:    klt place-and-route REQUEST --job-status {payload['job_id']}")
    print(
        "collect it: klt place-and-route REQUEST --backend batch "
        f"--attach {payload['manifest_path']}"
    )
