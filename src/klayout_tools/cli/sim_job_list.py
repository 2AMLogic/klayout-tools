"""CLI handling for the read-only batch fleet inventory."""

from __future__ import annotations

import argparse

from ..sim import SimError, load_request
from ..sim_batch_fleet_status import _instant, list_fleet_jobs
from ..sim_batch_job_identity import request_digest
from ..sim_errors import request_options
from ..sim_request_overrides import (
    _with_capacity_retries_override,
    _with_max_concurrent_override,
    _with_max_units_override,
    _with_timeout_override,
)
from .output import EXIT_USAGE_ERROR, emit_error, emit_success

_CONFLICTS = {
    "dry_run": "--dry-run",
    "submit_only": "--submit-only",
    "wait_for_capacity": "--wait-for-capacity",
    "attach_job_id": "--attach",
    "job_status": "--job-status",
    "cancel": "--cancel",
    "op_lint": "--op-lint",
    "pdk_root": "--pdk-root",
}


def _listed_request(args: argparse.Namespace, request: dict) -> str:
    """The ``request_sha256`` a submit of ``args.request`` recorded.

    The digest covers the request document as the submit hashed it, overrides
    included, so the flags that fold into it are folded in here the same way:
    ``--max-units-per-job``, ``--max-concurrent-jobs``, ``--capacity-retries``,
    ``--timeout-s``, ``--max-workers`` and ``--budget-s``. Pass the ones the
    submit used. A request hashed under another override does not match, and
    neither does one that is not the same document."""
    request = _with_max_units_override(
        request, getattr(args, "max_units_per_job", None)
    )
    request = _with_max_concurrent_override(
        request, getattr(args, "max_concurrent_jobs", None)
    )
    request = _with_capacity_retries_override(
        request, getattr(args, "capacity_retries", None)
    )
    request = _with_timeout_override(request, getattr(args, "timeout_s", None))
    options = dict(request_options(request))
    for flag, name in (
        ("max_workers", "max_workers"),
        ("budget_s", "wall_clock_budget_s"),
    ):
        if (value := getattr(args, flag, None)) is not None:
            options[name] = value
    return request_digest({**request, "options": options} if options else request)


def run_job_list(args: argparse.Namespace) -> int:
    for key, flag in _CONFLICTS.items():
        value = getattr(args, key, None)
        if value is not None and value is not False:
            return emit_error(
                "sim",
                f"--list-jobs cannot be combined with {flag}",
                args.format,
                exit_code=EXIT_USAGE_ERROR,
            )
    if args.backend not in (None, "batch"):
        return emit_error(
            "sim",
            f"--list-jobs requires the batch backend (got {args.backend})",
            args.format,
            exit_code=EXIT_USAGE_ERROR,
        )
    try:
        request = load_request(args.request) if args.request is not None else {}
        digest = None if args.request is None else _listed_request(args, request)
        result = list_fleet_jobs(request, request_sha256=digest)
    except SimError as exc:
        return emit_error("sim", str(exc), args.format, code=exc.code)
    emit_success(result, args.format, _print_fleet)
    return 0


def _reservation_summary(report: dict) -> str:
    fleet = report["fleet"]
    if fleet["vcpus_reserved"] is None:
        return "not reported by the fleet provisioner, so remaining vCPU is unknown"
    if fleet["reservation_count"] == 0:
        return "none"
    oldest = "oldest age not reported"
    if fleet["oldest_reservation_at"] is not None:
        age = _instant(report["observed_at"]) - _instant(fleet["oldest_reservation_at"])
        # Another host can stamp a reservation from a clock that runs ahead.
        hours, minutes = divmod(max(0, int(age.total_seconds())) // 60, 60)
        oldest = f"oldest {f'{hours} h ' if hours else ''}{minutes} min old"
    return (
        f"{fleet['reservation_count']} holding {fleet['vcpus_reserved']} vCPU, {oldest}"
    )


def _reservation_split(fleet: dict) -> list[str]:
    """Name the waiting launches' share of the reservations that were reported.

    The rest is every other reservation: an admitted launch whose instance is
    not in the inventory yet, as much as a hold that outlived its job.
    """
    if fleet["vcpus_reserved"] is None or fleet["reservation_count"] == 0:
        return []
    waiting, count = fleet["vcpus_waiting"], fleet["waiting_launch_count"]
    if waiting is None:
        return ["  Waiting launches: not reported by the fleet provisioner"]
    return [
        f"  Waiting launches: {count} holding {waiting} vCPU",
        f"  Other reservations: {fleet['reservation_count'] - count} holding "
        f"{fleet['vcpus_reserved'] - waiting} vCPU (admitted launches not yet in "
        "the inventory, or holds that outlived their job)",
    ]


def _identity_line(job: dict) -> str:
    """One listed job's staged identity, or why none is shown."""
    if error := job.get("identity_error"):
        return f"  request identity unreadable: {error}"
    digest = job["request_sha256"]
    if digest is None:
        return (
            "  no request identity: staged before klt recorded one, or by another verb"
        )
    parts = [f"request {digest[:12]}"]
    parts.append(
        f"{job['unit_count']} unit(s)"
        if job["unit_count"] is not None
        else "unit count unknown"
    )
    if job["shard_count"] is not None:
        parts.append(f"shard {job['shard_index']} of {job['shard_count']}")
    if "submit_token" in job:
        parts.append(f"token {job['submit_token']}")
    return "  " + ", ".join(parts)


def _ownership_line(job: dict) -> str:
    mark = job.get("own_request")
    if mark is None:
        return "request unknown: "
    return "this request: " if mark else "another request: "


def _print_fleet(report: dict) -> None:
    fleet = report["fleet"]
    print(f"Fleet at {report['observed_at']}")
    print(
        f"Instance cap: {fleet['instance_count']} of {fleet['instance_cap']} "
        f"({fleet['instance_headroom']} remaining, launch reservations not counted)"
    )
    used = f"{fleet['vcpus_in_use']} in use"
    if fleet["vcpus_reserved"] is not None:
        used += f" + {fleet['vcpus_reserved']} reserved"
    budget, headroom = fleet["vcpu_budget"], fleet["vcpu_headroom"]
    if budget is None:
        limit = "(budget unavailable)"
    elif headroom is None:
        limit = f"of {budget} (remaining unknown)"
    else:
        limit = f"of {budget} ({headroom} remaining)"
    print(f"Shared vCPU budget: {used} {limit}")
    print(f"Launch reservations: {_reservation_summary(report)}")
    for line in _reservation_split(fleet):
        print(line)
    print(
        "These budgets do not show Spot capacity or whether a job fits "
        "its profile vCPU slice."
    )
    if "request_sha256" in report:
        own = sum(job.get("own_request") is True for job in report["jobs"])
        print(
            f"Request {report['request_sha256'][:12]}: {own} of {len(report['jobs'])} "
            "listed job(s) are this request's. A job of it missing here may be "
            "waiting for an instance, finished, or never launched."
        )
    for job in report["jobs"]:
        name = job["job_id"] or "(untagged)"
        if "own_request" in job:
            name = _ownership_line(job) + name
        print(
            f"{name}: {job['instance_count']} instance(s), "
            f"first launched {job['launched_at']}"
        )
        if job["job_id"] is not None:
            print(_identity_line(job))
        for instance in job["instances"]:
            print(
                f"  {instance['id']}  {instance['type']}  "
                f"{instance['az']}  {instance['state']}"
            )
