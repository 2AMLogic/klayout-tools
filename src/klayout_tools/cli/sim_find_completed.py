"""Batch store lookup, including the opt-in lookup before a blocking run.
Registered here because :mod:`.parsers.sim` is at its size ceiling."""

from __future__ import annotations

import argparse

from ..sim import SimError
from ..sim_batch_find_completed import find_completed
from ._stdout_encoding import escaped
from .output import EXIT_USAGE_ERROR, emit_error, emit_success

#: Modes incompatible with either content lookup.
_OTHER_MODES = (
    ("--dry-run", "dry_run"),
    ("--submit-only", "submit_only"),
    ("--attach", "attach_job_id"),
    ("--attach-deck", "attach_decks"),
    ("--collect-partial", "collect_partial"),
    ("--adopt-legacy-fingerprint", "adopt_legacy"),
    ("--job-status", "job_status"),
    ("--cancel", "cancel"),
    ("--list-jobs", "list_jobs"),
    ("--op-lint", "op_lint"),
    ("--resume", "resume"),
    ("--retry-errored", "retry_errored"),
    ("--refresh-instance-time", "refresh_instance_time"),
)
_LOOKUP_CONFLICTS = (
    *_OTHER_MODES,
    ("--plot", "plot"),
    ("--report-out", "report_out"),
    ("--command-approvals", "command_approvals"),
)


def add_store_read_args(sim_parser: argparse.ArgumentParser) -> None:
    sim_parser.add_argument(
        "--reuse-matching",
        action="store_true",
        help=(
            "with a blocking batch corner sweep, collect existing jobs if they "
            "cover every requested unit, otherwise submit the full sweep. A match "
            "does not verify the worker PDK, unstaged models, simulator build or "
            "runner release. See docs/cli/sim.md."
        ),
    )
    sim_parser.add_argument(
        "--list-jobs",
        action="store_true",
        help="list active fleet instances by job and show available capacity",
    )
    sim_parser.add_argument(
        "--find-completed",
        dest="find_completed",
        action="store_true",
        help=(
            "with --backend batch, find the jobs that already ran this request, "
            "finished ones included, by the content of the request, its netlist "
            "and include closure, and report their ids, state and runner klt "
            "release (issue #12097). Read only: submits and launches nothing. "
            "Collect a match with --attach <job id>. See docs/cli/sim.md."
        ),
    )


def reuse_matching_misuse(args: argparse.Namespace) -> str | None:
    if getattr(args, "reuse_matching", False):
        for flag, dest in (
            *_OTHER_MODES,
            ("--check", "check"),
            ("--regrade", "regrade"),
            ("--batch-set", "batch_set"),
            ("--find-completed", "find_completed"),
            ("--check-models", "check_models"),
            ("--command-approvals", "command_approvals"),
        ):
            value = getattr(args, dest, None)
            if value is not None and value is not False:
                return f"--reuse-matching cannot be combined with {flag}"
    return None


def print_batch_reuse(report: dict) -> None:
    reuse = report["environment"].get("batch_reuse")
    if reuse is None:
        return
    if reuse["reused"]:
        jobs = dict.fromkeys(row["job_id"] for row in report["corners"])
        print(f"batch reuse: collected {', '.join(jobs)}")
        print(
            f"content identity leaves unverified: {', '.join(reuse['not_established'])}"
        )
    else:
        reason = reuse.get("detail") or reuse["reason"]
        print(f"batch reuse: submitted the full request ({escaped(reason)})")


def run_find_completed(args: argparse.Namespace) -> int:
    for flag, dest in _LOOKUP_CONFLICTS:
        value = getattr(args, dest, None)
        if value is not None and value is not False:
            return emit_error(
                "sim",
                f"--find-completed cannot be combined with {flag}",
                args.format,
                exit_code=EXIT_USAGE_ERROR,
            )
    if args.backend not in (None, "batch"):
        return emit_error(
            "sim",
            f"--find-completed requires the batch backend (got {args.backend})",
            args.format,
            exit_code=EXIT_USAGE_ERROR,
        )
    try:
        report = find_completed(
            args.request,
            require_pdk_match=getattr(args, "require_pdk_match", None),
            pdk_root=getattr(args, "pdk_root", None),
            timeout_s=getattr(args, "timeout_s", None),
            budget_s=args.budget_s,
            max_workers=args.max_workers,
            capacity_wait_s=getattr(args, "wait_for_capacity", None),
        )
    except SimError as exc:
        return emit_error("sim", str(exc), args.format, code=exc.code)
    emit_success(report, args.format, _print_text)
    return 0


def _match_line(match: dict) -> str:
    results = "results" if match["results_available"] else "no results"
    start, count = match["unit_start"], match["unit_count"]
    version = match["runner_klt_version"] or "not reported"
    return (
        f"{match['job_id']}: {match['state']}, {results}, units "
        f"{start}..{start + count - 1}, runner klt {version}"
    )


def _print_text(report: dict) -> None:
    identity = report["content_identity"]
    if not report["searched"]:
        print(f"not searched: {identity['unavailable_reason']}")
        return
    print(f"content identity: {identity['sha256']}")
    for match in report["matches"]:
        print(_match_line(match))
    if not report["matches"]:
        print("no matching job")
    covered = report["unit_count"] - len(report["missing_units"])
    mark = "complete" if report["complete"] else "PARTIAL"
    print(f"coverage: {mark}, {covered} of {report['unit_count']} unit(s) have results")
    for split in report["splits"]:
        print(
            f"split in {split['shard_count']}: shards found "
            f"{split['shards_found']}, missing {split['shards_missing']}"
        )
    for job in report["not_matched"]:
        print(f"not matched: {job['job_id']}: {job['reason']}")
    print(report["scope"])
