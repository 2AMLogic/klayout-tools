"""``klt sim --submit-only`` and its ``--submit-token`` (issue #10745): the
options, and the usage error for a token no submitted job would carry. Kept out
of :mod:`.parsers.sim` and :mod:`.sim_cmd`, which are at their size ceilings.
"""

from __future__ import annotations

import argparse

from .sim_service_args import add_service_args

#: ``(flag, argparse dest)`` of the ``klt sim`` modes that submit no single job
#: of their own, so none of them could store a token. ``--job-status`` reads
#: one back; it does not take it.
_NO_SUBMIT_MODES = (
    ("--check", "check"),
    ("--regrade", "regrade"),
    ("--batch-set", "batch_set"),
    ("--op-lint", "op_lint"),
    ("--list-jobs", "list_jobs"),
    ("--find-completed", "find_completed"),
    ("--job-status", "job_status"),
    ("--cancel", "cancel"),
    ("--attach", "attach_job_id"),
    ("--dry-run", "dry_run"),
    ("--check-models", "check_models"),
)


def add_submit_only_args(sim_parser: argparse.ArgumentParser) -> None:
    add_service_args(sim_parser)
    sim_parser.add_argument(
        "--submit-only",
        dest="submit_only",
        action="store_true",
        default=False,
        help=(
            "with --backend batch, upload and launch the job, print its "
            "identity (job_id, bucket, region, launched_at, request_sha256) "
            "and exit 0 immediately -- no polling, no collection (issue "
            "#3073). Read the job later with --job-status. Requests submitted "
            "from one directory each need their own -o (issue #11323). --hosts "
            "N submits one job per shard (issue #5281). Refused with "
            "--batch-set, --resume, --plot, or a non-batch backend. See "
            "docs/cli/sim.md 'Asynchronous submit'."
        ),
    )
    sim_parser.add_argument(
        "--submit-token",
        dest="submit_token",
        metavar="TOKEN",
        default=None,
        help=(
            "with --submit-only, a name of your own for this submission (1 to "
            "128 letters, digits, '.', '_', '-'). It is stored with the job "
            "when the job is staged and returned by --job-status as "
            "submit_token, so a job whose client was stopped before the launch "
            "answered can still be tied to the submission that staged it "
            "(issue #10745). One job only: refused when the request is split "
            "into several. See docs/cli/sim.md 'Asynchronous submit'."
        ),
    )


def submit_token_misuse(args: argparse.Namespace) -> str | None:
    """The usage error for ``--submit-token`` where nothing would store it, or
    ``None`` when it is absent or usable. The mode is named, so the token is
    never accepted and then dropped."""
    if getattr(args, "submit_token", None) is None:
        return None
    for flag, dest in _NO_SUBMIT_MODES:
        value = getattr(args, dest, None)
        if value is not None and value is not False:
            return f"--submit-token cannot be combined with {flag}"
    if not getattr(args, "submit_only", False):
        return "--submit-token only applies with --submit-only"
    return None
