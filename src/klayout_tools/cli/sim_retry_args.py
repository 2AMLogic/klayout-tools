"""Register the ``klt sim`` flags that run part of a sweep: resume, retry and,
through :mod:`klayout_tools.cli.sim_slice_args`, the unit-slice selectors."""

from __future__ import annotations

import argparse

from .sim_slice_args import add_slice_args

#: Modes that run no sweep, and do not check the flag themselves.
_NO_SWEEP_MODES = (
    ("--check", "check"),
    ("--regrade", "regrade"),
    ("--check-models", "check_models"),
    ("--list-jobs", "list_jobs"),
    ("--op-lint", "op_lint"),
    ("--cancel", "cancel"),
    ("--job-status", "job_status"),
)


def refresh_misuse(args: argparse.Namespace) -> str | None:
    """The usage error of ``--refresh-instance-time`` beside a mode that would
    run in its place (``None`` = fine), before any mode is dispatched: one of
    them cancels a job."""
    if not getattr(args, "refresh_instance_time", False):
        return None
    for flag, dest in _NO_SWEEP_MODES:
        if getattr(args, dest, None) not in (None, False):
            return f"--refresh-instance-time cannot be combined with {flag}"
    return None


def add_resume_args(sim_parser: argparse.ArgumentParser) -> None:
    sim_parser.add_argument(
        "--resume",
        dest="resume",
        action="store_true",
        default=None,
        help=(
            "resume from a matching on-disk checkpoint (--outdir/"
            "checkpoint.json), skipping corners already completed by a "
            "prior interrupted run of this same request; overrides the "
            "request's own `options.resume` when given. For a `decks` "
            "request, skips each unit whose <outdir>/<id>/unit.json "
            "completion record still matches and verifies (local, "
            "local-parallel, batch). On a sharded `batch` run, first "
            "harvests the retained shard map (batch-shards.json): shards "
            "whose jobs already finished are collected, and only the "
            "unlaunched/unfinished/failed ones are submitted again. With "
            "--batch-set, forwarded to every request the same way. Errored "
            "units are reused as they are unless --retry-errored is given. "
            "See docs/cli/sim.md."
        ),
    )
    sim_parser.add_argument(
        "--retry-errored",
        dest="retry_errored",
        action="store_true",
        default=False,
        help=(
            "with --resume on the batch backend, re-run each unit that ran "
            "and ended status error (a timeout included) at most once across "
            "every resume of the sweep, under its own corner id, sample index "
            "and Monte Carlo seeds, and submit only those units plus any that "
            "never ran (issue #11689). Works from a retained shard map and "
            "from a finished run's batch-complete.json. Units that passed or "
            "failed a check are never re-run; without it a plain --resume "
            "reuses errored units as they are. The ledger of attempts is kept "
            "in checkpoint.json and batch-complete.json and echoed as "
            "environment.resume.retry_errored. With --batch-set, forwarded to "
            "every request. See docs/cli/sim.md."
        ),
    )
    sim_parser.add_argument(
        "--refresh-instance-time",
        dest="refresh_instance_time",
        action="store_true",
        default=False,
        help=(
            "with --resume, re-report a completed batch corner run and read the "
            "fleet's launch and completion records again for every job of the "
            "run, replaced ones included, so environment.remote.instance_time "
            "covers records written since the run was collected (issue #12613). "
            "Launches nothing and changes no corner or verdict; refused unless "
            "-o holds a completed run (batch-complete.json). The readings are "
            "saved there for a later plain --resume, which makes no fleet call. "
            "See docs/cli/sim.md 'Instance time and estimated cost'."
        ),
    )
    add_slice_args(sim_parser)
