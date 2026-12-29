"""CLI handling for the read-only batch fleet inventory."""

from __future__ import annotations

import argparse

from ..sim import SimError, load_request
from ..sim_batch_fleet_status import _instant, list_fleet_jobs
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
# The job states the fleet counts as finished; `unknown` is not one of them.
_FINISHED_JOB_STATES = ("done", "failed", "timeout")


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
        result = list_fleet_jobs(request)
    except SimError as exc:
        return emit_error("sim", str(exc), args.format, code=exc.code)
    emit_success(result, args.format, _print_fleet)
    return 0


def _age(report: dict, stamp: str) -> str:
    """How long before the observation ``stamp`` was written."""
    age = _instant(report["observed_at"]) - _instant(stamp)
    # Another host can stamp a reservation from a clock that runs ahead.
    hours, minutes = divmod(max(0, int(age.total_seconds())) // 60, 60)
    return f"{f'{hours} h ' if hours else ''}{minutes} min old"


def _reservation_summary(report: dict) -> str:
    fleet = report["fleet"]
    if fleet["vcpus_reserved"] is None:
        return "not reported by the fleet provisioner, so remaining vCPU is unknown"
    if fleet["reservation_count"] == 0:
        return "none"
    oldest = "oldest age not reported"
    if fleet["oldest_reservation_at"] is not None:
        oldest = f"oldest {_age(report, fleet['oldest_reservation_at'])}"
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


def _finished(hold: dict) -> bool:
    return hold["kind"] == "request" and hold["job_state"] in _FINISHED_JOB_STATES


def _hold_line(report: dict, hold: dict) -> str:
    written = hold["written_at"]
    parts = [
        f"{hold['vcpu']} vCPU",
        f"{hold['kind']} hold" + (" (waiting)" if hold["waiting"] else ""),
        "age not reported" if written is None else _age(report, written),
    ]
    if hold["job_state"] is not None:
        parts.append(f"job state {hold['job_state']}")
    if hold.get("gate") is not None:
        parts.append(f"gate {hold['gate']}")
    mark = "  [job finished]" if _finished(hold) else ""
    return f"  Held by job {hold['job_id']}: {', '.join(parts)} ({hold['id']}){mark}"


def _hold_lines(report: dict) -> list[str]:
    holds = report["fleet"]["reservations"] or []
    lines = [_hold_line(report, hold) for hold in holds]
    if any(map(_finished, holds)):
        lines.append(
            "  [job finished] is the job's status only, not proof that its hold "
            "is leaked: the request may still be in flight, or belong to a later "
            "launch of the job."
        )
    return lines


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
    for line in [*_reservation_split(fleet), *_hold_lines(report)]:
        print(line)
    print(
        "These budgets do not show Spot capacity or whether a job fits "
        "its profile vCPU slice."
    )
    for job in report["jobs"]:
        print(
            f"{job['job_id'] or '(untagged)'}: {job['instance_count']} instance(s), "
            f"first launched {job['launched_at']}"
        )
        for instance in job["instances"]:
            print(
                f"  {instance['id']}  {instance['type']}  "
                f"{instance['az']}  {instance['state']}"
            )
