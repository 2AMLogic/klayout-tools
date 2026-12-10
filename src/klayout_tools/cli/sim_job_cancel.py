"""The ``klt sim --cancel`` mode, split out of ``cli/sim_cmd.py`` in the
``sim_job_status.py`` pattern (issue #4351) to respect that module's
per-file size ceiling.

Exit ``0`` when the fleet accepted the cancel. A job with nothing live to
terminate fails with ``error.code: "batch_cancel_nothing_to_cancel"``;
any other script failure surfaces its bucket-redacted stderr. When one status
read sees that job ``pending`` (queued, never launched), the envelope
additionally carries ``error.hint`` (issue #8359) -- JSON only, as with
``code``; the exit code is unchanged.

When the fleet script names instances it could not terminate, the text
output separates the job's cancellation record from the capacity those
instances still hold, and names what a fleet captain or administrator needs
for an authorized cancel (issue #9724).
"""

from __future__ import annotations

import argparse
import shlex

from .. import sim_batch
from ..sim import SimError, load_request
from ..sim_batch_cancel import BatchCancelNothingToCancel, cancel_job
from .output import EXIT_USAGE_ERROR, emit_error, emit_success

EXIT_PASS = 0

#: Job-by-id flags ``--cancel`` cannot ride with. ``--batch-set`` is refused
#: centrally in ``cli/sim_cmd.py``'s ``_run_batch_set`` conflict list.
_CONFLICTS = (
    ("dry_run", "--dry-run"),
    ("submit_only", "--submit-only"),
    ("wait_for_capacity", "--wait-for-capacity: it launches nothing"),
    ("attach_job_id", "--attach"),
    ("job_status", "--job-status"),
)


def _run_job_cancel(args: argparse.Namespace) -> int:
    """``klt sim [REQUEST] --cancel JOB_ID``: cancel one fleet job (#4351).

    The request file is optional (as ``--job-status`` since issue #5810):
    without one, the bucket/region/profile resolve from the ``KLT_BATCH_*``
    environment and the fleet config.
    """
    for flag, tail in _CONFLICTS:
        value = getattr(args, flag, None)
        if value is not None and value is not False:
            return emit_error(
                "sim",
                f"--cancel cannot be combined with {tail}",
                args.format,
                exit_code=EXIT_USAGE_ERROR,
            )
    if args.backend not in (None, "batch"):
        return emit_error(
            "sim",
            f"--cancel drives the batch fleet (got --backend {args.backend})",
            args.format,
            exit_code=EXIT_USAGE_ERROR,
        )
    try:
        request = load_request(args.request) if args.request is not None else {}
        result = cancel_job(request, args.cancel)
        profile = _fleet_profile(request)
    except BatchCancelNothingToCancel as exc:
        return emit_error(
            "sim",
            str(exc),
            args.format,
            code=exc.code,
            details={"hint": exc.hint} if exc.hint else None,
        )
    except SimError as exc:
        return emit_error("sim", str(exc), args.format, code=exc.code)
    emit_success(
        result,
        args.format,
        lambda payload: _print_job_cancel_text(payload, args.request, profile),
    )
    return EXIT_PASS


def _fleet_profile(request: dict) -> str:
    """The fleet profile ``cancel_job`` resolved for ``request``, for the
    text handoff: the cancel envelope carries the region but not the
    profile, and an authorized cancel needs both. Read once the cancel has
    succeeded, so it is the same resolution and adds no refusal before it."""
    return sim_batch.resolve_batch_config(
        request, corner_count=0, timeout_s=0.0, check_runner=False
    ).profile


def _print_job_cancel_text(payload: dict, request: str | None, profile: str) -> None:
    print(f"cancelled: {payload['job_id']}")
    print(f"job: {payload['job_uri']}  (s3 prefix left in place)")
    for line in payload.get("warnings") or []:
        print(f"warning: {line}")
    if instances := payload.get("unterminated_instances"):
        # ``--list-jobs`` takes its fleet profile and region from the request
        # when given one, so the recovery command repeats the request file
        # ``--cancel`` was run with; a bare one could query a different fleet.
        list_jobs = (
            "klt sim --list-jobs"
            if request is None
            else f"klt sim {shlex.quote(str(request))} --list-jobs"
        )
        ids = ", ".join(instances)
        region = (
            f", region {payload['region']}"
            if payload["region"]
            else " (its default region)"
        )
        print(
            "The job is marked cancelled, but the fleet could not terminate "
            f"{ids}. The job's cancellation record is written, but its "
            "capacity is not released."
        )
        print(
            "A running instance keeps counting against the fleet's shared vCPU "
            "budget until it leaves the fleet's active inventory, and klt has "
            "no reliable estimate for when that happens."
        )
        print(
            f"Check `{list_jobs}`. If an instance is still listed and you need "
            "the capacity, give a fleet captain or administrator the job ID "
            f"{payload['job_id']}, the instance IDs {ids} and the fleet "
            f"profile {profile}{region}, and ask for an authorized cancel."
        )
