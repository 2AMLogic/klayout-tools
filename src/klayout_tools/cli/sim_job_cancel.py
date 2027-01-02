"""The ``klt sim --cancel`` mode, split out of ``cli/sim_cmd.py`` in the
``sim_job_status.py`` pattern (issue #4351) to respect that module's
per-file size ceiling.

The canonical ``batch-shards.json`` name or a path selects a shard map
(issue #12375, :mod:`~klayout_tools.sim_batch_cancel_map`): exit ``0`` when
every job is settled and recorded, ``4`` when any is not. A file named
``set-manifest.json``, with or without a directory, selects the manifest of a
``--batch-set`` the same way (issue #12616,
:mod:`~klayout_tools.sim_set_cancel`).

For one job ID, exit ``0`` when the fleet accepted the cancel. A refusal saying
there is nothing to cancel fails with ``error.code:
"batch_cancel_nothing_to_cancel"``; any other script failure, a finished job's
refusal included, surfaces its bucket-redacted stderr with no ``error.code``.
When one status read sees that job ``pending`` (queued, never launched), the envelope
additionally carries ``error.hint`` (issue #8359) -- JSON only, as with
``code``; the exit code is unchanged.

When the fleet script names instances it could not terminate, the text
output separates the job's cancellation record from the capacity those
instances still hold, and names what a fleet captain or administrator needs
for an authorized cancel (issue #9724).
"""

from __future__ import annotations

import argparse
import os
from collections.abc import Callable
from functools import partial
from typing import Any

from .. import sim_batch
from ..output_lock import OutputLockError
from ..sim import SimError, load_request
from ..sim_batch_cancel import BatchCancelNothingToCancel, cancel_job_with_destination
from ..sim_batch_cancel_map import cancel_shard_map
from ..sim_batch_contract import PROFILE_ENV, REGION_ENV
from ..sim_batch_refusal import shell_arg
from ..sim_decks import DECKS_FIELD
from ..sim_request_overrides import (
    _with_capacity_retries_override,
    _with_forwarded_budget,
    _with_max_units_override,
    _with_timeout_override,
    with_forwarded_max_workers,
    with_pdk_root_override,
)
from ..sim_set import MANIFEST_FILENAME
from ..sim_set_cancel import cancel_set_manifest
from ._stdout_encoding import escaped
from .output import EXIT_USAGE_ERROR, emit_error, emit_success
from .sim_service_args import cancel_through_service

EXIT_PASS = 0
#: A shard map's or set manifest's cancel left a job unsettled or unrecorded.
EXIT_INCOMPLETE = 4

#: Job-by-id flags ``--cancel`` cannot ride with. ``--batch-set`` is refused
#: centrally in ``cli/sim_cmd.py``'s ``_run_batch_set`` conflict list.
_CONFLICTS = (
    ("dry_run", "--dry-run"),
    ("estimate_only", "--estimate-only"),
    ("submit_only", "--submit-only"),
    ("wait_for_capacity", "--wait-for-capacity: it launches nothing"),
    ("attach_job_id", "--attach"),
    ("job_status", "--job-status"),
)


def _names_job_list(target: str) -> bool:
    """Whether ``--cancel`` was given a shard map or set manifest, not a job ID."""
    names = (MANIFEST_FILENAME, sim_batch.BATCH_SHARDS_FILENAME)
    return target in names or bool(os.path.dirname(target))


def _run_job_cancel(args: argparse.Namespace) -> int:
    """``klt sim [REQUEST] --cancel JOB_ID``: cancel one fleet job (#4351), or
    with a shard map path every uncollected job it records (#12375), or with a
    set manifest every job its members list (#12616).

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
    # Only `batch` writes these files, so a host that defaults to the launch
    # service still cancels their jobs on the fleet.
    lists_jobs = _names_job_list(args.cancel)
    if not lists_jobs and (served := cancel_through_service(args)) is not None:
        return served
    if args.backend not in (None, "batch"):
        what = "--cancel of a shard map or set manifest" if lists_jobs else "--cancel"
        return emit_error(
            "sim",
            f"{what} drives the batch fleet (got --backend {args.backend})",
            args.format,
            exit_code=EXIT_USAGE_ERROR,
        )
    if os.path.basename(args.cancel) == MANIFEST_FILENAME:
        return _run_set_cancel(args)
    if lists_jobs:
        return _run_map_cancel(args)
    try:
        request = load_request(args.request) if args.request is not None else {}
        result, profile, region = cancel_job_with_destination(request, args.cancel)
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
        lambda payload: _print_job_cancel_text(payload, args.request, profile, region),
    )
    return EXIT_PASS


def _print_job_cancel_text(
    payload: dict, request: str | None, profile: str, region: str | None
) -> None:
    print(f"cancelled: {payload['job_id']}")
    print(f"job: {payload['job_uri']}  (s3 prefix left in place)")
    for line in payload.get("warnings") or []:
        print(f"warning: {line}")
    if instances := payload.get("unterminated_instances"):
        _print_unterminated(payload["job_id"], instances, request, profile, region)


def _print_unterminated(
    job_id: str,
    instances: list[str],
    request: str | None,
    profile: str,
    region: str | None,
) -> None:
    # Keep request-level settings and pin the destination for any settings
    # that would otherwise be re-resolved from the environment or config.
    command = [
        f"{PROFILE_ENV}={shell_arg(profile)}",
        f"{REGION_ENV}={shell_arg(region or '<confirmed-region>')}",
        "klt sim",
    ]
    if request is not None:
        command.append(shell_arg(request))
    command.append("--list-jobs")
    list_jobs = " ".join(command)
    check_inventory = f"Check `{list_jobs}`."
    fleet_region = f", region {escaped(region)}"
    if region is None:
        check_inventory = (
            "Ask a fleet captain or administrator to confirm the fleet region, "
            f"then replace <confirmed-region> in `{list_jobs}` before running it."
        )
        fleet_region = " and the confirmed region"
    ids = ", ".join(map(escaped, instances))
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
        f"{check_inventory} If an instance is still listed and you need "
        "the capacity, give a fleet captain or administrator the job ID "
        f"{job_id}, the instance IDs {ids} and the fleet "
        f"profile {escaped(profile)}{fleet_region}, and ask for an authorized cancel."
    )


def _as_submitted(request: dict[str, Any], args: argparse.Namespace) -> dict[str, Any]:
    """``request`` with the run flags a submit folds into it, so its digest can
    match the one a shard map records."""

    def flag(name: str) -> Any:
        return getattr(args, name, None)

    request = _with_max_units_override(request, flag("max_units_per_job"))
    # A deck list takes the retry count beside the request, not in it.
    if DECKS_FIELD not in request:
        request = _with_capacity_retries_override(request, flag("capacity_retries"))
    request = with_pdk_root_override(request, flag("pdk_root"))
    request = _with_timeout_override(request, flag("timeout_s"))
    if flag("budget_s") is not None:
        options = request.get("options") or {}
        request = _with_forwarded_budget(request, options, "batch", args.budget_s)
    return with_forwarded_max_workers(request, "batch", flag("max_workers"))


def _run_map_cancel(args: argparse.Namespace) -> int:
    try:
        request = None
        if args.request is not None:
            request = _as_submitted(load_request(args.request), args)
        envelope, profile = cancel_shard_map(request, args.cancel)
    except (SimError, OutputLockError) as exc:
        return emit_error("sim", str(exc), args.format, code=exc.code)
    emit_success(
        envelope,
        args.format,
        partial(_print_map_cancel_text, request=args.request, profile=profile),
    )
    return EXIT_PASS if envelope["status"] == "complete" else EXIT_INCOMPLETE


def _print_map_cancel_text(payload: dict, *, request: str | None, profile: str) -> None:
    print(f"shard map: {payload['manifest_path']}")
    _print_cancel_jobs(
        payload,
        lambda job: f"shard {job['index']}, {job['shard_state']}",
        lambda item: "" if item["index"] is None else f"  (shard {item['index']})",
        request,
        profile,
    )


def _run_set_cancel(args: argparse.Namespace) -> int:
    try:
        request = load_request(args.request) if args.request is not None else None
        envelope, profile = cancel_set_manifest(request, args.cancel)
    except (SimError, OutputLockError) as exc:
        return emit_error(
            "sim", str(exc), args.format, code=exc.code, carried=(str(exc),)
        )
    emit_success(
        envelope,
        args.format,
        partial(_print_set_cancel_text, request=args.request, profile=profile),
    )
    return EXIT_PASS if envelope["status"] == "complete" else EXIT_INCOMPLETE


def _print_set_cancel_text(payload: dict, *, request: str | None, profile: str) -> None:
    print(f"set manifest: {escaped(payload['manifest_path'])}")
    _print_cancel_jobs(
        payload,
        lambda job: (
            f"member {job['index']} {escaped(job['request'])}, "
            f"{escaped(job['member_status'])}"
        ),
        lambda item: f"  (member {item['index']} {escaped(item['request'])})",
        request,
        profile,
    )
    pending = payload["unresolved_job_ids"] + [
        job
        for job in payload["unrecorded_job_ids"]
        if job not in payload["unresolved_job_ids"]
    ]
    if pending:
        print(
            f"still need attention: {', '.join(pending)}. Repeating this command "
            "sends a cancel only for these"
        )


def _print_cancel_jobs(
    payload: dict,
    where: Callable[[dict], str],
    skipped_where: Callable[[dict], str],
    request: str | None,
    profile: str,
) -> None:
    """One line per job and per skipped entry, then the totals."""
    for job in payload["jobs"]:
        earlier = ""
        if not job["attempted"]:
            earlier = (
                ", recorded by an earlier run" if job["resolved"] else ", not sent"
            )
        print(f"{job['outcome']}: {job['job_id']}  ({where(job)}{earlier})")
        for key in ("previous_outcome", "detail", "hint", "record_error"):
            if job.get(key):
                print(f"  {key.replace('_', ' ')}: {escaped(job[key])}")
        for line in job.get("warnings") or []:
            print(f"  warning: {escaped(line)}")
        if instances := job.get("unterminated_instances"):
            _print_unterminated(
                job["job_id"], instances, request, profile, payload["region"]
            )
    for item in payload["skipped"]:
        print(f"skipped: {item['job_id']}{skipped_where(item)}: {item['reason']}")
    print(
        f"status: {payload['status']} -- {payload['attempted']} attempted, "
        f"{payload['unresolved']} unresolved, "
        f"{len(payload['unrecorded_job_ids'])} not recorded, "
        f"{len(payload['skipped'])} skipped"
    )
